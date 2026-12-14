"""The phone link, library listing, job cancelling, Bonjour addresses, settings file, rip clean-up and CD burn cancel."""

import http.client
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import binaries, integrity, library_index, phone, phonesync, playlists, tagging
from libmn.names import folder_component
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC
from tests.test_health import Base, jpeg
from tests.test_integrity import make_flac

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")


def id3_prefixed(path: Path) -> None:
    """Put an ID3v2 tag in front of a FLAC's fLaC, as some taggers do."""
    from mutagen.id3 import ID3, TIT2
    import io

    tag = ID3()
    tag.add(TIT2(encoding=3, text="tagged by something else"))
    buf = io.BytesIO()
    tag.save(buf)
    path.write_bytes(buf.getvalue() + path.read_bytes())


class Link(Base):
    """The phone link as receive.dart talks to it."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from libmn.gui.phonelink import PhoneLink

        base = Path(self.tmp.name)
        self.lists = playlists.Store(base / "playlists.json")
        self.link = PhoneLink(
            lambda e: None,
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
        token = self.http.post("/phone/pair", json={"code": self.link.code, "device": "Sam's iPhone"}).json()["token"]
        self.auth = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.http.close()
        super().tearDown()

    def offer(self):
        album = phone.make(phone.plan_album(self.root, "Test Artist/Test Album", "original"))
        self.link.on_phone.add({album.folder: "original"})
        self.link.on_phone.made(album.folder, album.dir)
        self.link.set_offer([album])
        return self.http.get("/phone/albums", headers=self.auth).json()["albums"][0]

    def test_an_album_sent_again_after_it_was_removed_on_the_phone_stays_on_offer(self):
        a = self.offer()
        self.http.post("/phone/have", json={"albums": [], "removed": [a["dir"]]}, headers=self.auth)
        self.assertEqual(self.link.on_phone.albums(), {}, "taken off on the phone: off here too")
        self.offer()  # the owner sends it again
        # the phone repeats its removal for 30 days, before it has received the album again
        self.http.post("/phone/have", json={"albums": [], "removed": [a["dir"]]}, headers=self.auth)
        self.assertEqual(list(self.link.on_phone.albums()), ["Test Artist/Test Album"], "the old report isn't news")
        self.assertEqual(len(self.http.get("/phone/albums", headers=self.auth).json()["albums"]), 1)
        # received, then removed on the phone again: heard again
        self.http.post(
            "/phone/have", json={"albums": [{"dir": a["dir"], "size": 1}], "removed": [a["dir"]]}, headers=self.auth
        )
        self.assertEqual(list(self.link.on_phone.albums()), ["Test Artist/Test Album"], "it holds it: not removed")
        self.http.post("/phone/have", json={"albums": [], "removed": [a["dir"]]}, headers=self.auth)
        self.assertEqual(self.link.on_phone.albums(), {})

    def test_the_sync_waits_for_the_offer_at_start_up(self):
        a = self.offer()
        song = next(f["path"] for f in a["files"] if f["path"].endswith(".flac"))
        offered = list(self.link.offer.values())
        self.link.set_offer([])
        self.link.preparing()  # start-up: the offer is being made again
        threading.Timer(0.3, self.link.set_offer, [offered]).start()
        r = self.http.post(
            "/phone/plays", json={"plays": [{"dir": a["dir"], "path": song, "at": 1792000000}]}, headers=self.auth
        )
        self.assertEqual(r.json(), {"added": 1}, "not dropped against an empty offer (the phone marks them sent)")
        self.link.preparing()
        with mock.patch("libmn.gui.phonelink.READY_WAIT", 0.1):
            r = self.http.put("/phone/playlists", json={"playlists": []}, headers=self.auth)
        self.assertEqual(r.status_code, 503, "never an empty answer the phone would empty its playlists with")

    def test_a_playlist_deleted_here_is_not_made_again_by_the_phone(self):
        a = self.offer()
        song = next(f["path"] for f in a["files"] if f["path"].endswith(".flac"))
        pl = self.lists.create("Late night", [f"Test Artist/Test Album/{song}"])
        self.lists.delete(pl.id)
        back = self.http.put(
            "/phone/playlists",
            headers=self.auth,
            json={
                "playlists": [
                    {
                        "id": pl.id,
                        "name": "Late night",
                        "updated": int(time.time()),
                        "tracks": [{"dir": a["dir"], "path": song}],
                    }
                ]
            },
        )
        self.assertEqual([p["id"] for p in back.json()["playlists"]], ["liked"])
        self.assertEqual([p.id for p in self.lists.all()], ["liked"], "the phone then drops it, as the protocol says")

    def test_a_file_fetched_twice_counts_once(self):
        a = self.offer()
        f = next(f for f in a["files"] if f["path"].endswith(".flac"))
        for _ in range(2):
            self.http.get("/phone/file", params={"album": a["id"], "path": f["path"]}, headers=self.auth)
        self.http.get(
            "/phone/file", params={"album": a["id"], "path": f["path"]}, headers={**self.auth, "Range": "bytes=10-"}
        )
        self.assertEqual(self.link.status()["offer"][0]["sent"], f["size"])

    def test_stop_keeps_an_album_the_phone_has_whole_and_takes_back_one_half_sent(self):
        whole = self.offer()
        for f in whole["files"]:
            self.http.get("/phone/file", params={"album": whole["id"], "path": f["path"]}, headers=self.auth)
        self.album("Test Artist/Second", [(1, "Uno")])
        half = phone.make(phone.plan_album(self.root, "Test Artist/Second", "original"))
        self.link.on_phone.add({half.folder: "original"})
        self.link.on_phone.made(half.folder, half.dir)
        self.link.set_offer([*self.link.offer.values(), half])
        first = half.files[0].path
        self.http.get(
            "/phone/file", params={"album": half.id, "path": first}, headers={**self.auth, "Range": "bytes=10-"}
        )

        self.link.stop_albums([half.folder])
        self.link.on_phone.drop([half.folder])
        listed = self.http.get("/phone/albums", headers=self.auth).json()
        self.assertEqual([a["id"] for a in listed["albums"]], [whole["id"]], "the whole album stays")
        self.assertIn(half.dir, listed["remove"], "what came of the stopped one is deleted on the phone")
        late = self.http.get("/phone/file", params={"album": half.id, "path": first}, headers=self.auth)
        self.assertEqual(late.status_code, 410, "the phone skips it and goes on")

        self.link.set_offer([*self.link.offer.values(), half])  # sent again
        again = self.http.get("/phone/file", params={"album": half.id, "path": first}, headers=self.auth)
        self.assertEqual(again.status_code, 200)


class OnPhoneDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.on = phonesync.OnPhone(Path(self.tmp.name) / "on-phone.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_new_folder_on_the_phone_takes_the_old_one_off(self):
        self.on.add({"A/B": "original"})
        self.on.made("A/B", "A/Old title")
        self.on.made("A/B", "A/New title")  # the title fixed in Edit tags
        self.assertEqual(self.on.removals(), ["A/Old title"], "else the album shows twice on the phone")
        self.on.made("A/B", "A/new title")
        self.assertEqual(self.on.removals(), ["A/Old title"], "case only: the same folder on the phone, kept")

    def test_a_removal_made_while_the_album_was_being_made_stands(self):
        self.on.add({"A/B": "original"})
        self.on.made("A/B", "A/B")
        self.on.drop(["A/B"])
        self.on.made("A/B", "A/B")  # the offer job finishing afterwards
        self.assertEqual((self.on.albums(), self.on.removals()), ({}, ["A/B"]))


class LinkPort(unittest.TestCase):
    def test_the_port_is_the_same_after_a_stop_with_connections_open(self):
        from libmn.gui.phonelink import PhoneLink

        with tempfile.TemporaryDirectory() as d:
            pairings = phone.Pairings(Path(d) / "phones.json")
            link = PhoneLink(lambda e: None, pairings, advertise=False)
            port = link.start()["port"]
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)  # a phone keeping its connection
            conn.request("GET", "/phone/albums")
            conn.getresponse().read()
            link.stop()
            conn.close()
            again = PhoneLink(lambda e: None, pairings, advertise=False)
            try:
                self.assertEqual(again.start()["port"], port, "an address typed on the phone keeps working")
            finally:
                again.stop()


class PhoneNames(Base):
    def test_a_backslash_in_a_file_name_does_not_lose_the_album_on_the_phone(self):
        if sys.platform == "win32":
            self.skipTest("Windows has no backslashes in names")
        folder = self.album("Test Artist/Test Album", [(1, "One")])
        (folder / "01 - One.flac").rename(folder / "01 - AC\\DC.flac")
        a = phone.plan_album(self.root, "Test Artist/Test Album", "original")
        self.assertEqual([f.path for f in a.files], ["01 - AC_DC.flac"], "receive.dart refuses any path with a \\")

    def test_an_album_titled_with_dots_only_still_has_a_folder(self):
        self.album("Test Artist/Dots", [(1, "One")], album="...")
        self.assertEqual(phone.plan_album(self.root, "Test Artist/Dots", "original").dir, "Test Artist/Unknown album")


@NEED
class Library(Base):
    def test_songs_loose_in_the_library_folder_dont_stop_the_scan(self):
        self.album("Test Artist/Test Album", [(1, "One")])
        self.album("", [(1, "Loose")])
        index = library_index.scan(self.root, cache=Path(self.tmp.name) / "index.json")
        self.assertEqual(sorted(a.folder for a in index.albums), [".", "Test Artist/Test Album"])

    def test_a_track_total_written_as_12_of_12_is_read(self):
        folder = self.album("Test Artist/Test Album", [(1, "One")])
        from mutagen.flac import FLAC

        f = FLAC(folder / "01 - One.flac")
        f["TRACKTOTAL"], f["DISCTOTAL"] = "12/12", " 2"
        f.save()
        t = tagging.read_track(folder / "01 - One.flac")
        self.assertEqual((t.get("error"), t["tracktotal"], t["disctotal"]), (None, 12, 2))

    def test_a_flac_with_an_id3_tag_in_front_is_not_damaged(self):
        f = self.root / "A" / "B" / "01.flac"
        make_flac(f)
        id3_prefixed(f)
        self.assertEqual(integrity.test_file(f), (integrity.OK, ""))
        data = bytearray(f.read_bytes())
        data[len(data) // 2] ^= 0xFF
        f.write_bytes(bytes(data))
        self.assertEqual(integrity.test_file(f)[0], integrity.DAMAGED, "damage under an ID3 tag still shows")

    def test_a_flac_tagged_only_with_id3_is_read_and_health_check_says_retag(self):
        from mutagen.id3 import ID3, TALB, TIT2, TPE1
        import io
        from libmn import health

        f = self.root / "A" / "B" / "01.flac"
        make_flac(f)
        tag = ID3()
        for frame in (
            TIT2(encoding=3, text="One"),
            TPE1(encoding=3, text="Ada Quill"),
            TALB(encoding=3, text="Silver"),
        ):
            tag.add(frame)
        buf = io.BytesIO()
        tag.save(buf)
        f.write_bytes(buf.getvalue() + f.read_bytes())
        t = tagging.read_track(f)
        self.assertEqual(
            (t.get("error"), t["title"], t["artist"], t["album"], t["format"]),
            (None, "One", "Ada Quill", "Silver", "FLAC"),
        )
        self.assertTrue(t["id3_only"])
        h = health.read_album(self.root, f.parent, [f])
        self.assertTrue(any("with ID3 tags only" in x.text and "Edit tags" in x.text for x in h.findings))
        self.assertEqual(library_index.read_album(self.root, f.parent, [f]).album, "Silver", "it sorts and shows")


class Cancel(unittest.TestCase):
    """Cancel stops ffmpeg mid-file (a slow stand-in here), not when the file is done."""

    def slow(self, d: Path) -> list:
        fake = d / "slow.sh"
        fake.write_text("#!/bin/sh\nsleep 30\n")
        fake.chmod(0o755)
        return [str(fake)]

    def setUp(self):
        if sys.platform == "win32":
            self.skipTest("a shell script stands in for ffmpeg")

    def test_converting_for_the_phone_stops_mid_file(self):
        from libmn.events import Cancelled

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(d) / "cache")}):
            src = Path(d) / "01.flac"
            make_flac(src)
            f = phone.SendFile("01.m4a", str(src), "aac", 0, 0)
            album = phone.SendAlbum("id", "A/T", "A", "T", "A/T", "small", [f])
            started = time.monotonic()
            with (
                mock.patch.object(phone, "_command", lambda *_a: self.slow(Path(d))),
                mock.patch.object(phone, "_cache_path", lambda *_a: Path(d) / "cache" / "x.m4a"),
            ):
                with self.assertRaises(Cancelled):
                    phone.make(album, workers=1, cancel=lambda: time.monotonic() - started > 0.5)
            self.assertLess(time.monotonic() - started, 5)
            self.assertEqual(list((Path(d) / "cache").glob("*.part*")), [], "no half-made file is left")

    def test_decoding_for_a_burn_stops_mid_song(self):
        from types import SimpleNamespace
        from libmn.cd import burn
        from libmn.events import Cancelled

        with tempfile.TemporaryDirectory() as d:
            plan = SimpleNamespace(
                tracks=[SimpleNamespace(missing=False, title="One", rel="A/01.flac")], disc_tracks=lambda: [1]
            )
            started = time.monotonic()
            with mock.patch.object(burn, "_decode_command", lambda *_a: self.slow(Path(d))):
                with self.assertRaises(Cancelled):
                    burn.prepare(plan, Path(d) / "work", cancel=lambda: time.monotonic() - started > 0.5)
            self.assertLess(time.monotonic() - started, 5)


class BonjourAddresses(unittest.TestCase):
    """After a move to another network the phone link says its new addresses over Bonjour (a stand-in Zeroconf here:
    a real network change isn't made in a test)."""

    def test_new_addresses_are_registered_again(self):
        import types
        from libmn.gui import phonelink

        registered, closed = [], []

        class FakeZeroconf:
            def register_service(self, info, allow_name_change=False):
                registered.append(info.addresses)

            def unregister_all_services(self):
                pass

            def close(self):
                closed.append(True)

        fake = types.SimpleNamespace(
            Zeroconf=FakeZeroconf, ServiceInfo=lambda *a, addresses, **kw: types.SimpleNamespace(addresses=addresses)
        )
        events = []
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(sys.modules, {"zeroconf": fake}):
            link = phonelink.PhoneLink(events.append, phone.Pairings(Path(d) / "phones.json"))
            link._server, link.port = object(), 5000  # running, without a real server
            with mock.patch.object(phonelink, "lan_addresses", return_value=["192.168.1.20"]):
                link._register()
                self.assertFalse(link.refresh_addresses(), "the same network: nothing to do")
            with mock.patch.object(phonelink, "lan_addresses", return_value=["10.0.0.7"]):
                self.assertTrue(link.refresh_addresses())
            self.assertEqual(registered, [[b"\xc0\xa8\x01\x14"], [b"\n\x00\x00\x07"]])
            self.assertEqual(closed, [True], "the old registration is closed first")
            self.assertEqual(events[-1], {"type": "phone", "event": "addresses", "addresses": ["10.0.0.7"]})
            link._server = None
            link.stop()


class Names(unittest.TestCase):
    def test_long_names_fit_in_255_bytes(self):
        name = folder_component("あ" * 150)
        self.assertLessEqual(len(name.encode("utf-8")), 200)
        self.assertEqual(set(name), {"あ"}, "cut on a whole character")
        self.assertEqual(folder_component("Kind of Blue"), "Kind of Blue")
        self.assertEqual(folder_component("x" * 160), "x" * 150, "ASCII as before")


class SettingsFile(unittest.TestCase):
    def test_values_of_the_wrong_type_keep_their_defaults(self):
        import json
        from libmn.gui.settings import Settings

        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "gui": {
                            "library": None,
                            "opened": None,
                            "idle_scope": "30",
                            "send_budget_gb": None,
                            "cd_offset": 6,
                        }
                    }
                )
            )
            with mock.patch.dict(os.environ, {"LIBMN_CONFIG": str(cfg), "LIBMN_LIBRARY": ""}):
                s = Settings.load()
        self.assertEqual((s.library, s.opened, s.cd_offset), ("", [], 6))
        self.assertFalse(hasattr(s, "idle_scope"), "a setting dropped from the app is read and ignored")


@NEED
class RipCleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.library = self.tmp / "Music"
        self.library.mkdir()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_a_rip_that_fails_after_tagging_leaves_nothing_behind(self):
        from libmn.cd import rip
        from libmn.cd.drive import ImageDrive
        from tests.test_cd import disc, meta_for

        cue, _, _ = disc(self.tmp, lengths=(80, 80))
        drive = ImageDrive(cue)
        with mock.patch.object(rip, "_extra_tags", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                rip.rip(drive, self.library, meta_for(drive.read_toc()), flush=0)
        self.assertEqual(list(self.library.rglob("*")), [], "no tagged tracks without their rip.log")

    def test_a_failed_encode_leaves_no_half_file(self):
        if sys.platform == "win32":
            self.skipTest("a shell script stands in for flac")
        from libmn.cd import rip

        fake = self.tmp / "flac"
        fake.write_text(
            '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = -o ]; then echo half > "$2"; fi; shift; done\nexit 1\n'
        )
        fake.chmod(0o755)
        raw, out = self.tmp / "t.raw", self.library / ".libmn-rip-01.flac"
        raw.write_bytes(bytes(4 * 588))
        with mock.patch.object(binaries, "flac", return_value=str(fake)):
            with self.assertRaises(rip.RipError):
                rip.encode_flac(raw, out)
        self.assertFalse(out.exists())


class BurnCancel(unittest.TestCase):
    def test_stopping_a_burn_is_a_cancel_not_a_failure(self):
        if sys.platform == "win32":
            self.skipTest("a shell script stands in for cdrdao")
        from libmn.cd import burn
        from libmn.events import Cancelled

        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "cdrdao"
            fake.write_text("#!/bin/sh\nwhile true; do echo 'Wrote 1 of 600 MB'; sleep 0.05; done\n")
            fake.chmod(0o755)
            (Path(d) / "disc.toc").write_text("CD_DA\n")
            prepared = burn.Prepared(d, str(Path(d) / "disc.toc"), [], 0, {})
            b = burn.CdrdaoBurner()
            with mock.patch.object(b, "exe", return_value=str(fake)):
                with self.assertRaises(Cancelled):
                    b.burn(prepared, cancel=lambda: True)


class OfferJob(Base):
    def test_an_album_removed_while_it_is_being_made_is_not_offered_again(self):
        from libmn.gui.phonelink import PhoneLink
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
        self.album("Test Artist/Test Album", [(1, "One")], cover=jpeg())
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        self.addCleanup(core.shutdown)
        core._link = PhoneLink(
            core.broadcast,
            phone.Pairings(base / "phones.json"),
            advertise=False,
            on_phone=phonesync.OnPhone(base / "on-phone.json"),
        )
        core._link.on_phone.add({"Test Artist/Test Album": "original"})  # on the phone from an earlier send
        core._link.on_phone.made("Test Artist/Test Album", "Test Artist/Test Album")
        real = phone.make

        def slow_make(album, **kw):
            out = real(album, **kw)
            core.phone_remove([album.folder])  # the owner presses Remove meanwhile
            return out

        with mock.patch.object(phone, "make", slow_make):
            job = core.phone_send(["Test Artist/Test Album"], "original")["job_id"]
            for _ in range(200):
                if core.jobs.get(job).state in ("done", "failed"):
                    break
                time.sleep(0.05)
        self.assertEqual(core.jobs.get(job).state, "done", core.jobs.get(job).error)
        self.assertEqual(core.link().offer, {}, "not offered again")
        self.assertEqual(core.link().on_phone.removals(), ["Test Artist/Test Album"], "and the phone still deletes it")


if __name__ == "__main__":
    unittest.main()


class StopSend(Base):
    def test_stop_mid_conversion_takes_the_album_off_and_ends_the_job(self):
        from libmn.gui.phonelink import PhoneLink
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests.test_health import FakeMB

        base = Path(self.tmp.name)
        env = mock.patch.dict(
            os.environ,
            {"LIBMN_CONFIG": str(base / "c.json"), "LIBMN_CACHE": str(base / "cache"), "LIBMN_DATA": str(base / "d")},
        )
        env.start()
        self.addCleanup(env.stop)
        self.album("Test Artist/Test Album", [(1, "One")], cover=jpeg())
        core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        self.addCleanup(core.shutdown)
        core._link = PhoneLink(
            core.broadcast,
            phone.Pairings(base / "phones.json"),
            advertise=False,
            on_phone=phonesync.OnPhone(base / "on-phone.json"),
        )
        started, release = threading.Event(), threading.Event()
        real = phone.make

        def slow_make(album, **kw):
            started.set()
            release.wait(5)
            return real(album, **kw)

        with mock.patch.object(phone, "make", slow_make):
            job = core.phone_send(["Test Artist/Test Album"], "original")["job_id"]
            self.assertTrue(started.wait(5))
            out = core.phone_stop_send(["Test Artist/Test Album"])
            release.set()
            for _ in range(200):
                if core.jobs.get(job).state not in ("queued", "running"):
                    break
                time.sleep(0.05)
        self.assertEqual(out["stopped"], ["Test Artist/Test Album"])
        self.assertEqual(core._link.on_phone.albums(), {})
        self.assertEqual(core._link.offer, {})
        self.assertIn(core.jobs.get(job).state, ("cancelled", "stopped"))


class Quitting(unittest.TestCase):
    def test_closing_the_window_cancels_jobs_and_ends_without_waiting_for_them(self):
        from types import SimpleNamespace

        from libmn.gui import app as gui_app

        release = threading.Event()
        cancelled = []
        job = SimpleNamespace(state="running")
        core = SimpleNamespace(
            jobs=SimpleNamespace(jobs={"j1": job}, cancel=lambda i: cancelled.append(i)),
            shutdown=lambda: release.wait(30),  # something that would hang
        )
        server = SimpleNamespace(config=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(core=core))))
        start = time.monotonic()
        with mock.patch.object(gui_app.os, "_exit") as exit_:
            gui_app.quit_now(server, wait=0.3)
        release.set()
        self.assertLess(time.monotonic() - start, 2)
        exit_.assert_called_once_with(0)
        self.assertEqual(cancelled, ["j1"])
