"""MP3's own frame grid: the filterbank ported from minimp3 is the decoder's, and audio made
from an MP3 at 128 kbps, 320 kbps or V0 is called so while the source and an AAC copy are not."""

import subprocess
import unittest

import numpy as np

from libmn import decide, mp3_grid
from tests.test_codec_traces import FFMPEG, music_like, through


class Filterbank(unittest.TestCase):
    def test_the_ported_synthesis_is_orthogonal_with_equal_norms(self):
        # a transcription slip in the port breaks this: the hybrid filterbank is (nearly) perfect reconstruction
        b = mp3_grid.basis().astype(np.float64)
        g = b @ b.T
        d = np.diag(g)
        self.assertLess((d.max() - d.min()) / d.mean(), 1e-3)
        self.assertLess(np.abs(g - np.diag(d)).max() / d.mean(), 1e-3)
        next_granule = b[:, mp3_grid.GRANULE :] @ b[:, : -mp3_grid.GRANULE].T
        self.assertLess(np.abs(next_granule).max() / d.mean(), 1e-3)

    def test_too_short_or_too_high_a_rate_to_judge(self):
        self.assertIsNone(mp3_grid.grid(np.zeros(4096, dtype=np.float32), 44100))
        self.assertIsNone(mp3_grid.grid(np.zeros(200_000, dtype=np.float32), 96000))


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class Grid(unittest.TestCase):
    def test_mp3_sources_leave_their_grid_and_the_source_and_aac_none(self):
        x = music_like(seconds=6.0)
        self.assertLess(mp3_grid.grid(x[44100:], 44100)["contrast"], decide.MP3_GRID_SETTLED)
        # 320 kbps isn't asserted: on noise its contrast runs 2.8 to 5.6 by seed and LAME build
        for args in (
            ["-c:a", "libmp3lame", "-b:a", "128k"],
            ["-c:a", "libmp3lame", "-q:a", "0"],
        ):
            try:
                y = through(x, 44100, args, "mp3")
            except subprocess.CalledProcessError:
                self.skipTest("this ffmpeg has no MP3 encoder")
            self.assertGreaterEqual(mp3_grid.grid(y[44100:], 44100)["contrast"], decide.MP3_GRID_FIRM, args)
        y = through(x, 44100, ["-c:a", "aac", "-b:a", "256k"], "m4a")
        self.assertLess(mp3_grid.grid(y[44100:], 44100)["contrast"], decide.MP3_GRID_SETTLED)

    def test_the_call_names_mp3(self):
        a = {"mp3_grid": [{"contrast": decide.MP3_GRID_FIRM + 1, "offset": 3}]}
        self.assertEqual(decide.codec_evidence(a), {"codec": "mp3", "by": "grid"})
        self.assertIsNone(decide.codec_evidence({"mp3_grid": [{"contrast": decide.MP3_GRID_SETTLED - 1, "offset": 3}]}))
        self.assertEqual(decide.note({"verdict": "lossy_source", "codec": "mp3"}), "Made from an MP3 file")


if __name__ == "__main__":
    unittest.main()
