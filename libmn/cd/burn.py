"""Burning an audio CD from an album, a playlist or a few songs, and checking the disc by reading it back.

The plan: the songs in order, each with the gap before it, and whether it all fits on a 74 or 80 minute disc. An album
burns gapless: no pause between songs, or the pauses it was ripped with (from its rip.json). A playlist gets 2 s of
silence before each song. Every gap can be changed.

The audio is prepared as 16-bit/44.1 kHz WAV: CD-resolution lossless files decode as they are; hi-res goes through
the long resampling filter and dither Send to phone uses (phone.TO_CD); lossy files are allowed, with a warning that
the CD will sound like them. A CD track is whole sectors (1/75 s), so between songs that join with no pause the cut
is moved to the nearest sector in the joined audio (never padded with silence, which would click); a song before a
pause is padded.

CD-Text is Latin-1 (toc.latin1 spells the rest with the nearest letters; the plan shows what a player will display).
ISRCs and the disc's catalogue number (MCN) are written when the files are tagged with them (ISRC, BARCODE), and a
track tagged PRE_EMPHASIS=1 keeps its pre-emphasis flag.

On a Mac the writer is macOS's own `drutil burn`, given the disc as a .bin/.cue image (so the gaps are the plan's);
it is built in, so there's nothing to install. cdrdao (disc-at-once, driven by the TOC file written here) is used
when it is installed elsewhere. Neither has run with a real drive yet; FakeBurner
"burns" into a disc image instead, so the whole path, read-back check included, is tested.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import subprocess
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from .. import binaries, paths, phone, tagging
from ..events import CancelCheck, Cancelled, check
from ..library_index import AUDIO, LOSSLESS, _audio_files
from .drive import Drive, ImageDrive
from .image import ImageTrack, write_image
from .rip import Reader
from .toc import (
    CD_RATE,
    COPY_PERMITTED,
    LEAD_IN,
    PRE_EMPHASIS,
    SAMPLES_PER_SECTOR,
    SECTOR_BYTES,
    SECTORS_PER_SECOND,
    CDTEXT_MAX_PACKS,
    cdtext_packs,
    clean_isrc,
    clean_mcn,
    latin1,
    msf,
    parse_msf,
)

DISCS = {74: 74 * 60 * SECTORS_PER_SECOND, 80: 80 * 60 * SECTORS_PER_SECOND}  # sectors, the 2 s before track 1 included
PLAYLIST_GAP = 2.0  # seconds of silence before each song of a playlist
MIN_TRACK = 4 * SECTORS_PER_SECOND  # the shortest track a CD may have
MAX_TRACKS = 99


class BurnError(RuntimeError):
    pass


# ---- the plan ------------------------------------------------------------------------------------------------------------


@dataclass
class BurnTrack:
    path: str  # the file
    rel: str  # where it is in the library (for the screen)
    title: str = ""
    artist: str = ""
    album: str = ""
    seconds: float = 0.0
    rate: int = CD_RATE
    bits: int = 16
    format: str = "FLAC"
    isrc: str = ""
    pre_emphasis: bool = False
    gap: float = 0.0  # seconds of silence before it (none before the first song)
    ripped_gap: int = 0  # sectors of gap it was ripped with (the end of the song before), from rip.json
    use_ripped_gap: bool = False
    hidden: bool = False  # a hidden track (track 0 of a rip): it goes before track 1, in its pregap
    missing: bool = False

    @property
    def lossless(self) -> bool:
        return self.format in LOSSLESS

    @property
    def needs_resampling(self) -> bool:
        return not (self.lossless and self.rate == CD_RATE and self.bits <= 16)

    @property
    def samples(self) -> int:
        return int(round(self.seconds * CD_RATE))


@dataclass
class BurnPlan:
    kind: str  # "album" | "playlist" | "selection"
    name: str
    title: str = ""  # the disc's CD-Text
    performer: str = ""
    mcn: str = ""
    tracks: list = field(default_factory=list)  # [BurnTrack], hidden one first if any
    minutes: int = 80
    cdtext: bool = True

    def disc_tracks(self) -> list:
        return [t for t in self.tracks if not t.hidden and not t.missing]

    def layout(self, samples: list | None = None) -> list:
        """Where each disc track goes, in sectors: [{"number", "item", "silence" (PREGAP, not in the WAV), "pregap"
        (audio before INDEX 01, in the WAV), "first" (its first sample in the joined songs), "sectors" (its WAV),
        "index0", "index1"}]. `samples` are the songs' exact lengths once prepared."""
        items = [t for t in self.tracks if not t.missing]
        lengths = samples or [t.samples for t in items]
        cuts = _cuts(items, lengths)
        disc = []  # [item, first sample, audio pregap, silence]
        for i, t in enumerate(items):
            if t.hidden:
                continue
            first, pregap = cuts[i][0], 0
            if i > 0 and items[i - 1].hidden:  # the hidden track sits in track 1's pregap
                pregap, first = (first - cuts[i - 1][0]) // SAMPLES_PER_SECTOR, cuts[i - 1][0]
            elif disc and t.use_ripped_gap:  # the gap as ripped: the end of the song before
                pregap = t.ripped_gap
                first -= pregap * SAMPLES_PER_SECTOR
            disc.append([i, first, pregap, gap_sectors(t) if disc else 0])
        out, lba = [], 0
        for k, (i, first, pregap, silence) in enumerate(disc):
            joined = k + 1 < len(disc) and disc[k + 1][3] == 0
            end = disc[k + 1][1] if joined else cuts[i][1]
            sectors = -(-(end - first) // SAMPLES_PER_SECTOR)
            out.append(
                {
                    "number": k + 1,
                    "item": i,
                    "silence": silence,
                    "pregap": pregap,
                    "first": first,
                    "sectors": sectors,
                    "index0": lba,
                    "index1": lba + silence + pregap,
                }
            )
            lba += silence + sectors
        return out

    def summary(self, samples: list | None = None) -> dict:
        lay = self.layout(samples)
        total = (lay[-1]["index0"] + lay[-1]["silence"] + lay[-1]["sectors"]) if lay else 0
        items = [t for t in self.tracks if not t.missing]
        warnings = []
        if any(t.missing for t in self.tracks):
            warnings.append(
                f"{sum(t.missing for t in self.tracks)} song(s) are missing from the library and are left out"
            )
        lossy = [t for t in items if not t.lossless]
        if lossy:
            warnings.append(
                f"{len(lossy)} song(s) are compressed ({', '.join(sorted({t.format for t in lossy}))}): "
                "this CD will sound like them, not like a CD"
            )
        if any(t.needs_resampling and t.lossless for t in items):
            warnings.append("Hi-res songs are brought to CD resolution (16-bit/44.1 kHz) with dither")
        short = [p["number"] for p in lay if p["sectors"] < MIN_TRACK]
        if short:
            warnings.append(
                f"Track(s) {', '.join(map(str, short))} are under 4 seconds, shorter than a CD track may be"
            )
        if len(lay) > MAX_TRACKS:
            warnings.append(f"A CD holds at most {MAX_TRACKS} tracks; this has {len(lay)}")
        text = self.cdtext_preview()
        if self.cdtext and text["packs"] > CDTEXT_MAX_PACKS:
            warnings.append("The titles are too long for CD-Text: some players will show none")
        capacity = DISCS.get(self.minutes, DISCS[80])
        used = total + LEAD_IN if lay else 0  # what the disc holds: the 2 s before track 1 too
        tracks = []
        for p in lay:
            t = items[p["item"]]
            tracks.append(
                {
                    "number": p["number"],
                    "title": t.title,
                    "artist": t.artist,
                    "rel": t.rel,
                    "format": t.format,
                    "rate": t.rate,
                    "bits": t.bits,
                    "lossless": t.lossless,
                    "resample": t.needs_resampling,
                    "seconds": round(p["sectors"] / SECTORS_PER_SECOND, 2),
                    "isrc": t.isrc,
                    "pre_emphasis": t.pre_emphasis,
                    "gap": round(p["silence"] / SECTORS_PER_SECOND, 2),
                    "ripped_gap": round(t.ripped_gap / SECTORS_PER_SECOND, 2),
                    "use_ripped_gap": t.use_ripped_gap,
                    "pregap": round(p["pregap"] / SECTORS_PER_SECOND, 2),
                    "start": p["index1"],
                    "hidden_before": p["number"] == 1 and p["pregap"] > 0 and any(x.hidden for x in items),
                    "cdtext": text["tracks"][p["number"] - 1] if p["number"] - 1 < len(text["tracks"]) else {},
                }
            )
        return {
            "kind": self.kind,
            "name": self.name,
            "title": self.title,
            "performer": self.performer,
            "mcn": self.mcn,
            "minutes": self.minutes,
            "cdtext_on": self.cdtext,
            "tracks": tracks,
            "sectors": total,
            "seconds": round(total / SECTORS_PER_SECOND, 2),
            "used": used,
            "used_seconds": round(used / SECTORS_PER_SECOND, 2),
            "capacity": capacity,
            "capacity_seconds": round(capacity / SECTORS_PER_SECOND, 2),
            "fit": used <= capacity,
            "fits": {str(m): used <= c for m, c in DISCS.items()},
            "warnings": warnings,
            "cdtext": text,
            "gapless": self.kind == "album",
        }

    def cdtext_preview(self) -> dict:
        """What a CD-Text player will show: every title and performer in Latin-1, and whether any had to change."""
        disc = {"title": latin1(self.title), "performer": latin1(self.performer)}
        tracks, changed = (
            [],
            disc["title"] != (self.title or "").strip() or disc["performer"] != (self.performer or "").strip(),
        )
        for t in self.disc_tracks():
            entry = {"title": latin1(t.title), "performer": latin1(t.artist)}
            changed = changed or entry["title"] != t.title.strip() or entry["performer"] != t.artist.strip()
            tracks.append(entry)
        strings = [disc["title"], *(e["title"] for e in tracks)]
        performers = [disc["performer"], *(e["performer"] for e in tracks)]
        return {
            "disc": disc,
            "tracks": tracks,
            "changed": changed,
            "packs": cdtext_packs(strings) + cdtext_packs(performers),
        }

    def to_dict(self) -> dict:
        return {**asdict(self), "summary": self.summary()}


def gap_sectors(t: BurnTrack) -> int:
    return 0 if t.use_ripped_gap else int(round(max(0.0, t.gap) * SECTORS_PER_SECOND))


def _cuts(items: list, lengths: list) -> list:
    """[(first sample, end sample)] of each item in one joined stream of all the songs. A song that follows another with
    no pause starts at the sector nearest to where it begins in the joined audio; a song after a pause (or the first)
    starts on a sector of its own, the one before it padded with silence to a whole sector."""
    out, pos = [], 0
    for i, (t, n) in enumerate(zip(items, lengths)):
        joined = i > 0 and (gap_sectors(t) == 0 or items[i - 1].hidden)
        if joined:
            nearest = int(round(pos / SAMPLES_PER_SECTOR)) * SAMPLES_PER_SECTOR
            first = max(nearest, out[-1][0] + SAMPLES_PER_SECTOR) if out else nearest
            out[-1] = (out[-1][0], first)
        else:
            if out:  # pad the song before to a whole sector
                prev = out[-1]
                out[-1] = (prev[0], prev[0] + -(-(prev[1] - prev[0]) // SAMPLES_PER_SECTOR) * SAMPLES_PER_SECTOR)
            first = -(-pos // SAMPLES_PER_SECTOR) * SAMPLES_PER_SECTOR if out else 0
            pos = first
        out.append((first, pos + n))
        pos += n
    if out:
        last = out[-1]
        out[-1] = (last[0], last[0] + -(-(last[1] - last[0]) // SAMPLES_PER_SECTOR) * SAMPLES_PER_SECTOR)
    return out


def _file_extras(path: Path) -> dict:
    """ISRC, BARCODE and PRE_EMPHASIS from a file's tags (tagging.read_track doesn't read them)."""
    from .. import tagfile

    out = {}
    try:
        if path.suffix.lower() == ".flac":
            audio = tagfile.FlacFile(path)
            out = {"isrc": audio.first("ISRC"), "barcode": audio.first("BARCODE"), "pre": audio.first("PRE_EMPHASIS")}
        elif path.suffix.lower() == ".mp3":
            out = {"isrc": tagfile.ID3(path).text("TSRC")}
    except Exception:
        return {}
    return out


def _track(root: Path, rel: str) -> BurnTrack:
    from .. import folders as music_folders

    path = music_folders.join(root, rel)  # a song in an "Also read" folder: "@<id>/Artist/Album/..."

    if not path.is_file():
        return BurnTrack(str(path), rel, title=PurePosixPath(rel).stem, missing=True)
    try:
        t = tagging.read_track(path)
    except Exception:
        t = {"format": path.suffix[1:].upper(), "error": "unreadable"}
    extra = _file_extras(path)
    return BurnTrack(
        str(path),
        rel,
        title=t.get("title") or path.stem,
        artist=t.get("artist") or t.get("albumartist") or "",
        album=t.get("album") or "",
        seconds=float(t.get("length") or 0),
        rate=int(t.get("rate") or CD_RATE),
        bits=int(t.get("bits") or 16),
        format=t.get("format") or path.suffix[1:].upper(),
        isrc=clean_isrc(extra.get("isrc", "")),
        pre_emphasis=str(extra.get("pre", "")).strip() == "1",
        missing=bool(t.get("error")),
    )


def _common(values: list) -> str:
    values = [v for v in values if v]
    return values[0] if values and all(v == values[0] for v in values) else ""


def plan_album(root: Path, folder: str, minutes: int = 80) -> BurnPlan:
    """An album, gapless: as it was ripped (rip.json's gaps and hidden track) or with no pauses at all."""
    from .. import folders as music_folders

    root = Path(root).resolve()
    base = music_folders.locate(root, folder)[0].resolve()
    album = music_folders.join(root, folder).resolve()
    if not album.is_relative_to(base) or not album.is_dir():
        raise BurnError(f"no album folder {folder!r} in the library")
    files = _audio_files(album) or sorted(
        p for p in album.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO and not paths.is_hidden(p, album)
    )
    tracks = [_track(root, f"{folder}/{p.relative_to(album).as_posix()}") for p in files]
    gaps, hidden = {}, set()
    try:
        record = json.loads((album / "rip.json").read_text(encoding="utf-8"))
        for r in record.get("tracks", []):
            if r.get("file"):
                gaps[r["file"]] = int(r.get("pregap") or 0) if r.get("number", 1) > 1 else 0
                if r.get("number") == 0:
                    hidden.add(r["file"])
    except (OSError, ValueError, AttributeError):
        pass
    for t in tracks:
        name = Path(t.path).name
        t.ripped_gap = gaps.get(name, 0)
        t.use_ripped_gap = t.ripped_gap > 0
        t.hidden = name in hidden
    for t in tracks[1:]:
        t.hidden = False  # a hidden track only ever comes first
    tags = [tagging.read_track(Path(t.path)) for t in tracks if not t.missing][:1]
    first = tags[0] if tags else {}
    mcn = _common([clean_mcn(_file_extras(Path(t.path)).get("barcode", "")) for t in tracks if not t.missing])
    return BurnPlan(
        "album",
        first.get("album") or album.name,
        title=first.get("album") or album.name,
        performer=first.get("albumartist") or _common([t.artist for t in tracks]),
        mcn=mcn,
        tracks=tracks,
        minutes=minutes,
    )


def plan_songs(root: Path, rels: list, name: str, kind: str = "playlist", minutes: int = 80) -> BurnPlan:
    """A playlist or a few songs, in order, with 2 s of silence before each one after the first."""
    root = Path(root).resolve()
    tracks = [_track(root, rel) for rel in rels]
    for i, t in enumerate(tracks):
        t.gap = PLAYLIST_GAP if i else 0.0
    performer = _common([t.artist for t in tracks if not t.missing]) or "Various artists"
    return BurnPlan(kind, name, title=name, performer=performer, tracks=tracks, minutes=minutes)


def apply_changes(
    plan: BurnPlan,
    gaps: dict | None = None,
    minutes: int | None = None,
    cdtext: bool | None = None,
    title: str | None = None,
    performer: str | None = None,
    gap=None,
) -> BurnPlan:
    """Changes made on the burn screen: `gap` is the seconds of silence between every two songs, or "ripped"; `gaps` is {disc track number: seconds, or "ripped"}, after it."""
    if gap is not None:
        gaps = {**{str(n): gap for n in range(2, len(plan.disc_tracks()) + 1)}, **(gaps or {})}
    if minutes is not None:
        if int(minutes) not in DISCS:
            raise BurnError("a CD is 74 or 80 minutes")
        plan.minutes = int(minutes)
    if cdtext is not None:
        plan.cdtext = bool(cdtext)
    if title is not None:
        plan.title = str(title)
    if performer is not None:
        plan.performer = str(performer)
    disc = plan.disc_tracks()
    for key, value in (gaps or {}).items():
        n = int(key)
        if not 2 <= n <= len(disc):
            continue  # no gap before track 1 (its 2 s lead-in is always there)
        t = disc[n - 1]
        if value == "ripped":
            t.use_ripped_gap = t.ripped_gap > 0
            t.gap = 0.0
        else:
            seconds = float(value)
            if not 0 <= seconds <= 60:
                raise BurnError("a gap is 0 to 60 seconds")
            t.use_ripped_gap, t.gap = False, seconds
    return plan


# ---- preparing the audio -----------------------------------------------------------------------------------------------


def _decode_command(t: BurnTrack, out: Path) -> list:
    exe = binaries.ffmpeg()
    if not exe:
        raise BurnError("ffmpeg was not found, so the songs can't be prepared")
    head = [exe, "-nostdin", "-v", "error", "-y", "-i", t.path, "-map", "0:a:0", "-ac", "2"]
    convert = [] if not t.needs_resampling else phone.TO_CD + ["-sample_fmt", "s16"]
    return head + convert + ["-ar", "44100", "-f", "s16le", "-c:a", "pcm_s16le", str(out)]


def wav_header(data_bytes: int) -> bytes:
    return (
        b"RIFF"
        + struct.pack("<I", 36 + data_bytes)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 2, CD_RATE, CD_RATE * 4, 4, 16)
        + b"data"
        + struct.pack("<I", data_bytes)
    )


class _Stream:
    """The prepared songs read as one stream of samples, from their raw files in order."""

    def __init__(self, files: list):
        self.files = files
        self.starts, pos = [], 0
        for f in files:
            self.starts.append(pos)
            pos += f.stat().st_size // 4
        self.total = pos

    def copy(self, first: int, end: int, out) -> int:
        """Write samples [first, end) to `out` (silence past the end); returns the CRC-32 of what was written."""
        crc, pos = 0, first
        for f, start in zip(self.files, self.starts):
            size = f.stat().st_size // 4
            lo, hi = max(pos, start), min(end, start + size)
            if lo >= hi:
                continue
            with open(f, "rb") as fh:
                fh.seek((lo - start) * 4)
                left = (hi - lo) * 4
                while left:
                    chunk = fh.read(min(left, 1 << 20))
                    out.write(chunk)
                    crc = zlib.crc32(chunk, crc)
                    left -= len(chunk)
            pos = hi
        if end > pos:
            pad = bytes((end - pos) * 4)
            out.write(pad)
            crc = zlib.crc32(pad, crc)
        return crc


@dataclass
class Prepared:
    folder: str
    toc_file: str
    tracks: list  # [{"number", "wav", "sectors", "silence", "pregap", "index0", "index1", "crc", ...}]
    leadout: int
    summary: dict

    def to_dict(self) -> dict:
        return asdict(self)


def prepare(
    plan: BurnPlan, work: Path, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None
) -> Prepared:
    """Decode every song to CD audio, cut the disc's tracks out of the joined songs as WAVs, and write the cdrdao
    TOC file (disc.toc) beside them. Each track's CRC-32 is kept for the read-back check."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    emit = progress or (lambda e: None)
    items = [t for t in plan.tracks if not t.missing]
    if not plan.disc_tracks():
        raise BurnError("nothing to burn")
    raws = []
    for i, t in enumerate(items, 1):
        check(cancel)
        emit({"stage": "burn", "step": "prepare", "index": i, "total": len(items), "title": t.title})
        raw = work / f"song{i:02d}.raw"
        try:  # Cancel stops ffmpeg mid-song, not after it
            proc = binaries.run_cancellable(_decode_command(t, raw), cancel=cancel, timeout=1800)
        except subprocess.TimeoutExpired:
            raw.unlink(missing_ok=True)
            raise BurnError(f"could not prepare {t.rel}: ffmpeg took over half an hour") from None
        except Cancelled:
            raw.unlink(missing_ok=True)
            raise
        if proc.returncode != 0 or not raw.is_file():
            why = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["ffmpeg failed"]
            raise BurnError(f"could not prepare {t.rel}: {why[0]}")
        raws.append(raw)
    stream = _Stream(raws)
    samples = [r.stat().st_size // 4 for r in raws]
    lay = plan.layout(samples)
    out_tracks = []
    for p in lay:
        check(cancel)
        wav = work / f"{p['number']:02d}.wav"
        n = p["sectors"] * SAMPLES_PER_SECTOR
        with open(wav, "wb") as fh:
            fh.write(wav_header(n * 4))
            crc = stream.copy(p["first"], p["first"] + n, fh)
        out_tracks.append(
            {
                **{k: p[k] for k in ("number", "silence", "pregap", "sectors", "index0", "index1")},
                "wav": wav.name,
                "crc": f"{crc:08X}",
            }
        )
    for r in raws:
        r.unlink(missing_ok=True)
    summary = plan.summary(samples)
    toc_text = cdrdao_toc(plan, out_tracks)
    toc_file = work / "disc.toc"
    toc_file.write_bytes(toc_text.encode("ascii"))
    last = lay[-1]
    prepared = Prepared(
        str(work), str(toc_file), out_tracks, last["index0"] + last["silence"] + last["sectors"], summary
    )
    (work / "prepared.json").write_text(json.dumps(prepared.to_dict(), indent=1), encoding="utf-8")
    return prepared


# ---- the cdrdao TOC file -----------------------------------------------------------------------------------------------


def toc_string(text: str) -> str:
    """A cdrdao string: Latin-1, with quotes, backslashes and every byte outside printable ASCII as octal escapes."""
    out = []
    for b in latin1(text).encode("latin-1"):
        out.append(chr(b) if 32 <= b < 127 and b not in (34, 92) else f"\\{b:03o}")
    return '"' + "".join(out) + '"'


def cdrdao_toc(plan: BurnPlan, tracks: list) -> str:
    """The TOC file cdrdao burns from: CD_DA, the catalogue number, CD-Text (one English block), and each track with
    its flags, ISRC, CD-Text, gap (PREGAP for silence; SILENCE + START when part of the gap is audio) and WAV."""
    disc = plan.disc_tracks()
    lines = ["// flacmn library: burn with  cdrdao write --device <drive> disc.toc", "CD_DA", ""]
    if plan.mcn:
        lines += [f'CATALOG "{plan.mcn}"', ""]
    if plan.cdtext:
        lines += [
            "CD_TEXT {",
            "  LANGUAGE_MAP {",
            "    0 : EN",
            "  }",
            "  LANGUAGE 0 {",
            f"    TITLE {toc_string(plan.title)}",
            f"    PERFORMER {toc_string(plan.performer)}",
            "  }",
            "}",
            "",
        ]
    for p in tracks:
        t = disc[p["number"] - 1]
        lines += [
            f"// Track {p['number']}: {latin1(t.title).encode('ascii', 'replace').decode()}",
            "TRACK AUDIO",
            "NO COPY",
            "PRE_EMPHASIS" if t.pre_emphasis else "NO PRE_EMPHASIS",
            "TWO_CHANNEL_AUDIO",
        ]
        if t.isrc:
            lines.append(f'ISRC "{t.isrc}"')
        if plan.cdtext:
            lines += [
                "CD_TEXT {",
                "  LANGUAGE 0 {",
                f"    TITLE {toc_string(t.title)}",
                f"    PERFORMER {toc_string(t.artist or plan.performer)}",
                "  }",
                "}",
            ]
        if p["pregap"]:
            if p["silence"]:
                lines.append(f"SILENCE {msf(p['silence'])}")
            lines.append(f'FILE "{p["wav"]}" 0')
            lines.append(f"START {msf(p['silence'] + p['pregap'])}")
        else:
            if p["silence"]:
                lines.append(f"PREGAP {msf(p['silence'])}")
            lines.append(f'FILE "{p["wav"]}" 0')
        lines.append("")
    return "\n".join(lines)


def _unescape(s: str) -> str:
    return re.sub(r"\\([0-7]{3}|.)", lambda m: chr(int(m.group(1), 8)) if len(m.group(1)) == 3 else m.group(1), s)


def parse_cdrdao_toc(text: str) -> dict:
    """The subset of cdrdao's TOC format cdrdao_toc writes, read back (for the test burner, and so the tests check the
    file itself): {"mcn", "title", "performer", "tracks": [{"pre_emphasis", "copy", "isrc", "title", "performer",
    "silence", "start", "file"}]}."""
    out = {"mcn": "", "title": "", "performer": "", "tracks": []}
    target, depth = out, 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line.endswith("{"):
            depth += 1
            continue
        if line == "}":
            depth -= 1
            continue
        m = re.match(r"(\w+)\s*(?::\s*\w+)?\s*(.*)$", line)
        word, rest = m.group(1), m.group(2).strip()
        string = _unescape(rest[1:-1]) if rest.startswith('"') and rest.endswith('"') else ""
        if word == "TRACK":
            target = {
                "pre_emphasis": False,
                "copy": False,
                "isrc": "",
                "title": "",
                "performer": "",
                "silence": 0,
                "start": None,
                "file": "",
                "file_start": 0,
            }
            out["tracks"].append(target)
        elif word == "CATALOG":
            out["mcn"] = string
        elif word in ("TITLE", "PERFORMER") and depth >= 1:
            target[word.lower()] = string
        elif target is out:
            continue
        elif word == "PRE_EMPHASIS":
            target["pre_emphasis"] = True
        elif word == "COPY":
            target["copy"] = True
        elif word == "NO":
            pass
        elif word == "ISRC":
            target["isrc"] = string
        elif word in ("PREGAP", "SILENCE"):
            target["silence"] += parse_msf(rest)
            if word == "PREGAP":
                target["start"] = target["silence"]
        elif word in ("FILE", "AUDIOFILE"):
            fm = re.match(r'"((?:[^"\\]|\\.)*)"\s+(\S+)', rest)
            target["file"] = _unescape(fm.group(1))
            target["file_start"] = 0 if fm.group(2) == "0" else parse_msf(fm.group(2))
        elif word == "START":
            target["start"] = parse_msf(rest) if rest else None
    return out


# ---- writers -------------------------------------------------------------------------------------------------------------


class Burner:
    kind = "burner"
    label = ""

    def available(self) -> bool:
        return False

    def command(self, toc_name: str = "disc.toc") -> list:
        return []

    def burn(self, prepared: Prepared, progress=None, cancel: CancelCheck | None = None) -> dict:
        raise NotImplementedError

    def readback(self) -> Drive | None:
        """The drive to read the new disc back from."""
        return None

    def info(self) -> dict:
        return {"kind": self.kind, "label": self.label, "available": self.available()}


class CdrdaoBurner(Burner):
    """cdrdao, disc-at-once. Not run yet with a real drive here: the device name and driver are what cdrdao's macOS
    notes give and are to be confirmed in the phase 0 spike (`cdrdao scanbus` lists the drives)."""

    kind = "cdrdao"
    label = "cdrdao"
    PROGRESS = re.compile(r"Wrote (\d+) of (\d+) MB")

    def __init__(
        self, device: str = "IODVDServices", speed: int = 8, simulate: bool = False, drive: Drive | None = None
    ):
        self.device, self.speed, self.simulate, self.drive = device, speed, simulate, drive

    def exe(self) -> str | None:
        return binaries.find("cdrdao")

    def available(self) -> bool:
        return self.exe() is not None

    def command(self, toc_name: str = "disc.toc") -> list:
        return [
            self.exe() or "cdrdao",
            "simulate" if self.simulate else "write",
            "--device",
            self.device,
            "--speed",
            str(self.speed),
            "--buffers",
            "128",
            "-n",
            "--eject",
            toc_name,
        ]

    def burn(self, prepared: Prepared, progress=None, cancel: CancelCheck | None = None) -> dict:
        if not self.available():
            raise BurnError("cdrdao is not installed: burning needs it (it comes with a later installer)")
        emit = progress or (lambda e: None)
        proc = subprocess.Popen(
            self.command(Path(prepared.toc_file).name),
            cwd=prepared.folder,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **binaries.NO_WINDOW,
        )
        tail = []
        buf = b""
        while True:
            chunk = proc.stdout.read(256)
            if not chunk:
                break
            buf += chunk
            *lines, buf = re.split(rb"[\r\n]", buf)
            for line in lines:
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                tail = (tail + [text])[-20:]
                m = self.PROGRESS.search(text)
                if m and int(m.group(2)):
                    emit({"stage": "burn", "step": "write", "fraction": int(m.group(1)) / int(m.group(2))})
            if cancel is not None and cancel():
                proc.terminate()
        code = proc.wait()
        check(cancel)  # stopped by the user: cancelled, not a failed burn
        if code != 0:
            raise BurnError("cdrdao stopped: " + (tail[-1] if tail else f"exit code {code}"))
        return {"writer": "cdrdao", "log": tail}

    def readback(self) -> Drive | None:
        return self.drive


class FakeBurner(Burner):
    """Burns the TOC file into a .bin/.cue disc image instead of a disc, for tests and for trying the burn screen
    without a drive. `write_offset` shifts what is written by that many samples, as a real writer's offset does."""

    kind = "image"
    label = "test burner (a disc image)"

    def __init__(self, out: Path, write_offset: int = 0):
        self.out, self.write_offset = Path(out), int(write_offset)
        self.cue: Path | None = None

    def available(self) -> bool:
        return True

    def command(self, toc_name: str = "disc.toc") -> list:
        return CdrdaoBurner().command(toc_name)  # what a real burn would run

    def burn(self, prepared: Prepared, progress=None, cancel: CancelCheck | None = None) -> dict:
        cue = image_from_toc(prepared, self.out / "burned.cue", progress, cancel)
        if self.write_offset:
            _shift(cue.with_suffix(".bin"), self.write_offset)
        self.cue = cue
        return {"writer": "test burner", "image": str(cue)}

    def readback(self) -> Drive | None:
        return ImageDrive(self.cue, name="The burned disc (an image)") if self.cue else None


def image_from_toc(prepared: Prepared, cue: Path, progress=None, cancel: CancelCheck | None = None) -> Path:
    """The prepared disc as a .bin/.cue image: the tracks with their gaps, flags, ISRCs and CD-Text."""
    from .image import read_wav_data

    emit = progress or (lambda e: None)
    folder = Path(prepared.folder)
    parsed = parse_cdrdao_toc(Path(prepared.toc_file).read_text(encoding="ascii"))
    tracks = []
    for i, t in enumerate(parsed["tracks"], 1):
        check(cancel)
        emit({"stage": "burn", "step": "image", "fraction": i / len(parsed["tracks"])})
        wav = folder / t["file"]
        offset, length = read_wav_data(wav)
        start = t["start"] if t["start"] is not None else t["silence"]
        audio_pregap = (start - t["silence"]) * SECTOR_BYTES
        pregap = ([bytes(t["silence"] * SECTOR_BYTES)] if t["silence"] else []) + (
            [(str(wav), offset, audio_pregap)] if audio_pregap else []
        )
        tracks.append(
            ImageTrack(
                [(str(wav), offset + audio_pregap, length - audio_pregap)],
                pregap,
                (PRE_EMPHASIS if t["pre_emphasis"] else 0) | (COPY_PERMITTED if t["copy"] else 0),
                t["isrc"],
                t["title"],
                t["performer"],
            )
        )
    Path(cue).parent.mkdir(parents=True, exist_ok=True)
    return write_image(Path(cue), tracks, parsed["title"], parsed["performer"], parsed["mcn"])


class DrutilBurner(Burner):
    """macOS's own writer: the prepared disc is written as a .bin/.cue image and burned with `drutil burn`, which
    takes cue sheets (so the gaps between tracks are the plan's). Built into every Mac, so nothing to install. The
    disc isn't ejected, so macOS mounts it again and it can be read back to check. Not yet run with a real drive."""

    kind = "drutil"
    label = "this Mac's CD writer"
    PROGRESS = re.compile(r"(\d+(?:\.\d+)?)\s*%")

    def __init__(self, drive: Drive | None = None, speed: int = 0):
        self.drive, self.speed = drive, speed

    def available(self) -> bool:
        return shutil.which("drutil") is not None or Path("/usr/bin/drutil").exists()

    def command(self, cue_name: str = "disc.cue") -> list:
        return ["drutil", "burn", "-noverify", *(["-speed", str(self.speed)] if self.speed else []), cue_name]

    def burn(self, prepared: Prepared, progress=None, cancel: CancelCheck | None = None) -> dict:
        from .drive import mac_disc

        emit = progress or (lambda e: None)
        disc = mac_disc()
        if disc is None or disc.disc_kind() != "blank":
            raise BurnError("put a blank CD-R in the drive first")
        cue = image_from_toc(prepared, Path(prepared.folder) / "disc.cue", progress, cancel)
        proc = subprocess.Popen(
            self.command(cue.name),
            cwd=prepared.folder,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **binaries.NO_WINDOW,
        )
        tail, buf = [], b""
        while True:
            chunk = proc.stdout.read(128)
            if not chunk:
                break
            buf += chunk
            *lines, buf = re.split(rb"[\r\n]", buf)
            for line in lines:
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                tail = (tail + [text])[-20:]
                m = self.PROGRESS.search(text)
                if m:
                    emit({"stage": "burn", "step": "write", "fraction": min(1.0, float(m.group(1)) / 100)})
            if cancel is not None and cancel():
                proc.terminate()
        code = proc.wait()
        check(cancel)
        failed = [t for t in tail if re.search(r"fail|error", t, re.I)]
        if code != 0 or failed:
            raise BurnError("the burn stopped: " + ((failed or tail)[-1] if tail else f"exit code {code}"))
        return {"writer": "drutil", "log": tail}

    def readback(self) -> Drive | None:
        """The new disc once macOS has mounted it again (up to a minute)."""
        import time
        from .drive import mac_disc

        for _ in range(60):
            d = mac_disc()
            if d is not None and d.disc_kind() == "audio":
                return d
            time.sleep(1)
        return None


def _shift(bin_path: Path, samples: int) -> None:
    """Move the whole image `samples` later (earlier when negative), keeping its length."""
    data = bin_path.read_bytes()
    k = samples * 4
    data = (bytes(k) + data[:-k]) if k > 0 else (data[-k:] + bytes(-k))
    bin_path.write_bytes(data)


def drutil_command(folder: Path) -> list:
    """macOS's own writer, the fallback: `drutil burn -audio <folder>` makes a track of every audio file in the folder,
    in alphabetical order (so the WAVs are named 01.wav, 02.wav...), with its own gaps and no CD-Text, ISRC or MCN."""
    return ["drutil", "burn", "-audio", "-noverify", "-eject", str(folder)]


# ---- reading the disc back -----------------------------------------------------------------------------------------------

SEARCH_SECTORS = 5  # how far either way to look for a track that landed a few samples off


def verify(
    drive: Drive, prepared: Prepared, offset: int = 0, *, progress=None, cancel: CancelCheck | None = None
) -> dict:
    """Read every track back and compare its CRC-32 with the WAV that was burned. A track that differs is looked for
    a few samples either way: the same audio, shifted, is the writer's and reader's offsets together, not damage (the
    few samples pushed past either end of the disc can't be read back, and are counted as "lost").
    {"verdict": "ok" | "shifted" | "different", "shift", "tracks": [{"number", "expected", "read", "ok", "shift",
    "lost", "start_ok"}]}."""
    from .image import read_wav_data

    emit = progress or (lambda e: None)
    toc = drive.read_toc()
    reader = Reader(drive, toc, offset, flush=0)
    out, folder = [], Path(prepared.folder)
    if len(toc.audio_tracks) != len(prepared.tracks):
        return {
            "verdict": "different",
            "tracks": [],
            "shift": 0,
            "problem": f"the disc has {len(toc.audio_tracks)} tracks and {len(prepared.tracks)} were burned",
        }
    for i, (p, t) in enumerate(zip(prepared.tracks, toc.audio_tracks), 1):
        check(cancel)
        emit(
            {
                "stage": "burn",
                "step": "verify",
                "index": i,
                "total": len(prepared.tracks),
                "fraction": i / len(prepared.tracks),
            }
        )
        first = t.start - p["pregap"] - SEARCH_SECTORS
        data, _ = reader.blocks(first, p["sectors"] + 2 * SEARCH_SECTORS)
        size, base = p["sectors"] * SECTOR_BYTES, SEARCH_SECTORS * SECTOR_BYTES
        exact = f"{zlib.crc32(data[base : base + size]):08X}"
        entry = {
            "number": p["number"],
            "expected": p["crc"],
            "read": exact,
            "ok": exact == p["crc"],
            "shift": 0,
            "lost": 0,
            "start_ok": t.start == p["index1"],
        }
        if not entry["ok"]:
            match = _find_shifted(data, folder / p["wav"], base, toc.leadout, first, reader.offset, read_wav_data)
            if match is not None:
                entry.update(shift=match[0], lost=match[1], read=p["crc"], ok=match[0] == 0)
        out.append(entry)
    shifts = {e["shift"] for e in out}
    if all(e["ok"] for e in out):
        verdict = "ok"
    elif all(e["read"] == e["expected"] for e in out) and len(shifts) == 1:
        verdict = "shifted"
    else:
        verdict = "different"
    return {"verdict": verdict, "tracks": out, "shift": next(iter(shifts - {0}), 0)}


def _find_shifted(
    data: bytes, wav: Path, base: int, leadout: int, first: int, offset: int, read_wav_data
) -> tuple | None:
    """(shift in samples, samples lost past the disc's ends) where the WAV's audio is in `data`, read from corrected
    block `first` with `base` bytes to spare either way; None when it isn't there."""
    off, length = read_wav_data(wav)
    with open(wav, "rb") as fh:
        fh.seek(off)
        pcm = fh.read(length)
    # a sector that isn't silence, away from the ends (which may have been pushed off the disc)
    inner = range(base, len(pcm) - base - SECTOR_BYTES + 1, SECTOR_BYTES)
    probe_at = next(
        (
            j
            for j in [*inner, *range(0, len(pcm) - SECTOR_BYTES + 1, SECTOR_BYTES)]
            if pcm[j : j + SECTOR_BYTES].strip(b"\0")
        ),
        None,
    )
    if probe_at is None:
        return None
    # what of `data` is really on the disc: corrected sample s is drive sample s + offset, readable from 0 to the lead-out
    lo = max(0, (-offset - first * SAMPLES_PER_SECTOR) * 4)
    hi = min(len(data), (leadout * SAMPLES_PER_SECTOR - offset - first * SAMPLES_PER_SECTOR) * 4)
    probe = pcm[probe_at : probe_at + SECTOR_BYTES]
    end = probe_at + 2 * base + SECTOR_BYTES  # it can be up to `base` either way
    hit = data.find(probe, probe_at, end)
    while hit != -1:
        at = hit - probe_at
        if hit % 4 == 0:
            a, b = max(at, lo), min(at + len(pcm), hi)
            lost = (len(pcm) - (b - a)) // 4
            shift = (at - base) // 4
            if data[a:b] == pcm[a - at : b - at] and lost <= abs(shift) + abs(offset):
                return shift, lost
        hit = data.find(probe, hit + 1, end)
    return None


def burn_dir(key: str) -> Path:
    return paths.cache_dir() / "burn" / hashlib.sha1(key.encode()).hexdigest()[:12]


def prune_burns(keep: int = 2) -> None:
    """Keep the prepared audio of the last few burns only (an album is 600 MB of WAV)."""
    root = paths.cache_dir() / "burn"
    if not root.is_dir():
        return
    dirs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    for d in dirs[keep:]:
        shutil.rmtree(d, ignore_errors=True)
