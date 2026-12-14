"""Every kind of file a new user's music folder holds, through every step that reads it: the tags read, the Albums
list, Health check's quality words, Edit tags, Organize files' suggestions and Add music › Files.

FLAC (16 and 24 bit), MP3, Apple Music's .m4a (ALAC and AAC), Ogg Vorbis, Opus, WAV, AIFF and WavPack are music (WAV's,
AIFF's and WavPack's tags are read, not edited); .wma isn't
read; an empty file, a cut-off FLAC and an MP3 named .flac are explained, never a crash."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index, organize, retag, tagging
from tests.helpers import HAVE_FFMPEG, wav_input

NEED = unittest.skipUnless(HAVE_FFMPEG, "ffmpeg required")

# name: (extension, ffmpeg codec arguments, format read_track reports, lossless, tags written)
FORMATS = {
    "flac16": (".flac", ["-c:a", "flac", "-sample_fmt", "s16"], "FLAC", True, True),
    "flac24": (".flac", ["-c:a", "flac", "-sample_fmt", "s32", "-ar", "96000"], "FLAC", True, True),
    "mp3": (".mp3", ["-c:a", "libmp3lame", "-b:a", "320k"], "MP3", False, True),
    "alac": (".m4a", ["-c:a", "alac", "-f", "ipod"], "ALAC", True, True),
    "aac": (".m4a", ["-c:a", "aac", "-b:a", "256k", "-f", "ipod"], "AAC", False, True),
    "ogg": (".ogg", ["-c:a", "libvorbis", "-q:a", "6"], "OGG", False, True),
    "opus": (".opus", ["-c:a", "libopus", "-b:a", "160k"], "OPUS", False, True),
    "wav": (".wav", ["-c:a", "pcm_s16le"], "WAV", True, False),
    "aiff": (".aiff", ["-c:a", "pcm_s16be", "-write_id3v2", "1"], "AIFF", True, False),
    "wv": (".wv", ["-c:a", "wavpack"], "WV", True, False),
}
READ_ONLY = {"wav", "aiff", "wv"}  # tags read (INFO, ID3 chunk, APEv2), never edited


def _encoders() -> set:
    """The encoders this ffmpeg has: some builds (macOS CI's) have no Vorbis or Opus encoder."""
    if not HAVE_FFMPEG:
        return set()
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return {line.split()[1] for line in out.splitlines() if len(line.split()) > 1 and line.startswith(" A")}


HAVE = _encoders()
# a format is tested where this ffmpeg can make it
FORMATS = {k: f for k, f in FORMATS.items() if f[1][1] in HAVE}
TAGGED = [k for k, f in FORMATS.items() if f[4]]
READABLE = TAGGED + [k for k in FORMATS if k in READ_ONLY]


def make(path: Path, codec: list, tags: dict = None, seconds: int = 4) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [x for k, v in (tags or {}).items() for x in ("-metadata", f"{k}={v}")]
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                *wav_input(Path(tmp) / "in.wav", seconds),
                "-ac",
                "2",
                *codec,
                *meta,
                str(path),
            ],
            check=True,
        )
    return path


def tags_for(name: str, n: int) -> dict:
    return {"artist": f"Artist {name}", "album": f"Album {name}", "title": f"Song {n}", "track": str(n), "date": "2001"}


@NEED
class EveryFormat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(cls.base / "config.json"),
                "LIBMN_CACHE": str(cls.base / "cache"),
                "LIBMN_DATA": str(cls.base / "data"),
            },
        )
        cls.env.start()
        # the source albums, each in its format, two songs; kept outside any music folder and copied per test
        cls.src = cls.base / "made"
        for name, (ext, codec, _fmt, _lossless, _tagged) in FORMATS.items():
            for n in (1, 2):
                make(cls.src / name / f"0{n} Song {n}{ext}", codec, tags_for(name, n) if name in READABLE else None)

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.tmp.cleanup()

    def library(self, layout=True) -> Path:
        """A fresh music folder: each format's album at Artist <name>/Album <name>, or loose in Downloads/<name>."""
        import shutil

        root = Path(tempfile.mkdtemp(dir=self.base)) / "Music"
        for name in FORMATS:
            dest = root / f"Artist {name}" / f"Album {name}" if layout else root / "Downloads" / name
            shutil.copytree(self.src / name, dest)
        return root

    def test_tags_and_format_are_read(self):
        for name, (ext, _codec, fmt, _lossless, _tagged) in FORMATS.items():
            with self.subTest(name):
                t = tagging.read_track(self.src / name / f"01 Song 1{ext}")
                self.assertFalse(t.get("error"), t.get("error"))
                self.assertEqual(t["format"], fmt)
                self.assertGreater(t["length"], 3)
                self.assertGreater(t["rate"], 0)
                if name in READABLE:
                    self.assertEqual(
                        (t["title"], t["artist"], t["album"], t["track"]),
                        ("Song 1", f"Artist {name}", f"Album {name}", 1),
                    )
        self.assertEqual(tagging.read_track(self.src / "flac24" / "01 Song 1.flac")["bits"], 24)

    def test_every_format_is_listed_in_albums(self):
        index = library_index.scan(self.library(), layout_only=True, use_cache=False)
        found = {a.folder: a for a in index.albums}
        self.assertEqual(set(found), {f"Artist {n}/Album {n}" for n in FORMATS})
        for name in READABLE:
            self.assertEqual(found[f"Artist {name}/Album {name}"].album, f"Album {name}", name)
        self.assertEqual(index.unsorted, [])

    def test_health_check_words_each_format(self):
        root = self.library()
        for name, (_ext, _codec, _fmt, lossless, _tagged) in FORMATS.items():
            with self.subTest(name):
                folder = root / f"Artist {name}" / f"Album {name}"
                h = health.read_album(root, folder, library_index.album_files(folder, root))
                words = " ".join(f.text for f in health.local_findings(h))
                self.assertNotIn("can't be read", words)
                self.assertEqual("Compressed" in words, not lossless, words)
                self.assertNotIn("low bitrate", words, "good-quality files are not called low bitrate")

    def test_edit_tags_writes_every_taggable_format(self):
        root = self.library()
        for name in TAGGED:
            with self.subTest(name):
                folder = root / f"Artist {name}" / f"Album {name}"
                meta, skipped = retag.read_album(folder)
                self.assertEqual(skipped, [])
                meta.genre = "Test Genre"
                meta.tracks[0].title = "Renamed Ünïcödé"
                out = retag.write(folder, meta)
                self.assertEqual(out["failures"], [])
                ext = FORMATS[name][0]
                t = tagging.read_track(folder / f"01 Song 1{ext}")
                self.assertEqual(
                    (t["title"], t["genre"], t["artist"]), ("Renamed Ünïcödé", "Test Genre", f"Artist {name}")
                )
                # the audio is untouched: it still decodes to the end
                r = subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", str(folder / f"01 Song 1{ext}"), "-f", "null", "-"],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.stderr.strip(), "")

    def test_untaggable_formats_say_so(self):
        root = self.library()
        for name in READ_ONLY & set(FORMATS):
            with self.subTest(name), self.assertRaises(retag.RetagError):
                retag.read_album(root / f"Artist {name}" / f"Album {name}")

    def test_organize_suggests_a_place_for_every_format(self):
        root = self.library(layout=False)
        pool = organize.pool(root)
        placed = {p: g["folder"] for s in pool["sources"] for g in s["suggest"] for p in g["paths"]}
        for name, (ext, *_rest) in FORMATS.items():
            with self.subTest(name):
                song = f"Downloads/{name}/01 Song 1{ext}"
                self.assertEqual(placed.get(song), f"Artist {name}/Album {name} (2001)")

    def test_broken_files_are_explained(self):
        d = self.base / "broken"
        d.mkdir(exist_ok=True)
        (d / "empty.flac").write_bytes(b"")
        (d / "cut.flac").write_bytes(b"fLaC\0\0\0\x22" + b"\1" * 30)
        make(d / "really an mp3.flac", ["-c:a", "libmp3lame", "-f", "mp3"])
        for name in ("empty.flac", "cut.flac"):
            with self.subTest(name):
                self.assertTrue(tagging.read_track(d / name).get("error"))
        mp3 = tagging.read_track(d / "really an mp3.flac")
        self.assertTrue(mp3.get("error") or mp3["format"] in ("MP3", "FLAC"))


class BetterRoot(unittest.TestCase):
    """A music folder chosen one too high: Apple Music's ~/Music, whose albums are in Media.localized/Music."""

    def test_the_folder_most_albums_are_in_is_offered(self):
        unsorted = [
            {"folder": f"Media.localized/Music/{a}/{b}", "files": 3}
            for a, b in (("Fleetwood Mac", "Rumours"), ("Kendrick Lamar", "DAMN."), ("Compilations", "Now 104"))
        ]
        self.assertEqual(library_index.better_root(unsorted, 0), {"folder": "Media.localized/Music", "albums": 3})

    def test_not_offered_when_the_folder_is_right_or_albums_are_all_over(self):
        self.assertIsNone(library_index.better_root([{"folder": "Electronic/IDM/Aphex Twin/Drukqs", "files": 3}], 0))
        self.assertIsNone(library_index.better_root([{"folder": "Downloads", "files": 3}], 12))
        many = [{"folder": f"Old/Rips/A{i}/B", "files": 1} for i in range(3)]
        self.assertIsNone(library_index.better_root(many, 10))

    def test_a_music_folder_beside_other_folders_is_offered(self):
        # audit 2026-12-03: lab/ chosen, its albums in lab/music and more songs in folders beside it (personas, state)
        unsorted = [{"folder": f"music/Artist {i}/Album", "files": 3} for i in range(25)]
        unsorted += [{"folder": f"personas/maya/music/A{i}/B", "files": 3} for i in range(32)]
        unsorted += [{"folder": f"personas/theo/state/cache/A{i}/B", "files": 3} for i in range(34)]
        unsorted += [{"folder": f"state/mess/x{i}", "files": 3} for i in range(60)]
        self.assertEqual(library_index.better_root(unsorted, 2), {"folder": "music", "albums": 25})
        # a drop folder is for Organize files, not a music folder
        drops = [{"folder": f"Incoming/A{i}/B", "files": 3} for i in range(5)]
        self.assertIsNone(library_index.better_root(drops, 0))

    def test_app_packages_are_never_read(self):
        self.assertTrue(library_index.skip_dir("Music Library.musiclibrary"))
        self.assertTrue(library_index.skip_dir("Automatically Add to Music.localized"))
        self.assertFalse(library_index.skip_dir("Media.localized"))


class FolderNames(unittest.TestCase):
    """Organize's guesses from folder names: the folder above the album is its artist, never a placeholder or a
    folder music collects in."""

    def test_guesses(self):
        g = organize._from_folder
        self.assertEqual(g("Electronic/IDM/Aphex Twin/Drukqs (2001)", []), ("Aphex Twin", "Drukqs"))
        self.assertEqual(g("Media.localized/Music/Unknown Artist/Unknown Album", []), ("", ""))
        self.assertEqual(g("Downloads/Some Album", []), ("", ""))
        self.assertEqual(g("Radiohead - In Rainbows (2007) [FLAC]", [])[0], "Radiohead")
        self.assertEqual(g("Downloads/Untrue", [{"artist": "Burial"}]), ("Burial", "Untrue"))


if __name__ == "__main__":
    unittest.main()


@NEED
class SortingAMessyFolder(unittest.TestCase):
    """What a download hoarder's folder needs from Sort automatically: one copy of each album, its disc folders' covers
    with it, and only real artists in the library shown beside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"LIBMN_DATA": str(base / "data"), "LIBMN_CACHE": str(base / "cache")})
        self.env.start()
        self.root = base / "Music"
        tags = lambda n, t: {"artist": "Radiohead", "album": "In Rainbows", "title": t, "track": str(n), "date": "2007"}
        for n, t in ((1, "15 Step"), (2, "Nude")):
            make(self.root / "Radiohead - In Rainbows [FLAC]" / f"0{n} {t}.flac", FORMATS["flac16"][1], tags(n, t))
            make(self.root / "Radiohead - In Rainbows [MP3]" / f"0{n} {t}.mp3", FORMATS["mp3"][1], tags(n, t))
        for d in (1, 2):
            make(
                self.root / "BoC - Geogaddi" / f"CD{d}" / "01 Song.flac",
                FORMATS["flac16"][1],
                {"artist": "Boards of Canada", "album": "Geogaddi", "title": f"Song {d}", "disc": str(d)},
            )
        (self.root / "BoC - Geogaddi" / "CD1" / "folder.jpg").write_bytes(b"\xff\xd8\xff")
        make(self.root / "Electronic" / "IDM" / "Aphex Twin" / "Drukqs" / "01 Jynweythek.flac", FORMATS["flac16"][1])
        make(
            self.root / "Björk" / "Homogenic" / "01 Hunter.flac",
            FORMATS["flac16"][1],
            {"artist": "Björk", "album": "Homogenic", "title": "Hunter"},
        )

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_the_better_copy_is_suggested_and_the_other_left(self):
        pool = organize.pool(self.root)
        by = {s["folder"]: s for s in pool["sources"]}
        self.assertEqual(
            [g["folder"] for g in by["Radiohead - In Rainbows [FLAC]"]["suggest"]], ["Radiohead/In Rainbows (2007)"]
        )
        self.assertEqual(by["Radiohead - In Rainbows [MP3]"]["suggest"], [])
        self.assertEqual(by["Radiohead - In Rainbows [MP3]"]["doubles"][0]["of"], "Radiohead - In Rainbows [FLAC]")

    def test_an_album_already_in_the_library_is_not_suggested_again(self):
        make(
            self.root / "Downloads" / "Hunter.mp3",
            FORMATS["mp3"][1],
            {"artist": "Björk", "album": "Homogenic", "title": "Hunter"},
        )
        by = {s["folder"]: s for s in organize.pool(self.root)["sources"]}
        self.assertEqual(by["Downloads"]["suggest"], [])
        self.assertEqual(by["Downloads"]["doubles"][0]["folder"], "Björk/Homogenic")

    def test_only_real_artists_are_shown_as_the_library(self):
        self.assertEqual([a["name"] for a in organize.layout(self.root)], ["Björk"])

    def test_a_disc_folders_cover_goes_with_its_songs(self):
        src = next(s for s in organize.pool(self.root)["sources"] if s["folder"] == "BoC - Geogaddi")
        g = src["suggest"][0]
        p = organize.plan(self.root, [{"paths": g["paths"], "folder": g["folder"]}])
        carried = {m["from"]: m["to"] for m in p["moves"] if m["with"]}
        self.assertEqual(carried, {"BoC - Geogaddi/CD1/folder.jpg": f"{g['folder']}/CD1/folder.jpg"})
        self.assertEqual(p["left"], [])


class CannotSort(unittest.TestCase):
    def test_archives_downloads_and_unplayable_formats_are_named(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in (
                "Downloads/Burial - Untrue.zip",
                "Downloads/Album.flac.part",
                "phone/song.wma",
                "x/._song.wma",
                "Music Library.musiclibrary/a.zip",
                "Old/song.m4p",
            ):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(b"\0")
            got = {x["path"]: x["reason"] for x in organize.cannot_sort(root)}
            self.assertEqual(
                set(got),
                {"Downloads/Burial - Untrue.zip", "Downloads/Album.flac.part", "phone/song.wma", "Old/song.m4p", "x"},
            )  # x holds only a Mac "._" copy: empty
            self.assertEqual(got["x"], "empty folder")
            self.assertIn("zip", got["Downloads/Burial - Untrue.zip"])


class EmptyFolders(unittest.TestCase):
    def test_empty_branches_are_listed_once_at_their_top(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for sub in ("A/Gone", "New folder", "B/Box/CD1", "C/Thumbs", "D/Album"):
                (root / sub).mkdir(parents=True)
            (root / "C/Thumbs/Thumbs.db").write_bytes(b"x")
            (root / "D/Album/01.flac").write_bytes(b"x")
            self.assertEqual(organize.empty_folders(root), ["A", "B", "C", "New folder"])
            self.assertIn({"path": "New folder", "reason": "empty folder"}, organize.cannot_sort(root))


class LookAlikeTags(unittest.TestCase):
    def test_a_trailing_space_is_named_not_shown_as_two_equal_names(self):
        tracks = [
            {"path": f"/x/0{n}.flac", "title": "t", "album": a, "track": n, "artist": "A"}
            for n, a in ((1, "Spirit of Eden"), (2, "Spirit of Eden "))
        ]
        issues = tagging.check_tags(Path("/x"), tracks, others=False)
        self.assertTrue(any("spaces or capitals in" in i for i in issues), issues)

    def test_one_artists_album_tagged_various_artists_is_named(self):
        tracks = [
            {
                "path": f"/x/0{n}.flac",
                "title": "t",
                "album": "Wish You Were Here",
                "track": n,
                "artist": "Pink Floyd",
                "albumartist": "Various Artists",
            }
            for n in (1, 2, 3)
        ]
        issues = tagging.check_tags(Path("/x"), tracks, others=False)
        self.assertIn("album artist is Various Artists, but every song is by Pink Floyd", issues)
        mixed = [dict(t, artist=a) for t, a in zip(tracks, ("A", "B", "C"))]  # a real compilation: nothing
        self.assertFalse([i for i in tagging.check_tags(Path("/x"), mixed, others=False) if "Various" in i])


@NEED
class HiResThatIsnt(unittest.TestCase):
    """A 24/96 download made from a CD is called so; a real one isn't."""

    def test_upsampled_and_real_hires(self):
        from libmn.gui import audio

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LIBMN_CACHE": d, "LIBMN_DATA": d}):
            fake, real = Path(d) / "fake.flac", Path(d) / "real.flac"
            for path, rate, resample in ((fake, 44100, ["-ar", "96000"]), (real, 96000, [])):
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-y",
                        *wav_input(Path(d) / "in.wav", 20, rate, kind="pink", bits=24),
                        *resample,
                        "-ac",
                        "2",
                        "-c:a",
                        "flac",
                        "-sample_fmt",
                        "s32",
                        str(path),
                    ],
                    check=True,
                )
            self.assertEqual(audio.analyze(fake)["verdict"], "UPSAMPLED")
            self.assertIn("CD-rate", audio.analyze(fake)["detail"])
            self.assertEqual(audio.analyze(real)["verdict"], "PASS")


@NEED
class SendToPhone(unittest.TestCase):
    """Send to phone: every format arrives as one the phone plays. Ogg and Opus (an iPhone has no decoder for them)
    go as AAC 256 even at Original; what the phone plays goes as chosen."""

    def test_every_format_arrives_playable(self):
        from libmn import phone

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(d) / "cache")}):
            root = Path(d) / "Music"
            for name, (ext, codec, *_r) in FORMATS.items():
                make(root / "A" / name / f"01 Song{ext}", codec, {"title": "Song", "album": name, "artist": "A"})
            for name in FORMATS:
                with self.subTest(name):
                    album = phone.plan_album(root, f"A/{name}", "original")
                    song = next(f for f in album.files if f.path.startswith("01 Song"))
                    if name == "wv":  # the phone has no WavPack decoder: it goes as FLAC
                        self.assertEqual(song.path, "01 Song.flac")
                    elif name in ("ogg", "opus"):
                        self.assertEqual((song.path, song.action, song.kbps), ("01 Song.m4a", "aac", 256))
                        made = phone.make(album).files[0]
                        r = subprocess.run(
                            [
                                "ffprobe",
                                "-v",
                                "error",
                                "-show_entries",
                                "stream=codec_name",
                                "-of",
                                "csv=p=0",
                                made.made,
                            ],
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(r.stdout.strip().splitlines()[0], "aac")
                    else:
                        self.assertEqual(song.action, "copy")
