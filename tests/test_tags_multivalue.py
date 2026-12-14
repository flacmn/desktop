"""Multi-value tags and the fields added to Edit tags.

P0: a second GENRE or ARTIST (Vorbis comments given twice, ID3 null-separated, MP4 data atoms) was dropped whenever any
other tag of the file changed. Each format's file is given two of each by mutagen (a test-only dependency), changed by
libmn, and read back by mutagen. P1: several genres typed as "Jazz; Soul", Original date, Compilation, Comment and
Composer, written the way each format's tools read them, through the review and the tag undo."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from libmn import musicbrainz, rawtags, retag, tidy
from libmn.tagging import AlbumMeta, TrackMeta, read_track
from tests.test_retag_undo import FFMPEG, encoded

try:
    import mutagen
    from mutagen import id3 as mid3
    from mutagen.mp4 import MP4

    HAVE_MUTAGEN = True
except ImportError:
    HAVE_MUTAGEN = False


def _has(encoder: str) -> bool:
    if not FFMPEG:
        return False
    out = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return f" {encoder} " in out


FORMATS = {
    ".flac": ["-c:a", "flac"],
    ".mp3": ["-c:a", "libmp3lame", "-b:a", "128k"] if _has("libmp3lame") else None,
    ".m4a": ["-c:a", "aac", "-b:a", "128k"],
    ".ogg": ["-c:a", "libvorbis"] if _has("libvorbis") else None,
    ".opus": ["-c:a", "libopus"] if _has("libopus") else None,
}
NEED = unittest.skipUnless(FFMPEG and HAVE_MUTAGEN, "needs ffmpeg and mutagen")


def give(path: Path, genres: list, artists: list) -> None:
    """Two genres and two artists in the file, as other taggers write them (mutagen)."""
    ext = path.suffix.lower()
    if ext == ".mp3":
        tags = mid3.ID3(path)
        tags.setall("TCON", [mid3.TCON(encoding=3, text=genres)])
        tags.setall("TPE1", [mid3.TPE1(encoding=3, text=artists)])
        tags.save(path, v2_version=4)
    elif ext == ".m4a":
        f = MP4(path)
        f["\xa9gen"], f["\xa9ART"] = genres, artists
        f.save()
    else:
        f = mutagen.File(path)
        f["GENRE"], f["ARTIST"] = genres, artists
        f.save()


def look(path: Path) -> dict:
    """{field: [values]} as mutagen reads the file."""
    ext = path.suffix.lower()
    if ext == ".mp3":
        t = mid3.ID3(path)
        text = lambda k: list(t[k].text) if k in t else []
        comms = [list(f.text) for f in t.getall("COMM") if f.desc == ""]
        return {
            "genre": text("TCON"),
            "artist": text("TPE1"),
            "title": text("TIT2"),
            "composer": text("TCOM"),
            "originaldate": [str(x) for x in text("TDOR")],
            "compilation": text("TCMP"),
            "comment": comms[0] if comms else [],
        }
    if ext == ".m4a":
        t = MP4(path).tags or {}
        free = lambda n: [bytes(v).decode() for v in t.get("----:com.apple.iTunes:" + n, [])]
        return {
            "genre": list(t.get("\xa9gen", [])),
            "artist": list(t.get("\xa9ART", [])),
            "title": list(t.get("\xa9nam", [])),
            "composer": list(t.get("\xa9wrt", [])),
            "originaldate": free("ORIGINALDATE"),
            "comment": list(t.get("\xa9cmt", [])),
            "compilation": ["1"] if t.get("cpil") else [],
        }
    f = mutagen.File(path)
    get = lambda k: list(f.get(k, []))
    return {
        "genre": get("genre"),
        "artist": get("artist"),
        "title": get("title"),
        "composer": get("composer"),
        "originaldate": get("originaldate"),
        "compilation": get("compilation"),
        "comment": get("comment"),
    }


class _Album(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="multivalue-"))
        self.base = self.root / "undo"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def album(self, ext: str, n: int = 2) -> Path:
        folder = self.root / "Art" / f"Album {ext[1:]}"
        for i in range(1, n + 1):
            p = folder / f"0{i} s{ext}"
            encoded(
                p,
                FORMATS[ext],
                {"title": f"s{i}", "album": "Album", "album_artist": "Ann", "track": str(i), "date": "2001"},
            )
            give(p, ["Jazz", "Soul"], ["Ann", "Bob"])
        return folder

    def save(self, folder: Path, edit) -> dict:
        """As the app saves (service.library_tags_save): snapshot, write, keep for undo."""
        old, _ = retag.read_album(folder)
        new = retag.meta_from_dict(old.to_dict())
        edit(new)
        before = {t.source: retag.snapshot(folder / t.source) for t in new.tracks}
        result = retag.write(folder, new)
        retag.keep_for_undo(folder, before, result, self.base, "test")
        return result


@NEED
class MultiValueKept(_Album):
    def check_format(self, ext):
        if FORMATS[ext] is None:
            self.skipTest(f"ffmpeg can't make {ext}")
        folder = self.album(ext)
        self.assertEqual(read_track(folder / f"01 s{ext}")["genre"], "Jazz; Soul")

        def edit(m):
            m.tracks[0].title = "Changed"

        result = self.save(folder, edit)
        self.assertEqual(result["failures"], [])
        self.assertIn(f"01 s{ext}", result["written"])  # (the other gains its TRACKTOTAL, a side change)
        after = look(folder / f"01 s{ext}")
        self.assertEqual(after["title"], ["Changed"])
        self.assertEqual(after["genre"], ["Jazz", "Soul"], f"{ext}: a second GENRE was dropped")
        self.assertEqual(after["artist"], ["Ann", "Bob"], f"{ext}: a second ARTIST was dropped")
        # an album-wide change (the date) rewrites every file: still both values
        self.save(folder, lambda m: setattr(m, "date", "2002"))
        for p in sorted(folder.glob(f"*{ext}")):
            self.assertEqual(look(p)["genre"], ["Jazz", "Soul"], p.name)
            self.assertEqual(look(p)["artist"], ["Ann", "Bob"], p.name)
        # a save that changes nothing touches no file
        self.assertEqual(retag.write(folder, retag.read_album(folder)[0])["written"], [])

    def test_flac(self):
        self.check_format(".flac")

    def test_mp3(self):
        self.check_format(".mp3")

    def test_m4a(self):
        self.check_format(".m4a")

    def test_ogg(self):
        self.check_format(".ogg")

    def test_opus(self):
        self.check_format(".opus")


@NEED
class NewFields(_Album):
    def check_format(self, ext):
        if FORMATS[ext] is None:
            self.skipTest(f"ffmpeg can't make {ext}")
        folder = self.album(ext)
        start = {p.name: look(p) for p in folder.glob(f"*{ext}")}

        def edit(m):
            m.genre = "Jazz; Funk ; Soul"
            m.originaldate = "1971-05-21"
            m.compilation = "1"
            m.comment = "Remastered"
            m.tracks[0].composer = "Marvin Gaye; Renaldo Benson"

        old, _ = retag.read_album(folder)
        new = retag.meta_from_dict(old.to_dict())
        edit(new)
        fields = {d["field"] for d in retag.preview(old, new)}
        self.assertLessEqual(
            {"genre", "originaldate", "compilation", "comment", "composer"}, fields, "all in the review"
        )
        self.save(folder, edit)
        one = look(folder / f"01 s{ext}")
        self.assertEqual(one["genre"], ["Jazz", "Funk", "Soul"])
        self.assertEqual(one["originaldate"], ["1971-05-21"])
        self.assertEqual(one["compilation"], ["1"])
        self.assertEqual(one["comment"], ["Remastered"])
        self.assertEqual(one["composer"], ["Marvin Gaye", "Renaldo Benson"])
        self.assertEqual(one["artist"], ["Ann", "Bob"])
        self.assertEqual(look(folder / f"02 s{ext}")["composer"], [])
        meta, _ = retag.read_album(folder)
        self.assertEqual(
            (meta.genre, meta.originaldate, meta.compilation, meta.comment, meta.tracks[0].composer),
            ("Jazz; Funk; Soul", "1971-05-21", "1", "Remastered", "Marvin Gaye; Renaldo Benson"),
        )
        # Undo puts every file back as it was
        retag.undo(folder, self.base)
        self.assertEqual({p.name: look(p) for p in folder.glob(f"*{ext}")}, start)
        # the tick off: no compilation flag
        self.save(folder, lambda m: setattr(m, "compilation", "1"))
        self.save(folder, lambda m: setattr(m, "compilation", ""))
        self.assertEqual(look(folder / f"01 s{ext}")["compilation"], [])

    def test_flac(self):
        self.check_format(".flac")

    def test_mp3(self):
        self.check_format(".mp3")

    def test_m4a(self):
        self.check_format(".m4a")

    def test_ogg(self):
        self.check_format(".ogg")

    def test_opus(self):
        self.check_format(".opus")

    def test_comments_that_differ_by_song_stay_unless_changed(self):
        folder = self.album(".flac", 3)
        for i, c in ((1, "rip one"), (2, "rip two"), (3, "rip two")):
            f = mutagen.File(folder / f"0{i} s.flac")
            f["COMMENT"] = c
            f.save()
        self.save(folder, lambda m: setattr(m, "album", "Album!"))
        self.assertEqual(
            [look(folder / f"0{i} s.flac")["comment"] for i in (1, 2, 3)], [["rip one"], ["rip two"], ["rip two"]]
        )
        self.save(folder, lambda m: setattr(m, "comment", "same"))
        self.assertEqual({look(p)["comment"][0] for p in folder.glob("*.flac")}, {"same"})

    def test_compilation_zero_is_left_as_it_is(self):
        folder = self.album(".flac")
        f = mutagen.File(folder / "01 s.flac")
        f["COMPILATION"] = "0"
        f.save()
        self.assertEqual(retag.read_album(folder)[0].compilation, "")
        self.save(folder, lambda m: setattr(m, "album", "Other"))
        self.assertEqual(look(folder / "01 s.flac")["compilation"], ["0"])


class FromMusicBrainz(unittest.TestCase):
    def test_original_date_from_the_release_group_never_the_genre(self):
        meta = AlbumMeta(albumartist="A", album="B", genre="Mine", tracks=[TrackMeta(source="1.flac", title="x")])
        release = {
            "id": "r",
            "title": "B",
            "date": "2011-03-01",
            "artist-credit": [{"name": "A"}],
            "release-group": {
                "id": "rg",
                "title": "B",
                "first-release-date": "1971-05-21",
                "genres": [{"name": "soul"}],
            },
            "genres": [{"name": "soul"}],
            "media": [{"tracks": [{"title": "x", "length": 1000}]}],
        }
        new, _ = retag.from_release(meta, release)
        self.assertEqual(new.originaldate, "1971-05-21")
        self.assertEqual(new.genre, "Mine")
        new, _ = musicbrainz.apply_release(meta, {**release, "release-group": {"id": "rg"}})
        self.assertEqual(new.originaldate, "")


@NEED
class OtherWritePaths(_Album):
    def test_rawtags_keeps_an_m4a_items_values_apart(self):
        folder = self.album(".m4a", 1)
        p = folder / "01 s.m4a"
        rawtags.write(p, {"GENRE": ["Jazz", "Soul", "Funk"]})
        self.assertEqual(look(p)["genre"], ["Jazz", "Soul", "Funk"])
        rawtags.write(p, {"TITLESORT": "x"})
        self.assertEqual(look(p)["genre"], ["Jazz", "Soul", "Funk"])
        self.assertEqual(look(p)["artist"], ["Ann", "Bob"])

    def test_rawtags_comment_leaves_itunes_own_comm_frames(self):
        if FORMATS[".mp3"] is None:
            self.skipTest("no lame")
        folder = self.album(".mp3", 1)
        p = folder / "01 s.mp3"
        t = mid3.ID3(p)
        t.add(mid3.COMM(encoding=3, lang="eng", desc="iTunNORM", text=" 0000 0001"))
        t.save(p, v2_version=4)
        rawtags.write(p, {"COMMENT": "hello"})
        t = mid3.ID3(p)
        self.assertEqual(
            sorted((f.desc, f.text[0]) for f in t.getall("COMM")), [("", "hello"), ("iTunNORM", " 0000 0001")]
        )
        self.assertEqual(rawtags.read(p)["COMMENT"], ["hello"])

    def test_tidy_feat_keeps_a_second_artist(self):
        folder = self.album(".flac", 1)
        p = folder / "01 s.flac"
        f = mutagen.File(p)
        f["TITLE"] = "Song (feat. Cat)"
        f.save()
        lib = tidy.read_library(self.root, None)
        changes = [
            c for c in tidy.scan(self.root, library=lib)["changes"] if c["rule"] == "feat" and c["key"] == "ARTIST"
        ]
        self.assertEqual(changes[0]["new"], ["Ann feat. Cat", "Bob"])
        out = tidy.apply(self.root, changes)
        self.assertEqual(out["problems"], [])
        self.assertEqual(look(p)["artist"], ["Ann feat. Cat", "Bob"])
        self.assertEqual(look(p)["genre"], ["Jazz", "Soul"])


if __name__ == "__main__":
    unittest.main()
