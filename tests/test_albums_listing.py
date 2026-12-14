"""How untidy folders are listed as albums, and what Organize files and Health check make of them, on the messes
tools/make_test_library.py makes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index, organize
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC, tone_wav

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")


def wav(path: Path, seed: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(tone_wav(44100, seed=seed))
    return path


@NEED
class Cleanup(unittest.TestCase):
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
        self.root.mkdir()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def flac(self, rel: str, **tags) -> Path:
        return self.messy.flac(self.root / rel, **tags)

    def suggested(self, pool: dict) -> dict:
        return {p: g["folder"] for s in pool["sources"] for g in s["suggest"] for p in g["paths"]}

    def assign(self, pool: dict) -> list:
        return [{"paths": g["paths"], "folder": g["folder"]} for s in pool["sources"] for g in s["suggest"]]

    # 1
    def test_two_copies_of_one_album_are_one_album(self):
        flac_dir = "Ada Quill - Silver Thread (2017) [FLAC]"
        for n in (1, 2):
            self.flac(f"{flac_dir}/0{n} Song {n}.flac")
            self.messy.mp3(
                self.root / f"Downloads/Ada Quill - Silver Thread (2017) [MP3 V0]/0{n} Song {n}.mp3",
                [
                    self.messy.TPE1(encoding=3, text="Ada Quill"),
                    self.messy.TALB(encoding=3, text="Silver Thread"),
                    self.messy.TIT2(encoding=3, text=f"Song {n}"),
                ],
            )
        pool = organize.pool(self.root)
        placed = self.suggested(pool)
        self.assertEqual(
            placed[f"{flac_dir}/01 Song 1.flac"], "Ada Quill/Silver Thread (2017)"
        )  # no "[FLAC]", the year kept
        self.assertFalse(any(p.startswith("Downloads/") for p in placed), "the MP3 copy is kept apart")
        mp3 = next(s for s in pool["sources"] if s["folder"].startswith("Downloads/"))
        self.assertEqual(mp3["doubles"][0]["of"], flac_dir)

    def test_format_words_come_off_folder_names(self):
        for name, want in [
            ("Silver Thread (2017) [FLAC]", "Silver Thread"),
            ("Copper Sky [24-96 HD]", "Copper Sky"),
            ("Night Ferries (MP3)", "Night Ferries"),
            ("X [MP3 V0]", "X"),
            ("Glass Harbour (Deluxe Edition)", "Glass Harbour (Deluxe Edition)"),
        ]:
            self.assertEqual(organize.strip_format_words(name), want)

    # 4
    def test_an_album_in_two_disc_named_folders_becomes_one_album_with_its_discs(self):
        for d in (1, 2):
            for n in (1, 2):
                self.flac(f"Pale Meridian - Lowlands CD{d}/Track 0{n}.flac")
        pool = organize.pool(self.root)
        self.assertEqual(set(self.suggested(pool).values()), {"Pale Meridian/Lowlands"})
        plan = organize.plan(self.root, self.assign(pool))
        self.assertEqual(plan["problems"], [])
        self.assertEqual(
            sorted(m["to"] for m in plan["moves"]),
            [
                "Pale Meridian/Lowlands/CD1/Track 01.flac",
                "Pale Meridian/Lowlands/CD1/Track 02.flac",
                "Pale Meridian/Lowlands/CD2/Track 01.flac",
                "Pale Meridian/Lowlands/CD2/Track 02.flac",
            ],
        )
        organize.apply(self.root, self.assign(pool), plan["token"])
        after = organize.pool(self.root)
        self.assertEqual(after["sources"], [], "what Organize made is sorted")
        self.assertIn({"name": "Pale Meridian", "albums": ["Lowlands"]}, after["artists"])

    # 5
    def test_folders_that_arent_artists_are_not_drawn_as_artists(self):
        self.flac("Marlow Fen/Glass Harbour/01 A.flac")
        (self.root / "Empty Folder").mkdir()
        (self.root / "Old Stuff").mkdir()
        (self.root / "Old Stuff" / ".DS_Store").write_bytes(b"x")
        (self.root / "Old PC" / "My Music").mkdir(parents=True)
        (self.root / "Old PC" / "My Music" / "a.wma").write_bytes(b"x")
        (self.root / "Ape Rip" / "Teodor Blum - Ironwork").mkdir(parents=True)
        (self.root / "Ape Rip" / "Teodor Blum - Ironwork" / "01.ape").write_bytes(b"MAC junk")
        self.flac("Ada Quill - Silver Thread [FLAC]/01 A.flac")
        (self.root / "Ada Quill - Silver Thread [FLAC]" / "Scans").mkdir()
        (self.root / "Ada Quill - Silver Thread [FLAC]" / "Scans" / "booklet.pdf").write_bytes(b"%PDF")
        self.assertEqual(organize.layout(self.root), [{"name": "Marlow Fen", "albums": ["Glass Harbour"]}])

    # 6
    def test_compilations_and_placeholder_folders_are_sorted(self):
        for n, who in ((1, "Kestrel & Vine"), (2, "Wren Atlas")):
            self.flac(
                f"Compilations/Late Night Radio/0{n}.flac",
                TITLE=f"S{n}",
                ARTIST=who,
                ALBUMARTIST="Various Artists",
                ALBUM="Late Night Radio",
                DATE="2016",
            )
        self.flac("Unknown Artist/Unknown Album/01.flac", TITLE="What", ARTIST="Rook & Sparrow", ALBUM="What Now")
        self.assertFalse(library_index.in_layout("Compilations/Late Night Radio"))
        self.assertFalse(library_index.in_layout("Unknown Artist/Unknown Album"))
        (self.root / "Ape Rip" / "Teodor Blum - Ironwork").mkdir(parents=True)
        (self.root / "Ape Rip" / "Teodor Blum - Ironwork" / "01.ape").write_bytes(b"MAC junk")
        ape = library_index.read_album(
            self.root,
            self.root / "Ape Rip" / "Teodor Blum - Ironwork",
            library_index.album_files(self.root / "Ape Rip" / "Teodor Blum - Ironwork"),
        )
        self.assertEqual(
            (ape.artist, ape.album), ("Teodor Blum", "Ironwork"), "untagged: by its folder's name, not Ape Rip"
        )
        placed = self.suggested(organize.pool(self.root))
        self.assertEqual(placed["Compilations/Late Night Radio/01.flac"], "Various Artists/Late Night Radio (2016)")
        self.assertEqual(placed["Unknown Artist/Unknown Album/01.flac"], "Rook & Sparrow/What Now")

    # 7
    def test_a_compilation_with_no_album_artist_is_one_album(self):
        for n, who in ((1, "Kestrel & Vine"), (2, "Juniper Hale"), (3, "Wren Atlas")):
            self.flac(f"Summer Mix 2016/0{n}.flac", TITLE=f"S{n}", ARTIST=who, ALBUM="Summer Mix 2016")
        self.flac("Downloads/01 Solo.flac", TITLE="Solo", ARTIST="Wren Atlas", ALBUM="Hollow Sun")
        placed = self.suggested(organize.pool(self.root))
        self.assertEqual({placed[f"Summer Mix 2016/0{n}.flac"] for n in (1, 2, 3)}, {"Various Artists/Summer Mix 2016"})
        self.assertEqual(placed["Downloads/01 Solo.flac"], "Wren Atlas/Hollow Sun", "one artist's album is theirs")

    # 8
    def test_a_booklet_folder_goes_with_its_album(self):
        src = "Ada Quill - Silver Thread (2017)"
        self.flac(f"{src}/01 A.flac")
        (self.root / src / "cover.jpg").write_bytes(self.messy.image((600, 600)))
        (self.root / src / "Scans").mkdir()
        (self.root / src / "Scans" / "booklet.pdf").write_bytes(b"%PDF")
        pool = organize.pool(self.root)
        plan = organize.plan(self.root, self.assign(pool))
        moves = {m["from"]: m["to"] for m in plan["moves"]}
        self.assertEqual(moves[f"{src}/Scans/booklet.pdf"], "Ada Quill/Silver Thread (2017)/Scans/booklet.pdf")
        self.assertEqual(plan["left"], [])
        organize.apply(self.root, self.assign(pool), plan["token"])
        self.assertFalse((self.root / src).exists(), "nothing is left behind")

    # 9
    def test_a_song_already_in_its_album_is_said_so_not_suggested(self):
        tags = dict(ARTIST="Fennimore Grey", ALBUM="Blue Hours")
        self.flac("Fennimore Grey/Blue Hours/03. Slow Weather.flac", TITLE="Slow Weather", TRACKNUMBER="3", **tags)
        self.flac("Incoming/03. Slow Weather.flac", TITLE="Slow Weather", TRACKNUMBER="3", **tags)
        self.flac("Incoming/04. Tide.flac", TITLE="Tide", TRACKNUMBER="4", **tags)
        pool = organize.pool(self.root)
        placed = self.suggested(pool)
        self.assertEqual(placed, {"Incoming/04. Tide.flac": "Fennimore Grey/Blue Hours"})
        song = next(x for s in pool["sources"] for x in s["songs"] if x["path"] == "Incoming/03. Slow Weather.flac")
        self.assertEqual(song["already"], "Fennimore Grey/Blue Hours")
        self.assertEqual(organize.plan(self.root, self.assign(pool))["problems"], [])

    # 10
    def test_loose_songs_are_not_one_album(self):
        tags = dict(ARTIST="Marlow Fen", ALBUM="Glass Harbour")
        self.flac("Marlow Fen/Glass Harbour/01 One.flac", TITLE="One", TRACKNUMBER="1", **tags)
        self.flac("05 Five.flac", TITLE="Five", TRACKNUMBER="5", **tags)
        self.messy.mp3(self.root / "track03.mp3")
        loose = health.read_album(self.root, self.root, library_index.album_files(self.root, self.root))
        self.assertIn(loose.artist, ("", "?"))
        self.assertEqual(loose.album, library_index.LOOSE)
        words = " ".join(f.text for f in health.local_findings(loose))
        self.assertNotIn("Mixed:", words)
        self.assertIn("Compressed", words)
        album = health.read_album(
            self.root,
            self.root / "Marlow Fen/Glass Harbour",
            library_index.album_files(self.root / "Marlow Fen/Glass Harbour"),
        )
        health.mark_duplicates(health.HealthReport(root=str(self.root), albums=[loose, album]))
        self.assertFalse(any(f.kind == health.DUPES for f in album.findings), "loose songs aren't a part of it")

    # 11
    def test_side_a_and_side_b_are_two_songs(self):
        wav(self.root / "Misc/Tape 3/Tape 3 side a.wav", seed=1)
        wav(self.root / "Misc/Tape 3/Tape 3 side b.wav", seed=2)
        folder = self.root / "Misc/Tape 3"
        h = health.read_album(self.root, folder, library_index.album_files(folder))
        self.assertEqual(health.inner_duplicates(h), [])

    # 12
    def test_a_mixed_album_is_never_labelled_lossless(self):
        e = library_index.AlbumEntry(
            folder="Ottoline Park/Songs for Rain",
            artist="Ottoline Park",
            album="Songs for Rain",
            year="",
            tracks=4,
            discs=1,
            formats={"FLAC 16/44.1": 2, "MP3 320": 2},
            lossless=False,
            size=0,
            seconds=0,
            has_cover=False,
            signature="",
        )
        self.assertEqual(e.quality, "lossy")
        self.assertEqual(e.format_label, "MP3 320 (mixed)")
        e.formats = {"FLAC 16/44.1": 3, "MP3 320": 1}
        self.assertTrue(e.format_label.startswith("MP3"))
        e.formats, e.lossless = {"FLAC 16/44.1": 3, "FLAC 24/96": 1}, True
        self.assertEqual(e.format_label, "FLAC 16/44.1 (mixed)")

    # 13
    def test_covers_named_as_players_name_them_are_found_by_the_list(self):
        for folder, name in (
            ("The Lantern Choir/Paper Moons", "Front.png"),
            ("Kestrel & Vine/Low Country", "AlbumArt_{0A1B}_Large.jpg"),
        ):
            with self.subTest(name):
                self.flac(f"{folder}/01 A.flac", TITLE="A", ARTIST=folder.split("/")[0], ALBUM=folder.split("/")[1])
                (self.root / folder / name).write_bytes(self.messy.image((600, 600)))
                entry = library_index.read_album(
                    self.root, self.root / folder, library_index.album_files(self.root / folder)
                )
                self.assertTrue(entry.has_cover)
                self.assertIn(self.root / folder / name, library_index.with_covers(self.root / folder, []))


if __name__ == "__main__":
    unittest.main()
