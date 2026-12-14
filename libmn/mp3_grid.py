"""MP3's own frame grid in decoded audio: the trace codec_traces.grid finds for AAC and Vorbis, for MP3.

An MP3 encoder splits the sound into 576 coefficients a granule (32 subbands x 18 lines, the hybrid filterbank) and
quantises them; many become exactly zero. The decoder's synthesis turns them back into samples. Analysed again at
the encoder's own framing, the decoded audio gives those coefficients back, the zeros near zero; at any other of the
576 offsets they smear. A sharp peak of near-zero coefficients at one offset is the encoder's grid (the idea of Yang,
Shi and Huang, "Defeating fake-quality MP3", MM&Sec 2009; Derrien's for AAC, codec_traces.py).

The analysis is the synthesis's transpose. The synthesis (antialias butterflies, 36-point IMDCT with its window and
overlap, frequency inversion, then the 32-band polyphase filter with MPEG-1's 512-tap window) is ported, long blocks
only, from minimp3 by lieff (https://github.com/lieff/minimp3), which its author dedicated to the public domain
(CC0 1.0); its constants below are minimp3's, including the window (MPEG-1's synthesis window x 65536, in the order
minimp3's synthesis reads it). Every one of the 576 coefficients is run through it at once (`basis`): their outputs
are the filterbank's basis, nearly orthogonal, so projecting audio on them recovers the coefficients.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

GRANULE = 576
SPAN = 4 * GRANULE  # a coefficient's output reaches over 2 granules and the polyphase filter's 512 taps

_WIN = np.array(
    [
        -1,
        26,
        -31,
        208,
        218,
        401,
        -519,
        2063,
        2000,
        4788,
        -5517,
        7134,
        5959,
        35640,
        -39336,
        74992,
        -1,
        24,
        -35,
        202,
        222,
        347,
        -581,
        2080,
        1952,
        4425,
        -5879,
        7640,
        5288,
        33791,
        -41176,
        74856,
        -1,
        21,
        -38,
        196,
        225,
        294,
        -645,
        2087,
        1893,
        4063,
        -6237,
        8092,
        4561,
        31947,
        -43006,
        74630,
        -1,
        19,
        -41,
        190,
        227,
        244,
        -711,
        2085,
        1822,
        3705,
        -6589,
        8492,
        3776,
        30112,
        -44821,
        74313,
        -1,
        17,
        -45,
        183,
        228,
        197,
        -779,
        2075,
        1739,
        3351,
        -6935,
        8840,
        2935,
        28289,
        -46617,
        73908,
        -1,
        16,
        -49,
        176,
        228,
        153,
        -848,
        2057,
        1644,
        3004,
        -7271,
        9139,
        2037,
        26482,
        -48390,
        73415,
        -2,
        14,
        -53,
        169,
        227,
        111,
        -919,
        2032,
        1535,
        2663,
        -7597,
        9389,
        1082,
        24694,
        -50137,
        72835,
        -2,
        13,
        -58,
        161,
        224,
        72,
        -991,
        2001,
        1414,
        2330,
        -7910,
        9592,
        70,
        22929,
        -51853,
        72169,
        -2,
        11,
        -63,
        154,
        221,
        36,
        -1064,
        1962,
        1280,
        2006,
        -8209,
        9750,
        -998,
        21189,
        -53534,
        71420,
        -2,
        10,
        -68,
        147,
        215,
        2,
        -1137,
        1919,
        1131,
        1692,
        -8491,
        9863,
        -2122,
        19478,
        -55178,
        70590,
        -3,
        9,
        -73,
        139,
        208,
        -29,
        -1210,
        1870,
        970,
        1388,
        -8755,
        9935,
        -3300,
        17799,
        -56778,
        69679,
        -3,
        8,
        -79,
        132,
        200,
        -57,
        -1283,
        1817,
        794,
        1095,
        -8998,
        9966,
        -4533,
        16155,
        -58333,
        68692,
        -4,
        7,
        -85,
        125,
        189,
        -83,
        -1356,
        1759,
        605,
        814,
        -9219,
        9959,
        -5818,
        14548,
        -59838,
        67629,
        -4,
        7,
        -91,
        117,
        177,
        -106,
        -1428,
        1698,
        402,
        545,
        -9416,
        9916,
        -7154,
        12980,
        -61289,
        66494,
        -5,
        6,
        -97,
        111,
        163,
        -127,
        -1498,
        1634,
        185,
        288,
        -9585,
        9838,
        -8540,
        11455,
        -62684,
        65290,
    ],
    dtype=np.float64,
)
_AA = (
    (0.85749293, 0.88174200, 0.94962865, 0.98331459, 0.99551782, 0.99916056, 0.99989920, 0.99999316),
    (0.51449576, 0.47173197, 0.31337745, 0.18191320, 0.09457419, 0.04096558, 0.01419856, 0.00369997),
)
_TWID9 = (
    0.73727734,
    0.79335334,
    0.84339145,
    0.88701083,
    0.92387953,
    0.95371695,
    0.97629601,
    0.99144486,
    0.99904822,
    0.67559021,
    0.60876143,
    0.53729961,
    0.46174861,
    0.38268343,
    0.30070580,
    0.21643961,
    0.13052619,
    0.04361938,
)
_MDCT_WIN = (
    0.99904822,
    0.99144486,
    0.97629601,
    0.95371695,
    0.92387953,
    0.88701083,
    0.84339145,
    0.79335334,
    0.73727734,
    0.04361938,
    0.13052619,
    0.21643961,
    0.30070580,
    0.38268343,
    0.46174861,
    0.53729961,
    0.60876143,
    0.67559021,
)
_SEC = (
    10.19000816,
    0.50060302,
    0.50241929,
    3.40760851,
    0.50547093,
    0.52249861,
    2.05778098,
    0.51544732,
    0.56694406,
    1.48416460,
    0.53104258,
    0.64682180,
    1.16943991,
    0.55310392,
    0.78815460,
    0.97256821,
    0.58293498,
    1.06067765,
    0.83934963,
    0.62250412,
    1.72244716,
    0.74453628,
    0.67480832,
    5.10114861,
)


# ---- the synthesis, minimp3's long-block path, on a batch (rows) of granules at once ------------------------------


def _antialias(g: np.ndarray) -> None:
    for band in range(31):
        base = 18 * band
        for i in range(8):
            u, d = g[:, base + 18 + i].copy(), g[:, base + 17 - i].copy()
            g[:, base + 18 + i] = u * _AA[0][i] - d * _AA[1][i]
            g[:, base + 17 - i] = u * _AA[1][i] + d * _AA[0][i]


def _dct3_9(y: list) -> None:
    s0, s2, s4, s6, s8 = y[0], y[2], y[4], y[6], y[8]
    t0 = s0 + s6 * 0.5
    s0 = s0 - s6
    t4 = (s4 + s2) * 0.93969262
    t2 = (s8 + s2) * 0.76604444
    s6 = (s4 - s8) * 0.17364818
    s4 = s4 + (s8 - s2)
    s2 = s0 - s4 * 0.5
    y[4] = s4 + s0
    s8 = t0 - t2 + s6
    s0 = t0 - t4 + t2
    s4 = t0 + t4 - s6
    s1, s3, s5, s7 = y[1], y[3], y[5], y[7]
    s3 = s3 * 0.86602540
    t0 = (s5 + s1) * 0.98480775
    t4 = (s5 - s7) * 0.34202014
    t2 = (s1 + s7) * 0.64278761
    s1 = (s1 - s5 - s7) * 0.86602540
    s5 = t0 - s3 - t2
    s7 = t4 - s3 - t0
    s3 = t4 + s3 - t2
    y[0], y[1], y[2], y[3] = s4 - s7, s2 + s1, s0 - s3, s8 + s5
    y[5], y[6], y[7], y[8] = s8 - s5, s0 + s3, s2 - s1, s4 + s7


def _imdct36(g: np.ndarray, overlap: np.ndarray) -> None:
    for j in range(32):
        b, o = 18 * j, 9 * j
        co, si = [None] * 9, [None] * 9
        co[0] = -g[:, b + 0]
        si[0] = g[:, b + 17]
        for i in range(4):
            si[8 - 2 * i] = g[:, b + 4 * i + 1] - g[:, b + 4 * i + 2]
            co[1 + 2 * i] = g[:, b + 4 * i + 1] + g[:, b + 4 * i + 2]
            si[7 - 2 * i] = g[:, b + 4 * i + 4] - g[:, b + 4 * i + 3]
            co[2 + 2 * i] = -(g[:, b + 4 * i + 3] + g[:, b + 4 * i + 4])
        _dct3_9(co)
        _dct3_9(si)
        for i in (1, 3, 5, 7):
            si[i] = -si[i]
        for i in range(9):
            ovl = overlap[:, o + i].copy()
            total = co[i] * _TWID9[9 + i] + si[i] * _TWID9[i]
            overlap[:, o + i] = co[i] * _TWID9[i] - si[i] * _TWID9[9 + i]
            g[:, b + i] = ovl * _MDCT_WIN[i] - total * _MDCT_WIN[9 + i]
            g[:, b + 17 - i] = ovl * _MDCT_WIN[9 + i] + total * _MDCT_WIN[i]


def _change_sign(g: np.ndarray) -> None:
    for band in range(1, 32, 2):
        g[:, 18 * band + 1 : 18 * band + 18 : 2] *= -1


def _dct_ii(g: np.ndarray) -> None:
    """minimp3's 32-point DCT (the polyphase filter's matrixing), each of the 18 time slots."""
    for k in range(18):
        y = lambda m: g[:, k + 18 * m]  # noqa: E731, B023
        t = [[None] * 8 for _ in range(4)]
        for i in range(8):
            x0, x1, x2, x3 = y(i), y(15 - i), y(16 + i), y(31 - i)
            t0, t1 = x0 + x3, x1 + x2
            t2, t3 = (x1 - x2) * _SEC[3 * i], (x0 - x3) * _SEC[3 * i + 1]
            t[0][i] = t0 + t1
            t[1][i] = (t0 - t1) * _SEC[3 * i + 2]
            t[2][i] = t3 + t2
            t[3][i] = (t3 - t2) * _SEC[3 * i + 2]
        for x in t:
            x0, x1, x2, x3, x4, x5, x6, x7 = x
            xt = x0 - x7
            x0 = x0 + x7  # noqa: E702
            x7 = x1 - x6
            x1 = x1 + x6  # noqa: E702
            x6 = x2 - x5
            x2 = x2 + x5  # noqa: E702
            x5 = x3 - x4
            x3 = x3 + x4  # noqa: E702
            x4 = x0 - x3
            x0 = x0 + x3  # noqa: E702
            x3 = x1 - x2
            x1 = x1 + x2  # noqa: E702
            x[0] = x0 + x1
            x[4] = (x0 - x1) * 0.70710677
            x5 = x5 + x6
            x6 = (x6 + x7) * 0.70710677
            x7 = x7 + xt
            x3 = (x3 + x4) * 0.70710677
            x5 = x5 - x7 * 0.198912367
            x7 = x7 + x5 * 0.382683432
            x5 = x5 - x7 * 0.198912367
            x0 = xt - x6
            xt = xt + x6  # noqa: E702
            x[1] = (xt + x7) * 0.50979561
            x[2] = (x4 + x3) * 0.54119611
            x[3] = (x0 - x5) * 0.60134488
            x[5] = (x0 + x5) * 0.89997619
            x[6] = (x4 - x3) * 1.30656302
            x[7] = (xt - x7) * 2.56291556
        out = {}
        for i in range(7):
            out[4 * i] = t[0][i]
            out[4 * i + 1] = t[2][i] + t[3][i] + t[3][i + 1]
            out[4 * i + 2] = t[1][i] + t[1][i + 1]
            out[4 * i + 3] = t[2][i + 1] + t[3][i] + t[3][i + 1]
        out[28], out[29], out[30], out[31] = t[0][7], t[2][7] + t[3][7], t[1][7], t[3][7]
        for m, v in out.items():
            g[:, k + 18 * m] = v


def _pair(lins: np.ndarray, z: int, pcm: np.ndarray, at: int) -> None:
    r = lambda n: lins[:, z + n * 64]  # noqa: E731
    pcm[:, at] = (
        (r(14) - r(0)) * 29
        + (r(1) + r(13)) * 213
        + (r(12) - r(2)) * 459
        + (r(3) + r(11)) * 2037
        + (r(10) - r(4)) * 5153
        + (r(5) + r(9)) * 6574
        + (r(8) - r(6)) * 37489
        + r(7) * 75038
    )
    z += 2
    pcm[:, at + 16] = (
        r(14) * 104 + r(12) * 1567 + r(10) * 9727 + r(8) * 64019 + r(6) * -9975 + r(4) * -45 + r(2) * 146 + r(0) * -5
    )


def _synth(g: np.ndarray, slot: int, lins: np.ndarray, base: int, pcm: np.ndarray, at: int) -> None:
    """minimp3's mp3d_synth for one channel: time slots `slot` and `slot`+1 of every subband into 64 samples."""
    x = lambda n: g[:, slot + n]  # noqa: E731
    zl = base + 15 * 64

    def put(i: int, v) -> None:
        lins[:, zl + i] = v

    for lane in (0, 1):
        put(4 * 15 + lane, x(18 * 16))
        put(4 * 15 + 2 + lane, x(0))
        put(4 * 31 + lane, x(1 + 18 * 16))
        put(4 * 31 + 2 + lane, x(1))
    _pair(lins, base + 4 * 15, pcm, at)
    _pair(lins, base + 4 * 15 + 64, pcm, at + 32)
    w = 0
    for i in range(14, -1, -1):
        for lane in (0, 1):
            put(4 * i + lane, x(18 * (31 - i)))
            put(4 * i + 2 + lane, x(1 + 18 * (31 - i)))
            put(4 * (i + 16) + lane, x(1 + 18 * (1 + i)))
            put(4 * (i - 16) + 2 + lane, x(18 * (1 + i)))
        a0 = a2 = b0 = b2 = 0.0
        for k, kind in enumerate((0, 2, 1, 2, 1, 2, 1, 2)):
            w0, w1 = _WIN[w], _WIN[w + 1]
            w += 2
            vz, vy = zl + 4 * i - k * 64, zl + 4 * i - (15 - k) * 64
            for lane in (0, 2):
                z_, y_ = lins[:, vz + lane], lins[:, vy + lane]
                bb = z_ * w1 + y_ * w0
                aa = (y_ * w1 - z_ * w0) if kind == 2 else (z_ * w0 - y_ * w1)
                if lane == 0:
                    a0, b0 = (aa, bb) if kind == 0 else (a0 + aa, b0 + bb)
                else:
                    a2, b2 = (aa, bb) if kind == 0 else (a2 + aa, b2 + bb)
        pcm[:, at + 15 - i], pcm[:, at + 17 + i] = a0, b0
        pcm[:, at + 47 - i], pcm[:, at + 49 + i] = a2, b2


def synthesise(granules: np.ndarray) -> np.ndarray:
    """Samples (rows, 576 x n) from coefficients (rows, n, 576): long blocks, one channel, minimp3's scale (/32768)."""
    rows, n, _ = granules.shape
    overlap = np.zeros((rows, 32 * 9))
    qmf = np.zeros((rows, 15 * 64))
    out = np.zeros((rows, GRANULE * n))
    for gi in range(n):
        g = granules[:, gi].astype(np.float64).copy()
        _antialias(g)
        _imdct36(g, overlap)
        _change_sign(g)
        _dct_ii(g)
        lins = np.zeros((rows, 33 * 64))
        lins[:, : 15 * 64] = qmf
        pcm = out[:, GRANULE * gi : GRANULE * (gi + 1)]
        for slot in range(0, 18, 2):
            _synth(g, slot, lins, slot * 64, pcm, 32 * slot)
        qmf = lins[:, 18 * 64 : 18 * 64 + 15 * 64].copy()
    return out / 32768.0


@lru_cache(maxsize=1)
def basis() -> np.ndarray:
    """(576, SPAN): each coefficient's samples, starting where its granule starts. Built once (about a second)."""
    g = np.zeros((GRANULE, SPAN // GRANULE, GRANULE))
    g[np.arange(GRANULE), 0, np.arange(GRANULE)] = 1.0
    return synthesise(g).astype(np.float32)


# ---- the measure ---------------------------------------------------------------------------------------------------

GRID_GRANULES = 12  # granules compared at each offset (0.16 s at 44.1 kHz)
BAND_HZ = (2_000.0, 15_000.0)  # under any MP3's low-pass
ZERO_RATIO = 1e-3  # "near zero": under a thousandth of the granule's mean in the band; decide.py's
# MP3_GRID_FIRM and SETTLED were measured with this line


def grid(x: np.ndarray, rate: int) -> dict | None:
    """The MP3 frame-grid test on mono samples `x`: {"contrast", "offset"}, contrast = (best - median) /
    (median + 0.001) of the share of near-zero coefficients across the 576 offsets (codec_traces.grid's measure).
    None when `x` is too short or its rate is one MP3 doesn't have (over 48 kHz)."""
    need = GRANULE * GRID_GRANULES + SPAN
    if len(x) < need or rate > 48_000:
        return None
    x = np.asarray(x[:need], dtype=np.float32)
    lo, hi = (int(f / (rate / 2) * GRANULE) for f in BAND_HZ)
    band = basis()[lo : min(hi, GRANULE)]
    starts = (np.arange(GRANULE)[:, None] + GRANULE * np.arange(GRID_GRANULES)[None, :]).ravel()
    coef = np.abs(np.lib.stride_tricks.sliding_window_view(x, SPAN)[starts] @ band.T).reshape(
        GRANULE, GRID_GRANULES, -1
    )
    ref = coef.mean(axis=2, keepdims=True) + 1e-12
    share = (coef < ref * ZERO_RATIO).mean(axis=(1, 2))
    med = float(np.median(share))
    return {"contrast": round((float(share.max()) - med) / (med + 0.001), 2), "offset": int(share.argmax())}
