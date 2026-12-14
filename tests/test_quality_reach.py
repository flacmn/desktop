"""The audio report measures how high the sound reaches."""

import unittest

import numpy as np

from libmn.gui import audio


def tone_noise(rate: int, top_hz: float, seconds: float = 3.0) -> np.ndarray:
    """White noise low-passed hard at `top_hz` (an FFT brickwall), at a music-like level."""
    rng = np.random.default_rng(1)
    x = rng.standard_normal(int(rate * seconds))
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / rate)
    spec[f > top_hz] = 0
    y = np.fft.irfft(spec, len(x))
    return (0.1 * y / np.max(np.abs(y))).astype(np.float32)


class Reach(unittest.TestCase):
    def test_reach_is_where_the_sound_stops_not_the_files_limit(self):
        for rate, top in ((48000, 19700), (44100, 16000), (96000, 30000)):
            tops = audio.reach_tops(tone_noise(rate, top), rate)
            self.assertTrue(tops)
            got = float(np.percentile(tops, audio.REACH_PERCENTILE))
            self.assertLess(abs(got - top), rate / 2 / audio.REACH_BANDS + 1, (rate, top, got))
            self.assertLess(got, rate / 2 - 1000)

    def test_silence_reaches_nothing(self):
        self.assertEqual(audio.reach_tops(np.zeros(48000 * 2, dtype=np.float32), 48000), [])


if __name__ == "__main__":
    unittest.main()
