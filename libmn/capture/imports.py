"""Files into the library: a downloaded album (Bandcamp, Qobuz, 7digital...) from a folder or a zip.

Each album found is read for its tags and filed as `Artist/Album (Year)/` like a rip, with its files as they are
(names, covers, booklets, disc folders). The originals are copied, never moved or changed. Every FLAC is checked
against its own checksum first (integrity.py), so a download that arrived damaged is said at once, while the shop
still has it. An album the library already has is pointed out, not added twice unless asked.

Not done here yet: matching each album to MusicBrainz on the way in (Health check does that afterwards), watched
folders, DSD.
"""

from __future__ import annotations

import hashlib
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from .. import integrity, library_index, naming, paths
from ..events import CancelCheck, check
from ..names import folder_component


class ImportProblem(RuntimeError):
    pass


def staging() -> Path:
    return paths.data_dir() / "imports"


def unpack(zip_path: Path) -> Path:
    """A zip's contents in the app's own folder (the same zip unpacks to the same place, so a second look is free).
    Names that would land outside it, or hidden ones, are left out."""
    zip_path = Path(zip_path)
    key = hashlib.sha1(
        f"{zip_path.resolve()}\0{zip_path.stat().st_size}\0{zip_path.stat().st_mtime_ns}".encode()
    ).hexdigest()[:12]
    out = staging() / key
    done = out / ".unpacked"
    if done.exists():
        return out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                name = PurePosixPath(info.filename.replace("\\", "/"))
                if (
                    info.is_dir()
                    or name.is_absolute()
                    or ".." in name.parts
                    or any(p.startswith(".") or p == "__MACOSX" for p in name.parts)
                ):
                    continue
                target = out.joinpath(*name.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
    except zipfile.BadZipFile as exc:
        shutil.rmtree(out, ignore_errors=True)
        raise ImportProblem(f"{zip_path.name} isn't a zip that can be opened") from exc
    done.touch()
    return out


def source_root(source: Path) -> Path:
    source = Path(source).expanduser()
    if source.is_file() and source.suffix.lower() == ".zip":
        return unpack(source)
    if not source.is_dir():
        raise ImportProblem(f"{source} is not a folder or a zip")
    return source


def plan(
    source: Path, library: Path, index: library_index.LibraryIndex | None = None, cancel: CancelCheck | None = None
) -> list:
    """The albums in a folder or zip, each as {"src", "artist", "album", "year", "tracks", "format", "quality",
    "target" (relative to the library), "have" (the library's own copy, "" if none), "inbox" (already waiting in the
    Inbox)}."""
    root = source_root(source)
    library = Path(library)
    out = []
    from .. import inbox  # the Inbox's own test for a copy you have: songs and lengths, not names

    albums = inbox.library_albums(library) if library.is_dir() else []
    # an album already waiting in the Inbox (the same audio files) is left unticked and says so (its files' sizes, or
    # the folder it came from for an item kept before the Inbox took prints)
    try:
        items = inbox.listing(library) if library.is_dir() else []
    except Exception:  # noqa: BLE001 - an Inbox that can't be read: nothing is said to be in it
        items = []
    waiting = {x.get("print") for x in items} - {None, ""}
    came_from = {str(Path(x["from"]).resolve()) for x in items if x.get("from")}
    for folder, files in library_index.album_folders(root, cancel=cancel):
        check(cancel)
        base = folder.parent if folder != root else root
        entry = library_index.read_album(base, folder, files)
        name = naming.place_year(entry.album, entry.year if entry.year not in entry.album else "")
        target = (
            f"{folder_component(entry.artist if entry.artist != '?' else 'Unknown artist')}/{folder_component(name)}"
        )
        try:
            dup = inbox.find_duplicate(library, folder, entry=entry, albums=albums) if albums else None
        except Exception:  # noqa: BLE001 - a file that can't be read: say nothing rather than fail the look
            dup = None
        out.append(
            {
                "src": str(folder),
                "artist": entry.artist,
                "album": entry.album,
                "year": entry.year,
                "tracks": entry.tracks,
                "format": entry.format_label,
                "quality": entry.quality,
                "target": target,
                "have": dup["folder"] if dup else "",
                "better": bool(dup and dup.get("better")),
                "inbox": inbox.audio_print(files) in waiting or str(Path(folder).resolve()) in came_from,
            }
        )
    return out


def _free_folder(library: Path, target: str) -> Path:
    folder = library / target
    n = 2
    while folder.exists():
        folder = library / f"{target} ({n})"
        n += 1
    return folder


def import_album(
    item: dict, library: Path, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None
) -> dict:
    """Copy one planned album into the library. Returns {"folder" (relative to the library), "files", "damaged":
    [{"file", "detail"}]}. Nothing in the library is written over: a taken name gets " (2)"."""
    say = progress or (lambda _e: None)
    src, library = Path(item["src"]), Path(library)
    # the album's own files: those in its folder and its disc folders (CD1/), never another album in a folder below it
    # (a download folder with a loose song in it and an album's folder beside it)
    own = lambda p: len(p.relative_to(src).parts) == 1 or library_index.DISC_DIR.search(p.relative_to(src).parts[0])
    files = sorted(p for p in src.rglob("*") if p.is_file() and not paths.is_hidden(p, src) and own(p))
    damaged = []
    for i, f in enumerate([f for f in files if f.suffix.lower() == ".flac"], 1):
        check(cancel)
        say({"stage": "import", "step": "check", "index": i, "folder": item.get("target", ""), "file": f.name})
        status, detail = integrity.test_file(f)
        if status == integrity.DAMAGED:
            damaged.append({"file": f.relative_to(src).as_posix(), "detail": detail})
    dest = _free_folder(library, item["target"])
    dest.mkdir(parents=True)
    try:
        for i, f in enumerate(files, 1):
            check(cancel)
            say({"stage": "import", "step": "copy", "index": i, "total": len(files), "folder": item.get("target", "")})
            out = dest / f.relative_to(src)
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, out)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        try:
            dest.parent.rmdir()  # the artist folder, when this made it
        except OSError:
            pass
        raise
    return {"folder": dest.relative_to(library).as_posix(), "files": len(files), "damaged": damaged}
