"""Levels while setting up and recording: each channel's sample peak and true peak, and the gain to set.

The true peak is the peak of the audio between samples too, found by oversampling 4 times (as ITU-R BS.1770 does): a
recording can stay under full scale sample by sample and still go over when it's played or converted. Blocks are
measured with the last few samples of the block before, so a block's edges aren't counted twice or missed.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.signal import resample_poly

from .inputs import full_scale

OVERSAMPLE = 4
EDGE = 16  # samples either side of a block that the oversampling filter needs (it reaches about 10)
HEADROOM_DB = 6.0  # what an analog recording should leave below full scale at its loudest
FLOOR_DB = -120.0


def db(x: float) -> float:
    return round(20 * math.log10(x), 2) if x > 0 else FLOOR_DB


class Meter:
    def __init__(self, channels: int, bits: int):
        self.scale = float(full_scale(bits))
        self._hist = np.zeros((2 * EDGE, channels))
        self.peak = np.zeros(channels)  # over everything measured, as fractions of full scale
        self.true_peak = np.zeros(channels)

    def add(self, block: np.ndarray) -> dict:
        """Measure a block; returns this block's levels in dBFS, per channel."""
        x = block / self.scale
        peak = np.abs(x).max(axis=0) if len(x) else np.zeros(self.peak.shape)
        both = np.concatenate([self._hist, x])
        self._hist = both[-2 * EDGE :]
        # the samples at least EDGE from both ends of `both`: the last EDGE of the block before, and all but the last
        # EDGE of this one (measured next time)
        up = resample_poly(both, OVERSAMPLE, 1, axis=0)[OVERSAMPLE * EDGE : OVERSAMPLE * (len(both) - EDGE)]
        tp = np.maximum(np.abs(up).max(axis=0), peak) if len(up) else peak
        self.peak = np.maximum(self.peak, peak)
        self.true_peak = np.maximum(self.true_peak, tp)
        return {"peak_db": [db(v) for v in peak], "true_peak_db": [db(v) for v in tp]}

    def totals(self) -> dict:
        return {"peak_db": [db(v) for v in self.peak], "true_peak_db": [db(v) for v in self.true_peak]}


def suggest_gain(true_peak_db: float, headroom_db: float = HEADROOM_DB) -> float:
    """The change of input gain, in dB (in half-dB steps), that leaves `headroom_db` below full scale at the loudest
    point heard: negative to turn it down. Analog inputs only: a digital input is never changed."""
    if true_peak_db <= FLOOR_DB:
        return 0.0
    return round((-headroom_db - true_peak_db) * 2) / 2
