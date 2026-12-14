"""Stop, not Cancel, for a job that keeps what it has done, and "Stopping…" until it ends."""

import threading
import time
import unittest
from pathlib import Path

from libmn.gui.jobs import JobManager

JS = Path(__file__).resolve().parent.parent / "libmn" / "gui" / "static" / "js"


class Stopping(unittest.TestCase):
    def test_a_running_job_says_stopping_at_once_then_ends_stopped(self):
        sent = []
        jobs = JobManager(sent.append)
        go, release = threading.Event(), threading.Event()

        def work(job):
            go.set()
            release.wait(5)
            return {"done": 3}

        job = jobs.submit("tidy", "Tidy tags", work)
        go.wait(5)
        self.assertTrue(jobs.cancel(job.id))
        self.assertTrue(sent[-1]["job"]["stopping"], "every screen hears Stopping as soon as Stop is pressed")
        release.set()
        for _ in range(100):
            if job.state != "running":
                break
            time.sleep(0.02)
        self.assertEqual(job.state, "stopped")
        self.assertFalse(job.summary()["stopping"])


class Words(unittest.TestCase):
    def test_jobs_that_keep_their_work_say_stop(self):
        ui = (JS / "ui.js").read_text(encoding="utf-8")
        self.assertIn("export function stopButton", ui)
        self.assertIn('"Stopping…"', ui)
        for name in ("activity.js", "scan.js", "health.js", "cleanup.js", "copyapp.js", "deckapp.js"):
            self.assertIn("stopButton(", (JS / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
