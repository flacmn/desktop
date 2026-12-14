"""Songs played to their end on this computer count for Most listened, with the phone's plays."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import phonesync
from libmn.gui.service import App
from libmn.gui.settings import Settings


class Played(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"LIBMN_DATA": str(base / "data")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.core = App(settings=Settings(library=str(base / "Music")), mb_client=object())

    def test_a_song_played_counts_for_its_album(self):
        self.assertEqual(self.core.library_played("Artist/Album/01 - One.flac"), {"added": 1})
        self.core.library_played("Artist/Album/02 - Two.flac")
        self.assertEqual(phonesync.Plays().by_album(), {"Artist/Album": 2})
        self.assertEqual({d for _, _, d in phonesync.Plays().all()}, {"this computer"})

    def test_songs_outside_the_library_are_not_kept(self):
        for path in ("", "/Users/me/Downloads/Album/01.flac", "../Elsewhere/01.flac"):
            self.assertEqual(self.core.library_played(path), {"added": 0}, path)
        self.assertEqual(phonesync.Plays().all(), [])


if __name__ == "__main__":
    unittest.main()


class Watching(unittest.TestCase):
    """Music copied into the music folder with the Finder is read without pressing anything."""

    def test_an_album_folder_added_outside_the_app_starts_a_read(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            env = mock.patch.dict(
                os.environ,
                {
                    "LIBMN_DATA": str(base / "data"),
                    "LIBMN_CONFIG": str(base / "c.json"),
                    "LIBMN_CACHE": str(base / "cache"),
                },
            )
            env.start()
            self.addCleanup(env.stop)
            music = base / "Music"
            (music / "Artist" / "Old").mkdir(parents=True)
            core = App(settings=Settings(library=str(music)), mb_client=object())
            core.library = object()  # read already
            with (
                mock.patch.object(core, "library_scan") as scan,
                mock.patch.object(core, "_load_saved_health"),
                mock.patch.object(core, "broadcast"),
            ):
                core.watch_tick()  # the folder is there
                core.watch_tick()  # nothing changed
                scan.assert_not_called()
                (music / "Artist" / "New").mkdir()
                core.watch_tick()
                scan.assert_called_once()
