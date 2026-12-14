"""Tools › Health check by problem: the misnamed files' rename and its undo."""

import tempfile
import unittest
from pathlib import Path

from libmn import health

MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 64
FLAC = b"fLaC" + b"\x00" * 64


class RenameMisnamed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.album = self.root / "Juniper Hale" / "Orchard Lights"
        self.album.mkdir(parents=True)
        (self.album / "01 Kite Song.flac").write_bytes(MP3)
        (self.album / "02 Cider Press.flac").write_bytes(FLAC)

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_the_misnamed_file_gets_its_real_extension(self):
        found = health.misnamed_files(self.root, "Juniper Hale/Orchard Lights")
        self.assertEqual([(f.name, ext) for f, ext in found], [("01 Kite Song.flac", ".mp3")])
        r = health.fix_misnamed(self.root, ["Juniper Hale/Orchard Lights"])
        self.assertEqual(
            r["renamed"],
            [["Juniper Hale/Orchard Lights/01 Kite Song.flac", "Juniper Hale/Orchard Lights/01 Kite Song.mp3"]],
        )
        self.assertEqual(r["failed"], [])
        self.assertEqual((self.album / "01 Kite Song.mp3").read_bytes(), MP3, "the audio is untouched")
        self.assertTrue((self.album / "02 Cider Press.flac").is_file())
        self.assertEqual(health.misnamed_files(self.root, "Juniper Hale/Orchard Lights"), [])

    def test_undo_names_it_back(self):
        r = health.fix_misnamed(self.root, ["Juniper Hale/Orchard Lights"])
        u = health.undo_misnamed(self.root, r["renamed"])
        self.assertEqual(len(u["renamed"]), 1)
        self.assertTrue((self.album / "01 Kite Song.flac").is_file())
        self.assertFalse((self.album / "01 Kite Song.mp3").exists())

    def test_a_name_already_taken_is_left_and_said(self):
        (self.album / "01 Kite Song.mp3").write_bytes(MP3)
        r = health.fix_misnamed(self.root, ["Juniper Hale/Orchard Lights"])
        self.assertEqual(r["renamed"], [])
        self.assertEqual(r["failed"], ["01 Kite Song.mp3 already exists in Orchard Lights"])
        self.assertTrue((self.album / "01 Kite Song.flac").is_file())

    def test_undo_never_leaves_the_music_folder(self):
        u = health.undo_misnamed(self.root, [["../outside.flac", "Juniper Hale/Orchard Lights/02 Cider Press.flac"]])
        self.assertEqual(u["renamed"], [])
        self.assertTrue((self.album / "02 Cider Press.flac").is_file())


if __name__ == "__main__":
    unittest.main()
