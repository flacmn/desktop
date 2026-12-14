"""Which CD an album was ripped from, found from the music itself: its track lengths (no AcoustID, no tags needed).

A CD's songs are whole sectors of 588 stereo samples at 44.1 kHz, so a rip's exact lengths give back the disc's table
of contents (TOC), and with it:

  MusicBrainz  the releases with that disc on them (`/discid` with `?toc=`: its disc ID, or releases whose track
               lengths fit when it doesn't know the ID). The exact pressing, whatever the tags say, or with no tags.
  CUETools DB  other people's rips of that disc (db.cuetools.net): a CRC32 of the whole disc's audio, as CUETools
               computes it, from 10 sectors in to 10 sectors (and whatever doesn't fill a last 10) before the end.
               A rip whose CRC matches theirs is a bit-perfect copy of the CD, as confirmed by `confidence` others.
               That earns the album the CD label (provenance.py) with no ripper's log: `ctdb.json` beside the tracks
               keeps what was matched, and which files.

Only FLAC (and WAV) at 16 bit, 44.1 kHz, stereo, every track a whole number of sectors, can be a CD rip; anything
else answers why not. A rip whose read offset wasn't corrected, or with a hidden track before track 1, won't match
the CUETools database (it's checked at offset 0 only). AccurateRip is left out until its owners agree to it
(launch/accuraterip-request.md in the project's files).
"""

from __future__ import annotations

import json
import subprocess
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from collections.abc import Callable

import requests

from . import __version__, binaries, library_index, tagfile
from .cd.toc import SAMPLES_PER_SECTOR, Toc, TocTrack
from .events import CancelCheck, check

CD_RATE, CD_BITS, CD_CHANNELS = 44100, 16, 2
CTDB = "http://db.cuetools.net/lookup2.php"
CTDB_SKIP = 10 * SAMPLES_PER_SECTOR  # samples left out at the start (and, plus the rest, at the end)
SIDECAR = "ctdb.json"
USER_AGENT = f"flacmn/{__version__} ( https://github.com/flacmn )"


class NotACd(ValueError):
    pass


def track_samples(path: Path) -> tuple:
    """(samples, rate, bits, channels) of a song, from its header."""
    if path.suffix.lower() == ".flac":
        si = tagfile.FlacFile(path).streaminfo
        return si.total_samples, si.sample_rate, si.bits_per_sample, si.channels
    if path.suffix.lower() == ".wav":
        import wave

        with wave.open(str(path), "rb") as w:
            return w.getnframes(), w.getframerate(), w.getsampwidth() * 8, w.getnchannels()
    raise NotACd(f"{path.name}: only FLAC and WAV files are checked against CDs")


def album_files(folder: Path) -> list:
    """The album's songs in track order (disc, then number), as the CD had them."""
    from .tagging import read_track

    files = library_index.album_files(Path(folder))
    keyed = []
    for i, p in enumerate(files):
        t = read_track(p) if p.suffix.lower() == ".flac" else {}
        keyed.append(((int(t.get("disc") or 1), int(t.get("track") or 0) or 1000 + i, i), p))
    return [p for _k, p in sorted(keyed)]


def toc_from_files(files: list) -> Toc:
    """The disc's TOC from a rip's tracks (one disc, in order). Raises NotACd when they can't be a CD's."""
    if not files:
        raise NotACd("no songs")
    if len(files) > 99:
        raise NotACd("more songs than a CD holds")
    starts, at = [], 0
    for p in files:
        samples, rate, bits, channels = track_samples(Path(p))
        if (rate, bits, channels) != (CD_RATE, CD_BITS, CD_CHANNELS):
            raise NotACd(f"{Path(p).name} is {bits} bit {rate / 1000:g} kHz, not a CD's 16 bit 44.1 kHz stereo")
        if samples % SAMPLES_PER_SECTOR:
            raise NotACd(f"{Path(p).name}'s length isn't whole CD sectors (trimmed, or not from a CD)")
        starts.append(at)
        at += samples // SAMPLES_PER_SECTOR
    return Toc([TocTrack(i + 1, s) for i, s in enumerate(starts)], at)


def toc_from_lengths(tracks: list) -> Toc | None:
    """A near TOC from tracks' lengths in seconds (health.py's track dicts: "length", "rate", "bits", "disc", "format"),
    good enough for MusicBrainz's lookup by track lengths; None when the album can't be one CD's rip (lossy, hi-res,
    more than one disc, a length missing)."""
    if not tracks or len(tracks) > 99:
        return None
    if len({int(t.get("disc") or 1) for t in tracks}) > 1:
        return None
    starts, at = [], 0
    for t in sorted(tracks, key=lambda t: (int(t.get("track") or 0), t.get("name", ""))):
        if (
            (t.get("format") or "").upper() not in ("FLAC", "WAV", "ALAC")
            or int(t.get("rate") or 0) != CD_RATE
            or int(t.get("bits") or 0) not in (0, CD_BITS)
            or not t.get("length")
        ):
            return None
        starts.append(at)
        at += max(1, round(float(t["length"]) * 75))
    return Toc([TocTrack(i + 1, s) for i, s in enumerate(starts)], at)


def ctdb_toc(toc: Toc) -> str:
    """The TOC as the CUETools database takes it: each track's start sector, then the lead-out, joined by ":"."""
    return ":".join(str(t.start) for t in toc.tracks) + f":{toc.leadout}"


# ---- MusicBrainz ---------------------------------------------------------------------------------------------------


def musicbrainz_releases(mb_client, toc: Toc) -> list:
    """[(release id, exact)] for the disc: those MusicBrainz knows by its disc ID first, then those whose track
    lengths fit."""
    data = mb_client.discid(toc.disc_id(), toc.toc_string())
    out = []
    for r in data.get("releases", []):
        exact = any(toc.disc_id() == d.get("id") for m in r.get("media", []) for d in m.get("discs", []))
        if r.get("id"):
            out.append((r["id"], exact))
    out.sort(key=lambda x: not x[1])
    return out


# ---- the CUETools database -----------------------------------------------------------------------------------------


def ctdb_lookup(toc: Toc, session=None) -> list:
    """[{"crc": "1a2b3c4d", "confidence", "toc"}]: the rips of this disc the CUETools database has."""
    s = session or requests
    try:
        resp = s.get(
            CTDB,
            params={"version": 3, "ctdb": 1, "fuzzy": 0, "metadata": "none", "toc": ctdb_toc(toc)},
            headers={"User-Agent": USER_AGENT},
            timeout=(10, 30),
        )
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ConnectionError(f"the CUETools database didn't answer ({type(exc).__name__})") from exc
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        raise ConnectionError(f"the CUETools database answered HTTP {resp.status_code}")
    return parse_ctdb(resp.content)


def parse_ctdb(xml: bytes) -> list:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ConnectionError("the CUETools database's answer couldn't be read") from exc
    out = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "entry" or not el.get("crc32") or not el.get("toc"):
            continue
        try:
            out.append(
                {
                    "crc": f"{int(el.get('crc32'), 16):08x}",
                    "confidence": int(el.get("confidence") or 0),
                    "toc": el.get("toc"),
                }
            )
        except ValueError:
            continue
    out.sort(key=lambda e: -e["confidence"])
    return out


def _pcm(path: Path):
    """A song's audio as 16-bit little-endian PCM, in chunks."""
    flac, ffmpeg = binaries.flac(), binaries.ffmpeg()
    if path.suffix.lower() == ".flac" and flac:
        cmd = [flac, "-d", "-s", "-c", "--force-raw-format", "--endian=little", "--sign=signed", str(path)]
    elif ffmpeg:
        cmd = [ffmpeg, "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    else:
        raise NotACd("flac or ffmpeg is needed to read the audio")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **binaries.NO_WINDOW)
    assert proc.stdout is not None
    with proc.stdout:
        while chunk := proc.stdout.read(1 << 20):
            yield chunk
    if proc.wait() != 0:
        raise NotACd(f"{path.name} couldn't be decoded")


def disc_crc(
    files: list,
    toc: Toc,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
    pcm=_pcm,
) -> str:
    """The CUETools database's CRC32 of the whole disc: its audio from 10 sectors in, up to the last 10 sectors and
    whatever is left over past the last whole 10."""
    total = toc.leadout * SAMPLES_PER_SECTOR
    start, end = CTDB_SKIP * 4, (total - (CTDB_SKIP + total % CTDB_SKIP)) * 4  # in bytes
    if end <= start:
        raise NotACd("too short to check")
    crc, pos = 0, 0
    for i, f in enumerate(files, 1):
        check(cancel)
        if progress is not None:
            progress({"stage": "cdcheck", "step": "read", "index": i, "total": len(files), "file": Path(f).name})
        for chunk in pcm(Path(f)):
            a, b = max(start - pos, 0), min(end - pos, len(chunk))
            if a < b:
                crc = zlib.crc32(chunk[a:b], crc)
            pos += len(chunk)
    if pos != total * 4:
        raise NotACd("the decoded audio isn't as long as the headers say")
    return f"{crc & 0xFFFFFFFF:08x}"


def file_signature(files: list) -> list:
    """What the songs' audio is, from their headers: each FLAC's length in samples and the MD5 of its audio (a WAV's
    length). Tags, a new name or ReplayGain don't change it; another copy of the audio does."""
    out = []
    for f in files:
        f = Path(f)
        if f.suffix.lower() == ".flac":
            si = tagfile.FlacFile(f).streaminfo
            out.append([si.total_samples, si.md5])
        else:
            out.append([track_samples(f)[0], ""])
    return out


def check_album(
    folder: Path,
    *,
    session=None,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
    pcm=_pcm,
    write: bool = True,
) -> dict:
    """Check an album against the CUETools database. Answers {"verdict": "match" | "no-match" | "unknown" |
    "not-cd", "detail", "confidence", "crc", "toc"}; a match is kept in ctdb.json beside the songs (with `write`)."""
    folder = Path(folder)
    files = album_files(folder)
    try:
        toc = toc_from_files(files)
    except (NotACd, tagfile.TagError, OSError) as exc:
        return {"verdict": "not-cd", "detail": str(exc)}
    entries = ctdb_lookup(toc, session)
    base = {"toc": ctdb_toc(toc), "disc_id": toc.disc_id()}
    if not entries:
        return {**base, "verdict": "unknown", "detail": "Not in the CUETools database"}
    try:
        crc = disc_crc(files, toc, progress=progress, cancel=cancel, pcm=pcm)
    except NotACd as exc:
        return {**base, "verdict": "not-cd", "detail": str(exc)}
    hit = next((e for e in entries if e["crc"] == crc), None)
    total = sum(e["confidence"] for e in entries)
    if hit is None:
        return {
            **base,
            "verdict": "no-match",
            "crc": crc,
            "confidence": 0,
            "others": total,
            "detail": f"No match among {total} rip{'s' if total != 1 else ''} of this CD (CUETools)",
        }
    out = {
        **base,
        "verdict": "match",
        "crc": crc,
        "confidence": hit["confidence"],
        "others": total,
        "detail": f"Bit-perfect: matches {hit['confidence']} rip{'s' if hit['confidence'] != 1 else ''} of this CD (CUETools)",
    }
    if write:
        sidecar = {
            "verdict": "match",
            "crc": crc,
            "confidence": hit["confidence"],
            "toc": out["toc"],
            "disc_id": out["disc_id"],
            "files": file_signature(files),
            "checked": time.strftime("%Y-%m-%d"),
        }
        try:
            (folder / SIDECAR).write_text(json.dumps(sidecar, indent=1), encoding="utf-8")
            out["written"] = True
        except OSError:
            out["written"] = False
    return out


def sidecar_source(folder: Path) -> dict:
    """The CD label ctdb.json gives (provenance.quick): only while the songs are the ones that matched."""
    p = Path(folder) / SIDECAR
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        files = album_files(folder)
        if d.get("verdict") != "match" or d.get("files") != file_signature(files):
            return {}
    except (OSError, ValueError, tagfile.TagError):
        return {}
    n = int(d.get("confidence") or 0)
    return {
        "source": "cd",
        "label": "CD",
        "how": f"matches {n} rip{'s' if n != 1 else ''} in the CUETools database",
        "date": str(d.get("checked") or ""),
        "ctdb": n,
    }
