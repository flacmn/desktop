"""Upload cover: an image picked on this
computer becomes the album's cover, its own cover going to the Trash; anything that isn't a JPEG or PNG is refused."""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_health import flac_bytes, write_track

FOLDER = "Test Artist/Test Album"


def png(px=600, colour=(30, 60, 90)):
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (px, px), colour).save(b, "PNG")
    return b.getvalue()


class Upload(unittest.TestCase):
    def setUp(self):
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.album = base / "Music" / "Test Artist" / "Test Album"
        for n in (1, 2):
            write_track(self.album / f"{n:02d}.flac", flac_bytes(0.5), f"Song {n}", n, album="Test Album")
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.core = App(settings=Settings(library=str(base / "Music")))

    def tearDown(self):
        self.core.shutdown()
        self.env.stop()
        self.tmp.cleanup()

    def test_an_image_becomes_the_cover_and_the_old_one_goes_to_the_trash(self):
        out = self.core.cover_upload(FOLDER, png())
        self.assertTrue((self.album / "cover.png").is_file())
        self.assertEqual(out["px"], 600)
        old = (self.album / "cover.png").read_bytes()
        out = self.core.cover_upload(FOLDER, png(colour=(200, 10, 10)))
        self.assertNotEqual((self.album / "cover.png").read_bytes(), old)
        self.assertTrue(out.get("trash"), "the cover it replaced is kept in the Trash")

    def test_not_an_image_is_refused(self):
        from libmn.health import HealthError

        with self.assertRaises(HealthError):
            self.core.cover_upload(FOLDER, b"GIF89a not a cover")
        self.assertFalse(any(self.album.glob("cover.*")))


if __name__ == "__main__":
    unittest.main()
