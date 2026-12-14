"""The sound path checked: a song playing in flacmn recorded back through an input (This Mac's sound, or a cable from
the output to an input) and compared with its file, sample by sample.

The recording is found in the file by cross-correlation (to a fraction of a sample), the level difference is fitted,
and what's left is the difference: none at all is bit-perfect. A song at 48 kHz played with flacmn's volume at full can
arrive bit-perfect through This Mac's sound; one at 44.1 kHz is resampled to 48 kHz on the way, which leaves a small
difference (`difference_db`, far below the music).
"""

from __future__ import annotations

from pathlib import Path
from collections.abc import Callable

import numpy as np

from .inputs import Input, InputError, decode

RECORD_SECONDS = 10.0
BEFORE, AFTER = 3.0, 5.0  # how much of the file around where the song was said to be is searched
EDGE = 0.05  # seconds left out at each end after a fractional shift (its ringing)
MARGIN = 48000  # samples of the file either side of the part shifted (the shift's tails are long)
SILENT_DB = -70.0
FOUND_DB = -20.0  # what's left once lined up: more than this, and it wasn't the song (resampled: ~-60)


class LoopbackError(RuntimeError):
    pass


def source_format(path: Path) -> tuple:
    """(rate, bits) of the file; bits 0 for a lossy one."""
    from .. import tagfile

    try:
        info = tagfile.audio_info(path)
    except (tagfile.TagError, OSError, ValueError) as exc:
        raise LoopbackError(f"{path.name} isn't an audio file flacmn can read") from exc
    return int(info.sample_rate or 0), int(info.bits or 0)


def _aligned(ref: np.ndarray, lag: int, n: int, frac: float) -> np.ndarray:
    """ref[lag + frac : lag + frac + n], a fraction of a sample on, by FFT. The file around it is faded in and out
    beyond a guard, so the FFT's wrap-around doesn't reach the part used."""
    lo, hi = max(0, lag - MARGIN), min(len(ref), lag + n + MARGIN)
    part = ref[lo:hi].copy()
    for count, at_start in ((lag - lo, True), (hi - lag - n, False)):
        ramp = min(count, 4096)
        if ramp:
            fade = (0.5 - 0.5 * np.cos(np.pi * np.arange(ramp) / ramp))[:, None]
            if at_start:
                part[:ramp] *= fade
            else:
                part[len(part) - ramp :] *= fade[::-1]
    k = np.fft.rfftfreq(len(part))
    moved = np.fft.irfft(np.fft.rfft(part, axis=0) * np.exp(2j * np.pi * k * frac)[:, None], n=len(part), axis=0)
    return moved[lag - lo : lag - lo + n]


def _left(rec: np.ndarray, seg: np.ndarray, edge: int) -> tuple:
    """(gain, the difference's energy, the recording's) with the level fitted, `edge` samples left out at each end."""
    r, s = rec[edge : len(rec) - edge], seg[edge : len(seg) - edge]
    gain = float(np.sum(r * s) / (np.sum(s * s) + 1e-30))
    return gain, float(np.sum((r - gain * s) ** 2)), float(np.sum(r**2))


def _fraction(rec: np.ndarray, ref: np.ndarray, lag: int, rate: int) -> float:
    """The fraction of a sample (-1 to 1) that best lines the recording's first second up with the file."""
    from scipy.optimize import minimize_scalar

    n, edge = min(len(rec), rate), int(EDGE * rate)
    best = minimize_scalar(
        lambda f: _left(rec[:n], _aligned(ref, lag, n, f), edge)[1],
        bounds=(-1.0, 1.0),
        method="bounded",
        options={"xatol": 1e-5},
    )
    return float(best.x)


def compare(
    recorded: np.ndarray,
    bits: int,
    reference: np.ndarray,
    rate: int,
    *,
    ref_start: float = 0.0,
    source_rate: int = 0,
    source_bits: int = 0,
) -> dict:
    """`recorded`: int samples of `bits` bits; `reference`: float samples of the file in [-1, 1], at the same rate and
    longer than the recording, starting `ref_start` seconds into the file."""
    scale = float(1 << (bits - 1))
    rec = recorded.astype(np.float64) / scale
    ref = reference.astype(np.float64)
    n, m = len(rec), len(ref)
    if n < rate or m < n:
        raise LoopbackError("the recording is too short to compare")
    level = 10 * np.log10(np.mean(rec**2) + 1e-30)
    if level < SILENT_DB:
        raise LoopbackError("nothing was heard: is the song playing, and the sound not muted?")

    # where in the file the recording is: the peak of the cross-correlation, over lags that keep it inside the file.
    # Of the first differences: they lean on the detail (attacks, the treble) rather than steady tones, which also
    # line up a beat or a bar away
    a, b = np.diff(rec.mean(axis=1), prepend=0.0), np.diff(ref.mean(axis=1), prepend=0.0)
    size = 1 << int(np.ceil(np.log2(n + m)))
    corr = np.fft.irfft(np.fft.rfft(b, size) * np.conj(np.fft.rfft(a, size)), size)[: m - n + 1]
    lag = int(np.argmax(corr))
    seg = ref[lag : lag + n]

    want = np.clip(np.round(seg * scale), -scale, scale - 1).astype(np.int64)
    exact = bool(np.array_equal(recorded.astype(np.int64), want))

    # a fraction of a sample (a resampler's delay), then the level that fits best; what's left is the difference
    frac = 0.0 if exact else _fraction(rec, ref, lag, rate)
    if frac:
        seg = _aligned(ref, lag, n, frac)
    gain, left, energy = _left(rec, seg, int(EDGE * rate) if frac else 0)
    diff_db = 10 * np.log10(left / (energy + 1e-30) + 1e-30)
    if not exact and diff_db > FOUND_DB:
        raise LoopbackError(
            "this song wasn't found in what was recorded: was something else playing too, or did the song move on?"
        )
    if exact:
        gain, diff_db = 1.0, None
    return {
        "bit_perfect": exact,
        "seconds": round(n / rate, 2),
        "at": round(ref_start + (lag + frac) / rate, 7),  # where in the song the recording starts
        "gain_db": round(float(20 * np.log10(abs(gain) + 1e-30)), 3),  # the recording's level against the file's
        "difference_db": None if diff_db is None else round(float(diff_db), 1),  # what's left, against the music
        "inverted": bool(gain < 0),
        "level_db": round(float(level), 1),
        "rate": rate,
        "bits": bits,
        "source_rate": source_rate,
        "source_bits": source_bits,
        "resampled": bool(source_rate and source_rate != rate),
    }


def record(
    inp: Input,
    seconds: float,
    *,
    stop: Callable[[], bool] = lambda: False,
    progress: Callable[[dict], None] = lambda e: None,
) -> np.ndarray:
    block = max(1, inp.info.rate // 10)
    got, total, gaps = [], 0, 0
    with inp:
        while total < seconds * inp.info.rate and not stop():
            data, overflowed = inp.read(block)
            if not len(data):
                break
            gaps += overflowed
            got.append(data)
            total += len(data)
            progress({"stage": "record", "seconds": round(total / inp.info.rate, 2), "of": seconds})
    if gaps:
        raise LoopbackError("audio went missing while recording (the computer was busy): try again")
    if stop():
        raise LoopbackError("stopped")
    return np.concatenate(got) if got else np.zeros((0, inp.info.channels), np.int32)


def check(
    inp: Input,
    path: Path,
    at: float,
    *,
    seconds: float = RECORD_SECONDS,
    stop: Callable[[], bool] = lambda: False,
    progress: Callable[[dict], None] = lambda e: None,
    reference: np.ndarray | None = None,
) -> dict:
    """Record `seconds` from `inp` while `path` plays (it was at `at` seconds when asked), then compare. `reference`
    (the whole file at the input's rate) is for tests; otherwise the part needed is decoded with ffmpeg."""
    path = Path(path)
    source_rate, source_bits = source_format(path) if reference is None else (inp.info.rate, inp.info.bits)
    rate = inp.info.rate
    start = max(0.0, at - BEFORE)
    recorded = record(inp, seconds, stop=stop, progress=progress)
    progress({"stage": "compare"})
    if reference is None:
        try:
            ref = decode(path, rate, inp.info.channels, start=start, seconds=seconds + BEFORE + AFTER)
        except InputError as exc:
            raise LoopbackError(str(exc)) from exc
    else:
        ref = reference[int(start * rate) : int((start + seconds + BEFORE + AFTER) * rate)]
    if len(ref) < len(recorded):
        raise LoopbackError("the song ends too soon after here: start it earlier")
    out = compare(recorded, inp.info.bits, ref, rate, ref_start=start, source_rate=source_rate, source_bits=source_bits)
    out["file"] = path.name
    return out
