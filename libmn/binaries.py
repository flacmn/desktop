"""Where the external tools (flac, ffmpeg) live.

A packaged app ships its own copies in a `bin/` folder next to the code (PyInstaller unpacks it under
`sys._MEIPASS`). A source checkout uses the copies the packaging scripts fetched into `packaging/bin/`, if any, then
whatever is installed. Order: $LIBMN_BIN, the bundled `bin/`, `packaging/bin/`, then PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TOOLS = ("flac", "ffmpeg")

# Pass to every subprocess call that runs a tool: on Windows a windowed app has no console, so each console program it
# starts (ffmpeg, flac) would otherwise flash up a terminal window of its own. Nothing elsewhere.
NO_WINDOW: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
SOURCE_BIN = Path(__file__).resolve().parent.parent / "packaging" / "bin"


def bundled_dirs() -> list:
    dirs = []
    if os.environ.get("LIBMN_BIN"):
        dirs.append(Path(os.environ["LIBMN_BIN"]).expanduser())
    base = getattr(sys, "_MEIPASS", None)
    if base:
        dirs.append(Path(base) / "bin")
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent / "bin")
    else:  # a source checkout: tools fetched by packaging/tools/fetch_*.
        dirs.append(SOURCE_BIN)
    return dirs


def find(name: str) -> str | None:
    """Full path to a tool, or None when it is not available."""
    exe = f"{name}.exe" if os.name == "nt" else name
    for d in bundled_dirs():
        candidate = d / exe
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def flac() -> str | None:
    return find("flac")


def ffmpeg() -> str | None:
    return find("ffmpeg")


def status() -> dict:
    """{tool: path or None}, for a settings or diagnostics screen."""
    return {t: find(t) for t in TOOLS}


def run_cancellable(
    cmd: list, *, cancel=None, timeout: float = 1800, poll: float = 0.25
) -> subprocess.CompletedProcess:
    """subprocess.run(cmd, capture_output=True) that looks at `cancel` every `poll` seconds while the command runs,
    and kills it when cancel turns true (raising events.Cancelled) or after `timeout` (subprocess.TimeoutExpired).
    For ffmpeg converting a long file: Cancel stops it mid-file, not when the file is done."""
    import time

    from .events import Cancelled

    posix = sys.platform != "win32"
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=posix,
        **NO_WINDOW,
    )  # its own group: a kill reaches its children
    deadline = time.monotonic() + timeout
    while True:
        try:
            out, err = proc.communicate(timeout=poll)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            stop = cancel is not None and cancel()
            if stop or time.monotonic() > deadline:
                if posix:
                    import signal

                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
                proc.communicate()
                if stop:
                    raise Cancelled() from None
                raise subprocess.TimeoutExpired(cmd, timeout) from None
