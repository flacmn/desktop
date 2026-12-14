"""Library Health Check: which albums in the music folder have tag problems (first of all no MusicBrainz IDs, which
comparing an album with its release needs), are missing songs, are in a low-quality format, or have no cover art.

Five kinds of problem, each a Finding:

  tags             no MusicBrainz IDs (the album can't be compared with its release), and what
                   a player would trip over in the tags (tagging.check_tags: no title, tracks disagreeing on the album...)
  missing_tracks   gaps in the track numbers, fewer tracks than TRACKTOTAL / DISCTOTAL say, or (with MusicBrainz on)
                   tracks of the album's release that are not in the folder
  low_quality      lossy files (MP3, AAC, Ogg...), lossy files below 220 kbps, lossless below CD resolution, files that
                   don't read, one album mixing lossless and lossy tracks
  missing_art      no embedded cover and no cover.jpg/folder.jpg, or a cover under 500 px
  duplicates       the same album in more than one folder (an MP3 copy and a FLAC copy, say), or the same song twice
                   in one album

Duplicates are merged (plan_merge, apply_merge) into one folder holding the best copy of every song: lossless over
lossy, then the higher resolution or bitrate. The worse copies and the emptied folders go to the Trash (or a hidden
.libmn-replaced/ folder in the library when there is no usable Trash), never deleted, and a merge is refused if the
folders changed after its plan was shown.

Checking reads only tags and headers, offline, except the MusicBrainz tracklist comparison (opt-in: one search and a
few lookups per album at MusicBrainz's one request a second, cached for a week). Each album's offline facts are cached
by its files' sizes and modification times, like the library index, so a second check only re-reads what changed, and
what MusicBrainz said is kept with them: an unchanged album is compared again only after MB_FRESH. The whole report
can be read back from that cache (load_report) without the drive plugged in, and the cache is filed under the drive's
own ID (volumes.py), so a removable drive mounted at a new path picks up where it left off.

Fixing is a separate step: save_cover writes a cover.jpg (it only ever adds a file, or moves the old cover to the
Trash when asked to replace it), and duplicates are merged as above.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, replace as with_fields
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from . import decide, library_index, matching, parallel
from .events import CancelCheck, Cancelled
from .library_index import (
    LOOSE,
    LOSSLESS,
    YEAR_PREFIX,
    YEAR_SUFFIX,
    _majority,
    album_files,
    album_folders,
    signature,
    unchanged,
)
from .model import natural_key
from .names import clean_album_title, file_component
from . import tagging
from .tagging import DISC_DIR, cover_files, READ_EXTS, number_from_name, read_track, title_from_name

HIGH_MP3_KBPS = 220  # V0 / 256k / 320k territory; below this an MP3 is audibly weaker on good gear
# the newer codecs do as well with fewer bits: Apple Music's 256k AAC averages ~200 on quiet music, Opus is transparent ~128
LOW_KBPS = {"MP3": HIGH_MP3_KBPS, "AAC": 176, "M4A": 176, "OGG": 160, "OPUS": 112, "WMA": HIGH_MP3_KBPS}

TAGS, MISSING, QUALITY, ART, DUPES = "tags", "missing_tracks", "low_quality", "missing_art", "duplicates"
KINDS = (TAGS, MISSING, QUALITY, ART, DUPES)
# counted by kind in HealthReport.counts (tags, quality, and everything else)
GROUPS = {"tags": (TAGS,), "quality": (QUALITY,), "misc": (MISSING, ART, DUPES)}
NO_MB = "Not matched to MusicBrainz"
# Health check, simpler: two groups by severity. "Fix these" holds files that can't be played as they are (damaged,
# unreadable, another format under the name); "Worth fixing" the problems collectors care about: covers, tags, missing
# songs, duplicates. Everything else (Low quality, Not matched) is under More checks, uncounted.
MAIN_KINDS = (TAGS, MISSING, ART, DUPES)
# Check quality's firm verdicts (made from an MP3, upscaled) count in Worth fixing too; False puts them back under More
# checks › Low quality. The page learns it from the report (quality_in_main).
QUALITY_IN_MAIN = True
MAIN_VERDICTS = ("lossy_source",)
FIX, WORTH, MORE = "fix", "worth", "more"
# a duplicate pair is one row: its finding is shown and counted on the first folder of the pair still in the report, and
# placed PAIR (not shown, not counted) on the others
PAIR = "pair"
LOSSY = {"MP3", "M4A", "AAC", "OGG", "OPUS", "WMA"}
TAGGED = READ_EXTS
HIRES_KBPS = 1250  # a lossless upload averaging more than this is almost surely above 16 bit / 48 kHz
RG_EXTS = (".flac", ".ogg", ".opus", ".mp3", ".m4a")  # the songs Even loudness tags (rawtags.TAGGED)
MIN_COVER_PX = 500  # below this a cover looks soft on a tablet or TV
TITLE_MATCH = 0.85
MB_FRESH = 30 * 24 * 3600  # an unchanged album's MusicBrainz comparison is made again after this long
CACHE_VERSION = 9  # 2: track MusicBrainz IDs; 3: a release MusicBrainz matched is never cached as the tags' own;
# 4: the release group ID and the tag problems; 5: covers that can't be read; 6: mix folders; 7: no tag noise on a mix;
# 8: one artist tagged Various Artists; 9: compilations by the phone's rule


class HealthError(RuntimeError):
    pass


@dataclass
class Finding:
    kind: str  # one of KINDS
    severity: str  # "bad" or "warn"
    text: str  # one sentence for people
    missing: list = field(default_factory=list)  # missing_tracks: [{"disc", "track", "title"}] (title "" when unknown)
    folders: list = field(default_factory=list)  # duplicates: every folder holding the album, this one included
    # (empty for a song twice inside this one folder)
    verdict: str = ""  # a Low quality finding from Check quality's kept verdict: that verdict

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AlbumHealth:
    folder: str  # relative to the library, forward slashes
    artist: str
    album: str
    year: str = ""
    tracks: list = field(default_factory=list)  # [{"name", "disc", "track", "title", "format", "kbps", "bits",
    #   "rate", "length", "error"}], name relative to the album folder
    has_art: bool = False
    cover_px: int = 0  # the cover's shorter side in pixels, 0 when unknown or absent
    cover_file: str = ""  # the cover image beside the tracks ("cover.jpg"), "" when there is none
    cover_error: str = ""  # why the cover there can't be shown ("empty", "not an image", "too big"), "" when it can
    tracktotal: dict = field(default_factory=dict)  # disc -> the largest TRACKTOTAL the tags claim
    disctotal: int = 0
    mb_release_id: str = ""  # the release ID in the tags (MUSICBRAINZ_ALBUMID), "" when untagged
    mb_releasegroup_id: str = ""  # MUSICBRAINZ_RELEASEGROUPID (counts as matched on its own)
    tag_issues: list = field(default_factory=list)  # tagging.check_tags(others=False): sentences
    mb_match: str = ""  # the release the MusicBrainz comparison chose
    genre: str = ""
    date: str = ""
    findings: list = field(default_factory=list)  # [Finding]
    musicbrainz: str = ""  # what the MusicBrainz comparison said, when it ran
    mix: bool = False  # songs from several albums (a playlist or mix folder): `is_mix`
    mb_checked_at: float = 0.0  # when it ran (0: not yet, or it failed and must run again)
    signature: str = ""

    @property
    def kinds(self) -> set:
        return {f.kind for f in self.findings}

    @property
    def ok(self) -> bool:
        return not self.findings

    @property
    def to_fix(self) -> set:
        """The kinds of problem to fix: every finding but "Not matched to MusicBrainz", a note, not a fault. Matching has its own place in the report."""
        return {f.kind for f in self.findings if f.text != NO_MB}

    def missing(self) -> list:
        return [m for f in self.findings if f.kind == MISSING for m in f.missing]

    def place_of(self, f: Finding, shown=None) -> str:
        """Where a finding of this album is shown: `place`, except a duplicate pair's on any folder but its lead (the
        first of its folders in `shown`, the report's folders; all of them when None), which is PAIR."""
        if f.kind == DUPES and len(f.folders) > 1:
            lead = next((x for x in f.folders if shown is None or x in shown), self.folder)
            if lead != self.folder:
                return PAIR
        return place(f)

    def group_in(self, shown=None) -> str:
        """FIX, WORTH, or "" when the album has nothing counted (only More checks' findings, a pair shown on the
        other folder's row, or none)."""
        places = {self.place_of(f, shown) for f in self.findings}
        return FIX if FIX in places else WORTH if WORTH in places else ""

    @property
    def group(self) -> str:
        return self.group_in()

    def to_dict(self, tracks: bool = False, shown=None) -> dict:
        d = asdict(self if tracks else with_fields(self, tracks=[]))  # without copying every track only to drop them
        if not tracks:
            d.pop("tracks")
        d["track_count"] = len(self.tracks)
        d["kinds"] = sorted(self.kinds)
        d["to_fix"] = sorted(self.to_fix)
        for f, fd in zip(self.findings, d["findings"]):
            fd["place"] = self.place_of(f, shown)
        d["group"] = self.group_in(shown)
        d["lossless"] = sum(1 for t in self.tracks if not t["error"] and t["format"] in LOSSLESS)
        d["mb_ids"] = bool(self.mb_release_id or self.mb_releasegroup_id)
        d["formats"] = dict(Counter(describe(t) for t in self.tracks))
        # in <Artist>/<Album>, so Albums lists it; else a folder for Organize files
        d["in_layout"] = library_index.in_layout(self.folder)
        d["no_replaygain"] = self.no_replaygain
        return d

    @property
    def no_replaygain(self) -> int | None:
        """How many of the songs Even loudness can tag carry no ReplayGain album gain (tagging.RG_KEYS); None when a song was read
        before the check looked."""
        songs = [t for t in self.tracks if not t.get("error") and PurePosixPath(t["name"]).suffix.lower() in RG_EXTS]
        if any("replaygain" not in t for t in songs):
            return None
        return sum(1 for t in songs if t.get("replaygain") is False)

    @classmethod
    def from_dict(cls, data: dict) -> AlbumHealth:
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k != "findings"}
        known["tracktotal"] = {int(k): v for k, v in (known.get("tracktotal") or {}).items()}
        return cls(**known, findings=[Finding(**f) for f in data.get("findings", [])])


@dataclass
class HealthReport:
    root: str
    albums: list = field(default_factory=list)  # [AlbumHealth], every album checked, sorted by artist and album
    checked_at: float = 0.0
    musicbrainz: bool = False  # untagged albums were searched on MusicBrainz too
    mb_tags: bool = False  # albums with MusicBrainz IDs in their tags were compared with their release
    stopped: bool = False  # the check was cancelled: albums it didn't reach keep the last check or are left out
    total: int = 0  # albums in the library when it was checked (more than len(albums) after a stop)

    def counts(self) -> dict:
        # "healthy": nothing to fix; a note that the album isn't matched to MusicBrainz is counted apart (no_musicbrainz)
        out = {"albums": len(self.albums), "healthy": sum(1 for a in self.albums if not a.to_fix)}
        for k in KINDS:
            out[k] = sum(1 for a in self.albums if k in a.to_fix)
        for g, kinds in GROUPS.items():
            out[g] = sum(1 for a in self.albums if a.to_fix & set(kinds))
        out["no_musicbrainz"] = sum(1 for a in self.albums if not has_mb_ids(a))
        # what Health check's tab and summary count: albums in Fix these or Worth fixing (the service adds those with
        # damaged files); "severe" is Fix these alone
        shown = {a.folder for a in self.albums}
        out["attention"] = sum(1 for a in self.albums if a.group_in(shown))
        out["severe"] = sum(1 for a in self.albums if a.group_in(shown) == FIX)
        out["unsorted"] = sum(1 for a in self.albums if not library_index.in_layout(a.folder))
        return out

    def get(self, folder: str) -> AlbumHealth | None:
        return next((a for a in self.albums if a.folder == folder), None)

    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "checked_at": self.checked_at,
            "musicbrainz": self.musicbrainz,
            "mb_tags": self.mb_tags,
            "stopped": self.stopped,
            "total": self.total or len(self.albums),
            "counts": self.counts(),
            "albums": [a.to_dict(shown={x.folder for x in self.albums}) for a in self.albums],
        }


def place(f: Finding) -> str:
    """Where a finding is shown: FIX (a file that can't be read, or another format under the name), WORTH (cover, tags,
    missing songs, duplicates, and with QUALITY_IN_MAIN Check quality's firm verdicts), else MORE (Low quality, Not
    matched to MusicBrainz)."""
    if f.kind == QUALITY and (("can't be read" in f.text and f.severity == "bad") or MISNAMED_WORDS.search(f.text)):
        return FIX
    if f.kind in MAIN_KINDS and f.text != NO_MB:
        return WORTH
    if f.kind == QUALITY and QUALITY_IN_MAIN and f.verdict in MAIN_VERDICTS:
        return WORTH
    return MORE


# ---- reading an album --------------------------------------------------------------------------------------------


def describe(t: dict) -> str:
    fmt = t.get("format") or "?"
    if fmt in LOSSLESS and t.get("bits") and t.get("rate"):
        return f"{fmt} {t['bits']}/{t['rate'] / 1000:g}"
    if fmt in LOSSY and t.get("kbps"):
        return f"{fmt} {t['kbps']}"
    return fmt


# cover_files, COVER_STEM, IMAGE_EXTS: in tagging (the Albums list finds covers the same way)


def image_px(data: bytes) -> int:
    """The shorter side of an image in pixels, 0 when it can't be read. Only the header is parsed."""
    return image_check(data)[0]


def image_check(data) -> tuple:
    """For image bytes or a file: (shorter side in pixels, "" or why the image can't be shown: "empty", "not an image", or "too big" for one with
    more pixels than an image library will open, which players and phones choke on). Only the header is parsed."""
    from PIL import Image

    if not data:
        return 0, "empty"
    try:
        with Image.open(io.BytesIO(data) if isinstance(data, bytes) else data) as img:
            return min(img.size), ""
    except Image.DecompressionBombError:
        return 0, "too big"
    except Exception:
        return 0, "not an image"


def embedded_cover(path: Path) -> bytes | None:
    from .tagfile import front_cover

    return front_cover(path)


def _disc_of(folder: Path, path: Path) -> int:
    """The disc a file sits in from its folder ("CD2/01.flac" -> 2), 0 when it is directly in the album folder."""
    rel = path.relative_to(folder)
    for part in rel.parts[:-1]:
        m = DISC_DIR.search(part)
        if m:
            return int(m.group(1))
    return 0


# a mix's songs come from different albums by design: these say only that (tagging.check_tags' words)
_MIX_NOISE = re.compile(r"songs differ on the (album|album artist|date|year)\b|disc \d+: track numbers repeat", re.I)


def is_mix(albums: list) -> bool:
    """Songs from several albums in one folder, a playlist or a mix ("road trip/" with one song from each of seven
        albums), not one album with untidy tags: three or more album names (edition words and years aside, so
        "Overgrown" and "Overgrown (Explicit)" are one) and none of them on half the songs. Its track numbers are each
        song's place on its own album, so no songs are missing from it, and it's no copy of the albums it took from
    ."""
    named = [matching.cluster_key("", a)[1] for a in albums if a]
    named = [n for n in named if n]
    if not named:
        return False
    counts = Counter(named)
    return len(counts) >= 3 and counts.most_common(1)[0][1] * 2 < len(named)


def read_album(root: Path, folder: Path, files: list) -> AlbumHealth:
    """The offline facts of one album folder. Findings are worked out from them by local_findings."""
    rel = folder.relative_to(root).as_posix()
    raw, tracks = [], []
    for p in files:
        name = p.relative_to(folder).as_posix()
        if p.suffix.lower() in TAGGED:
            try:
                t = read_track(p)
            except Exception:  # one unreadable file must not hide the album
                t = {"path": str(p), "format": p.suffix.lstrip(".").upper(), "error": "unreadable"}
        else:
            t = {"format": p.suffix.lstrip(".").upper()}
        raw.append(t)
        disc_from_tag, total_from_tag = t.get("disc") or 0, t.get("tracktotal") or 0
        n_disc, n_track = number_from_name(name)
        tracks.append(
            {
                "name": name,
                "disc": disc_from_tag or _disc_of(folder, p) or n_disc or 1,
                "track": t.get("track") or n_track or 0,
                "title": t.get("title") or title_from_name(name),
                "format": t.get("format", "?"),
                "kbps": t.get("kbps") or 0,
                "bits": t.get("bits") or 0,
                "rate": t.get("rate") or 0,
                "length": t.get("length") or 0,
                "error": t.get("error", ""),
                "tracktotal": total_from_tag,
                "disctotal": t.get("disctotal") or 0,
                "has_art": bool(t.get("has_art")),
                "mb_recording_id": t.get("mb_recording_id", ""),
                "mb_track_id": t.get("mb_track_id", ""),
                "replaygain": t.get("replaygain"),
            }
        )
    parts = Path(rel).parts
    folder_artist = parts[0] if len(parts) > 1 else ""
    folder_album = parts[-1] if parts else ""
    year_m = YEAR_PREFIX.match(folder_album)  # "1999 - Album", the Year - Album layout
    if year_m:
        folder_album = folder_album[year_m.end() :]
    year_m = YEAR_SUFFIX.search(folder_album) or year_m
    artist = (
        matching.album_artist(
            [t.get("albumartist") for t in raw], [t.get("artist") for t in raw], any(t.get("compilation") for t in raw)
        )
        or folder_artist
    )
    album = (
        _majority([t.get("album") for t in raw])
        or clean_album_title(YEAR_SUFFIX.sub("", folder_album))
        or folder_album
        or LOOSE
    )
    mix = rel != "." and is_mix([t.get("album") for t in raw if not t.get("error")])
    if mix:  # a playlist's or mix's own name, not the album most of its songs happen to name
        album = clean_album_title(YEAR_SUFFIX.sub("", folder_album)) or folder_album
        songs = [t.get("albumartist") or t.get("artist") or "" for t in raw if not t.get("error")]
        artist = matching.VARIOUS_ARTISTS if matching.is_compilation(songs) else (matching.lead_artist(songs) or artist)
    if rel == ".":  # the songs straight in the music folder are no album, whatever most of them say
        artist, album = "", LOOSE
    date = _majority([str(t.get("date") or "") for t in raw])
    year = (re.match(r"\d{4}", date).group(0) if re.match(r"\d{4}", date) else "") or (
        year_m.group(1) if year_m else ""
    )

    covers = cover_files(folder)
    has_embedded = any(t["has_art"] for t in tracks)
    cover_px, cover_error = 0, ""
    if covers:
        try:
            cover_px, problem = image_check(covers[0].read_bytes())
        except OSError as exc:
            problem = f"can't be opened ({(exc.strerror or type(exc).__name__).lower()})"
        if problem:  # said even when the songs carry a good picture: the album page shows the file first
            cover_error = f"{covers[0].name}: {problem}"
    if has_embedded and not cover_px:
        first = next(p for p, t in zip(files, tracks) if t["has_art"])
        px, problem = image_check(embedded_cover(first) or b"")
        cover_px = px
        if problem and not covers:
            cover_error = f"the picture in the songs: {problem}"
    totals: dict = {}
    for t in tracks:
        if t["tracktotal"]:
            totals[t["disc"]] = max(totals.get(t["disc"], 0), t["tracktotal"])
    entry = AlbumHealth(
        folder=rel,
        artist=artist or "?",
        album=album,
        year=year,
        tracks=tracks,
        mix=mix,
        has_art=bool(covers) or has_embedded,
        cover_px=cover_px,
        cover_file=covers[0].name if covers else "",
        cover_error=cover_error,
        tracktotal=totals,
        disctotal=max([t["disctotal"] for t in tracks] or [0]),
        mb_release_id=_majority([t.get("mb_release_id") for t in raw]),
        mb_releasegroup_id=_majority([t.get("mb_releasegroup_id") for t in raw]),
        tag_issues=[
            i[:1].upper() + i[1:]
            for i in tagging.check_tags(folder, [t for t in raw if t.get("path")], others=False)
            if not (mix and _MIX_NOISE.match(i))
        ]
        + id3_only_issue(raw),
        genre=_majority([t.get("genre") for t in raw]),
        date=date,
        signature=signature(files + covers),
    )
    entry.findings = local_findings(entry)
    return entry


# ---- the checks ----------------------------------------------------------------------------------------------------


def _numbers_text(numbers: list) -> str:
    """[3, 4, 5, 9] -> '3-5, 9'"""
    out, run = [], []
    for n in sorted(numbers):
        if run and n == run[-1] + 1:
            run.append(n)
            continue
        if run:
            out.append(f"{run[0]}-{run[-1]}" if len(run) > 2 else ", ".join(map(str, run)))
        run = [n]
    if run:
        out.append(f"{run[0]}-{run[-1]}" if len(run) > 2 else ", ".join(map(str, run)))
    return ", ".join(out)


def missing_by_numbers(h: AlbumHealth) -> Finding | None:
    """Gaps in the track numbering, tracks past the last one up to TRACKTOTAL, and whole discs up to DISCTOTAL.
    Tracks with no number at all (neither a tag nor a leading number in the name) make the numbering unreliable, so
    such an album is not judged on it."""
    if not h.tracks or h.mix or h.folder == "." or any(not t["track"] for t in h.tracks):
        return None
    missing = []
    discs = sorted({t["disc"] for t in h.tracks})
    for disc in discs:
        numbers = {t["track"] for t in h.tracks if t["disc"] == disc}
        last = max(max(numbers), h.tracktotal.get(disc, 0))
        if last > 200:  # a catalogue number in the name, not a track number
            return None
        missing += [{"disc": disc, "track": n, "title": ""} for n in range(1, last + 1) if n not in numbers]
    gone_discs = [d for d in range(1, (h.disctotal or 0) + 1) if d not in discs] if h.disctotal <= 20 else []
    if not missing and not gone_discs:
        return None
    multi = len(discs) > 1 or h.disctotal > 1
    parts = []
    for disc in discs:
        nums = [m["track"] for m in missing if m["disc"] == disc]
        if nums:
            total = max(max(t["track"] for t in h.tracks if t["disc"] == disc), h.tracktotal.get(disc, 0))
            parts.append(
                (f"disc {disc}: " if multi else "") + f"track{'s' if len(nums) > 1 else ''} "
                f"{_numbers_text(nums)} of {total}"
            )
    if gone_discs:
        parts.append(f"disc{'s' if len(gone_discs) > 1 else ''} {_numbers_text(gone_discs)} of {h.disctotal}")
    return Finding(MISSING, "bad", "Missing " + "; ".join(parts), missing)


MISNAMED_WORDS = re.compile(r": [\w/-]+ data, \.\w+ name$")


def misnamed_text(name: str, error: str) -> str:
    """A file that's another format under its name, tersely:
    "Kite Song.flac: MP3 data, .flac name". `error` is tagging's "really an MP3 file named .flac (rename it .mp3)"
    or the damage check's "an MP3 named .flac"."""
    m = re.search(r"an? (\S+)(?: file)? named \.(\w+)", error)
    return f"{name}: {m.group(1)} data, .{m.group(2)} name" if m else f"{name}: {error}"


# a file's real format, as its first bytes say (tagging.sniff), against the format its name says; the extension each
# real format is renamed to (Tools › Health check, by problem)
EXT_FORMAT = {
    ".flac": "FLAC",
    ".mp3": "MP3",
    ".m4a": "M4A",
    ".ogg": "OGG",
    ".opus": "OGG",
    ".wav": "WAV",
    ".aiff": "AIFF",
    ".aif": "AIFF",
    ".wv": "WV",
    ".ape": "APE",
}
REAL_EXT = {
    "FLAC": ".flac",
    "MP3": ".mp3",
    "M4A": ".m4a",
    "OGG": ".ogg",
    "WAV": ".wav",
    "AIFF": ".aiff",
    "WV": ".wv",
    "APE": ".ape",
}


def misnamed_files(root: Path, folder: str) -> list:
    """The album's files whose first bytes are another format than their name says: [(path, real extension)]."""
    out = []
    for f in album_files(Path(root) / folder, Path(root)):
        said = EXT_FORMAT.get(f.suffix.lower())
        if not said:
            continue
        try:
            with open(f, "rb") as fh:
                real = tagging.sniff(fh.read(16))
        except OSError:
            continue
        if real and real != said and real in REAL_EXT:
            out.append((f, REAL_EXT[real]))
    return out


def fix_misnamed(root: Path, folders: list) -> dict:
    """Give each misnamed file in these album folders its real extension ("Kite Song.flac" holding MP3 data becomes
    "Kite Song.mp3"); the audio is untouched. A name already taken is left as it is and said. Returns {"renamed":
    [[old, new]] (library-relative), "failed": [words]}; `undo_misnamed` puts them back."""
    root = Path(root)
    renamed, failed = [], []
    for folder in folders:
        for f, ext in misnamed_files(root, folder):
            to = f.with_suffix(ext)
            if to.exists():
                failed.append(f"{to.name} already exists in {f.parent.name}")
                continue
            try:
                f.rename(to)
            except OSError as e:
                failed.append(f"{f.name}: {e.strerror or e}")
                continue
            renamed.append([f.relative_to(root).as_posix(), to.relative_to(root).as_posix()])
    return {"renamed": renamed, "failed": failed}


def undo_misnamed(root: Path, renamed: list) -> dict:
    """Put back renames `fix_misnamed` made: each [old, new] whose new name is still there and old name free."""
    root = Path(root)
    back, failed = [], []
    for old, new in renamed:
        a, b = root / old, root / new
        if not b.is_file() or a.exists() or not str(a.resolve()).startswith(str(root.resolve())):
            failed.append(f"{PurePosixPath(new).name} couldn't be named back")
            continue
        b.rename(a)
        back.append([new, old])
    return {"renamed": back, "failed": failed}


def quality_findings(h: AlbumHealth) -> list:
    out = []
    # another format under the name (an MP3 named .flac) is said as that, not as a file that can't be read
    misnamed = [t for t in h.tracks if t["error"] and t["error"].startswith("really a")]
    for t in misnamed:
        out.append(Finding(QUALITY, "warn", misnamed_text(PurePosixPath(t["name"]).name, t["error"])))
    broken = [t["name"] for t in h.tracks if t["error"] and t not in misnamed]
    if broken:
        out.append(
            Finding(
                QUALITY,
                "bad",
                f"{len(broken)} file{'s' if len(broken) > 1 else ''} can't be read "
                f"({PurePosixPath(broken[0]).name}{', ...' if len(broken) > 1 else ''})",
            )
        )
    readable = [t for t in h.tracks if not t["error"]]
    lossy = [t for t in readable if t["format"] in LOSSY]
    lossless = [t for t in readable if t["format"] in LOSSLESS]
    if lossy:
        kinds = Counter(t["format"] for t in lossy)
        rates = sorted(t["kbps"] for t in lossy if t["kbps"])
        low = [t for t in lossy if t["kbps"] and t["kbps"] < LOW_KBPS.get(t["format"], HIGH_MP3_KBPS)]
        what = ", ".join(f"{n} {fmt}" for fmt, n in kinds.most_common())
        rate = (
            (f" at {rates[0]} kbps" if rates[0] == rates[-1] else f" at {rates[0]}-{rates[-1]} kbps") if rates else ""
        )
        if lossless and h.folder != ".":  # loose songs aren't one album: mixed is no fault of theirs
            # the album page's words
            out.append(
                Finding(
                    QUALITY,
                    "bad" if low else "warn",
                    f"Mixed: {len(lossy)} compressed and {len(lossless)} lossless song{'s' if len(lossless) > 1 else ''}",
                )
            )
        else:
            out.append(Finding(QUALITY, "bad" if low else "warn", f"Compressed: {what}{rate}"))
    below_cd = [t for t in lossless if (t["bits"] and t["bits"] < 16) or (t["rate"] and t["rate"] < 44100)]
    if below_cd:
        t = below_cd[0]
        out.append(
            Finding(
                QUALITY,
                "warn",
                f"{len(below_cd)} lossless track{'s' if len(below_cd) > 1 else ''} below CD "
                f"quality ({t['bits']}-bit / {t['rate'] / 1000:g} kHz)",
            )
        )
    return out


def art_findings(h: AlbumHealth) -> list:
    if not h.has_art:
        return [Finding(ART, "bad", "No cover")]
    if h.cover_error:
        return [Finding(ART, "bad" if not h.cover_px else "warn", f"Cover can't be shown ({h.cover_error})")]
    if 0 < h.cover_px < MIN_COVER_PX:
        return [Finding(ART, "warn", f"Small cover ({h.cover_px} px)")]
    return []


def has_mb_ids(h: AlbumHealth) -> bool:
    """The album carries a MusicBrainz release or release group ID."""
    return bool(h.mb_release_id or h.mb_releasegroup_id)


def id3_only_issue(raw: list) -> list:
    """FLACs tagged only with ID3 (read as a fallback): most players show them untagged, so they want re-tagging."""
    n = sum(1 for t in raw if t.get("id3_only"))
    if not n:
        return []
    return [f"{n} FLAC file{'s' if n > 1 else ''} with ID3 tags only: save {'them' if n > 1 else 'it'} in Edit tags"]


def tag_findings(h: AlbumHealth) -> list:
    out = [] if has_mb_ids(h) or not h.tracks else [Finding(TAGS, "bad", NO_MB)]
    return out + [Finding(TAGS, "warn", text) for text in h.tag_issues]


def local_findings(h: AlbumHealth) -> list:
    out = tag_findings(h)
    gap = missing_by_numbers(h)
    if gap:
        out.append(gap)
    return out + quality_findings(h) + art_findings(h) + inner_duplicates(h)


# ---- duplicates ------------------------------------------------------------------------------------------------------


def quality_key(t: dict) -> tuple:
    """Higher is better: any readable lossless copy beats any lossy one; then the higher resolution (lossless) or
    bitrate (lossy). An unreadable file is worst of all."""
    if t.get("error"):
        return (0, 0, 0, 0)
    if t["format"] in LOSSLESS:
        return (2, t.get("bits") or 0, t.get("rate") or 0, 0)
    return (1, 0, 0, t.get("kbps") or 0)


def song_groups(albums: list) -> list:
    """The songs of one or more copies of an album: [[(AlbumHealth, track), ...] per song], in the first album's track
    order. Copies are the same song when their titles match. Inside one folder they must also have the same track
    number (when both have one), so an album's three different 'Interlude's stay three songs; across folders a title
    that occurs more than once in its own folder must match the number too."""
    groups = []
    for a in albums:
        repeats = Counter(matching.normalize(t["title"]) for t in a.tracks)
        for t in sorted_tracks(a):
            generic = repeats[matching.normalize(t["title"])] > 1
            numbered = bool(t["track"])
            home = None
            for g in groups:
                if not _title_matches(t["title"], g[0][1]["title"]):
                    continue
                mine = next((x[1] for x in g if x[0] is a), None)
                if mine is not None and matching.normalize(t["title"]) != matching.normalize(mine["title"]):
                    continue  # in one folder only the same title is the same song ("side a" isn't "side b")
                rep = mine or g[0][1]
                same_number = numbered and rep["track"] and (t["disc"], t["track"]) == (rep["disc"], rep["track"])
                if mine is not None:
                    if same_number or not (numbered and rep["track"]):
                        home = g
                        break
                    continue
                if not generic or same_number:
                    home = g
                    break
            if home is None:
                groups.append([(a, t)])
            else:
                home.append((a, t))
    return groups


def inner_duplicates(h: AlbumHealth) -> list:
    twice = [g for g in song_groups([h]) if sum(not t.get("error") for _, t in g) > 1]  # unreadable files aren't copies
    if not twice:
        return []
    first = twice[0]
    kinds = " and ".join(sorted({describe(t) for _, t in first}))
    return [
        Finding(
            DUPES,
            "warn",
            f"{len(twice)} song{'s' if len(twice) > 1 else ''} twice in this folder "
            f"(“{first[0][1]['title']}”: {kinds})",
        )
    ]


def duplicate_albums(albums: list) -> list:
    """[[AlbumHealth, ...]] of two or more folders holding the same album (edition words such as 'Deluxe' or
    'Remastered' and years are ignored, so a deluxe copy counts; its extra songs are kept by a merge)."""
    by_key: dict = {}
    for a in albums:
        if a.album and a.artist and a.artist != "?" and not a.mix:
            by_key.setdefault(matching.cluster_key(a.artist, a.album), []).append(a)
    return [g for k, g in by_key.items() if len(g) > 1 and all(k)]


def mark_duplicates(report: HealthReport) -> None:
    """Add a duplicates Finding to every album that is also in another folder (and drop stale ones)."""
    for a in report.albums:
        a.findings = [f for f in a.findings if not (f.kind == DUPES and f.folders)]
    for group in duplicate_albums(report.albums):
        folders = [a.folder for a in group]
        for a in group:
            others = [o for o in group if o is not a]
            if not any(len({id(x) for x, _ in g}) > 1 for g in song_groups([a, *others])):
                # no song in two places: one album split across folders, not two copies of it
                a.findings.append(
                    Finding(
                        DUPES,
                        "warn",
                        "The rest of this album is in "
                        + "; ".join(_where(o) for o in others)
                        + " (no song is in both)",
                        folders=folders,
                    )
                )
                continue
            a.findings.append(
                Finding(
                    DUPES,
                    "warn",
                    "Also in " + "; ".join(f"{_where(o)} ({_format_summary(o)})" for o in others),
                    folders=folders,
                )
            )


def _where(a: AlbumHealth) -> str:
    """An album's folder in words: "the music folder itself" for the songs straight in it, never "."."""
    return "the music folder itself" if a.folder == "." else a.folder


def _format_summary(a: AlbumHealth) -> str:
    """ "10 FLAC 16/44.1", "3 MP3 157–158 kbps": a lossy format's bit rates within ±2 kbps are one."""
    formats, rates = Counter(), {}
    for t in a.tracks:
        if t.get("format") in LOSSY and t.get("kbps"):
            rates.setdefault(t["format"], []).append(t["kbps"])
        else:
            formats[describe(t)] += 1
    for fmt, kbps in rates.items():
        group: list = []
        for r in sorted(kbps) + [None]:
            if r is not None and (not group or r - group[0] <= 4):
                group.append(r)
                continue
            lo, hi = group[0], group[-1]
            formats[f"{fmt} {lo if lo == hi else f'{lo}–{hi}'} kbps"] += len(group)
            group = [r]
    return ", ".join(f"{n} {f}" for f, n in formats.most_common(2)) or "no audio"


# ---- MusicBrainz: which songs the album should have ----------------------------------------------------------------


def _title_matches(a: str, b: str) -> bool:
    return bool(a and b) and matching.similar(a, b, TITLE_MATCH)


def _same_track(local: dict, theirs: tuple) -> bool:
    """A file and a release track (mb.release_tracks' tuple) are the same song: the same release-track or recording
    ID when both are known, else the same title."""
    title, _secs, track_id, recording_id, _artist = theirs
    if local.get("mb_track_id") and track_id and local["mb_track_id"] == track_id:
        return True
    if local.get("mb_recording_id") and recording_id and local["mb_recording_id"] == recording_id:
        return True
    return _title_matches(local.get("title", ""), title)


def _covered(local: list, flat: list) -> bool:
    """Every song that is here is on the release (one title may differ in an album of five or more, which a remaster
    note or a typo in a tag easily causes)."""
    found = sum(1 for t in local if any(_same_track(t, x) for x in flat))
    return found == len(local) or (len(local) >= 5 and found >= len(local) - 1)


def _release_count(r: dict) -> int:
    return r.get("track-count") or sum(m.get("track-count", 0) for m in r.get("media", [])) or 0


def has_mb_tags(h: AlbumHealth) -> bool:
    """The files carry MusicBrainz IDs (as Picard writes them): the album's release, release tracks or recordings."""
    return bool(h.mb_release_id) or any(t.get("mb_track_id") or t.get("mb_recording_id") for t in h.tracks)


def candidate_releases(mb_client, h: AlbumHealth, *, tags: bool = True, search: bool = True, skip=()) -> list:
    """[(release id, exact)] to try, best first. With `tags`, the releases the tags lead to: the album's release ID and
    the release a release-track ID belongs to (exact), then the releases the tagged recordings are on. With `search`,
    the releases whose name is like the album's (loosely: a release only counts later if it holds the songs that are
    here) and, when that finds nothing, the releases that a few of the songs, searched by title, are on. IDs in
    `skip` (tried already) are left out."""
    from . import musicbrainz as mb

    out, seen = [], set(skip)

    def add(rid, exact=False):
        if rid and rid not in seen:
            seen.add(rid)
            out.append((rid, exact))

    if tags:
        add(h.mb_release_id, True)
        for tid in list(dict.fromkeys(t["mb_track_id"] for t in h.tracks if t.get("mb_track_id")))[:2]:
            for r in mb_client.releases_with_track(tid):
                add(r.get("id"), True)
    if search and hasattr(mb_client, "discid"):
        # the CD it was ripped from, by its track lengths (cdcheck.py): the pressing whatever the tags say
        from .cdcheck import musicbrainz_releases, toc_from_lengths

        toc = toc_from_lengths(h.tracks)
        if toc is not None:
            try:
                for rid, _exact in musicbrainz_releases(mb_client, toc)[:4]:
                    add(rid)
            except Exception:  # MusicBrainz down: the other ways of finding the release still run
                pass
    scored: dict = {}  # release id -> [hits, release dict]

    def consider(r: dict, weight: int = 1) -> None:
        if r.get("id") and r["id"] not in seen:
            entry = scored.setdefault(r["id"], [0, r])
            entry[0] += weight

    tracks = sorted_tracks(h)
    recordings = list(dict.fromkeys(t["mb_recording_id"] for t in tracks if t.get("mb_recording_id")))
    for rid in (
        [recordings[i] for i in sorted({0, len(recordings) // 2, len(recordings) - 1})] if recordings and tags else []
    ):
        for r in mb_client.recording_releases(rid):
            consider(r, 2)
    names = [h.album] if search else []
    base = re.split(r"\s+[-–—:]\s+|:\s+", h.album, maxsplit=1)[0].strip()
    if base and base.casefold() != h.album.casefold() and len(base) >= 3:
        names.append(base)  # "Kind of Blue - 50th Anniversary": the plain album is wanted too
    for r in [r for name in names for r in mb_client.search_releases(h.artist, name, limit=15)]:
        artist_ok = matching.similarity(h.artist, mb.credit_name(r.get("artist-credit") or [])) >= 0.7
        title = r.get("title", "")
        if artist_ok and (
            matching.similarity(h.album, title) >= 0.6
            or matching.containment(h.album, title) >= 0.8
            or matching.containment(title, h.album) >= 0.8
        ):  # "Kind of Blue - 50th Anniversary"
            consider(r)
    if not scored and search:
        titled = [t["title"] for t in tracks if t["title"]]
        for title in list(dict.fromkeys(titled[i] for i in sorted({0, len(titled) // 2})))[:2]:
            for rec in mb_client.search_recordings(h.artist, title, limit=10):
                for r in rec.get("releases", []):
                    consider(r)

    def rank(item):
        hits, r = item
        group = r.get("release-group") or {}
        return (
            -hits,
            matching.similarity(h.album, r.get("title", "")) < 0.6,
            (group.get("primary-type") or "Album").lower() != "album",
            (r.get("status") or "official").lower() != "official",
            _release_count(r) or 999,
        )

    tried = set()
    for _hits, r in sorted(scored.values(), key=rank):
        shape = (_release_count(r), matching.normalize(r.get("title", "")))
        if shape in tried and shape[0]:  # the same tracklist pressed again: one lookup is enough
            continue
        tried.add(shape)
        add(r["id"])
    return out


def compare_musicbrainz(mb_client, h: AlbumHealth, lookups: int = 5, search: bool = True) -> Finding | None:
    """The album's MusicBrainz release, and which of its songs are not in the folder. Releases are found by the
    MusicBrainz IDs in the tags when there are any (so an album named a little differently from MusicBrainz is still
    found), else by a loose name search or by its songs' titles; a release counts only if it holds every song that is
    here. The tags' own release wins; otherwise the smallest such release (the standard edition you have, not the
    deluxe one with bonus tracks). The releases the tags lead to are tried first, a lookup or two each; MusicBrainz is
    searched by name and titles only when they do not fit and `search` allows it. Sets h.musicbrainz to what happened.
    Returns a missing_tracks Finding, or None when nothing is missing or no release fits."""
    from . import musicbrainz as mb

    local = [t for t in h.tracks if t["title"] or t.get("mb_recording_id") or t.get("mb_track_id")]
    if not local:
        h.musicbrainz = "no track titles or IDs to compare"
        h.mb_checked_at = time.time()
        return None
    fits, candidates = [], []

    def try_releases(batch):
        for rid, exact in batch:
            release = mb_client.release(rid)
            flat = [
                (d, i, t) for d, tracks in enumerate(mb.release_tracks(release), 1) for i, t in enumerate(tracks, 1)
            ]
            if flat and _covered(local, [x for _, _, x in flat]):
                fits.append((not exact, len(flat), release, flat))

    try:
        if h.mb_release_id:  # the album's own release, from its tags: one lookup
            candidates = [(h.mb_release_id, True)]
            try_releases(candidates)
        if not fits and has_mb_tags(h):  # the releases its track and recording IDs lead to
            more = candidate_releases(mb_client, h, search=False, skip=[rid for rid, _ in candidates])
            candidates += more
            try_releases(more[:lookups])
        if not fits and search:
            more = candidate_releases(mb_client, h, tags=not candidates, skip=[rid for rid, _ in candidates])
            candidates += more
            try_releases(more[:lookups])
    except mb.MBError as exc:
        h.musicbrainz = f"MusicBrainz: {exc}"
        h.mb_checked_at = 0.0  # asked again next time
        return None
    if not fits:
        h.musicbrainz = (
            "no MusicBrainz release has every song that is here" if candidates else "not found on MusicBrainz"
        )
        h.mb_checked_at = time.time()
        return None
    _, _, release, flat = min(fits, key=lambda f: (f[0], f[1]))
    name = (
        f"{release.get('title', '')} ({release.get('date', '')[:4] or 'undated'}"
        f"{', ' + release.get('country') if release.get('country') else ''}, {len(flat)} tracks)"
    )
    absent = [{"disc": d, "track": i, "title": x[0]} for d, i, x in flat if not any(_same_track(t, x) for t in local)]
    h.mb_match = release.get("id", "")
    h.mb_checked_at = time.time()
    if not absent:
        h.musicbrainz = f"complete: every song of {name}"
        return None
    h.musicbrainz = f"compared with {name}"
    shown = ", ".join(f"\u201c{m['title']}\u201d" for m in absent[:4]) + (", ..." if len(absent) > 4 else "")
    return Finding(MISSING, "bad", f"Missing {len(absent)} of {len(flat)} songs: {shown}", absent)


def apply_musicbrainz(mb_client, h: AlbumHealth, search: bool = True) -> None:
    """Replace the numbering guess with MusicBrainz's answer when a release fits: it names the missing songs, and an
    album it calls complete is not flagged for odd numbering (that is a tag problem, shown in Library)."""
    _use_musicbrainz(h, compare_musicbrainz(mb_client, h, search=search))


def _use_musicbrainz(h: AlbumHealth, found: Finding | None) -> None:
    if found is not None or h.musicbrainz.startswith("complete"):
        h.findings = [f for f in h.findings if f.kind != MISSING] + ([found] if found else [])
        h.findings.sort(key=lambda f: KINDS.index(f.kind))


def _mb_missing(h: AlbumHealth) -> dict | None:
    """The missing-songs finding MusicBrainz made, to keep with the album's facts."""
    if not h.musicbrainz.startswith("compared with"):
        return None
    return next((f.to_dict() for f in h.findings if f.kind == MISSING), None)


def _restore_musicbrainz(h: AlbumHealth, old: dict) -> None:
    """What MusicBrainz said last time (kept in the cache), as if it had been asked now."""
    h.musicbrainz, h.mb_match, h.mb_checked_at = (
        old.get("musicbrainz", ""),
        old.get("mb_match", ""),
        old.get("mb_checked_at", 0.0),
    )
    missing = old.get("mb_missing")
    _use_musicbrainz(h, Finding(**missing) if missing else None)


def _forget_musicbrainz(h: AlbumHealth) -> None:
    h.musicbrainz, h.mb_match, h.mb_checked_at = "", "", 0.0


# ---- the whole library -----------------------------------------------------------------------------------------------


def cache_path(root: Path, volume: tuple | None = None) -> Path:
    """The health check's cache, filed under the library's drive (library_index.cache_path); `volume` is the drive
    remembered for it, for when it isn't plugged in."""
    return library_index.cache_path(root, volume, prefix="health-")


def _read_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") == CACHE_VERSION and isinstance(data.get("albums"), list):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def _load_cache(path: Path) -> dict:
    try:
        return {a["folder"]: a for a in _read_cache(path).get("albums", [])}
    except (KeyError, TypeError):
        return {}


def save_report(report: HealthReport, cache: Path) -> None:
    """Keep the report's facts, and what MusicBrainz said, for the next check and for load_report."""
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        facts = [{**asdict(a), "findings": [], "mb_missing": _mb_missing(a)} for a in report.albums]
        tmp.write_text(
            json.dumps(
                {
                    "version": CACHE_VERSION,
                    "root": report.root,
                    "checked_at": report.checked_at,
                    "musicbrainz": report.musicbrainz,
                    "mb_tags": report.mb_tags,
                    "stopped": report.stopped,
                    "total": report.total,
                    "albums": facts,
                }
            ),
            encoding="utf-8",
        )
        os.replace(tmp, cache)
    except OSError:
        pass


def load_report(root: Path, cache: Path | None = None) -> HealthReport | None:
    """The last check of the library, from its cache alone (nothing on the drive is read, so it works with the drive
    unplugged); None when it has never been checked."""
    cache = cache or cache_path(Path(root).expanduser())
    data = _read_cache(cache)
    if not data:
        return None
    try:
        checked_at = float(data.get("checked_at") or cache.stat().st_mtime)
        report = HealthReport(
            root=str(root),
            checked_at=checked_at,
            musicbrainz=bool(data.get("musicbrainz")),
            mb_tags=bool(data.get("mb_tags")),
            stopped=bool(data.get("stopped")),
            total=int(data.get("total") or 0),
        )
        for a in data["albums"]:
            entry = AlbumHealth.from_dict({k: v for k, v in a.items() if k != "findings"})
            entry.findings = local_findings(entry)
            if entry.musicbrainz:
                _restore_musicbrainz(entry, a)
            report.albums.append(entry)
    except (OSError, KeyError, TypeError, ValueError):
        return None
    report.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
    mark_duplicates(report)
    return report


def scan(
    root: Path,
    *,
    mb_client=None,
    search_untagged: bool = False,
    cache: Path | None = None,
    use_cache: bool = True,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> HealthReport:
    """Check every album in the library. With `mb_client`, every album whose files carry MusicBrainz IDs is compared
    with its release (a lookup or two, cached for a week), and with `search_untagged` the albums without them too,
    by searching MusicBrainz for their name and songs (slower)."""
    root = Path(root).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder")
    legacy = None if cache else library_index.legacy_cache_path(root, prefix="health-")
    cache = cache or cache_path(root)
    known = (_load_cache(cache) or (_load_cache(legacy) if legacy and legacy != cache else {})) if use_cache else {}
    folders = album_folders(root)
    report = HealthReport(
        root=str(root),
        checked_at=time.time(),
        musicbrainz=mb_client is not None and search_untagged,
        mb_tags=mb_client is not None,
        total=len(folders),
    )
    sigs, refresh = {}, set()
    for folder, files in folders:
        old = known.get(folder.relative_to(root).as_posix())
        sigs[folder] = unchanged(old.get("signature"), files + cover_files(folder)) if old else None
        if sigs[folder] and AlbumHealth.from_dict(old).no_replaygain is None:
            # read before ReplayGain was looked at: its tags read again, once; what MusicBrainz said stands
            sigs[folder] = None
            refresh.add(folder)
    # the albums to read again (all of them, the first time) are read in several processes first
    to_read = [(root, folder, files) for folder, files in folders if not sigs[folder]]
    read = {}

    def done(j: int, h: AlbumHealth) -> None:
        read[to_read[j][1]] = h
        if progress is not None:
            progress(
                {"stage": "health", "index": len(read), "total": len(folders), "folder": h.folder, "step": "reading"}
            )

    # Cancelled, the check keeps what it has: the albums read so far and, for the rest, the last check's facts where the
    # files haven't changed; albums neither read nor checked before are left out until the next check, which then starts
    # from here. No MusicBrainz after a stop.
    try:
        parallel.run(read_album, to_read, done=done, cancel=cancel)
    except Cancelled:
        report.stopped = True
    for i, (folder, _files) in enumerate(folders, 1):
        if not report.stopped and cancel is not None and cancel():
            report.stopped = True
        rel = folder.relative_to(root).as_posix()
        old = known.get(rel)
        now = sigs[folder]
        if report.stopped and not now and folder not in read:
            continue
        if now:
            entry = AlbumHealth.from_dict({k: v for k, v in old.items() if k != "findings"})
            entry.signature = now
            entry.findings = local_findings(entry)  # the checks may have changed since; the facts have not
            _forget_musicbrainz(entry)
        else:
            entry, old = read[folder], (old if folder in refresh else None)
        compare = not report.stopped and mb_client is not None and (search_untagged or has_mb_tags(entry))
        fresh = (
            compare
            and old is not None
            and old.get("musicbrainz")
            and time.time() - float(old.get("mb_checked_at") or 0) < MB_FRESH
        )
        if progress is not None:
            progress(
                {
                    "stage": "health",
                    "index": i,
                    "total": len(folders),
                    "folder": rel,
                    "step": "MusicBrainz" if compare and not fresh else "reading",
                }
            )
        if fresh or (report.stopped and old is not None and old.get("musicbrainz")):
            _restore_musicbrainz(entry, old)
        elif compare:
            apply_musicbrainz(mb_client, entry)
        report.albums.append(entry)
    report.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
    mark_duplicates(report)
    save_report(report, cache)
    return report


def check_one(root: Path, rel: str, mb_client=None, search_untagged: bool = False) -> AlbumHealth:
    """Check one album folder again (after a fix), without reading the rest of the library."""
    from . import folders as music_folders

    root, sub = music_folders.locate(Path(root).expanduser(), rel)  # an "Also read" folder's album: its own folder
    folder = (root / sub).resolve()
    if not folder.is_relative_to(root.resolve()) or not folder.is_dir():
        raise HealthError(f"no album folder {rel!r} in the library")
    files = album_files(folder, root.resolve())
    entry = read_album(root.resolve(), folder, files)
    entry.folder = rel
    if mb_client is not None and (search_untagged or has_mb_tags(entry)):
        apply_musicbrainz(mb_client, entry)
    return entry


# what the quality check found, in Health check (service._noted_verdicts; decide.album_quality's verdicts), in the words
# every screen uses (decide.note; qualityNote in ui.js: "Made from an MP3 file: sound stops at 16.7 kHz"), so they
# never disagree. VERDICT_WORDS are their heads.
VERDICT_WORDS = {"lossy_source": "Made from", "padded": "Upscaled from 16-bit"}


def verdict_text(q: dict) -> str:
    return decide.note(q)


def with_verdicts(report: HealthReport, verdicts: dict) -> HealthReport:
    """The report with a Low quality finding for each album Check quality found less than its files say
    ({folder: verdict}); the report itself (kept and cached) is left as it is."""
    if not verdicts:
        return report
    albums = []
    for a in report.albums:
        q = verdicts.get(a.folder)
        if q and q.get("verdict") in VERDICT_WORDS and decide.stated(q):
            a = with_fields(a, findings=[*a.findings, Finding(QUALITY, "warn", verdict_text(q), verdict=q["verdict"])])
        albums.append(a)
    return with_fields(report, albums=albums)


# ---- what each thing Health check shows means, and what fixes it, said on the page itself: one short line each, shown
# as bullets.
ABOUT = {
    "fix": "Files that won't play as they were saved.",
    "worth": "Missing songs, covers and tags, duplicates, and albums that aren't the quality their files claim.",
    "low_quality": "What the files are, not a fault in them.",
    "not_matched": "No MusicBrainz release ID in the songs.",
    "damage_check": "Each FLAC is decoded and compared with the checksum it was saved with; a failure is re-tested "
    "with flac and FFmpeg before it's listed.",
    "damaged": "Doesn't decode to the audio it was saved with: a click, noise or a short gap where it's damaged.",
    "damaged_fix": "Replace it from a backup, the CD or the shop. Copying won't mend it.",
    "damaged_unplaced": "Decodes cleanly, so the damage can't be placed.",
    "misnamed": "Another format under a .flac name: not lossless, and some players won't open it.",
    "misnamed_fix": "Rename it to its real extension, or replace it with a lossless copy.",
    "same_files": "Byte-for-byte the same file in two places. The copy in its Artist/Album folder stays; the rest go "
    "to the Trash, with Undo.",
    "clipping": "Flat tops at the peak in Scan audio's excerpts: made so in mastering. Another pressing may be cleaner.",
    "replaygain": "No ReplayGain tags: these songs play at their own loudness. Even loudness adds the tags; the audio "
    "isn't changed.",
}


def explain(f: dict) -> dict:
    """{"means", "fix"} for one of the report's findings (a Finding as a dict): one short line each."""
    kind, text, verdict = f.get("kind", ""), f.get("text", ""), f.get("verdict", "")
    low = text.lower()
    say = lambda means, fix: {"means": means, "fix": fix}  # noqa: E731
    if verdict == "lossy_source":
        return say(
            "A compressing codec's frame grid is in the audio: it was made from a compressed file.",
            "Replace it with a lossless copy. The Audio report shows each song's evidence.",
        )
    if verdict == "padded":
        return say("24-bit files holding 16-bit audio. Nothing is lost.", "A real 24-bit copy.")
    if kind == ART:
        if low.startswith("no cover"):
            return say("Players show a blank square.", "Find covers, or Upload cover.")
        if low.startswith("small cover"):
            return say(f"Under {MIN_COVER_PX} px: soft on a tablet or TV.", "Find covers looks for a larger one.")
        return say("The image is damaged or in a format players can't show.", "Find covers, or Upload cover.")
    if kind == TAGS:
        if text == NO_MB:
            return say("Missing songs can't be checked, nor tags and covers looked up.", "Match on MusicBrainz.")
        if "id3 tags only" in low:
            return say("Most players don't read ID3 in a FLAC, so the songs show untagged.", "Save them in Edit tags.")
        if "is various artists" in low:
            return say("Players list it under Various Artists, not its artist.", "Edit tags: set the album artist.")
        if "differ" in low or "no album artist" in low:
            return say("Players split the album in two or more.", "Edit tags makes the songs agree.")
        if "track numbers repeat" in low or "no track" in low:
            return say("Songs play out of order, or one looks missing.", "Edit tags numbers them from MusicBrainz.")
        if ".cue sheet" in low:
            return say(
                "Most players ignore it; some list the album twice.", "None needed while the songs are separate files."
            )
        return say("Players show or sort these songs wrongly.", "Edit tags fills them from MusicBrainz.")
    if kind == MISSING:
        return say("The album is incomplete.", "Add them, or pick the right edition in Edit tags.")
    if kind == DUPES:
        if "twice in this folder" in low:
            return say("The song plays twice.", "Delete the extra file.")
        if low.startswith("the rest of this album"):
            return say("The album shows as more than one.", "Review merge moves it into one folder.")
        return say("The same album is in more than one folder.", "Review merge keeps the better copy of each song.")
    if kind == QUALITY:
        if low.startswith("compressed"):
            return say(
                f"Lossy files. Low bit rate: under {HIGH_MP3_KBPS} kbps MP3, {LOW_KBPS['AAC']} kbps AAC.",
                "A lossless copy.",
            )
        if low.startswith("mixed"):
            return say("Quality changes from song to song.", "Replace the compressed songs with lossless ones.")
        if "below cd" in low:
            return say("Lossless, under CD resolution (16-bit, 44.1 kHz).", "None needed if it's the only release.")
        if "can't be read" in low:
            return say("No player opens them.", "Replace them from another copy.")
        if MISNAMED_WORDS.search(text):
            return say(ABOUT["misnamed"], ABOUT["misnamed_fix"])
    return say("", "")


def set_aside(report: HealthReport, approved: set) -> tuple:
    """(the report with the albums approved as they are counted as fine, those albums as they were). An approved
    album keeps only its note that it isn't matched to MusicBrainz (a note, not a fault), so it leaves every list and
    count but Not matched; the report itself (kept and cached) is left as it is."""
    if not approved:
        return report, []
    albums, kept = [], []
    for a in report.albums:
        if a.folder in approved and a.to_fix:
            kept.append(a)
            a = with_fields(a, findings=[f for f in a.findings if f.text == NO_MB])
        albums.append(a)
    return with_fields(report, albums=albums), kept


def without_quality_notes(report: HealthReport) -> HealthReport:
    """The report without the Low quality notes (compressed, mixed, below CD, Check quality's verdicts): they are
    shown only with the quality check on. Damage (files that can't be read, another format under the name) stays;
    the report itself (kept and cached) is left as it is."""
    albums = [
        with_fields(a, findings=[f for f in a.findings if not (f.kind == QUALITY and place(f) == MORE)])
        if any(f.kind == QUALITY and place(f) == MORE for f in a.findings)
        else a
        for a in report.albums
    ]
    return with_fields(report, albums=albums)


def brief(h: AlbumHealth, quality: bool = True) -> list:
    """The album's problems in a few words each, for the one-time note on a new album: ["no cover", "missing songs"].
    Low quality notes only with `quality` (the quality check is on)."""
    out = []
    for f in h.findings:
        if f.kind == QUALITY and not quality and place(f) == MORE:
            continue
        if f.kind == TAGS:
            word = "not matched to MusicBrainz" if f.text == NO_MB else "tag problems"
        elif f.kind == MISSING:
            word = "missing songs"
        elif f.kind == QUALITY:
            word = (
                "unreadable files"
                if "can't be read" in f.text
                else "below CD quality"
                if "below CD" in f.text
                else "a file under the wrong name"
                if " named ." in f.text
                else "not what its files say"
                if f.text.startswith(tuple(VERDICT_WORDS.values()))
                else "compressed"
            )
        elif f.kind == ART:
            word = "no cover" if f.severity == "bad" else "small cover"
        else:
            word = "already in the library" if f.folders else "songs twice"
        if word not in out:
            out.append(word)
    return out


# ---- file names and folders, in the album's own style ------------------------------------------------------------

STYLE = re.compile(r"^(?P<disc>\d{1,2}-)?(?P<num>\d{1,3})(?P<sep>\s*-\s*|\.\s*|\s+|_)")


def track_name(existing: list, disc: int, track: int, title: str, ext: str, multi_disc: bool) -> str:
    """A file name in the style the album already uses ('01 - Title', '01. Title', '1-01 Title', '01 Title')."""
    styles = Counter()
    for name in existing:
        m = STYLE.match(PurePosixPath(name).name)
        if m:
            styles[(bool(m.group("disc")), len(m.group("num")), m.group("sep"))] += 1
    with_disc, width, sep = styles.most_common(1)[0][0] if styles else (multi_disc, 2, " - ")
    number = (f"{disc}-" if with_disc else "") + str(track).zfill(width)
    return f"{number}{sep}{file_component(title) or 'Track'}{ext.lower()}"


def _target_dir(folder: Path, h: AlbumHealth, disc: int) -> Path:
    """Where a track of this disc goes: beside the disc's other tracks (a CD2/ folder, say), else the album folder."""
    dirs = Counter(str(PurePosixPath(t["name"]).parent) for t in h.tracks if t["disc"] == disc)
    if dirs:
        return folder / dirs.most_common(1)[0][0]
    sub = Counter(str(PurePosixPath(t["name"]).parent) for t in h.tracks)
    if len(sub) > 1 or (sub and "." not in sub):  # the album keeps each disc in its own folder
        return folder / f"CD{disc}"
    return folder


def _is_png(data: bytes) -> bool:
    return data[:8] == b"\x89PNG\r\n\x1a\n"


def save_cover(root: Path, h: AlbumHealth, data: bytes, *, replace: bool = False, trash: Path | None = None) -> dict:
    """Write the cover as cover.jpg (or cover.png) beside the tracks. An album that already has a cover is refused
    unless `replace`: then its cover files go to the Trash first (with a copy of the embedded cover, if any), the new
    one is written, and tracks that carried an embedded cover get the new one embedded instead (only their picture
    changes). Returns {"written", "trash", "embedded"}."""
    from . import folders as music_folders

    root, sub = music_folders.locate(Path(root).expanduser(), h.folder)
    root = root.resolve()
    folder = (root / sub).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        raise HealthError(f"no album folder {h.folder!r} in the library")
    if not image_px(data):
        raise HealthError("that is not an image that can be read")
    old_files = cover_files(folder)
    embedded = [folder / t["name"] for t in h.tracks if t.get("has_art") and (folder / t["name"]).is_file()]
    if (old_files or embedded) and not replace:
        raise HealthError(f"{h.folder} already has a cover; it was left alone")
    trash_dir = None
    if old_files or embedded:
        trash_dir = _trash_place(folder, root, trash, "cover replaced")
        trash_dir.mkdir(parents=True, exist_ok=True)
        for f in old_files:
            shutil.move(str(f), str(trash_dir / f.name))
        if embedded:
            old = embedded_cover(embedded[0])
            if old:
                (trash_dir / ("embedded cover.png" if _is_png(old) else "embedded cover.jpg")).write_bytes(old)
    target = folder / ("cover.png" if _is_png(data) else "cover.jpg")
    tmp = folder / f".{target.name}.libmn-tmp"
    tmp.write_bytes(data)
    os.replace(tmp, target)
    done = 0
    if embedded:
        from .tagging import prepare_cover

        picture = prepare_cover(data)
        for path in embedded:
            if embed_cover(path, picture):
                done += 1
    return {"written": target.name, "trash": str(trash_dir) if trash_dir else "", "embedded": done}


def embed_cover(path: Path, picture: tuple) -> bool:
    """Swap the embedded front cover of one FLAC or MP3 for `picture` (tagging.prepare_cover's tuple). Nothing else in
    the file changes. False for a format that is not handled."""
    data, mime, width, height = picture
    from . import tagfile

    if path.suffix.lower() == ".flac":
        audio = tagfile.FlacFile(path)
        audio.clear_pictures()
        audio.add_picture(tagfile.Picture(data, mime, 3, "Front cover", width, height, 24))
        audio.save()
        return True
    if path.suffix.lower() == ".mp3":
        id3 = tagfile.ID3(path)
        id3.delall("APIC")
        id3.add(tagfile.apic_frame(data, mime))
        id3.save(path)
        return True
    return False


def sorted_tracks(h: AlbumHealth) -> list:
    return sorted(h.tracks, key=lambda t: (t["disc"], t["track"], natural_key(t["name"])))


# ---- merging duplicates: the best copy of every song in one folder ----------------------------------------------------


def _copy(a: AlbumHealth, t: dict) -> dict:
    return {"folder": a.folder, "name": t["name"], "format": describe(t), "quality": list(quality_key(t))}


def _merge_target(albums: list) -> AlbumHealth:
    """The copy whose folder the album stays in: one in the library's <Artist>/<Album> layout when there is one, then the one with the most lossless
    songs, the most songs, a cover."""
    return max(
        albums,
        key=lambda a: (
            library_index.in_layout(a.folder),
            sum(1 for t in a.tracks if t["format"] in LOSSLESS and not t["error"]),
            len(a.tracks),
            a.has_art,
            -len(a.folder),
        ),
    )


# what a merge carries into the album folder besides songs (a cover, a booklet, a rip's log); anything else in a copy's
# folder (a zip, an unfinished download, another album's songs) is left where it is
ALBUM_EXTRAS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".pdf",
    ".cue",
    ".log",
    ".txt",
    ".nfo",
    ".m3u",
    ".m3u8",
    ".accurip",
    ".md5",
    ".sfv",
    ".ffp",
    ".lrc",
}


def _real_ext(path: Path) -> str:
    """The extension a file's first bytes call for when its name says another format ("Kite Song.flac" holding MP3
    data: ".mp3"); "" when the name is right."""
    said = EXT_FORMAT.get(path.suffix.lower())
    if not said:
        return ""
    try:
        with open(path, "rb") as fh:
            real = tagging.sniff(fh.read(16))
    except OSError:
        return ""
    return REAL_EXT[real] if real and real != said and real in REAL_EXT else ""


def _layout_target(root: Path, a: AlbumHealth) -> str:
    """The <Artist>/<Album (Year)> folder for an album no copy of which is in the layout: the one Organize files would
    make (or the album already there)."""
    from . import organize

    try:
        folder, _new = organize.target(organize.layout(root), a.artist or "", a.album or "", str(a.year or "")[:4])
    except organize.OrganizeError as e:
        raise HealthError(f"no artist and album name to file these under ({e})") from None
    return folder


def _extras(root: Path, a: AlbumHealth, skip: Path) -> tuple:
    """A copy's files that aren't its songs: ([album extras to carry], [other files to leave]), library-relative.
    Looked for in its folder, its disc folders and its folders without music (Scans/); never in a folder holding
    other music, nor in the album folder `skip`."""
    folder = root / a.folder
    songs = {(folder / t["name"]).resolve() for t in a.tracks}
    song_dirs = {p.parent for p in songs}
    skip = skip.resolve()
    carry, leave = [], []
    stack = [folder]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for e in entries:
            if e.name.startswith(".") or e.name.lower() in ("thumbs.db", "desktop.ini"):
                continue
            if e.is_dir() and not e.is_symlink():
                r = e.resolve()
                if r == skip or skip.is_relative_to(r):
                    continue
                if r in song_dirs or not any(f.suffix.lower() in library_index.AUDIO for f in e.rglob("*")):
                    stack.append(e)
                continue
            if not e.is_file() or e.resolve() in songs:
                continue
            rel = e.relative_to(root).as_posix()
            (carry if e.suffix.lower() in ALBUM_EXTRAS else leave).append(rel)
    return carry, leave


def organize_junk(name: str) -> bool:
    return name.startswith(".") or name.lower() in ("thumbs.db", "desktop.ini")


def _rel(folder: str, name: str) -> str:
    return name if folder == "." else PurePosixPath(folder, name).as_posix()


def plan_merge(root: Path, folders: list) -> dict:
    """What merging these album folders (or de-duplicating one) would do, without doing any of it:
    {"target", "target_new", "folders", "artist", "album", "songs": [{"title", "disc", "track", "action": "keep" |
     "move", "keep": copy (with "to"), "drop": [copies]}], "moves": [{"from", "to"}] (every file that moves,
     library-relative), "trash": [every file to the Trash], "left": [files left where they are: not the album's],
     "renames": [{"from", "to", "real"}], "emptied": [copies' folders that end empty and are taken away], "drops",
     "token"}.
    The album ends in the <Artist>/<Album> layout: in the copy that's there, else in
    the folder Organize files would make. The best copy of each song goes there; one whose name says another format
    (an MP3 named .flac) is an MP3 here, and goes in under its real extension. `token` changes whenever any of the
    folders' audio or cover files change, so apply_merge can refuse a plan that is out of date."""
    root = Path(root).expanduser().resolve()
    folders = list(dict.fromkeys(folders))
    if not folders:
        raise HealthError("no album folders to merge")
    albums = [check_one(root, f) for f in folders]
    real = {}  # (folder, name) -> real extension, for a file named for another format
    for a in albums:
        for t in a.tracks:
            ext = _real_ext(root / a.folder / t["name"])
            if ext:
                real[(a.folder, t["name"])] = ext
                t["format"] = next(k for k, v in REAL_EXT.items() if v == ext)
                t["error"] = ""
    target = _merge_target(albums)
    target_new = not library_index.in_layout(target.folder)
    dest = _layout_target(root, target) if target_new else target.folder
    dest_dir = root / dest
    order = [target] + [a for a in albums if a is not target]
    songs, moves, trash, renames = [], [], [], []
    taken = set()
    for g in song_groups(order):
        copies = sorted(g, key=lambda c: (quality_key(c[1]), c[0] is target), reverse=True)
        best_album, best = copies[0]
        name = best["name"]
        src = _rel(best_album.folder, name)
        if (best_album is target and not target_new) or target_new:
            to_rel = name  # where it is, or its own name (and disc folder) in the new one
        else:
            to_rel = (
                (_target_dir(dest_dir, target, best["disc"]) / PurePosixPath(name).name)
                .relative_to(dest_dir)
                .as_posix()
            )
        ext = real.get((best_album.folder, name))
        if ext:
            to_rel = PurePosixPath(to_rel).with_suffix(ext).as_posix()
        to, n = PurePosixPath(dest, to_rel).as_posix(), 2
        while to.casefold() in taken or (to != src and (root / to).exists()):
            p = PurePosixPath(dest, to_rel)
            to, n = p.with_name(f"{p.stem} ({n}){p.suffix}").as_posix(), n + 1
        taken.add(to.casefold())
        if to != src:
            moves.append({"from": src, "to": to})
            if ext:
                renames.append({"from": src, "to": to, "real": ext.lstrip(".").upper()})
        songs.append(
            {
                "title": best["title"],
                "disc": best["disc"],
                "track": best["track"],
                "action": "keep" if src == to or best_album is target and not target_new else "move",
                "keep": {**_copy(best_album, best), "to": to},
                "drop": [_copy(a, t) for a, t in copies[1:]],
            }
        )
        trash += [_rel(a.folder, t["name"]) for a, t in copies[1:]]
    left = []
    for a in order:
        if a is target and not target_new:
            continue
        carry, leave = _extras(root, a, dest_dir)
        left += leave
        for rel in carry:
            inner = rel if a.folder == "." else PurePosixPath(rel).relative_to(a.folder).as_posix()
            to = PurePosixPath(dest, inner).as_posix()
            if to.casefold() in taken or (root / to).exists():
                trash.append(rel)  # the album has one already (its own cover.jpg)
            else:
                taken.add(to.casefold())
                moves.append({"from": rel, "to": to})
    left = sorted(set(left) - set(trash) - {m["from"] for m in moves})
    # the copies' folders that end empty (taken away after), named in the review too
    going = set(trash) | {m["from"] for m in moves}
    emptied = []
    for a in order:
        f = root / a.folder
        if a.folder == "." or (a is target and not target_new) or dest_dir.resolve().is_relative_to(f.resolve()):
            continue
        rest = [x for x in f.rglob("*") if x.is_file() and not organize_junk(x.name)]
        if all(x.relative_to(root).as_posix() in going for x in rest):
            emptied.append(a.folder)
    token = hashlib.sha1(json.dumps([[a.folder, a.signature] for a in order] + [dest, left]).encode()).hexdigest()[:16]
    return {
        "target": dest,
        "target_new": target_new,
        "folders": [a.folder for a in order],
        "artist": target.artist,
        "album": target.album,
        "songs": songs,
        "moves": moves,
        "trash": trash,
        "left": left,
        "renames": renames,
        "emptied": emptied,
        "drops": sum(len(s["drop"]) for s in songs),
        "token": token,
    }


def _trash_place(existing: Path, library: Path, trash: Path | None, why: str = "merged") -> Path:
    from .replace import trash_destination

    dest = trash_destination(existing, library, trash)
    dest = dest.with_name(
        dest.name.replace("(replaced by flacmn library", f"({why} by flacmn").replace(
            "(replaced by libmn", f"({why} by libmn"
        )
    )
    n, out = 2, dest
    while out.exists():
        out = dest.with_name(f"{dest.name} {n}")
        n += 1
    return out


def _album_tags(path: Path) -> list:
    """[ALBUMARTIST, ALBUM] as the file has them; None for a tag it hasn't."""
    from . import tagfile

    if path.suffix.lower() == ".flac":
        tags = tagfile.FlacFile(path).tags
        return [(tags.get(k) or [None])[0] for k in ("ALBUMARTIST", "ALBUM")]
    if path.suffix.lower() == ".mp3":
        id3 = tagfile.ID3(path)
        return [id3.text(k) if id3.get(k) is not None else None for k in ("TPE2", "TALB")]
    return [None, None]


def _retag_album(path: Path, artist: str | None, album: str | None) -> None:
    """Give a moved track the album's own ALBUM and ALBUMARTIST, so players show one album, not two (None: no such
    tag, as Undo puts it back)."""
    from . import tagfile

    if path.suffix.lower() == ".flac":
        audio = tagfile.FlacFile(path)
        for key, value in (("ALBUM", album), ("ALBUMARTIST", artist)):
            if value is None:
                del audio[key]
            else:
                audio[key] = value
        audio.save()
    elif path.suffix.lower() == ".mp3":
        id3 = tagfile.ID3(path)
        for key, value in (("TALB", album), ("TPE2", artist)):
            id3.setall(key, [] if value is None else [tagfile.text_frame(key, value)])
        id3.save(path)
    else:
        try:
            tagfile.audio_info(path)
        except Exception:
            raise HealthError(f"{path.name} can't be tagged") from None


def apply_merge(
    root: Path,
    folders: list,
    token: str,
    *,
    trash: Path | None = None,
    journal: Path | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Carry out plan_merge(root, folders), which must still have this `token`: the moves and the files to the Trash
    the plan listed, and nothing else. Each is written to a journal first (organize's, kind "merge"), so Undo
    (organize.undo) puts every file back, from the Trash too, with the album tags it changed. Songs moved in take the
    album's names. A copy's folder left with nothing but the Finder's junk is taken away; what the plan leaves (a zip,
    an unfinished download) stays where it is. Nothing is deleted. Returns {"target", "moved": [[from, to]],
    "trashed": [[from, to]], "left", "removed", "trash", "journal", "notes"}."""
    from . import organize

    emit = progress or (lambda e: None)
    root = Path(root).expanduser().resolve()
    plan = plan_merge(root, folders)
    if plan["token"] != token:
        raise HealthError(
            "the album folders changed after the merge plan was made: look at the new plan and merge again"
        )
    trash_dir = _trash_place(root / plan["target"], root, trash)
    journal = journal or organize.journal_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-merge-{token[:8]}.json"
    record = {
        "root": str(root),
        "at": time.time(),
        "kind": "merge",
        "album": plan["album"],
        "moves": [],
        "made": [],
        "removed": [],
        "retagged": [],
        "done": False,
    }
    organize._write(journal, record)  # before the first move: a crash leaves a journal to undo from
    steps = [(m["from"], m["to"], "move") for m in plan["moves"]] + [
        (f, (trash_dir / f).as_posix(), "trash") for f in plan["trash"]
    ]
    moved, trashed, notes = [], [], []
    for i, (src_rel, dst_rel, kind) in enumerate(steps, 1):
        emit({"stage": "merge", "step": kind, "index": i, "total": len(steps), "file": PurePosixPath(src_rel).name})
        src, dst = root / src_rel, root / dst_rel  # a Trash path is absolute: root / it is itself
        try:
            for d in reversed([dst.parent, *dst.parent.parents]):
                if not d.exists():
                    d.mkdir()
                    if d.is_relative_to(root):
                        record["made"].append(d.relative_to(root).as_posix())
            if dst.exists():
                raise FileExistsError(dst.name)
            shutil.move(str(src), str(dst))
        except OSError as exc:
            notes.append(f"{PurePosixPath(src_rel).name}: not moved ({(exc.strerror or type(exc).__name__).lower()})")
            continue
        record["moves"].append([src_rel, dst_rel])
        organize._write(journal, record)
        (trashed if kind == "trash" else moved).append([src_rel, dst_rel])
        if kind == "move" and dst.suffix.lower() in library_index.AUDIO:
            try:
                before = _album_tags(dst)
                if before != [plan["artist"], plan["album"]]:
                    _retag_album(dst, plan["artist"], plan["album"])
                    record["retagged"].append([dst_rel, *before])
                    organize._write(journal, record)
            except Exception as exc:
                notes.append(f"{dst.name}: moved, but its album tags were not changed ({exc})")
    # the copies' folders, emptied but for the Finder's junk, go (and their parents, up to the music folder)
    keep = (root / plan["target"]).resolve()
    for folder in sorted({PurePosixPath(f).parent.as_posix() for f, _ in moved + trashed}, key=len, reverse=True):
        start = root / folder
        for d in [start, *start.parents]:
            if d == root or not d.is_relative_to(root) or not d.is_dir() or keep.is_relative_to(d.resolve()):
                break
            try:
                if not organize._empty_of_all_but_junk(d):
                    break
                organize._clear(d)
                record["removed"].append(d.relative_to(root).as_posix())
            except OSError:
                break
    record["done"] = True
    organize._write(journal, record)
    return {
        "target": plan["target"],
        "moved": moved,
        "trashed": trashed,
        "left": plan["left"],
        "removed": record["removed"],
        "trash": str(trash_dir),
        "journal": journal.name,
        "notes": notes,
    }
