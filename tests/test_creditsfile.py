"""An album's credits kept beside it: written once, read by the Credits button, never sent."""

import json
import tempfile
import unittest
from pathlib import Path

from libmn import creditsfile


class CreditsFileTest(unittest.TestCase):
    def test_written_beside_the_album_by_role_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Kanye West" / "The Life of Pablo"
            album.mkdir(parents=True)
            found = [
                ("m1", "Mike Dean", "producer"),
                ("k1", "Kanye West", "artist"),
                ("k1", "Kanye West", "producer"),
                ("l1", "GOOD Music", "label"),
                ("m1", "Mike Dean", "producer"),
            ]
            path = creditsfile.write(album, "rg1", "rel1", found)
            self.assertEqual(path.name, ".flacmn-credits.json")
            got = creditsfile.read(album)
            self.assertEqual([c["role"] for c in got["credits"]], ["artist", "producer", "label"])
            self.assertEqual([p["name"] for p in got["credits"][1]["people"]], ["Kanye West", "Mike Dean"])
            self.assertEqual((got["rg"], got["release"]), ("rg1", "rel1"))
            # the same credits again: the file (and its date) left alone
            data = json.loads(path.read_text())
            data["saved"] = "2000-01-01"
            path.write_text(json.dumps(data))
            creditsfile.write(album, "rg1", "rel1", found)
            self.assertEqual(creditsfile.read(album)["saved"], "2000-01-01")

    def test_never_one_of_the_albums_own_files(self):
        from libmn import sendout

        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            (album / "01 Song.flac").write_bytes(b"x")
            creditsfile.write(album, "rg", "", [("a", "A", "artist")])
            self.assertNotIn(creditsfile.NAME, [Path(p).name for p in map(str, sendout.album_files(album))])

    def test_no_file_and_a_missing_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(creditsfile.read(tmp))
            self.assertIsNone(creditsfile.write(Path(tmp) / "gone", "rg", "", []))


if __name__ == "__main__":
    unittest.main()
