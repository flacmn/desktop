"""Writing disc images (.bin + .cue): the tests' and the demo's stand-in CDs, and what the test burner "burns".

One raw .bin of 2352-byte sectors (16-bit little-endian stereo) and a cue sheet with what a disc carries beside the
audio: each track's INDEX 00 (its pregap) and INDEX 01, FLAGS PRE and DCP, ISRC, the disc's CATALOG (MCN), and
CD-Text as TITLE and PERFORMER. drive.ImageDrive reads them back.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .. import binaries
from .toc import COPY_PERMITTED, PRE_EMPHASIS, SECTOR_BYTES, msf


@dataclass
class ImageTrack:
    """One track of an image. `audio` and `pregap` are lists of pieces: bytes, or (path, byte offset, byte length)
    for audio that is in a file (a prepared WAV), so a whole album is never held in memory. The pregap is audio
    before INDEX 01 (silence for a plain gap, or a hidden track before track 1) and must be whole sectors."""

    audio: list = field(default_factory=list)
    pregap: list = field(default_factory=list)
    control: int = 0
    isrc: str = ""
    title: str = ""
    performer: str = ""


def piece_len(piece) -> int:
    return len(piece) if isinstance(piece, (bytes, bytearray)) else int(piece[2])


def _copy(piece, out) -> None:
    if isinstance(piece, (bytes, bytearray)):
        out.write(piece)
        return
    path, offset, length = piece
    with open(path, "rb") as fh:
        fh.seek(offset)
        left = length
        while left > 0:
            chunk = fh.read(min(left, 1 << 20))
            if not chunk:
                raise OSError(f"{path} ended early")
            out.write(chunk)
            left -= len(chunk)


def _quote(text: str) -> str:
    return '"' + (text or "").replace('"', "'") + '"'


def write_image(cue: Path, tracks: list, title: str = "", performer: str = "", mcn: str = "") -> Path:
    """Write <cue> and <cue>.bin beside it; returns the cue sheet's path."""
    cue = Path(cue)
    cue.parent.mkdir(parents=True, exist_ok=True)
    bin_path = cue.with_suffix(".bin")
    lines = []
    if mcn:
        lines.append(f"CATALOG {mcn}")
    if performer:
        lines.append(f"PERFORMER {_quote(performer)}")
    if title:
        lines.append(f"TITLE {_quote(title)}")
    lines.append(f'FILE "{bin_path.name}" BINARY')
    pos = 0  # bytes written so far
    tmp = bin_path.with_name(bin_path.name + ".part")
    with open(tmp, "wb") as out:
        for n, t in enumerate(tracks, 1):
            gap = sum(piece_len(p) for p in t.pregap)
            if gap % SECTOR_BYTES:
                raise ValueError(f"track {n}: the pregap is not whole sectors")
            lines.append(f"  TRACK {n:02d} AUDIO")
            flags = [name for bit, name in ((COPY_PERMITTED, "DCP"), (PRE_EMPHASIS, "PRE")) if t.control & bit]
            if flags:
                lines.append("    FLAGS " + " ".join(flags))
            if t.isrc:
                lines.append(f"    ISRC {t.isrc}")
            if t.title:
                lines.append(f"    TITLE {_quote(t.title)}")
            if t.performer:
                lines.append(f"    PERFORMER {_quote(t.performer)}")
            if gap:
                lines.append(f"    INDEX 00 {msf(pos // SECTOR_BYTES)}")
            lines.append(f"    INDEX 01 {msf(pos // SECTOR_BYTES + gap // SECTOR_BYTES)}")
            for p in t.pregap + t.audio:
                _copy(p, out)
            length = gap + sum(piece_len(p) for p in t.audio)
            pad = -length % SECTOR_BYTES  # a track ends on a whole sector
            out.write(b"\0" * pad)
            pos += length + pad
    os.replace(tmp, bin_path)
    cue.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cue


def decode_pcm(src: Path, out: Path) -> Path:
    """Any audio file as raw CD audio (16-bit/44.1 kHz stereo, little-endian) via ffmpeg; plain conversion, for
    test images (burn.py prepares real burns with the long resampling filter and dither)."""
    exe = binaries.ffmpeg() or shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg was not found")
    proc = subprocess.run(
        [
            exe,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-ac",
            "2",
            "-ar",
            "44100",
            "-f",
            "s16le",
            "-c:a",
            "pcm_s16le",
            str(out),
        ],
        capture_output=True,
        **binaries.NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"could not decode {src}: {proc.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return out


def read_wav_data(path: Path) -> tuple:
    """(byte offset, byte length) of the PCM data in a WAV file (its "data" chunk)."""
    with open(path, "rb") as fh:
        head = fh.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError(f"{path} is not a WAV file")
        while True:
            chunk = fh.read(8)
            if len(chunk) < 8:
                raise ValueError(f"{path} has no data chunk")
            size = int.from_bytes(chunk[4:], "little")
            if chunk[:4] == b"data":
                return fh.tell(), size
            fh.seek(size + (size & 1), 1)


def pcm_piece(path: Path, offset: int = 0, length: int | None = None) -> tuple:
    size = Path(path).stat().st_size
    return (str(path), offset, size - offset if length is None else length)
