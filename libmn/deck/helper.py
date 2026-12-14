"""The Windows card writer: run as administrator (writer._write_windows starts it through Windows' prompt) with a job
file naming the image, the replaced pages, the disk and where to report progress.

It trusts nothing it's handed about the disk: it reads the disk again, checks it's still the same card (number, size,
serial number) on the USB, SD or MMC bus and still passes the guard (cards.refuse), then takes its volumes offline,
clears its partition table, writes, reads back and puts the partitions back for Windows to see.

    libmn-gui --deck-write job.json            (packaged: the app's own exe)
    python -m libmn.deck.helper job.json       (from source)
"""

from __future__ import annotations

import json
import sys
import time

from ..events import Cancelled
from . import cards
from .card import Overlay
from .writer import write_and_verify

GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
SHARE = 0x1 | 0x2
OPEN_EXISTING = 3
FSCTL_LOCK_VOLUME, FSCTL_DISMOUNT_VOLUME = 0x00090018, 0x00090020
IOCTL_DISK_DELETE_DRIVE_LAYOUT, IOCTL_DISK_UPDATE_PROPERTIES = 0x0007C100, 0x00070140


def _kernel():
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k.SetFilePointerEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_longlong,
        ctypes.POINTER(ctypes.c_longlong),
        wintypes.DWORD,
    ]
    k.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k.ReadFile.argtypes = k.WriteFile.argtypes
    k.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _open(k, path: str):
    import ctypes

    h = k.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, SHARE, None, OPEN_EXISTING, 0, None)
    if h in (None, -1, ctypes.c_void_p(-1).value):
        raise OSError(f"can't open {path} (Windows error {ctypes.get_last_error()})")
    return h


def _ioctl(k, h, code: int) -> bool:
    from ctypes import byref, wintypes

    n = wintypes.DWORD()
    return bool(k.DeviceIoControl(h, code, None, 0, None, 0, byref(n), None))


def run(job: dict, report) -> dict:
    import ctypes
    from ctypes import byref, wintypes

    # the disk, read again here: the same card, still allowed
    now = {c.id: c for c in cards.windows_disks()}.get(str(job["disk"]))
    if now is None or now.size != job["size"] or (job.get("serial") and now.serial != job["serial"]):
        raise RuntimeError("the card changed since it was chosen: choose it again")
    if now.bus not in ("USB", "SD", "MMC"):
        raise RuntimeError("that disk isn't a card or USB stick")
    why = cards.refuse(now)
    if why:
        raise RuntimeError(f"that disk can't be written: {why}")

    k = _kernel()
    volumes = []
    try:
        for letter in now.mounts:  # "E:\" -> \\.\E:
            try:
                v = _open(k, "\\\\.\\" + letter.rstrip("\\"))
            except OSError:
                continue
            for _ in range(8):
                if _ioctl(k, v, FSCTL_LOCK_VOLUME):
                    break
                time.sleep(0.25)
            _ioctl(k, v, FSCTL_DISMOUNT_VOLUME)
            volumes.append(v)  # held, locked, until the card is written
        disk = _open(k, now.device)
        try:
            _ioctl(k, disk, IOCTL_DISK_DELETE_DRIVE_LAYOUT)  # no partitions for Windows to mount meanwhile
            _ioctl(k, disk, IOCTL_DISK_UPDATE_PROPERTIES)

            def seek(off):
                if not k.SetFilePointerEx(disk, off, None, 0):
                    raise OSError(f"can't seek the card (Windows error {ctypes.get_last_error()})")

            def pwrite(off, data):
                seek(off)
                buf, n = ctypes.create_string_buffer(data, len(data)), wintypes.DWORD()
                if not k.WriteFile(disk, buf, len(data), byref(n), None) or n.value != len(data):
                    raise OSError(f"writing the card failed (Windows error {ctypes.get_last_error()})")

            def pread(off, size):
                seek(off)
                buf, n = ctypes.create_string_buffer(size), wintypes.DWORD()
                if not k.ReadFile(disk, buf, size, byref(n), None):
                    raise OSError(f"reading the card back failed (Windows error {ctypes.get_last_error()})")
                return buf.raw[: n.value]

            image = Overlay(job["image"])
            image.load_pages(job["pages"])
            stop = job.get("cancel")
            cancelled = lambda: bool(stop) and __import__("os").path.exists(stop)
            try:
                return write_and_verify(pwrite, pread, lambda: k.FlushFileBuffers(disk), image, report, cancelled)
            finally:
                image.close()
                _ioctl(k, disk, IOCTL_DISK_UPDATE_PROPERTIES)  # Windows reads the new partitions
        finally:
            k.CloseHandle(disk)
    finally:
        for v in volumes:
            k.CloseHandle(v)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    with open(argv[-1], encoding="utf-8") as f:
        job = json.load(f)
    out = open(job["progress"], "a", encoding="utf-8")

    def report(event: dict) -> None:
        out.write(json.dumps(event) + "\n")
        out.flush()

    try:
        report({"state": "done", "result": run(job, report)})
        return 0
    except Cancelled:
        report({"state": "cancelled"})
        return 1
    except Exception as e:  # said in the app, not lost in a hidden window
        report({"state": "failed", "error": str(e)})
        return 1
    finally:
        out.close()


if __name__ == "__main__":
    sys.exit(main())
