"""Send to phone: albums from the library, in the format you choose, for flacmn on the phone to copy over the Wi-Fi.

The phone's side and the protocol are the flacmn-mobile repo's docs/receive-from-desktop.md: the computer advertises itself
over Bonjour (_flacmn._tcp), a phone pairs once with a 6-digit code shown here and gets a token, then lists the albums
on offer and fetches their files one at a time. Every size listed must be exact, so converted files are made (and
cached) before an album is offered, never while it is being sent.

Formats (your choice, by how much room the phone has), every one flacmn on the phone plays:
  original   the files as they are
  flac24     hi-res at the most a phone plays: FLAC 24-bit at 48 kHz (44.1 for 88.2/176.4 kHz); FLAC at 48 kHz or
             less goes as it is. A phone's own output and its USB adapters top out at 24/48, so this keeps all it can play
  flac16     lossless at CD resolution: hi-res becomes FLAC 16-bit/44.1 kHz; CD-resolution FLAC goes as it is
  alac16     the same in Apple Lossless (.m4a), for players that prefer Apple's formats
  aac256     AAC at 256 kbps (.m4a): near enough to the original for most listening, a quarter of the size of CD FLAC
  aac128     AAC at 128 kbps: small, fine for earbuds
  mp3320     MP3 at 320 kbps: plays anywhere
  mp3192     MP3 at 192 kbps: smaller
Lossy files (MP3, AAC) are always sent as they are: converting them again only loses more. Ogg Vorbis and Opus are
the one exception: a phone that doesn't play them (an iPhone; `plays`, phone_cant) gets them as AAC 256. Tags and the cover go
along: into each converted file, and the folder's cover image is sent too (the phone prefers it).

AAC is encoded with the system's own encoder where there is one (Apple's AudioToolbox on a Mac: ffmpeg's aac_at), so
the app does not ship an AAC encoder of its own; elsewhere ffmpeg's built-in encoder is used.
"""

from __future__ import annotations

import functools
import hashlib
import re
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from . import binaries, filehash, paths, tagging
from .events import CancelCheck, Cancelled, check
from .library_index import AUDIO, LOSSLESS, _audio_files
from .names import folder_component

FORMATS = {
    "original": {"label": "Original", "detail": "Unchanged", "kind": "copy", "suffix": ""},
    "flac24": {
        "label": "FLAC 24 bit 48 kHz",
        "detail": "Hi-res, up to 48 kHz",
        "kind": "flac24",
        "ext": ".flac",
        "suffix": " (FLAC 24-48)",
    },
    "flac16": {
        "label": "FLAC 16 bit 44.1 kHz",
        "detail": "Lossless",
        "kind": "flac",
        "ext": ".flac",
        "suffix": " (FLAC 16-44.1)",
    },
    "alac16": {
        "label": "ALAC 16 bit 44.1 kHz",
        "detail": "Apple Lossless",
        "kind": "alac",
        "ext": ".m4a",
        "suffix": " (ALAC 16-44.1)",
    },
    "aac256": {
        "label": "AAC 256 kbps",
        "detail": "About ¼ of FLAC",
        "kind": "aac",
        "ext": ".m4a",
        "suffix": " (AAC 256)",
        "kbps": 256,
    },
    "aac128": {
        "label": "AAC 128 kbps",
        "detail": "About ⅛ of FLAC",
        "kind": "aac",
        "ext": ".m4a",
        "suffix": " (AAC 128)",
        "kbps": 128,
    },
    "mp3320": {
        "label": "MP3 320 kbps",
        "detail": "About ⅓ of FLAC",
        "kind": "mp3",
        "ext": ".mp3",
        "suffix": " (MP3 320)",
        "kbps": 320,
    },
    "mp3192": {
        "label": "MP3 192 kbps",
        "detail": "About ⅕ of FLAC",
        "kind": "mp3",
        "ext": ".mp3",
        "suffix": " (MP3 192)",
        "kbps": 192,
    },
}
ALAC_RATIO = 0.64  # Apple Lossless packs a little less tightly than FLAC, for the estimates only
CD_RATE, CD_BITS = 44100, 16
PHONE_RATE = 48000  # flac24: the most a phone's own output plays


def phone_rate(rate: int) -> int:
    """flac24's rate for a source rate: 48 kHz for the 48 kHz family, 44.1 for 88.2 and 176.4 (whole-number ratios)."""
    if rate <= PHONE_RATE:
        return rate or CD_RATE
    return PHONE_RATE if rate % PHONE_RATE == 0 else CD_RATE


FLAC_RATIO = 0.62  # a CD-resolution FLAC is about 62 % of the PCM it holds, for the estimates only
COVER_EXTRA = 1.01  # an AAC file is its audio plus a little container and its embedded cover, for estimates
# a long resampling filter, then dither down to 16 bits: how hi-res becomes CD resolution (here and for burning a CD)
TO_CD = ["-af", "aresample=44100:filter_size=64:phase_shift=10:cutoff=0.97:dither_method=triangular_hp"]


class PhoneError(RuntimeError):
    pass


@dataclass
class SendFile:
    path: str  # where it goes inside the album folder on the phone, "/" separators
    src: str  # the library file it comes from
    action: str  # "copy", or what it is converted to: "flac", "flac24", "alac", "aac" or "mp3"
    estimate: int = 0  # bytes, before it is made
    size: int = 0  # exact bytes, once made (or for a copy)
    made: str = ""  # the converted file in the cache
    rate: int = 0  # the source's sample rate
    bits: int = 0  # the source's bit depth (flac24 keeps 16-bit sources at 16)
    kbps: int = 0  # an AAC or MP3's bitrate, when not the format's own (a file the phone can't play)
    sha256: str = ""  # of what is sent (the converted file for a copy made), once made: the phone checks it
    stamp: int = 0  # what is sent's modification time (ns) when hashed: changed since, it isn't served


@dataclass
class SendAlbum:
    id: str
    folder: str  # in the library
    artist: str
    title: str
    dir: str  # on the phone, under From flacmn: "Artist/Album" (+ the format for converted copies)
    format: str
    files: list = field(default_factory=list)  # [SendFile]
    source: dict = field(default_factory=dict)  # what the audio really is, when less than the files say (decide.py)
    verdict: dict = field(default_factory=dict)  # what Check quality found (decide.phone_verdict)
    origin: dict = field(default_factory=dict)  # where the album came from: CD, Vinyl, Tape (provenance.py)

    @property
    def size(self) -> int:
        return sum(f.size or f.estimate for f in self.files)

    def offer(self) -> dict:
        """The album as GET /phone/albums lists it."""
        out = {
            "id": self.id,
            "artist": self.artist,
            "title": self.title,
            "dir": self.dir,
            "files": [
                {"path": f.path, "size": f.size, **({"sha256": f.sha256} if f.sha256 else {})} for f in self.files
            ],
        }
        if self.source:
            out["source"] = self.source
        if self.verdict:
            out["verdict"] = self.verdict
        if self.origin.get("source"):
            out["origin"] = {k: self.origin[k] for k in ("source", "label", "how", "date") if self.origin.get(k)}
        return out


# ---- what each file becomes -------------------------------------------------------------------------------------------


def _scaled(size: int, ratio: float, pcm: float) -> int:
    """A FLAC's size after fewer bits or a lower rate. Scaling by the ratio alone undershoots for 24-bit files that
    only carry 16 bits, or hi-res that's upsampled: FLAC already packed those nearly as tight as they go. So the
    estimate is never below a typical FLAC of that length at the new resolution, nor above the file as it is."""
    return int(max(size * ratio, min(size, pcm * FLAC_RATIO)))


# what a phone can't play, whatever size was chosen: sent as what it can (an iPhone has no Ogg or Opus decoder,
# and neither phone plays Monkey's Audio or WavPack). Lossy ones as AAC 256 (the least a lossy source goes down to,
# decide.LOSSY_SOURCE_FLOOR), lossless ones as CD FLAC.
PHONE_CANT_LOSSY = (".ogg", ".opus")
PHONE_CANT_LOSSLESS = (".ape", ".wv")
# What the phone says it plays (`plays` in POST /phone/pair and /phone/have): codec names. A phone that hasn't said is
# taken as an iPhone of before (IPHONE), so Ogg Vorbis, Opus, Monkey's Audio and WavPack are converted for it, as they
# always were. Only a phone that lists one gets those files as they are (Android plays Vorbis and Opus).
NEEDS_PLAYS = {".ogg": "vorbis", ".oga": "vorbis", ".opus": "opus", ".ape": "ape", ".wv": "wavpack"}
IPHONE = frozenset({"flac", "alac", "aac", "mp3", "wav", "aiff"})


def phone_cant(suffix: str, plays=None) -> bool:
    """Whether a file with this suffix must be converted for a phone that plays `plays` (None: an iPhone)."""
    need = NEEDS_PLAYS.get(suffix.lower())
    return bool(need) and need not in (IPHONE if plays is None else plays)


def _plan_file(src: Path, rel: str, t: dict, fmt: str, plays=None) -> SendFile:
    size = src.stat().st_size
    seconds_ = float(t.get("length") or 0)
    cant = phone_cant(src.suffix, plays)
    if cant and src.suffix.lower() in PHONE_CANT_LOSSY and not t.get("error"):
        return SendFile(
            str(PurePosixPath(rel).with_suffix(".m4a")),
            str(src),
            "aac",
            int(seconds_ * 256 * 125 * COVER_EXTRA) + 4096,
            rate=int(t.get("rate") or CD_RATE),
            kbps=256,
        )
    if cant and src.suffix.lower() in PHONE_CANT_LOSSLESS and not t.get("error"):
        return SendFile(
            str(PurePosixPath(rel).with_suffix(".flac")),
            str(src),
            "flac",
            int(seconds_ * CD_RATE * CD_BITS / 8 * 2 * FLAC_RATIO),
            rate=int(t.get("rate") or CD_RATE),
        )
    lossless = t.get("format") in LOSSLESS and not t.get("error")
    spec = FORMATS[fmt]
    stem = str(PurePosixPath(rel).with_suffix(""))
    seconds, bits, rate = float(t.get("length") or 0), int(t.get("bits") or 16), int(t.get("rate") or CD_RATE)
    if spec["kind"] == "copy" or not lossless:
        return SendFile(rel, str(src), "copy", size, size, rate=rate)
    if spec["kind"] == "flac24":
        if src.suffix.lower() == ".flac" and rate <= PHONE_RATE:
            return SendFile(rel, str(src), "copy", size, size, rate=rate)
        to, b = phone_rate(rate), 16 if bits <= CD_BITS else 24
        pcm = seconds * to * b / 8 * 2
        if src.suffix.lower() == ".flac" and bits and rate:
            est = _scaled(size, (b * to) / (bits * rate), pcm)
        else:
            est = int(pcm * FLAC_RATIO)
        return SendFile(stem + spec["ext"], str(src), "flac24", est, rate=rate, bits=b)
    if spec["kind"] in ("flac", "alac"):
        if spec["kind"] == "flac" and src.suffix.lower() == ".flac" and bits <= CD_BITS and rate == CD_RATE:
            return SendFile(rel, str(src), "copy", size, size, rate=rate)
        pcm = seconds * CD_RATE * CD_BITS / 8 * 2
        if src.suffix.lower() == ".flac" and bits and rate:  # scale what this FLAC already compresses to
            est = _scaled(size, (CD_BITS * CD_RATE) / (bits * rate), pcm)
            if spec["kind"] == "alac":
                est = int(est * ALAC_RATIO / FLAC_RATIO)
        else:
            est = int(pcm * (ALAC_RATIO if spec["kind"] == "alac" else FLAC_RATIO))
        return SendFile(stem + spec["ext"], str(src), spec["kind"], est, rate=rate)
    return SendFile(
        stem + spec["ext"], str(src), spec["kind"], int(seconds * spec["kbps"] * 125 * COVER_EXTRA) + 4096, rate=rate
    )


def plan_album(root: Path, folder: str, fmt: str, distinct: str = "", plays=None) -> SendAlbum:
    """The album as it would be sent in `fmt`: every audio file (converted or not) and the folder's cover image.
    `distinct` (e.g. " (2001)") is added to the phone folder's name when another album in the library has the same
    artist and title, so the two never land in one folder on the phone (distinct_names). `plays`: the codecs every
    phone it goes to plays (None: an iPhone's, IPHONE); a file in a codec not in it is converted (phone_cant)."""
    return plan_formats(root, folder, [fmt], distinct, plays)[fmt]


def plan_formats(root: Path, folder: str, fmts, distinct: str = "", plays=None) -> dict:
    """plan_album in each of `fmts` ({fmt: SendAlbum}), the album's files listed and read once for all of them."""
    for fmt in fmts:
        if fmt not in FORMATS:
            raise PhoneError(f"unknown format {fmt!r}")
    from . import folders as music_folders

    base, sub = music_folders.locate(Path(root), folder)  # an "Also read" folder's album: in its own folder
    base = base.resolve()
    album = (base / sub).resolve()
    if not album.is_relative_to(base) or not album.is_dir():
        raise PhoneError(f"no album folder {folder!r} in the library")
    files = _audio_files(album) or sorted(
        p for p in album.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO and not paths.is_hidden(p, album)
    )
    tags = []
    for p in files:
        try:
            tags.append(tagging.read_track_kept(p))
        except Exception:
            tags.append({"format": p.suffix[1:].upper(), "error": "unreadable"})
    cover = next((c for c in sorted(album.iterdir()) if c.name.lower() in tagging.COVER_NAMES), None)
    cover_size = cover.stat().st_size if cover is not None else 0

    def majority(key):
        vals = [str(t.get(key) or "") for t in tags if t.get(key)]
        return max(set(vals), key=vals.count) if vals else ""

    artist = majority("albumartist") or majority("artist") or music_folders.artist_of(folder)
    title = majority("album") or album.name
    phone_artist = folder_component(artist or "Unknown artist")
    out = {}
    for fmt in fmts:
        planned = [
            _plan_file(p, phone_path(p.relative_to(album).as_posix()), t, fmt, plays) for p, t in zip(files, tags)
        ]
        if cover is not None:
            planned.append(SendFile(cover.name, str(cover), "copy", cover_size, cover_size))
        converted = any(f.action != "copy" for f in planned)
        name = (folder_component(title + distinct) or "Unknown album") + (FORMATS[fmt]["suffix"] if converted else "")
        aid = hashlib.sha1(f"{folder}\0{fmt}".encode()).hexdigest()[:12]
        out[fmt] = SendAlbum(aid, folder, artist, title, f"{phone_artist}/{name}", fmt, planned)
    return out


def quick_size(formats: dict, size: int, seconds: float, fmt: str, plays=None) -> int:
    """About how many bytes an album takes on the phone in `fmt`, from the library index alone (its formats with their
    song counts, its bytes and length), without reading its files: for the phone's list of the library's albums
    (`/phone/library`), where reading 3,000 albums' tags would take minutes. Send's own sizes come from plan_album."""
    spec = FORMATS[fmt]
    songs = sum(formats.values()) or 1
    out = 0.0
    for key, n in formats.items():
        share, secs = n / songs, seconds * n / songs
        codec = key.split(" ")[0].upper()
        m = re.search(r"(\d+)/(\d+(?:\.\d+)?)$", key)
        bits, rate = (int(m.group(1)), int(float(m.group(2)) * 1000)) if m else (16, CD_RATE)
        if phone_cant("." + codec.lower(), plays) and codec in ("OGG", "OPUS", "OGA"):
            out += secs * 256 * 125 * COVER_EXTRA
        elif codec not in LOSSLESS or spec["kind"] == "copy":
            out += size * share
        elif spec["kind"] in ("aac", "mp3"):
            out += secs * spec["kbps"] * 125 * COVER_EXTRA
        else:
            to_rate, to_bits = (
                (phone_rate(rate), 16 if bits <= CD_BITS else 24) if spec["kind"] == "flac24" else (CD_RATE, CD_BITS)
            )
            to_rate, to_bits = min(to_rate, rate) or to_rate, min(to_bits, bits) or to_bits
            pcm = secs * to_rate * to_bits / 8 * 2
            ratio = (to_bits * to_rate) / (bits * rate) if bits and rate else 1
            est = _scaled(int(size * share), ratio, pcm) if codec == "FLAC" else pcm * FLAC_RATIO
            out += est * (ALAC_RATIO / FLAC_RATIO if spec["kind"] == "alac" else 1)
    return int(out)


def phone_path(rel: str) -> str:
    """A file's path inside the album on the phone: the phone refuses a whole album over one name with a backslash in
    it (a name macOS and Linux allow), so that becomes "_"."""
    return rel.replace("\\", "_")


def distinct_names(albums: list) -> dict:
    """folder -> what to add to its phone folder's name, for albums sharing an artist and title with another one in
    the library: " (year)" when its year tells it apart; the rest " [library folder name]", except that when only one
    is left it keeps the plain name. `albums` are (folder, artist, title, year) for the whole library."""
    groups: dict = {}
    for folder, artist, title, year in albums:
        groups.setdefault((str(artist).casefold().strip(), str(title).casefold().strip()), []).append((folder, year))
    out = {}
    for same in groups.values():
        if len(same) < 2:
            continue
        years = [y for _, y in same]
        rest = []
        for folder, year in same:
            if year and years.count(year) == 1:
                out[folder] = f" ({year})"
            else:
                rest.append(folder)
        if len(rest) > 1:
            out.update({folder: f" [{PurePosixPath(folder).name}]" for folder in rest})
    return out


def estimate(root: Path, folders: list, plays=None) -> dict:
    """{format: bytes} for these albums, for choosing a format before anything is made."""
    return {fmt: sum(plan_album(root, f, fmt, plays=plays).size for f in folders) for fmt in FORMATS}


# ---- making the converted files -----------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=4)
def _encoders() -> set:
    exe = binaries.ffmpeg()
    if not exe:
        return set()
    try:
        out = subprocess.run(
            [exe, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20, **binaries.NO_WINDOW
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {line.split()[1] for line in out.splitlines() if line.startswith(" A")} if out else set()


def aac_encoder(found: set | None = None) -> str:
    found = _encoders() if found is None else found
    for name in ("aac_at", "aac_mf", "aac"):  # the system's own first: Apple, then Windows Media Foundation
        if name in found:
            return name
    return ""


NEEDS = {
    "flac": ("flac",),
    "flac24": ("flac",),
    "alac": ("alac", "alac_at"),
    "aac": ("aac_at", "aac_mf", "aac"),
    "mp3": ("libmp3lame",),
}


def available() -> dict:
    """{format: True/False}: which formats this computer's ffmpeg can make (Original always)."""
    found = _encoders()
    return {
        fmt: spec["kind"] == "copy" or any(e in found for e in NEEDS[spec["kind"]]) for fmt, spec in FORMATS.items()
    }


def cache_dir() -> Path:
    return paths.cache_dir() / "phone"


def _cache_path(f: SendFile, fmt: str) -> Path:
    st = Path(f.src).stat()
    key = hashlib.sha1(f"{Path(f.src).resolve()}\0{st.st_size}\0{int(st.st_mtime)}\0{fmt}".encode()).hexdigest()
    return cache_dir() / key[:2] / (key + PurePosixPath(f.path).suffix)


def _command(f: SendFile, fmt: str, out: Path) -> list:
    exe = binaries.ffmpeg()
    if not exe:
        raise PhoneError("ffmpeg not found: choose Original")
    found, spec = _encoders(), FORMATS[fmt]
    head = [
        exe,
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-i",
        f.src,
        "-map",
        "0:a:0",
        "-map",
        "0:v:0?",
        "-c:v",
        "copy",
        "-disposition:v",
        "attached_pic",
        "-map_metadata",
        "0",
    ]
    to_cd = TO_CD
    # lossy encoders top out at 48 kHz: 96 and 192 kHz go to 48, 88.2 and 176.4 to 44.1
    lossy_rate = ["-ar", "48000" if f.rate and f.rate % 48000 == 0 else "44100"]
    if f.action == "flac24":
        to = phone_rate(f.rate)
        depth = ["-sample_fmt", "s16"] if f.bits == CD_BITS else ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        return (
            head
            + ["-af", f"aresample={to}:filter_size=64:phase_shift=10:cutoff=0.97"]
            + depth
            + ["-c:a", "flac", "-compression_level", "8", str(out)]
        )
    if f.action == "flac":
        return head + to_cd + ["-sample_fmt", "s16", "-c:a", "flac", "-compression_level", "8", str(out)]
    if f.action == "alac":
        enc = "alac" if "alac" in found else "alac_at"
        return (
            head
            + to_cd
            + ["-sample_fmt", "s16p" if enc == "alac" else "s16", "-c:a", enc, "-movflags", "+faststart", str(out)]
        )
    if f.action == "aac":
        enc = aac_encoder(found)
        if not enc:
            raise PhoneError("this ffmpeg has no AAC encoder; choose another format")
        extra = ["-aac_at_mode", "cvbr"] if enc == "aac_at" else []
        return (
            head
            + lossy_rate
            + ["-c:a", enc, "-b:a", f"{f.kbps or spec['kbps']}k", *extra, "-movflags", "+faststart", str(out)]
        )
    if "libmp3lame" not in found:
        raise PhoneError("this ffmpeg has no MP3 encoder; choose another format")
    return (
        head
        + lossy_rate
        + ["-c:a", "libmp3lame", "-b:a", f"{f.kbps or spec['kbps']}k", "-id3v2_version", "3", str(out)]
    )


def encodes() -> int:
    """How many files are converted at once: ffmpeg's audio encoders use one core each, so one per core, leaving one
    for the rest of the computer (and at most four)."""
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def make(
    album: SendAlbum,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
    workers: int = 0,
) -> SendAlbum:
    """Convert what needs converting (cached, so a second send is instant) and set every file's exact size. Files are
    converted `workers` at a time (encodes() by default); each comes out exactly as it would on its own."""
    todo = [f for f in album.files if f.action != "copy"]
    workers = min(workers or encodes(), len(todo))
    if workers > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(workers, thread_name_prefix="phone-convert") as pool:
            jobs = [pool.submit(_make_file, album, f, i, len(todo), progress, cancel) for i, f in enumerate(todo, 1)]
            try:
                for job in jobs:
                    job.result()
            except BaseException:
                for job in jobs:  # the first failure (or a cancel) stops the files not started yet
                    job.cancel()
                raise
    else:
        for i, f in enumerate(todo, 1):
            _make_file(album, f, i, len(todo), progress, cancel)
    for f in album.files:
        if f.action == "copy":
            f.size = Path(f.src).stat().st_size
        check(cancel)
        sent = Path(f.made or f.src)  # hashed once and kept by its signature (filehash.py)
        f.sha256, f.stamp = filehash.sha256(sent), sent.stat().st_mtime_ns
    filehash.save()
    return album


AHEAD = 1  # albums converted ahead of the one being finished: bounded, so a cancel wastes little


def make_many(
    jobs: list, *, ahead: int = AHEAD, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None
):
    """make() for a list of (key, plan) pairs, where plan() returns the SendAlbum (and may raise PhoneError): yields
    (key, SendAlbum or the PhoneError) in order. While the caller finishes one album, the next `ahead` are already
    converting, so the cores don't sit idle at the end of each album. A cancel (or the caller stopping) drops the
    albums not started; those converting stop at their next file (make's own cancel check)."""
    from concurrent.futures import ThreadPoolExecutor

    stopped = [False]

    def halted() -> bool:
        return stopped[0] or bool(cancel and cancel())

    def one(plan):
        check(halted)
        try:
            return make(plan(), progress=progress, cancel=halted)
        except PhoneError as exc:
            return exc

    pool = ThreadPoolExecutor(max(1, ahead + 1), thread_name_prefix="phone-ahead")
    futures = []
    try:
        for key, plan in jobs:
            check(cancel)
            futures.append((key, pool.submit(one, plan)))
        # the pool's queue holds the rest: at most ahead + 1 albums run at once
        for key, fut in futures:
            check(cancel)
            yield key, fut.result()
    finally:
        stopped[0] = True
        for _, fut in futures:
            fut.cancel()
        pool.shutdown(wait=True)


def _make_file(
    album: SendAlbum,
    f: SendFile,
    i: int,
    total: int,
    progress: Callable[[dict], None] | None,
    cancel: CancelCheck | None,
) -> None:
    """One file of make(): converted into the cache unless it is there already."""
    check(cancel)
    target = _cache_path(f, album.format)
    if not target.is_file():
        if progress is not None:
            progress(
                {"stage": "phone", "step": "convert", "album": album.title, "index": i, "total": total, "file": f.path}
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.part{target.suffix}")
        try:
            proc = binaries.run_cancellable(_command(f, album.format, part), cancel=cancel, timeout=1800)
        except subprocess.TimeoutExpired:
            part.unlink(missing_ok=True)
            raise PhoneError(f"could not convert {f.path}: ffmpeg took over half an hour") from None
        except Cancelled:  # stopped mid-file: ffmpeg is killed, its half-made file goes
            part.unlink(missing_ok=True)
            raise
        if proc.returncode != 0 or not part.is_file() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            why = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["ffmpeg failed"]
            raise PhoneError(f"could not convert {f.path}: {why[0]}")
        os.replace(part, target)
    f.made, f.size = str(target), target.stat().st_size


def prune_cache(max_bytes: int = 8 << 30, keep=()) -> None:
    """Keep the converted files under `max_bytes`, oldest first out. Files in `keep` (those of the albums on the
    phone) are never removed, so they aren't converted again at the next offer."""
    kept = {str(Path(k)) for k in keep if k}
    files = sorted((p for p in cache_dir().rglob("*") if p.is_file()), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    for p in files:
        if total <= max_bytes:
            break
        if str(p) in kept:
            continue
        total -= p.stat().st_size
        p.unlink(missing_ok=True)


# ---- this computer, and the phones paired with it ----------------------------------------------------------------------

_lock = threading.Lock()


def computer_name() -> str:
    """What the phone shows: "flacmn on <the computer's name>"."""
    name = ""
    if shutil.which("scutil"):
        try:
            name = subprocess.run(
                ["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5, **binaries.NO_WINDOW
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            name = ""
    if not name:
        import socket

        name = socket.gethostname().split(".")[0]
    return f"flacmn on {name}"[:60]


class Pairings:
    """phones.json in the app's data folder: this computer's id (so a phone remembers it) and each paired phone."""

    def __init__(self, path: Path | None = None):
        self.path = path or (paths.data_dir() / "phones.json")

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def computer_id(self) -> str:
        with _lock:
            data = self._read()
            if not data.get("id"):
                data["id"] = secrets.token_hex(8)
                self._write(data)
            return data["id"]

    def port(self) -> int:
        """The phone link's port last time (0: none yet), so an address typed on the phone keeps working."""
        try:
            return int(self._read().get("port") or 0)
        except (TypeError, ValueError):
            return 0

    def set_port(self, port: int) -> None:
        with _lock:
            data = self._read()
            if data.get("port") != port:
                data["port"] = port
                self._write(data)

    def phones(self) -> list:
        return [
            {"device": p.get("device", "A phone"), "paired": p.get("paired", 0)} for p in self._read().get("phones", [])
        ]

    def add(self, device: str, said: dict | None = None) -> str:
        token = secrets.token_urlsafe(24)
        with _lock:
            data = self._read()
            data.setdefault("id", secrets.token_hex(8))
            phones = [p for p in data.get("phones", []) if p.get("device") != device]  # pairing again replaces it
            phones.append(
                {
                    "device": (device or "A phone")[:80],
                    "token_hash": _hash(token),
                    "paired": time.time(),
                    **what_it_plays(said or {}),
                }
            )
            data["phones"] = phones
            self._write(data)
        return token

    def set_plays(self, device: str, said: dict) -> bool:
        """Keep what `device` says it is and plays (`platform`, `plays` in its pairing or /phone/have). True when that
        changed what's kept."""
        got = what_it_plays(said)
        if not got:
            return False
        with _lock:
            data = self._read()
            changed = False
            for p in data.get("phones", []):
                if p.get("device") == device and any(p.get(k) != v for k, v in got.items()):
                    p.update(got)
                    changed = True
            if changed:
                self._write(data)
            return changed

    def plays(self) -> frozenset | None:
        """The codecs every paired phone plays, for what to convert (phone.phone_cant): None (an iPhone's) when no
        phone is paired or one hasn't said, since phones that predate this field are iPhones."""
        phones = self._read().get("phones", [])
        if not phones or any(not isinstance(p.get("plays"), list) for p in phones):
            return None
        out = None
        for p in phones:
            mine = frozenset(str(x) for x in p["plays"])
            out = mine if out is None else out & mine
        return out

    def device_for(self, token: str) -> str | None:
        if not token:
            return None
        h = _hash(token)
        return next(
            (
                p.get("device", "A phone")
                for p in self._read().get("phones", [])
                if secrets.compare_digest(p.get("token_hash", ""), h)
            ),
            None,
        )

    def forget(self) -> None:
        with _lock:
            data = self._read()
            data["phones"] = []
            self._write(data)


def what_it_plays(said: dict) -> dict:
    """{"platform", "plays"} from what a phone sent (each when it's there and sound), for phones.json."""
    out = {}
    if isinstance(said.get("platform"), str) and said["platform"]:
        out["platform"] = said["platform"][:20]
    if isinstance(said.get("plays"), list):
        out["plays"] = sorted({str(x).lower()[:20] for x in said["plays"] if isinstance(x, str)})[:40]
    return out


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # only a hash is kept on disk
