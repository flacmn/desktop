"""Where an album came from: the source label.

An album whose source is known shows it on its page as a fact of its own (Source: CD, Vinyl, Tape or MiniDisc), beside
its quality word; it no longer stands in for Lossless or Hi-res. The label is earned, never assumed from tags:

  CD        flacmn's own rip.json; or another ripper's log (EAC, XLD, dBpoweramp, whipper, CUERipper) whose track
            CRCs match the CRC of each file's decoded audio, as EAC computes it (CRC32 of the 16-bit PCM); or a log
            without CRCs beside a cue sheet whose track count agrees ("from a log without checksums"); or ctdb.json,
            written when the audio matched other rips of the CD in the CUETools database (cdcheck.py)
  Vinyl, Tape, MiniDisc
            transfer.json, written when a recording is added to the library (capture/filing.py)

Everything else has no source (""). A CD album above 16-bit/44.1 kHz isn't a CD rip, so it has no source either.

`quick` reads only small files beside the tracks, so the library scan can call it for every album. `verify` decodes
every track to check a log's CRCs: seconds per album, so it runs when an album is opened or sent, and is cached.
"""

from __future__ import annotations

import json
import re
import subprocess
import zlib
from pathlib import Path

from . import binaries

LABELS = {"cd": "CD", "vinyl": "Vinyl", "tape": "Tape", "minidisc": "MiniDisc"}
RIPPERS = (
    ("Exact Audio Copy", "EAC"),
    ("X Lossless Decoder", "XLD"),
    ("dBpoweramp", "dBpoweramp"),
    ("whipper", "whipper"),
    ("CUERipper", "CUERipper"),
    ("morituri", "morituri"),
)
# a track's copy CRC in each ripper's log; the test-run and skip-zero CRCs are left out
CRC_LINE = re.compile(r"^\s*(?:Copy CRC|CRC32 hash|CRC32|Copy CRC32)\s*:?\s*([0-9A-Fa-f]{8})\s*$", re.M)
CD_RATE, CD_BITS = 44100, 16


def _read_text(path: Path) -> str:
    data = path.read_bytes()[:2_000_000]
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8", "replace")


def ripper_logs(folder: Path) -> list:
    """[(path, ripper name, text)] for the rip logs in an album folder (flacmn's own rip.log is left out)."""
    out = []
    try:
        logs = sorted(
            p
            for p in folder.iterdir()
            if p.suffix.lower() == ".log" and p.name != "rip.log" and not p.name.startswith(".")
        )
    except OSError:
        return []
    for p in logs:
        try:
            text = _read_text(p)
        except OSError:
            continue
        head = text[:4000]
        name = next((short for long, short in RIPPERS if long.lower() in head.lower()), "")
        if name:
            out.append((p, name, text))
    return out


def log_crcs(text: str) -> list:
    return [c.upper() for c in CRC_LINE.findall(text)]


def cue_tracks(folder: Path) -> int:
    """The number of tracks the album's cue sheet lists (0 without one)."""
    for p in sorted(folder.glob("*.cue")):
        try:
            return len(re.findall(r"^\s*TRACK\s+\d+\s+AUDIO", _read_text(p), re.M | re.I))
        except OSError:
            continue
    return 0


def _too_fine(tracks: list) -> bool:
    """Any track above CD resolution: not a CD rip, whatever the log says."""
    return any((t.get("rate") or 0) > CD_RATE or (t.get("bits") or 0) > CD_BITS for t in tracks)


def quick(folder: Path, tracks: list = ()) -> dict:
    """The source from what the folder holds, without decoding anything. `tracks` are tagging.read_track dicts (for
    the resolution check). Answers {"source", "label", "how", ...}; {} for no known source; a ripper's log that still
    needs its CRCs checked gives {"pending": "EAC"}."""
    folder = Path(folder)
    rip = folder / "rip.json"
    if rip.is_file() and not _too_fine(tracks):
        try:
            d = json.loads(rip.read_text(encoding="utf-8"))
            return {
                "source": "cd",
                "label": "CD",
                "how": "ripped by flacmn",
                "date": str(d.get("date") or "")[:10],
                "verdict": d.get("verdict", ""),
            }
        except (OSError, ValueError):
            pass
    transfer = folder / "transfer.json"
    if transfer.is_file():
        try:
            d = json.loads(transfer.read_text(encoding="utf-8"))
            kind = d.get("source")
            if kind in LABELS:
                out = {
                    "source": kind,
                    "label": LABELS[kind],
                    "how": "recorded with flacmn",
                    "date": str(d.get("created") or "")[:10],
                }
                if d.get("clean"):
                    out["cleaned"] = True
                return out
        except (OSError, ValueError):
            pass
    if _too_fine(tracks):
        return {}
    from .cdcheck import SIDECAR, sidecar_source

    if (folder / SIDECAR).is_file():
        found = sidecar_source(folder)
        if found:
            return found
    logs = ripper_logs(folder)
    if logs:
        return {"pending": logs[0][1]}
    return {}


def pcm_crc(path: Path, start: int = 0) -> int | None:
    """CRC32 of a file's decoded audio as 16-bit little-endian PCM (EAC's copy CRC), carried on from `start` (for a
    whole-disc log), or None when it can't be decoded."""
    flac, ffmpeg = binaries.flac(), binaries.ffmpeg()
    if path.suffix.lower() == ".flac" and flac:
        cmd = [flac, "-d", "-s", "-c", "--force-raw-format", "--endian=little", "--sign=signed", str(path)]
    elif ffmpeg:
        cmd = [ffmpeg, "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    else:
        return None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **binaries.NO_WINDOW)
    except OSError:
        return None
    crc = start
    assert proc.stdout is not None
    with proc.stdout:
        while chunk := proc.stdout.read(1 << 20):
            crc = zlib.crc32(chunk, crc)
    return crc if proc.wait() == 0 else None


def verify(folder: Path, files: list, tracks: list = (), crc=pcm_crc) -> dict:
    """The source of an album with another ripper's log: its CRCs compared with the files' decoded audio. `files` are
    the album's audio files in track order. Answers as quick() does, never "pending": CD when every track matches,
    else {} with "mismatch" saying why (said once when the album arrives)."""
    found = quick(folder, tracks)
    if "pending" not in found:
        return found
    for path, ripper, text in ripper_logs(folder):
        crcs = log_crcs(text)
        if not crcs:
            if cue_tracks(folder) and cue_tracks(folder) == len(files):
                return {
                    "source": "cd",
                    "label": "CD",
                    "how": f"{ripper} log without checksums",
                    "ripper": ripper,
                    "log": path.name,
                    "unchecked": True,
                }
            continue
        if len(crcs) == 1 and len(files) > 1:  # a whole-disc image's log: one CRC over every track
            total: int | None = 0
            for f in files:
                total = crc(f, total) if total is not None else None
            mine = [total]
        else:
            mine = [crc(f) for f in files]
        if None in mine:
            return {"mismatch": "the files couldn't be decoded", "ripper": ripper, "log": path.name}
        mine = [f"{c:08X}" for c in mine]
        if len(mine) != len(crcs):
            return {
                "mismatch": f"the {ripper} log lists {len(crcs)} tracks, the folder has {len(files)}",
                "ripper": ripper,
                "log": path.name,
            }
        bad = [i + 1 for i, (a, b) in enumerate(zip(mine, crcs)) if a != b]
        if bad:
            return {
                "mismatch": f"{len(bad)} of {len(files)} tracks don't match the {ripper} log's checksums",
                "ripper": ripper,
                "log": path.name,
                "tracks": bad,
            }
        return {
            "source": "cd",
            "label": "CD",
            "how": f"{ripper} log, checksums match",
            "ripper": ripper,
            "log": path.name,
        }
    return {}
