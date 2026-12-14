"""Settings › Naming (naming.py): a few layouts for album folders and song files, the default unchanged; Organize
files, Merge, filing and rips follow the one chosen, the library takes every layout, and Undo still puts files back."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import library_index, naming, organize, tagging
from libmn.tagging import AlbumMeta, TrackMeta
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")


class Layouts(unittest.TestCase):
    def tearDown(self):
        naming.use()

    def test_the_default_is_unchanged(self):
        self.assertEqual(naming.current(), naming.Naming("album-year", "nn-title", False))
        self.assertEqual(organize.album_name("Kid A", "2000"), "Kid A (2000)")
        self.assertEqual(organize.album_name("Kid A", ""), "Kid A")
        self.assertEqual(organize.album_name("Kid A (2000)", "2000"), "Kid A (2000)")
        self.assertEqual(organize.album_name("Kid A", "2000", "single"), "Kid A (2000)", "no mark unless asked")
        self.assertEqual(organize.song_file_name(3, 1, "Idioteque", ".FLAC", False, "Radiohead"), "03 - Idioteque.flac")
        self.assertEqual(organize.song_file_name(3, 2, "Idioteque", ".flac", True), "2-03 - Idioteque.flac")
        meta = AlbumMeta(albumartist="Radiohead", album="Kid A", date="2000", releasetype="single")
        self.assertEqual(tagging.album_folder_name(meta), "Kid A (2000) [Single]", "filing always marks, as before")
        self.assertEqual(
            tagging.track_filename(meta, TrackMeta(source="x", title="Idioteque", track=3), ".flac"),
            "03 - Idioteque.flac",
        )

    def test_each_folder_layout(self):
        for layout, want in (("album-year", "Kid A (2000)"), ("year-album", "2000 - Kid A"), ("album", "Kid A")):
            naming.use(folder=layout)
            self.assertEqual(organize.album_name("Kid A", "2000"), want)
            self.assertEqual(organize.target([], "Radiohead", "Kid A", "2000"), (f"Radiohead/{want}", True))
            self.assertTrue(library_index.in_layout(f"Radiohead/{want}"), f"{layout} is in the library's layout")
            meta = AlbumMeta(albumartist="Radiohead", album="Kid A", date="2000")
            self.assertEqual(tagging.album_folder_name(meta), want, "filing and rips follow it too")
        naming.use(folder="year-album")
        self.assertEqual(organize.album_name("Kid A", ""), "Kid A")
        comp = AlbumMeta(albumartist="Various Artists", album="Hits", date="2001", releasetype="compilation")
        self.assertEqual(tagging.album_folder_name(comp), "Hits", "no year on a compilation")

    def test_each_song_layout(self):
        for layout, want in (
            ("nn-title", "01 - Airbag.flac"),
            ("nn", "01 Airbag.flac"),
            ("artist", "Radiohead - 01 - Airbag.flac"),
        ):
            naming.use(song=layout)
            self.assertEqual(organize.song_file_name(1, 1, "Airbag", ".flac", False, "Radiohead"), want)
            meta = AlbumMeta(albumartist="Radiohead", album="OK Computer")
            self.assertEqual(
                tagging.track_filename(meta, TrackMeta(source="x", title="Airbag", track=1), ".flac"), want
            )
        self.assertEqual(
            organize.song_file_name(1, 1, "Airbag", ".flac", False, ""), "01 - Airbag.flac", "no artist: the default"
        )

    def test_singles_and_eps_marked(self):
        naming.use(mark=True)
        self.assertEqual(organize.album_name("Creep", "1992", "single"), "Creep (1992) [Single]")
        self.assertEqual(organize.album_name("Drill", "1992", "EP"), "Drill (1992) [EP]")
        self.assertEqual(organize.album_name("Pablo Honey", "1993", "album"), "Pablo Honey (1993)")
        artists = [{"name": "Radiohead", "albums": ["Creep (1992) [Single]", "Pablo Honey (1993)"]}]
        self.assertEqual(
            organize.target(artists, "Radiohead", "Creep", "1992", "single"), ("Radiohead/Creep (1992) [Single]", False)
        )
        self.assertEqual(
            organize.target(artists, "Radiohead", "Creep", "1992", "album"),
            ("Radiohead/Creep (1992)", True),
            "an album never goes into its single's folder",
        )
        self.assertEqual(
            organize.target(artists, "Radiohead", "Pablo Honey", "1993", "single"),
            ("Radiohead/Pablo Honey (1993) [Single]", True),
        )

    def test_an_album_already_there_in_another_layout_is_found(self):
        naming.use(folder="year-album")
        artists = [{"name": "Radiohead", "albums": ["2000 - Kid A", "Amnesiac (2001)"]}]
        self.assertEqual(organize.target(artists, "Radiohead", "Kid A", "2000"), ("Radiohead/2000 - Kid A", False))
        self.assertEqual(
            organize.target(artists, "Radiohead", "Amnesiac", "2001"), ("Radiohead/Amnesiac (2001)", False)
        )

    def test_unknown_layouts_are_the_default(self):
        self.assertEqual(naming.use("Artist/%album%", "x"), naming.Naming())


@NEED
class InTheLibrary(unittest.TestCase):
    def setUp(self):
        from tests import messy

        self.flac = messy.flac
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.root = base / "Music"

    def tearDown(self):
        naming.use()
        self.env.stop()
        self.tmp.cleanup()

    def test_organize_moves_into_the_chosen_layout_and_undo_puts_it_back(self):
        naming.use(folder="year-album", song="artist", mark=True)
        self.flac(
            self.root / "Downloads" / "a.flac",
            TITLE="Creep",
            ARTIST="Radiohead",
            ALBUM="Creep",
            DATE="1992",
            TRACKNUMBER="1",
            RELEASETYPE="single",
        )
        self.flac(
            self.root / "Downloads" / "b.flac",
            TITLE="Airbag",
            ARTIST="Radiohead",
            ALBUM="OK Computer",
            DATE="1997",
            TRACKNUMBER="1",
        )
        pool = organize.pool(self.root)
        folders = sorted(p["folder"] for s in pool["sources"] for p in s["suggest"])
        self.assertEqual(folders, ["Radiohead/1992 - Creep [Single]", "Radiohead/1997 - OK Computer"])
        assignments = [{"paths": p["paths"], "folder": p["folder"]} for s in pool["sources"] for p in s["suggest"]]
        plan = organize.plan(self.root, assignments, rename=True)
        self.assertEqual(
            sorted(m["to"] for m in plan["moves"] if not m["with"]),
            [
                "Radiohead/1992 - Creep [Single]/Radiohead - 01 - Creep.flac",
                "Radiohead/1997 - OK Computer/Radiohead - 01 - Airbag.flac",
            ],
        )
        done = organize.apply(self.root, assignments, plan["token"], rename=True)
        index = library_index.scan(self.root, use_cache=False, layout_only=True)
        self.assertEqual(
            sorted(a.folder for a in index.albums), ["Radiohead/1992 - Creep [Single]", "Radiohead/1997 - OK Computer"]
        )
        self.assertEqual(index.unsorted, [], "every layout counts as sorted")
        organize.undo(self.root, done["journal"])
        self.assertTrue((self.root / "Downloads" / "a.flac").is_file())
        self.assertTrue((self.root / "Downloads" / "b.flac").is_file())

    def test_a_year_in_front_is_a_year_not_an_artist(self):
        self.flac(self.root / "Radiohead" / "2000 - Kid A" / "01.flac")
        index = library_index.scan(self.root, use_cache=False, layout_only=True)
        a = index.albums[0]
        self.assertEqual((a.artist, a.album, a.year), ("Radiohead", "Kid A", "2000"))


class SettingsChoose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()

    def tearDown(self):
        naming.use()
        self.env.stop()
        self.tmp.cleanup()

    def test_settings_set_the_naming(self):
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests.test_health import FakeMB

        core = App(settings=Settings(), mb_client=FakeMB([]))
        try:
            self.assertEqual(naming.current(), naming.Naming())
            core.update_settings({"folder_layout": "album", "song_layout": "nn", "mark_singles": True})
            self.assertEqual(naming.current(), naming.Naming("album", "nn", True))
            out = core.update_settings({"folder_layout": "nonsense"})
            self.assertEqual((naming.current().folder, out["settings"]["folder_layout"]), ("album-year", "album-year"))
            self.assertEqual(Settings.load().song_layout, "nn", "kept in the settings file")
        finally:
            core.shutdown()


if __name__ == "__main__":
    unittest.main()
