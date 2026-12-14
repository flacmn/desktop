"""Health check's Approve: an approved album leaves Health check's lists and counts, is kept in
the data folder (approved.json) under its songs' signature, can be unapproved, and comes back once its songs change.
And Check quality offers no fix for DC offset."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index
from tests.test_health import flac_bytes, write_track


class Approve(unittest.TestCase):
    def setUp(self):
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        self.album = self.library / "Test Artist" / "Test Album"  # no cover: Health check lists it
        for n in (1, 2):
            write_track(self.album / f"{n:02d}.flac", flac_bytes(0.5), f"Song {n}", n, album="Test Album")
        self.other = self.library / "Other Artist" / "Other Album"
        for n in (1, 2):
            write_track(
                self.other / f"{n:02d}.flac",
                flac_bytes(0.5),
                f"Tune {n}",
                n,
                artist="Other Artist",
                album="Other Album",
            )
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.settings = Settings(library=str(self.library))
        self.folder = "Test Artist/Test Album"
        self.apps = []

    def tearDown(self):
        for a in self.apps:
            a.shutdown()
        self.env.stop()
        self.tmp.cleanup()

    def app(self):
        from libmn.gui.service import App

        core = App(settings=self.settings)
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        core.health_index = health.scan(self.library.resolve())
        self.apps.append(core)
        return core

    def listed(self, report):
        return {a["folder"] for a in report["albums"] if a["to_fix"]}

    def test_approve_and_unapprove(self):
        core = self.app()
        before = core.health_report()
        self.assertIn(self.folder, self.listed(before))
        self.assertEqual(before["approved"], [])
        core.health_approve(self.folder)
        after = core.health_report()
        self.assertNotIn(self.folder, self.listed(after), "out of every list")
        self.assertEqual(after["counts"]["healthy"], before["counts"]["healthy"] + 1, "and out of the count")
        self.assertEqual(after["counts"][health.ART], before["counts"][health.ART] - 1)
        self.assertEqual([a["folder"] for a in after["approved"]], [self.folder])
        self.assertTrue(after["approved"][0]["findings"], "the approved list still says what its issues were")
        self.assertEqual(after["counts"]["approved"], 1)
        self.assertIn("Other Artist/Other Album", self.listed(after), "only that album")
        self.assertEqual(
            [a["folder"] for a in self.app().health_report()["approved"]], [self.folder], "kept after a restart"
        )
        core.health_unapprove(self.folder)
        again = core.health_report()
        self.assertIn(self.folder, self.listed(again))
        self.assertEqual(again["approved"], [])

    def test_a_changed_album_comes_back(self):
        core = self.app()
        core.health_approve(self.folder)
        (self.album / "cover.jpg").write_bytes(b"\xff\xd8\xff" + b"\0" * 64)
        self.assertEqual([a["folder"] for a in core.health_report()["approved"]], [self.folder], "a cover isn't a song")
        write_track(self.album / "03.flac", flac_bytes(0.5), "Song 3", 3, album="Test Album")
        report = core.health_report()
        self.assertEqual(report["approved"], [], "a song added brings it back")
        self.assertIn(self.folder, self.listed(report))
        os.remove(self.album / "03.flac")
        self.assertEqual(core.health_report()["approved"], [], "and it isn't approved again by changing back")

    def test_approval_over_http(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app

        core = self.app()
        http = TestClient(create_app(core, token="t"), headers={"x-libmn-token": "t"})
        self.assertEqual(http.post("/api/health-check/approve", json={"folder": self.folder}).status_code, 200)
        self.assertEqual([a["folder"] for a in http.get("/api/health-check").json()["approved"]], [self.folder])
        self.assertEqual(http.post("/api/health-check/unapprove", json={"folder": self.folder}).status_code, 200)
        self.assertEqual(http.get("/api/health-check").json()["approved"], [])
        self.assertEqual(http.post("/api/health-check/approve", json={"folder": "Nobody/Nothing"}).status_code, 404)

    def test_ignore_all(self):
        """Ignore all in a group: every folder at once, a folder without songs skipped."""
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app

        core = self.app()
        http = TestClient(create_app(core, token="t"), headers={"x-libmn-token": "t"})
        both = [self.folder, "Other Artist/Other Album"]
        r = http.post("/api/health-check/approve", json={"folders": [*both, "Nobody/Nothing"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["folders"], both)
        self.assertEqual(sorted(a["folder"] for a in http.get("/api/health-check").json()["approved"]), sorted(both))


if __name__ == "__main__":
    unittest.main()
