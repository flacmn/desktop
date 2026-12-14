"""Send to Phone over a cable, against a stand-in iPhone (tests/fake_iphone.py)."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import iphone, phone, phonesync
from tests.fake_iphone import FakeIPhone, have_openssl
from tests.test_health import Base, jpeg

NEED = unittest.skipUnless(have_openssl(), "openssl required for the stand-in iPhone's certificate")


@NEED
class Cable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.phone = FakeIPhone(Path(self.tmp.name))
        env = mock.patch.dict(os.environ, self.phone.env())
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.phone.close)
        self.addCleanup(self.tmp.cleanup)

    def test_lists_the_phone_and_opens_flacmns_folder_through_tls(self):
        [d] = iphone.devices()
        p, afc = iphone.open_folder(d)
        self.assertEqual(p.name, "Sam's iPhone")
        afc.makedirs("/Documents/From flacmn/A/B")
        afc.write("/Documents/From flacmn/A/B/x.txt", b"hello")
        self.assertEqual(afc.read("/Documents/From flacmn/A/B/x.txt"), b"hello")
        self.assertEqual(afc.size("/Documents/From flacmn/A/B/x.txt"), 5)
        self.assertIsNone(afc.size("/Documents/nothing"))
        self.assertEqual(afc.listdir("/Documents/From flacmn/A"), ["B"])
        self.assertEqual(afc.free(), 500000000)
        afc.close()

    def test_untrusted_and_no_flacmn_are_said_plainly(self):
        self.phone.trusted = False
        with self.assertRaisesRegex(iphone.CableError, "Trust"):
            iphone.open_folder(iphone.devices()[0])
        self.phone.trusted, self.phone.flacmn = True, False
        with self.assertRaisesRegex(iphone.CableError, "flacmn isn't on this iPhone"):
            iphone.open_folder(iphone.devices()[0])

    def test_no_usb_service_means_no_phones(self):
        with mock.patch.dict(os.environ, {"LIBMN_USBMUXD": "/nonexistent/usbmuxd"}):
            self.assertEqual(iphone.devices(), [])


@NEED
class CableSend(Base):
    def setUp(self):
        super().setUp()
        from libmn.gui.phonelink import PhoneLink
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests.test_health import FakeMB

        base = Path(self.tmp.name)
        self.container = base / "container"
        self.container.mkdir()
        self.phone = FakeIPhone(self.container)
        self.addCleanup(self.phone.close)
        env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "c.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "d"),
                **self.phone.env(),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.album("Test Artist/One", [(1, "Uno"), (2, "Dos")], cover=jpeg())
        self.album("Test Artist/Two", [(1, "Tres")])
        self.core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        self.addCleanup(self.core.shutdown)
        self.core._link = PhoneLink(
            self.core.broadcast,
            phone.Pairings(base / "phones.json"),
            advertise=False,
            on_phone=phonesync.OnPhone(base / "on-phone.json"),
        )

    def wait(self, job):
        for _ in range(400):
            j = self.core.jobs.get(job)
            if j.state not in ("queued", "running"):
                return j
            time.sleep(0.05)
        self.fail("the job didn't end")

    def received(self):
        top = self.container / "Documents" / "From flacmn"
        return sorted(p.relative_to(top).as_posix() for p in top.rglob("*") if p.is_file()) if top.exists() else []

    def test_both_albums_copied_whole_with_hashes_and_on_my_phone(self):
        self.assertEqual(self.core.iphone_status()["devices"][0]["name"], "Sam's iPhone")
        job = self.core.iphone_send(["Test Artist/One", "Test Artist/Two"], "original", "SER1")["job_id"]
        j = self.wait(job)
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(j.result["albums"], 2)
        one = self.core._link.on_phone.albums()["Test Artist/One"]["dir"]
        files = self.received()
        self.assertIn(f"{one}/.flacmn-sha256.json", files)
        self.assertFalse([f for f in files if f.endswith(".part")])
        songs = [f for f in files if f.startswith(f"{one}/") and f.endswith(".flac")]
        self.assertEqual(len(songs), 2)
        hashes = json.loads((self.container / "Documents/From flacmn" / one / ".flacmn-sha256.json").read_text())
        self.assertEqual(sorted(hashes), sorted(Path(s).name for s in songs) + ["cover.jpg"])

        writes = self.phone.writes  # sent again: nothing copied but the small hash file
        j = self.wait(self.core.iphone_send(["Test Artist/One"], "original", "SER1")["job_id"])
        self.assertEqual(j.state, "done", j.error)
        self.assertLessEqual(self.phone.writes - writes, 1)

    def test_stop_keeps_the_album_copied_and_takes_off_the_half_one(self):
        job = {}
        self.phone.stop_after_writes = 4  # one: 2 songs + cover + hashes; then into the second album
        self.phone.on_stop = lambda: self.core.jobs.cancel(job["id"])
        job["id"] = self.core.iphone_send(["Test Artist/One", "Test Artist/Two"], "original", "SER1")["job_id"]
        j = self.wait(job["id"])
        self.assertIn(j.state, ("stopped", "cancelled"))
        files = self.received()
        on = self.core._link.on_phone.albums()
        one = on["Test Artist/One"]["dir"]
        self.assertTrue(any(f.startswith(f"{one}/") for f in files))
        self.assertFalse(any("[Two]" in f for f in files), files)
        self.assertIn("Test Artist/One", on)
        self.assertNotIn("Test Artist/Two", on)
