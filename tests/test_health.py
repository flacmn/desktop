"""Library Health Check: missing songs, low quality, missing art and duplicates, the Internet Archive search, and the
fixes (fetching tracks, saving a cover, merging duplicates). The audio files are built byte by byte (a FLAC STREAMINFO
with no frames, MP3 frames of silence), so these tests need neither flac nor ffmpeg."""

import io
import struct
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from libmn.tagging import read_track
from libmn import binaries, health


def flac_bytes(seconds: float = 2.0, rate: int = 44100, bits: int = 16, channels: int = 2) -> bytes:
    """A FLAC file of silence. With flac installed it is a real one (so it passes `flac -t`, which the fetch checks);
    without, just the header with its length, which is all the tag reading needs. Long ones stay header-only either
    way (they only carry a track length for MusicBrainz scoring)."""
    flac = binaries.flac()  # the same flac the app uses (PATH, or the bundled/packaging copy)
    if flac and bits == 16 and seconds <= 30:
        import numpy as np
        import os
        import subprocess
        from tests.helpers import pcm_wav

        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "in.wav"), os.path.join(tmp, "out.flac")
            Path(src).write_bytes(pcm_wav(np.zeros((int(seconds * rate), channels)), rate))
            subprocess.run([flac, "-s", "-f", "-o", dst, src], check=True, **binaries.NO_WINDOW)
            return Path(dst).read_bytes()
    total = int(seconds * rate)
    packed = (rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | total
    info = struct.pack(">HH", 4096, 4096) + b"\0\0\0" + b"\0\0\0" + packed.to_bytes(8, "big") + bytes(16)
    return b"fLaC" + bytes([0x80, 0, 0, 34]) + info


def mp3_bytes(kbps: int = 128, frames: int = 40) -> bytes:
    index = {128: 0x9, 192: 0xB, 256: 0xD, 320: 0xE}[kbps]
    header = bytes([0xFF, 0xFB, index << 4, 0x00])
    size = 144 * kbps * 1000 // 44100
    return (header + bytes(size - 4)) * frames


def jpeg(px: int = 600) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (px, px), (200, 40, 40)).save(out, "JPEG")
    return out.getvalue()


def write_track(
    path: Path,
    data: bytes,
    title: str,
    track: int,
    artist="Test Artist",
    album="Test Album",
    total: int = 0,
    disc: int = 0,
    art: bytes = None,
    tags: dict = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if path.suffix == ".flac":
        from mutagen.flac import FLAC, Picture

        f = FLAC(str(path))
        if f.tags is None:
            f.add_tags()
        f["TITLE"], f["ARTIST"], f["ALBUMARTIST"], f["ALBUM"] = title, artist, artist, album
        f["TRACKNUMBER"] = str(track)
        if total:
            f["TRACKTOTAL"] = str(total)
        if disc:
            f["DISCNUMBER"] = str(disc)
        if art:
            pic = Picture()
            pic.type, pic.mime, pic.data = 3, "image/jpeg", art
            f.add_picture(pic)
        for k, v in (tags or {}).items():
            f[k] = v
        f.save()
    else:
        from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2, TRCK

        id3 = ID3()
        for frame in (
            TIT2(encoding=3, text=title),
            TPE1(encoding=3, text=artist),
            TPE2(encoding=3, text=artist),
            TALB(encoding=3, text=album),
            TRCK(encoding=3, text=f"{track}/{total}" if total else str(track)),
        ):
            id3.add(frame)
        id3.save(str(path))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Music"
        self.root.mkdir()
        self.trash = Path(self.tmp.name) / "Trash"
        self.trash.mkdir()
        self.journal = Path(self.tmp.name) / "journals" / "merge.json"

    def tearDown(self):
        self.tmp.cleanup()

    def album(self, rel: str, tracks: list, fmt: str = "flac", cover: bytes = None, **kw) -> Path:
        """tracks: [(number, title)]"""
        folder = self.root / rel
        for n, title in tracks:
            data = flac_bytes() if fmt == "flac" else mp3_bytes(kw.get("kbps", 128))
            write_track(
                folder / f"{n:02d} - {title}.{fmt}",
                data,
                title,
                n,
                **{k: v for k, v in kw.items() if k in ("artist", "album", "total", "art", "tags")},
            )
        if cover:
            (folder / "cover.jpg").write_bytes(cover)
        return folder

    def scan(self, **kw):
        return health.scan(self.root, cache=Path(self.tmp.name) / "health.json", **kw)


class Checks(Base):
    def test_a_complete_flac_album_with_a_cover_is_healthy(self):
        self.album(
            "Test Artist/Test Album",
            [(1, "One"), (2, "Two"), (3, "Three")],
            cover=jpeg(),
            tags={"MUSICBRAINZ_ALBUMID": "rel-1"},
        )
        a = self.scan().albums[0]
        self.assertEqual(a.findings, [], a.findings)
        self.assertEqual((a.artist, a.album, len(a.tracks)), ("Test Artist", "Test Album", 3))

    def test_no_musicbrainz_ids_is_the_first_tag_problem(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())
        a = self.scan().albums[0]
        self.assertEqual([(f.kind, f.severity, f.text) for f in a.findings], [(health.TAGS, "bad", health.NO_MB)])
        self.assertEqual(self.scan().counts()["no_musicbrainz"], 1)

    def test_not_matched_to_musicbrainz_alone_is_nothing_to_fix(self):
        # a note, not a fault: the album counts as healthy and under no kind, and is counted apart
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())
        report = self.scan()
        a, counts = report.albums[0], report.counts()
        self.assertEqual(a.to_fix, set())
        self.assertEqual((counts["healthy"], counts["tags"], counts["no_musicbrainz"]), (1, 0, 1))
        self.assertEqual(a.to_dict()["to_fix"], [])

    def test_a_release_group_id_is_enough_to_count_as_matched(self):
        self.album("Test Artist/Test Album", [(1, "One")], cover=jpeg(), tags={"MUSICBRAINZ_RELEASEGROUPID": "rg-1"})
        self.assertNotIn(health.TAGS, self.scan().albums[0].kinds)

    def test_tag_problems_are_kept_with_the_cached_facts(self):
        folder = self.album("Test Artist/Test Album", [(1, "One")], cover=jpeg(), tags={"MUSICBRAINZ_ALBUMID": "rel-1"})
        write_track(
            folder / "02 - Two.flac",
            flac_bytes(),
            "Two",
            2,
            album="Another Album",
            tags={"MUSICBRAINZ_ALBUMID": "rel-1"},
        )
        for _ in range(2):  # read, then from the cache
            a = self.scan().albums[0]
            texts = [f.text for f in a.findings if f.kind == health.TAGS]
            self.assertTrue(any(t.startswith("Songs differ on the album") for t in texts), texts)
        counts = self.scan().counts()
        self.assertEqual((counts["tags"], counts["quality"], counts["misc"]), (1, 0, 0))

    def test_tag_problems_leave_out_what_other_kinds_report(self):
        self.album("Test Artist/Test Album", [(1, "One"), (3, "Three")], tags={"MUSICBRAINZ_ALBUMID": "rel-1"})
        a = self.scan().albums[0]
        self.assertEqual(sorted(a.kinds), [health.ART, health.MISSING])

    def test_gaps_and_tracktotal_are_missing_songs(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two"), (4, "Four")], total=6, cover=jpeg())
        a = self.scan().albums[0]
        f = [f for f in a.findings if f.kind == health.MISSING][0]
        self.assertEqual([m["track"] for m in f.missing], [3, 5, 6])
        self.assertIn("3, 5, 6 of 6", f.text.replace("tracks ", ""))

    def test_a_playlist_folder_is_no_album_with_missing_songs_nor_a_copy_of_one(self):
        # 2026-12-03: a "road trip mix" folder of one song from each of several albums was "missing disc 1: tracks
        # 4-6, 9-13, 15-31 of 31" and "Also in" the album most of its songs' tags happened to name
        sources = [("Sable Fox", "Coastline", 7), ("Tern Atlas", "Driftwood", 3), ("Umber Lake", "Pale Fire", 11)]
        for artist, album, n in sources:
            for k in (1, 2, n):
                write_track(
                    self.root / artist / album / f"{k:02d}.mp3",
                    mp3_bytes(320),
                    f"Song {k}",
                    k,
                    artist=artist,
                    album=album,
                    total=12,
                )
            (self.root / artist / album / "cover.jpg").write_bytes(jpeg())
            write_track(
                self.root / "Playlists" / "road trip" / f"{artist} {n:02d}.mp3",
                mp3_bytes(320),
                f"Song {n}",
                n,
                artist=artist,
                album=album,
                total=12,
            )
        by = {a.folder: a for a in self.scan().albums}
        mix = by["Playlists/road trip"]
        self.assertTrue(mix.mix)
        self.assertEqual((mix.artist, mix.album), ("Various Artists", "road trip"))
        self.assertNotIn(health.MISSING, mix.kinds)
        self.assertFalse([i for i in mix.tag_issues if "differ" in i or "repeat" in i], mix.tag_issues)
        self.assertNotIn(health.DUPES, by["Sable Fox/Coastline"].kinds)
        self.assertFalse(health.is_mix(["Overgrown", "Overgrown (Explicit)", "Overgrown [Deluxe]", "Overgrown"]))
        self.assertFalse(health.is_mix(["Clube da Esquina", "Clube da Esquina", "Clube da Esquina 2", ""]))

    def test_unnumbered_tracks_are_not_judged_on_numbering(self):
        folder = self.root / "Test Artist" / "Loose"
        write_track(folder / "Song.flac", flac_bytes(), "Song", 0)
        a = self.scan().albums[0]
        self.assertNotIn(health.MISSING, a.kinds)

    def test_lossy_low_bitrate_and_mixed_formats(self):
        self.album("A/Lossy", [(1, "One"), (2, "Two")], fmt="mp3", artist="A", album="Lossy", cover=jpeg())
        folder = self.album("B/Mixed", [(1, "One")], artist="B", album="Mixed", cover=jpeg())
        write_track(folder / "02 - Two.mp3", mp3_bytes(320), "Two", 2, artist="B", album="Mixed")
        by = {a.folder: a for a in self.scan().albums}
        lossy = [f for f in by["A/Lossy"].findings if f.kind == health.QUALITY][0]
        self.assertEqual(lossy.severity, "bad")
        self.assertIn("128 kbps", lossy.text)
        mixed = [f for f in by["B/Mixed"].findings if f.kind == health.QUALITY][0]
        self.assertEqual(mixed.text, "Mixed: 1 compressed and 1 lossless song", "the album page's words (E10)")
        self.assertEqual(mixed.severity, "warn", "a 320 kbps MP3 is high bitrate")

    def test_below_cd_resolution(self):
        folder = self.root / "C" / "Low"
        write_track(folder / "01 - One.flac", flac_bytes(rate=22050, bits=8), "One", 1, artist="C", album="Low")
        (folder / "cover.jpg").write_bytes(jpeg())
        a = self.scan().albums[0]
        self.assertTrue(any("below CD" in f.text for f in a.findings), a.findings)

    def test_missing_small_and_embedded_art(self):
        self.album("A/None", [(1, "One")], artist="A", album="None")
        self.album("B/Small", [(1, "One")], artist="B", album="Small", cover=jpeg(200))
        self.album("C/Embedded", [(1, "One")], artist="C", album="Embedded", art=jpeg(800))
        by = {a.folder: a for a in self.scan().albums}
        self.assertEqual([f.severity for f in by["A/None"].findings if f.kind == health.ART], ["bad"])
        self.assertIn("200 px", [f.text for f in by["B/Small"].findings if f.kind == health.ART][0])
        self.assertNotIn(health.ART, by["C/Embedded"].kinds)

    def test_unchanged_albums_come_from_the_cache_and_a_new_cover_is_noticed(self):
        folder = self.album("A/Album", [(1, "One")], artist="A", album="Album")
        self.assertIn(health.ART, self.scan().albums[0].kinds)
        from unittest import mock

        with mock.patch.object(health, "read_album", side_effect=AssertionError("re-read")):
            self.assertIn(health.ART, self.scan().albums[0].kinds)
        (folder / "cover.jpg").write_bytes(jpeg())
        self.assertNotIn(health.ART, self.scan().albums[0].kinds, "adding a cover changes the album's signature")


class FakeMB:
    def __init__(self, releases):
        self.releases = {r["id"]: r for r in releases}
        self.looked_up = []

    def search_releases(self, artist, album, limit=15):
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "score": 100,
                "status": "Official",
                "artist-credit": r["artist-credit"],
                "track-count": sum(len(m["tracks"]) for m in r["media"]),
            }
            for r in self.releases.values()
        ]

    def release(self, rid):
        self.looked_up.append(rid)
        return self.releases[rid]

    def search_recordings(self, artist, title, limit=15):
        return []

    def group_pressings(self, rg, limit=100):
        return [r for r in self.releases.values() if (r.get("release-group") or {}).get("id") == rg]

    def art_listing(self, rid):
        return [{"types": ["Front"], "image": f"https://coverartarchive.org/{rid}/front.jpg", "thumbnails": {}}]

    def cover(self, rid, group=""):
        return None


def mb_release(rid, titles, title="Test Album", artist="Test Artist"):
    return {
        "id": rid,
        "title": title,
        "date": "2001",
        "country": "US",
        "status": "Official",
        "artist-credit": [{"name": artist}],
        "release-group": {"id": f"rg-{rid}", "title": title},
        "media": [{"format": "CD", "tracks": [{"title": t, "length": 200000} for t in titles]}],
    }


class MusicBrainz(Base):
    def test_names_the_missing_songs_from_the_smallest_release_that_fits(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two"), (3, "Four")], cover=jpeg())
        mb = FakeMB(
            [
                mb_release("std", ["One", "Two", "Three", "Four"]),
                mb_release("dlx", ["One", "Two", "Three", "Four", "Bonus", "Demo"]),
            ]
        )
        a = self.scan(mb_client=mb, search_untagged=True).albums[0]
        f = [f for f in a.findings if f.kind == health.MISSING][0]
        self.assertEqual([m["title"] for m in f.missing], ["Three"], "the standard edition, not the deluxe one")
        self.assertIn("compared with Test Album", a.musicbrainz)

    def test_a_complete_album_clears_a_numbering_guess(self):
        self.album("Test Artist/Test Album", [(1, "One"), (3, "Two")], cover=jpeg())
        mb = FakeMB([mb_release("std", ["One", "Two"])])
        a = self.scan(mb_client=mb, search_untagged=True).albums[0]
        self.assertNotIn(health.MISSING, a.kinds)
        self.assertTrue(a.musicbrainz.startswith("complete"))


class Duplicates(Base):
    def test_the_same_album_in_two_folders(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], fmt="mp3", cover=jpeg())
        self.album("Test Artist/Test Album (Deluxe Edition)", [(1, "One"), (2, "Two"), (3, "Bonus")], cover=jpeg())
        albums = self.scan().albums
        self.assertTrue(all(health.DUPES in a.kinds for a in albums))
        f = [f for f in albums[0].findings if f.kind == health.DUPES][0]
        self.assertEqual(len(f.folders), 2)

    def test_a_song_twice_in_one_folder_but_not_three_interludes(self):
        folder = self.album(
            "A/Album", [(1, "One"), (2, "Interlude"), (3, "Interlude")], artist="A", album="Album", cover=jpeg()
        )
        write_track(folder / "01 - One.mp3", mp3_bytes(), "One", 1, artist="A", album="Album")
        a = self.scan().albums[0]
        dupes = [f for f in a.findings if f.kind == health.DUPES]
        self.assertEqual(len(dupes), 1)
        self.assertIn("1 song twice", dupes[0].text)

    def test_merge_keeps_the_best_copy_of_every_song_and_trashes_the_rest(self):
        mp3 = self.album("Test Artist/Test Album", [(1, "One"), (2, "Two"), (3, "Three")], fmt="mp3", cover=jpeg())
        (mp3 / "booklet.pdf").write_bytes(b"%PDF")
        flac = self.album("Test Artist/Test Album [FLAC]", [(1, "One"), (2, "Two")], album="Test Album [FLAC]")
        folders = ["Test Artist/Test Album", "Test Artist/Test Album [FLAC]"]
        plan = health.plan_merge(self.root, folders)
        self.assertEqual(plan["target"], "Test Artist/Test Album [FLAC]", "the folder with lossless songs stays")
        self.assertEqual(plan["drops"], 2)
        three = next(s for s in plan["songs"] if s["title"] == "Three")
        self.assertEqual(three["action"], "move", "a song only the MP3 copy has is kept, not lost")
        self.assertEqual(
            sorted(plan["trash"]), ["Test Artist/Test Album/01 - One.mp3", "Test Artist/Test Album/02 - Two.mp3"]
        )
        self.assertEqual(
            sorted(m["to"] for m in plan["moves"]),
            [
                "Test Artist/Test Album [FLAC]/03 - Three.mp3",
                "Test Artist/Test Album [FLAC]/booklet.pdf",
                "Test Artist/Test Album [FLAC]/cover.jpg",
            ],
            "every file that moves is in the plan",
        )

        result = health.apply_merge(self.root, folders, plan["token"], trash=self.trash, journal=self.journal)
        names = sorted(p.name for p in flac.iterdir())
        self.assertEqual(names, ["01 - One.flac", "02 - Two.flac", "03 - Three.mp3", "booklet.pdf", "cover.jpg"])
        self.assertFalse(mp3.exists(), "the emptied folder is taken away")
        self.assertEqual(result["removed"], ["Test Artist/Test Album"])
        trashed = [p for p in self.trash.iterdir()]
        self.assertEqual(len(trashed), 1)
        self.assertEqual(
            sorted(p.name for p in trashed[0].rglob("*.mp3")),
            ["01 - One.mp3", "02 - Two.mp3"],
            "the worse copies are in the Trash, not deleted",
        )
        from libmn.tagging import read_track

        self.assertEqual(read_track(flac / "03 - Three.mp3")["album"], "Test Album [FLAC]", "re-tagged to the album")

    def test_merge_files_into_the_layout_and_leaves_what_isnt_the_albums(self):
        # audit 2026-12-03: Merge all kept Blue Hours in Incoming/, trashed the whole Downloads folder (a zip, two
        # unfinished downloads) and filed an MP3 named .flac as FLAC
        lib = self.album(
            "Fennimore Grey/Blue Hours (2010)",
            [(1, "First Light"), (2, "Slow Weather")],
            artist="Fennimore Grey",
            album="Blue Hours",
        )
        inc = self.album(
            "Incoming/Fennimore Grey - Blue Hours",
            [(2, "Slow Weather"), (3, "Late Bus"), (4, "Blue Again")],
            artist="Fennimore Grey",
            album="Blue Hours",
            cover=jpeg(),
        )
        (inc / "Blue Hours.zip").write_bytes(b"PK")
        (inc / "05 - Streetlamp.flac.part").write_bytes(b"x")
        write_track(
            inc / "05 - Kite Song.mp3", mp3_bytes(), "Kite Song", 5, artist="Fennimore Grey", album="Blue Hours"
        )
        (inc / "05 - Kite Song.mp3").rename(inc / "05 - Kite Song.flac")  # MP3 data under a .flac name
        folders = ["Incoming/Fennimore Grey - Blue Hours", "Fennimore Grey/Blue Hours (2010)"]
        plan = health.plan_merge(self.root, folders)
        self.assertEqual(
            plan["target"], "Fennimore Grey/Blue Hours (2010)", "the copy in the layout, though it has fewer"
        )
        self.assertEqual(
            plan["left"],
            [
                "Incoming/Fennimore Grey - Blue Hours/05 - Streetlamp.flac.part",
                "Incoming/Fennimore Grey - Blue Hours/Blue Hours.zip",
            ],
        )
        kite = next(s for s in plan["songs"] if s["title"] == "Kite Song")
        self.assertEqual(
            (kite["keep"]["format"], kite["keep"]["to"]),
            ("MP3", "Fennimore Grey/Blue Hours (2010)/05 - Kite Song.mp3"),
            "an MP3 named .flac is an MP3",
        )
        self.assertEqual(len(plan["renames"]), 1)
        moved_from = {m["from"] for m in plan["moves"]}
        self.assertNotIn("Incoming/Fennimore Grey - Blue Hours/Blue Hours.zip", moved_from)

        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        result = health.apply_merge(self.root, folders, plan["token"], trash=self.trash, journal=self.journal)
        self.assertEqual(
            sorted(p.name for p in lib.iterdir()),
            [
                "01 - First Light.flac",
                "02 - Slow Weather.flac",
                "03 - Late Bus.flac",
                "04 - Blue Again.flac",
                "05 - Kite Song.mp3",
                "cover.jpg",
            ],
        )
        self.assertEqual(
            sorted(p.name for p in inc.iterdir()),
            ["05 - Streetlamp.flac.part", "Blue Hours.zip"],
            "the zip and the unfinished download stay where they were",
        )
        self.assertEqual(result["removed"], [])

        # Undo puts every file back, from the Trash too
        from libmn import organize

        with mock.patch.object(organize, "journal_dir", lambda: self.journal.parent):
            back = organize.undo(self.root.resolve(), self.journal.name)
        self.assertEqual(back["problems"], [])
        after = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(after, before)

    def test_no_copy_in_the_layout_makes_the_album_folder(self):
        loose = self.album(
            "Juniper Hale", [(1, "Orchard Lights"), (2, "Cider Press")], artist="Juniper Hale", album="Orchard Lights"
        )
        (loose / "lyrics.txt").write_text("la")
        plan = health.plan_merge(self.root, ["Juniper Hale"])
        self.assertTrue(plan["target_new"])
        self.assertEqual(plan["target"], "Juniper Hale/Orchard Lights")
        health.apply_merge(self.root, ["Juniper Hale"], plan["token"], trash=self.trash, journal=self.journal)
        self.assertEqual(
            sorted(p.name for p in (loose / "Orchard Lights").iterdir()),
            ["01 - Orchard Lights.flac", "02 - Cider Press.flac", "lyrics.txt"],
        )

    def test_merging_one_folder_trashes_its_worse_copies(self):
        folder = self.album("A/Album", [(1, "One"), (2, "Two")], artist="A", album="Album", cover=jpeg())
        write_track(folder / "01 - One.mp3", mp3_bytes(), "One", 1, artist="A", album="Album")
        plan = health.plan_merge(self.root, ["A/Album"])
        health.apply_merge(self.root, ["A/Album"], plan["token"], trash=self.trash, journal=self.journal)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["01 - One.flac", "02 - Two.flac", "cover.jpg"])
        self.assertEqual([p.name for p in next(self.trash.iterdir()).rglob("*.mp3")], ["01 - One.mp3"])

    def test_a_stale_plan_is_refused(self):
        self.album("A/Album", [(1, "One")], artist="A", album="Album")
        folder = self.album("A/Album (2)", [(1, "One")], artist="A", album="Album")
        plan = health.plan_merge(self.root, ["A/Album", "A/Album (2)"])
        write_track(folder / "02 - Two.flac", flac_bytes(), "Two", 2, artist="A", album="Album")
        with self.assertRaises(health.HealthError):
            health.apply_merge(
                self.root, ["A/Album", "A/Album (2)"], plan["token"], trash=self.trash, journal=self.journal
            )
        self.assertTrue((self.root / "A" / "Album").is_dir(), "nothing was moved")


class Api(Base):
    """The GUI's /api/health-check routes, end to end over HTTP: check, then merge."""

    def setUp(self):
        super().setUp()
        import os
        from unittest import mock
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        base = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
                "LIBMN_TRASH": str(self.trash),
            },
        )
        self.env.start()
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two"), (4, "Four")], total=4, cover=jpeg())
        self.album("Test Artist/Test Album (MP3)", [(1, "One"), (2, "Two")], fmt="mp3", album="Test Album (MP3)")
        self.core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        self.http = TestClient(create_app(self.core, token="t"))
        self.http.get("/?token=t")

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        super().tearDown()

    def wait(self, job_id):
        import time

        for _ in range(200):
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_check_then_merge(self):
        self.assertFalse(self.http.get("/api/health-check").json()["checked"])
        self.wait(self.http.post("/api/health-check/scan", json={}).json()["job_id"])
        report = self.http.get("/api/health-check").json()
        self.assertEqual(report["counts"]["duplicates"], 2)
        self.assertEqual(self.http.get("/api/health").status_code, 200, "the app's own status route still works")

        folder = "Test Artist/Test Album"
        album = self.http.get("/api/health-check/album", params={"folder": folder}).json()
        self.assertIn("missing_tracks", album["kinds"])
        self.assertEqual(
            self.http.post("/api/health-check/search", json={"folder": folder}).status_code,
            404,
            "no Internet Archive search in flacmn library",
        )

        folders = [folder, "Test Artist/Test Album (MP3)"]
        plan = self.http.post("/api/health-check/merge-plan", json={"folders": folders}).json()
        self.assertEqual((plan["target"], plan["drops"]), (folder, 2))
        self.wait(
            self.http.post("/api/health-check/merge", json={"folders": folders, "token": plan["token"]}).json()[
                "job_id"
            ]
        )
        report = self.http.get("/api/health-check").json()
        self.assertEqual([a["folder"] for a in report["albums"]], [folder])
        self.assertEqual(report["counts"]["duplicates"], 0)
        # Undo puts the folder merged away back, from the Trash
        merges = [x for x in self.http.get("/api/organize/history").json()["organizes"] if x["kind"] == "merge"]
        r = self.http.post("/api/organize/undo", json={"journal": merges[0]["journal"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["problems"], [])
        self.assertTrue((self.root / "Test Artist/Test Album (MP3)").is_dir())
        import time

        for _ in range(200):  # the library read the undo started, done before cleanup
            if not any(j["state"] in ("queued", "running") for j in self.http.get("/api/jobs").json()):
                break
            time.sleep(0.05)

    def pressings_mb(self):
        """Two pressings of Test Album: a CD with its label, and a vinyl one."""
        cd = mb_release("rel-cd", ["One", "Two", "Four"])
        cd["label-info"] = [{"label": {"name": "CD Label"}, "catalog-number": "CD-1"}]
        cd["barcode"] = "0123"
        lp = mb_release("rel-lp", ["One", "Two", "Four"])
        lp["release-group"]["id"] = "rg-rel-cd"
        lp["media"][0]["format"] = '12" Vinyl'
        for r in (cd, lp):
            for t in r["media"][0]["tracks"]:
                t["length"] = 2000
        return FakeMB([cd, lp])

    def test_the_check_finds_the_best_match_and_confirm_writes_the_album_only(self):
        self.core.mb = self.pressings_mb()
        self.wait(self.http.post("/api/health-check/scan", json={}).json()["job_id"])
        folder = "Test Artist/Test Album"
        for _ in range(200):
            s = self.http.get("/api/health-check/suggestions").json()
            if not s["running"] and s["items"].get(folder, {}).get("status") == "done":
                break
            import time

            time.sleep(0.05)
        best = s["items"][folder]["best"]
        self.assertIn(best["release_id"], ("rel-cd", "rel-lp"))
        before = read_track(self.root / folder / "01 - One.flac")
        p = self.http.post("/api/library/tags/apply", json={"folder": folder, "release_id": best["release_id"]}).json()
        self.assertTrue(p["diff"] or p["ids_added"])
        self.assertEqual(read_track(self.root / folder / "01 - One.flac"), before, "apply only shows what would change")
        r = self.http.put("/api/library/tags", json={"folder": folder, "meta": p["meta"]}).json()
        self.assertTrue(r["written"])
        t = read_track(self.root / folder / "01 - One.flac")
        self.assertEqual(
            (t["mb_releasegroup_id"], t["mb_release_id"], t["label"]),
            ("rg-rel-cd", "", ""),
            "the album, not a pressing",
        )
        self.assertNotIn(folder, self.http.get("/api/health-check/suggestions").json()["items"], "confirmed")

    def test_add_pressing_info_lists_the_pressings_and_writes_the_one_chosen(self):
        self.core.mb = self.pressings_mb()
        folder = "Test Artist/Test Album"
        r = self.wait(self.http.post("/api/library/pressings", json={"folder": folder}).json()["job_id"])
        self.assertTrue(r["needs_match"], "no release group yet")
        p = self.http.post("/api/library/tags/apply", json={"folder": folder, "release_id": "rel-cd"}).json()
        self.http.put("/api/library/tags", json={"folder": folder, "meta": p["meta"]})
        r = self.wait(self.http.post("/api/library/pressings", json={"folder": folder}).json()["job_id"])
        self.assertEqual(sorted(x["release_id"] for x in r["pressings"]), ["rel-cd", "rel-lp"])
        cd = next(x for x in r["pressings"] if x["release_id"] == "rel-cd")
        self.assertEqual((cd["label"], cd["catalog"], cd["barcode"]), ("CD Label", "CD-1", "0123"))
        self.http.post("/api/library/pressing", json={"folder": folder, "release_id": "rel-cd"})
        t = read_track(self.root / folder / "01 - One.flac")
        self.assertEqual(
            (t["mb_release_id"], t["label"], t["catalog"], t["title"]), ("rel-cd", "CD Label", "CD-1", "One")
        )

    def test_one_album_is_checked_without_the_library(self):
        folder = "Test Artist/Test Album"
        self.assertEqual(self.http.get("/api/health-check/album", params={"folder": folder}).status_code, 404)
        album = self.http.post("/api/health-check/album", json={"folder": folder}).json()
        self.assertEqual(album["folder"], folder)
        self.assertIn("missing_tracks", album["kinds"])
        self.assertIn("tags", album["kinds"], "no MusicBrainz IDs")
        report = self.http.get("/api/health-check").json()
        self.assertEqual((report["checked"], report["album_checks"]), (False, [folder]))
        self.assertEqual(self.http.get("/api/health-check/album", params={"folder": folder}).status_code, 200)
        self.wait(self.http.post("/api/health-check/scan", json={}).json()["job_id"])
        self.assertEqual(self.http.get("/api/health-check").json()["album_checks"], [], "the library check replaces it")


class Cover(Base):
    """Replacing a cover: the old one goes to the Trash."""

    def test_replace_cover_trashes_the_old_one_and_re_embeds(self):
        self.album("A/Album", [(1, "One"), (2, "Two")], artist="A", album="Album", cover=jpeg(200), art=jpeg(200))
        h = self.scan().albums[0]
        with self.assertRaises(health.HealthError):
            health.save_cover(self.root, h, jpeg(900))  # not without being asked to replace
        out = health.save_cover(self.root, h, jpeg(900), replace=True, trash=self.trash)
        self.assertEqual((out["written"], out["embedded"]), ("cover.jpg", 2))
        trashed = sorted(p.name for p in Path(out["trash"]).iterdir())
        self.assertEqual(trashed, ["cover.jpg", "embedded cover.jpg"], "the old cover can be put back")
        self.assertEqual(health.image_px(Path(out["trash"], "cover.jpg").read_bytes()), 200)
        again = self.scan().albums[0]
        self.assertEqual(again.cover_px, 900)
        self.assertEqual(health.image_px(health.embedded_cover(self.root / "A/Album/01 - One.flac")), 900)


class FakeMBIds:
    """MusicBrainz where the album is called something else ("The Test Album (Remastered)"), so a search by the
    album's name finds nothing; only the recording IDs or the song titles lead to it."""

    def __init__(self):
        titles = ["One", "Two", "Three", "Four"]
        self.album = mb_release("rel-album", titles, title="Test Album: The Remastered Collection")
        self.single = mb_release("rel-single", ["One"], title="One (single)")
        for rel in (self.album, self.single):
            for t in rel["media"][0]["tracks"]:
                t["id"] = f"trk-{rel['id']}-{t['title']}"
                t["recording"] = {"id": f"rec-{t['title']}", "title": t["title"]}
        self.calls = []

    def search_releases(self, artist, album, limit=15):
        self.calls.append("search_releases")
        return []

    def recording_releases(self, rid):
        self.calls.append(("recording", rid))
        out = [
            {
                "id": "rel-single",
                "title": "One (single)",
                "release-group": {"primary-type": "Single"},
                "media": [{"track-count": 1}],
            }
        ]
        return out + [
            {
                "id": "rel-album",
                "title": self.album["title"],
                "status": "Official",
                "release-group": {"primary-type": "Album"},
                "media": [{"track-count": 4}],
            }
        ]

    def releases_with_track(self, tid):
        self.calls.append(("track", tid))
        return []

    def search_recordings(self, artist, title, limit=15):
        self.calls.append(("search_recordings", title))
        return [
            {
                "id": f"rec-{title}",
                "releases": [{"id": "rel-album", "title": self.album["title"], "media": [{"track-count": 4}]}],
            }
        ]

    def release(self, rid):
        self.calls.append(("release", rid))
        return {"rel-album": self.album, "rel-single": self.single}[rid]


class MusicBrainzByIds(Base):
    def test_track_ids_find_an_album_named_differently(self):
        folder = self.root / "Test Artist" / "Test Album (2011 Remaster)"
        for n, t in ((1, "One"), (2, "Two"), (4, "Four")):
            write_track(
                folder / f"{n:02d} {t}.flac",
                flac_bytes(),
                t,
                n,
                album="Test Album (2011 Remaster)",
                tags={"MUSICBRAINZ_TRACKID": f"rec-{t}"},
            )
        (folder / "cover.jpg").write_bytes(jpeg())
        mb = FakeMBIds()
        a = self.scan(mb_client=mb).albums[0]
        f = [f for f in a.findings if f.kind == health.MISSING][0]
        self.assertEqual([m["title"] for m in f.missing], ["Three"])
        self.assertIn(("recording", "rec-One"), mb.calls)
        self.assertIn("Remastered Collection", a.musicbrainz)
        self.assertEqual(a.mb_match, "rel-album", "the album, not the one-track single")
        self.assertEqual(a.mb_release_id, "", "a match is never taken for the tags' own release")

    def test_song_titles_find_it_when_there_are_no_ids(self):
        self.album(
            "Test Artist/Test Album (2011 Remaster)",
            [(1, "One"), (2, "Two"), (3, "Three"), (4, "Four")],
            album="Test Album (2011 Remaster)",
            cover=jpeg(),
        )
        mb = FakeMBIds()
        a = self.scan(mb_client=mb, search_untagged=True).albums[0]
        self.assertTrue(a.musicbrainz.startswith("complete"), a.musicbrainz)
        self.assertTrue(any(c[0] == "search_recordings" for c in mb.calls if isinstance(c, tuple)))

    def test_ids_match_even_when_a_title_is_spelled_differently(self):
        folder = self.root / "Test Artist" / "Test Album"
        for n, t in ((1, "One"), (2, "Two"), (3, "3"), (4, "Four")):  # "3" is "Three" on MusicBrainz
            write_track(
                folder / f"{n:02d} {t}.flac",
                flac_bytes(),
                t,
                n,
                tags={"MUSICBRAINZ_TRACKID": f"rec-{'Three' if t == '3' else t}"},
            )
        a = self.scan(mb_client=FakeMBIds()).albums[0]
        self.assertTrue(a.musicbrainz.startswith("complete"), a.musicbrainz)


class MusicBrainzTags(Base):
    """Albums tagged with MusicBrainz IDs (Picard) are always compared with their release, a lookup or two each and no
    searching; untagged albums are only looked up when asked, since that means searching."""

    def tagged_album(self):
        folder = self.root / "Test Artist" / "Test Album"
        for n, title in ((1, "One"), (2, "Two"), (4, "Four")):
            write_track(
                folder / f"{n:02d} - {title}.flac",
                flac_bytes(),
                title,
                n,
                tags={"MUSICBRAINZ_ALBUMID": "rel-album", "MUSICBRAINZ_TRACKID": f"rec-{title}"},
            )
        (folder / "cover.jpg").write_bytes(jpeg())

    def test_a_tagged_album_is_compared_without_searching(self):
        self.tagged_album()
        mb = FakeMBIds()
        mb.album["title"] = "Something Else Entirely"  # the tags lead to it, whatever it is called
        a = self.scan(mb_client=mb).albums[0]
        self.assertEqual([m["title"] for f in a.findings if f.kind == health.MISSING for m in f.missing], ["Three"])
        self.assertEqual(mb.calls, [("release", "rel-album")], "one lookup: the tags' own release, no searches")

    def test_an_untagged_album_is_left_alone_unless_asked(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two"), (4, "Four")], cover=jpeg())
        mb = FakeMBIds()
        a = self.scan(mb_client=mb).albums[0]
        self.assertEqual(mb.calls, [])
        self.assertEqual(a.musicbrainz, "")
        self.assertIn("Missing track 3 of 4", [f.text for f in a.findings if f.kind == health.MISSING][0])


if __name__ == "__main__":
    unittest.main()
