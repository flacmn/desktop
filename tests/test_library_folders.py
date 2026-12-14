"""Several music folders: the first folder (Settings'
`library`) and any added ones (`also_read`, libmn/folders.py). An added folder's albums are listed, played, checked,
sent and burned with the first folder's, keyed "@<id>/Artist/Album"; nothing in it is moved."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_health import flac_bytes, write_track


def album(root: Path, artist: str, title: str, songs: int = 2) -> Path:
    folder = root / artist / title
    for n in range(1, songs + 1):
        write_track(folder / f"{n:02d} Song {n}.flac", flac_bytes(0.5), f"Song {n}", n, artist=artist, album=title)
    return folder


class Keys(unittest.TestCase):
    """folders.py on its own: a key says which folder it's in."""

    def setUp(self):
        from libmn import folders

        self.f = folders
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        (self.base / "Main").mkdir()
        (self.base / "NAS").mkdir()
        self.fid = folders.folder_id(self.base / "NAS")
        folders.set_added({self.fid: self.base / "NAS"})

    def tearDown(self):
        self.f.set_added({})
        self.tmp.cleanup()

    def test_an_added_folders_id_is_the_same_each_time(self):
        self.assertRegex(self.fid, r"^@[0-9a-f]{8}$")
        self.assertEqual(self.f.folder_id(self.base / "NAS"), self.fid)
        self.assertNotEqual(self.f.folder_id(self.base / "Main"), self.fid)

    def test_split_join_and_key_of(self):
        main = self.base / "Main"
        self.assertEqual(self.f.split("A/B"), ("", "A/B"))
        self.assertEqual(self.f.split(f"{self.fid}/A/B"), (self.fid, "A/B"))
        self.assertEqual(self.f.split("@nothex1/A/B"), ("", "@nothex1/A/B"))
        self.assertEqual(self.f.join(main, "A/B"), main / "A/B")
        self.assertEqual(self.f.join(main, f"{self.fid}/A/B"), self.base / "NAS" / "A/B")
        self.assertEqual(self.f.key_of(main, main / "A/B/01.flac"), "A/B/01.flac")
        self.assertEqual(self.f.key_of(main, self.base / "NAS/A/B/01.flac"), f"{self.fid}/A/B/01.flac")
        self.assertIsNone(self.f.key_of(main, self.base / "elsewhere.flac"))
        self.assertEqual(self.f.artist_of(f"{self.fid}/Miles Davis/Kind of Blue"), "Miles Davis")
        self.assertEqual(self.f.artist_of("Miles Davis/Kind of Blue"), "Miles Davis")

    def test_a_folder_no_longer_read_is_never_there(self):
        self.f.set_added({})
        where = self.f.join(self.base / "Main", f"{self.fid}/A/B")
        self.assertFalse(where.exists())
        self.assertFalse(self.f.inside(self.base / "Main", f"{self.fid}/A/B", self.base / "NAS/A/B"))

    def test_dot_dot_in_a_key_stays_out(self):
        main = self.base / "Main"
        key = f"{self.fid}/../Main/x"
        self.assertFalse(self.f.inside(main, key, self.f.join(main, key)))


class Old(unittest.TestCase):
    """A settings file from before: one folder, no `also_read`."""

    def test_a_single_folder_config_still_reads(self):
        from libmn.gui.settings import Settings

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"library": "/music", "gui": {"library": "/music", "appearance": "dark"}}))
            with mock.patch.dict(os.environ, {"LIBMN_CONFIG": str(cfg)}):
                s = Settings.load()
                self.assertEqual(s.library, "/music")
                self.assertEqual(s.also_read, [])
                self.assertEqual(s.added_folders(), [])
                self.assertEqual(s.update({"also_read": [{"id": "@00000000", "path": "/x"}]}), ["also_read"])
                s.also_read = [
                    {"id": "@00000000", "path": "/x"},
                    "junk",
                    {"id": 3, "path": "/y"},
                    {"id": "@1", "path": ""},
                ]
                self.assertEqual([a["path"] for a in s.added_folders()], ["/x"])


class App(unittest.TestCase):
    def setUp(self):
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.main, self.nas = self.base / "Music", self.base / "NAS"
        album(self.main, "Main Artist", "First Album")
        self.nas_album = album(self.nas, "NAS Artist", "Second Album", songs=3)
        (self.nas / "loose").mkdir()
        write_track(self.nas / "loose" / "x.flac", flac_bytes(0.5), "x", 1)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(self.base / "config.json"),
                "LIBMN_CACHE": str(self.base / "cache"),
                "LIBMN_DATA": str(self.base / "data"),
            },
        )
        self.env.start()
        self.Settings = Settings
        s = Settings(library=str(self.main))
        s.save()
        self.core = App(settings=s)

    def tearDown(self):
        from libmn import folders

        self.core.shutdown()
        folders.set_added({})
        self.env.stop()
        self.tmp.cleanup()

    def read(self) -> dict:
        self.core._ensure_library()
        return {a.folder: a for a in self.core.library.albums}

    def add(self) -> str:
        out = self.core.music_folder_add(str(self.nas))
        self.assertEqual(len(out["also"]), 1)
        return out["also"][0]["id"]

    def test_an_added_folders_albums_are_listed_with_the_first_folders(self):
        self.assertEqual(list(self.read()), ["Main Artist/First Album"])
        fid = self.add()
        albums = self.read()
        self.assertEqual(set(albums), {"Main Artist/First Album", f"{fid}/NAS Artist/Second Album"})
        self.assertEqual(albums[f"{fid}/NAS Artist/Second Album"].artist, "NAS Artist")
        listed = self.core.music_folders()
        self.assertEqual(listed["also"][0]["albums"], 1)
        self.assertEqual(listed["also"][0]["unsorted"], 1, "the loose folder isn't listed, and is counted")
        self.assertTrue(listed["also"][0]["connected"])
        # kept in the settings file, and read back
        again = self.Settings.load()
        self.assertEqual([a["id"] for a in again.added_folders()], [fid])

    def test_an_added_album_opens_plays_and_has_its_cover(self):
        fid = self.add()
        key = f"{fid}/NAS Artist/Second Album"
        page = self.core.library_album(key)
        self.assertEqual(len(page["tracks"]), 3)
        self.assertTrue(all(t["path"].startswith(fid + "/") for t in page["tracks"]))
        self.assertEqual(
            self.core.library_file(page["tracks"][0]["path"]), (self.nas_album / "01 Song 1.flac").resolve()
        )
        self.assertEqual(self.core._album_dir(key), self.nas_album.resolve())
        song = self.core._song(self.core._library(), page["tracks"][1]["path"])
        self.assertFalse(song.get("missing"))

    def test_refused_folders(self):
        for bad, said in (
            (self.main / "Main Artist", "in your music folder"),
            (self.base, "inside that folder"),
            (self.base / "nope", "Not a folder"),
        ):
            with self.assertRaisesRegex(ValueError, said):
                self.core.music_folder_add(str(bad))
        self.add()
        with self.assertRaisesRegex(ValueError, "added already"):
            self.core.music_folder_add(str(self.nas / "NAS Artist"))
        self.assertEqual(len(self.core.settings.added_folders()), 1)

    def test_removing_a_folder_takes_its_albums_away_and_touches_nothing(self):
        fid = self.add()
        self.assertEqual(len(self.read()), 2)
        out = self.core.music_folder_remove(fid)
        self.assertEqual(out["also"], [])
        self.assertEqual(list(self.read()), ["Main Artist/First Album"])
        self.assertTrue((self.nas_album / "01 Song 1.flac").is_file())
        from libmn.gui.errors import NotFound

        with self.assertRaises(NotFound):
            self.core.music_folder_remove(fid)
        with self.assertRaises(NotFound):
            self.core.library_album(f"{fid}/NAS Artist/Second Album")

    def test_the_same_folder_added_again_keeps_its_key(self):
        fid = self.add()
        self.core.music_folder_remove(fid)
        self.assertEqual(self.add(), fid)

    def test_making_an_added_folder_the_first_one_stops_reading_it_twice(self):
        self.add()
        self.core.update_settings({"library": str(self.nas)})
        self.assertEqual(self.core.settings.added_folders(), [])
        self.assertEqual(list(self.read()), ["NAS Artist/Second Album"])

    def test_check_library_covers_added_folders(self):
        from libmn import health

        fid = self.add()
        report = health.scan(self.main)
        self.core._health_added(report, musicbrainz=False)
        folders = {a.folder for a in report.albums}
        self.assertIn(f"{fid}/NAS Artist/Second Album", folders)
        self.assertIn("Main Artist/First Album", folders)
        one = health.check_one(self.main, f"{fid}/NAS Artist/Second Album")
        self.assertEqual(len(one.tracks), 3)
        # removed: its rows leave the kept report
        self.core.health_index = report
        self.core.music_folder_remove(fid)
        self.assertEqual({a.folder for a in self.core.health_index.albums}, {"Main Artist/First Album"})

    def test_moving_files_is_for_the_first_folder_only(self):
        fid = self.add()
        key = f"{fid}/NAS Artist/Second Album"
        for fn in (
            lambda: self.core.health_merge_plan([key, "Main Artist/First Album"]),
            lambda: self.core.health_rename_misnamed([key]),
        ):
            with self.assertRaisesRegex(ValueError, "first music folder only"):
                fn()

    def test_send_burn_and_copy_take_an_added_album(self):
        from libmn import phone
        from libmn.cd import burn

        fid = self.add()
        key = f"{fid}/NAS Artist/Second Album"
        plan = phone.plan_album(self.main, key, "original")
        self.assertEqual((plan.artist, len(plan.files)), ("NAS Artist", 3))
        disc = burn.plan_album(self.main, key)
        self.assertEqual(len(disc.disc_tracks()), 3)
        self.assertTrue(all(t.rel.startswith(fid + "/") for t in disc.tracks))
        with self.assertRaisesRegex(ValueError, "outside your music folders"):
            self.core.copy_run([key], str(self.nas / "out"))

    def test_a_folder_whose_drive_is_away_says_so(self):
        fid = self.add()
        self.read()
        moved = self.base / "NAS-away"
        self.nas.rename(moved)
        listed = self.core.music_folders()
        self.assertFalse(listed["also"][0]["connected"])
        from libmn.gui.errors import NotFound

        with self.assertRaisesRegex(NotFound, "drive not connected"):
            self.core._album_dir(f"{fid}/NAS Artist/Second Album")
        self.core.watch_tick()  # seen gone, then back: the albums are read again
        moved.rename(self.nas)
        self.core.watch_tick()
        self.assertIsNone(self.core.library)
        self.assertIn(f"{fid}/NAS Artist/Second Album", self.read())

    def test_the_api(self):
        from fastapi.testclient import TestClient

        from libmn.gui.server import create_app

        http = TestClient(create_app(self.core, token="t"), headers={"x-libmn-token": "t"})
        self.assertEqual(http.get("/api/folders").json()["also"], [])
        r = http.post("/api/folders/add", json={"path": str(self.nas)})
        self.assertEqual(r.status_code, 200, r.text)
        fid = r.json()["also"][0]["id"]
        r = http.post("/api/folders/add", json={"path": str(self.nas)})
        self.assertEqual(r.status_code, 400)
        self.assertIn("added already", r.json()["error"])
        self.assertEqual(http.post("/api/folders/remove", json={"id": fid}).json()["also"], [])
        self.assertEqual(http.post("/api/folders/remove", json={"id": fid}).status_code, 404)


class Page(unittest.TestCase):
    def test_settings_lists_adds_and_removes_folders(self):
        js = (Path(__file__).parents[1] / "libmn/gui/static/js/settings.js").read_text(encoding="utf-8")
        for needle in (
            '"Music folders"',
            '"/folders"',
            '"/folders/add"',
            '"/folders/remove"',
            "Add folder…",
            '"Remove"',
            "Not connected",
            "flacmn never moves or renames files in added folders. New music goes to the first folder.",
        ):
            self.assertIn(needle, js)
        self.assertNotIn(
            "read only", js, "tags, covers and ReplayGain are written in added folders (owner, 2026-12-04)"
        )


if __name__ == "__main__":
    unittest.main()
