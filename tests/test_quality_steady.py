"""The steady cliff: a 15-30 dB step at the same frequency in every excerpt is an
encoder's or an upscale's mark, scored on tools/quality_corpus.py's test set. The cases are measurements from it."""

import unittest

from libmn import decide


def analysis(rate, windows, verdict="PASS"):
    return {
        "verdict": verdict,
        "sample_rate": rate,
        "nyquist_hz": rate / 2,
        "windows": [{"flag": f, "cutoff_hz": c, "step_db": s} for f, c, s in windows],
    }


class SteadyCliff(unittest.TestCase):
    def test_a_steady_cliff_alone_makes_no_call(self):
        for rate, ws, v in (
            (44100, [("clean", 20058, 27.2), ("clean", 19972, 28.3), ("clean", 19972, 28.3)], "PASS"),  # MP3 320
            (44100, [("suspect", 16376, 28.1), ("suspect", 16446, 29.3), ("suspect", 16387, 28.2)], "SUSPECT"),  # 128
            (96000, [("clean", 21176, 23.1), ("clean", 21176, 22.6), ("clean", 21176, 23.1)], "PASS"),  # an upscale
            (48000, [("clean", 21035, 18.3), ("clean", 20900, 16.6), ("clean", 20953, 18.3)], "PASS"),  # 44.1 -> 48 kHz
            (44100, [("suspect", 14196, 21.1), ("suspect", 14196, 18.5), ("suspect", 14185, 19.2)], "SUSPECT"),  # FM
        ):
            self.assertEqual(decide.track_verdict(analysis(rate, ws, v))["verdict"], "unknown", ws)

    def test_the_steady_cliff_is_said_beside_a_grid_call(self):
        a = analysis(44100, [("clean", 20058, 27.2), ("clean", 19972, 28.3), ("clean", 19972, 28.3)])
        a["mp3_grid"] = [{"contrast": 60}]
        self.assertEqual(
            decide.track_verdict(a), {"verdict": "lossy_source", "cutoff_hz": 20001, "codec": "mp3", "by": "grid"}
        )

    def test_real_masters_and_resamples_have_no_steady_cliff(self):
        for rate, ws in (
            (44100, [("clean", 20058, 27.2), ("clean", 18972, 28.3), ("clean", 19972, 28.3)]),  # not steady
            (44100, [("clean", 20058, 12.0), ("clean", 20058, 12.0), ("clean", 20058, 12.0)]),  # too shallow
            (44100, [("clean", 20058, 27.2), ("clean", 20058, 27.2), ("unusable", 0, 0)]),  # two excerpts only
        ):
            self.assertIsNone(decide.steady_cliff(analysis(rate, ws)), ws)


if __name__ == "__main__":
    unittest.main()
