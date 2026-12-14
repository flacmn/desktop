"""Tag saves you can see and undo: every save keeps what the files said before and
can be put back, names included; Health check's "use this match" only previews; "Only fill what's empty" never
changes a filled field; "Keep mine" leaves a field as the files have it; a release can be typed in as its link."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import retag
from libmn.tagging import read_track
from tests.test_health import FakeMB, flac_bytes, jpeg, mb_release, mp3_bytes, write_track


def _fixture_ffmpeg():
    """An ffmpeg that can make the test's files: the system's, not the app's minimal one in packaging/bin (which the
    app puts first on PATH, and which has no AAC or Vorbis encoder once a Mac build has fetched it)."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        f = Path(d) / "ffmpeg"
        if f.is_file() and os.access(f, os.X_OK) and "packaging" not in f.parts:
            return str(f)
    return shutil.which("ffmpeg")


FFMPEG = _fixture_ffmpeg()
KEYS = (
    "title",
    "artist",
    "albumartist",
    "album",
    "track",
    "tracktotal",
    "disc",
    "date",
    "genre",
    "label",
    "mb_release_id",
    "mb_releasegroup_id",
)


def encoded(path: Path, args: list, tags: dict) -> None:
    """A short real file from ffmpeg (M4A and Ogg have no byte builder in the tests)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = [x for k, v in tags.items() for x in ("-metadata", f"{k}={v}")]
    subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", *args, *meta, str(path)],
        check=True,
        capture_output=True,
    )


def state(folder: Path) -> dict:
    """Every file's name and the tags flacmn reads, to compare before a save and after its undo."""
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.suffix.lower() in retag.EDITABLE:
            t = read_track(p)
            out[p.relative_to(folder).as_posix()] = {k: t.get(k) for k in KEYS}
    return out


def files_bytes(folder: Path) -> dict:
    """Every FLAC and MP3 file's bytes, by name."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.suffix.lower() in (".flac", ".mp3")
    }


class Undo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Music"
        self.base = Path(self.tmp.name) / "data" / "tag-undo"

    def tearDown(self):
        self.tmp.cleanup()

    def flac_album(self):
        folder = self.root / "Test Artist" / "Test Albm"
        for n, title in ((1, "One"), (2, "Too"), (3, "Three")):
            write_track(
                folder / f"{n:02d} {title}.flac",
                flac_bytes(),
                title,
                n,
                album="Test Albm",
                total=4,
                art=jpeg(300),
                tags={"REPLAYGAIN_TRACK_GAIN": "-6.5 dB", "LABEL": "Blue Note", "ARTISTS": "A"},
            )
        # a tag with two values: undo gives back both, in order
        from libmn.tagfile import FlacFile

        f = FlacFile(folder / "01 One.flac")
        f["GENRE"] = ["Jazz", "Bop"]
        f.save()
        return folder

    def save(self, folder, edit, rename=False):
        meta, _ = retag.read_album(folder)
        before = {t.source: retag.snapshot(folder / t.source) for t in meta.tracks}
        heads = {t.source: retag.head(folder / t.source) for t in meta.tracks}
        edit(meta)
        result = retag.write(folder, meta, rename=rename)
        return result, retag.keep_for_undo(folder, before, result, self.base, "test", heads)

    def roundtrip(self, folder, rename=False):
        start = state(folder)
        raw = files_bytes(folder)

        def edit(m):
            m.album, m.date, m.genre, m.label = "Changed Album", "1999", "Rock", "Other"
            m.mb_releasegroup_id = "rg-new"
            m.tracks[0].title = "Changed Title"
            m.tracks[0].artist = "Guest"

        result, uid = self.save(folder, edit, rename)
        self.assertTrue(uid)
        self.assertNotEqual(state(folder), start)
        out = retag.undo(folder, self.base)
        self.assertEqual(out["failures"], [])
        self.assertEqual(state(folder), start, "the tags and names are back as they were")
        self.assertEqual(files_bytes(folder), raw, "FLAC and MP3 files are byte for byte what they were (F7)")
        self.assertIsNone(retag.last_undo(folder, self.base))
        self.assertEqual([p for p in self.base.rglob("*.heads")], [], "the kept bytes go with the record")
        return result

    def test_flac_save_then_undo(self):
        folder = self.flac_album()
        self.roundtrip(folder)
        from libmn.tagfile import FlacFile

        f = FlacFile(folder / "01 One.flac")
        self.assertEqual(f.tags["GENRE"], ["Jazz", "Bop"])
        self.assertEqual(f.tags["REPLAYGAIN_TRACK_GAIN"], ["-6.5 dB"], "other tags were never touched")
        self.assertEqual(len(f.pictures), 1)

    def test_tags_outside_latin_1_save_and_undo(self):
        # the undo record is UTF-8 on every system: Windows' default (cp1252) can't hold these
        # (the record keeps the values from before a save, so the second save's record holds them)
        folder = self.flac_album()

        def edit(m):
            m.album = "坂本龍一 · Кино"
            m.tracks[0].title = "ありがとう"

        self.save(folder, edit)
        start = state(folder)

        def edit_again(m):
            m.album = "Plain"

        _, uid = self.save(folder, edit_again)
        self.assertTrue(uid)
        self.assertEqual(retag.last_undo(folder, self.base)["id"], uid)
        self.assertEqual(retag.undo(folder, self.base)["failures"], [])
        self.assertEqual(state(folder), start)

    def test_renames_are_undone_too(self):
        folder = self.flac_album()
        result = self.roundtrip(folder, rename=True)
        self.assertTrue(result["renamed"], "the save renamed a file")
        self.assertTrue((folder / "01 One.flac").is_file())

    def test_mp3_save_then_undo(self):
        folder = self.root / "B" / "Mp3"
        write_track(folder / "01 a.mp3", mp3_bytes(), "a", 1, artist="B", album="Mp3")
        write_track(folder / "02 b.mp3", mp3_bytes(), "b", 2, artist="B", album="Mp3")
        self.roundtrip(folder)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_m4a_save_then_undo(self):
        folder = self.root / "C" / "M4a"
        for n in (1, 2):
            encoded(
                folder / f"0{n} s.m4a",
                ["-c:a", "aac", "-b:a", "128k"],
                {"title": f"s{n}", "artist": "C", "album": "M4a", "track": f"{n}/2", "date": "2001", "genre": "Pop"},
            )
        self.roundtrip(folder)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_ogg_save_then_undo(self):
        folder = self.root / "D" / "Ogg"
        for n in (1, 2):
            encoded(
                folder / f"0{n} s.ogg",
                ["-c:a", "libvorbis"] if self._has("libvorbis") else ["-c:a", "vorbis", "-strict", "-2", "-ac", "2"],
                {"title": f"s{n}", "artist": "D", "album": "Ogg", "tracknumber": str(n), "date": "2001"},
            )
        self.roundtrip(folder)

    @staticmethod
    def _has(encoder):
        out = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
        return f" {encoder} " in out

    def test_undo_goes_back_one_save_at_a_time(self):
        folder = self.flac_album()
        start = state(folder)
        self.save(folder, lambda m: setattr(m, "album", "First"))
        middle = state(folder)
        self.save(folder, lambda m: setattr(m, "album", "Second"))
        retag.undo(folder, self.base)
        self.assertEqual(state(folder), middle)
        retag.undo(folder, self.base)
        self.assertEqual(state(folder), start)
        with self.assertRaises(retag.RetagError):
            retag.undo(folder, self.base)

    def test_a_save_that_changes_nothing_leaves_nothing_to_undo(self):
        folder = self.flac_album()
        retag.write(folder, retag.read_album(folder)[0])  # into its written form first
        _, uid = self.save(folder, lambda m: None)
        self.assertEqual(uid, "")

    def test_an_old_name_taken_since_is_never_overwritten(self):
        folder = self.flac_album()

        def edit(m):
            m.tracks[1].title = "Two"

        result, _ = self.save(folder, edit, rename=True)
        self.assertEqual(result["renamed"], [["02 Too.flac", "02 Two.flac"]])
        (folder / "02 Too.flac").write_bytes(b"someone else's file")
        out = retag.undo(folder, self.base)
        self.assertEqual(len(out["failures"]), 1)
        self.assertEqual((folder / "02 Too.flac").read_bytes(), b"someone else's file")
        self.assertTrue((folder / "02 Two.flac").is_file())

    def test_bytes_are_given_back_one_save_at_a_time(self):
        folder = self.flac_album()
        start = files_bytes(folder)
        self.save(folder, lambda m: setattr(m, "album", "First"))
        middle = files_bytes(folder)
        self.save(folder, lambda m: setattr(m, "genre", "A much longer genre than the padding had room for " * 40))
        retag.undo(folder, self.base)
        self.assertEqual(files_bytes(folder), middle)
        retag.undo(folder, self.base)
        self.assertEqual(files_bytes(folder), start)

    def test_audio_changed_since_the_save_gets_its_tags_back_not_the_old_bytes(self):
        """Old metadata is never put before audio that isn't the audio it came with: the tags are written back."""
        folder = self.flac_album()
        start = state(folder)
        self.save(folder, lambda m: setattr(m, "album", "Changed"))
        from libmn.tagfile import FlacFile

        p = folder / "02 Too.flac"
        data, end = p.read_bytes(), FlacFile(p).audio_offset
        p.write_bytes(data[:end] + b"\xff\xf8" + data[end:])  # the audio is not what it was at the save
        audio = p.read_bytes()[end:]
        out = retag.undo(folder, self.base)
        self.assertEqual(out["failures"], [])
        self.assertEqual(state(folder), start)
        self.assertEqual(p.read_bytes()[FlacFile(p).audio_offset :], audio, "its audio left as it is now")

    def test_only_the_last_twenty_albums_are_kept(self):
        for i in range(retag.UNDO_KEEP + 3):
            folder = self.root / "Many" / f"Album {i}"
            write_track(folder / "01 a.flac", flac_bytes(0.2), "a", 1, album=f"Album {i}")
            self.save(folder, lambda m: setattr(m, "album", "x"))
            time.sleep(0.01)
        self.assertEqual(len([p for p in self.base.iterdir() if p.is_dir()]), retag.UNDO_KEEP)
        self.assertIsNotNone(retag.last_undo(self.root / "Many" / f"Album {retag.UNDO_KEEP + 2}", self.base))
        self.assertIsNone(retag.last_undo(self.root / "Many" / "Album 0", self.base))


class Choices(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "Music" / "Test Artist" / "Test Album"
        for n, title in ((1, "One"), (2, ""), (3, "Three")):
            write_track(
                self.folder / f"{n:02d}.flac",
                flac_bytes(0.5),
                title,
                n,
                album="Test Album",
                tags={"DATE": "", "GENRE": "Mine"},
            )

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_fill_whats_empty_never_changes_a_filled_field(self):
        old, _ = retag.read_album(self.folder)
        rel = mb_release("r1", ["Uno", "Dos", "Tres"], title="Another Title", artist="Someone")
        rel["release-group"]["first-release-date"] = "1970"
        new, _ = retag.from_release(old, rel)
        kept = retag.only_empty(old, new)
        for d in retag.preview(old, kept):
            self.assertIn(d["old"], ("", None, 0), f"{d['field']} was filled and changed: {d}")
        self.assertEqual(kept.album, "Test Album")
        self.assertEqual(kept.genre, "Mine")
        self.assertEqual([t.title for t in sorted(kept.tracks, key=lambda t: t.track)], ["One", "Dos", "Three"])
        self.assertEqual(kept.mb_releasegroup_id, "rg-r1", "the IDs come in where there were none")

    def test_keep_mine_leaves_those_fields(self):
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        new.album, new.genre = "New Album", "New Genre"
        new.tracks[0].title = "Uno"
        new.tracks[2].title = "Tres"
        kept = retag.keep_fields(old, new, ["genre", f"{new.tracks[0].source}|title"])
        self.assertEqual((kept.album, kept.genre), ("New Album", "Mine"))
        self.assertEqual((kept.tracks[0].title, kept.tracks[2].title), ("One", "Tres"))

    def test_a_new_album_artist_shows_every_tracks_artist_and_can_be_kept(self):
        # a tester, 2026-11-30: a match with another album artist rewrote every track's ARTIST, not shown in the review
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        new.albumartist = "Someone Else"
        rows = {d["field"]: d for d in retag.preview(old, new)}
        self.assertIn(retag.TRACK_ARTISTS, rows)
        self.assertEqual(
            (rows[retag.TRACK_ARTISTS]["old"], rows[retag.TRACK_ARTISTS]["new"]), ("Test Artist", "Someone Else")
        )
        kept = retag.keep_fields(old, new, [retag.TRACK_ARTISTS])
        self.assertNotIn(retag.TRACK_ARTISTS, {d["field"] for d in retag.preview(old, kept)})
        retag.write(self.folder, kept)
        for p in self.folder.glob("*.flac"):
            t = read_track(p)
            self.assertEqual((t["artist"], t["albumartist"]), ("Test Artist", "Someone Else"))

    def test_no_artist_row_when_track_artists_stay(self):
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        new.genre = "Other"
        self.assertNotIn(retag.TRACK_ARTISTS, {d["field"] for d in retag.preview(old, new)})

    def test_every_tag_a_save_changes_is_in_the_review(self):
        # a tester, 2026-11-30: track 7's own album title and every TRACKTOTAL changed under "Only these tags change"
        write_track(
            self.folder / "03.flac",
            flac_bytes(0.5),
            "Three",
            3,
            album="Test Album (Deluxe Edition)",
            tags={"DATE": "", "GENRE": "Mine"},
        )
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        new.genre = "Other"
        rows = retag.preview(old, new)
        rows += retag.unlisted(self.folder, old, new, rows)
        said = {d["field"] for d in rows}
        before = {p.name: retag._current(p) for p in self.folder.glob("*.flac")}
        retag.write(self.folder, new)
        album_rows = {d["field"] for d in rows if d["scope"] == "album"}
        for p in self.folder.glob("*.flac"):
            after = retag._current(p)
            for key in set(before[p.name]) | set(after):
                if (before[p.name].get(key) or "") == (
                    after.get(key) or ""
                ):  # an empty tag dropped changes nothing seen
                    continue
                f = retag._ALBUM_KEYS.get(key)
                covered = f"files:{key}" in said or (
                    f in album_rows and retag._said(key, before[p.name].get(key)) == (getattr(old, f) or "")
                )
                self.assertTrue(
                    covered, f"{p.name}: {key} {before[p.name].get(key)!r} -> {after.get(key)!r} not in the review"
                )
        self.assertIn("files:ALBUM", said)
        album_row = next(d for d in rows if d["field"] == "files:ALBUM")
        self.assertEqual(
            (album_row["old"], album_row["new"], album_row["files"]), ("Test Album (Deluxe Edition)", "Test Album", 1)
        )

    def test_a_side_change_can_be_left_as_it_is(self):
        # audit 2026-12-03: setting Genre alone also wrote a song's own album title, with no way to say no
        write_track(self.folder / "03.flac", flac_bytes(0.5), "Three", 3, album="Test Album (Deluxe Edition)")
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        new.genre = "Other"
        rows = retag.preview(old, new)
        rows += retag.unlisted(self.folder, old, new, rows)
        row = next(d for d in rows if d["field"] == "files:ALBUM")
        self.assertEqual(row["sources"], ["03.flac"])
        leave = retag.leave_from_kept([f"files:ALBUM|{s}" for s in row["sources"]])
        self.assertEqual(retag.keep_fields(old, new, ["files:ALBUM|03.flac"]).album, new.album, "not an album field")
        retag.write(self.folder, new, leave=leave)
        three = read_track(self.folder / "03.flac")
        self.assertEqual((three["album"], three["genre"]), ("Test Album (Deluxe Edition)", "Other"))

    def test_a_row_that_differs_by_file_shows_one_files_own_before_and_after(self):
        # user test 2026-12-02, M1: "Track number (5 files) 3/5 -> 5" when the save wrote 3 (of 5)
        for n in (1, 2, 3):
            write_track(
                self.folder / f"{n:02d}.flac",
                flac_bytes(0.5),
                f"T{n}",
                n,
                album="Test Album",
                tags={"TRACKNUMBER": f"{n}/3"},
            )
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        rows = retag.unlisted(self.folder, old, new, retag.preview(old, new))
        track = next(d for d in rows if d["field"] == "files:TRACKNUMBER")
        self.assertEqual((track["old"], track["new"]), ("e.g. 1/3", "e.g. 1"))

    def test_nothing_extra_in_the_review_when_files_agree(self):
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        retag.write(self.folder, new)  # the files now say what a save of the same tags would
        old, _ = retag.read_album(self.folder)
        new = retag.meta_from_dict(old.to_dict())
        new.genre = "Other"
        rows = retag.preview(old, new)
        self.assertEqual(retag.unlisted(self.folder, old, new, rows), [])


class Api(unittest.TestCase):
    """Through the app: apply only previews, a save can be undone, Confirm all is reviewed first, a link is a release."""

    def setUp(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        self.album = self.library / "Test Artist" / "Test Album"
        for n, title in ((1, "One"), (2, "Two")):
            write_track(self.album / f"{n:02d} {title}.flac", flac_bytes(0.5), title, n, album="Test Album")
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.rid = "0b3c4a52-1f6e-4c5e-9d3a-7a2b8f6e1c90"
        self.mb = FakeMB([mb_release(self.rid, ["Uno", "Dos"], title="Real Title", artist="Test Artist")])
        self.core = App(settings=Settings(library=str(self.library)), mb_client=self.mb)
        self.http = TestClient(create_app(self.core, token="t"))
        self.http.get("/?token=t")
        self.folder = "Test Artist/Test Album"

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, job_id):
        for _ in range(600):
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_apply_writes_nothing(self):
        start = state(self.album)
        r = self.http.post("/api/library/tags/apply", json={"folder": self.folder, "release_id": self.rid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["meta"]["album"], "Real Title")
        self.assertTrue(r.json()["diff"])
        self.assertEqual(state(self.album), start, "nothing written before it is confirmed")

    def test_save_then_undo_through_the_app(self):
        start = state(self.album)
        raw = files_bytes(self.album)
        p = self.http.post("/api/library/tags/apply", json={"folder": self.folder, "release_id": self.rid}).json()
        r = self.http.put(
            "/api/library/tags", json={"folder": self.folder, "meta": p["meta"], "kept": ["album"]}
        ).json()
        self.assertTrue(r["undo"])
        self.assertEqual(
            read_track(self.album / "01 One.flac")["album"], "Test Album", "Keep mine kept the album's name"
        )
        self.assertEqual(read_track(self.album / "01 One.flac")["title"], "Uno")
        self.assertIsNotNone(self.http.get("/api/library/tags/undo", params={"folder": self.folder}).json()["undo"])
        u = self.http.post("/api/library/tags/undo", json={"folder": self.folder}).json()
        self.assertEqual(u["failures"], [])
        self.assertEqual(state(self.album), start)
        self.assertEqual(files_bytes(self.album), raw, "byte for byte (F7)")

    def test_a_release_link_is_taken_as_its_id(self):
        r = self.http.post(
            "/api/library/tags/preview",
            json={
                "folder": self.folder,
                "meta": {"tracks": []},
                "release_id": f"https://musicbrainz.org/release/{self.rid}",
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.mb.looked_up[-1], self.rid)
        bad = self.http.post(
            "/api/library/tags/preview",
            json={"folder": self.folder, "meta": {"tracks": []}, "release_id": "https://example.com/not-a-release"},
        )
        self.assertGreaterEqual(bad.status_code, 400)

    def test_confirm_all_is_reviewed_then_saved_then_undone(self):
        start = state(self.album)
        prev = self.wait(
            self.http.post(
                "/api/health-check/confirm/preview", json={"items": [{"folder": self.folder, "release_id": self.rid}]}
            ).json()["job_id"]
        )
        self.assertEqual(state(self.album), start, "the review writes nothing")
        item = prev["items"][0]
        self.assertEqual(item["meta"]["album"], "Real Title")
        unreviewed = self.wait(
            self.http.post(
                "/api/health-check/confirm", json={"items": [{"folder": self.folder, "release_id": self.rid}]}
            ).json()["job_id"]
        )
        self.assertEqual(unreviewed["saved"], [])
        self.assertEqual(state(self.album), start, "a match not looked over is never saved")
        done = self.wait(
            self.http.post(
                "/api/health-check/confirm", json={"items": [{"folder": self.folder, "meta": item["meta"]}]}
            ).json()["job_id"]
        )
        self.assertEqual(done["saved"], [self.folder])
        self.assertEqual(read_track(self.album / "01 One.flac")["album"], "Real Title")
        u = self.http.post("/api/health-check/confirm/undo", json={"items": done["undo"]}).json()
        self.assertEqual(u["undone"], [self.folder])
        self.assertEqual(state(self.album), start)


if __name__ == "__main__":
    unittest.main()
