"""Writing the card, then reading it all back to check it.

The first 4 MB (the partition table and the start of the boot partition) go last, so a card that was pulled out or
failed half way never looks like a deck that boots. The read-back compares every byte with what was meant to be
written.

- macOS: the card is unmounted (diskutil), then opened through authopen, which asks for an administrator's password
  in macOS's own window and hands this app the open card. The app itself never runs as root. Ejected after.
- Windows: writing a disk needs an administrator, so the write runs in a second copy of the app started with
  Windows' own "allow this app to make changes" prompt (helper.py). It checks the disk again itself, takes the
  card's volumes offline, writes, reads back and reports progress through a small file.
- A file (LIBMN_DECK_CARD) is written directly.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from collections.abc import Callable

from .. import binaries
from ..events import Cancelled, check
from .cards import Card

CHUNK = 4 << 20
HEAD = 4 << 20  # written last
SECTOR = 512


class WriteError(RuntimeError):
    pass


def _order(size: int) -> list:
    """(offset, length) of each chunk to write: everything after HEAD, then HEAD."""
    out = [(o, min(CHUNK, size - o)) for o in range(HEAD, size, CHUNK)]
    return out + [(o, min(CHUNK, size - o, HEAD - o)) for o in range(0, min(HEAD, size), CHUNK)]


def _padded(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % SECTOR)


def write_and_verify(
    pwrite: Callable[[int, bytes], None],
    pread: Callable[[int, int], bytes],
    sync: Callable[[], None],
    image,
    progress: Callable[[dict], None],
    cancelled: Callable[[], bool],
) -> dict:
    """Write `image` (an Overlay) through pwrite, then read it back through pread and compare."""
    size = image.size
    if size % SECTOR:
        size += SECTOR - size % SECTOR
    start, done = time.monotonic(), 0
    for offset, n in _order(image.size):
        check(cancelled)
        pwrite(offset, _padded(image.pread(offset, n)))
        done += n
        progress({"stage": "write", "done": done, "total": image.size})
    sync()
    wrote = time.monotonic() - start
    done = 0
    for offset in range(0, image.size, CHUNK):
        check(cancelled)
        want = _padded(image.pread(offset, min(CHUNK, image.size - offset)))
        got = pread(offset, len(want))
        if got != want:
            raise WriteError(
                f"the card didn't read back what was written ({offset // (1 << 20)} MB in): "
                "it may be worn out or fake; try another card"
            )
        done += len(want)
        progress({"stage": "verify", "done": min(done, image.size), "total": image.size})
    return {"bytes": image.size, "write_seconds": round(wrote, 1), "seconds": round(time.monotonic() - start, 1)}


# ---- a file ----------------------------------------------------------------------------------------------------------
def _write_file(card: Card, image, progress, cancelled) -> dict:
    with open(card.device, "r+b") as f:

        def pwrite(off, data):
            f.seek(off)
            f.write(data)

        def pread(off, n):
            f.seek(off)
            return f.read(n)

        def sync():
            f.flush()
            os.fsync(f.fileno())

        return write_and_verify(pwrite, pread, sync, image, progress, cancelled)


# ---- macOS -----------------------------------------------------------------------------------------------------------
def _diskutil(*args, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["diskutil", *args], capture_output=True, text=True, timeout=timeout, **binaries.NO_WINDOW)


def _authopen(raw: str) -> int:
    """An open file descriptor for the raw disk, after macOS asks for an administrator's password."""
    ours, theirs = socket.socketpair()
    try:
        p = subprocess.Popen(
            ["/usr/libexec/authopen", "-stdoutpipe", "-o", str(os.O_RDWR), raw],
            stdout=theirs,
            stderr=subprocess.PIPE,
            **binaries.NO_WINDOW,
        )
        theirs.close()
        try:
            _msg, fds, _flags, _addr = socket.recv_fds(ours, 1024, 1)
        except OSError:
            fds = []
        err = p.communicate(timeout=600)[1].decode("utf-8", "replace").strip()
    finally:
        ours.close()
    if not fds:
        raise WriteError(
            "macOS didn't allow writing the card"
            + (f" ({err})" if err else "")
            + ": the password is needed to write a whole card"
        )
    return fds[0]


def _write_mac(card: Card, image, progress, cancelled) -> dict:
    disk = card.device  # /dev/diskN
    raw = disk.replace("/dev/disk", "/dev/rdisk")
    r = _diskutil("unmountDisk", disk)
    if r.returncode != 0:
        raise WriteError("the card couldn't be unmounted: close anything showing what's on it, then try again")
    progress({"stage": "authorise"})
    fd = _authopen(raw)
    try:

        def pwrite(off, data):
            view = memoryview(data)
            while view:
                n = os.pwrite(fd, view, off)
                view, off = view[n:], off + n

        def pread(off, n):
            out = bytearray()
            while len(out) < n:
                b = os.pread(fd, n - len(out), off + len(out))
                if not b:
                    break
                out += b
            return bytes(out)

        result = write_and_verify(pwrite, pread, lambda: os.fsync(fd), image, progress, cancelled)
    finally:
        os.close(fd)
    _diskutil("eject", disk)
    return result


# ---- Windows ---------------------------------------------------------------------------------------------------------
def helper_command(job_file: str) -> tuple:
    """(program, arguments) that start the writer: the app itself when packaged, else this Python."""
    if getattr(sys, "frozen", False):
        return sys.executable, f'--deck-write "{job_file}"'
    return sys.executable, f'-m libmn.deck.helper "{job_file}"'


def _run_elevated(program: str, params: str) -> object:
    """Start a process through Windows' elevation prompt; the process handle, or WriteError if it's turned down."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040 | 0x00000400  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb, info.lpFile, info.lpParameters, info.nShow = "runas", program, params, 0
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.GetLastError() == 1223:  # ERROR_CANCELLED: No on the prompt
            raise WriteError("Windows didn't allow writing the card: say Yes when it asks")
        raise WriteError(f"the card writer couldn't start (Windows error {ctypes.GetLastError()})")
    return info.hProcess


def _write_windows(card: Card, image, progress, cancelled) -> dict:
    import ctypes

    work = Path(tempfile.mkdtemp(prefix="flacmn-deck-"))
    pages, status, stop = work / "pages.bin", work / "progress.jsonl", work / "cancel"
    image.save_pages(pages)
    job = work / "job.json"
    job.write_text(
        json.dumps(
            {
                "image": str(image.path),
                "pages": str(pages),
                "disk": int(card.id),
                "size": card.size,
                "serial": card.serial,
                "name": card.name,
                "progress": str(status),
                "cancel": str(stop),
            }
        ),
        encoding="utf-8",
    )
    progress({"stage": "authorise"})
    handle = _run_elevated(*helper_command(str(job)))
    seen, last = 0, {}
    try:
        while True:
            if cancelled():
                stop.write_text("1")
            finished = ctypes.windll.kernel32.WaitForSingleObject(handle, 500) == 0
            if status.exists():
                lines = status.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in lines[seen:]:
                    try:
                        last = json.loads(line)
                    except ValueError:
                        continue
                    if last.get("stage"):
                        progress(last)
                seen = len(lines)
            if finished:
                break
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    if last.get("state") == "done":
        return last.get("result", {})
    if last.get("state") == "cancelled" or cancelled():
        raise Cancelled()
    raise WriteError(last.get("error") or "the card writer stopped without saying why")


def write(
    card: Card, image, progress: Callable[[dict], None] = lambda e: None, cancelled: Callable[[], bool] = lambda: False
) -> dict:
    if card.id.startswith("file:"):
        return _write_file(card, image, progress, cancelled)
    if sys.platform == "darwin":
        return _write_mac(card, image, progress, cancelled)
    if sys.platform == "win32":
        return _write_windows(card, image, progress, cancelled)
    raise WriteError("writing a card is for macOS and Windows")
