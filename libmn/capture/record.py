"""Recording a side: from an input straight into a FLAC file, as the audio arrives.

The samples go to the flac encoder through a pipe as they are read, so a crash, a full disk or a closed window loses
seconds, not a side: a cut-off FLAC file is readable to its last whole frame (transfer.py recovers one). Reading and
writing run on separate threads, so a slow disk never makes the input drop audio.

Nothing is hidden: audio the computer dropped (an overflow) is marked with its time, and so is clipping (samples at
full scale, joined when they are less than half a second apart). Either flags the side to be recorded again.

A side stops by itself after `silence_stop` seconds of silence (the run-out groove, the end of a tape), but only once
something louder than the silence has been heard, so starting before the needle drops is fine. Silence is a
one-second window whose RMS is under `silence_db` on every channel.
"""

from __future__ import annotations

import hashlib
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from collections.abc import Callable

import numpy as np

from .. import binaries
from ..events import Progress, noop
from .inputs import Input, InputError, full_scale
from .levels import Meter, db

BLOCK_SECONDS = 0.1
SILENCE_STOP = 20.0  # seconds of silence that end a side
PREROLL = 0.5  # seconds kept from before the sound, when waiting for it
SILENCE_DB = -50.0  # dBFS RMS; a quiet run-out groove is about -60, a worn one -45 (phase 0 measures real ones)
CLIP_JOIN = 0.5  # clipped stretches closer than this are one mark
MIN_FREE = 200 * 10**6  # bytes the disk must keep free while recording
SPACE_CHECK = 5.0  # seconds between free-space checks
START_ROOM = 600  # seconds of recording that must fit before starting


class RecordError(RuntimeError):
    pass


@dataclass
class Side:
    name: str  # A, B, C...
    file: str  # in the transfer folder
    rate: int
    channels: int
    bits: int
    started: str = ""
    frames: int = 0
    stopped: str = ""  # silence | user | limit | ended | space | error | interrupted; "" while recording
    error: str = ""
    peak_db: list = field(default_factory=list)
    true_peak_db: list = field(default_factory=list)
    xruns: list = field(default_factory=list)  # seconds where the computer dropped audio
    clips: list = field(default_factory=list)  # [start, end] seconds at full scale

    @property
    def seconds(self) -> float:
        return self.frames / self.rate if self.rate else 0.0

    def verdict(self) -> str:
        """ok | gaps | clipped | interrupted: anything but ok is worth recording again."""
        if self.stopped == "interrupted":
            return "interrupted"
        if self.xruns:
            return "gaps"
        if self.clips:
            return "clipped"
        return "ok"

    def to_dict(self) -> dict:
        return {**asdict(self), "seconds": round(self.seconds, 3), "verdict": self.verdict()}

    @classmethod
    def from_dict(cls, d: dict) -> Side:
        names = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in names})


def _flac() -> str:
    exe = binaries.flac()
    if not exe:
        raise RecordError("flac was not found, so nothing can be recorded")
    return exe


RAW = ["--force-raw-format", "--endian=little", "--sign=signed"]  # decoding to raw samples takes only these


def raw_args(rate: int, channels: int, bits: int) -> list:
    return [*RAW, f"--channels={channels}", f"--bps={bits}", f"--sample-rate={rate}"]


def pack(block: np.ndarray, bits: int) -> bytes:
    """Interleaved little-endian samples, 2 or 3 bytes each."""
    if bits == 16:
        return block.astype("<i2").tobytes()
    return np.ascontiguousarray(block, dtype="<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


class FlacWriter:
    """A FLAC file written as samples arrive: flac reads them from a pipe, fed from a queue by its own thread, and
    writes the FLAC to its standard output, which another thread puts on disk as it comes. On disk at once, so a crash
    loses at most a few KB: flac for Windows holds the first 10 MB of a file it writes itself in memory (about a
    minute of a 24-bit side), and a crash lost all of it. flac can't go back over a pipe to finish the header, so
    close() writes the length and the audio's MD5 into STREAMINFO itself."""

    def __init__(self, out: Path, rate: int, channels: int, bits: int):
        self.out, self.bits = out, bits
        self.proc = subprocess.Popen(
            [_flac(), "-5", "-s", "--no-seektable", *raw_args(rate, channels, bits), "-c", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **binaries.NO_WINDOW,
        )
        self.error = ""
        self.frames, self._md5 = 0, hashlib.md5()
        self._file = open(out, "wb")
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._feed, name="libmn-flac-writer", daemon=True)
        self._thread.start()
        self._drain = threading.Thread(target=self._save, name="libmn-flac-saver", daemon=True)
        self._drain.start()

    def _feed(self) -> None:
        while (block := self._q.get()) is not None:
            if self.error:
                continue
            data = pack(block, self.bits)
            try:
                self.proc.stdin.write(data)
            except (BrokenPipeError, OSError) as exc:
                self.error = f"flac stopped: {exc}"
                continue
            self._md5.update(data)  # FLAC's MD5 is of these very bytes: little-endian, packed
            self.frames += len(block)

    def _save(self) -> None:
        try:
            while chunk := self.proc.stdout.read1(65536):
                self._file.write(chunk)
                self._file.flush()
        except (OSError, ValueError) as exc:
            if not self.error:
                self.error = f"couldn't write {self.out.name}: {exc}"
        finally:  # flac ended (or was killed): the file is whole as far as it goes
            self._file.close()

    def write(self, block: np.ndarray) -> None:
        if self.error:
            raise RecordError(self.error)
        self._q.put(block)

    def close(self) -> None:
        self._q.put(None)
        self._thread.join()
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        err = self.proc.stderr.read().decode("utf-8", "replace").strip()
        self.proc.stderr.close()
        failed = self.proc.wait() != 0
        self._drain.join()
        self.proc.stdout.close()
        if failed and not self.error:
            self.error = f"flac failed: {err[-200:]}"
        if self.error:
            raise RecordError(self.error)
        finish_streaminfo(self.out, self.frames, self._md5.digest())


def finish_streaminfo(path: Path, frames: int, md5: bytes) -> None:
    """Write the total samples and the MD5 into a FLAC's STREAMINFO (flac leaves them empty when it writes to a pipe)."""
    with open(path, "r+b") as f:
        head = f.read(42)
        if head[:4] != b"fLaC" or head[4] & 0x7F != 0:
            raise RecordError(f"{path.name} doesn't start with a STREAMINFO block")
        packed = int.from_bytes(head[18:26], "big")
        packed = (packed & ~((1 << 36) - 1)) | (frames & ((1 << 36) - 1))
        f.seek(18)
        f.write(packed.to_bytes(8, "big") + md5)


def check_flac(path: Path) -> None:
    proc = subprocess.run([_flac(), "-t", "-s", str(path)], capture_output=True, **binaries.NO_WINDOW)
    if proc.returncode != 0:
        raise RecordError(f"{path.name} didn't decode cleanly: {proc.stderr.decode('utf-8', 'replace').strip()[-200:]}")


def bytes_per_second(rate: int, channels: int, bits: int) -> int:
    return rate * channels * bits // 8  # as WAV: FLAC is smaller, so this errs on the safe side


def free_space(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def check_room(folder: Path, rate: int, channels: int, bits: int, min_free: int = MIN_FREE) -> None:
    if free_space(folder) < min_free + START_ROOM * bytes_per_second(rate, channels, bits):
        raise RecordError("there isn't room on the disk for ten minutes of recording")


def record_side(
    inp: Input,
    side: Side,
    folder: Path,
    *,
    stop: Callable[[], bool] | None = None,
    silence_stop: float | None = SILENCE_STOP,
    silence_db: float = SILENCE_DB,
    max_seconds: float | None = None,
    min_free: int = MIN_FREE,
    progress: Progress = noop,
    on_start: Callable[[], None] | None = None,
    wait_for_sound: bool = False,
) -> Side:
    """Record one side into folder/side.file until it ends; returns the side, filled in. The input must match the
    side's rate, channels and bits. `on_start` runs once the file is open (transfer.py saves the side as recording,
    so a crash leaves it to be recovered). `wait_for_sound`: nothing is kept until the input is louder than
    `silence_db` (and PREROLL seconds before that, so the first note isn't clipped); stopped before then, it raises."""
    info = inp.info
    if (info.rate, info.channels, info.bits) != (side.rate, side.channels, side.bits):
        raise RecordError("the input's format doesn't match the side's")
    rate = side.rate
    check_room(folder, side.rate, side.channels, side.bits, min_free)
    block = max(1, int(rate * BLOCK_SECONDS))
    top = full_scale(side.bits)
    meter = Meter(side.channels, side.bits)
    window, sumsq = 0, np.zeros(side.channels)
    heard, quiet = False, 0.0
    waiting, preroll = wait_for_sound, []
    next_space = SPACE_CHECK
    side.started = side.started or time.strftime("%Y-%m-%dT%H:%M:%S")
    writer = FlacWriter(folder / side.file, side.rate, side.channels, side.bits)
    try:
        if on_start:
            on_start()
        inp.open()
        try:
            while True:
                if stop is not None and stop():
                    side.stopped = "user"
                    break
                if max_seconds is not None and side.seconds >= max_seconds:
                    side.stopped = "limit"
                    break
                try:
                    data, overflowed = inp.read(block)
                except (InputError, OSError) as exc:  # unplugged, or the driver gave up: keep what we have
                    side.stopped, side.error = "error", str(exc)
                    break
                t = side.seconds
                if overflowed:
                    side.xruns.append(round(t, 3))
                if not len(data):
                    side.stopped = "ended"
                    break
                if waiting:  # nothing kept until there is sound
                    block_db = max(db(v) for v in np.sqrt((data.astype(np.float64) ** 2).mean(axis=0)) / top)
                    preroll = [*preroll, data][-max(1, int(PREROLL / BLOCK_SECONDS)) :]
                    if block_db < silence_db:
                        progress(
                            {
                                "stage": "waiting",
                                "side": side.name,
                                "seconds": 0.0,
                                **meter.add(data),
                                "heard": False,
                                "quiet": 0.0,
                                "xruns": 0,
                                "clips": 0,
                                "waiting": True,
                            }
                        )
                        continue
                    waiting, heard = False, True
                    meter = Meter(side.channels, side.bits)  # the levels of what is kept, not the wait
                    data = np.concatenate(preroll)
                writer.write(data)
                side.frames += len(data)
                hit = np.flatnonzero((np.abs(data) >= top).any(axis=1))
                if hit.size:
                    a, b = t + hit[0] / rate, t + (hit[-1] + 1) / rate
                    if side.clips and a - side.clips[-1][1] < CLIP_JOIN:
                        side.clips[-1][1] = round(b, 3)
                    else:
                        side.clips.append([round(a, 3), round(b, 3)])
                levels = meter.add(data)
                sumsq += (data.astype(np.float64) ** 2).sum(axis=0)
                window += len(data)
                if window >= rate:  # a second's RMS: silence, or sound
                    rms_db = max(db(v) for v in np.sqrt(sumsq / window) / top)
                    window, sumsq = 0, np.zeros(side.channels)
                    if rms_db >= silence_db:
                        heard, quiet = True, 0.0
                    elif heard:
                        quiet += 1.0
                progress(
                    {
                        "stage": "recording",
                        "side": side.name,
                        "seconds": round(side.seconds, 2),
                        **levels,
                        "xruns": len(side.xruns),
                        "clips": len(side.clips),
                        "heard": heard,
                        "quiet": quiet,
                    }
                )
                if silence_stop and heard and quiet >= silence_stop:
                    side.stopped = "silence"
                    break
                if side.seconds >= next_space:
                    next_space += SPACE_CHECK
                    if free_space(folder) < min_free:
                        side.stopped, side.error = "space", "the disk is nearly full"
                        break
        finally:
            inp.close()
    finally:
        try:
            writer.close()
        except RecordError as exc:
            side.stopped, side.error = "error", str(exc)
    if wait_for_sound and not side.frames:
        (folder / side.file).unlink(missing_ok=True)
        raise RecordError("nothing was heard, so nothing was recorded")
    side.peak_db, side.true_peak_db = meter.totals()["peak_db"], meter.totals()["true_peak_db"]
    try:
        check_flac(folder / side.file)
    except RecordError as exc:
        side.stopped, side.error = "error", str(exc)
    progress(
        {
            "stage": "recorded",
            "side": side.name,
            "seconds": round(side.seconds, 2),
            "stopped": side.stopped,
            "verdict": side.verdict(),
        }
    )
    return side


def monitor(
    inp: Input, *, stop: Callable[[], bool], progress: Progress = noop, max_seconds: float | None = None
) -> dict:
    """Levels without recording, for setting the input gain: runs until `stop()`. Progress carries this block's levels
    and the loudest so far ("loudest"); returns the loudest levels heard, and for how long."""
    meter = Meter(inp.info.channels, inp.info.bits)
    block, seconds = max(1, int(inp.info.rate * BLOCK_SECONDS)), 0.0
    with inp:
        while not stop() and (max_seconds is None or seconds < max_seconds):
            data, _ = inp.read(block)
            if not len(data):
                break
            seconds += len(data) / inp.info.rate
            progress({"stage": "monitor", "seconds": round(seconds, 2), **meter.add(data), "loudest": meter.totals()})
    return {**meter.totals(), "seconds": round(seconds, 2)}
