"""A messy music folder (tests/messy.py) read by the library index, Health check and the album page: nothing in it
may stop the read, and every file that can't be used is skipped with a reason."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index, tagging
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")
ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0  # root reads anything: the permission cases can't fail
WINDOWS = os.name == "nt"  # no POSIX permissions, and file names are always Unicode
TOKEN = "test-token"


@NEED
class MessyLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import messy

        cls.messy = messy
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        cls.env.start()
        cls.root = (base / "Music").resolve()
        cls.root.mkdir()
        cls.made = messy.build(cls.root)
        started = time.monotonic()
        cls.index = library_index.scan(cls.root)
        cls.report = health.scan(cls.root)
        cls.seconds = time.monotonic() - started

    @classmethod
    def tearDownClass(cls):
        cls.messy.unlock(cls.root)
        cls.env.stop()
        cls.tmp.cleanup()

    def entry(self, case):
        return next(a for a in self.index.albums if a.folder == self.made[case])

    def checked(self, case):
        return self.report.get(self.made[case])

    def texts(self, case, kind=None):
        return [f.text for f in self.checked(case).findings if kind is None or f.kind == kind]

    # ---- the read as a whole -------------------------------------------------------------------------------------
    def test_the_whole_folder_is_read_quickly_and_every_album_is_listed(self):
        self.assertLess(self.seconds, 30, "nothing in the mess may hang the read")
        folders = {a.folder for a in self.index.albums}
        expected = {rel for case, rel in self.made.items() if case not in ("unreadable_folder",)}
        self.assertEqual(expected - folders, set())
        self.assertEqual({a.folder for a in self.report.albums}, folders, "Health check sees the same albums")

    def test_songs_straight_in_the_music_folder_are_an_album_not_a_crash(self):
        loose = self.entry("loose")
        self.assertEqual((loose.folder, loose.tracks), (".", 2))
        self.assertEqual(loose.album, "Loose Album", "the tags name it when they can")
        entry = library_index.read_album(self.root, self.root, [self.root / "another loose.mp3"])
        self.assertEqual(entry.album, library_index.LOOSE, "and a plain name when they can't")

    def test_junk_and_hidden_files_are_not_songs(self):
        self.assertEqual(self.entry("junk").tracks, 1)
        self.assertEqual(self.entry("junk").issues, ["no cover"])
        self.assertFalse(any(".Trashes" in a.folder for a in self.index.albums))

    def test_names_with_emoji_long_names_and_decomposed_accents_read_as_they_are(self):
        for case in ("emoji_names", "long_names", "nfd_names", "deep"):
            if case not in self.made:  # long names on Windows without LongPathsEnabled (messy.py)
                continue
            self.assertEqual(self.entry(case).tracks, 1, case)
            self.assertFalse(any("read" in i for i in self.entry(case).issues), case)
        self.assertEqual(self.entry("emoji_names").album, "Album 💿")

    def test_disc_folders_are_one_album(self):
        discs = self.entry("discs")
        self.assertEqual((discs.tracks, discs.discs), (4, 2))
        self.assertEqual(
            len(health.check_one(self.root, self.made["discs"]).tracks),
            4,
            "checking a two-disc album again finds its songs in CD1 and Disc 2",
        )

    def test_links_are_not_followed_into_loops_and_dangling_links_are_skipped(self):
        if "symlinks" not in self.made:
            self.skipTest("this user can't make symlinks (Windows: Developer Mode or an administrator)")
        links = self.entry("symlinks")
        self.assertEqual(links.tracks, 2, "01.flac and the link to it; not the dangling or self-linked names")
        self.assertFalse(any("loop" in a.folder for a in self.index.albums))

    # ---- tags ----------------------------------------------------------------------------------------------------
    def test_number_tags_that_arent_numbers_dont_make_a_good_file_unreadable(self):
        t = tagging.read_track(self.root / self.made["garbled_tags"] / "01.flac")
        self.assertNotIn("error", t)
        self.assertEqual((t["track"], t["tracktotal"], t["disc"], t["disctotal"]), (0, 0, 0, 0))
        self.assertFalse(any("can't be read" in x for x in self.texts("garbled_tags")), self.texts("garbled_tags"))
        self.assertIn("1 song with no track number", self.entry("garbled_tags").issues)

    def test_utf8_tags_marked_latin1_are_read_as_utf8(self):
        entry = self.entry("mixed_encodings")
        self.assertEqual((entry.artist, entry.album), ("Beyoncé", "Café"))
        self.assertFalse(any("disagree" in i for i in entry.issues), entry.issues)
        self.assertEqual(tagging.read_track(self.root / self.made["mixed_encodings"] / "02.mp3")["title"], "Déjà vu 2")
        self.assertEqual(tagging._undo_mojibake("Café"), "Café", "real Latin-1 text is left as it is")

    def test_missing_and_empty_tags_are_named(self):
        for case in ("no_tags", "empty_tags"):
            # one line per count: "2 songs with no title, album or track number"
            self.assertTrue(any(i.startswith("2 songs with no title") for i in self.entry(case).issues), case)

    # ---- broken files --------------------------------------------------------------------------------------------
    def test_empty_truncated_and_corrupt_files_are_skipped_with_a_reason(self):
        folder = self.root / self.made["broken_audio"]
        errors = {p.name: tagging.read_track(p).get("error") for p in folder.iterdir()}
        self.assertIsNone(errors["01 good.flac"])
        for ext in ("flac", "mp3", "wav", "m4a"):
            self.assertEqual(errors[f"02 zero.{ext}"], "an empty file (0 bytes)")
            if ext != "wav":  # a cut-short WAV's header still reads: left to the player (see the PR)
                self.assertTrue(errors[f"03 truncated.{ext}"], ext)
            self.assertTrue(errors[f"04 corrupt.{ext}"], ext)
        self.assertEqual(errors["03 truncated.flac"], "not a readable FLAC file (damaged or cut short)")
        self.assertEqual(self.entry("broken_audio").tracks, 13)
        # the zero-byte and random WAVs too, now that Health check reads WAV
        self.assertIn("11 files can't be read", " ".join(self.texts("broken_audio")))

    def test_broken_files_are_not_called_duplicates(self):
        self.assertEqual(
            self.texts("broken_audio", health.DUPES), [], "four unreadable 'zero' files are not four copies of a song"
        )

    def test_a_file_under_another_formats_name_says_what_it_really_is(self):
        folder = self.root / self.made["wrong_extension"]
        self.assertEqual(
            tagging.read_track(folder / "01 really mp3.flac")["error"],
            "really an MP3 file named .flac (rename it .mp3)",
        )
        self.assertEqual(
            tagging.read_track(folder / "02 really flac.mp3")["error"],
            "really a FLAC file named .mp3 (rename it .flac)",
        )
        self.assertIn("not a readable FLAC file", tagging.read_track(folder / "03 notes.flac")["error"])
        self.assertEqual(tagging.sniff(b"\xff\xfb\x90\x00"), "MP3")
        self.assertEqual(tagging.sniff(b"RIFF\x00\x00\x00\x00WAVE"), "WAV")

    @unittest.skipIf(ROOT_USER or WINDOWS, "running as root, or on Windows (chmod doesn't take reading away)")
    def test_a_song_without_read_permission_says_so(self):
        t = tagging.read_track(self.root / self.made["unreadable_file"] / "02.flac")
        self.assertEqual(t["error"], "can't be opened (permission denied)")
        self.assertIn("02.flac: can't be opened (permission denied)", self.entry("unreadable_file").issues)

    @unittest.skipIf(ROOT_USER or WINDOWS, "running as root, or on Windows (chmod doesn't take reading away)")
    def test_a_folder_without_read_permission_is_named_not_silently_missing(self):
        self.assertIn({"folder": self.made["unreadable_folder"], "reason": "permission denied"}, self.index.unreadable)
        self.assertIn("unreadable", self.index.to_dict())

    # ---- covers --------------------------------------------------------------------------------------------------
    def test_covers_that_cant_be_shown_are_said_in_health_check(self):
        self.assertEqual(self.texts("huge_cover", health.ART), ["Cover can't be shown (cover.png: too big)"])
        self.assertEqual(self.texts("broken_cover", health.ART), ["Cover can't be shown (cover.jpg: not an image)"])
        self.assertEqual(self.texts("empty_cover", health.ART), ["Cover can't be shown (folder.jpg: empty)"])
        self.assertEqual(
            self.texts("embedded_garbage", health.ART),
            ["Cover can't be shown (the picture in the songs: not an image)"],
        )
        self.assertEqual(self.texts("clean", health.ART), [])
        self.assertEqual(self.checked("clean").cover_px, 600)

    def test_a_good_picture_in_the_songs_still_counts_beside_a_broken_cover_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "A" / "B"
            p = self.messy.flac(folder / "01.flac", TITLE="One", ALBUM="B", TRACKNUMBER="1")
            tagging.write_flac(
                p,
                {"TITLE": "One", "ALBUM": "B", "TRACKNUMBER": "1"},
                tagging.prepare_cover(self.messy.image((700, 700))),
            )
            (folder / "cover.jpg").write_bytes(b"")
            h = health.read_album(Path(tmp), folder, [p])
        self.assertEqual(h.cover_px, 700)
        self.assertEqual(
            [(f.severity, f.text) for f in h.findings if f.kind == health.ART],
            [("warn", "Cover can't be shown (cover.jpg: empty)")],
        )

    # ---- albums across folders, folders with many albums -----------------------------------------------------------
    def test_one_album_split_across_folders_is_not_called_a_copy(self):
        self.assertEqual(
            self.texts("spread_1", health.DUPES),
            [f"The rest of this album is in {self.made['spread_2']} (no song is in both)"],
        )

    def test_several_albums_in_one_folder_are_explained(self):
        issues = self.entry("many_in_one").issues
        self.assertIn("songs differ on the album: First / Second / Third", issues)

    # ---- small parts ---------------------------------------------------------------------------------------------
    @unittest.skipIf(WINDOWS, "Windows file names are always Unicode")
    def test_a_name_that_isnt_utf8_doesnt_stop_the_signature(self):
        bad = Path(os.fsdecode(b"bad\xffname.flac"))
        with mock.patch.object(Path, "stat", return_value=os.stat(__file__)):
            self.assertTrue(library_index.signature([bad]))


@NEED
class MessyAlbumPages(unittest.TestCase):
    """GET /api/library and /api/library/album on every album of the messy folder."""

    def setUp(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests import messy

        self.messy = messy
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / "Music"
        self.root.mkdir()
        self.made = messy.build(self.root)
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
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        self.messy.unlock(self.root)
        self.tmp.cleanup()

    def album(self, case):
        return self.http.get("/api/library/album", params={"folder": self.made[case]})

    def test_every_album_page_opens(self):
        self.core.library = library_index.scan(self.core._library())
        self.assertEqual(self.http.get("/api/library").status_code, 200)
        for case in self.made:
            if case == "unreadable_folder" and not ROOT_USER:
                continue
            r = self.album(case)
            self.assertEqual(r.status_code, 200, f"{case}: {r.text[:300]}")

    @unittest.skipIf(ROOT_USER or WINDOWS, "running as root, or on Windows (chmod doesn't take reading away)")
    def test_a_folder_without_permission_says_so(self):
        r = self.album("unreadable_folder")
        self.assertEqual(r.status_code, 400)
        self.assertIn("no permission", r.text)

    def test_the_music_folders_own_page_is_its_loose_songs_not_the_whole_library(self):
        tracks = self.album("loose").json()["tracks"]
        self.assertEqual(sorted(t["path"] for t in tracks), ["Loose Song.flac", "another loose.mp3"])

    def test_an_album_page_holds_its_disc_folders_but_not_other_albums_below_it(self):
        self.assertEqual(len(self.album("discs").json()["tracks"]), 4)
        self.messy.flac(self.root / self.made["clean"] / "Bonus" / "01.flac", TITLE="Bonus")
        self.assertEqual(len(self.album("clean").json()["tracks"]), 2, "Bonus/ is an album of its own in the list")

    def test_an_empty_or_broken_cover_file_is_not_offered_as_the_cover(self):
        for case in ("broken_cover", "empty_cover", "huge_cover"):
            self.assertIsNone(self.album(case).json()["cover"], case)
            self.assertEqual(
                self.http.get("/api/library/cover", params={"folder": self.made[case]}).status_code, 404, case
            )
        self.assertEqual(self.album("clean").json()["cover"], f"{self.made['clean']}/cover.jpg")


if __name__ == "__main__":
    unittest.main()
