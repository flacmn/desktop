"""Audio for the player, from the library's own files: waveform peaks, spectrogram pictures and a per-track
lossy-codec check, computed with ffmpeg and cached (keyed by the file's size and time) so they are instant the next
time.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from .. import binaries, library_index, paths, spectral, volumes

PEAK_RATE = 11025  # decode rate for waveform peaks: plenty for min/max per pixel
ANALYSIS_SECONDS = 12.0
ANALYSIS_POINTS = (0.3, 0.55, 0.8)
ANALYSIS_VERSION = 6  # the verdict rules' version: a check made under older rules is made again
GRID_SETTLED_BELOW = 1.0  # a middle excerpt's frame-grid contrast under this needs no more excerpts...
GRID_SETTLED_AT = 4.0  # ...nor one at or above this (decide.GRID_FIRM)
REACH_BANDS = 256  # the plot's bands (quality.js asks spectrum3d for 256)
REACH_RANGE_DB = 60.0  # a moment's highest frequency: its top band within 60 dB of its loudest (the plot's)
REACH_PERCENTILE = 90  # "reaches": where 90 % of moments stop, so one click or crash doesn't set it
CHUNK = 1 << 20
# clipping, measured on the excerpts analyze already decodes (no decode of its own): runs of identical samples at the
# song's own peak, as checkmn's clipping check counts them (CLIP_* in its thresholds.py)
CLIP_MIN_RUN = 4  # identical samples at the peak in a row
CLIP_NEAR_PEAK = 10 ** (-3.0 / 20)  # only a peak this close to full scale (-3 dBFS) can be clipping


class AudioError(RuntimeError):
    pass


def _ffmpeg() -> str:
    exe = binaries.ffmpeg()
    if not exe:
        raise AudioError(
            "ffmpeg was not found. Install it (it must be on PATH) or put it in packaging/bin; "
            "Settings > Tools shows what the app found"
        )
    return exe


# ---- derived data: computed from a local file and cached next to it ---------------------------------------------


def _derived(path: Path, kind: str, ext: str) -> Path:
    """Where a picture or JSON derived from `path` is kept, in the cache: by the file's drive and place on it
    (volumes.file_key, so a removable drive mounted at a new path keeps its checks), size and time. A file time
    exactly an hour off (a FAT32 drive after the clocks change) finds what was made before, and so does one made
    before drives were recognised (filed by the full path)."""
    stat, ident = path.stat(), volumes.file_key(path)
    idents = [ident] + ([str(path.resolve())] if ident != str(path.resolve()) else [])
    first = None
    for i in idents:
        for shift in library_index.CLOCK_SHIFTS:
            key = hashlib.sha1(f"{i}\0{stat.st_size}\0{int(stat.st_mtime) + shift}\0{kind}".encode()).hexdigest()
            out = paths.cache_dir() / "derived" / key[:2] / f"{key}.{ext}"
            if out.exists():
                return out
            first = first or out
    return first


def duration_of(path: Path) -> float:
    from ..tagfile import audio_info

    try:
        return float(audio_info(path).length or 0)
    except Exception:
        return 0.0


def peaks(path: Path, n: int = 1600) -> dict:
    """{"duration", "n", "peaks": [max0, min0, max1, min1, ...]} in -1..1, n pairs across the whole track."""
    n = max(64, min(int(n), 20000))
    out_path = _derived(path, f"peaks{n}", "json")
    if out_path.exists():
        return json.loads(out_path.read_text(encoding="utf-8"))
    duration = duration_of(path)
    cmd = [
        _ffmpeg(),
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(PEAK_RATE),
        "-f",
        "f32le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=300, **binaries.NO_WINDOW)
    if proc.returncode != 0:
        raise AudioError(proc.stderr.decode("utf-8", "replace").strip()[:200] or "ffmpeg could not decode the track")
    x = np.frombuffer(proc.stdout, dtype="<f4")
    if not len(x):
        raise AudioError("no audio decoded")
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    starts = np.linspace(0, len(x), n + 1).astype(int)[:-1]
    hi, lo = np.maximum.reduceat(x, starts), np.minimum.reduceat(x, starts)
    pairs = np.empty(2 * n, dtype=np.float32)
    pairs[0::2], pairs[1::2] = hi, lo
    data = {"duration": round(duration or len(x) / PEAK_RATE, 3), "n": n, "peaks": [round(float(v), 4) for v in pairs]}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data), encoding="utf-8")
    return data


def spectrogram_png(path: Path, width: int = 1200, height: int = 400, legend: bool = False) -> bytes:
    """The whole track as a spectrogram picture (time across, frequency up to Nyquist, linear), via ffmpeg."""
    width, height = max(200, min(int(width), 4000)), max(100, min(int(height), 2000))
    out_path = _derived(path, f"spec{width}x{height}{int(legend)}", "png")
    if out_path.exists():
        return out_path.read_bytes()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.stem + f".{os.getpid()}.{threading.get_ident()}.png")
    filt = (
        f"showspectrumpic=s={width}x{height}:mode=combined:color=intensity:scale=log:fscale=lin"
        f":legend={1 if legend else 0}:gain=1:drange=120"
    )
    cmd = [_ffmpeg(), "-nostdin", "-v", "error", "-y", "-i", str(path), "-lavfi", filt, "-frames:v", "1", str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, timeout=300, **binaries.NO_WINDOW)
    if proc.returncode != 0 or not tmp.exists():
        raise AudioError(
            proc.stderr.decode("utf-8", "replace").strip()[:200] or "ffmpeg could not draw the spectrogram"
        )
    tmp.replace(out_path)
    return out_path.read_bytes()


def spectrum3d(path: Path, slices: int = 40, bins: int = 128) -> dict:
    """The track as a waterfall for the 3D spectrogram: `slices` moments spread over the whole track, each the
    spectrum (0 Hz to Nyquist, `bins` linear bands) of about 0.2 s of audio, scaled to 0..1 over -90..0 dB.
    {"duration", "sample_rate", "nyquist_hz", "slices", "bins", "levels": [[...bins] * slices], "times": [...]}"""
    slices, bins = max(8, min(int(slices), 480)), max(32, min(int(bins), 512))  # up to 480 for the flat view
    out_path = _derived(path, f"spec3d{slices}x{bins}", "json")
    if out_path.exists():
        return json.loads(out_path.read_text(encoding="utf-8"))
    duration, rate = duration_of(path), sample_rate_of(path)
    if not duration or not rate:
        raise AudioError("cannot read the track's length or sample rate")
    n_fft = 8192
    hops = 4  # averaged FFT frames per slice (~0.2 s at 44.1 kHz)
    need = n_fft * hops
    times = [duration * (i + 0.5) / slices for i in range(slices)]
    starts = [max(0, min(int(t * rate) - need // 2, int(duration * rate) - need)) for t in times]
    window = np.hanning(n_fft).astype(np.float32)
    edges = np.linspace(0, n_fft // 2, bins + 1).astype(int)
    cmd = [_ffmpeg(), "-nostdin", "-v", "error", "-i", str(path), "-ac", "1", "-f", "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **binaries.NO_WINDOW)
    levels, pos, buf = [], 0, np.zeros(0, dtype=np.float32)
    try:
        for start in starts:  # read the decoded stream once, keeping only the bits we need
            while pos + len(buf) < start + need:
                chunk = proc.stdout.read(CHUNK * 4)
                if not chunk:
                    break
                buf = np.concatenate([buf, np.frombuffer(chunk, dtype="<f4")])
                if pos + len(buf) < start:  # skip ahead: drop what lies before this slice
                    pos += len(buf)
                    buf = np.zeros(0, dtype=np.float32)
            lo = max(0, start - pos)
            seg = buf[lo : lo + need]
            if len(seg) < need:
                seg = np.pad(seg, (0, need - len(seg)))
            power = np.zeros(n_fft // 2 + 1)
            for h in range(hops):
                frame = seg[h * n_fft : (h + 1) * n_fft] * window
                power += np.abs(np.fft.rfft(frame)) ** 2
            power /= hops
            band = np.array([power[a : max(a + 1, b)].mean() for a, b in zip(edges[:-1], edges[1:])])
            db = 10 * np.log10(band / (np.sum(window) ** 2 / 4) + 1e-12)
            levels.append([round(float(v), 3) for v in np.clip((db + 90) / 90, 0, 1)])
            drop = max(0, start + need // 2 - pos)  # keep the tail: the next slice may overlap
            buf, pos = buf[drop:], pos + drop
    finally:
        proc.kill()
        proc.wait()
    data = {
        "duration": round(duration, 3),
        "sample_rate": rate,
        "nyquist_hz": rate / 2,
        "slices": slices,
        "bins": bins,
        "levels": levels,
        "times": [round(t, 2) for t in times],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data), encoding="utf-8")
    return data


def _decode_window(path: Path, start: float, seconds: float, channels: int = 1) -> np.ndarray:
    """`seconds` of the track from `start` as float samples: mono (1-D), or (samples, channels) for channels=2 (a
    mono file comes out as two equal channels)."""
    cmd = [
        _ffmpeg(),
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{start:.2f}",
        "-t",
        f"{seconds:.2f}",
        "-i",
        str(path),
        "-ac",
        str(channels),
        "-f",
        "f32le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, **binaries.NO_WINDOW)
    x = np.frombuffer(proc.stdout, dtype="<f4")
    return x if channels == 1 else x[: len(x) // channels * channels].reshape(-1, channels)


def sample_rate_of(path: Path) -> int:
    from ..tagfile import audio_info

    try:
        return int(audio_info(path).sample_rate or 0)
    except Exception:
        return 0


def reach_tops(x: np.ndarray, rate: int) -> list:
    """Each moment's highest frequency in `x` (mono samples), in Hz, by the rule Check quality's plot draws its line
    with (drawFlat/highest in quality.js): ~0.2 s moments (four 8192-sample frames, as spectrum3d), 256 bands up to
    Nyquist, the top band within 60 dB of the moment's loudest and above -84 dB; a moment under -75 dB is silence."""
    n_fft, hops = 8192, 4
    need = n_fft * hops
    window = np.hanning(n_fft).astype(np.float32)
    norm = np.sum(window) ** 2 / 4
    edges = np.linspace(0, n_fft // 2, REACH_BANDS + 1).astype(int)
    nyquist = rate / 2
    tops = []
    for start in range(0, len(x) - need + 1, need):
        seg = x[start : start + need]
        power = np.zeros(n_fft // 2 + 1)
        for h in range(hops):
            power += np.abs(np.fft.rfft(seg[h * n_fft : (h + 1) * n_fft] * window)) ** 2
        power /= hops
        band = np.array([power[a : max(a + 1, b)].mean() for a, b in zip(edges[:-1], edges[1:])])
        db = 10 * np.log10(band / norm + 1e-12)
        peak = float(db.max())
        if peak < -75:
            continue
        above = np.nonzero(db >= max(peak - REACH_RANGE_DB, -84.0))[0]
        if len(above):
            tops.append((int(above[-1]) + 1) / REACH_BANDS * nyquist)
    return tops


def analyze(path: Path) -> dict:
    """The V3 check on one whole local track: three windows, the same measurement and verdicts as spectral.py.
    {"verdict", "detail", "sample_rate", "nyquist_hz", "top_hz", "cutoff_hz", "step_db", "windows": [...]}.
    `top_hz` is how high the sound reaches, measured (reach_tops over the three windows, REACH_PERCENTILE); None when
    every moment is silent. `nyquist_hz` is only the most the file can hold."""
    out_path = _derived(path, "analysis", "json")
    known = cached_analysis(path)
    if known is not None and "clipping" in known:
        return known
    duration, rate = duration_of(path), sample_rate_of(path)
    if known is not None and duration and rate:
        # measured before clipping was: the same excerpts decoded once more for it, once; the verdict and its measures
        # stand
        try:
            known["clipping"] = clipping(
                [_decode_window(path, s, n, channels=2) for s, n in excerpts(duration, rate)],
                duration,
                rate,
                bits_of(path),
            )
        except Exception:  # noqa: BLE001 - clipping is extra: left unmeasured
            return known
        _keep(out_path, known)
        return known
    if known is not None:
        return known
    if not duration or not rate:
        raise AudioError("cannot read the track's length or sample rate")
    from .. import codec_traces

    windows, tops, monos, stereo, decoded = [], [], [], [], []
    for start, seconds in excerpts(duration, rate):
        xs = _decode_window(path, start, seconds, channels=2)
        decoded.append(xs)
        x = xs.mean(axis=1) if len(xs) else np.zeros(0, dtype=np.float32)
        windows.append(spectral.analyze_samples(path.name, x, rate))
        tops += reach_tops(x, rate)
        if windows[-1].flag != "unusable":
            monos.append(x[int(spectral.SKIP_SECONDS * rate) :])
            stereo.append(xs)
    # the frame grid (0.8 s an excerpt): the middle excerpt first; the others only when it is neither clearly
    # without a grid nor firm (on the test set this settled 508 of 580 songs with one excerpt, 5 detections fewer)
    grids = []
    order = sorted(range(len(monos)), key=lambda i: abs(i - (len(monos) - 1) / 2))
    for n, i in enumerate(order):
        g = codec_traces.grid(monos[i], rate)
        if g:
            grids.append(g)
        if n == 0 and g and (g["contrast"] < GRID_SETTLED_BELOW or g["contrast"] >= GRID_SETTLED_AT):
            break
    # MP3's grid (mp3_grid.py, 0.8 s an excerpt): the middle excerpt first, the others while it's unsettled
    from .. import decide, mp3_grid

    mp3_grids = []
    for n, i in enumerate(order):
        g = mp3_grid.grid(monos[i], rate)
        if g:
            mp3_grids.append(g)
        if n == 0 and g and (g["contrast"] < decide.MP3_GRID_SETTLED or g["contrast"] >= decide.MP3_GRID_FIRM):
            break
    result = spectral.classify(windows, rate)
    flagged = [w for w in result.windows if w.flag != "unusable" and w.step_db >= spectral.STEP_MILD_DB]
    worst = max(flagged, key=lambda w: w.step_db) if flagged else None
    top_hz = round(float(np.percentile(tops, REACH_PERCENTILE))) if tops else None
    # dropouts just under the edge: the excerpts' steady step if they agree, else how high the sound reaches
    steps = [w for w in result.windows if w.flag != "unusable" and w.step_db >= 10]
    edge = (
        sum(w.cutoff_hz for w in steps) / len(steps)
        if len(steps) >= 2 and max(w.cutoff_hz for w in steps) - min(w.cutoff_hz for w in steps) < 400
        else top_hz
    )
    drop = codec_traces.dropouts(np.concatenate(stereo), rate, edge) if stereo else None
    data = {
        "verdict": result.verdict,
        "detail": result.detail,
        "sample_rate": rate,
        "nyquist_hz": rate / 2,
        "top_hz": top_hz,
        "grid": grids,
        "mp3_grid": mp3_grids,
        "dropouts": drop,
        "dropout_edge_hz": round(edge) if edge else None,
        "cutoff_hz": round(worst.cutoff_hz) if worst else None,
        "step_db": round(worst.step_db, 1) if worst else None,
        "windows": [
            {
                "cutoff_hz": round(w.cutoff_hz),
                "step_db": round(w.step_db, 1),
                "flag": w.flag,
                "seconds": round(w.seconds, 1),
            }
            for w in result.windows
        ],
        "clipping": clipping(decoded, duration, rate, bits_of(path)),
        "analysed_at": time.time(),
        "version": ANALYSIS_VERSION,
    }
    _keep(out_path, data)
    return data


def _keep(out_path: Path, data: dict) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # under a name of its own, then moved into place: Scan audio measures several songs at once, and the album's page
    # may read this while it's written
    tmp = out_path.with_name(f"{out_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, out_path)


def excerpts(duration: float, rate: int) -> list:
    """[(start, seconds)] of the three excerpts analyze decodes."""
    seconds = min(ANALYSIS_SECONDS, max(4.5, duration / 4))
    return [(max(0.0, min(duration - seconds, duration * frac - seconds / 2)), seconds) for frac in ANALYSIS_POINTS]


def bits_of(path: Path) -> int:
    from ..tagfile import audio_info

    try:
        return int(audio_info(path).bits or 0)
    except Exception:  # noqa: BLE001 - unknown: a 16-bit step is the tolerance
        return 0


def clipping(parts: list, duration: float, rate: int, bits: int = 0) -> dict:
    """Clipping in the decoded excerpts `parts` ((samples, channels) floats each): {"runs", "longest", "samples",
    "peak_dbfs", "seconds", "song_runs"}. A run is CLIP_MIN_RUN or more identical samples in one channel at the
    excerpts' peak (within one step of the file's bit depth), counted only when that peak is within 3 dBFS of full
    scale: a clipped master's flat tops, at full scale or just under it after a limiter, as checkmn counts them.
    `song_runs` is the runs scaled from the excerpts to the whole song, which decide.clipping_finding reads."""
    parts = [p for p in parts if len(p)]
    seconds = sum(len(p) for p in parts) / rate if rate else 0.0
    peak = max((float(np.abs(p).max()) for p in parts), default=0.0)
    out = {
        "runs": 0,
        "longest": 0,
        "samples": 0,
        "seconds": round(seconds, 1),
        "peak_dbfs": round(20 * np.log10(peak), 2) if peak > 0 else None,
        "song_runs": 0,
    }
    if peak < CLIP_NEAR_PEAK:
        return out
    step = 2.0 ** -((bits or 16) - 1)
    for p in parts:
        for c in range(p.shape[1]):
            v = p[:, c]
            cut = np.flatnonzero(v[1:] != v[:-1]) + 1
            starts = np.concatenate(([0], cut))
            lengths = np.diff(np.concatenate((starts, [len(v)])))
            at = (np.abs(v[starts]) >= peak - step) & (lengths >= CLIP_MIN_RUN)
            if at.any():
                out["runs"] += int(at.sum())
                out["longest"] = max(out["longest"], int(lengths[at].max()))
                out["samples"] += int(lengths[at].sum())
    out["song_runs"] = round(out["runs"] * max(1.0, duration / seconds)) if seconds else out["runs"]
    return out


def cached_analysis(path: Path) -> dict | None:
    """The track's check if it has been made before (analyze), without making it: None otherwise."""
    try:
        out_path = _derived(path, "analysis", "json")
        data = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == ANALYSIS_VERSION else None


def bits_used(path: Path, bits: int, *, cached_only: bool = False) -> int | None:
    """How many of a lossless file's `bits` the audio really uses: 16 for a "24-bit" file whose low 8 bits are always
    zero (16-bit audio padded out), else `bits`. Read from 20 s in the middle of the track; cached like analyze."""
    if bits != 24:  # 16-bit has nothing to pad; 32-bit files are rare enough to trust
        return bits
    out_path = _derived(path, f"bits{bits}", "json")
    if out_path.exists():
        return json.loads(out_path.read_text(encoding="utf-8"))["used"]
    if cached_only:
        return None
    start = max(0.0, duration_of(path) / 2 - 10)
    # 32-bit float holds a 24-bit sample exactly (the bundled ffmpeg makes float, not 32-bit integer, PCM)
    cmd = [
        _ffmpeg(),
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{start:.2f}",
        "-t",
        "20",
        "-i",
        str(path),
        "-f",
        "f32le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, **binaries.NO_WINDOW)
    x = np.frombuffer(proc.stdout, dtype="<f4")
    if not len(x) or not np.any(x):
        return None  # silence says nothing about the bits
    samples = np.round(x.astype(np.float64) * (1 << 23)).astype(np.int64)
    used = bits if np.any(samples & 0xFF) else 16  # the low 8 of the 24 bits: always zero when padded
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"used": used}), encoding="utf-8")
    return used


def transcode_wav(path: Path):
    """A WAV stream of a local track, for a web view that cannot play FLAC itself. Yields bytes."""
    proc = subprocess.Popen(
        [_ffmpeg(), "-nostdin", "-v", "error", "-i", str(path), "-f", "wav", "pipe:1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **binaries.NO_WINDOW,
    )
    try:
        while True:
            chunk = proc.stdout.read(CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        proc.kill()
        proc.wait()


def pcm_stream(path: Path, rate: int, start: float = 0.0):
    """The track decoded for the window's gapless player (static/js/engine.js): 32-bit float stereo, interleaved,
    little-endian, at the window's own sample rate, from `start` seconds. Mono is sent on both channels, more than two
    channels are mixed down. Yields bytes; stopping the read stops ffmpeg."""
    rate = rate if 8000 <= rate <= 384000 else 48000
    cmd = [_ffmpeg(), "-nostdin", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path), "-map", "0:a:0", "-ac", "2", "-ar", str(rate), "-f", "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **binaries.NO_WINDOW)
    try:
        while True:
            chunk = proc.stdout.read1(CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        proc.kill()
        proc.wait()


def inside(path: Path, roots: list) -> bool:
    """Is `path` a file inside one of `roots` (after resolving links and '..')? Guards the local-file endpoints."""
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    for root in roots:
        try:
            if real.is_relative_to(Path(root).resolve()):
                return real.is_file()
        except (OSError, RuntimeError):
            continue
    return False
