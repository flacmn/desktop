"""This Mac's sound and the sound check, without a Mac: a stand-in for the flacmn-syscapture helper writes float frames
the way it does, and the check must find a song in a recording of it: bit-perfect when nothing changed it, and the
change measured when the level or the rate did."""

import os
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from libmn.capture import loopback
from libmn.capture.inputs import InputError, SystemInput
from tests.helpers import HAVE_FFMPEG, pcm_wav

RATE = 48000

if os.name == "nt":  # This Mac's sound is a Mac's only (inputs.system_helper), and it reads its pipe with select()
    raise unittest.SkipTest("This Mac's sound: not on Windows")

FAKE = textwrap.dedent("""
    import os, sys, time
    import numpy as np
    mode = os.environ.get("FAKE_MODE", "ok")
    if mode == "denied":
        sys.stderr.write("error The user declined TCCs for application, window, display capture\\n")
        sys.exit(3)
    if mode == "silent":
        time.sleep(30)
        sys.exit(0)
    src = os.environ.get("FAKE_SOURCE")
    x = np.load(src).astype("<f4") if src else np.zeros((RATE, 2), "<f4")
    sys.stderr.write("started\\n"); sys.stderr.flush()
    out = sys.stdout.buffer
    try:
        for i in range(0, len(x), 4800):
            if mode == "gap" and i == 9600:
                sys.stderr.write("gap 0.0200\\n"); sys.stderr.flush()
                time.sleep(0.2)  # the line is read on another thread: let it land before the block after it
            out.write(x[i:i + 4800].tobytes())
        zeros = np.zeros((4800, 2), "<f4").tobytes()
        while True:
            out.write(zeros)
    except (BrokenPipeError, OSError):
        pass
""").replace("RATE", str(RATE))


def music(seconds: float, seed: int = 3) -> np.ndarray:
    """16-bit 'music' as float: tones with a swell and some noise, so the correlation has one clear peak."""
    t = np.arange(int(seconds * RATE)) / RATE
    rng = np.random.default_rng(seed)
    swell = 0.6 + 0.4 * np.sin(2 * np.pi * 0.37 * t)
    x = np.stack([swell * np.sin(2 * np.pi * 440 * t), swell * np.sin(2 * np.pi * 554 * t + 1)], axis=1) * 0.3
    x += rng.normal(0, 0.02, x.shape)
    return np.round(np.clip(x, -1, 1) * 32767) / 32768  # exactly what a 16-bit file decodes to


class Helper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.helper = self.dir / "fake-syscapture"
        self.helper.write_text(f"#!{sys.executable}\n" + FAKE)
        self.helper.chmod(0o755)
        self.env = mock.patch.dict(os.environ, {"LIBMN_SYSCAPTURE": str(self.helper)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def source(self, x: np.ndarray) -> None:
        np.save(self.dir / "src.npy", x.astype(np.float32))
        os.environ["FAKE_SOURCE"] = str(self.dir / "src.npy")


class Input(Helper):
    def test_it_is_listed_and_arrives_bit_for_bit(self):
        self.assertEqual([i.id for i in SystemInput.list()], ["system:mac"])
        x = music(1.0)
        self.source(x)
        with SystemInput() as inp:
            got, gap = inp.read(RATE)
        self.assertFalse(gap)
        self.assertTrue(np.array_equal(got, (x * (1 << 23)).astype(np.int32)), "16-bit audio is exact at 24 bit")
        with SystemInput(bits=16) as inp:
            got, _ = inp.read(1000)
        self.assertTrue(np.array_equal(got, (x[:1000] * 32768).astype(np.int32)))

    def test_a_gap_is_an_overflow(self):
        self.source(music(1.0))
        with mock.patch.dict(os.environ, {"FAKE_MODE": "gap"}), SystemInput() as inp:
            flags = [inp.read(4800)[1] for _ in range(12)]
        self.assertTrue(any(flags))
        self.assertEqual(sum(flags), 1)

    def test_no_permission_says_where_to_give_it(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "denied"}):
            with self.assertRaises(InputError) as e:
                SystemInput().open()
        self.assertIn("Screen & System Audio Recording", str(e.exception))

    def test_a_helper_that_never_starts_is_stopped(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "silent"}):
            inp = SystemInput(start_timeout=0.5)
            t0 = time.time()
            with self.assertRaises(InputError):
                inp.open()
        self.assertLess(time.time() - t0, 5)

    def test_not_listed_without_the_helper(self):
        with mock.patch.dict(os.environ, {"LIBMN_SYSCAPTURE": ""}), mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(SystemInput.list(), [])


class Compare(unittest.TestCase):
    def setUp(self):
        self.song = music(14.0)
        self.at = 3.0  # the recording starts 3.217 s in, the reference at 1 s
        self.lag = int(3.217 * RATE)
        self.ref = self.song[RATE:]

    def recorded(self, x: np.ndarray, bits: int = 24) -> np.ndarray:
        s = 1 << (bits - 1)
        return np.clip(np.round(x * s), -s, s - 1).astype(np.int32)

    def test_unchanged_is_bit_perfect(self):
        r = loopback.compare(
            self.recorded(self.song[self.lag : self.lag + 5 * RATE]), 24, self.ref, RATE, ref_start=1.0
        )
        self.assertTrue(r["bit_perfect"])
        self.assertAlmostEqual(r["at"], 3.217, places=4)
        self.assertEqual(r["gain_db"], 0.0)

    def test_a_lower_volume_is_measured(self):
        quieter = self.song[self.lag : self.lag + 5 * RATE] * 10 ** (-3 / 20)
        r = loopback.compare(self.recorded(quieter), 24, self.ref, RATE, ref_start=1.0)
        self.assertFalse(r["bit_perfect"])
        self.assertAlmostEqual(r["gain_db"], -3.0, places=2)
        self.assertLess(r["difference_db"], -90, "only the rounding is left")

    def test_a_fraction_of_a_sample_late_is_lined_up(self):
        from scipy.signal import butter, sosfiltfilt

        song = sosfiltfilt(butter(10, 20000, fs=RATE, output="sos"), self.song, axis=0)  # music stops below 20 kHz
        k = np.fft.rfftfreq(len(song))
        late = np.fft.irfft(np.fft.rfft(song, axis=0) * np.exp(-2j * np.pi * k * 0.3)[:, None], n=len(song), axis=0)
        r = loopback.compare(self.recorded(late[self.lag : self.lag + 5 * RATE]), 24, song[RATE:], RATE, ref_start=1.0)
        self.assertFalse(r["bit_perfect"])
        self.assertAlmostEqual(r["at"], 3.217 - 0.3 / RATE, places=6)  # it holds what was 0.3 sample earlier
        self.assertLess(r["difference_db"], -110)

    def test_resampled_on_the_way_is_measured(self):
        from scipy.signal import resample_poly

        song44 = music(14.0)[: int(14 * 44100)]  # "a 44.1 kHz file", resampled by two different resamplers:
        ref = resample_poly(song44, 160, 147, axis=0)  # ffmpeg's, for the comparison
        heard = resample_poly(song44, 160, 147, axis=0, window=("kaiser", 8.0))  # and the Mac's, on the way
        r = loopback.compare(
            self.recorded(heard[self.lag : self.lag + 5 * RATE]),
            24,
            ref[RATE:],
            RATE,
            ref_start=1.0,
            source_rate=44100,
            source_bits=16,
        )
        self.assertFalse(r["bit_perfect"])
        self.assertTrue(r["resampled"])
        self.assertLess(abs(r["gain_db"]), 0.1)
        self.assertLess(r["difference_db"], -30)

    def test_silence_and_other_music_are_told_apart(self):
        with self.assertRaises(loopback.LoopbackError) as e:
            loopback.compare(np.zeros((5 * RATE, 2), np.int32), 24, self.ref, RATE)
        self.assertIn("nothing was heard", str(e.exception))
        other = music(5.0, seed=9)
        other[:, 0] = np.random.default_rng(1).normal(0, 0.2, len(other))
        other[:, 1] = np.random.default_rng(2).normal(0, 0.2, len(other))
        with self.assertRaises(loopback.LoopbackError) as e:
            loopback.compare(self.recorded(other), 24, self.ref, RATE)
        self.assertIn("wasn't found", str(e.exception))


class Check(Helper):
    def test_check_records_and_compares(self):
        song = music(12.0)
        self.source(song[int(2.5 * RATE) :])  # the song was at 2.5 s when the recording began
        r = loopback.check(SystemInput(), self.dir / "song.wav", 2.4, seconds=3, reference=song)
        self.assertTrue(r["bit_perfect"], r)
        self.assertAlmostEqual(r["at"], 2.5, places=3)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg required")
    def test_the_api(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        song = music(12.0)
        wav = self.dir / "Music" / "song.wav"
        wav.parent.mkdir()
        wav.write_bytes(pcm_wav(song, RATE))
        heard = np.trunc(np.clip(song, -1, 1) * 32767) / 32768  # what the file holds (pcm_wav truncates)
        self.source(heard[int(4 * RATE) :])
        env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(self.dir / "config.json"),
                "LIBMN_CAPTURE_FILE": "",
                "LIBMN_CACHE": str(self.dir / "cache"),
                "LIBMN_DATA": str(self.dir / "data"),
            },
        )
        env.start()
        core = App(settings=Settings(library=str(self.dir / "Music")), mb_client=object())
        http = TestClient(create_app(core, token="t"))
        try:
            http.get("/?token=t")
            ins = http.get("/api/capture/inputs").json()["inputs"]
            self.assertEqual(ins[0]["id"], "system:mac")
            self.assertEqual((ins[0]["rate"], ins[0]["kind"]), (48000, "system"))
            r = http.post(
                "/api/capture/loopback", json={"input": "system:mac", "path": "song.wav", "at": 3.9, "seconds": 3}
            )
            self.assertEqual(r.status_code, 200, r.text)
            job = r.json()["job_id"]
            deadline = time.time() + 60
            while (j := http.get(f"/api/jobs/{job}").json())["state"] not in ("done", "failed", "cancelled"):
                self.assertLess(time.time(), deadline)
                time.sleep(0.05)
            self.assertEqual(j["state"], "done", j.get("error"))
            self.assertTrue(j["result"]["bit_perfect"], j["result"])
            self.assertEqual((j["result"]["source_rate"], j["result"]["source_bits"]), (48000, 16))
            missing = http.post("/api/capture/loopback", json={"input": "system:mac", "path": "no.flac"})
            self.assertEqual(missing.status_code, 404)
            t = http.post("/api/capture/transfers", json={"source": "digital", "input": "system:mac"})
            self.assertEqual(t.status_code, 200, t.text)
            self.assertEqual(t.json()["input"]["rate"], 48000)
        finally:
            http.close()
            core.shutdown()
            env.stop()

    def test_a_recording_that_never_starts_leaves_nothing_behind(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(self.dir / "config.json"),
                "LIBMN_CAPTURE_FILE": "",
                "LIBMN_CACHE": str(self.dir / "cache"),
                "LIBMN_DATA": str(self.dir / "data"),
                "FAKE_MODE": "denied",
            },
        )
        env.start()
        core = App(settings=Settings(library=str(self.dir / "Music")), mb_client=object())
        http = TestClient(create_app(core, token="t"))
        try:
            http.get("/?token=t")
            tid = http.post("/api/capture/transfers", json={"source": "digital", "input": "system:mac"}).json()["id"]
            job = http.post(f"/api/capture/transfers/{tid}/record", json={}).json()["job_id"]
            deadline = time.time() + 30
            while (j := http.get(f"/api/jobs/{job}").json())["state"] not in ("done", "failed", "cancelled"):
                self.assertLess(time.time(), deadline)
                time.sleep(0.05)
            self.assertEqual(j["state"], "failed")
            self.assertIn("Screen & System Audio Recording", j["error"])
            t = http.get(f"/api/capture/transfers/{tid}")
            self.assertEqual(t.status_code, 200, t.text)
            self.assertEqual(t.json()["sides"], [], "no empty side left as recording")
        finally:
            http.close()
            core.shutdown()
            env.stop()

    def test_a_side_cut_off_before_any_audio_opens(self):
        from libmn.capture import transfer
        from libmn.capture.record import FlacWriter

        t = transfer.Transfer.create(self.dir / "transfers", "digital", SystemInput.describe().to_dict())
        side = t.new_side()
        t.save()  # saved as recording, as record_side does
        w = FlacWriter(t.folder / side.file, side.rate, side.channels, side.bits)
        path = t.folder / side.file
        deadline = time.time() + 10
        while not path.exists() and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)  # flac may write its header (or hold it in a buffer)
        w.proc.kill()  # the app quit: flac never finished the file
        w.proc.wait()
        w._drain.join(5)
        self.assertTrue(path.exists())  # just a header, or empty where flac's pipe buffered it
        self.assertFalse(transfer.has_audio(t.folder / side.file))
        loaded = transfer.Transfer.load(t.folder)
        self.assertEqual(loaded.sides, [], "a side with nothing in it goes")
        self.assertFalse(path.exists())
        self.assertEqual(transfer.Transfer.load(t.folder).sides, [])


if __name__ == "__main__":
    unittest.main()
