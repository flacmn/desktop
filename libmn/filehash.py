"""SHA-256 of a file, worked out once and kept by the file's signature (its path, size and modification time), so a
second send or copy of an unchanged file doesn't read it again.

Send to phone lists each file's hash in what it offers (`sha256` in `/phone/albums`, flacmn-mobile
docs/receive-from-desktop.md, "Checking each file"): the phone hashes a file as it arrives and fetches it again once
when the two differ. Copy to a folder (sendout.py) checks each copy against its source the same way before giving it
its real name. The hashes are kept in the cache folder (`sha256.json`); losing the file only costs a read.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from . import paths

CHUNK = 1 << 20
KEEP = 200_000  # entries kept: the oldest go first beyond this

_lock = threading.Lock()
_known: dict | None = None  # signature -> hex digest
_dirty = False


def store() -> Path:
    return paths.cache_dir() / "sha256.json"


def signature(path: Path) -> str:
    """The file as it is now: its resolved path, size and modification time (nanoseconds). Raises OSError if gone."""
    p = Path(path)
    st = p.stat()
    return f"{p.resolve()}\0{st.st_size}\0{st.st_mtime_ns}"


def _load() -> dict:
    global _known
    if _known is None:
        try:
            data = json.loads(store().read_text(encoding="utf-8"))
            _known = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _known = {}
    return _known


def known(path: Path) -> str | None:
    """The hash kept for the file as it is now, without reading it; None when there's none (or it changed)."""
    try:
        sig = signature(path)
    except OSError:
        return None
    with _lock:
        return _load().get(sig)


def remember(path: Path, digest: str) -> None:
    """Keep `digest` as the hash of the file as it is now (one hashed while it was copied, say)."""
    global _dirty
    try:
        sig = signature(path)
    except OSError:
        return
    with _lock:
        _load()[sig] = digest
        _dirty = True


def sha256(path: Path) -> str:
    """The file's SHA-256 (hex), from what's kept when the file hasn't changed, else read and kept."""
    path = Path(path)
    have = known(path)
    if have:
        return have
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(CHUNK):
            h.update(block)
    digest = h.hexdigest()
    remember(path, digest)
    return digest


def save() -> None:
    """Write what's been learned since the last save (atomic; the newest KEEP entries)."""
    global _dirty
    with _lock:
        if not _dirty or _known is None:
            return
        items = list(_known.items())[-KEEP:]
        data = dict(items)
        _dirty = False
    try:
        target = store()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def forget_all() -> None:
    """Drop what's held in memory (tests: a fresh cache folder)."""
    global _known, _dirty
    with _lock:
        _known, _dirty = None, False
