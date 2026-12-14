"""The phone protocol's 2026-12-04 additions:
a SHA-256 per file offered and Copy to a folder's check of each copy; Ogg Vorbis and Opus converted only for a phone
that doesn't play them; and the phone choosing albums from the library."""

import hashlib
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import filehash, phone, phonesync, playlists, sendout
from tests.test_formats import FORMATS, NEED, make
from tests.test_health import Base, jpeg


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Scratch(Base):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(self.tmp.name) / "cache")})
        env.start()
        self.addCleanup(env.stop)
        filehash.forget_all()
        self.addCleanup(filehash.forget_all)


class Hashes(Scratch):
    def test_each_file_offered_carries_its_sha256_worked_out_once(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())
        album = phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))
        offered = album.offer()["files"]
        self.assertEqual(
            [f["sha256"] for f in offered], [sha(self.root / "Test Artist/Test Album" / f["path"]) for f in offered]
        )
        self.assertTrue(filehash.store().is_file(), "kept in the cache folder")
        filehash.forget_all()  # a new launch: read from the file, not the music
        with mock.patch.object(filehash.hashlib, "sha256", side_effect=AssertionError("read again")):
            again = phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))
        self.assertEqual([f.sha256 for f in again.files], [f["sha256"] for f in offered])

    def test_a_changed_file_is_hashed_again(self):
        folder = self.album("Test Artist/Test Album", [(1, "One")])
        song = folder / "01 - One.flac"
        first = filehash.sha256(song)
        data = bytearray(song.read_bytes())
        data[-1] ^= 0xFF  # same size, other bytes, a later time
        song.write_bytes(bytes(data))
        os.utime(song, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
        self.assertIsNone(filehash.known(song))
        self.assertNotEqual(filehash.sha256(song), first)
        self.assertEqual(filehash.sha256(song), sha(song))


class Plays(Scratch):
    def test_pairings_keep_what_each_phone_plays(self):
        pairings = phone.Pairings(Path(self.tmp.name) / "phones.json")
        self.assertIsNone(pairings.plays(), "no phone: an iPhone's")
        pairings.add("Old iPhone")
        self.assertIsNone(pairings.plays(), "a phone that hasn't said is an iPhone of before")
        pairings.add("Pixel", {"platform": "android", "plays": ["flac", "aac", "mp3", "vorbis", "opus"]})
        self.assertIsNone(pairings.plays(), "every phone must play it")
        self.assertTrue(pairings.set_plays("Old iPhone", {"platform": "ios", "plays": ["flac", "aac", "mp3", "alac"]}))
        self.assertFalse(pairings.set_plays("Old iPhone", {"platform": "ios", "plays": ["flac", "aac", "mp3", "alac"]}))
        self.assertEqual(pairings.plays(), frozenset({"flac", "aac", "mp3"}))

    def test_what_a_phone_cant_play_is_converted(self):
        self.assertTrue(phone.phone_cant(".opus"))
        self.assertTrue(phone.phone_cant(".OGG", None))
        self.assertFalse(phone.phone_cant(".opus", frozenset({"opus"})))
        self.assertTrue(phone.phone_cant(".ogg", frozenset({"opus"})))
        self.assertFalse(phone.phone_cant(".mp3"))

    def test_quick_size_counts_the_aac_copy_for_an_iphone(self):
        opus = {"OPUS 128": 10}
        as_is = phone.quick_size(opus, 50_000_000, 3000, "original", frozenset({"opus"}))
        for_iphone = phone.quick_size(opus, 50_000_000, 3000, "original")
        self.assertEqual(as_is, 50_000_000)
        self.assertAlmostEqual(for_iphone, 3000 * 256 * 125 * phone.COVER_EXTRA, delta=2)
        hires = phone.quick_size({"FLAC 24/96": 10}, 1_000_000_000, 3000, "flac16")
        self.assertLess(hires, 1_000_000_000)
        self.assertEqual(phone.quick_size({"FLAC 16/44.1": 10}, 300_000_000, 3000, "flac16"), 300_000_000)


@NEED
@unittest.skipUnless("opus" in FORMATS and "ogg" in FORMATS, "ffmpeg with Vorbis and Opus encoders needed")
class OggToAnIphone(Scratch):
    def test_ogg_and_opus_go_as_aac_256_only_to_a_phone_that_cant_play_them(self):
        for name in ("ogg", "opus"):
            ext, codec = FORMATS[name][:2]
            make(self.root / "A" / name / f"01 Song{ext}", codec, {"title": "Song", "album": name, "artist": "A"})
            with self.subTest(name):
                iphone = phone.plan_album(self.root, f"A/{name}", "original")
                self.assertEqual([(f.path, f.action, f.kbps) for f in iphone.files], [("01 Song.m4a", "aac", 256)])
                android = phone.plan_album(
                    self.root, f"A/{name}", "original", plays=frozenset({"flac", "aac", "mp3", "vorbis", "opus"})
                )
                self.assertEqual([(f.path, f.action) for f in android.files], [(f"01 Song{ext}", "copy")])
                for fmt in ("aac128", "mp3192", "flac16"):  # lossy to lossy only for these two, and only to AAC 256
                    self.assertEqual(phone.plan_album(self.root, f"A/{name}", fmt).files[0].kbps, 256)
                made = phone.make(iphone)
                self.assertEqual(made.files[0].sha256, sha(made.files[0].made), "the converted file's hash")


class Link(Scratch):
    """The phone's side, over HTTP, as receive.dart has it."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from libmn.gui.phonelink import PhoneLink, album_id

        self.album_id = album_id
        self.events, self.wanted, self.changed = [], [], []
        base = Path(self.tmp.name)
        self.library = [
            {
                "folder": "B/Beta",
                "title": "Beta",
                "artist": "Bob",
                "year": "2001",
                "quality": "hires",
                "size": 9,
                "cover": True,
            },
            {
                "folder": "A/Alpha",
                "title": "Alpha",
                "artist": "Ann",
                "year": "1999",
                "quality": "lossless",
                "size": 5,
                "mixed": False,
                "cover": False,
            },
        ]
        self.link = PhoneLink(
            self.events.append,
            phone.Pairings(base / "phones.json"),
            advertise=False,
            on_phone=phonesync.OnPhone(base / "on-phone.json"),
            plays=phonesync.Plays(base / "plays.json"),
            lists=playlists.Store(base / "playlists.json"),
            root=lambda: self.root,
            library=lambda: self.library,
            want=self.want,
            cover=lambda folder: (b"\xff\xd8JPEG" + folder.encode(), "image/jpeg"),
            plays_changed=lambda: self.changed.append(1),
        )
        self.link.new_code()
        self.http = TestClient(self.link.app())
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())

    def want(self, folders):
        self.wanted.append(folders)
        self.link.on_phone.add({f: "flac16" for f in folders})
        return {"albums": [{"folder": f, "format": "flac16"} for f in folders]}

    def tearDown(self):
        self.http.close()
        super().tearDown()

    def pair(self, **said) -> dict:
        r = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Test iPhone", **said})
        return {"Authorization": f"Bearer {r.json()['token']}"}

    def test_sha256_is_listed_and_a_file_changed_since_isnt_served(self):
        auth = self.pair()
        album = phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))
        self.link.set_offer([album])
        offered = self.http.get("/phone/albums", headers=auth).json()["albums"][0]
        for f in offered["files"]:
            got = self.http.get("/phone/file", params={"album": offered["id"], "path": f["path"]}, headers=auth)
            self.assertEqual(hashlib.sha256(got.content).hexdigest(), f["sha256"], f["path"])
        song = self.root / "Test Artist/Test Album/01 - One.flac"
        os.utime(song, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))  # touched: same size, maybe other bytes
        r = self.http.get("/phone/file", params={"album": offered["id"], "path": "01 - One.flac"}, headers=auth)
        self.assertEqual(r.status_code, 404, "changed since it was offered: send the album again")

    def test_custom_tags_go_with_the_albums(self):
        """Settings › Custom tags and each album's values, for the phone's filters (owner, 2026-12-09)."""
        auth = self.pair()
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        self.assertNotIn("custom_tags", self.http.get("/phone/albums", headers=auth).json(), "no custom tags here")
        self.link.custom = lambda folders: ([], {})
        self.assertEqual(self.http.get("/phone/albums", headers=auth).json()["custom_tags"], [], "none made")
        cats = [{"name": "BPM", "key": "BPM", "options": ["Slow", "Fast"]}]
        self.link.custom = lambda folders: (cats, {f: {"BPM": "Fast"} for f in folders})
        got = self.http.get("/phone/albums", headers=auth).json()
        self.assertEqual(got["custom_tags"], cats)
        self.assertEqual(got["albums"][0]["custom"], {"BPM": "Fast"})

    def test_preparing_while_albums_are_got_ready(self):
        auth = self.pair()
        self.assertNotIn("preparing", self.http.get("/phone/albums", headers=auth).json())
        self.link.getting = lambda: True
        self.assertTrue(self.http.get("/phone/albums", headers=auth).json()["preparing"])

    def test_what_the_phone_plays_is_kept_from_pairing_and_have(self):
        auth = self.pair(platform="ios", plays=["flac", "alac", "aac", "mp3", "wav", "aiff"])
        self.assertEqual(self.link.pairings.plays(), frozenset({"flac", "alac", "aac", "mp3", "wav", "aiff"}))
        self.assertEqual(len(self.changed), 1, "the albums are got ready again for what it plays")
        self.http.post(
            "/phone/have",
            json={"albums": [], "platform": "ios", "plays": ["flac", "alac", "aac", "mp3", "wav", "aiff"]},
            headers=auth,
        )
        self.assertEqual(len(self.changed), 1, "the same again changes nothing")
        self.http.post(
            "/phone/have", json={"albums": [], "plays": ["flac", "aac", "mp3", "vorbis", "opus"]}, headers=auth
        )
        self.assertEqual(len(self.changed), 2)
        self.http.post("/phone/have", json={"albums": []}, headers=auth)  # an older phone says nothing
        self.assertEqual(self.link.pairings.plays(), frozenset({"flac", "aac", "mp3", "vorbis", "opus"}))

    def test_the_library_a_page_at_a_time_with_covers(self):
        self.assertEqual(self.http.get("/phone/library").status_code, 401)
        auth = self.pair()
        page = self.http.get("/phone/library", params={"offset": 0, "limit": 1}, headers=auth).json()
        self.assertEqual((page["total"], page["offset"]), (2, 0))
        [ann] = page["albums"]
        self.assertEqual(
            ann,
            {
                "id": self.album_id("A/Alpha"),
                "title": "Alpha",
                "artist": "Ann",
                "year": "1999",
                "quality": "lossless",
                "size": 5,
            },
        )
        [bob] = self.http.get("/phone/library", params={"offset": 1}, headers=auth).json()["albums"]
        self.assertEqual(bob["cover"], f"/phone/cover?id={bob['id']}")
        cover = self.http.get(bob["cover"], headers=auth)
        self.assertEqual((cover.status_code, cover.content), (200, b"\xff\xd8JPEGB/Beta"))
        self.assertEqual(self.http.get("/phone/cover", params={"id": "nope"}, headers=auth).status_code, 404)

    def test_albums_chosen_on_the_phone_go_on_my_phone(self):
        auth = self.pair()
        ids = [a["id"] for a in self.http.get("/phone/library", headers=auth).json()["albums"]]
        r = self.http.post("/phone/want", json={"albums": [ids[1], "unknown"]}, headers=auth).json()
        self.assertEqual(r, {"added": 1, "albums": [{"id": ids[1], "format": "flac16"}]})
        self.assertEqual(self.wanted, [["B/Beta"]])
        bob = self.http.get("/phone/library", headers=auth).json()["albums"][1]
        self.assertTrue(bob["on_phone"])
        self.assertEqual(self.http.post("/phone/want", json={"albums": []}, headers=auth).json()["added"], 0)

    def test_an_older_computer_without_the_library_says_404(self):
        self.link.library = self.link.want = None
        auth = self.pair()
        self.assertEqual(self.http.get("/phone/library", headers=auth).status_code, 404)
        self.assertEqual(self.http.post("/phone/want", json={"albums": ["x"]}, headers=auth).status_code, 404)


class FromTheApp(Base):
    """The desktop's side of choosing albums on the phone: the library listed from the index, and an album asked for
    put on On my phone at Medium and got ready."""

    def test_the_phone_chooses_an_album(self):
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests.test_health import FakeMB

        base = Path(self.tmp.name)
        env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.album("Ann/Alpha", [(1, "One"), (2, "Two")], cover=jpeg(), artist="Ann", album="Alpha")
        self.album("Bob/Beta", [(1, "One")], artist="Bob", album="Beta")
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        try:
            link = core.link()
            rows = link.library_rows()
            self.assertEqual(
                [(r["artist"], r["title"], "cover" in r) for r in rows],
                [("Ann", "Alpha", True), ("Bob", "Beta", False)],
            )
            self.assertTrue(all(r["size"] > 0 and r["quality"] == "lossless" for r in rows))
            got = core.phone_want(["Ann/Alpha"])
            self.assertEqual(got, {"albums": [{"folder": "Ann/Alpha", "format": "flac16"}]})
            self.assertEqual(core.link().on_phone.albums()["Ann/Alpha"]["format"], "flac16")
            for _ in range(200):
                if not link.getting():
                    break
                time.sleep(0.05)
            self.assertFalse(link.getting(), "no longer preparing once it's ready")
            [offered] = link.offer.values()
            self.assertEqual(offered.folder, "Ann/Alpha")
            self.assertTrue(all(f.sha256 for f in offered.files))
            self.assertTrue(link.library_rows()[0]["on_phone"])
            cover, mime = link.cover("Ann/Alpha")
            self.assertEqual(mime, "image/jpeg")
        finally:
            core.shutdown()


class CopyToAFolder(Scratch):
    def test_each_copy_is_checked_against_its_source(self):
        folder = self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())
        dest = Path(self.tmp.name) / "Out"
        out = sendout.copy_albums(
            [{"folder": "Test Artist/Test Album", "dir": folder, "target": "Test Artist/Test Album"}], dest
        )
        self.assertEqual(out["failed"], 0)
        for rel, src, _ in sendout.album_files(folder):
            self.assertEqual(sha(dest / "Test Artist/Test Album" / rel), sha(src))
            self.assertEqual(filehash.known(src), sha(src), "the source's hash is kept for next time")

    def test_a_copy_that_differs_twice_never_gets_its_name(self):
        folder = self.album("Test Artist/Test Album", [(1, "One")])
        dest = Path(self.tmp.name) / "Out"
        real = sendout._write_part

        def flaky(src, tmp, step, cancel):  # the drive writes a wrong byte, every time
            got = real(src, tmp, step, cancel)
            data = bytearray(Path(tmp).read_bytes())
            data[len(data) // 2] ^= 0x01
            Path(tmp).write_bytes(bytes(data))
            return got

        with mock.patch.object(sendout, "_write_part", side_effect=flaky) as wrote:
            out = sendout.copy_albums([{"folder": "x", "dir": folder, "target": "Test Artist/Test Album"}], dest)
        self.assertEqual(wrote.call_count, 2, "copied again once")
        r = out["albums"][0]
        self.assertEqual((r["copied"], r["differs"]), (0, ["01 - One.flac"]))
        self.assertIn("differed from the original", r["error"])
        self.assertFalse((dest / "Test Artist/Test Album/01 - One.flac").exists())
        self.assertEqual([p.name for p in (dest / "Test Artist/Test Album").iterdir()], [], "no part file left")

    def test_one_bad_write_is_put_right_by_the_second(self):
        folder = self.album("Test Artist/Test Album", [(1, "One")])
        dest = Path(self.tmp.name) / "Out"
        real, calls = sendout._write_part, []

        def once(src, tmp, step, cancel):
            got = real(src, tmp, step, cancel)
            calls.append(1)
            if len(calls) == 1:
                data = bytearray(Path(tmp).read_bytes())
                data[-1] ^= 0x01
                Path(tmp).write_bytes(bytes(data))
            return got

        with mock.patch.object(sendout, "_write_part", side_effect=once):
            out = sendout.copy_albums([{"folder": "x", "dir": folder, "target": "T/A"}], dest)
        self.assertEqual((out["albums"][0]["copied"], out["failed"]), (1, 0))
        self.assertEqual(sha(dest / "T/A/01 - One.flac"), sha(folder / "01 - One.flac"))


if __name__ == "__main__":
    unittest.main()
