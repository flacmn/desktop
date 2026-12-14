"""Recording without hardware: a file input with faults stands in for a turntable or deck. The sides must come out
bit for bit as the input gave them, stop at the run-out, and mark what the computer dropped and what clipped."""

import contextlib
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from libmn.capture import levels, record, transfer
from libmn.capture.inputs import FileInput, Faults, InputError, full_scale
from libmn.capture.record import RecordError, Side
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC

NEED = unittest.skipUnless(HAVE_FLAC, "flac required")
RATE = 48000


def music(seconds: float, rate: int = RATE, level: float = 0.25) -> np.ndarray:
    """Stereo 'music': two tones with a slow swell, never silent."""
    t = np.arange(int(seconds * rate)) / rate
    swell = 0.6 + 0.4 * np.sin(2 * np.pi * 0.5 * t)
    return np.stack([level * swell * np.sin(2 * np.pi * 440 * t), level * swell * np.sin(2 * np.pi * 554 * t)], axis=1)


def decoded(path: Path, side: Side) -> np.ndarray:
    raw = subprocess.run(["flac", "-d", "-s", "-c", *record.RAW, str(path)], capture_output=True, check=True).stdout
    if side.bits == 16:
        return np.frombuffer(raw, "<i2").astype(np.int32).reshape(-1, side.channels)
    b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
    v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    return np.where(v >= 1 << 23, v - (1 << 24), v).reshape(-1, side.channels)


def side_for(inp, name="A") -> Side:
    i = inp.info
    return Side(name=name, file=f"Side {name}.flac", rate=i.rate, channels=i.channels, bits=i.bits)


class Levels(unittest.TestCase):
    def test_true_peak_between_samples(self):
        # a quarter of the sample rate at 45 degrees: every sample sits at 0.707 of the wave's real peak
        n = np.arange(RATE)
        x = 0.9 * np.sin(2 * np.pi * n / 4 + np.pi / 4)
        top = full_scale(24)
        m = levels.Meter(1, 24)
        for a in range(0, len(x), 4800):  # in blocks, as when recording
            m.add(np.round(x[a : a + 4800, None] * top).astype(np.int32))
        t = m.totals()
        self.assertAlmostEqual(t["peak_db"][0], 20 * np.log10(0.9 * 0.7071), delta=0.05)
        self.assertAlmostEqual(t["true_peak_db"][0], 20 * np.log10(0.9), delta=0.15)

    def test_block_edges_add_nothing(self):
        x = music(2.0, level=0.5)
        top = full_scale(24)
        whole, blocks = levels.Meter(2, 24), levels.Meter(2, 24)
        q = np.round(x * top).astype(np.int32)
        whole.add(q)
        for a in range(0, len(q), 1000):
            blocks.add(q[a : a + 1000])
        for w, b in zip(whole.totals()["true_peak_db"], blocks.totals()["true_peak_db"]):
            self.assertAlmostEqual(w, b, delta=0.05)

    def test_suggested_gain(self):
        self.assertEqual(levels.suggest_gain(-1.0), -5.0)  # too hot: turn down to leave 6 dB
        self.assertEqual(levels.suggest_gain(-18.2), 12.0)
        self.assertEqual(levels.suggest_gain(levels.FLOOR_DB), 0.0)


class Inputs(unittest.TestCase):
    def test_faults(self):
        inp = FileInput(music(1.0), rate=RATE, bits=16, faults=Faults(gain_db=14, lead_in=0.5, drops=[(0.75, 50)]))
        top = full_scale(16)
        self.assertEqual(len(inp.samples), int(1.5 * RATE))
        self.assertEqual(inp.samples.max(), top)  # +14 dB on a -12 dB swell clips
        inp.open()
        got, flagged = 0, []
        while True:
            data, over = inp.read(4800)
            if not len(data):
                break
            if over:
                flagged.append(got)
            got += len(data)
        self.assertEqual(len(flagged), 1)
        self.assertEqual(got, len(inp.samples) - int(0.05 * RATE))

    def test_failure(self):
        inp = FileInput(music(1.0), rate=RATE, faults=Faults(fail_at=0.5))
        inp.open()
        inp.read(RATE // 2)
        with self.assertRaises(InputError):
            inp.read(100)


@NEED
class Recording(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, inp, **kw):
        kw.setdefault("silence_stop", 1.5)
        events = []
        s = record.record_side(inp, side_for(inp), self.dir, progress=events.append, **kw)
        return s, events

    def test_bit_exact_and_stops_at_the_run_out(self):
        for bits in (16, 24):
            with self.subTest(bits=bits):
                inp = FileInput(music(3.0), rate=RATE, bits=bits, faults=Faults(noise_db=-70, lead_in=2, run_out=5))
                s, events = self.record(inp)
                self.assertEqual(s.stopped, "silence")
                self.assertEqual(s.verdict(), "ok")
                got = decoded(self.dir / s.file, s)
                self.assertEqual(len(got), s.frames)
                np.testing.assert_array_equal(got, inp.samples[: s.frames])
                # music ends at 5 s; the side stops 1.5 s of silent seconds later, well before the run-out ends
                self.assertTrue(6.0 <= s.seconds <= 8.5, s.seconds)
                self.assertEqual(events[-1]["stage"], "recorded")
                self.assertTrue(any(e.get("heard") for e in events))
                self.assertLess(max(s.true_peak_db), -10)

    def test_lead_in_silence_doesnt_stop_it(self):
        inp = FileInput(music(1.0), rate=RATE, faults=Faults(noise_db=-70, lead_in=4, run_out=3))
        s, _ = self.record(inp, silence_stop=1.0)
        self.assertEqual(s.stopped, "silence")
        self.assertGreater(s.seconds, 5.0)

    def test_waits_for_the_sound(self):
        inp = FileInput(music(2.0), rate=RATE, faults=Faults(noise_db=-70, lead_in=4, run_out=3))
        s, events = self.record(inp, silence_stop=1.0, wait_for_sound=True)
        self.assertEqual(s.stopped, "silence")
        self.assertTrue(any(e.get("waiting") for e in events))
        # the 4 s lead-in is left out but half a second before the music; the music then 1 s of silence
        self.assertTrue(2.5 <= s.seconds <= 4.6, s.seconds)
        got = decoded(self.dir / s.file, s)
        block = int(RATE * record.BLOCK_SECONDS)
        lead = next(o for o in range(0, 5 * RATE, block) if np.array_equal(got[:64], inp.samples[o : o + 64]))
        self.assertTrue(4.0 - record.PREROLL - 0.11 <= lead / RATE < 4.0, lead / RATE)  # kept from just before
        np.testing.assert_array_equal(got, inp.samples[lead : lead + len(got)])

    def test_stopped_while_waiting_keeps_nothing(self):
        inp = FileInput(np.zeros((RATE * 2, 2)), rate=RATE)
        side = side_for(inp)
        with self.assertRaises(RecordError):
            record.record_side(inp, side, self.dir, silence_stop=None, wait_for_sound=True)
        self.assertEqual(side.frames, 0)
        self.assertFalse((self.dir / side.file).exists())

    def test_gaps_and_clipping_are_marked(self):
        inp = FileInput(music(4.0), rate=RATE, faults=Faults(drops=[(1.0, 30), (2.5, 10)]))
        s, _ = self.record(inp, silence_stop=None)
        self.assertEqual(s.stopped, "ended")
        self.assertEqual(len(s.xruns), 2)
        self.assertAlmostEqual(s.xruns[0], 1.0, delta=BLOCK)
        self.assertEqual(s.verdict(), "gaps")

        loud = FileInput(music(3.0), rate=RATE, faults=Faults(gain_db=14))
        s, _ = self.record(loud, silence_stop=None)
        self.assertTrue(s.clips)
        self.assertEqual(s.verdict(), "clipped")
        self.assertGreaterEqual(max(s.peak_db), -0.01)
        for a, b in s.clips:
            self.assertLessEqual(a, b)

    def test_stop_limit_and_failure_keep_a_whole_file(self):
        inp = FileInput(music(5.0), rate=RATE)
        reads = iter(range(1000))
        s, _ = self.record(inp, stop=lambda: next(reads) >= 12)
        self.assertEqual(s.stopped, "user")
        self.assertAlmostEqual(s.seconds, 1.2, delta=0.01)

        s, _ = self.record(FileInput(music(5.0), rate=RATE), max_seconds=2.0)
        self.assertEqual(s.stopped, "limit")

        broken = FileInput(music(5.0), rate=RATE, faults=Faults(fail_at=2.0))
        s, _ = self.record(broken)
        self.assertEqual(s.stopped, "error")
        np.testing.assert_array_equal(decoded(self.dir / s.file, s), broken.samples[: s.frames])

    def test_disk_space(self):
        inp = FileInput(music(30.0), rate=RATE)
        with mock.patch.object(record, "free_space", return_value=10**6):
            with self.assertRaises(RecordError):
                self.record(inp)
        room = [10**12]
        with mock.patch.object(record, "free_space", side_effect=lambda _: room[0]):

            def shrink(e):
                if e.get("seconds", 0) > 6:
                    room[0] = 10

            s = record.record_side(inp, side_for(inp), self.dir, progress=shrink, silence_stop=None)
        self.assertEqual(s.stopped, "space")
        self.assertLess(s.seconds, 15)

    def test_monitor(self):
        inp = FileInput(music(2.0, level=0.5), rate=RATE)
        events = []
        t = record.monitor(inp, stop=lambda: False, progress=events.append)
        self.assertEqual(events[0]["stage"], "monitor")
        self.assertAlmostEqual(max(t["true_peak_db"]), 20 * np.log10(0.5), delta=0.3)


BLOCK = record.BLOCK_SECONDS


@NEED
class Transfers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sides_json_and_log(self):
        inp = FileInput(music(2.0), rate=RATE, faults=Faults(drops=[(1.0, 20)]))
        t = transfer.Transfer.create(
            self.base, "vinyl", inp.info.to_dict(), equipment="Rega P3, Focusrite 2i2", speed="33"
        )
        for _ in range(2):
            s = t.new_side()
            record.record_side(inp, s, t.folder, silence_stop=None, on_start=t.save)
            t.save()
        self.assertEqual([s.name for s in t.sides], ["A", "B"])
        back = transfer.Transfer.load(t.folder)
        self.assertEqual(back.to_dict(), t.to_dict())
        log = (t.folder / "transfer.log").read_text()
        self.assertIn("Rega P3", log)
        self.assertIn("Side B", log)
        self.assertIn("record this side again", log)
        self.assertEqual([x.id for x in transfer.list_transfers(self.base)], [t.id])

        # side A again: the first take is kept aside
        s = t.new_side("A")
        record.record_side(FileInput(music(1.0), rate=RATE), s, t.folder, silence_stop=None)
        t.save()
        self.assertTrue((t.folder / transfer.TAKES / "Side A take 1.flac").is_file())
        self.assertEqual([x.name for x in t.sides], ["A", "B"])
        self.assertEqual(t.side("A").verdict(), "ok")

    def test_side_names(self):
        names = transfer.side_names()
        got = [next(names) for _ in range(28)]
        self.assertEqual(got[:3], ["A", "B", "C"])
        self.assertEqual(got[25:], ["Z", "AA", "AB"])

    def test_a_crash_mid_side_is_recovered(self):
        inp = FileInput(music(20.0), rate=RATE, bits=24)
        t = transfer.Transfer.create(self.base, "tape", inp.info.to_dict())
        s = t.new_side()
        w = record.FlacWriter(t.folder / s.file, s.rate, s.channels, s.bits)
        t.save()  # saved as recording, as record_side does
        for a in range(0, 8 * RATE, 4800):
            w.write(inp.samples[a : a + 4800])
        deadline = time.time() + 10
        while (
            not (t.folder / s.file).exists() or (t.folder / s.file).stat().st_size < 400_000
        ) and time.time() < deadline:
            time.sleep(0.05)
        w.proc.kill()  # the app dies mid-side
        w.proc.wait()
        w._q.put(None)  # and with it its end of the pipe (on Windows the
        w._thread.join()  # killed flac keeps the file open until then)
        w._drain.join()  # and the app's own handle on the file goes with it
        with contextlib.suppress(OSError):  # the pipe is broken: closing it may say so
            w.proc.stdin.close()
        w.proc.stderr.close()
        self.assertEqual(json.loads((t.folder / "transfer.json").read_text())["sides"][0]["stopped"], "")

        # while it's the transfer recording now, it's left alone
        self.assertEqual(transfer.Transfer.load(t.folder, recover_cut=False).sides[0].stopped, "")
        back = transfer.Transfer.load(t.folder)
        side = back.sides[0]
        self.assertEqual(side.stopped, "interrupted")
        self.assertEqual(side.verdict(), "interrupted")
        self.assertGreater(side.frames, RATE)
        got = decoded(t.folder / side.file, side)
        self.assertEqual(len(got), side.frames)
        np.testing.assert_array_equal(got, inp.samples[: side.frames])
        subprocess.run(["flac", "-t", "-s", str(t.folder / side.file)], check=True)
        self.assertIn("cut off", (t.folder / "transfer.log").read_text())


@unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")
class Api(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings
        from tests.helpers import pcm_wav

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        wav = base / "side.wav"
        wav.write_bytes(pcm_wav(music(1.0, rate=44100), 44100))
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
                "LIBMN_CAPTURE_FILE": str(wav),
            },
        )
        self.env.start()
        # quicker than the real stand-in: no real-time pacing, a short run-out
        quick = lambda: FileInput.from_file(wav, faults=Faults(noise_db=-70, lead_in=0.5, run_out=4))
        self.patch = mock.patch.object(FileInput, "from_env", side_effect=quick)
        self.patch.start()
        self.core = App(settings=Settings(library=str(base / "Music")), mb_client=object())
        self.http = TestClient(create_app(self.core, token="t"))
        self.http.get("/?token=t")

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, job_id):
        deadline = time.time() + 60
        while time.time() < deadline:
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail("the job didn't finish")

    def test_record_two_sides(self):
        inputs = self.http.get("/api/capture/inputs").json()
        stand_in = inputs["inputs"][0]
        self.assertEqual(stand_in["kind"], "file")
        r = self.http.post(
            "/api/capture/transfers",
            json={"source": "vinyl", "input": stand_in["id"], "equipment": "test deck", "speed": "45"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["id"]
        for name in ("A", "B"):
            r = self.http.post(f"/api/capture/transfers/{tid}/record", json={"silence_stop": 1})
            self.assertEqual(r.json()["side"], name)
            out = self.wait(r.json()["job_id"])
            self.assertEqual(out["side"]["stopped"], "silence")
            self.assertEqual(out["side"]["verdict"], "ok")
        t = self.http.get(f"/api/capture/transfers/{tid}").json()
        self.assertEqual([s["name"] for s in t["sides"]], ["A", "B"])
        self.assertEqual(t["label"], "Vinyl")
        self.assertEqual(self.http.get("/api/capture/transfers").json()["transfers"][0]["id"], tid)

        r = self.http.get(f"/api/capture/transfers/{tid}/sides/A/file")
        self.assertEqual((r.status_code, r.headers["content-type"], r.content[:4]), (200, "audio/flac", b"fLaC"))
        trash = Path(self.tmp.name) / "Trash"
        trash.mkdir()
        with mock.patch.dict(os.environ, {"LIBMN_TRASH": str(trash)}):
            r = self.http.delete(f"/api/capture/transfers/{tid}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(Path(r.json()["trash"]).parent, trash)
        self.assertTrue((Path(r.json()["trash"]) / "transfer.json").is_file())
        self.assertEqual(self.http.get("/api/capture/transfers").json()["transfers"], [])
        self.assertEqual(self.http.delete(f"/api/capture/transfers/{tid}").status_code, 404)

    def test_monitor_and_stop(self):
        wav = Path(os.environ["LIBMN_CAPTURE_FILE"])
        self.patch.stop()  # in real time, so it's still running when stopped
        self.patch = mock.patch.object(
            FileInput, "from_env", side_effect=lambda: FileInput.from_file(wav, realtime=True)
        )
        self.patch.start()
        stand_in = self.http.get("/api/capture/inputs").json()["inputs"][0]
        job = self.http.post("/api/capture/monitor", json={"input": stand_in["id"]}).json()["job_id"]
        self.assertEqual(self.http.post("/api/capture/monitor", json={"input": stand_in["id"]}).status_code, 400)
        self.http.post("/api/capture/stop")
        totals = self.wait(job)
        self.assertIn("true_peak_db", totals)

    def test_bad_requests(self):
        self.assertEqual(self.http.get("/api/capture/transfers/..").status_code, 404)
        self.assertEqual(self.http.get("/api/capture/transfers/nope").status_code, 404)
        r = self.http.post("/api/capture/transfers", json={"source": "vinyl", "input": "device:none"})
        self.assertEqual(r.status_code, 404)
        stand_in = self.http.get("/api/capture/inputs").json()["inputs"][0]
        r = self.http.post("/api/capture/transfers", json={"source": "laserdisc", "input": stand_in["id"]})
        self.assertEqual(r.status_code, 400)
        r = self.http.post("/api/capture/transfers", json={"source": "tape", "input": stand_in["id"], "rate": 22050})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
