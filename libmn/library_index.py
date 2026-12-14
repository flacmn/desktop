"""What is already in a music library folder: one entry per album, with its format, quality and tag problems.

An album is a folder that holds audio files, or whose disc subfolders (CD1/, Disc 2/) do. Names come from the
files' own ALBUMARTIST/ALBUM tags when they agree, else from the <Artist>/<Album> folder names. Reading every file's
tags is the slow part, so each album is cached by its files' sizes and modification times and only re-read when
something in it changes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from . import matching, paths, provenance, volumes
from . import parallel
from .events import CancelCheck, check
from .names import clean_album_title
from .tagging import AUDIO_EXTS, READ_EXTS, cover_files, DISC_DIR, check_tags, read_track

AUDIO = {".flac", ".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aiff", ".aif", ".wv", ".ape"}
LOSSLESS = {"FLAC", "WAV", "AIFF", "AIF", "WV", "APE", "ALAC"}  # ALAC: an .m4a whose codec is ALAC (tagging.read_track)
CHECK_FAILED = "could not check tags"
CACHE_VERSION = 8  # bump when the checks or fields change, so albums cached before are read again
YEAR_SUFFIX = re.compile(r"\s*[(\[]((?:19|20)\d\d)[)\]]\s*$")
YEAR_PREFIX = re.compile(r"^((?:19|20)\d\d)\s+-\s+(?=\S)")  # "1999 - Album", the Year - Album layout (naming.py)
LOOSE = "Songs not in an album folder"  # the name of the songs straight in the music folder, when their tags give none


@dataclass
class AlbumEntry:
    folder: str  # relative to the library, with forward slashes: "Miles Davis/Kind of Blue (1959)"
    artist: str
    album: str
    year: str = ""
    tracks: int = 0
    discs: int = 1
    formats: dict = field(default_factory=dict)  # {"FLAC 16/44.1": 9, "MP3 320": 1}
    lossless: bool = False
    size: int = 0
    seconds: float = 0.0
    has_cover: bool = False
    issues: list = field(default_factory=list)
    signature: str = ""
    # the audio files' signature alone (no covers): what Check quality's kept verdict is signed with, so adding a cover
    # doesn't throw the verdict away
    audio_signature: str = ""
    # for the tag search: what the tracks say beyond the album's own names
    genres: list = field(default_factory=list)
    labels: list = field(default_factory=list)  # record labels and catalogue numbers
    songs: list = field(default_factory=list)  # track titles, in file order
    guests: list = field(default_factory=list)  # track artists other than the album artist (features, compilations)
    # the MusicBrainz IDs the files carry (most tracks' value), "" when untagged: the listening matrix starts from them
    mb_release_id: str = ""
    mb_releasegroup_id: str = ""
    mb_albumartist_id: str = ""
    # the album's colour, "#rrggbb" taken from its cover (cover_colour), "" without one: its band and page are washed in it
    colour: str = ""
    # where the album came from, when that's known (provenance.quick): {"source": "cd", "label": "CD", "how": ...};
    # {"pending": "EAC"} for another ripper's log not checked yet
    source: dict = field(default_factory=dict)

    @property
    def format_label(self) -> str:
        if not self.formats:
            return "?"
        # a mixed album is named by its lossy files: one with any lossy song is never labelled as lossless
        lossy = {f: n for f, n in self.formats.items() if f.split(" ")[0] not in LOSSLESS}
        pick = lossy if lossy and len(self.formats) > 1 else self.formats
        top = max(pick, key=pick.get)
        # a lossy codec at different bitrates (VBR: "AAC 226", "AAC 227") is one format, not a mix
        kinds = {f.split(" ")[0] if f.split(" ")[0] not in LOSSLESS else f for f in self.formats}
        return top + (" (mixed)" if len(kinds) > 1 else "")

    @property
    def quality(self) -> str:
        """ "lossless" (up to 16 bit and 48 kHz), "hires" (lossless above that) or "lossy"; "unreadable" when none of its
        songs could be read (an APE album); "" when the format isn't known.
        Lossless and hi-res are both high quality: neither is ranked above the other."""
        if not self.formats:
            return ""
        if self.tracks and not self.seconds and not any(" " in f for f in self.formats):
            return "unreadable"  # no song's length or resolution read: "APE", never "FLAC 16/44.1"
        if not self.lossless:
            return "lossy"
        for f in self.formats:
            m = re.search(r"(\d+)/(\d+(?:\.\d+)?)$", f)
            if m and (int(m.group(1)) > 16 or float(m.group(2)) > 48):
                return "hires"
        return "lossless"

    @property
    def mixed(self) -> bool:
        """Lossless and lossy songs in one album: its card says Mixed, not Compressed. Lossy codecs
        or lossless resolutions mixed among themselves aren't."""
        codecs = {f.split(" ")[0] for f in self.formats}
        return bool(codecs & LOSSLESS) and bool(codecs - LOSSLESS)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["format_label"] = self.format_label
        d["quality"] = self.quality
        d["mixed"] = self.mixed
        return d


@dataclass
class LibraryIndex:
    root: str
    albums: list = field(default_factory=list)  # [AlbumEntry], sorted by artist then album
    scanned_at: float = 0.0
    unreadable: list = field(default_factory=list)  # [{"folder", "reason"}]: folders the read couldn't open
    unsorted: list = field(default_factory=list)  # [{"folder", "files"}]: albums not in <Artist>/<Album>, not read

    def artists(self) -> list:
        return sorted({a.artist for a in self.albums}, key=str.casefold)

    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "scanned_at": self.scanned_at,
            "albums": [a.to_dict() for a in self.albums],
            "unreadable": self.unreadable,
            "unsorted": self.unsorted,
            "better_root": better_root(self.unsorted, len(self.albums)),
        }

    def find(self, artist: str, album: str, threshold: float = 0.85) -> AlbumEntry | None:
        """The album you already have, or None: the artist must match closely and the album closely, with
        volume/part numbers agreeing (matching.similarity handles that)."""
        best, best_score = None, 0.0
        for entry in self.albums:
            if matching.similarity(artist, entry.artist) < 0.9:
                continue
            score = matching.similarity(album, entry.album)
            if score > best_score:
                best, best_score = entry, score
        return best if best_score >= threshold else None


def _is_file(entry: os.DirEntry) -> bool:
    """A file, or a link to one; a link to itself or into a loop raises there (ELOOP), and is no file."""
    try:
        return entry.is_file()
    except OSError:
        return False


def _audio_files(folder: Path) -> list:
    try:
        with os.scandir(folder) as it:  # scandir: the directory listing says what is a file, without a stat each
            names = [
                e.name
                for e in it
                if not e.name.startswith(".") and os.path.splitext(e.name)[1].lower() in AUDIO and _is_file(e)
            ]
        return [folder / n for n in sorted(names, key=os.path.normcase)]  # the order sorting the paths gives
    except OSError:
        return []


def album_folders(
    root: Path,
    *,
    found: Callable[[int], None] | None = None,
    cancel: CancelCheck | None = None,
    unreadable: list | None = None,
) -> list:
    """[(album folder, [audio files])]. Disc subfolders are folded into their parent album. `found` hears how many
    albums the walk has turned up so far; `unreadable` is given the folders that couldn't be opened, as
    {"folder", "reason"}, so they can be explained rather than silently missing. Linked folders are not followed (a
    link back up would loop)."""
    albums: dict = {}

    def failed(exc: OSError) -> None:
        if unreadable is not None and exc.filename:
            rel = (
                Path(exc.filename).relative_to(root).as_posix()
                if Path(exc.filename).is_relative_to(root)
                else exc.filename
            )
            unreadable.append({"folder": rel, "reason": (exc.strerror or type(exc).__name__).lower()})

    for dirpath, dirnames, _ in os.walk(root, onerror=failed):
        check(cancel)
        dirnames[:] = sorted(d for d in dirnames if not skip_dir(d))
        folder = Path(dirpath)
        files = _audio_files(folder)
        if not files:
            continue
        parent = folder.parent
        if folder != root and DISC_DIR.search(folder.name) and parent != root and not _audio_files(parent):
            albums.setdefault(parent, []).extend(files)
        else:
            albums.setdefault(folder, []).extend(files)
        if found is not None:
            found(len(albums))
    return sorted(albums.items(), key=lambda kv: str(kv[0]).casefold())


# macOS packages that look like folders but are an app's own files (Apple Music's library, Photos), never albums
BUNDLES = (".musiclibrary", ".photoslibrary", ".tvlibrary", ".app", ".bundle", ".itlp", ".band", ".logicx")
SKIP_DIRS = {
    "automatically add to music.localized",
    "automatically add to itunes",
    "automatically add to itunes.localized",
    "$recycle.bin",  # Windows' own, on a drive it has used
    "system volume information",
}


def skip_dir(name: str) -> bool:
    """A folder never read for music: hidden ones, macOS packages, and Apple Music's drop folder (it empties itself)."""
    return name.startswith(".") or name.lower().endswith(BUNDLES) or name.lower() in SKIP_DIRS


MUSIC_NAMES = {"music", "itunes music", "albums", "flac", "lossless"}  # a folder named for the music it holds


def better_root(unsorted: list, listed: int) -> dict | None:
    """{"folder", "albums"}: the folder inside the music folder that its albums are in the layout of: the music folder
    chosen was one too high (~/Music, whose albums Apple Music keeps in Media.localized/Music/<Artist>/<Album>). A folder named for
    music ("Music", "FLAC") holding more albums than are listed is offered, the shallowest first; else the one most
    albums are in, when that's most of them. A drop folder (Incoming, Downloads) is never offered: what's in it is
    for Organize files. None when the music folder is right, or the albums are all over."""
    total = listed + len(unsorted)
    under: Counter = Counter()
    for u in unsorted:
        parts = PurePosixPath(u["folder"]).parts
        if len(parts) >= 3 and parts[-3].casefold() not in NOT_ARTISTS - {"music"}:
            under["/".join(parts[:-2])] += 1
    if not under:
        return None
    named = sorted(
        (f for f, n in under.items() if n >= 2 and n > listed and PurePosixPath(f).name.casefold() in MUSIC_NAMES),
        key=lambda f: (f.count("/"), -under[f], f.casefold()),
    )
    if named:
        return {"folder": named[0], "albums": under[named[0]]}
    folder, n = under.most_common(1)[0]
    return {"folder": folder, "albums": n} if n >= 2 and n > listed and n * 2 > total else None


# folders music collects in, never an artist's: what's in them is for Organize files ("Downloads/Some Album")
NOT_ARTISTS = {
    "incoming",
    "downloads",
    "download",
    "my music",
    "music",
    "new folder",
    "untitled folder",
    "desktop",
    "documents",
    "torrents",
    "unsorted",
    "to sort",
    "misc",
    "stuff",
    "compilations",
    # copies of songs gathered for listening, not an artist's albums
    "playlists",
    "playlist",
    "mixes",
}
# "Unknown Artist" with a named album is listed; with a placeholder album too ("Unknown Album") it's still for Organize
# files


def in_layout(rel: str) -> bool:
    """An album folder in the library's layout: <Artist>/<Album>, its songs in it or in its disc folders (CD1/,
    Disc 2/). The year in the album's name is welcome but not needed. Anything else (songs straight in the music folder
    or in an artist's folder, an album a level deeper, anything in Incoming or Downloads) is for Organize files to sort."""
    parts = Path(rel).parts
    if len(parts) != 2 or parts[0].casefold() in NOT_ARTISTS:
        return False
    return not (parts[0].casefold() == "unknown artist" and parts[1].casefold().startswith("unknown album"))


def album_files(folder: Path, root: Path | None = None) -> list:
    """The audio files album_folders gives `folder`'s album: its own, or, when it has none, its disc subfolders'
    (CD1/, Disc 2/). Never the albums in other subfolders, nor the whole library when `folder` is the music folder
    `root` itself (its album is the songs lying loose in it)."""
    own = _audio_files(folder)
    if own or (root is not None and Path(folder) == Path(root)):
        return own
    try:
        discs = sorted(
            d
            for d in folder.iterdir()
            if not d.name.startswith(".") and not d.is_symlink() and d.is_dir() and DISC_DIR.search(d.name)
        )
    except OSError:
        return []
    return [f for d in discs for f in _audio_files(d)]


def with_covers(folder: Path, files: list) -> list:
    """The album's audio files plus its cover files, so adding or replacing a cover counts as a change."""
    return list(files) + cover_files(folder)


def signature(files: list, shift: int = 0) -> str:
    h = hashlib.sha1()
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        h.update(f"{p.name}\0{st.st_size}\0{int(st.st_mtime) + shift}\n".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


CLOCK_SHIFTS = (0, -3600, 3600)


def unchanged(old: str | None, files: list) -> str | None:
    """The files' signature now if it is `old`'s, else None. FAT32 drives keep file times in local time, so after the
    clocks change (or on a computer in another time zone) every file reads exactly an hour off: that alone is not a
    change."""
    if not old:
        return None
    for shift in CLOCK_SHIFTS:
        if signature(files, shift) == old:
            return signature(files) if shift else old
    return None


def _majority(values: list) -> str:
    values = [v for v in values if v]
    return Counter(values).most_common(1)[0][0] if values else ""


def _distinct(values) -> list:
    """The non-empty values, each once (ignoring case), in the order first seen."""
    seen, out = set(), []
    for v in values:
        v = str(v or "").strip()
        if v and v.casefold() not in seen:
            seen.add(v.casefold())
            out.append(v)
    return out


def describe_format(t: dict) -> str:
    fmt = t.get("format", "?")
    if fmt in LOSSLESS and t.get("bits") and t.get("rate"):
        return f"{fmt} {t['bits']}/{t['rate'] / 1000:g}"
    if t.get("kbps"):
        return f"{fmt} {t['kbps']}"
    return fmt


def read_album(root: Path, folder: Path, files: list) -> AlbumEntry:
    rel = folder.relative_to(root).as_posix()
    tracks, read = [], {}  # read: the tracks read without an error, by path, for validate not to read again
    for p in files:
        if p.suffix.lower() in READ_EXTS:
            try:
                t = read_track(p)
                read[str(p)] = t
                tracks.append(t)
            except Exception:  # one unreadable file must not hide the album
                tracks.append({"path": str(p), "format": p.suffix.lstrip(".").upper(), "error": "unreadable"})
        else:
            tracks.append({"path": str(p), "format": p.suffix.lstrip(".").upper()})
    parts = Path(rel).parts
    folder_artist = parts[0] if len(parts) > 1 else ""
    folder_album = parts[-1] if parts else ""  # "" for the songs straight in the music folder
    year_m = YEAR_PREFIX.match(folder_album)  # "Artist/1999 - Album": a year, not an artist
    if year_m:
        folder_album = folder_album[year_m.end() :]
    elif folder_artist and " - " in folder_album:  # "Ape Rip/Teodor Blum - Ironwork": the folder names the artist
        named, rest = (x.strip() for x in folder_album.split(" - ", 1))
        if named and rest and named.casefold() != folder_artist.casefold():
            folder_artist, folder_album = named, rest
    year_m = YEAR_SUFFIX.search(folder_album) or year_m
    # with no album artist, a compilation is Various Artists and a guest's song is its artist's (matching.album_artist,
    # the phone's rule)
    artist = (
        matching.album_artist(
            [t.get("albumartist") for t in tracks],
            [t.get("artist") for t in tracks],
            any(t.get("compilation") for t in tracks),
        )
        or folder_artist
    )
    album = (
        _majority([t.get("album") for t in tracks])
        or clean_album_title(YEAR_SUFFIX.sub("", folder_album))
        or folder_album
        or LOOSE
    )
    date = _majority([str(t.get("date") or "") for t in tracks])
    year = (re.match(r"\d{4}", date).group(0) if re.match(r"\d{4}", date) else "") or (
        year_m.group(1) if year_m else ""
    )
    formats = Counter(describe_format(t) for t in tracks)
    entry = AlbumEntry(
        folder=rel,
        artist=artist or "?",
        album=album,
        year=year,
        tracks=len(files),
        discs=max([t.get("disc") or 1 for t in tracks] or [1]),
        formats=dict(formats),
        lossless=all(t.get("format") in LOSSLESS for t in tracks),
        size=sum(p.stat().st_size for p in files if p.exists()),
        seconds=round(sum(t.get("length") or 0 for t in tracks), 1),
        has_cover=any(t.get("has_art") for t in tracks) or bool(cover_files(folder)),
        signature=signature(with_covers(folder, files)),
        audio_signature=signature(files),
        genres=_distinct(t.get("genre") for t in tracks),
        labels=_distinct(x for t in tracks for x in (t.get("label"), t.get("catalog"))),
        songs=[t.get("title") or "" for t in tracks],
        guests=[a for a in _distinct(t.get("artist") for t in tracks) if a.casefold() != (artist or "").casefold()],
        mb_release_id=_majority([t.get("mb_release_id") for t in tracks]),
        mb_releasegroup_id=_majority([t.get("mb_releasegroup_id") for t in tracks]),
        mb_albumartist_id=_majority([t.get("mb_albumartist_id") for t in tracks]),
        colour=cover_colour(folder, files),
    )
    try:
        entry.issues = (
            check_tags(folder, [t for p, t in zip(files, tracks) if p.suffix.lower() in AUDIO_EXTS])
            if any(p.suffix.lower() in (".flac", ".mp3") for p in files)
            else []
        )
    except Exception as exc:
        entry.issues = [f"{CHECK_FAILED} ({type(exc).__name__})"]
    try:
        entry.source = provenance.quick(folder, tracks)
    except Exception:
        entry.source = {}
    return entry


def cover_colour(folder: Path, files: list) -> str:
    """The album's colour, "#rrggbb", from its cover file or else the picture in its first track that has one; ""
    without a cover. As the Now playing scope picks it (nowplaying.js, traceColour): the cover's pixels are sorted into
    small colour boxes and the box that is both common and colourful wins, a light one darkened to 50 % lightness so
    words read on it; a black-and-white cover gives its most common dark shade."""
    from io import BytesIO

    from PIL import Image

    from . import health

    try:
        found = next(iter(cover_files(folder)), None)
        if found is not None:
            im = Image.open(found)
        else:
            data = next(
                (
                    d
                    for p in files
                    if p.suffix.lower() in (".flac", ".mp3", ".m4a")
                    for d in [health.embedded_cover(p)]
                    if d
                ),
                None,
            )
            if not data:
                return ""
            im = Image.open(BytesIO(data))
        raw = im.convert("RGB").resize((64, 64), Image.BILINEAR).tobytes()
    except Exception:  # an unreadable picture: no colour, never no album
        return ""
    return pixels_colour(raw)


def image_colour(data: bytes) -> str:
    """cover_colour's pick for a picture in memory (Album search's covers from archive.org); "" when unreadable."""
    from io import BytesIO

    from PIL import Image

    try:
        raw = Image.open(BytesIO(data)).convert("RGB").resize((64, 64), Image.BILINEAR).tobytes()
    except Exception:
        return ""
    return pixels_colour(raw)


def pixels_colour(raw: bytes) -> str:
    """The pick itself, from 64 x 64 RGB pixels (see cover_colour)."""
    boxes: dict = {}  # 8 levels a channel: [count, r, g, b]
    for r, g, b in zip(raw[0::3], raw[1::3], raw[2::3]):
        e = boxes.setdefault((r >> 5) * 64 + (g >> 5) * 8 + (b >> 5), [0, 0, 0, 0])
        e[0] += 1
        e[1] += r
        e[2] += g
        e[3] += b
    best, best_score, grey, grey_n = None, -1.0, None, 0
    for n, r, g, b in boxes.values():
        rgb = (r / n, g / n, b / n)
        mx, mn = max(rgb), min(rgb)
        sat = (mx - mn) / mx if mx else 0
        if sat < 0.25 or mx < 60:
            if mx <= 150 and n > grey_n:
                grey, grey_n = rgb, n
            continue
        score = n * sat * sat * (mx / 255)
        if score > best_score:
            best, best_score = rgb, score
    pick = best if best is not None and best_score >= 64 * 64 * 0.005 * 0.25 * 0.4 else grey
    if pick is None:
        return ""
    import colorsys

    h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in pick))
    rgb = colorsys.hls_to_rgb(h, 0.5, s) if l > 0.55 else tuple(v / 255 for v in pick)
    return "#" + "".join(f"{round(v * 255):02x}" for v in rgb)


def cache_path(root: Path, volume: tuple | None = None, prefix: str = "") -> Path:
    """Where a library's cache is kept, by its drive (volumes.cache_key), so a removable drive finds it again wherever
    it is mounted."""
    return paths.data_dir() / ".library-index" / f"{prefix}{volumes.cache_key(root, volume)}.json"


def legacy_cache_path(root: Path, prefix: str = "") -> Path:
    """The cache's old place, by the folder's full path, read once when the new place has nothing yet."""
    return paths.data_dir() / ".library-index" / f"{prefix}{volumes.path_key(root)}.json"


def load_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") == CACHE_VERSION:
            return {a["folder"]: a for a in data.get("albums", [])}
    except (OSError, ValueError, KeyError):
        pass
    return {}


def scan(
    root: Path,
    *,
    cache: Path | None = None,
    use_cache: bool = True,
    layout_only: bool = False,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> LibraryIndex:
    """Every album in the music folder. With `layout_only`, only those in_layout are read: the others are listed in
    `unsorted` with their file count, for Organize files, and are not in `albums`."""
    root = Path(root).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder")
    legacy = None if cache else legacy_cache_path(root)
    cache = cache or cache_path(root)
    known = (load_cache(cache) or (load_cache(legacy) if legacy and legacy != cache else {})) if use_cache else {}
    finding = (
        (lambda n: progress({"stage": "library", "step": "finding", "found": n})) if progress is not None else None
    )
    unreadable: list = []
    folders = album_folders(root, found=finding, cancel=cancel, unreadable=unreadable)
    if layout_only:
        index_unsorted = [
            {"folder": f.relative_to(root).as_posix(), "files": len(files)}
            for f, files in folders
            if not in_layout(f.relative_to(root).as_posix())
        ]
        folders = [(f, files) for f, files in folders if in_layout(f.relative_to(root).as_posix())]
    index = LibraryIndex(
        root=str(root), scanned_at=time.time(), unreadable=unreadable, unsorted=index_unsorted if layout_only else []
    )
    fields = set(AlbumEntry.__dataclass_fields__)
    entries: list = [None] * len(folders)
    to_read = []
    for i, (folder, files) in enumerate(folders):
        check(cancel)
        old = known.get(folder.relative_to(root).as_posix())
        failed = any(str(i).startswith(CHECK_FAILED) for i in (old or {}).get("issues", []))  # retried, not remembered
        now = unchanged(old.get("signature"), with_covers(folder, files)) if old and not failed else None
        if now:
            entry = AlbumEntry(**{k: v for k, v in old.items() if k in fields})
            entry.signature = now
            entry.audio_signature = signature(files)
            if "colour" not in old:  # cached before albums had a colour: only that is read
                entry.colour = cover_colour(folder, files)
            entries[i] = entry
        else:
            to_read.append(i)
    count = [len(folders) - len(to_read)]

    def done(j: int, entry: AlbumEntry) -> None:
        i = to_read[j]
        entries[i] = entry
        count[0] += 1
        if progress is not None:
            progress(
                {
                    "stage": "library",
                    "step": "reading",
                    "index": count[0],
                    "total": len(folders),
                    "folder": folders[i][0].relative_to(root).as_posix(),
                }
            )

    # the albums not in the cache (all of them, the first time) are read in several processes
    parallel.run(read_album, [(root, folders[i][0], folders[i][1]) for i in to_read], done=done, cancel=cancel)
    index.albums.extend(entries)
    index.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(
            json.dumps({"version": CACHE_VERSION, "root": str(root), "albums": [asdict(a) for a in index.albums]}),
            encoding="utf-8",
        )
        os.replace(tmp, cache)
    except OSError:
        pass
    return index
