"""Gapless playback and Shuffle, and no listener EQ (taken out: room tuning is the one correction)."""

import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from libmn.gui import audio
from libmn.gui.settings import Settings

STATIC = Path(__file__).resolve().parents[1] / "libmn" / "gui" / "static"


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Pcm(unittest.TestCase):
    """GET /api/audio/pcm: a song decoded to float stereo at the window's rate, from a place in it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.flac = Path(self.tmp.name) / "tone.flac"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=44100:duration=2",
                "-ac",
                "1",
                str(self.flac),
            ],
            check=True,
        )

    def frames(self, rate, start=0.0):
        data = b"".join(audio.pcm_stream(self.flac, rate, start))
        self.assertEqual(len(data) % 8, 0)
        return len(data) // 8, data

    def test_every_sample_at_the_windows_rate_mono_on_both_sides(self):
        n, data = self.frames(48000)
        self.assertAlmostEqual(n, 96000, delta=64)  # 2 s at 48 kHz: resampled, nothing added or lost
        l, r = struct.unpack_from("<2f", data, 8 * 1000)
        self.assertEqual(l, r)
        n, _ = self.frames(44100)
        self.assertEqual(n, 88200)  # the file's own rate: sample for sample

    def test_from_a_place_in_the_song(self):
        n, _ = self.frames(44100, 1.5)
        self.assertAlmostEqual(n, 22050, delta=64)

    def test_an_odd_rate_falls_back(self):
        n, _ = self.frames(5)
        self.assertAlmostEqual(n, 96000, delta=64)


class NoEq(unittest.TestCase):
    def test_the_eq_is_gone(self):
        s = Settings()
        self.assertFalse(hasattr(s, "eq"))
        self.assertEqual(s.update({"eq": {"on": True}}), ["eq"])  # an old setting is refused, not kept
        for f in ("engine.js", "settings.js", "player.js"):
            self.assertNotIn("setEq", (STATIC / "js" / f).read_text(encoding="utf-8"), f)


class Shuffle(unittest.TestCase):
    def test_album_playlist_and_queue_have_shuffle(self):
        js = lambda n: (STATIC / "js" / n).read_text(encoding="utf-8")
        self.assertIn("{ shuffle: true }", js("library.js"))
        self.assertIn("{ shuffle: true }", js("playlists.js"))
        self.assertIn("setShuffle(!shuffle)", js("nowplaying.js"))


if __name__ == "__main__":
    unittest.main()
