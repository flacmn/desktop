"""A recorded side, read back: its waveform, where the music is, and where one track ends and the next begins.

A side is read once, in 50 ms windows (the loudest channel's RMS and peak of each), and the result cached beside it
(`.Side A.windows.npz`), so the waveform and the split points come back at once after that.

Split points come from one of three places:
  from_lengths  the release's track lengths (MusicBrainz): the boundaries fall where the lengths say, scaled to the
                side's music (a turntable or deck runs a little fast or slow), then each moves to the quietest stretch
                within a few seconds of it, so a cut lands in the gap rather than in the music.
  from_silence  the gaps themselves when there is no release: stretches of at least `min_gap` seconds that are near
                the side's own noise floor (surface noise or hiss, measured between the first and last music), each
                cut at its quietest window.
  from_count    a number of tracks: the longest gaps, and where there are too few, the longest tracks cut in two at
                their quietest point near the middle.
Each takes the span to split (the recording's start and end as the user set them); the music's own span otherwise.
Either way the user can move every point, add and remove them; split.py only proposes.
"""

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import binaries
from .inputs import full_scale
from .record import RAW, Side, _flac

WINDOW = 0.05  # seconds per analysis window
FLOOR_DB = -120.0
MUSIC_ABOVE = 18.0  # dB above the noise floor that counts as music (where a side's music starts and ends)
GAP_ABOVE = 8.0  # dB above the floor that still counts as a gap between tracks
MIN_GAP = 0.8  # seconds: shorter dips are inside a track
SEARCH = 8.0  # seconds either side of a length-based boundary to look for the gap
EDGE_GAP = 3.0  # seconds: a gap this close to the start or end isn't between tracks
LEAD = 0.25  # seconds kept before the first music and after the last


@dataclass
class Windows:
    rate: int
    frames: int
    rms_db: np.ndarray  # per window: the loudest channel's RMS, dBFS
    peak: np.ndarray  # per window: the largest sample, as a fraction of full scale

    @property
    def seconds(self) -> float:
        return self.frames / self.rate

    def at(self, seconds: float) -> int:
        return max(0, min(len(self.rms_db) - 1, int(seconds / WINDOW)))


def _cache(path: Path) -> Path:
    return path.with_name(f".{path.stem}.windows.npz")


def decode(path: Path, side: Side, start: int = 0, frames: int | None = None) -> np.ndarray:
    """Samples [start, start + frames) of a side (or to its end), as int32 (frames, channels)."""
    args = [_flac(), "-d", "-s", "-c", *RAW]
    if start:
        args.append(f"--skip={start}")
    if frames is not None:
        args.append(f"--until={start + frames}")
    proc = subprocess.run([*args, str(path)], capture_output=True, **binaries.NO_WINDOW)
    if proc.returncode != 0:
        raise ValueError(f"couldn't read {path.name}: {proc.stderr.decode('utf-8', 'replace').strip()[-200:]}")
    return unpack(proc.stdout, side.channels, side.bits)


def unpack(raw: bytes, channels: int, bits: int) -> np.ndarray:
    if bits == 16:
        return np.frombuffer(raw, "<i2").astype(np.int32).reshape(-1, channels)
    b = np.frombuffer(raw[: len(raw) // 3 * 3], np.uint8).reshape(-1, 3).astype(np.int32)
    v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    return np.where(v >= 1 << 23, v - (1 << 24), v).astype(np.int32).reshape(-1, channels)


def blocks(path: Path, side: Side, start: int = 0, frames: int | None = None, size: int = 1 << 16):
    """Samples [start, start + frames) of a side (or to its end) as int32 blocks (size, channels), streamed through
    flac, so a side of any length is read without holding it."""
    args = [_flac(), "-d", "-s", "-c", *RAW]
    if start:
        args.append(f"--skip={start}")
    if frames is not None:
        args.append(f"--until={start + frames}")
    proc = subprocess.Popen([*args, str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **binaries.NO_WINDOW)
    step = size * side.channels * side.bits // 8
    try:
        while True:
            data = proc.stdout.read(step)
            if not data:
                break
            while len(data) < step:  # a pipe can hand over less than asked
                more = proc.stdout.read(step - len(data))
                if not more:
                    break
                data += more
            usable = len(data) // (side.channels * side.bits // 8) * (side.channels * side.bits // 8)
            if usable:
                yield unpack(data[:usable], side.channels, side.bits)
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace").strip()
        proc.stderr.close()
        proc.wait()
    if proc.returncode != 0:
        raise ValueError(f"couldn't read {path.name}: {err[-200:]}")


def windows(path: Path, side: Side) -> Windows:
    """The side's windows, from the cache when it is newer than the side."""
    cache = _cache(path)
    if cache.exists() and cache.stat().st_mtime >= path.stat().st_mtime:
        with np.load(cache) as z:
            return Windows(int(z["rate"]), int(z["frames"]), z["rms_db"], z["peak"])
    w = _read_windows(path, side)
    np.savez(cache, rate=w.rate, frames=w.frames, rms_db=w.rms_db, peak=w.peak)
    return w


def _read_windows(path: Path, side: Side) -> Windows:
    """Read the whole side through flac's pipe, a window at a time (an hour at 24/96 is too big to hold at once)."""
    size = int(round(side.rate * WINDOW))
    frame_bytes = side.channels * side.bits // 8
    top = float(full_scale(side.bits))
    proc = subprocess.Popen(
        [_flac(), "-d", "-s", "-c", *RAW, str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **binaries.NO_WINDOW,
    )
    rms, peak, frames, rest = [], [], 0, b""
    step = size * frame_bytes

    def add(x: np.ndarray) -> None:
        n = -(-len(x) // size)  # whole windows, and a short last one
        for i in range(0, n, 4096):
            part = x[i * size : (i + 4096) * size]
            m = len(part) // size
            if m:
                blocks = part[: m * size].reshape(m, size, side.channels)
                rms.append(np.sqrt((blocks**2).mean(axis=1)).max(axis=1))
                peak.append(np.abs(blocks).max(axis=(1, 2)))
            if len(part) > m * size:
                tail = part[m * size :]
                rms.append(np.sqrt((tail**2).mean(axis=0)).max().reshape(1))
                peak.append(np.abs(tail).max().reshape(1))

    try:
        while data := proc.stdout.read(step * 200):
            data = rest + data
            whole = len(data) // step * step
            rest = data[whole:]
            if whole:
                x = unpack(data[:whole], side.channels, side.bits).astype(np.float64) / top
                frames += len(x)
                add(x)
        if rest:
            x = (
                unpack(rest[: len(rest) // frame_bytes * frame_bytes], side.channels, side.bits).astype(np.float64)
                / top
            )
            frames += len(x)
            add(x)
    finally:
        proc.stdout.close()
        proc.wait()
    r = np.concatenate(rms) if rms else np.zeros(0)
    p = np.concatenate(peak) if peak else np.zeros(0)
    with np.errstate(divide="ignore"):
        r_db = np.where(r > 0, 20 * np.log10(np.maximum(r, 1e-12)), FLOOR_DB)
    return Windows(side.rate, frames, r_db.astype(np.float32), p.astype(np.float32))


def overview(w: Windows, buckets: int = 1200) -> list:
    """The waveform to draw: each bucket's peak (0 to 1), for `buckets` buckets across the side."""
    if not len(w.peak):
        return []
    edges = np.linspace(0, len(w.peak), min(buckets, len(w.peak)) + 1).astype(int)
    return [round(float(w.peak[a:b].max()), 4) for a, b in zip(edges[:-1], edges[1:])]


# ---- where the music is ----------------------------------------------------------------------------------------------


def floor_db(w: Windows) -> float:
    """The side's noise floor: the quiet end of its windows (surface noise, hiss, or digital silence)."""
    return float(np.percentile(w.rms_db, 5)) if len(w.rms_db) else FLOOR_DB


def music_span(w: Windows) -> tuple:
    """(start, end) seconds of the music on the side, with a little of the lead-in and run-out kept."""
    loud = np.flatnonzero(w.rms_db >= floor_db(w) + MUSIC_ABOVE)
    if not loud.size:
        return 0.0, w.seconds
    start = max(0.0, loud[0] * WINDOW - LEAD)
    end = min(w.seconds, (loud[-1] + 1) * WINDOW + LEAD)
    return round(start, 3), round(end, 3)


def _gap_floor(w: Windows, span: tuple) -> float:
    inside = w.rms_db[w.at(span[0]) : w.at(span[1]) + 1]
    return float(np.percentile(inside, 2)) if inside.size else floor_db(w)


def gaps(w: Windows, span: tuple | None = None, min_gap: float = MIN_GAP) -> list:
    """The quiet stretches inside the music: [{"start", "end", "cut", "depth_db"}], cut at the quietest window."""
    span = span or music_span(w)
    a, b = w.at(span[0] + LEAD), w.at(span[1] - LEAD)
    if b <= a:
        return []
    level = w.rms_db[a:b]
    threshold = _gap_floor(w, span) + GAP_ABOVE
    quiet = np.concatenate([[False], level < threshold, [False]])
    edges = np.flatnonzero(np.diff(quiet.astype(np.int8)))
    out = []
    for s, e in zip(edges[::2], edges[1::2]):
        if (e - s) * WINDOW < min_gap:
            continue
        low = s + int(np.argmin(level[s:e]))
        music = float(np.median(level)) if level.size else 0.0
        out.append(
            {
                "start": round((a + s) * WINDOW, 3),
                "end": round((a + e) * WINDOW, 3),
                "cut": round((a + low + 0.5) * WINDOW, 3),
                "depth_db": round(music - float(level[low]), 1),
            }
        )
    return out


def from_silence(w: Windows, min_gap: float = MIN_GAP, span: tuple | None = None) -> list:
    """Split points (seconds) at the gaps between tracks."""
    return [g["cut"] for g in gaps(w, span, min_gap=min_gap)]


def _quietest(w: Windows, a: float, b: float) -> float:
    i, j = w.at(a), w.at(b) + 1
    return round((i + int(np.argmin(w.rms_db[i:j])) + 0.5) * WINDOW, 3) if j > i else round((a + b) / 2, 3)


def from_count(w: Windows, count: int, span: tuple | None = None) -> list:
    """Split points (seconds) for `count` tracks: at the longest gaps; with too few gaps, the longest tracks are cut
    near their middle, where it is quietest."""
    start, end = span or music_span(w)
    if count < 2:
        return []
    inside = [g for g in gaps(w, (start, end), min_gap=0.3) if start + EDGE_GAP < g["cut"] < end - EDGE_GAP]
    found = sorted(inside, key=lambda g: g["end"] - g["start"], reverse=True)
    points = sorted(g["cut"] for g in found[: count - 1])
    while len(points) < count - 1:
        cuts = [start, *points, end]
        a, b = max(zip(cuts[:-1], cuts[1:]), key=lambda ab: ab[1] - ab[0])
        if b - a < 1.0:
            break
        third = (b - a) / 3
        points = sorted([*points, _quietest(w, a + third, b - third)])
    return points


def from_lengths(w: Windows, lengths: list, search: float = SEARCH, span: tuple | None = None) -> list:
    """Split points (seconds) for tracks of these lengths (seconds; None for unknown, shared out evenly): where the
    lengths put them across the side's music, each moved to the quietest point within `search` seconds, preferring a
    gap found there."""
    if len(lengths) < 2:
        return []
    known = [x for x in lengths if x]
    fill = (sum(known) / len(known)) if known else 1.0
    lengths = [x or fill for x in lengths]
    start, end = span or music_span(w)
    scale = (end - start) / sum(lengths)
    found = gaps(w, (start, end))
    points, at = [], start
    for length in lengths[:-1]:
        at += length * scale
        near = [g for g in found if abs(g["cut"] - at) <= search]
        if near:
            cut = min(near, key=lambda g: abs(g["cut"] - at))["cut"]
        else:
            a, b = w.at(at - search), w.at(at + search) + 1
            cut = (a + int(np.argmin(w.rms_db[a:b])) + 0.5) * WINDOW
        points.append(round(cut, 3))
    return sorted(points)


def segments(w: Windows, points: list) -> list:
    """[(start, end)] seconds of each track on the side: from the music's start to the first point, between points,
    and from the last point to the music's end."""
    start, end = music_span(w)
    cuts = [start, *sorted(p for p in points if start < p < end), end]
    return [(round(a, 3), round(b, 3)) for a, b in zip(cuts[:-1], cuts[1:])]


def wav_bytes(samples: np.ndarray, rate: int, bits: int) -> bytes:
    """A 16-bit WAV of these samples, for listening around a split point (every browser plays 16-bit WAV)."""
    import io
    import wave

    shift = bits - 16
    x = (samples >> shift if shift > 0 else samples).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(samples.shape[1] if samples.ndim > 1 else 1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(x.tobytes())
    return buf.getvalue()


def clock(seconds: float) -> str:
    m, s = divmod(max(0.0, seconds), 60)
    return f"{int(m)}:{int(math.floor(s)):02d}"
