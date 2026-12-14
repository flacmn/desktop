"""Tune your room from the computer: the same exchange as flacmn on the phone, with a microphone on this computer in place of the phone's.

The deck does the work. Its room service (flacmn-pi `piplayer/room/service.py`, whose docstring has the protocol)
plays the sweeps, analyses the recordings, proposes the cuts and keeps the correction; this side only records:

    POST /room/session {"positions"?, "phone": {"model", "source"}}  -> the session (rate 48 kHz, 3 s of quiet)
    POST /room/recording?kind=quiet   WAV -> {"noise_db"}
    POST /room/play                       -> answers once the sweep and the room's echo have ended
    POST /room/recording?kind=sweep   WAV -> {"position", "of", "snr_db"}   or 422 when the room was too loud
    GET  /room/result, POST /room/apply, /room/off, GET /room/current, POST /room/on, /room/remove

The deck tells its room port in `/phone/info` (`room.port`), and the token from pairing with the deck (Send Music ›
flacmn deck, decks.json) opens it: one pairing for both, as on the phone.

The microphone is any input the computer sees (PortAudio through sounddevice, as Add music's recording): a laptop's
own, a USB microphone, or a measurement microphone such as a UMIK-1. Recordings are its first channel, at 48 kHz when
it records at that rate (resampled from its own rate when not), sent as 24-bit WAV. A measurement microphone's
calibration file (the maker's text file of frequency and dB, REW's format) takes the microphone's own response out of
each recording before it is sent; the sensitivity line is not needed (the deck compares levels, not absolute SPL).
"""

from __future__ import annotations

import http.client
import io
import json
import math
import re
import threading
import time
import urllib.parse
import wave
from pathlib import Path

import numpy as np

RATE = 48000  # what the deck's room service reads
QUIET_SECONDS = 3.0
AFTER_PLAY = 0.3  # seconds still recorded once the deck answers that the sweep has ended
SILENT_DB = -100.0  # quieter than this, the microphone gave nothing (no permission, or muted)
CLIPPED_DB = -0.3  # a peak this close to full scale: the microphone's input overloaded


class RoomError(RuntimeError):
    """A refusal or failure, in words to show. status: the deck's HTTP status (401: pair again, 409: a step out of
    order, 422: too loud, or the recording unusable; that position can be measured again)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


# ---- the deck's room service -----------------------------------------------------------------------------------------


class Client:
    def __init__(self, host: str, port: int, token: str, name: str = "Deck"):
        self.host, self.port, self.token, self.name = host, int(port), token, name or "Deck"

    def call(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        wav: bytes | None = None,
        query: dict | None = None,
        timeout: float = 20,
        raw: bool = False,
    ):
        url = path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = wav if wav is not None else (json.dumps(body).encode() if body is not None else b"")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "Content-Type": "audio/wav" if wav is not None else "application/json",
            "Content-Length": str(len(data)),
        }  # not chunked: the deck's server reads by length only
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, url, body=data, headers=headers)
            resp = conn.getresponse()
            got = resp.read()
        except TimeoutError as exc:
            raise RoomError(f"{self.name} stopped answering.") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RoomError(f"Can't reach {self.name} on this network.") from exc
        finally:
            conn.close()
        if raw and resp.status == 200:
            return got
        try:
            j = json.loads(got or b"null")
        except ValueError:
            j = None
        if resp.status != 200:
            detail = j.get("detail") if isinstance(j, dict) and isinstance(j.get("detail"), str) else None
            if resp.status == 401:
                raise RoomError(detail or f"Pair with {self.name} again.", 401)
            raise RoomError(detail or f"{self.name} answered {resp.status}.", resp.status)
        return j if isinstance(j, dict) else {}

    def start(self, model: str = "", source: str = "", positions: int | None = None) -> dict:
        body: dict = {"phone": {"model": model[:80], "source": source[:80]}}
        if positions:
            body["positions"] = positions
        return self.call("POST", "/room/session", body=body)

    def quiet(self, wav: bytes) -> float:
        return float(self.call("POST", "/room/recording", wav=wav, query={"kind": "quiet"})["noise_db"])

    def play(self) -> dict:
        return self.call("POST", "/room/play", timeout=60)

    def sweep(self, wav: bytes) -> dict:
        return self.call("POST", "/room/recording", wav=wav, query={"kind": "sweep"}, timeout=60)

    def result(self) -> dict:
        return self.call("GET", "/room/result", timeout=60)

    def apply(self) -> dict:
        return self.call("POST", "/room/apply", timeout=30)

    def off(self) -> dict:
        return self.call("POST", "/room/off", timeout=30)

    def on(self) -> dict:
        return self.call("POST", "/room/on", timeout=30)

    def remove(self) -> dict:
        return self.call("POST", "/room/remove", timeout=30)

    def current(self) -> dict:
        """The correction the deck keeps; a deck from before it kept one answers 404: none to show."""
        try:
            return self.call("GET", "/room/current")
        except RoomError as exc:
            if exc.status == 404:
                return {"saved": False, "on": False, "filters": [], "result": None}
            raise

    def simulated(self, kind: str) -> bytes:
        """A simulated room only (a deck run with --simulated, no speaker): what the microphone would have heard."""
        return self.call("GET", "/room/sim/recording", query={"kind": kind}, raw=True)


# ---- the microphone ------------------------------------------------------------------------------------------------


def _sounddevice():
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise RoomError(f"This copy of flacmn can't record: {exc}") from exc
    return sounddevice


def microphones(ask: bool = False) -> list:
    """Every input the computer sees: {"name", "default", "rate"} (the rate it will record at: 48 kHz when it can)."""
    sd = _sounddevice()
    try:
        default_in = sd.default.device[0]
    except Exception:
        default_in = -1
    out = []
    for d in sd.query_devices():
        if d["max_input_channels"] < 1:
            continue
        try:
            sd.check_input_settings(device=d["index"], samplerate=RATE, channels=1, dtype="float32")
            rate = RATE
        except Exception:
            rate = int(d["default_samplerate"])
        out.append({"name": d["name"], "default": d["index"] == default_in, "rate": rate})
    out.sort(key=lambda m: not m["default"])  # the computer's own choice first
    if ask and out:
        ask_permission(sd)
    return out


def ask_permission(sd) -> None:
    """Open the default input for a moment, so macOS asks whether flacmn may use the microphone as Tune your room
    opens, not in the middle of the room's quiet (which would then be silence)."""
    import sys

    if sys.platform != "darwin":
        return
    try:
        with sd.InputStream(channels=1, dtype="float32"):
            time.sleep(0.05)
    except Exception:  # no permission or no input: the check says so later
        pass


class Recorder:
    """Records one microphone's first channel in the background, from start() to stop()."""

    def __init__(self, name: str):
        sd = _sounddevice()
        self.sd = sd
        self.index = next(
            (d["index"] for d in sd.query_devices() if d["name"] == name and d["max_input_channels"] > 0), None
        )
        if self.index is None:
            raise RoomError(f"{name} isn't connected.")
        try:
            sd.check_input_settings(device=self.index, samplerate=RATE, channels=1, dtype="float32")
            self.rate = RATE
        except Exception:
            self.rate = int(sd.query_devices(self.index)["default_samplerate"])
        self.blocks: list = []
        self.overflowed = False
        self.stream = None

    def _take(self, data, frames, t, status):
        if status and status.input_overflow:
            self.overflowed = True
        self.blocks.append(data[:, 0].copy())

    def start(self) -> None:
        try:
            self.stream = self.sd.InputStream(
                device=self.index, samplerate=self.rate, channels=1, dtype="float32", callback=self._take
            )
            self.stream.start()
        except Exception as exc:
            raise RoomError(f"The microphone couldn't start recording: {exc}") from exc

    def stop(self) -> np.ndarray:
        """The recording, at 48 kHz."""
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            finally:
                self.stream = None
        x = np.concatenate(self.blocks) if self.blocks else np.zeros(0, np.float32)
        return resample(x.astype(np.float64), self.rate)

    def record(self, seconds: float) -> np.ndarray:
        self.start()
        try:
            time.sleep(seconds)
        finally:
            x = self.stop()
        return x


def resample(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE or len(x) == 0:
        return x
    from scipy.signal import resample_poly

    g = math.gcd(RATE, int(rate))
    return resample_poly(x, RATE // g, int(rate) // g)


def levels(x: np.ndarray) -> tuple:
    """(peak, rms) in dB of full scale."""
    if len(x) == 0:
        return (-200.0, -200.0)
    peak = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(np.square(x))))
    return (20 * math.log10(max(peak, 1e-10)), 20 * math.log10(max(rms, 1e-10)))


def silence_hint() -> str:
    import sys

    if sys.platform == "darwin":
        return "Microphone silent. Allow flacmn in System Settings › Privacy & Security › Microphone."
    if sys.platform.startswith("win"):
        return "Microphone silent. Allow desktop apps in Settings › Privacy & security › Microphone."
    return "Microphone silent: muted, or the wrong one?"


def check(x: np.ndarray, *, sweep: bool) -> None:
    peak, rms = levels(x)
    if rms < SILENT_DB:
        raise RoomError(silence_hint())
    if sweep and peak > CLIPPED_DB:
        raise RoomError("Microphone overloaded: lower its input level, then measure again.", 422)


# ---- a measurement microphone's calibration file -------------------------------------------------------------------


def read_calibration(path: str) -> tuple:
    """(freqs, dB) from a calibration file: lines of frequency, dB (and maybe phase), anything else skipped (UMIK-1's
    "Sens Factor" line, REW's * comments)."""
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RoomError(f"The calibration file couldn't be read: {exc.strerror or exc}.") from exc
    pts = []
    for line in text.splitlines():
        parts = re.split(r"[\s,;]+", line.strip())
        if len(parts) < 2:
            continue
        try:
            f, db = float(parts[0]), float(parts[1])
        except ValueError:
            continue
        if f > 0 and math.isfinite(db):
            pts.append((f, db))
    if len(pts) < 10:
        raise RoomError("That isn't a calibration file: it needs lines of frequency and dB.")
    pts.sort()
    f = np.array([p[0] for p in pts])
    db = np.array([p[1] for p in pts])
    return f, db


def calibrate(x: np.ndarray, cal: tuple) -> np.ndarray:
    """Take the microphone's own response (the file's dB, held flat beyond its ends) out of a recording."""
    if len(x) == 0:
        return x
    f_cal, db_cal = cal
    n = 1 << int(math.ceil(math.log2(len(x))))
    spec = np.fft.rfft(x, n)
    f = np.fft.rfftfreq(n, 1 / RATE)
    lf = np.log10(np.maximum(f, f_cal[0] * 0.5))
    db = np.interp(lf, np.log10(f_cal), db_cal)
    db -= np.interp(math.log10(1000.0), np.log10(f_cal), db_cal)  # level kept at 1 kHz
    return np.fft.irfft(spec * 10 ** (-db / 20), n)[: len(x)]


def wav_bytes(x: np.ndarray, rate: int = RATE) -> bytes:
    """Mono 24-bit PCM."""
    x = np.clip(np.asarray(x, float), -1.0, 1.0 - 1e-9)
    v = np.round(x * (1 << 23)).astype(np.int32)
    v = np.clip(v, -(1 << 23), (1 << 23) - 1) & 0xFFFFFF
    raw = np.column_stack([v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF]).astype(np.uint8).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(3)
        w.setframerate(rate)
        w.writeframes(raw)
    return buf.getvalue()


# ---- one tuning, start to end ----------------------------------------------------------------------------------------


class Tuning:
    """The session in progress: which deck, which microphone, how far it has got. One at a time (one microphone)."""

    def __init__(self, client: Client, mic: str, calibration: str = "", source: str = "computer"):
        self.client, self.mic, self.calibration_path = client, mic, calibration
        self.cal = read_calibration(calibration) if calibration else None
        self.source = source
        self.session: dict | None = None
        self.done = 0
        self.lock = threading.Lock()

    def _prepare(self, x: np.ndarray, sweep: bool) -> bytes:
        check(x, sweep=sweep)
        if self.cal is not None:
            x = calibrate(x, self.cal)
        return wav_bytes(x)

    def begin(self) -> dict:
        """The room's quiet first (3 s), then the session, then the quiet sent. -> {"positions", "noise_db",
        "simulated"}"""
        with self.lock:
            quiet = None
            err = None
            try:
                quiet = Recorder(self.mic).record(QUIET_SECONDS)
            except RoomError as exc:
                err = exc  # fine for a simulated deck; said below if not
            model = self.mic + (" (calibrated)" if self.cal is not None else "")
            s = self.session = self.client.start(model=model, source=self.source)
            if s.get("simulated"):
                wav = self.client.simulated("quiet")
            else:
                if quiet is None:
                    raise err or RoomError("The microphone couldn't record.")
                wav = self._prepare(quiet, sweep=False)
            noise = self.client.quiet(wav)
            self.done = 0
            return {
                "positions": int(s.get("positions") or 5),
                "noise_db": round(noise, 1),
                "simulated": bool(s.get("simulated")),
            }

    def measure(self) -> dict:
        """Record while the deck plays the next position's sweep, and send it. -> {"position", "of", "snr_db",
        "complete"}; RoomError with status 422 when the position should be measured again."""
        with self.lock:
            s = self.session
            if s is None:
                raise RoomError("Start again: the measuring was interrupted.", 409)
            if s.get("simulated"):
                self.client.play()
                wav = self.client.simulated("sweep")
            else:
                rec = Recorder(self.mic)
                rec.start()  # just before the deck plays (it leads with 0.3 s of quiet)
                try:
                    self.client.play()
                    time.sleep(AFTER_PLAY)
                finally:
                    x = rec.stop()
                wav = self._prepare(x, sweep=True)
            got = self.client.sweep(wav)
            self.done = int(got.get("position") or self.done + 1)
            of = int(got.get("of") or s.get("positions") or 5)
            return {"position": self.done, "of": of, "snr_db": got.get("snr_db"), "complete": self.done >= of}
