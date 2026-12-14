"""Compilations by the phone's rule:
an album with no album artist is Various Artists only when a song is flagged as a compilation or no artist is on more
than half its songs, a guest ("A feat. B") counting as the main artist A. The same in Albums (library_index), Check
library (health), Organize files and Edit tags (retag)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index, matching, organize, retag, tagging
from tests.test_health import flac_bytes, write_track


class Rule(unittest.TestCase):
    def test_no_artist_on_more_than_half(self):
        self.assertTrue(matching.is_compilation(["A", "B"]))
        self.assertTrue(matching.is_compilation(["A", "A", "B", "C"]), "A on exactly half: still a compilation")
        self.assertFalse(matching.is_compilation(["A", "A", "B"]), "two artists, one on most songs: A's album")
        self.assertFalse(matching.is_compilation(["A"]))
        self.assertFalse(matching.is_compilation(["A", "", ""]), "songs naming no artist don't count")

    def test_a_guest_counts_as_the_main_artist(self):
        for guest in ("A feat. B", "A ft. B", "A featuring B", "A (feat. B)", "A [Feat. B]", "a FEAT. C"):
            self.assertEqual(matching.normalize(matching.main_artist(guest)), "a", guest)
        self.assertFalse(matching.is_compilation(["A feat. B", "A ft. C", "A (featuring D)", "E"]), "an album of duets")
        self.assertEqual(matching.album_artist([], ["A feat. B", "A", "C"]), "A")
        self.assertEqual(
            matching.album_artist([], ["Aftermath", "Aftermath"]), "Aftermath", "only a whole word is a guest"
        )

    def test_a_flag_or_an_album_artist_decides(self):
        self.assertEqual(matching.album_artist([], ["A", "A"], flagged=True), "Various Artists")
        self.assertEqual(matching.album_artist(["X", ""], ["A", "B"]), "X", "an album artist always wins")
        self.assertEqual(matching.album_artist([], ["A", "B"]), "Various Artists")
        self.assertEqual(matching.album_artist([], []), "")


class InTheApp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = Path(self.tmp.name)
        self.root = base / "Music"
        self.root.mkdir()
        self.root = self.root.resolve()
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
        self.env.stop()
        self.tmp.cleanup()

    def album(self, folder: str, artists: list, tags: dict = None):
        for n, a in enumerate(artists, 1):
            write_track(
                self.root / folder / f"{n:02d}.flac",
                flac_bytes(0.5),
                f"Song {n}",
                n,
                artist=a,
                album=folder.split("/")[-1],
                tags=tags,
            )
        # write_track sets ALBUMARTIST to the song's artist: these albums have none
        from mutagen.flac import FLAC

        for p in (self.root / folder).glob("*.flac"):
            f = FLAC(str(p))
            del f["ALBUMARTIST"]
            f.save()

    def test_albums_check_library_and_edit_tags_agree(self):
        self.album("Mixed/Split", ["Kite", "Orchard"])
        self.album("Mixed/Duets", ["Juniper Hale feat. Kite", "Juniper Hale", "Juniper Hale ft. Orchard", "Moss"])
        self.album("Mixed/Mostly", ["Juniper Hale", "Juniper Hale", "Moss"])
        self.album("Mixed/Flagged", ["Juniper Hale", "Juniper Hale"], tags={"COMPILATION": "1"})
        want = {
            "Mixed/Split": "Various Artists",
            "Mixed/Duets": "Juniper Hale",
            "Mixed/Mostly": "Juniper Hale",
            "Mixed/Flagged": "Various Artists",
        }
        index = {a.folder: a.artist for a in library_index.scan(self.root).albums}
        checked = {a.folder: a.artist for a in health.scan(self.root).albums}
        edit = {f: retag.read_album(self.root / f)[0].albumartist for f in want}
        for folder, artist in want.items():
            self.assertEqual(index[folder], artist, f"Albums: {folder}")
            self.assertEqual(checked[folder], artist, f"Check library: {folder}")
            self.assertEqual(edit[folder], artist, f"Edit tags: {folder}")

    def test_the_compilation_flag_is_read(self):
        self.album("A/B", ["A"], tags={"COMPILATION": "1"})
        self.album("A/C", ["A"])
        self.assertTrue(tagging.read_track(self.root / "A/B/01.flac")["compilation"])
        self.assertFalse(tagging.read_track(self.root / "A/C/01.flac")["compilation"])

    def test_an_mp3s_tcmp_frame(self):
        from mutagen.id3 import ID3, TCMP, TIT2

        p = self.root / "A/D/01.mp3"
        p.parent.mkdir(parents=True)
        tags = ID3()
        tags.add(TIT2(encoding=3, text="x"))
        tags.add(TCMP(encoding=3, text="1"))
        tags.save(str(p))
        with open(p, "ab") as fh:
            fh.write(b"\xff\xfb\x90\x00" + b"\x00" * 413)
        self.assertTrue(tagging.read_track(p)["compilation"])

    def test_organize_files_one_album_by_the_rule(self):
        self.album("Downloads/Split", ["Kite", "Orchard"])
        self.album("Downloads/Duets", ["Juniper Hale feat. Kite", "Juniper Hale", "Juniper Hale"])
        pool = organize.pool(self.root)
        placed = {p["folder"]: sorted(p["paths"]) for s in pool["sources"] for p in s["suggest"]}
        self.assertEqual(placed["Various Artists/Split"], ["Downloads/Split/01.flac", "Downloads/Split/02.flac"])
        self.assertEqual(
            placed["Juniper Hale/Duets"],
            ["Downloads/Duets/01.flac", "Downloads/Duets/02.flac", "Downloads/Duets/03.flac"],
            "the guest's song stays with the album",
        )
        self.assertFalse(any(f.startswith("Juniper Hale feat") for f in placed))


if __name__ == "__main__":
    unittest.main()
