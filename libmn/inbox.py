"""The Inbox (Health check › Inbox): new albums wait here, are looked over, and are filed only once they're right.

What arrives (Add music › Files, or a folder flacmn watches, such as Downloads) is copied into the music folder's own
hidden `.flacmn-inbox/` (hidden folders are never read as music, and a move from it into the library is instant, on
the same disk). Each album is then prepared, in the background:

  matched     its MusicBrainz release: by the CD its track lengths say (cdcheck.py), by its name, else by its songs;
              the best kept when it fits well (score 0.8 or more), the others offered
  tags        what the release would change (as Edit tags does: the album in general, never one pressing's label)
  cover       its own, or the release's front cover from the Cover Art Archive when it has none
  checked     every FLAC against its checksum (damage), and the CD it came from in the CUETools database
  loudness    measured for ReplayGain (loudness.py)
  tidied      the per-song tidy rules (tidy.py: spaces, guests out of titles, junk tags)

and waits, with one review: where it will go, what changes, what was found. **File** writes the tags, the ReplayGain
and the cover, names the songs "01 - Title.flac" and moves the album to <Artist>/<Album (Year)>; **File as it is** only
moves it (and names its folder from its own tags); **Remove** puts it in the Trash. Nothing in the library is touched
before then. What each album was found to be is kept on this computer (`inbox/` in the data folder), beside the
cover found for it.

An album already in the library (the same songs: as many, each as long within a second, with the same titles or the
same MusicBrainz release) is never filed as a second copy: it waits as "Already in your library" (`duplicate`), to be removed, or, when it is the better copy, to
replace the library's (`file_album(replace=True)`, the library's copy to the Trash). The Inbox never takes the same
files twice (`audio_print`), and a watched folder remembers what it took, so it never brings an album in again.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from collections.abc import Callable

from . import integrity, library_index, loudness, organize, paths, retag, tidy
from .events import CancelCheck, Cancelled, check
from .names import folder_component
from .tagging import AlbumMeta, album_folder_name

FOLDER = ".flacmn-inbox"
TIDY_RULES = ("feat", "spaces", "junk")  # the tidy rules filing runs on an album's own songs
GOOD = 0.8  # a MusicBrainz match this good is proposed as it is
STATES = ("new", "preparing", "ready", "failed")


class InboxError(ValueError):
    pass


def inbox_dir(root: Path) -> Path:
    return Path(root) / FOLDER


def meta_dir() -> Path:
    return paths.data_dir() / "inbox"


def _meta_path(item_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", item_id or ""):
        raise InboxError(f"no album {item_id!r} waiting to be filed")
    return meta_dir() / f"{item_id}.json"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def load(item_id: str) -> dict:
    try:
        return json.loads(_meta_path(item_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(item: dict) -> None:
    item["updated"] = time.time()
    _write(_meta_path(item["id"]), item)


def folder_of(root: Path, item_id: str) -> Path:
    _meta_path(item_id)  # checks the id's shape
    return inbox_dir(root) / item_id


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def listing(root: Path) -> list:
    """Every album in the Inbox, oldest first, each with what was found about it. An album folder without its notes
    (copied in on another computer) comes back as new."""
    box = inbox_dir(root)
    out = []
    try:
        ids = sorted(d.name for d in box.iterdir() if d.is_dir() and re.fullmatch(r"[0-9a-f]{12}", d.name))
    except OSError:
        return []
    for item_id in ids:
        item = load(item_id) or {
            "id": item_id,
            "state": "new",
            "added": (box / item_id).stat().st_mtime,
            "name": item_id,
            "from": "",
        }
        if item.get("root") not in (None, str(root)):
            item = {
                "id": item_id,
                "state": "new",
                "added": item.get("added", 0),
                "name": item.get("name", item_id),
                "from": item.get("from", ""),
            }
        out.append(item)
    out.sort(key=lambda x: x.get("added", 0))
    return out


def add_folder(
    root: Path,
    src: Path,
    *,
    name: str = "",
    source: str = "",
    copy: bool = True,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> dict:
    """Bring one album into the Inbox: its own files and disc folders (never another album in a folder below it),
    copied (or, with copy=False, moved: an album already inside the music folder). Returns the new item."""
    src = Path(src)
    own = lambda p: len(p.relative_to(src).parts) == 1 or library_index.DISC_DIR.search(p.relative_to(src).parts[0])
    files = sorted(p for p in src.rglob("*") if p.is_file() and not paths.is_hidden(p, src) and own(p))
    if not any(p.suffix.lower() in library_index.AUDIO for p in files):
        raise InboxError(f"no songs in {src.name}")
    printed = audio_print(files)
    twin = next((x for x in listing(root) if x.get("print") == printed), None)
    if twin is not None:
        raise InboxError(f"{name or src.name} is already waiting to be filed")
    item_id = new_id()
    dest = folder_of(root, item_id)
    dest.mkdir(parents=True)
    try:
        for i, f in enumerate(files, 1):
            check(cancel)
            if progress is not None:
                progress(
                    {"stage": "inbox", "step": "copy", "index": i, "total": len(files), "folder": name or src.name}
                )
            out = dest / f.relative_to(src)
            out.parent.mkdir(parents=True, exist_ok=True)
            if copy:
                shutil.copy2(f, out)
            else:
                os.replace(f, out)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    item = {
        "id": item_id,
        "root": str(root),
        "name": name or src.name,
        "from": source or str(src),
        "added": time.time(),
        "state": "new",
        "print": printed,
    }
    save(item)
    return item


# ---- an album already in the library ------------------------------------------------------------------------------------


def audio_print(files: list) -> str:
    """The same files, wherever they are and whatever they're called: their audio files' sizes, in order of size. A
    copy of an album has the very same; another album practically never does."""
    sizes = []
    for p in files:
        if Path(p).suffix.lower() in library_index.AUDIO:
            try:
                sizes.append(Path(p).stat().st_size)
            except OSError:
                continue
    return "-".join(str(n) for n in sorted(sizes))


def _title(s: str) -> str:
    return re.sub(r"[^\w]+", " ", str(s or "").casefold()).strip()


def _songs(files: list) -> list:
    """Each song's (length, title), read from its tags."""
    from .tagging import read_track

    out = []
    for p in files:
        if Path(p).suffix.lower() not in library_index.AUDIO:
            continue
        try:
            t = read_track(Path(p))
        except Exception:
            t = {}
        out.append((float(t.get("length") or 0), _title(t.get("title"))))
    return out


def _get(entry, key, default=None):
    return entry.get(key, default) if isinstance(entry, dict) else getattr(entry, key, default)


def _rank(quality: str, label: str) -> tuple:
    """How good a copy is: compressed, then lossless, then hi-res; then the bit depth and sample rate, or bit rate."""
    kind = {"lossy": 0, "lossless": 1, "hires": 2}.get(quality or "", 0)
    m = re.search(r"(\d+)/(\d+(?:\.\d+)?)", label or "")
    k = re.search(r" (\d+)\b", label or "")
    return (kind, int(m.group(1)) if m else 0, float(m.group(2)) if m else 0.0, int(k.group(1)) if k and not m else 0)


def library_albums(root: Path) -> list:
    """The library's albums (the window's own read of it, kept on this computer: only albums new since are read)."""
    try:
        return library_index.scan(Path(root), layout_only=True).albums
    except (OSError, FileNotFoundError):
        return []


def find_duplicate(root: Path, folder: Path, entry=None, albums: list | None = None) -> dict | None:
    """The album in the library that `folder` is a copy of, or None: as many songs, the same lengths within a second,
    and the same titles or the same MusicBrainz release (of several, the one with the same release, then the closest
    album and artist names). Says where it is, how good it is, and whether this copy is better."""
    from .matching import similarity

    root, folder = Path(root), Path(folder)
    files = _files(folder)
    if not files:
        return None
    if entry is None:
        entry = library_index.read_album(folder.parent, folder, files)
    count, seconds = len(files), float(_get(entry, "seconds") or 0)
    songs, found = None, []
    for other in library_albums(root) if albums is None else albums:
        rel = _get(other, "folder") or ""
        if not rel or _get(other, "tracks") != count or abs(float(_get(other, "seconds") or 0) - seconds) > count + 0.5:
            continue
        where = root / rel
        if not where.is_dir() or FOLDER in Path(rel).parts:
            continue
        theirs = _songs(library_index.album_files(where, root))
        songs = songs if songs is not None else _songs(files)
        if len(theirs) != len(songs):
            continue
        if any(abs(a - b) > 1.0 for a, b in zip(sorted(x[0] for x in songs), sorted(x[0] for x in theirs))):
            continue
        same_release = bool(_get(entry, "mb_release_id")) and _get(entry, "mb_release_id") == _get(
            other, "mb_release_id"
        )
        named = sorted(x[1] for x in songs)
        same_titles = any(named) and named == sorted(x[1] for x in theirs)
        if not (same_release or same_titles):
            continue
        if isinstance(other, dict):
            other = library_index.AlbumEntry(
                **{k: v for k, v in other.items() if k in library_index.AlbumEntry.__dataclass_fields__}
            )
        close = similarity(_get(entry, "album") or "", other.album) + similarity(
            _get(entry, "artist") or "", other.artist
        )
        found.append((same_release, close, other))
    if not found:
        return None
    same_release, _close, other = max(found, key=lambda x: (x[0], x[1]))
    better = _rank(_get(entry, "quality"), _get(entry, "format_label")) > _rank(other.quality, other.format_label)
    why = ""
    if better:
        why = _not_real(folder)
        better = not why  # a FLAC made from the library's MP3, or hi-res upscaled: not better
    return {
        "folder": other.folder,
        "artist": other.artist,
        "album": other.album,
        "year": other.year,
        "format": other.format_label,
        "quality": other.quality,
        "better": better,
        # why a copy that looks better isn't, in the quality check's words ("Made from an MP3 file"), "" otherwise
        "why": why,
        "how": "the same MusicBrainz release" if same_release else "the same songs, each as long",
    }


def _not_real(folder: Path) -> str:
    """ "" when a copy that looks better holds the sound its files claim, else what the quality check's call on its first
    song found, in its words (made from an MP3). Nothing with the quality check off; a song that can't be checked counts
    as real."""
    try:
        from . import decide
        from .gui import audio
        from .gui.settings import Settings

        if not Settings.load().quality_check:
            return ""

        songs = [
            p
            for p in library_index.album_files(Path(folder))
            if p.suffix.lower() in (".flac", ".wav", ".aiff", ".aif", ".m4a", ".alac")
        ]
        if not songs:
            return ""
        call = decide.track_verdict(audio.analyze(songs[0]))
        if call["verdict"] != "lossy_source":
            return ""
        return decide.note(call) or "Not better"
    except Exception:  # noqa: BLE001 - no ffmpeg, an unreadable file: don't block on the check
        return ""


def _carry_extras(old: Path, new: Path) -> None:
    """Replace keeps what the library's copy had beside its songs (covers, scans, cue, log) where the new copy has none
    of that name, so replacing never loses a cover."""
    audio_ext = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".ape", ".wv", ".alac", ".aac"}
    for f in Path(old).rglob("*"):
        if f.is_file() and f.suffix.lower() not in audio_ext and not f.name.startswith("."):
            to = Path(new) / f.relative_to(old)
            if not to.exists():
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, to)


# ---- preparing: what the album is, and what filing it would do --------------------------------------------------------


def _files(folder: Path) -> list:
    return library_index.album_files(folder)


def _target(root: Path, meta: AlbumMeta) -> str:
    """Where an album goes: <Artist>/<Album (Year)>, in the artist's folder already there, never onto another album
    (a second copy gets " (2)")."""
    artist = meta.albumartist or "Unknown artist"
    folder, _new = organize.target(organize.layout(root), artist, meta.album or "Unknown album", meta.year)
    artist_dir = folder.split("/")[0]
    name = album_folder_name(meta) if meta.album else "Unknown album"
    base = f"{artist_dir}/{name}"
    out, n = base, 2
    while (Path(root) / out).exists():
        out = f"{base} ({n})"
        n += 1
    return out


def prepare(
    root: Path,
    item_id: str,
    mb_client=None,
    *,
    ctdb_session=None,
    albums: list | None = None,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> dict:
    """Look the album over (see the module's notes) and keep what was found. Returns the item."""
    from . import cdcheck
    from . import musicbrainz as mb

    root = Path(root)
    folder = folder_of(root, item_id)
    if not folder.is_dir():
        raise InboxError("that album isn't waiting to be filed any more")
    item = load(item_id) or {"id": item_id, "name": item_id, "from": "", "added": time.time()}
    item.update(root=str(root), state="preparing", error="")
    save(item)
    say = progress or (lambda _e: None)
    files = _files(folder)
    try:
        # what it is now
        entry = library_index.read_album(folder.parent, folder, files)
        item["format"], item["quality"], item["songs"] = entry.format_label, entry.quality, entry.tracks
        item["print"] = audio_print(files)
        # a copy of an album the library has already: said, and never filed beside it
        say({"stage": "inbox", "step": "duplicate", "folder": item["name"]})
        item["duplicate"] = find_duplicate(root, folder, entry, albums)
        meta, skipped = retag.read_album(folder)
        item["tags"] = meta.to_dict()
        item["untaggable"] = skipped
        # damage
        damaged = []
        for i, f in enumerate([f for f in files if f.suffix.lower() == ".flac"], 1):
            check(cancel)
            say({"stage": "inbox", "step": "damage", "index": i, "folder": item["name"]})
            status, detail = integrity.test_file(f)
            if status == integrity.DAMAGED:
                damaged.append({"file": f.relative_to(folder).as_posix(), "detail": detail})
        item["damaged"] = damaged
        # MusicBrainz
        item["matches"], item["proposal"] = [], None
        # a copy of a library album is only removed or put in its place as it is: MusicBrainz, the CD database and the
        # loudness are left alone
        known = bool(item["duplicate"])
        if mb_client is not None and not known:
            say({"stage": "inbox", "step": "musicbrainz", "folder": item["name"]})
            found: dict = {}
            try:
                cd_files = cdcheck.album_files(folder)
                toc = cdcheck.toc_from_files(cd_files)
                for rid, exact in cdcheck.musicbrainz_releases(mb_client, toc)[:4]:
                    m = mb.score_release(meta, mb_client.release(rid))
                    if exact:
                        m.score = max(m.score, 0.95)
                        m.reasons.insert(0, "the CD's own disc ID")
                    else:
                        m.reasons.insert(0, "its track lengths fit the CD")
                    found[m.release_id] = m
            except (cdcheck.NotACd, Exception):  # not a CD rip, or MusicBrainz didn't answer: go on by name
                pass
            check(cancel)
            try:
                for m in mb.find_matches(mb_client, meta, lookups=4):
                    found.setdefault(m.release_id, m)
                if not any(m.score >= GOOD for m in found.values()):
                    for m in mb.find_matches_by_songs(mb_client, meta, skip=set(found), lookups=4):
                        found.setdefault(m.release_id, m)
            except mb.MBError as exc:
                item["mb_error"] = str(exc)
            ranked = sorted(found.values(), key=lambda m: -m.score)[:6]
            item["matches"] = [m.to_dict() for m in ranked]
            if ranked and ranked[0].score >= GOOD:
                use(root, item, ranked[0].release_id, mb_client, save_item=False)
        # the cover: its own, or the release's
        item["cover"] = _cover_state(folder, files)
        if not item["cover"]["has"] and item.get("proposal") and mb_client is not None:
            check(cancel)
            p = item["proposal"]
            try:
                data = mb_client.cover(p.get("release_id_for_cover") or p["release_id"], p.get("release_group_id", ""))
            except Exception:
                data = None
            if data:
                cover = meta_dir() / f"{item_id}.cover.jpg"
                cover.parent.mkdir(parents=True, exist_ok=True)
                cover.write_bytes(data)
                item["cover"] = {"has": False, "found": True, "file": cover.name}
        # the CD it came from, in the CUETools database, and the loudness
        item["cd"], item["loudness"] = {}, {}
        if not known:
            try:
                say({"stage": "inbox", "step": "cd", "folder": item["name"]})
                item["cd"] = cdcheck.check_album(folder, session=ctdb_session, cancel=cancel, write=False)
            except ConnectionError as exc:
                item["cd"] = {"verdict": "offline", "detail": str(exc)}
            except Exception as exc:  # never a reason not to file the album
                item["cd"] = {"verdict": "not-cd", "detail": str(exc)}
            try:
                say({"stage": "inbox", "step": "loudness", "folder": item["name"]})
                m = loudness.measure_album(files, cancel=cancel)
                item["loudness"] = {
                    "lufs": m["lufs"],
                    "gain": m["gain"],
                    "peak": m["peak"],
                    "songs": {Path(k).relative_to(folder).as_posix(): v for k, v in m["songs"].items()},
                }
            except loudness.LoudnessError as exc:
                item["loudness"] = {"error": str(exc)}
        # per-song tidying
        lib = tidy.read_library(folder.parent, [item_id])
        item["tidy"] = [c for c in tidy.scan(folder.parent, library=lib)["changes"] if c["rule"] in TIDY_RULES]
        item["state"] = "ready"
    except Exception as exc:
        item["state"], item["error"] = "failed", f"{type(exc).__name__}: {exc}"
        if isinstance(exc, Cancelled):
            item["state"], item["error"] = "new", ""
        save(item)
        raise
    item["target"] = _target(root, AlbumMeta.from_dict((item.get("proposal") or {}).get("meta") or item["tags"]))
    save(item)
    return item


def set_cover(item_id: str, data: bytes) -> dict:
    """An image chosen on this computer as the album's cover (a JPEG or PNG; as Upload cover on an album's page):
    kept beside the item until it's filed, then written as the album's cover.jpg (or .png) in place of its own, which
    goes to the Trash."""
    png = data[:8] == b"\x89PNG\r\n\x1a\n"
    if not (png or data[:3] == b"\xff\xd8\xff"):
        raise InboxError("choose a JPEG or PNG image")
    item = load(item_id)
    if not item:
        raise InboxError("that album isn't waiting to be filed any more")
    for old in (f"{item_id}.cover.jpg", f"{item_id}.cover.png"):
        try:
            (meta_dir() / old).unlink()
        except OSError:
            pass
    name = f"{item_id}.cover.{'png' if png else 'jpg'}"
    meta_dir().mkdir(parents=True, exist_ok=True)
    (meta_dir() / name).write_bytes(data)
    item["cover"] = {**(item.get("cover") or {}), "found": True, "file": name, "chosen": True}
    item["updated"] = time.time()
    save(item)
    return item


def _cover_state(folder: Path, files: list) -> dict:
    from .rawtags import TAGGED
    from .tagging import folder_cover, read_track

    if folder_cover(folder) is not None:
        return {"has": True, "found": False, "file": ""}
    embedded = any(read_track(p).get("has_art") for p in files[:1] if p.suffix.lower() in TAGGED)
    return {"has": embedded, "found": False, "file": ""}


def use(root: Path, item: dict, release_id: str, mb_client, *, save_item: bool = True) -> dict:
    """Propose a release for the album: the tags it would give, and
    what they change."""
    meta = AlbumMeta.from_dict(item["tags"])
    release = mb_client.release(release_id)
    new, warnings = retag.from_release(meta, release)
    from . import musicbrainz as mb

    m = mb.score_release(meta, release)
    item["proposal"] = {
        "release_id": release_id,
        "title": m.title,
        "artist": m.artist,
        "date": m.date,
        "formats": m.formats,
        "score": m.score,
        "reasons": m.reasons,
        "warnings": warnings,
        "release_group_id": m.release_group_id,
        "meta": new.to_dict(),
        "changes": retag.preview(meta, new),
    }
    item["target"] = _target(Path(root), new)
    if save_item:
        save(item)
    return item


def drop_proposal(root: Path, item: dict) -> dict:
    item["proposal"] = None
    item["target"] = _target(Path(root), AlbumMeta.from_dict(item["tags"]))
    save(item)
    return item


# ---- filing ----------------------------------------------------------------------------------------------------------


def file_album(
    root: Path,
    item_id: str,
    *,
    as_it_is: bool = False,
    replace: bool = False,
    trash: Path | None = None,
    albums: list | None = None,
) -> dict:
    """Move the album into the library: with its proposal's tags, the tidy fixes, ReplayGain, the cover and the songs
    named from their tags (all left out with `as_it_is`). Returns {"folder": where it went, "written", "problems"}.
    An album the library already has is refused (and marked so), unless `replace`: then the library's copy goes to the
    Trash and this one takes its place."""
    from . import cdcheck, rawtags

    root = Path(root)
    folder = folder_of(root, item_id)
    item = load(item_id)
    if not folder.is_dir() or not item:
        raise InboxError("that album isn't waiting to be filed any more")
    if item.get("state") != "ready":
        raise InboxError("that album hasn't been looked over yet")
    # looked at again now: the library may have changed since (the same album filed from the Inbox in the meantime)
    dup = find_duplicate(root, folder, albums=albums)
    if dup != item.get("duplicate"):
        item["duplicate"] = dup
        save(item)
    if dup and not replace:
        raise InboxError(f"{dup['artist']} – {dup['album']} is already in your library, in {dup['folder']}")
    if replace and not dup:
        raise InboxError("that album isn't in your library, so there's nothing to replace")
    replaced = ""
    problems = []
    meta = AlbumMeta.from_dict(item["tags"])
    if not as_it_is:
        proposal = item.get("proposal")
        if proposal:
            new = retag.meta_from_dict(proposal["meta"])
            result = retag.write(folder, new)
            problems += result["failures"]
            meta = new
        # the per-song tidy rules, on the tags as they are now (after the release's)
        lib = tidy.read_library(folder.parent, [item_id])
        fixes = [c for c in tidy.scan(folder.parent, library=lib)["changes"] if c["rule"] in TIDY_RULES]
        if fixes:
            fixed = tidy.apply(folder.parent, fixes)
            problems += [f"{p['path']}: {p['reason']}" for p in fixed["problems"]]
        lou = item.get("loudness") or {}
        if lou.get("songs"):
            album = {"lufs": lou["lufs"], "peak": lou["peak"]}
            for rel, song in lou["songs"].items():
                try:
                    rawtags.write(folder / rel, loudness.tags_for(song, album, opus=rel.lower().endswith(".opus")))
                except (rawtags.RawTagError, OSError, ValueError) as exc:
                    problems.append(f"{rel}: ReplayGain not written ({exc})")
        cover = item.get("cover") or {}
        src = meta_dir() / cover["file"] if cover.get("found") and cover.get("file") else None
        if src is not None and src.is_file() and cover.get("chosen"):
            # one chosen by hand: in place of the album's own cover files, which go to the Trash
            from .health import _trash_place
            from .tagging import cover_files

            old = cover_files(folder)
            if old:
                gone = _trash_place(folder, root, trash, "cover replaced")
                gone.mkdir(parents=True, exist_ok=True)
                for f in old:
                    shutil.move(str(f), str(gone / f.name))
            shutil.copy2(src, folder / ("cover" + src.suffix))
        elif src is not None and src.is_file() and not (folder / "cover.jpg").exists():
            shutil.copy2(src, folder / "cover.jpg")
        # the songs named from their tags, and folder.jpg as cover.jpg
        files = _files(folder)
        in_discs = any(p.parent != folder for p in files)
        for p, name in organize._tag_names(files, in_discs).items():
            to = p.with_name(name)
            if name != p.name and (not to.exists() or organize._same_file(p, to)):
                os.rename(p, to)
        plan = organize.rename_plan(folder.parent, [item_id])
        for m in plan["moves"]:
            if m["with"]:
                os.rename(folder.parent / m["from"], folder.parent / m["to"])
    if replace:
        # the library's copy to the Trash, this one in its place (its folder's name, where it was)
        from .health import _trash_place

        old = root / dup["folder"]
        _carry_extras(old, folder)
        gone = _trash_place(old, root, trash, "replaced from the Inbox")
        gone.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(gone))
        replaced = str(gone)
        target = dup["folder"]
    else:
        target = _target(root, meta)
    dest = root / target
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.rename(folder, dest)
    cd = item.get("cd") or {}
    if cd.get("verdict") == "match":
        try:
            files = cdcheck.album_files(dest)
            (dest / cdcheck.SIDECAR).write_text(
                json.dumps(
                    {
                        "verdict": "match",
                        "crc": cd["crc"],
                        "confidence": cd["confidence"],
                        "toc": cd["toc"],
                        "disc_id": cd.get("disc_id", ""),
                        "files": cdcheck.file_signature(files),
                        "checked": time.strftime("%Y-%m-%d"),
                    },
                    indent=1,
                ),
                encoding="utf-8",
            )
        except Exception as exc:
            problems.append(f"the CD check couldn't be kept ({exc})")
    forget(item_id)
    return {"folder": target, "problems": problems, "replaced": replaced}


def forget(item_id: str) -> None:
    for p in (_meta_path(item_id), meta_dir() / f"{item_id}.cover.jpg", meta_dir() / f"{item_id}.cover.png"):
        try:
            p.unlink()
        except OSError:
            pass


def remove(root: Path, item_id: str, trash: Path | None = None) -> str:
    """Put an album in the Inbox into the Trash. Returns where it went."""
    from .health import _trash_place

    root = Path(root)
    folder = folder_of(root, item_id)
    if not folder.is_dir():
        forget(item_id)
        return ""
    item = load(item_id)
    named = folder.with_name(folder_component(item.get("name") or item_id) or item_id)
    dest = _trash_place(named, root, trash, "removed from the Inbox")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(folder), str(dest))
    forget(item_id)
    return str(dest)
