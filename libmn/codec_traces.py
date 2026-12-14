"""Traces a lossy codec leaves in decoded audio that a filter can't. Where the sound stops is no proof of a codec: FM radio (15 kHz), a
converter's or a master's steep filter (19.5-21 kHz) and a resampler stop the sound as sharply as an encoder. These
two measures look at what only a codec does:

  frame grid   AAC and Vorbis code audio in overlapping 2048-sample frames (hop 1024) of a fixed window shape. At the
               encoder's own framing, re-transforming the decoded audio gives back its quantised coefficients, many of
               them exactly zero; one sample off, they smear. A sharp peak of near-zero coefficients at one of the
               1024 offsets is the codec's grid (the idea of Derrien, JAES 2019, and the inverse decoder, Herre &
               Schug, AES 2000). The window that peaks names the codec: KBD or sine is AAC, Vorbis's own is Vorbis.
               On the test set: real sources at most 0.93 contrast, AAC 256 median 23, Vorbis q6 44.
  dropouts     An encoder decides frame by frame whether to spend bits on the band just under its cutoff, so that
               band vanishes in some frames while the band a few kHz lower plays on; a linear filter moves the two
               together. Survives resampling (an MP3 320 played out at 48 kHz). On the test set: real sources at most
               0.031 of frames, MP3 128-320 and V0 median 0.03-0.19.

Neither needs sound above an encoder's cutoff; both need music with some treble. Each returns plain numbers; the call
is decide.track_verdict's.
"""

from __future__ import annotations


import numpy as np

N = 2048  # AAC/Vorbis long block
HOP = N // 2
GRID_FRAMES = 10  # frames compared at each offset
GRID_BAND_HZ = (2_000.0, 16_000.0)
GRID_CHUNK = 32  # offsets transformed at once (memory: about 15 MB a CD excerpt)
ZERO_RATIO = 1e-3  # "near zero": under a thousandth of the frame's median in the band


def _kbd(n: int, alpha: float = 4.0) -> np.ndarray:
    k = np.kaiser(n // 2 + 1, np.pi * alpha)
    c = np.cumsum(k[:-1])
    half = np.sqrt(c / c[-1])
    return np.concatenate([half, half[::-1]])


def _sine(n: int) -> np.ndarray:
    return np.sin(np.pi * (np.arange(n) + 0.5) / n)


def _vorbis(n: int) -> np.ndarray:
    return np.sin(np.pi / 2 * np.sin(np.pi * (np.arange(n) + 0.5) / n) ** 2)


WINDOWS = {"aac": (_kbd(N), _sine(N)), "vorbis": (_vorbis(N),)}
_TWIDDLE = np.exp(-1j * np.pi * np.arange(N) / N)
_N0 = 0.5 + N / 4
# each window with the MDCT's pre-twiddle folded in, single precision (half the time; the zeros we look for are a
# thousandth of the frame's level, far above float32's rounding)
_PRE = {codec: tuple((w * _TWIDDLE).astype(np.complex64) for w in wins) for codec, wins in WINDOWS.items()}


def _mdct_band(frames: np.ndarray, lo: int, hi: int, pre: np.ndarray | None = None) -> np.ndarray:
    """|MDCT| bins lo..hi of each frame (rows of length N), by one complex FFT per frame:
    X[k] = Re; `pre` is w·exp(-iπn/N) (no window: plain twiddle)."""
    from scipy import fft as sfft

    # one thread: Scan audio runs several songs at once, a process each (all cores per FFT made 6 workers 2x slower)
    spec = sfft.fft(frames * (_TWIDDLE if pre is None else pre), axis=1, workers=1)[:, lo:hi]
    k = np.arange(lo, hi)
    return np.abs((np.exp(-2j * np.pi * _N0 * (k + 0.5) / N) * spec).real)


def grid(x: np.ndarray, rate: int) -> dict | None:
    """The frame-grid test on mono samples `x`: {"codec": "aac"|"vorbis", "contrast", "offset"} for the window whose
    best offset stands out most, contrast = (best - median) / (median + 0.001) of the share of near-zero
    coefficients across the 1024 offsets. None when `x` is too short."""
    need = HOP * (GRID_FRAMES + 1) + N
    if len(x) < need:
        return None
    x = x[:need].astype(np.float32)
    lo, hi = (int(f / (rate / 2) * HOP) for f in GRID_BAND_HZ)
    hi = min(hi, HOP)
    windows = np.lib.stride_tricks.sliding_window_view(x, N)
    best = None
    for codec, pres in _PRE.items():
        for pre in pres:
            # GRID_CHUNK offsets at a time: all 1024 at once held 10,240 frames' spectra, 470 MB for a CD excerpt
            share = np.empty(HOP)
            for a in range(0, HOP, GRID_CHUNK):
                offs = np.arange(a, min(a + GRID_CHUNK, HOP))
                starts = (offs[:, None] + HOP * np.arange(GRID_FRAMES)[None, :]).ravel()
                band = _mdct_band(windows[starts], lo, hi, pre).reshape(len(offs), GRID_FRAMES, hi - lo)
                ref = band.mean(axis=2, keepdims=True) + 1e-12
                share[a : a + len(offs)] = (band < ref * ZERO_RATIO).mean(axis=(1, 2))
            med = float(np.median(share))
            contrast = (float(share.max()) - med) / (med + 0.001)
            if best is None or contrast > best["contrast"]:
                best = {"codec": codec, "contrast": round(contrast, 2), "offset": int(share.argmax())}
    return best


def dropouts(x: np.ndarray, rate: int, edge_hz: float) -> float | None:
    """Share of frames (1152 samples, half overlapping) in which the band just under `edge_hz` (edge-1.6 to edge-0.3
    kHz) falls 15 dB or more below its usual level against the band 2.5-4.5 kHz under the edge, among frames where
    that lower band has sound. `x` is (samples, channels); the channel with more dropouts counts. None when there's
    too little to judge (no edge above 9 kHz, or under 30 frames with sound)."""
    if not edge_hz or edge_hz < 9_000:
        return None
    n = 1152
    w = np.hanning(n).astype(np.float32)
    hz = np.fft.rfftfreq(n, 1 / rate)
    top_b = (hz >= edge_hz - 1600) & (hz < edge_hz - 300)
    ref_b = (hz >= edge_hz - 4500) & (hz < edge_hz - 2500)
    shares = []
    for ch in range(x.shape[1] if x.ndim == 2 else 1):
        sig = x[:, ch] if x.ndim == 2 else x
        if len(sig) < n * 4:
            continue
        s = np.abs(np.fft.rfft(np.lib.stride_tricks.sliding_window_view(sig, n)[:: n // 2] * w, axis=1)) ** 2
        top, ref = s[:, top_b].sum(1), s[:, ref_b].sum(1)
        loud = ref > ref.max() * 1e-4
        if loud.sum() < 30:
            continue
        d = 10 * np.log10((top[loud] + 1e-20) / (ref[loud] + 1e-20))
        shares.append(float((d < np.median(d) - 15).mean()))
    return round(max(shares), 4) if shares else None
