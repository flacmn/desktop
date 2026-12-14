"""Audio inputs: where a recording's samples come from.

An input hands over blocks of samples as int32 arrays of shape (frames, channels) holding `bits`-bit values (24-bit
audio runs from -2**23 to 2**23 - 1), each with a flag that is True when the computer dropped audio just before the
block (an overflow: the recording has a gap there, of unknown length).

  DeviceInput  any input the computer sees: an audio interface's line or S/PDIF input, a USB turntable or cassette
               deck, the built-in line in. Read through PortAudio (sounddevice, MIT), imported only when used, so the
               rest of the app runs without it.
  SystemInput  the Mac's own sound: whatever it plays (a video, a browser, flacmn itself), taken digitally before the
               speakers by the flacmn-syscapture helper (ScreenCaptureKit, macOS 13 or later), at 48 kHz.
  FileInput    a file or an array played as if it were the source, with faults added (gain, a DC offset, a noise
               floor, silence before and after, dropped buffers), so recording is tested without hardware.
               $LIBMN_CAPTURE_FILE puts one in the list of inputs while developing.
"""

from __future__ import annotations

import os
import select
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .. import binaries

RATES = (44100, 48000, 88200, 96000, 176400, 192000)
DEFAULT_RATE = 96000  # analog sources: 24-bit/96 kHz unless the user picks another
DEFAULT_BITS = 24


class InputError(RuntimeError):
    pass


@dataclass
class InputInfo:
    id: str  # "device:<name>", "system:mac" or "file:<path>"
    name: str
    kind: str  # device | system | file
    channels: int = 2
    rate: int = DEFAULT_RATE  # the rate it will record at
    bits: int = DEFAULT_BITS
    rates: list = field(default_factory=list)  # the rates it can record at, best guess for a device

    def to_dict(self) -> dict:
        return asdict(self)


class Input:
    info: InputInfo

    def open(self) -> None:
        pass

    def read(self, frames: int) -> tuple:
        """(samples, overflowed). Fewer frames than asked, or none, only at the end of a file input."""
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self) -> Input:
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def full_scale(bits: int) -> int:
    return (1 << (bits - 1)) - 1


# ---- a device through PortAudio ----------------------------------------------------------------------------------------


def _sounddevice():
    try:
        import sounddevice
    except (ImportError, OSError) as exc:  # OSError: the module is there but PortAudio isn't (Linux)
        raise InputError(f"recording needs the sounddevice package and PortAudio: {exc}") from exc
    return sounddevice


class DeviceInput(Input):
    def __init__(self, name: str, *, rate: int = DEFAULT_RATE, channels: int = 2, bits: int = DEFAULT_BITS):
        if bits not in (16, 24):
            raise InputError("recordings are 16 or 24 bit")
        self.info = InputInfo(id=f"device:{name}", name=name, kind="device", channels=channels, rate=rate, bits=bits)
        self._stream = None

    @staticmethod
    def list() -> list:
        """Every input the computer sees, with the rates it accepts (checked, not just its default)."""
        sd = _sounddevice()
        out = []
        for d in sd.query_devices():
            if d["max_input_channels"] < 1:
                continue
            channels = min(2, d["max_input_channels"])
            rates = []
            for r in RATES:
                try:
                    sd.check_input_settings(device=d["index"], samplerate=r, channels=channels, dtype="int32")
                    rates.append(r)
                except Exception:  # a rate the device refuses is left out
                    pass
            rate = DEFAULT_RATE if DEFAULT_RATE in rates else (max(rates) if rates else int(d["default_samplerate"]))
            out.append(
                InputInfo(
                    id=f"device:{d['name']}", name=d["name"], kind="device", channels=channels, rate=rate, rates=rates
                )
            )
        return out

    def _index(self, sd) -> int:
        for d in sd.query_devices():  # by name: indices change when a device is plugged in
            if d["name"] == self.info.name and d["max_input_channels"] > 0:
                return d["index"]
        raise InputError(f"{self.info.name} isn't connected")

    def open(self) -> None:
        sd = _sounddevice()
        self._stream = sd.InputStream(
            device=self._index(sd),
            samplerate=self.info.rate,
            channels=self.info.channels,
            dtype="int32",
            latency="high",
        )
        self._stream.start()

    def read(self, frames: int) -> tuple:
        data, overflowed = self._stream.read(frames)
        return np.asarray(data, dtype=np.int32) >> (32 - self.info.bits), bool(overflowed)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None


# ---- the Mac's own sound ------------------------------------------------------------------------------------------------

SYSTEM_RATE = 48000  # ScreenCaptureKit gives 8, 16, 24 or 48 kHz
PERMISSION = (
    "flacmn needs the Screen & System Audio Recording permission to hear this Mac's sound: open System "
    "Settings › Privacy & Security › Screen & System Audio Recording, turn flacmn on (if it's on already, "
    "turn it off and on again: a new version of flacmn needs it again), then quit flacmn and open it again"
)


def system_helper() -> str | None:
    """The flacmn-syscapture helper: $LIBMN_SYSCAPTURE (tests use a stand-in there), else the one bundled with the
    app, on a Mac only."""
    env = os.environ.get("LIBMN_SYSCAPTURE", "").strip()
    if env:
        return env
    if sys.platform != "darwin":
        return None
    import platform

    try:
        if int(platform.mac_ver()[0].split(".")[0]) < 13:  # ScreenCaptureKit's sound came with macOS 13
            return None
    except ValueError:
        pass
    return binaries.find("flacmn-syscapture")


class SystemInput(Input):
    """Everything the Mac plays, as it goes to the speakers. The helper writes 32-bit float frames; they're scaled to `bits` with no other change, so a 16- or
    24-bit source played without a change of rate or volume arrives bit for bit."""

    ID = "system:mac"

    def __init__(self, *, bits: int = DEFAULT_BITS, helper: str | None = None, start_timeout: float = 60.0):
        if bits not in (16, 24):
            raise InputError("recordings are 16 or 24 bit")
        self.info = self.describe(bits)
        self.helper = helper or system_helper()
        self.start_timeout = start_timeout
        self._proc: subprocess.Popen | None = None
        self._lines: list = []
        self._gaps = 0
        self._seen = 0
        self._started = threading.Event()
        self._running = False  # it said "started"
        self._spare = b""

    @classmethod
    def describe(cls, bits: int = DEFAULT_BITS) -> InputInfo:
        return InputInfo(
            id=cls.ID,
            name="This Mac's sound",
            kind="system",
            channels=2,
            rate=SYSTEM_RATE,
            bits=bits,
            rates=[SYSTEM_RATE],
        )

    @classmethod
    def list(cls) -> list:
        return [cls.describe()] if system_helper() else []

    def _errors(self) -> None:
        for raw in iter(self._proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line == "started":
                self._running = True
                self._started.set()
            elif line.startswith("gap"):
                self._gaps += 1
            elif line:
                self._lines.append(line)
        self._started.set()  # it ended: open() stops waiting

    def _failed(self) -> InputError:
        code = self._proc.poll() if self._proc else None
        if code == 3:
            return InputError(PERMISSION)
        said = next(
            (l[6:] for l in reversed(self._lines) if l.startswith("error ")), self._lines[-1] if self._lines else ""
        )
        if "no display" in said:  # macOS hands over no screen, so no sound, while it is locked
            return InputError("this Mac's screen is locked or asleep: unlock it to record this Mac's sound")
        return InputError("this Mac's sound couldn't be recorded" + (f": {said}" if said else ""))

    def open(self) -> None:
        if not self.helper:
            raise InputError("recording this Mac's sound needs macOS 13 or later and the flacmn-syscapture helper")
        self._proc = subprocess.Popen(
            [self.helper, "--rate", str(self.info.rate), "--channels", str(self.info.channels)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **binaries.NO_WINDOW,
        )
        threading.Thread(target=self._errors, name="flacmn-syscapture-errors", daemon=True).start()
        answered = self._started.wait(self.start_timeout)
        if answered and not self._running:  # it ended without starting: wait for its exit code
            try:
                self._proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        if not self._running or self._proc.poll() is not None:
            err = (
                self._failed()
                if self._proc.poll() is not None
                else InputError(
                    "this Mac's sound didn't start. If macOS asked to let flacmn record the screen and system audio, allow "
                    "it and try again. If it didn't ask: open System Settings › Privacy & Security › Screen & System Audio "
                    "Recording, turn flacmn off and on again (or add it with +), then quit flacmn and open it again"
                )
            )
            self.close()
            raise err

    def read(self, frames: int) -> tuple:
        want = frames * self.info.channels * 4
        data, fd = self._spare, self._proc.stdout.fileno()
        while len(data) < want:
            ready, _, _ = select.select([fd], [], [], 5.0)
            chunk = os.read(fd, want - len(data)) if ready else b""
            if not chunk:
                raise (
                    self._failed()
                    if self._proc.poll() is not None or ready
                    else InputError("this Mac's sound stopped arriving")
                )
            data += chunk
        self._spare = data[want:]
        x = np.frombuffer(data[:want], dtype="<f4").reshape(-1, self.info.channels)
        scale = 1 << (self.info.bits - 1)
        out = np.clip(np.round(x.astype(np.float64) * scale), -scale, scale - 1).astype(np.int32)
        overflowed, self._seen = self._gaps > self._seen, self._gaps
        return out, overflowed

    def close(self) -> None:
        p, self._proc = self._proc, None
        if p is None:
            return
        try:
            p.stdin.close()
            p.terminate()
            p.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()
        for f in (p.stdout, p.stderr):
            try:
                f.close()
            except OSError:
                pass


# ---- a file standing in for a source ---------------------------------------------------------------------------------


@dataclass
class Faults:
    gain_db: float = 0.0  # too much makes it clip
    dc: float = 0.0  # a constant offset, as a fraction of full scale
    noise_db: float | None = None  # a noise floor (surface noise, hiss) in dBFS RMS, all the way through
    lead_in: float = 0.0  # seconds of the noise floor alone before the audio (the needle in the lead-in)
    run_out: float = 0.0  # and after it (the run-out groove)
    drops: list = field(default_factory=list)  # (second, milliseconds): audio the computer lost there
    fail_at: float | None = None  # the input stops working at this second (a device unplugged)
    seed: int = 1


def decode(path: Path, rate: int, channels: int = 2, *, start: float = 0.0, seconds: float | None = None) -> np.ndarray:
    """A file (or `seconds` of it from `start`) as float32 samples in [-1, 1], resampled to `rate` (ffmpeg)."""
    exe = binaries.ffmpeg()
    if not exe:
        raise InputError("ffmpeg was not found, so the file can't be played as an input")
    part = (["-ss", f"{start:.6f}"] if start else []) + (["-t", f"{seconds:.6f}"] if seconds else [])
    proc = subprocess.run(
        [exe, "-v", "error", *part, "-i", str(path), "-f", "f32le", "-ac", str(channels), "-ar", str(rate), "-"],
        capture_output=True,
        **binaries.NO_WINDOW,
    )
    if proc.returncode != 0:
        raise InputError(f"couldn't read {path.name}: {proc.stderr.decode('utf-8', 'replace').strip()[-200:]}")
    return np.frombuffer(proc.stdout, dtype="<f4").reshape(-1, channels)


class FileInput(Input):
    """Audio played as if it came from a source. `realtime` paces reads to the clock, as a device would."""

    def __init__(
        self,
        audio: np.ndarray,
        *,
        rate: int = DEFAULT_RATE,
        bits: int = DEFAULT_BITS,
        faults: Faults | None = None,
        realtime: bool = False,
        name: str = "Test input",
        id: str = "file:",
    ):
        x = np.asarray(audio, dtype=np.float64)
        if x.ndim == 1:
            x = x[:, None]
        f = faults or Faults()
        rng = np.random.default_rng(f.seed)
        pad = lambda s: np.zeros((int(round(s * rate)), x.shape[1]))
        x = np.concatenate([pad(f.lead_in), x * 10 ** (f.gain_db / 20), pad(f.run_out)])
        if f.noise_db is not None:
            x = x + rng.normal(0, 10 ** (f.noise_db / 20), x.shape)
        x = x + f.dc
        top = full_scale(bits)
        self.samples = np.clip(np.round(x * top), -top - 1, top).astype(np.int32)  # what a perfect recording holds
        self.faults = f
        self.realtime = realtime
        self.info = InputInfo(id=id, name=name, kind="file", channels=x.shape[1], rate=rate, bits=bits, rates=[rate])
        self._lost = sorted((int(s * rate), int(s * rate + ms * rate / 1000)) for s, ms in f.drops)
        self._pos = 0
        self._t0 = 0.0

    @classmethod
    def from_file(cls, path, **kw) -> FileInput:
        path = Path(path)
        rate = kw.get("rate", DEFAULT_RATE)
        return cls(decode(path, rate), name=path.stem, id=f"file:{path}", **kw)

    @classmethod
    def from_env(cls) -> FileInput | None:
        """The input $LIBMN_CAPTURE_FILE names, played in real time with a quiet noise floor and 3 s lead-in and
        run-out, like a record; None when it isn't set."""
        path = os.environ.get("LIBMN_CAPTURE_FILE", "").strip()
        if not path:
            return None
        return cls.from_file(path, realtime=True, faults=Faults(noise_db=-66, lead_in=3, run_out=30))

    def open(self) -> None:
        self._pos = 0
        self._t0 = time.monotonic()

    def read(self, frames: int) -> tuple:
        f, rate = self.faults, self.info.rate
        if f.fail_at is not None and self._pos >= f.fail_at * rate:
            raise InputError("the input stopped answering")
        overflowed, parts, want = False, [], frames
        for a, b in self._lost:  # a drop inside this block: its frames never arrive
            if self._pos <= a < self._pos + want:
                parts.append(self.samples[self._pos : a])
                want -= a - self._pos
                self._pos = b
                overflowed = True
        parts.append(self.samples[self._pos : self._pos + want])
        self._pos += want
        out = np.concatenate(parts) if len(parts) > 1 else parts[0]
        if self.realtime:
            wait = self._t0 + self._pos / rate - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        return out, overflowed
