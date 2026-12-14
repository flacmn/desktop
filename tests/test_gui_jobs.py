import time
import unittest

from libmn.events import check
from libmn.gui.jobs import JobManager


def wait_for(cond, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    raise AssertionError("condition not reached")


class Jobs(unittest.TestCase):
    def test_a_job_reports_its_result_or_its_error(self):
        events = []
        jm = JobManager(events.append, workers=2)
        ok = jm.submit("t", "ok", lambda job: {"answer": 42})
        bad = jm.submit("t", "bad", lambda job: 1 / 0)
        wait_for(lambda: ok.state == "done" and bad.state == "failed")
        self.assertEqual(ok.result, {"answer": 42})
        self.assertIn("ZeroDivisionError", bad.error)
        self.assertTrue(any(e["type"] == "job" and e["job"]["state"] == "done" for e in events))

    def test_a_new_step_is_always_sent_however_soon_after_the_last(self):
        events = []
        jm = JobManager(events.append, workers=1)

        def steps(job):
            say = jm.progress(job)
            for i in range(5):
                say({"stage": "inbox", "step": "damage", "index": i})
            say({"stage": "inbox", "step": "musicbrainz"})  # within the throttle's 0.15 s of the last
            time.sleep(0.3)

        job = jm.submit("t", "steps", steps)
        wait_for(lambda: job.state == "done")
        sent = [e for e in events if e["type"] == "progress"]
        self.assertEqual(sent[-1]["step"], "musicbrainz")
        self.assertLess(len([e for e in sent if e["step"] == "damage"]), 5)  # a run of one step is still thinned

    def test_cancel_a_running_job(self):
        jm = JobManager(lambda e: None, workers=1)

        def long(job):
            while True:
                check(job.cancelled)
                time.sleep(0.01)

        job = jm.submit("t", "long", long)
        wait_for(lambda: job.state == "running")
        self.assertTrue(jm.cancel(job.id))
        wait_for(lambda: job.state == "cancelled")
        self.assertFalse(jm.cancel(job.id), "already finished")


if __name__ == "__main__":
    unittest.main()
