"""Which drive a music folder is on, so a removable drive is known again wherever it is mounted.

A USB drive mounts as /Volumes/MUSIC one day and /Volumes/MUSIC 1 the next, or as E: and then F:. The caches (the
library index, the health check, the quality checks) are filed under the drive's own ID plus where the folder sits on
it, so plugging the drive back in finds them whatever its path is now. Nothing is written to the drive: the ID is
the one the system already has (the volume UUID on macOS and Linux, the volume serial number on Windows).

A folder on the computer's own system disk keeps being known by its path, as before: the system volume's ID can
change with an OS update, and its paths don't move.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import string
import subprocess
import sys
import threading
from pathlib import Path

from . import binaries

_ids: dict = {}  # (mount point, st_dev) -> volume ID ("" when unknown), as asked of the system
_lock = threading.Lock()


def mount_point(path: Path) -> Path:
    """The mount point (or Windows drive) that `path` is on."""
    p = Path(path).expanduser().resolve()
    if sys.platform == "win32":
        return Path(p.anchor)
    while not os.path.ismount(p) and p.parent != p:
        p = p.parent
    return p


def _system_mount() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("SYSTEMDRIVE", "C:") + "\\")
    return Path("/")


def _id_macos(mount: Path) -> str:
    try:
        out = subprocess.run(
            ["diskutil", "info", "-plist", str(mount)], capture_output=True, timeout=10, **binaries.NO_WINDOW
        )
        info = plistlib.loads(out.stdout) if out.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
        return ""
    return str(info.get("VolumeUUID") or info.get("DiskUUID") or "")


def _id_linux(mount: Path) -> str:
    device = ""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            for line in f:
                left, _, right = line.partition(" - ")
                fields = left.split()
                if len(fields) > 4 and fields[4].replace("\\040", " ") == str(mount):
                    device = right.split()[1] if len(right.split()) > 1 else ""
    except OSError:
        return ""
    if not device.startswith("/dev/"):
        return ""
    real = os.path.realpath(device)
    by_uuid = Path("/dev/disk/by-uuid")
    try:
        for link in by_uuid.iterdir():
            if os.path.realpath(link) == real:
                return link.name
    except OSError:
        pass
    return ""


def _id_windows(mount: Path) -> str:
    import ctypes

    serial = ctypes.c_uint32(0)
    fs = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(str(mount)), None, 0, ctypes.byref(serial), None, None, fs, len(fs)
    )
    return f"{fs.value}-{serial.value:08X}" if ok and serial.value else ""


def volume_id(mount: Path) -> str:
    """The system's ID for the volume mounted at `mount`, "" when it has none or it's the system disk."""
    mount = Path(mount)
    if mount == _system_mount():
        return ""
    try:
        dev = os.stat(mount).st_dev  # a different drive at the same mount point is asked about again
    except OSError:
        return ""
    with _lock:
        if (str(mount), dev) in _ids:
            return _ids[(str(mount), dev)]
    if sys.platform == "darwin":
        vid = _id_macos(mount)
    elif sys.platform == "win32":
        vid = _id_windows(mount)
    else:
        vid = _id_linux(mount)
    with _lock:
        _ids[(str(mount), dev)] = vid
    return vid


def volume_of(path: Path) -> tuple:
    """(volume ID, the path on that volume with forward slashes) of a folder or file; ("", "") when the volume has no
    ID (the system disk, a network share without one)."""
    p = Path(path).expanduser().resolve()
    mount = mount_point(p)
    vid = volume_id(mount)
    if not vid:
        return "", ""
    return vid, p.relative_to(mount).as_posix()


def path_key(path: Path) -> str:
    """The old key, by the folder's full path: what caches were filed under before drives were recognised."""
    return hashlib.sha1(str(Path(path).expanduser().resolve()).encode()).hexdigest()[:16]


def cache_key(path: Path, volume: tuple | None = None) -> str:
    """The name a folder's caches are filed under: by its drive and its place on it when the drive has an ID, else by
    its path. `volume` is the (ID, path on the volume) remembered for it, for when the drive isn't plugged in."""
    vid, rel = volume if volume and volume[0] else volume_of(path)
    if not vid:
        return path_key(path)
    return "v" + hashlib.sha1(f"{vid}\0{rel}".encode()).hexdigest()[:15]


def file_key(path: Path) -> str:
    """A file's identity for the caches: its drive and its place on it, or its full path on the system disk."""
    vid, rel = volume_of(path)
    return f"{vid}:{rel}" if vid else str(Path(path).resolve())


def mounted() -> list:
    """The mount points removable drives and other volumes show up at."""
    if sys.platform == "win32":
        return [Path(f"{c}:\\") for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
    if sys.platform == "darwin":
        bases = [Path("/Volumes")]
    else:
        user = os.environ.get("USER", "")
        bases = [Path("/media") / user, Path("/run/media") / user, Path("/media"), Path("/mnt")]
    out = []
    for base in bases:
        try:
            out += [p for p in base.iterdir() if p.is_dir() and os.path.ismount(p)]
        except OSError:
            continue
    return out


def find(volume: tuple) -> Path | None:
    """Where a folder remembered as (volume ID, path on the volume) is now, if its drive is plugged in."""
    vid, rel = volume
    if not vid:
        return None
    for mount in mounted():
        if volume_id(mount) == vid:
            folder = mount / rel if rel and rel != "." else mount
            if folder.is_dir():
                return folder
    return None
