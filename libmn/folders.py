"""The music folders the library is read from: the main one (Settings' `library`) and any "Also read" folders.

The main folder is where filing, Organize files and the Inbox write, and its albums keep their keys as they always
were: their folder relative to it ("Miles Davis/Kind of Blue"), the key playlists.json, plays.json, on-phone.json,
the caches and the phone's album ids are built on. An album in an added folder is keyed by the folder's id and its
place in that folder ("@1a2b3c4d/Miles Davis/Kind of Blue"): three parts or more, so never an album of the main
folder (whose albums are exactly <Artist>/<Album>, library_index.in_layout), and the same id each time the same folder
is added (it comes from the folder's drive and its place on it, volumes.cache_key), so saved data finds it again.

The added folders now are kept here (`set_added`) by the app, so the modules that join a key to a folder (health,
phone, burn) find them without being handed them.
"""

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path, PurePosixPath

from . import volumes

_ID = re.compile(r"@[0-9a-f]{8}")
_added: dict = {}  # folder id -> its path now (or where it was last seen, when its drive is away)
_lock = threading.Lock()


def folder_id(path: Path, volume: tuple | None = None) -> str:
    """The id an added folder's albums are keyed under: "@" and 8 hex digits, from its drive and its place on it."""
    return "@" + hashlib.sha1(volumes.cache_key(Path(path), volume).encode()).hexdigest()[:8]


def set_added(folders: dict) -> None:
    """{folder id: Path}: the added folders, wherever they are now."""
    global _added
    with _lock:
        _added = {k: Path(v) for k, v in folders.items()}


def added() -> dict:
    with _lock:
        return dict(_added)


def split(key: str) -> tuple:
    """(folder id, the rest) of an album or song key; ("", key) for the main folder's."""
    head, _, rest = str(key).partition("/")
    if rest and _ID.fullmatch(head):
        return head, rest
    return "", str(key)


def is_added(key: str) -> bool:
    return bool(split(key)[0])


def locate(root: Path, key: str) -> tuple:
    """(the folder the key is relative to, the key's path in it). An added folder whose drive is away is given where
    it was last seen, so the caller's own "not there" check says so."""
    fid, rest = split(key)
    if not fid:
        return Path(root), key
    path = added().get(fid)
    if path is None:  # a folder no longer read: a path that is never there
        return Path(root) / ".flacmn-removed-folder" / fid, rest
    return path, rest


def join(root: Path, key: str) -> Path:
    base, rest = locate(root, key)
    return base / rest


def key_of(root: Path | None, path: Path) -> str | None:
    """A file's or folder's key: relative to the main folder, or its added folder's id and its place there; None when
    it's in neither."""
    p = Path(path).resolve()
    if root is not None:
        try:
            return p.relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            pass
    for fid, base in added().items():
        try:
            return f"{fid}/{p.relative_to(base.resolve()).as_posix()}"
        except (ValueError, OSError):
            continue
    return None


def roots(root: Path | None) -> list:
    """The main folder and every added folder, as paths (whether they're there or not)."""
    return ([Path(root)] if root is not None else []) + list(added().values())


def inside(root: Path, key: str, path: Path) -> bool:
    """Is `path` (resolved) inside the folder `key` belongs to? Guards a key with ".." in it."""
    base, _ = locate(root, key)
    try:
        return Path(path).resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def artist_of(key: str) -> str:
    """The artist folder's name in a key, "" when it has none (an added folder's id is never one)."""
    parts = PurePosixPath(split(key)[1]).parts
    return parts[0] if len(parts) > 1 else ""
