"""Send to phone (phone.py, gui/phonelink.py): what each format makes, exact sizes, pairing, and the phone's protocol
(the flacmn-mobile repo's docs/receive-from-desktop.md) end to end over HTTP."""

import os
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import binaries, phone, phonesync, playlists, tagging
from tests.test_health import Base, FakeMB, jpeg
from tests.helpers import wav_input

CAN = phone.available()


class Plan(Base):
    def setUp(self):
        super().setUp()
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())

    def test_original_sends_the_files_and_the_cover_as_they_are(self):
        a = phone.plan_album(self.root, "Test Artist/Test Album", "original")
        self.assertEqual([f.path for f in a.files], ["01 - One.flac", "02 - Two.flac", "cover.jpg"])
        self.assertTrue(all(f.action == "copy" and f.size == Path(f.src).stat().st_size for f in a.files))
        self.assertEqual(a.dir, "Test Artist/Test Album", "the original keeps the plain folder name")

    def test_converted_albums_get_their_own_folder_and_new_names(self):
        a = phone.plan_album(self.root, "Test Artist/Test Album", "aac256")
        self.assertEqual(a.dir, "Test Artist/Test Album (AAC 256)")
        self.assertEqual([f.path for f in a.files], ["01 - One.m4a", "02 - Two.m4a", "cover.jpg"])
        self.assertEqual(
            phone.plan_album(self.root, "Test Artist/Test Album", "flac16").dir,
            "Test Artist/Test Album",
            "CD-resolution FLAC already is FLAC 16/44.1: nothing to convert, same folder",
        )
        self.assertEqual(
            phone.plan_album(self.root, "Test Artist/Test Album", "flac24").dir,
            "Test Artist/Test Album",
            "and within 24/48 too",
        )
        self.assertEqual(
            phone.plan_album(self.root, "Test Artist/Test Album", "aac256", " (2001)").dir,
            "Test Artist/Test Album (2001) (AAC 256)",
        )

    def test_lossy_files_are_never_converted_again(self):
        self.album("Test Artist/Lossy", [(1, "One")], fmt="mp3", album="Lossy")
        for fmt in ("flac16", "aac128", "mp3192"):
            a = phone.plan_album(self.root, "Test Artist/Lossy", fmt)
            self.assertEqual([(f.path, f.action) for f in a.files], [("01 - One.mp3", "copy")], fmt)

    def test_estimates_rank_the_formats_by_size(self):
        s = phone.estimate(self.root, ["Test Artist/Test Album"])
        self.assertEqual(set(s), set(phone.FORMATS))
        self.assertGreater(s["aac256"], s["aac128"])
        self.assertGreater(s["mp3320"], s["mp3192"])

    def test_outside_the_library_is_refused(self):
        with self.assertRaises(phone.PhoneError):
            phone.plan_album(self.root, "../elsewhere", "original")


@unittest.skipUnless(CAN.get("aac256") and CAN.get("flac16"), "ffmpeg with FLAC and AAC encoders needed")
class Make(Base):
    def test_hi_res_becomes_cd_flac_and_aac_with_its_tags_and_cover(self):
        folder = self.root / "Hi/Res"
        folder.mkdir(parents=True)
        path = folder / "01 - One.flac"
        # real 24/96 audio: a header-only file has no frames, and some AAC encoders then write no audio track at all
        subprocess.run(
            [
                binaries.ffmpeg(),
                "-nostdin",
                "-v",
                "error",
                *wav_input(Path(self.tmp.name) / "in.wav", 2, 96000, kind="silence", bits=24),
                "-c:a",
                "flac",
                "-sample_fmt",
                "s32",
                "-bits_per_raw_sample",
                "24",
                str(path),
            ],
            check=True,
            **binaries.NO_WINDOW,
        )
        from mutagen.flac import FLAC, Picture

        f = FLAC(path)
        f["TITLE"], f["ARTIST"], f["ALBUM"], f["TRACKNUMBER"] = "One", "Hi", "Res", "1"
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg", jpeg(300)
        f.add_picture(pic)
        f.save()
        with mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(self.tmp.name) / "cache")}):
            for fmt, want in (
                ("flac16", ("FLAC", 16, 44100)),
                ("flac24", ("FLAC", 24, 48000)),
                ("aac256", ("AAC", 0, 48000)),
            ):
                a = phone.make(phone.plan_album(self.root, "Hi/Res", fmt))
                made = Path(a.files[0].made)
                self.assertEqual(a.files[0].size, made.stat().st_size, "the size listed is the file's own")
                t = tagging.read_track(made)
                self.assertEqual((t["format"], t["bits"], t["rate"]), want, fmt)
                self.assertEqual((t["title"], t["album"]), ("One", "Res"), fmt)
                self.assertTrue(t["has_art"], f"{fmt}: the cover goes inside the file")
                again = phone.make(phone.plan_album(self.root, "Hi/Res", fmt))
                self.assertEqual(again.files[0].made, str(made), "made once, then from the cache")

    def test_files_converted_at_once_come_out_as_one_at_a_time(self):
        folder = self.root / "Hi/Res"
        folder.mkdir(parents=True)
        for i in (1, 2, 3):
            subprocess.run(
                [
                    binaries.ffmpeg(),
                    "-nostdin",
                    "-v",
                    "error",
                    *wav_input(Path(self.tmp.name) / "in.wav", 1, 96000, i * 300, bits=24),
                    "-c:a",
                    "flac",
                    "-sample_fmt",
                    "s32",
                    "-bits_per_raw_sample",
                    "24",
                    str(folder / f"0{i}.flac"),
                ],
                check=True,
                **binaries.NO_WINDOW,
            )
        made = {}
        for workers in (1, 3):
            with mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(self.tmp.name) / f"cache{workers}")}):
                a = phone.make(phone.plan_album(self.root, "Hi/Res", "flac16"), workers=workers)
                made[workers] = [Path(f.made).read_bytes() for f in a.files]
                self.assertEqual([f.size for f in a.files], [len(b) for b in made[workers]])
        self.assertEqual(made[1], made[3])

    def test_a_failed_conversion_stops_the_album(self):
        folder = self.root / "Hi/Res"
        folder.mkdir(parents=True)
        for i in (1, 2, 3):
            subprocess.run(
                [
                    binaries.ffmpeg(),
                    "-nostdin",
                    "-v",
                    "error",
                    *wav_input(Path(self.tmp.name) / "in.wav", 1, 96000, kind="silence", bits=24),
                    "-c:a",
                    "flac",
                    str(folder / f"0{i}.flac"),
                ],
                check=True,
                **binaries.NO_WINDOW,
            )
        command = phone._command

        def broken(f, fmt, out):  # the second file can't be read
            cmd = command(f, fmt, out)
            return [x if x != f.src or not f.src.endswith("02.flac") else str(folder / "gone.flac") for x in cmd]

        with (
            mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(self.tmp.name) / "cache")}),
            mock.patch.object(phone, "_command", broken),
        ):
            with self.assertRaisesRegex(phone.PhoneError, "02.flac"):
                phone.make(phone.plan_album(self.root, "Hi/Res", "flac16"), workers=3)
        self.assertEqual(list((Path(self.tmp.name) / "cache").rglob("*.part*")), [], "no half-made file is left")


class Names(unittest.TestCase):
    def test_albums_sharing_artist_and_title_get_their_own_phone_folder(self):
        d = phone.distinct_names(
            [
                ("A/X", "A", "X", "2001"),
                ("A/X (Remaster)", "a", "x ", "2011"),
                ("B/Y", "B", "Y", ""),
                ("B/Y copy", "B", "Y", ""),
                ("C/Z", "C", "Z", "1999"),
                ("D/W", "D", "W", ""),
                ("D/W (2001)", "D", "W", "2001"),
            ]
        )
        self.assertEqual(
            d,
            {
                "A/X": " (2001)",
                "A/X (Remaster)": " (2011)",
                "B/Y": " [Y]",
                "B/Y copy": " [Y copy]",
                "D/W (2001)": " (2001)",
            },
            "D/W is the only one left: it keeps the plain name",
        )

    def test_estimates_floor(self):
        mb = 10**6
        self.assertEqual(
            phone._scaled(3 * mb, 2 / 3, 4 * mb),
            int(min(3 * mb, 4 * mb * phone.FLAC_RATIO)),
            "a padded 24-bit file barely shrinks: not two thirds",
        )
        self.assertEqual(phone._scaled(30 * mb, 0.3, 10 * mb), 9 * mb, "genuine hi-res scales")
        self.assertEqual(phone._scaled(2 * mb, 0.5, 10 * mb), 2 * mb, "never above the file as it is")


class Flac24(unittest.TestCase):
    def test_rates_keep_whole_number_ratios(self):
        self.assertEqual(
            [phone.phone_rate(r) for r in (44100, 48000, 88200, 96000, 176400, 192000)],
            [44100, 48000, 44100, 48000, 44100, 48000],
        )


class Pairing(unittest.TestCase):
    def test_tokens_are_kept_only_as_hashes(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            p = phone.Pairings(Path(d) / "phones.json")
            cid = p.computer_id()
            token = p.add("Sam's iPhone")
            self.assertEqual(p.device_for(token), "Sam's iPhone")
            self.assertIsNone(p.device_for("nope"))
            self.assertNotIn(token, (Path(d) / "phones.json").read_text())
            self.assertEqual(p.computer_id(), cid, "the id stays, so the phone remembers this computer")
            p.forget()
            self.assertIsNone(p.device_for(token))


class Port(unittest.TestCase):
    def test_the_port_is_kept_across_launches_when_free(self):
        import socket
        import tempfile
        import time
        from libmn.gui.phonelink import PhoneLink, free_port

        with tempfile.TemporaryDirectory() as d:
            pairings = phone.Pairings(Path(d) / "phones.json")
            first = PhoneLink(lambda e: None, pairings, advertise=False)
            port = first.start()["port"]
            first.stop()
            self.assertEqual(pairings.port(), port)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:  # uvicorn lets go of the port as it exits
                try:
                    with socket.socket() as s:
                        s.bind(("0.0.0.0", port))
                    break
                except OSError:
                    time.sleep(0.1)
            again = PhoneLink(lambda e: None, pairings, advertise=False)
            self.assertEqual(again.start()["port"], port, "the same port next launch")
            again.stop()
            with socket.socket() as busy:
                busy.bind(("0.0.0.0", 0))
                taken = busy.getsockname()[1]
                self.assertNotEqual(free_port(taken), taken, "a port in use falls back to a free one")


class Protocol(Base):
    """The phone's side of the conversation, as receive.dart has it."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from libmn.gui.phonelink import PhoneLink

        self.events = []
        base = Path(self.tmp.name)
        self.lists = playlists.Store(base / "playlists.json")
        self.link = PhoneLink(
            self.events.append,
            phone.Pairings(base / "phones.json"),
            advertise=False,
            on_phone=phonesync.OnPhone(base / "on-phone.json"),
            plays=phonesync.Plays(base / "plays.json"),
            lists=self.lists,
            root=lambda: self.root,
        )
        self.link.new_code()
        self.http = TestClient(self.link.app())
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())

    def tearDown(self):
        self.http.close()
        super().tearDown()

    def test_pair_list_fetch(self):
        self.assertEqual(self.http.get("/phone/albums").status_code, 401, "a phone must pair first")
        self.assertEqual(
            self.http.post(
                "/phone/pair", json={"code": "000000" if self.link.code != "000000" else "111111", "device": "x"}
            ).status_code,
            401,
        )
        r = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Sam's iPhone"})
        token = r.json()["token"]
        self.assertEqual(
            (r.json()["id"], r.json()["name"]),
            (self.link.pairings.computer_id(), self.link.name),
            "the Bonjour id and name, so a typed address matches the computer Bonjour finds",
        )
        self.assertEqual(self.events[-1]["event"], "paired")
        auth = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.http.get("/phone/albums", headers=auth).json(), {"albums": [], "remove": []})
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        offered = self.http.get("/phone/albums", headers=auth).json()["albums"]
        self.assertEqual(
            [(a["artist"], a["title"], a["dir"]) for a in offered],
            [("Test Artist", "Test Album", "Test Artist/Test Album")],
        )
        for f in offered[0]["files"]:
            self.assertFalse(f["path"].startswith(("/", ".")) or ".." in f["path"].split("/"))
            got = self.http.get("/phone/file", params={"album": offered[0]["id"], "path": f["path"]}, headers=auth)
            self.assertEqual(len(got.content), f["size"], f["path"])
            self.assertEqual(got.content, (self.root / "Test Artist/Test Album" / f["path"]).read_bytes())
        self.assertEqual(self.link.status()["offer"][0]["sent"], sum(f["size"] for f in offered[0]["files"]))
        missing = self.http.get(
            "/phone/file", params={"album": offered[0]["id"], "path": "../../etc/passwd"}, headers=auth
        )
        self.assertEqual(missing.status_code, 404, "only files on offer")

    def test_an_albums_chosen_colour_goes_with_it(self):
        chosen = {}
        self.link.colours = lambda: chosen
        token = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Sam's iPhone"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        self.assertNotIn(
            "colour", self.http.get("/phone/albums", headers=auth).json()["albums"][0], "the cover's: not sent"
        )
        chosen["Test Artist/Test Album"] = "#b0563a"
        self.assertEqual(self.http.get("/phone/albums", headers=auth).json()["albums"][0]["colour"], "#b0563a")

    def test_the_listening_matrix(self):
        from libmn import matrix

        self.link.matrix_path = Path(self.tmp.name) / "matrix.json.gz"
        self.assertEqual(self.http.get("/phone/matrix").status_code, 401, "paired phones only")
        token = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Sam's iPhone"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.http.get("/phone/matrix", headers=auth).status_code, 404, "none built yet")
        built = {"v": 1, "albums": {"rg": ["rg-1"], "title": ["Kid A"]}}
        matrix.write(built, self.link.matrix_path)
        r = self.http.get("/phone/matrix", headers=auth)
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "application/gzip"))
        self.assertEqual(r.content, self.link.matrix_path.read_bytes(), "sent gzipped, as it is")
        again = self.http.get("/phone/matrix", headers={**auth, "If-None-Match": r.headers["etag"]})
        self.assertEqual((again.status_code, again.content), (304, b""), "unchanged: nothing sent")
        matrix.write({**built, "v": 2}, self.link.matrix_path)
        self.assertEqual(
            self.http.get("/phone/matrix", headers={**auth, "If-None-Match": r.headers["etag"]}).status_code,
            200,
            "rebuilt: sent again",
        )

    def test_the_source_note_and_route_reports(self):
        token = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Sam's iPhone"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        album = phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))
        self.link.set_offer([album])
        self.assertNotIn(
            "source", self.http.get("/phone/albums", headers=auth).json()["albums"][0], "only when there's news"
        )
        album.source = {"verdict": "lossy_source", "label": "lossy source", "detail": "cut-off at 16 kHz"}
        self.assertEqual(
            self.http.get("/phone/albums", headers=auth).json()["albums"][0]["source"]["label"], "lossy source"
        )
        routes = [{"type": "bluetoothA2DP", "name": "AirPods Pro", "minutes": 300}]
        self.assertEqual(
            self.http.post("/phone/routes", json={"routes": routes}).status_code, 401, "paired phones only"
        )
        with mock.patch.dict(os.environ, {"LIBMN_DATA": str(Path(self.tmp.name) / "data")}):
            r = self.http.post(
                "/phone/routes",
                json={"routes": routes, "storage": {"free": 40 * 10**9, "total": 128 * 10**9}},
                headers=auth,
            ).json()
            from libmn.gui import phonestorage

            stored = phonestorage.storage_of()
        self.assertEqual(r["storage"], {"free": 40 * 10**9, "total": 128 * 10**9})
        self.assertEqual(stored["free"], 40 * 10**9, "the phone that reported last")
        self.assertEqual(self.events[-1]["event"], "routes")

    def _paired(self) -> dict:
        token = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Sam's iPhone"}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def test_a_cut_off_file_resumes(self):
        auth = self._paired()
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        a = self.http.get("/phone/albums", headers=auth).json()["albums"][0]
        f = next(f for f in a["files"] if f["path"].endswith(".flac"))
        whole = (self.root / "Test Artist/Test Album" / f["path"]).read_bytes()
        r = self.http.get(
            "/phone/file", params={"album": a["id"], "path": f["path"]}, headers={**auth, "Range": "bytes=100-"}
        )
        self.assertEqual((r.status_code, r.content), (206, whole[100:]))
        self.assertEqual(r.headers["content-range"], f"bytes 100-{f['size'] - 1}/{f['size']}")
        r = self.http.get(
            "/phone/file",
            params={"album": a["id"], "path": f["path"]},
            headers={**auth, "Range": f"bytes={f['size']}-"},
        )
        self.assertEqual(r.status_code, 416, "nothing left to send")

    def test_a_file_can_be_resumed_by_ios(self):
        """iOS's background downloader resumes a cut-off file only from a server that marks each file's version
        (ETag or Last-Modified) and takes ranges; it then asks with If-Range."""
        auth = self._paired()
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        a = self.http.get("/phone/albums", headers=auth).json()["albums"][0]
        f = next(f for f in a["files"] if f["path"].endswith(".flac"))
        whole = (self.root / "Test Artist/Test Album" / f["path"]).read_bytes()
        q = {"album": a["id"], "path": f["path"]}
        r = self.http.get("/phone/file", params=q, headers=auth)
        tag, when = r.headers["etag"], r.headers["last-modified"]
        self.assertEqual(r.headers["accept-ranges"], "bytes")
        self.assertTrue(tag.startswith('"') and tag.endswith('"'), "a strong ETag")
        if f.get("sha256"):
            self.assertEqual(tag, f'"{f["sha256"]}"')
        for mark in (tag, when):
            r = self.http.get("/phone/file", params=q, headers={**auth, "Range": "bytes=100-", "If-Range": mark})
            self.assertEqual((r.status_code, r.content, r.headers["etag"]), (206, whole[100:], tag))
        r = self.http.get("/phone/file", params=q, headers={**auth, "Range": "bytes=100-", "If-Range": '"other"'})
        self.assertEqual((r.status_code, r.content), (200, whole), "another version: the whole file")

    def test_on_my_phone_removals_and_what_the_phone_has(self):
        auth = self._paired()
        on = self.link.on_phone
        on.add({"Test Artist/Test Album": "original"})
        on.made("Test Artist/Test Album", "Test Artist/Test Album")
        on.add({"Test Artist/Test Album": "aac256"})  # sent again, smaller
        self.assertEqual(on.removals(), ["Test Artist/Test Album"], "the old format comes off")
        on.made("Test Artist/Test Album", "Test Artist/Test Album (AAC 256)")
        self.assertEqual(self.http.get("/phone/albums", headers=auth).json()["remove"], ["Test Artist/Test Album"])
        self.http.post(
            "/phone/have", json={"albums": [{"dir": "Test Artist/Test Album (AAC 256)", "size": 10}]}, headers=auth
        )
        self.assertEqual(on.removals(), [], "the phone no longer has it: done")
        self.assertEqual(on.drop(["Test Artist/Test Album"]), ["Test Artist/Test Album (AAC 256)"])
        self.assertEqual(on.removals(), ["Test Artist/Test Album (AAC 256)"])
        self.assertEqual(on.albums(), {})
        self.assertEqual(self.events[-1]["event"], "have")
        on.add({"Test Artist/Test Album": "original"})  # on the phone again, then removed there
        on.made("Test Artist/Test Album", "Test Artist/Test Album")
        self.http.post("/phone/have", json={"albums": [], "removed": ["Test Artist/Test Album"]}, headers=auth)
        self.assertEqual((on.albums(), on.removals()), ({}, []), "off the list, and nothing left to remove")

    def test_plays_come_back_as_this_librarys_songs(self):
        auth = self._paired()
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        a = self.http.get("/phone/albums", headers=auth).json()["albums"][0]
        song = next(f["path"] for f in a["files"] if f["path"].endswith(".flac"))
        plays = [{"dir": a["dir"], "path": song, "at": 1792000000}, {"dir": "Nobody/Else", "path": "x.flac", "at": 1}]
        self.assertEqual(self.http.post("/phone/plays", json={"plays": plays}, headers=auth).json(), {"added": 1})
        self.assertEqual(
            self.http.post("/phone/plays", json={"plays": plays}, headers=auth).json(), {"added": 0}, "kept once"
        )
        self.assertEqual(self.link.plays.all(), [(f"Test Artist/Test Album/{song}", 1792000000, "Sam's iPhone")])
        self.assertEqual(self.link.plays.by_album(), {"Test Artist/Test Album": 1})

    def test_playlists_both_ways(self):
        auth = self._paired()
        self.album("Other/Kept Here", [(1, "Here")])
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        a = self.http.get("/phone/albums", headers=auth).json()["albums"][0]
        one, two = sorted(f["path"] for f in a["files"] if f["path"].endswith(".flac"))
        rel = lambda p: f"Test Artist/Test Album/{p}"
        here = next(
            p.relative_to(self.root).as_posix()
            for p in (self.root / "Other/Kept Here").iterdir()
            if p.suffix == ".flac"
        )
        mine = self.lists.create("Late night", [rel(one), here, rel(two)])
        got = self.http.get("/phone/playlists", headers=auth).json()["playlists"]
        self.assertEqual([(p["id"], p["name"]) for p in got], [("liked", "Liked songs"), (mine.id, "Late night")])
        self.assertEqual(
            got[1]["tracks"],
            [{"dir": a["dir"], "path": one}, {"dir": a["dir"], "path": two}],
            "only the songs on the phone",
        )
        newer = int(mine.updated) + 10
        back = self.http.put(
            "/phone/playlists",
            headers=auth,
            json={
                "playlists": [
                    {
                        "id": mine.id,
                        "name": "Later",
                        "updated": newer,
                        "tracks": [{"dir": a["dir"], "path": two}, {"dir": a["dir"], "path": one}],
                    },
                    {"name": "Made on the phone", "updated": newer, "tracks": [{"dir": a["dir"], "path": one}]},
                    {"name": "Only phone songs", "updated": newer, "tracks": [{"dir": "Elsewhere", "path": "z.flac"}]},
                ]
            },
        ).json()["playlists"]
        merged = self.lists.get(mine.id)
        self.assertEqual(
            (merged.name, merged.tracks),
            ("Later", [rel(two), rel(one), here]),
            "the phone's order, the song only here kept after the one it followed",
        )
        self.assertEqual(sorted(p["name"] for p in back), ["Later", "Liked songs", "Made on the phone"])
        older = {"id": mine.id, "name": "Stale", "updated": 1, "tracks": []}
        self.http.put("/phone/playlists", headers=auth, json={"playlists": [older]})
        self.assertEqual(self.lists.get(mine.id).name, "Later", "the computer's newer version stands")
        self.http.put(
            "/phone/playlists",
            headers=auth,
            json={"playlists": [{"id": mine.id, "deleted": True, "updated": int(self.lists.get(mine.id).updated) + 1}]},
        )
        self.assertEqual(
            [p.name for p in self.lists.all()],
            ["Liked songs", "Made on the phone"],
            "deleted on the phone, so here too",
        )

    def test_liked_songs_both_ways(self):
        auth = self._paired()
        self.album("Other/Kept Here", [(1, "Here")])
        self.link.set_offer([phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))])
        a = self.http.get("/phone/albums", headers=auth).json()["albums"][0]
        one, two = sorted(f["path"] for f in a["files"] if f["path"].endswith(".flac"))
        rel = lambda p: f"Test Artist/Test Album/{p}"
        here = next(
            p.relative_to(self.root).as_posix()
            for p in (self.root / "Other/Kept Here").iterdir()
            if p.suffix == ".flac"
        )
        self.lists.like(here)
        self.lists.like(rel(one))
        got = self.http.get("/phone/playlists", headers=auth).json()["playlists"][0]
        self.assertEqual(
            (got["id"], got["name"], got["tracks"]), ("liked", "Liked songs", [{"dir": a["dir"], "path": one}])
        )
        # liked on the phone since: newest liked first, the song only here kept; a rename is ignored
        newer = int(self.lists.get("liked").updated) + 10
        self.http.put(
            "/phone/playlists",
            headers=auth,
            json={
                "playlists": [
                    {
                        "id": "liked",
                        "name": "Hearts",
                        "updated": newer,
                        "tracks": [{"dir": a["dir"], "path": two}, {"dir": a["dir"], "path": one}],
                        "marks": [{"dir": a["dir"], "path": two, "liked": True, "at": newer}],
                    }
                ]
            },
        )
        self.assertEqual(
            (self.lists.get("liked").name, self.lists.liked()), ("Liked songs", [rel(two), rel(one), here])
        )
        # liked here and on the phone between two syncs: both kept, song by song
        self.lists.like(rel(one), False)
        self.lists.like(rel(one))  # liked again here, after the phone's list
        at = int(time.time()) + 50
        back = self.http.put(
            "/phone/playlists",
            headers=auth,
            json={
                "playlists": [
                    {
                        "id": "liked",
                        "updated": at,
                        "tracks": [{"dir": a["dir"], "path": two}],
                        "marks": [{"dir": a["dir"], "path": two, "liked": True, "at": at}],
                    }
                ]
            },
        ).json()["playlists"][0]
        self.assertEqual(self.lists.liked(), [rel(two), rel(one), here], "both likes kept, newest first")
        self.assertEqual([t["path"] for t in back["tracks"]], [two, one])
        self.assertIn({"dir": a["dir"], "path": two, "liked": True, "at": at}, back["marks"])
        # unliked on the phone after: it goes here too, and stays gone when the phone's next list leaves it out
        self.http.put(
            "/phone/playlists",
            headers=auth,
            json={
                "playlists": [
                    {
                        "id": "liked",
                        "updated": at + 1,
                        "tracks": [{"dir": a["dir"], "path": one}],
                        "marks": [{"dir": a["dir"], "path": two, "liked": False, "at": at + 1}],
                    }
                ]
            },
        )
        self.assertEqual(self.lists.liked(), [rel(one), here])
        # an older unlike from the phone doesn't undo a newer like here
        self.lists.like(rel(two))
        self.http.put(
            "/phone/playlists",
            headers=auth,
            json={
                "playlists": [
                    {
                        "id": "liked",
                        "updated": 5,
                        "tracks": [],
                        "marks": [{"dir": a["dir"], "path": two, "liked": False, "at": 5}],
                    }
                ]
            },
        )
        self.assertEqual(self.lists.liked()[0], rel(two))
        # never deleted by the phone
        self.http.put(
            "/phone/playlists",
            headers=auth,
            json={"playlists": [{"id": "liked", "deleted": True, "updated": newer + 100}]},
        )
        self.assertEqual(self.lists.liked(), [rel(two), rel(one), here])

    def test_five_wrong_codes_make_a_new_one(self):
        first = self.link.code
        wrong = "999999" if first != "999999" else "888888"
        for _ in range(5):
            self.http.post("/phone/pair", json={"code": wrong, "device": "x"})
        self.assertNotEqual(self.link.code, first)
        self.assertEqual(self.events[-1]["event"], "code")


class Api(Base):
    def test_one_album_that_cant_be_made_doesnt_stop_the_rest(self):
        from fastapi.testclient import TestClient
        from libmn.gui.phonelink import PhoneLink
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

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
        self.album("Good/One", [(1, "One")])
        self.album("Bad/Two", [(1, "Two")])
        self.album("Good/Three", [(1, "Three")])
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        core._link = PhoneLink(core.broadcast, phone.Pairings(base / "phones.json"), advertise=False)
        http = TestClient(create_app(core, token="t"))
        http.get("/?token=t")
        make = phone.make

        def failing(album, **kw):
            if album.folder == "Bad/Two":
                raise phone.PhoneError("01 Two.flac can't be converted (damaged)")
            return make(album, **kw)

        try:
            with mock.patch.object(phone, "make", failing):
                job = http.post(
                    "/api/phone/send", json={"folders": ["Good/One", "Bad/Two", "Good/Three"], "format": "original"}
                ).json()["job_id"]
                for _ in range(200):
                    j = http.get(f"/api/jobs/{job}").json()
                    if j["state"] in ("done", "failed"):
                        break
                    time.sleep(0.05)
            self.assertEqual(j["state"], "done", j.get("error"))
            self.assertEqual(j["result"]["albums"], 2)
            self.assertEqual(
                [(f["folder"], f["reason"]) for f in j["result"]["failed"]],
                [("Bad/Two", "01 Two.flac can't be converted (damaged)")],
            )
            self.assertEqual(sorted(a["folder"] for a in core.phone_status()["offer"]), ["Good/One", "Good/Three"])
            self.assertNotIn("Bad/Two", core.link().on_phone.albums(), "not left as if it were on the phone")
        finally:
            http.close()
            core.shutdown()

    def test_estimate_and_send_from_the_app(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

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
        self.album("Test Artist/Test Album", [(1, "One")], cover=jpeg())
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        from libmn.gui.phonelink import PhoneLink

        core._link = PhoneLink(core.broadcast, phone.Pairings(base / "phones.json"), advertise=False)
        http = TestClient(create_app(core, token="t"))
        http.get("/?token=t")
        try:
            est = http.post("/api/phone/estimate", json={"folders": ["Test Artist/Test Album"]}).json()
            self.assertEqual([f["id"] for f in est["formats"]], list(phone.FORMATS))
            self.assertTrue(est["available"]["original"])
            job = http.post(
                "/api/phone/send", json={"folders": ["Test Artist/Test Album"], "format": "original"}
            ).json()["job_id"]
            for _ in range(100):
                j = http.get(f"/api/jobs/{job}").json()
                if j["state"] in ("done", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual(j["state"], "done", j.get("error"))
            self.assertEqual(len(core.phone_status()["offer"]), 1)
            self.assertEqual(list(core.link().on_phone.albums()), ["Test Artist/Test Album"], "kept: On my phone")
            status = http.post("/api/phone/remove", json={"folders": ["Test Artist/Test Album"]}).json()
            self.assertEqual(status["offer"], [])
            self.assertEqual(core.link().on_phone.removals(), ["Test Artist/Test Album"], "the phone deletes its copy")
            self.assertEqual(http.post("/api/phone/send", json={"folders": [], "format": "original"}).status_code, 400)
        finally:
            http.close()
            core.shutdown()

    def test_a_new_send_goes_first_and_is_offered_before_the_rest(self):
        from libmn.gui.phonelink import PhoneLink
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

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
        self.album("Old/One", [(1, "One")])
        self.album("New/Two", [(1, "Two")])
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        core._link = PhoneLink(core.broadcast, phone.Pairings(base / "phones.json"), advertise=False)
        events = []
        progress = core.jobs.progress
        core.jobs.progress = lambda job: (
            lambda e: (
                events.append({**e, "offer": sorted(a.folder for a in core.link().offer.values())}),
                progress(job)(e),
            )
        )

        def wait(job):
            for _ in range(200):
                j = core.jobs.get(job)
                if j.state not in ("queued", "running"):
                    return j
                time.sleep(0.05)
            self.fail("job didn't end")

        try:
            self.assertEqual(wait(core._offer_job({"Old/One": "original"})).state, "done")
            events.clear()
            self.assertEqual(wait(core._offer_job({"New/Two": "original"})).state, "done")
            making = [e["folder"] for e in events if e.get("step") == "making"]
            self.assertEqual(making, ["New/Two", "Old/One"], "the new album first")
            ready = [e for e in events if e.get("step") == "ready"]
            self.assertEqual(len(ready), 1)
            self.assertIn("New/Two", ready[0]["offer"], "offered before the rest is checked")
            self.assertEqual(sorted(a["folder"] for a in core.phone_status()["offer"]), ["New/Two", "Old/One"])
        finally:
            core.shutdown()

    def test_albums_convert_in_the_order_picked(self):
        from libmn.gui.phonelink import PhoneLink
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        base = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"LIBMN_CACHE": str(base / "c"), "LIBMN_DATA": str(base / "d")})
        env.start()
        self.addCleanup(env.stop)
        self.album("A/One", [(1, "One")])
        self.album("B/Two", [(1, "Two")])
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        core._link = PhoneLink(core.broadcast, phone.Pairings(base / "phones.json"), advertise=False)
        core.link().on_phone.add({"A/One": "original", "B/Two": "original"})  # listed before, in the other order
        core.link().on_phone.drop(["A/One", "B/Two"])
        core.link().on_phone.add({"A/One": "original"})
        making = []
        progress = core.jobs.progress
        core.jobs.progress = lambda job: (
            lambda e: (making.append(e["folder"]) if e.get("step") == "making" else None, progress(job)(e))
        )
        try:
            job = core.phone_send(["B/Two", "A/One"], "original")["job_id"]
            for _ in range(200):
                if core.jobs.get(job).state not in ("queued", "running"):
                    break
                time.sleep(0.05)
            self.assertEqual(making, ["B/Two", "A/One"])
        finally:
            core.shutdown()

    def test_a_send_drops_a_re_offer_waiting(self):
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        base = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"LIBMN_CACHE": str(base / "c"), "LIBMN_DATA": str(base / "d")})
        env.start()
        self.addCleanup(env.stop)
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        from libmn.gui.phonelink import PhoneLink

        core._link = PhoneLink(core.broadcast, phone.Pairings(base / "phones.json"), advertise=False)
        try:
            with core._offering:  # a send already running
                again = core._offer_job({})
                core._offer_job({"X/Y": "original"})
                self.assertTrue(core.jobs.get(again).cancelled())
            for _ in range(100):
                if core.jobs.get(again).state == "cancelled":
                    break
                time.sleep(0.05)
            self.assertEqual(core.jobs.get(again).state, "cancelled", "ends without converting anything")
        finally:
            core.shutdown()


class PruneKeeps(unittest.TestCase):
    def test_the_albums_on_the_phone_stay_in_the_cache(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LIBMN_CACHE": tmp}):
            d = phone.cache_dir() / "ab"
            d.mkdir(parents=True)
            old, new = d / "old.m4a", d / "new.m4a"
            old.write_bytes(b"x" * 100)
            new.write_bytes(b"x" * 100)
            os.utime(old, (1, 1))
            phone.prune_cache(150, keep=[str(old)])
            self.assertTrue(old.is_file(), "on the phone: kept though oldest")
            self.assertFalse(new.is_file())


class Merge(unittest.TestCase):
    def test_songs_only_on_the_computer_keep_their_place(self):
        m = phonesync.merge_tracks
        self.assertEqual(m(["a", "x", "b"], ["b", "a"], {"a", "b"}), ["b", "a", "x"])
        self.assertEqual(m(["x", "a", "b"], ["a", "b"], {"a", "b"}), ["x", "a", "b"], "a song first stays first")
        self.assertEqual(m(["a", "x", "y", "b"], ["a"], {"a", "b"}), ["a", "x", "y"], "b was taken off on the phone")
        self.assertEqual(m(["a"], ["a", "c"], {"a", "c"}), ["a", "c"], "c added on the phone")


if __name__ == "__main__":
    unittest.main()


class OfferLabels(unittest.TestCase):
    def test_the_verdict_and_the_source_go_to_the_phone(self):
        from libmn import phone

        a = phone.SendAlbum("x", "A/B", "A", "B", "A/B", "original")
        self.assertNotIn("verdict", a.offer())
        a.verdict = {"verdict": "lossless", "hires": True, "detail": "genuine hi-res"}
        a.origin = {
            "source": "vinyl",
            "label": "Vinyl",
            "how": "recorded with flacmn",
            "date": "2026-10-30",
            "cleaned": True,
        }
        o = a.offer()
        self.assertEqual(o["verdict"]["hires"], True)
        self.assertEqual(
            o["origin"], {"source": "vinyl", "label": "Vinyl", "how": "recorded with flacmn", "date": "2026-10-30"}
        )
        a.origin = {"mismatch": "no"}
        self.assertNotIn("origin", a.offer())
