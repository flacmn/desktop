"""Send Music › Copy to a folder: chosen albums' own files copied, as they are, into a folder
chosen with the window's picker, laid out <Artist>/<Album>/... A file already there is never written over: one the
same size is taken as already copied, one of another size is left alone and said. Each file is copied to a hidden
.part beside it and only then given its name, so a cancelled or cut-off copy leaves no half file under a real name.
Before it gets its name the copy is read back and its SHA-256 compared with the source's (hashed as it was read, and
against the hash kept for it, filehash.py); one that differs is copied again once, then left out and said.

Also used by Send Music › flacmn deck (deck.py): `album_files` and `target` say what an album's files are and where
they go on the other side.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from collections.abc import Callable

from . import filehash
from .events import Cancelled, CancelCheck
from .names import folder_component

CHUNK = 1 << 20
PART = ".flacmn-part"


def album_files(album: Path) -> list:
    """[(path inside the album, "/"-separated, the file, its size)]: everything in the album folder and the folders in
    it (disc folders, scans), in name order; never hidden files (._ files, .DS_Store) or anything through a link."""
    album = Path(album)
    out = []
    for dirpath, dirnames, filenames in os.walk(album):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (Path(dirpath) / d).is_symlink())
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if name.startswith(".") or p.is_symlink():
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            out.append((p.relative_to(album).as_posix(), p, size))
    return out


def target(folder: str, artist: str = "", album: str = "") -> str:
    """Where an album goes: "<Artist>/<Album>", from its folder in the library (already laid out so) or, for one that
    isn't, its tags; each name made safe as Organize names folders."""
    parts = Path(folder).parts
    if len(parts) == 2 and not Path(folder).is_absolute():
        a, b = parts
    else:
        a, b = artist or (parts[-2] if len(parts) > 1 else ""), album or (parts[-1] if parts else "")
    return f"{folder_component(a) or 'Unknown Artist'}/{folder_component(b) or 'Unknown Album'}"


def plan(albums: list, dest: Path) -> dict:
    """albums: [{"folder", "dir": Path, "target"}]. What a copy would do: each album's size and whether its folder is
    there already, the total, and the free space where it goes."""
    dest = Path(dest)
    rows, total = [], 0
    for a in albums:
        size = sum(s for _, _, s in album_files(a["dir"]))
        total += size
        rows.append(
            {"folder": a["folder"], "target": a["target"], "bytes": size, "exists": (dest / a["target"]).exists()}
        )
    free = None
    probe = dest
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        pass
    return {"dest": str(dest), "albums": rows, "bytes": total, "free": free}


class Mismatch(OSError):
    """A copy whose SHA-256 differs from its source's, twice: not given its name."""


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def _write_part(src: Path, tmp: Path, step: Callable[[int], None], cancel: CancelCheck | None) -> str:
    """Copy src to tmp; the SHA-256 of what was read."""
    h = hashlib.sha256()
    with open(src, "rb") as fin, open(tmp, "wb") as fout:
        while True:
            if cancel and cancel():
                raise Cancelled()
            block = fin.read(CHUNK)
            if not block:
                break
            h.update(block)
            fout.write(block)
            step(len(block))
        fout.flush()
        os.fsync(fout.fileno())
    return h.hexdigest()


def _copy_file(
    src: Path, out: Path, size: int, step: Callable[[int], None], cancel: CancelCheck | None, tries: int = 2
) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}{PART}")
    try:
        want = filehash.known(src)  # the source's hash, when it was worked out before
        for attempt in range(tries):
            read = _write_part(src, tmp, step, cancel)
            if want is None:
                want = read
                filehash.remember(src, read)
            if read == want and _digest(tmp) == want:
                break
            tmp.unlink(missing_ok=True)
            if attempt + 1 == tries:
                raise Mismatch(0, "differs from the original after copying", str(out))
            step(-size)  # copied again: the progress goes back
        try:
            shutil.copystat(src, tmp)
        except OSError:
            pass
        if out.exists():  # appeared while copying: never written over
            raise FileExistsError(str(out)) from None
        try:
            os.link(tmp, out)  # fails rather than replaces when the name is taken
        except OSError:
            if out.exists():
                raise FileExistsError(str(out)) from None
            os.replace(tmp, out)  # a drive without hard links (FAT32, exFAT)
    finally:
        tmp.unlink(missing_ok=True)


def copy_albums(
    albums: list, dest: Path, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None
) -> dict:
    """Copy each album (as `plan` takes them) into dest/<target>/. One album failing (a full drive, a file that can't
    be read) is said in its result and the next carries on; Cancel stops at once and leaves no part file."""
    dest = Path(dest)
    emit = progress or (lambda e: None)
    listed = [(a, album_files(a["dir"])) for a in albums]
    total = sum(s for _, files in listed for _, _, s in files)
    done = 0
    results = []
    for i, (a, files) in enumerate(listed, 1):
        r = {
            "folder": a["folder"],
            "target": a["target"],
            "copied": 0,
            "have": 0,
            "kept": [],
            "differs": [],
            "bytes": 0,
            "error": "",
        }
        results.append(r)
        album_bytes = sum(s for _, _, s in files)
        sent = 0
        emit(
            {
                "stage": "copy",
                "step": "album",
                "index": i,
                "total": len(listed),
                "album": a["target"],
                "done": done,
                "bytes": total,
            }
        )
        try:
            if not files:
                raise OSError("the album's folder is empty or gone")
            for rel, src, size in files:
                out = dest / a["target"] / rel
                if out.exists():
                    if out.is_file() and out.stat().st_size == size:
                        r["have"] += 1
                    else:
                        r["kept"].append(rel)  # something else by that name: never written over
                    sent += size
                    done += size
                    continue

                def step(n, rel=rel):
                    nonlocal sent, done
                    sent += n
                    done += n
                    emit(
                        {
                            "stage": "copy",
                            "step": "file",
                            "index": i,  # noqa: B023 - called inside the iteration
                            "total": len(listed),
                            "album": a["target"],  # noqa: B023 - called inside the iteration
                            "file": rel,
                            "album_done": sent,
                            "album_bytes": album_bytes,  # noqa: B023 - called inside the iteration
                            "done": done,
                            "bytes": total,
                        }
                    )

                try:
                    _copy_file(src, out, size, step, cancel)
                except FileExistsError:
                    r["kept"].append(rel)
                    continue
                except Mismatch:
                    r["differs"].append(rel)  # never given its name: no wrong file under a real name
                    continue
                r["copied"] += 1
                r["bytes"] += size
        except Cancelled:
            raise
        except OSError as exc:
            r["error"] = exc.strerror or str(exc)
            done += album_bytes - sent
        if r["kept"] and not r["error"]:
            n = len(r["kept"])
            r["error"] = f"{n} file{'' if n == 1 else 's'} with the same name but different contents left as they were"
        if r["differs"]:
            n = len(r["differs"])
            said = f"{n} file{'' if n == 1 else 's'} differed from the original after copying twice: not copied"
            r["error"] = f"{r['error']}; {said}" if r["error"] else said
    filehash.save()
    return {
        "dest": str(dest),
        "albums": results,
        "bytes": sum(r["bytes"] for r in results),
        "failed": sum(1 for r in results if r["error"]),
    }
