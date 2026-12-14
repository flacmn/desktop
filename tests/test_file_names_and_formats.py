"""A song title's final dot stays in its file name, an MP3 named .flac is called that and not damaged, and one lossy
codec at slightly different bit rates is one format."""

import tempfile
import unittest
from pathlib import Path

from libmn import health, integrity
from libmn.organize import song_file_name
from tests.test_health import flac_bytes, mp3_bytes, write_track


class Names(unittest.TestCase):
    def test_a_final_dot_stays(self):
        self.assertEqual(song_file_name(3, 1, "Two A.M.", ".m4a", False), "03 - Two A.M..m4a")
        self.assertEqual(song_file_name(1, 1, "Plain", ".flac", False), "01 - Plain.flac")
        self.assertEqual(song_file_name(1, 1, "...", ".flac", False), "01 - Track.flac")


class Misnamed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.album = self.root / "Artist" / "Album"
        write_track(self.album / "01 Real.flac", flac_bytes(0.5), "Real", 1)
        (self.album / "02 Kite Song.flac").write_bytes(mp3_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_damage_check_lists_it_apart(self):
        r = integrity.scan(self.root)
        self.assertEqual([x["file"] for x in r["misnamed"]], ["02 Kite Song.flac"])
        self.assertEqual(r["misnamed"][0]["detail"], "an MP3 named .flac")
        self.assertNotIn("02 Kite Song.flac", [x["file"] for x in r["damaged"]])

    def test_health_check_says_what_it_is(self):
        texts = [f.text for f in health.check_one(self.root, "Artist/Album").findings]
        self.assertIn("02 Kite Song.flac: MP3 data, .flac name", texts)
        self.assertFalse(any("can't be read" in t for t in texts), texts)


if __name__ == "__main__":
    unittest.main()


class OneLossyCodec(unittest.TestCase):
    def test_vbr_bitrates_are_not_a_mix(self):
        # a tester, 2026-11-30: an all-AAC album at 226 and 227 kbps was "Mixed" on desktop and "AAC" on the deck
        from libmn.library_index import AlbumEntry

        a = AlbumEntry(
            folder="x",
            artist="a",
            album="b",
            year="",
            tracks=5,
            discs=1,
            formats={"AAC 226": 4, "AAC 227": 1},
            lossless=False,
        )
        self.assertFalse(a.format_label.endswith("(mixed)"))
        b = AlbumEntry(
            folder="x",
            artist="a",
            album="b",
            year="",
            tracks=5,
            discs=1,
            formats={"FLAC 16/44.1": 4, "MP3 320": 1},
            lossless=False,
        )
        self.assertTrue(b.format_label.endswith("(mixed)"))
