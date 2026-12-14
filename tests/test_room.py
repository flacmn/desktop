"""Tune your room from the computer (libmn/room.py): the recording's checks, a calibration file, the WAV the deck
reads, and the exchange with a stand-in of the deck's room service (flacmn-pi piplayer/room/service.py)."""

import io
import json
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import numpy as np

from libmn import room

UMIK = '"Sens Factor =-1.378dB, SERNO: 7000000"\n' + "".join(
    f"{f:.3f}\t{10 * np.log10(f / 1000):.3f}\n" for f in np.geomspace(10, 20000, 60)
)


def tone(freq, seconds=1.0, level=0.1):
    t = np.arange(int(seconds * room.RATE)) / room.RATE
    return level * np.sin(2 * np.pi * freq * t)


def amp(x, freq):
    t = np.arange(len(x)) / room.RATE
    return 2 * abs(np.mean(x * np.exp(-2j * np.pi * freq * t)))


class Recording(unittest.TestCase):
    def test_silence_is_refused_with_where_to_allow_the_microphone(self):
        with self.assertRaises(room.RoomError) as e:
            room.check(np.zeros(48000), sweep=False)
        self.assertIn("silent", str(e.exception))

    def test_an_overloaded_sweep_can_be_measured_again(self):
        x = tone(100, level=1.0)
        with self.assertRaises(room.RoomError) as e:
            room.check(x, sweep=True)
        self.assertEqual(e.exception.status, 422)
        room.check(tone(100, level=0.5), sweep=True)  # 6 dB under full scale: fine

    def test_resampled_to_48k(self):
        x = np.sin(np.arange(44100) * 2 * np.pi * 100 / 44100)
        self.assertEqual(len(room.resample(x, 44100)), 48000)

    def test_wav_is_mono_24_bit_48k(self):
        data = room.wav_bytes(tone(1000))
        with wave.open(io.BytesIO(data)) as w:
            self.assertEqual(
                (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (1, 3, 48000, 48000)
            )


class Calibration(unittest.TestCase):
    def test_umik_file_read_and_its_response_taken_out(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(UMIK)
        cal = room.read_calibration(f.name)
        self.assertEqual(len(cal[0]), 60)  # the Sens Factor line skipped
        # the file says the microphone hears 100 Hz 10 dB low: calibrated, it is 10 dB louder; 1 kHz unchanged
        x = tone(100) + tone(1000)
        y = room.calibrate(x, cal)
        self.assertAlmostEqual(20 * np.log10(amp(y, 100) / amp(x, 100)), 10, delta=0.3)
        self.assertAlmostEqual(20 * np.log10(amp(y, 1000) / amp(x, 1000)), 0, delta=0.3)

    def test_not_a_calibration_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("hello\nworld\n")
        with self.assertRaises(room.RoomError):
            room.read_calibration(f.name)


class StandIn(BaseHTTPRequestHandler):
    """The deck's room service, as far as the computer uses it."""

    log: list = []

    def log_message(self, *a):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if self.headers.get("Authorization") != "Bearer t":
            return self.reply(401, {"detail": "Pair this phone with the player first."})
        path = self.path.split("?")[0]
        self.log.append((path, self.path, len(body)))
        if path == "/room/session":
            return self.reply(200, {"positions": 3, "rate": 48000, "simulated": False})
        if path == "/room/recording" and "kind=quiet" in self.path:
            with wave.open(io.BytesIO(body)) as w:
                assert w.getframerate() == 48000
            return self.reply(200, {"noise_db": -61.23})
        if path == "/room/play":
            return self.reply(200, {"position": 1, "of": 3})
        if path == "/room/recording":
            k = sum(1 for p, *_ in self.log if p == "/room/recording") - 1
            return self.reply(200, {"position": k, "of": 3, "snr_db": 40})
        return self.reply(404, {"detail": "Not found."})


class FakeRecorder:
    def __init__(self, name):
        self.name = name

    def record(self, seconds):
        return np.random.default_rng(0).normal(0, 0.001, int(seconds * room.RATE))

    def start(self):
        pass

    def stop(self):
        return tone(60, 9.5, 0.2)


class Exchange(unittest.TestCase):
    def setUp(self):
        StandIn.log = []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def client(self, token="t"):
        return room.Client("127.0.0.1", self.srv.server_address[1], token, "flacmn deck")

    def test_quiet_then_each_position(self):
        with mock.patch.object(room, "Recorder", FakeRecorder), mock.patch.object(room, "AFTER_PLAY", 0):
            t = room.Tuning(self.client(), "USB mic")
            self.assertEqual(t.begin(), {"positions": 3, "noise_db": -61.2, "simulated": False})
            got = [t.measure() for _ in range(3)]
        self.assertEqual([g["position"] for g in got], [1, 2, 3])
        self.assertTrue(got[-1]["complete"])
        self.assertEqual(
            [p for p, *_ in StandIn.log], ["/room/session", "/room/recording"] + ["/room/play", "/room/recording"] * 3
        )

    def test_a_deck_that_forgot_this_computer(self):
        with self.assertRaises(room.RoomError) as e:
            self.client("wrong").start()
        self.assertEqual(e.exception.status, 401)

    def test_an_unreachable_deck(self):
        c = room.Client("127.0.0.1", 9, "t", "flacmn deck")
        with self.assertRaises(room.RoomError) as e:
            c.current()
        self.assertIn("Can't reach flacmn deck", str(e.exception))


if __name__ == "__main__":
    unittest.main()
