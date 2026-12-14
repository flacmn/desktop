"""Organize files: what isn't in <Artist>/<Album> is listed apart, suggested a place, moved only as previewed, and
put back by Undo; playlists, plays and On my phone follow the songs."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import library_index, organize, phonesync, playlists
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")
TOKEN = "test-token"


def files_under(root: Path) -> set:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@NEED
class Organize(unittest.TestCase):
    def setUp(self):
        from tests import messy

        self.messy = messy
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
        flac = messy.flac
        # in the layout already
        flac(
            self.root / "Radiohead" / "OK Computer" / "01 Airbag.flac",
            TITLE="Airbag",
            ARTIST="Radiohead",
            ALBUM="OK Computer",
            TRACKNUMBER="1",
        )
        # not: a downloads folder with two albums, one of them the album above
        flac(
            self.root / "Downloads" / "02 Paranoid Android.flac",
            TITLE="Paranoid Android",
            ARTIST="Radiohead",
            ALBUM="OK Computer",
            TRACKNUMBER="2",
        )
        flac(
            self.root / "Downloads" / "01 Hunter.flac",
            TITLE="Hunter",
            ARTIST="Björk",
            ALBUM="Homogenic",
            TRACKNUMBER="1",
            DATE="1997",
        )
        # a loose song, and an untagged folder named "Artist - Album" with a cover and Finder junk
        flac(self.root / "Loose.flac", TITLE="Loose", ARTIST="Nina Simone", ALBUM="Pastel Blues", DATE="1965")
        flac(self.root / "Aphex Twin - Drukqs (2001)" / "01.flac")
        (self.root / "Aphex Twin - Drukqs (2001)" / "cover.jpg").write_bytes(messy.image((600, 600)))
        (self.root / "Aphex Twin - Drukqs (2001)" / ".DS_Store").write_bytes(b"junk")
        # an album with its discs a level too deep
        for d in (1, 2):
            flac(
                self.root / "Stevie Wonder" / "Songs" / "Extra" / f"CD {d}" / "01.flac",
                TITLE=f"Disc {d}",
                ARTIST="Stevie Wonder",
                ALBUM="Songs in the Key of Life",
                DISCNUMBER=str(d),
                TRACKNUMBER="1",
            )
        # nothing to go on
        flac(self.root / "Unknown" / "track.flac")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def placements(self, pool):
        return {p["folder"]: sorted(p["paths"]) for s in pool["sources"] for p in s["suggest"]}

    def everything(self, pool):
        return [{"paths": p["paths"], "folder": p["folder"]} for s in pool["sources"] for p in s["suggest"]]

    def test_the_albums_list_reads_only_albums_in_the_layout(self):
        index = library_index.scan(self.root, layout_only=True)
        self.assertEqual([a.folder for a in index.albums], ["Radiohead/OK Computer"])
        self.assertEqual(
            {u["folder"] for u in index.unsorted},
            {".", "Downloads", "Aphex Twin - Drukqs (2001)", "Stevie Wonder/Songs/Extra", "Unknown"},
        )
        self.assertEqual(len(library_index.scan(self.root, use_cache=False).albums), 6, "without it, every album")

    def test_suggestions_come_from_tags_then_folder_names_and_join_albums_already_there(self):
        pool = organize.pool(self.root)
        self.assertEqual(
            [a["name"] for a in pool["artists"]],
            ["Radiohead", "Stevie Wonder"],
            "folders of songs (Downloads, Artist - Album, Unknown) aren't artists",
        )
        self.assertEqual(
            self.placements(pool),
            {
                "Radiohead/OK Computer": ["Downloads/02 Paranoid Android.flac"],  # the album already there
                "Björk/Homogenic (1997)": ["Downloads/01 Hunter.flac"],
                "Nina Simone/Pastel Blues (1965)": ["Loose.flac"],
                "Aphex Twin/Drukqs (2001)": [
                    "Aphex Twin - Drukqs (2001)/01.flac"
                ],  # from the folder's name, its year too
                "Stevie Wonder/Songs in the Key of Life": [
                    "Stevie Wonder/Songs/Extra/CD 1/01.flac",
                    "Stevie Wonder/Songs/Extra/CD 2/01.flac",
                ],
            },
        )
        why = {p["folder"]: (p["why"], p["new"]) for s in pool["sources"] for p in s["suggest"]}
        self.assertEqual(why["Radiohead/OK Computer"], ("tags", False))
        self.assertEqual(why["Aphex Twin/Drukqs (2001)"], ("folder name", True))
        unknown = next(s for s in pool["sources"] if s["folder"] == "Unknown")
        self.assertEqual(
            unknown["suggest"], [], "a song with no tags in a folder whose name says nothing stays the owner's"
        )

    def test_the_plan_moves_songs_with_their_cover_and_keeps_disc_folders(self):
        p = organize.plan(self.root, self.everything(organize.pool(self.root)))
        moves = {m["from"]: m["to"] for m in p["moves"]}
        self.assertEqual(moves["Aphex Twin - Drukqs (2001)/cover.jpg"], "Aphex Twin/Drukqs (2001)/cover.jpg")
        self.assertEqual(
            moves["Stevie Wonder/Songs/Extra/CD 2/01.flac"], "Stevie Wonder/Songs in the Key of Life/CD 2/01.flac"
        )
        self.assertEqual(moves["Downloads/01 Hunter.flac"], "Björk/Homogenic (1997)/01 Hunter.flac")
        self.assertNotIn("Aphex Twin - Drukqs (2001)/.DS_Store", moves)
        self.assertEqual(p["problems"], [])
        self.assertEqual(
            {a["folder"]: (a["new"], a["songs"]) for a in p["albums"]}["Radiohead/OK Computer"], (False, 1)
        )
        self.assertEqual(p["left"], [], "Downloads' songs go to two albums, but nothing stays in it")
        (self.root / "Downloads" / "notes.txt").write_text("keep me")
        p = organize.plan(self.root, self.everything(organize.pool(self.root)))
        self.assertEqual(p["left"], ["Downloads"], "a file that isn't going anywhere keeps its folder")

    def test_nothing_is_overwritten(self):
        self.messy.flac(self.root / "Radiohead" / "OK Computer" / "02 Paranoid Android.flac", TITLE="other")
        p = organize.plan(
            self.root, [{"paths": ["Downloads/02 Paranoid Android.flac"], "folder": "Radiohead/OK Computer"}]
        )
        self.assertEqual(p["moves"], [])
        self.assertIn("already has a file named", p["problems"][0]["reason"])

    def test_nothing_outside_the_music_folder_or_hidden_is_taken(self):
        for bad in ("../x.flac", "/etc/passwd", ".Trashes/a.flac"):
            p = organize.plan(self.root, [{"paths": [bad], "folder": "A/B"}])
            self.assertEqual((p["moves"], len(p["problems"])), ([], 1), bad)
        p = organize.plan(self.root, [{"paths": ["Loose.flac"], "folder": "A/B/C"}])
        self.assertIn("not an <Artist>/<Album> folder", p["problems"][0]["reason"])

    def test_a_new_album_by_name(self):
        p = organize.plan(
            self.root, [{"paths": ["Unknown/track.flac"], "artist": "radiohead", "album": "Amnesiac", "year": "2001"}]
        )
        self.assertEqual(
            p["moves"][0]["to"], "Radiohead/Amnesiac (2001)/track.flac", "into the artist's folder already there"
        )

    def test_apply_moves_only_what_was_previewed_and_undo_puts_everything_back(self):
        before = files_under(self.root)
        work = self.everything(organize.pool(self.root))
        p = organize.plan(self.root, work)
        with self.assertRaises(organize.OrganizeError):
            organize.apply(self.root, work, "not the token")
        self.assertEqual(files_under(self.root), before, "a refused apply moves nothing")
        done = organize.apply(self.root, work, p["token"])
        self.assertEqual(len(done["moved"]), len(p["moves"]))
        self.assertTrue((self.root / "Aphex Twin" / "Drukqs (2001)" / "01.flac").is_file())
        self.assertFalse(
            (self.root / "Aphex Twin - Drukqs (2001)").exists(), "the emptied folder (and its .DS_Store) went"
        )
        self.assertFalse((self.root / "Downloads").exists())
        self.assertFalse((self.root / "Stevie Wonder" / "Songs").exists(), "and its empty parents, up to the artist")
        self.assertTrue((self.root / "Unknown" / "track.flac").is_file(), "what had no place stays")
        index = library_index.scan(self.root, layout_only=True)
        self.assertEqual(len(index.albums), 5)
        self.assertEqual([u["folder"] for u in index.unsorted], ["Unknown"])
        self.assertEqual(organize.history()[0]["journal"], done["journal"])

        back = organize.undo(self.root, done["journal"])
        self.assertEqual(back["problems"], [])
        self.assertEqual(
            files_under(self.root),
            before - {"Aphex Twin - Drukqs (2001)/.DS_Store"},
            "every file is where it was (only the Finder's junk is gone)",
        )
        self.assertFalse((self.root / "Björk").exists(), "folders it made are gone again")
        with self.assertRaises(organize.OrganizeError):
            organize.undo(self.root, done["journal"])

    def test_a_folder_changed_after_the_preview_is_refused(self):
        work = [{"paths": ["Loose.flac"], "folder": "Nina Simone/Pastel Blues"}]
        p = organize.plan(self.root, work)
        time.sleep(0.01)
        (self.root / "Loose.flac").write_bytes((self.root / "Loose.flac").read_bytes() + b"\0")
        with self.assertRaises(organize.OrganizeError):
            organize.apply(self.root, work, p["token"])


@NEED
class OrganizeApi(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests import messy

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "Music"
        messy.flac(
            self.root / "Nina Simone" / "Pastel Blues" / "01 Be My Husband.flac",
            TITLE="Be My Husband",
            ARTIST="Nina Simone",
            ALBUM="Pastel Blues",
        )
        messy.flac(
            self.root / "Nina Simone - Wild Is the Wind" / "01 I Love Your Lovin' Ways.flac",
            TITLE="I Love Your Lovin' Ways",
            ARTIST="Nina Simone",
            ALBUM="Wild Is the Wind",
        )
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.core = App(settings=Settings(library=str(self.root)), mb_client=object())
        self.http = TestClient(create_app(self.core, token=TOKEN))
        self.http.get(f"/?token={TOKEN}")

    def tearDown(self):
        deadline = time.time() + 30  # the read of the music folder a move starts, before it's deleted
        while self.core._scan_job and time.time() < deadline:
            time.sleep(0.05)
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail("job did not finish")

    def library(self):
        self.core.library = library_index.scan(self.core._library(), layout_only=True)
        return self.http.get("/api/library").json()

    def test_read_preview_move_and_undo_with_playlists_plays_and_the_phone_following(self):
        lib = self.library()
        self.assertEqual([a["folder"] for a in lib["albums"]], ["Nina Simone/Pastel Blues"])
        self.assertEqual(lib["unsorted"], [{"folder": "Nina Simone - Wild Is the Wind", "files": 1}])
        old = "Nina Simone - Wild Is the Wind/01 I Love Your Lovin' Ways.flac"
        new = "Nina Simone/Wild Is the Wind/01 I Love Your Lovin' Ways.flac"
        pl = playlists.Store().create("Late night", [old])
        playlists.Store().like(old)
        phonesync.Plays().add("phone", [(old, 1792000000)])
        phonesync.OnPhone().add({"Nina Simone - Wild Is the Wind": "FLAC"})
        phonesync.OnPhone().made("Nina Simone - Wild Is the Wind", "Nina Simone/Wild Is the Wind")

        from libmn import health

        self.core.health_index = health.scan(self.core._library())
        checked = lambda: {a.folder for a in self.core.health_index.albums}
        self.assertIn("Nina Simone - Wild Is the Wind", checked())
        pool = self.wait(self.http.post("/api/organize/read").json()["job_id"])
        work = [{"paths": p["paths"], "folder": p["folder"]} for s in pool["sources"] for p in s["suggest"]]
        plan = self.http.post("/api/organize/plan", json={"assignments": work}).json()
        self.assertEqual([m["to"] for m in plan["moves"]], [new])
        bad = self.http.post("/api/organize/apply", json={"assignments": work, "token": "x"})
        self.assertEqual(bad.status_code, 400)
        done = self.http.post("/api/organize/apply", json={"assignments": work, "token": plan["token"]}).json()
        self.assertEqual(done["moved"], [[old, new]])
        self.assertEqual(playlists.Store().get(pl.id).tracks, [new])
        self.assertEqual(playlists.Store().liked(), [new], "a liked song stays liked when it moves")
        self.assertEqual(phonesync.Plays().all(), [(new, 1792000000, "phone")])
        self.assertEqual(
            phonesync.OnPhone().albums(),
            {"Nina Simone/Wild Is the Wind": {"format": "FLAC", "dir": "Nina Simone/Wild Is the Wind"}},
            "the album keeps its folder on the phone: nothing is copied again",
        )
        self.assertEqual(self.http.get("/api/organize/history").json()["organizes"][0]["journal"], done["journal"])
        self.assertEqual(
            checked(), {"Nina Simone/Pastel Blues", "Nina Simone/Wild Is the Wind"}, "Health check follows"
        )

        back = self.http.post("/api/organize/undo", json={"journal": done["journal"]}).json()
        self.assertEqual(back["moved"], [[new, old]])
        self.assertEqual(playlists.Store().get(pl.id).tracks, [old])
        self.assertIn("Nina Simone - Wild Is the Wind", phonesync.OnPhone().albums())
        self.assertEqual(checked(), {"Nina Simone/Pastel Blues", "Nina Simone - Wild Is the Wind"}, "and back again")


if __name__ == "__main__":
    unittest.main()
