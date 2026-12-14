"""The long library jobs: one at a time, a change to the files refused while one runs, Cancel
stopping a job and keeping what it did, and the time estimates said before one starts."""

import tempfile
import threading
import time
import unittest
from pathlib import Path

from libmn import estimates, integrity, organize
from libmn.gui.jobs import Busy, JobManager
from tests.test_health import flac_bytes, write_track


def wait(jm: JobManager, job, states=("done", "stopped", "failed", "cancelled"), timeout=10.0):
    end = time.time() + timeout
    while job.state not in states and time.time() < end:
        time.sleep(0.01)
    return job.state


class Queue(unittest.TestCase):
    def setUp(self):
        self.jm = JobManager(lambda _e: None)

    def test_library_jobs_run_one_at_a_time_in_order(self):
        running, most, order = [0], [0], []
        lock = threading.Lock()

        def work(name):
            def fn(_job):
                with lock:
                    running[0] += 1
                    most[0] = max(most[0], running[0])
                time.sleep(0.05)
                order.append(name)
                with lock:
                    running[0] -= 1
                return name

            return fn

        jobs = [self.jm.submit(k, k, work(k)) for k in ("integrity", "rename", "loudness")]
        for j in jobs:
            self.assertEqual(wait(self.jm, j), "done")
        self.assertEqual(most[0], 1, "never two library jobs at once")
        self.assertEqual(order, ["integrity", "rename", "loudness"])

    def test_other_jobs_dont_wait_behind_them(self):
        gate = threading.Event()
        slow = self.jm.submit("integrity", "damage", lambda _j: gate.wait(5))
        quick = self.jm.submit("musicbrainz", "lookup", lambda _j: "ok")
        self.assertEqual(wait(self.jm, quick), "done")
        gate.set()
        wait(self.jm, slow)

    def test_a_change_to_the_files_waits_for_a_library_job(self):
        gate = threading.Event()
        j = self.jm.submit("integrity", "check every FLAC for damage", lambda _j: gate.wait(5))
        with self.assertRaises(Busy) as e:
            self.jm.guard("save tags")
        self.assertIn("Check files for damage", str(e.exception))
        gate.set()
        wait(self.jm, j)
        self.jm.guard("save tags")  # nothing running: allowed

    def test_the_library_job_itself_may_write(self):
        gate = threading.Event()
        seen = {}

        def fn(_job):
            try:
                self.jm.guard("save tags")
                seen["ok"] = True
            except Busy:
                seen["ok"] = False
            gate.wait(1)

        j = self.jm.submit("confirm", "save matches", fn)
        gate.set()
        wait(self.jm, j)
        self.assertTrue(seen["ok"])

    def test_cancel_keeps_what_the_job_returns(self):
        started = threading.Event()

        def fn(job):
            started.set()
            while not job.cancelled():
                time.sleep(0.01)
            return {"stopped": True, "checked": 3}

        j = self.jm.submit("integrity", "damage", fn)
        started.wait(2)
        self.jm.cancel(j.id)
        self.assertEqual(wait(self.jm, j), "stopped")
        self.assertEqual(j.result, {"stopped": True, "checked": 3})
        self.assertIn("result", j.summary(with_result=True))

    def test_a_waiting_job_cancelled_never_runs(self):
        gate, ran = threading.Event(), []
        first = self.jm.submit("integrity", "damage", lambda _j: gate.wait(5))
        second = self.jm.submit("rename", "names", lambda _j: ran.append(1))
        self.assertTrue(self.jm.cancel(second.id))
        self.assertEqual(second.state, "cancelled")
        gate.set()
        wait(self.jm, first)
        time.sleep(0.05)
        self.assertEqual(ran, [])


class Stopping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for a in range(3):
            for n in (1, 2):
                write_track(
                    self.root / "Artist" / f"Album {a}" / f"{n} x.flac",
                    flac_bytes(),
                    f"Song {n}",
                    n,
                    album=f"Album {a}",
                )

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_stopped_damage_check_keeps_what_it_checked(self):
        tested, real = [0], integrity.test_file

        def test_file(p):
            tested[0] += 1
            return real(p)

        integrity.test_file = test_file
        try:  # Cancel pressed once two files are tested
            r = integrity.scan(self.root, cancel=lambda: tested[0] >= 2, workers=1)
        finally:
            integrity.test_file = real
        self.assertTrue(r["stopped"])
        self.assertEqual(r["files"], 6)
        self.assertEqual(r["checked"], 2)
        self.assertEqual(r["ok"], 2)

    def test_a_stopped_damage_check_keeps_damage_found_before(self):
        """Stopping a second check part-way never hides what the last one found: files it
        didn't reach keep the last result, files it checked take the new one, files gone from the disk drop out."""
        previous = {
            "damaged": [
                {"folder": "Artist/Album 0", "file": "1 x.flac", "detail": "old"},  # reached: now OK
                {"folder": "Artist/Album 2", "file": "2 x.flac", "detail": "LOST_SYNC"},  # not reached
                {"folder": "Artist/Gone", "file": "1 x.flac", "detail": "old"},
            ],  # not on disk
            "misnamed": [{"folder": "Artist/Album 2", "file": "1 x.flac", "detail": "an MP3 named .flac"}],
        }
        tested, real = [0], integrity.test_file

        def test_file(p):
            tested[0] += 1
            return real(p)

        integrity.test_file = test_file
        try:
            r = integrity.scan(self.root, cancel=lambda: tested[0] >= 2, workers=1, previous=previous)
        finally:
            integrity.test_file = real
        self.assertTrue(r["stopped"])
        self.assertEqual(r["checked"], 2, "the summary still says how far this one got")
        self.assertEqual([(x["folder"], x["file"]) for x in r["damaged"]], [("Artist/Album 2", "2 x.flac")])
        self.assertEqual([x["file"] for x in r["misnamed"]], ["1 x.flac"])
        self.assertEqual(r["kept_from_before"], 2)
        whole = integrity.scan(self.root, previous=previous, workers=1)
        self.assertEqual(whole["damaged"], [], "a check that runs to the end keeps nothing from before")

    def test_a_file_moved_during_the_check_is_not_damaged(self):
        gone = self.root / "Artist" / "Album 2" / "2 x.flac"
        real = integrity.test_file

        def test_file(p):  # the last file is renamed while the first is being tested
            if gone.exists():
                gone.rename(gone.with_name("02 - Song 2.flac"))
            return real(p)

        integrity.test_file = test_file
        try:
            r = integrity.scan(self.root, workers=1)
        finally:
            integrity.test_file = real
        self.assertEqual(r["damaged"], [])
        self.assertEqual(r["moved"], 1)

    def test_a_flac_complaint_is_confirmed_before_damage_is_said(self):
        # flac fails the file (a misread on a busy USB drive) but its audio decodes to the checksum written into it
        import subprocess
        from unittest import mock
        from libmn import binaries

        if not binaries.flac() or not binaries.ffmpeg():
            self.skipTest("needs flac and ffmpeg")
        p = self.root / "Artist" / "Album 0" / "1 x.flac"
        bad = subprocess.CompletedProcess([], 1, b"", b"x.flac: *** Got error code 0:LOST_SYNC")
        with mock.patch.object(integrity.subprocess, "run", return_value=bad) as run:
            status, _ = integrity.test_file(p)
        self.assertEqual(run.call_count, 2, "flac is asked twice")
        if integrity.stored_md5(p):
            self.assertEqual(status, integrity.OK, "the audio matches its checksum: not damaged")
        # a file that really differs from its checksum is still damaged
        data = bytearray(p.read_bytes())
        mid = len(data) - 120  # inside the audio frames (the test's silence is the file's end)
        data[mid : mid + 16] = bytes(b ^ 0x5A for b in data[mid : mid + 16])
        p.write_bytes(bytes(data))
        with mock.patch.object(integrity.subprocess, "run", return_value=bad):
            status, _ = integrity.test_file(p)
        self.assertEqual(status, integrity.DAMAGED)

    def test_a_stopped_rename_look_names_the_albums_it_reached(self):
        calls = [0]

        def cancel():
            calls[0] += 1
            return calls[0] > 1  # one album in

        albums = [f"Artist/Album {a}" for a in range(3)]
        p = organize.rename_plan(self.root, albums, cancel=cancel)
        self.assertTrue(p["stopped"])
        self.assertEqual(p["folders"], ["Artist/Album 0"])
        self.assertEqual(p["total"], 3)
        self.assertTrue(p["moves"])
        self.assertTrue(all(m["from"].startswith("Artist/Album 0/") for m in p["moves"]))
        # and its token is the one apply_renames checks for those albums
        self.assertEqual(organize.rename_plan(self.root, p["folders"])["token"], p["token"])


class Estimates(unittest.TestCase):
    def test_the_50_gb_example_is_25_minutes_for_the_damage_check(self):
        ex = estimates.example({})
        self.assertEqual(ex["bytes"], 50 * 1000**3)
        self.assertEqual(estimates.seconds("integrity", ex), 25 * 60)

    def test_a_library_is_measured_without_macos_copies(self):
        with tempfile.TemporaryDirectory() as d:
            a = Path(d) / "A" / "B"
            a.mkdir(parents=True)
            (a / "1.flac").write_bytes(b"x" * 1000)
            (a / "._1.flac").write_bytes(b"y" * 4096)
            (a / "cover.jpg").write_bytes(b"z" * 10)
            size = estimates.library_size(Path(d), max_age=0)
        self.assertEqual((size["songs"], size["albums"], size["flac_bytes"]), (1, 1, 1000))

    def test_every_long_job_has_an_estimate(self):
        out = estimates.estimates(None)
        for kind, e in out["jobs"].items():
            self.assertGreaterEqual(e["example_seconds"], estimates.MINIMUM_S, kind)
        self.assertEqual(out["per_album"]["covers"], estimates.COVERS_S_PER_ALBUM)  # Find covers for all's estimate


if __name__ == "__main__":
    unittest.main()
