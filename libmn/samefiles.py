"""The same audio file twice anywhere in the music folder: byte for
byte the same, whatever the names or folders. Apart from Health check's "Two copies of one album" (health.py), which
matches albums by artist and album name and merges the best copy of each song: here only identical files are found,
and the fix moves the extra copies to the Trash.

Finding them reads little: every audio file's size first (only files of one size can be the same), then, for a FLAC,
the MD5 of its audio in its STREAMINFO (two FLACs of one size with different audio are told apart from their headers),
and only then a SHA-256 of the whole file. Each SHA-256 is kept in the data folder by the file's size and modification
time, so checking again reads only files that changed.

Which copy stays: the one in an <Artist>/<Album> folder (library_index.in_layout), then the one in the folder with more
songs, then a name without a copy's marker (" (1)", " copy"), then the shorter path. Nothing is deleted: the extra
copies go to the Trash (or the hidden .libmn-replaced/ folder when there's no usable Trash), each move written first to
a journal (organize's, kind "same-files"), so Undo (organize.undo) brings every one back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from . import library_index
from .events import CancelCheck, check

KIND = "same-files"
VERSION = 1
CHUNK = 1 << 20
COPY_MARK = re.compile(r"(\s*\(\d+\)|\s+copy(\s*\d+)?|\s*-\s*copy(\s*\d+)?|\s+\d)$", re.I)


class SameFilesError(RuntimeError):
    pass


def cache_path(root: Path, volume: tuple | None = None) -> Path:
    """The hashes and the last answer, filed under the music folder's drive like the health check's cache."""
    return library_index.cache_path(root, volume, prefix="samefiles-")


def _read(cache: Path) -> dict:
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("version") == VERSION:
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def _write(cache: Path, data: dict) -> None:
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(json.dumps({**data, "version": VERSION}), encoding="utf-8")
        os.replace(tmp, cache)
    except OSError:
        pass


def audio_files(root: Path, cancel: CancelCheck | None = None) -> list:
    """[(rel, size, mtime_ns)] of every audio file under the music folder, dot-folders and dot-files left out."""
    out = []
    for folder, dirs, files in os.walk(root):
        check(cancel)
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or os.path.splitext(name)[1].lower() not in library_index.AUDIO:
                continue
            p = os.path.join(folder, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size:
                out.append((Path(p).relative_to(root).as_posix(), st.st_size, st.st_mtime_ns))
    return out


def sha256(path: Path, cancel: CancelCheck | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            check(cancel)
            h.update(chunk)
    return h.hexdigest()


def _audio_md5(path: Path) -> str | None:
    """A FLAC's STREAMINFO MD5 (None when it isn't a FLAC or has none): a cheap first word on whether two are the
    same."""
    if path.suffix.lower() != ".flac":
        return None
    from .integrity import stored_md5

    return stored_md5(path) or None


def find(
    root: Path, cache: Path, *, cancel: CancelCheck | None = None, progress: Callable[[dict], None] | None = None
) -> dict:
    """Every set of identical audio files: {"checked_at", "files" (audio files looked at), "hashed" (read whole this
    time), "groups": [{"size", "sha256", "files": [rel, ...], "keep": rel}]}, kept in `cache` for the report."""
    root = Path(root)
    known = _read(cache).get("hashes") or {}
    files = audio_files(root, cancel)
    by_size: dict = {}
    for rel, size, mtime in files:
        by_size.setdefault(size, []).append((rel, size, mtime))
    candidates = [g for g in by_size.values() if len(g) > 1]
    hashes, hashed, groups = {}, 0, {}
    todo = [f for g in candidates for f in g]
    for i, group in enumerate(candidates):
        # FLACs whose headers name different audio can't be the same file: when every file of this size has an audio
        # MD5, only those sharing one are read whole; otherwise the whole size group is
        md5s = {}
        for f in group:
            try:
                md5s[f[0]] = _audio_md5(root / f[0])
            except Exception:  # noqa: BLE001 - unreadable header: compared whole
                md5s[f[0]] = None
        if all(md5s.values()):
            by_md5: dict = {}
            for f in group:
                by_md5.setdefault(md5s[f[0]], []).append(f)
            maybe = [fs for fs in by_md5.values() if len(fs) > 1]
        else:
            maybe = [group]
        for fs in maybe:
            for rel, size, mtime in fs:
                check(cancel)
                old = known.get(rel)
                if old and old[0] == size and old[1] == mtime:
                    digest = old[2]
                else:
                    try:
                        digest = sha256(root / rel, cancel)
                    except OSError:
                        continue
                    hashed += 1
                hashes[rel] = [size, mtime, digest]
                groups.setdefault(digest, set()).add(rel)
        if progress is not None:
            progress(
                {"stage": "health", "step": "same files", "index": i + 1, "total": len(candidates), "files": len(todo)}
            )
    out = []
    for digest, rels in groups.items():
        if len(rels) < 2:
            continue
        rels = sorted(rels, key=lambda r: _keep_key(root, r))
        out.append({"size": hashes[rels[0]][0], "sha256": digest, "files": rels, "keep": rels[0]})
    out.sort(key=lambda g: g["keep"].casefold())
    result = {"checked_at": time.time(), "files": len(files), "hashed": hashed, "groups": out}
    _write(cache, {**result, "hashes": hashes})
    return result


def _keep_key(root: Path, rel: str) -> tuple:
    p = PurePosixPath(rel)
    folder = p.parent.as_posix()
    try:
        songs = sum(
            1
            for x in (root / folder).iterdir()
            if x.suffix.lower() in library_index.AUDIO and not x.name.startswith(".")
        )
    except OSError:
        songs = 0
    return (
        not library_index.in_layout(folder if folder != "." else ""),
        -songs,
        bool(COPY_MARK.search(p.stem)),
        len(rel),
        rel.casefold(),
    )


def load(cache: Path) -> dict | None:
    """The last answer (without the hashes), None before the first."""
    data = _read(cache)
    if not data:
        return None
    return {k: data.get(k) for k in ("checked_at", "files", "hashed", "groups")}


def standing(root: Path, result: dict | None) -> list:
    """The last answer's groups as they stand now: files gone since are left out, a group left with one file
    dropped (a file changed since isn't trusted: it waits for the next check)."""
    out = []
    for g in (result or {}).get("groups") or []:
        here = []
        for rel in g["files"]:
            try:
                if (root / rel).stat().st_size == g["size"]:
                    here.append(rel)
            except OSError:
                continue
        if len(here) > 1:
            keep = g["keep"] if g["keep"] in here else here[0]
            out.append({**g, "files": here, "keep": keep, "extra": [r for r in here if r != keep]})
    return out


def plan(root: Path, cache: Path, skip_folders=()) -> dict:
    """What the fix would do: {"groups": [{"keep", "extra", "size"}], "files" (to the Trash), "bytes", "token"}. Each
    extra copy is hashed again here, so a file changed since the check is never moved as a copy. Folders in
    `skip_folders` (albums approved as they are) keep their copies."""
    root = Path(root).resolve()
    groups, sig = [], []
    for g in standing(root, load(cache)):
        try:
            if sha256(root / g["keep"]) != g["sha256"]:
                continue
        except OSError:
            continue
        extra = []
        for rel in g["extra"]:
            if PurePosixPath(rel).parent.as_posix() in skip_folders:
                continue
            try:
                same = sha256(root / rel) == g["sha256"]
                st = (root / rel).stat()
            except OSError:
                continue
            if same:
                extra.append(rel)
                sig.append([rel, st.st_size, st.st_mtime_ns])
        if extra:
            groups.append({"keep": g["keep"], "extra": extra, "size": g["size"]})
    token = hashlib.sha1(json.dumps([str(root), groups, sig]).encode()).hexdigest()[:16]
    return {
        "groups": groups,
        "files": sum(len(g["extra"]) for g in groups),
        "bytes": sum(len(g["extra"]) * g["size"] for g in groups),
        "token": token,
    }


def apply(
    root: Path,
    cache: Path,
    token: str,
    *,
    trash: Path | None = None,
    journal: Path | None = None,
    skip_folders=(),
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Move the extra copies plan() lists to the Trash, if the plan still has this `token`. Each move goes into a
    journal first, so organize.undo puts every file back; a folder left with only the Finder's junk is taken away
    (and remade by Undo). Nothing is deleted. Returns {"trashed": [[rel, trash path]], "kept": {rel: kept copy},
    "removed", "trash", "journal", "notes"}."""
    from . import organize
    from .health import _trash_place

    root = Path(root).resolve()
    p = plan(root, cache, skip_folders)
    if p["token"] != token:
        raise SameFilesError("the files changed after the list was made: look at the new list and try again")
    if not p["files"]:
        raise SameFilesError("no extra copies to move")
    trash_dir = _trash_place(root / "Same files", root, trash, why="extra copies moved")
    journal = journal or organize.journal_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{KIND}-{token[:8]}.json"
    record = {"root": str(root), "at": time.time(), "kind": KIND, "moves": [], "made": [], "removed": [], "done": False}
    organize._write(journal, record)
    emit = progress or (lambda e: None)
    steps = [(rel, g["keep"]) for g in p["groups"] for rel in g["extra"]]
    trashed, kept, notes = [], {}, []
    for i, (rel, keep) in enumerate(steps, 1):
        emit({"stage": "same-files", "index": i, "total": len(steps), "file": PurePosixPath(rel).name})
        src, dst = root / rel, trash_dir / rel
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                raise FileExistsError(dst.name)
            shutil.move(str(src), str(dst))
        except OSError as exc:
            notes.append(f"{PurePosixPath(rel).name}: not moved ({(exc.strerror or type(exc).__name__).lower()})")
            continue
        record["moves"].append([rel, dst.as_posix()])
        organize._write(journal, record)
        trashed.append([rel, dst.as_posix()])
        kept[rel] = keep
    for folder in sorted({PurePosixPath(r).parent.as_posix() for r, _ in trashed}, key=len, reverse=True):
        d = root / folder
        try:
            if d != root and d.is_dir() and organize._empty_of_all_but_junk(d):
                organize._clear(d)
                record["removed"].append(folder)
        except OSError:
            pass
    record["done"] = True
    organize._write(journal, record)
    # the answer kept for the report is left as it is: standing() leaves out the copies moved, and Undo brings them back
    return {
        "trashed": trashed,
        "kept": kept,
        "removed": record["removed"],
        "trash": str(trash_dir),
        "journal": journal.name,
        "notes": notes,
    }
