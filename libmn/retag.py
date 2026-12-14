"""Edit the tags of an album that is already in the library: by hand, or from a MusicBrainz release.

The album is read into an AlbumMeta whose tracks are keyed by their path inside the album folder. A MusicBrainz
release is applied to it the same way as for a download (musicbrainz.apply_release: album fields always, track
titles and numbers when the counts agree), and `preview` lists every value that would change, so nothing is written
before it has been seen. `write` then changes only the tags the editor knows about (titles, artists, album, numbers,
date, original date, genre, compilation, comment, composer, label, catalogue number and the MusicBrainz IDs): every
other tag in each file (ReplayGain, lyrics...) and the embedded cover stay as they were, and only the files whose tags
actually change are touched. A tag the editor shows but wasn't changed is written back exactly as the file has it, every
value kept: a second GENRE or ARTIST is never dropped because another tag changed.
Optionally the files are renamed to match ("03 - Title.flac", in the album's own naming style); a name already taken
is never overwritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from collections import Counter
from pathlib import Path

from . import matching, paths, tagging
from .model import natural_key
from .tagging import (
    MULTI,
    AlbumMeta,
    TrackMeta,
    diff,
    file_tags,
    read_track,
    shown,
    split_values,
    write_flac,
    write_m4a,
    write_mp3,
    write_ogg,
)

EDITABLE = (".flac", ".mp3", ".m4a", ".ogg", ".opus")  # .m4a: Apple Music's AAC and ALAC
_WRITE = {".flac": write_flac, ".mp3": write_mp3, ".m4a": write_m4a, ".ogg": write_ogg, ".opus": write_ogg}


def _writer(fn):
    """A writer owning what Edit tags manages when it's called (EDITED and Settings' custom tags, tagging.edited), and
    any other tag the record being put back holds (a custom tag since taken out of Settings)."""

    def write(path, tags, cover=None):
        return fn(path, tags, cover, keys=tagging.edited() + tuple(k for k in tags if k not in tagging.edited()))

    return write


WRITERS = {ext: _writer(fn) for ext, fn in _WRITE.items()}
OTHER_AUDIO = (".wav", ".aiff", ".aif", ".wv", ".ape", ".wma", ".aac")
ALBUM_KEYS = ("albumartist", "album", "date", "originaldate", "genre", "compilation", "label", "catalog", "comment")


class RetagError(RuntimeError):
    pass


def _majority(values: list) -> str:
    values = [v for v in values if v]
    return max(set(values), key=values.count) if values else ""


def album_files(folder: Path) -> tuple:
    """([editable track paths], [other audio files that cannot be tagged here]), relative to the folder, in order."""
    files = sorted(
        (p for p in folder.rglob("*") if p.is_file() and not paths.is_hidden(p, folder)),
        key=lambda p: natural_key(p.relative_to(folder).as_posix()),
    )
    edit = [p.relative_to(folder).as_posix() for p in files if p.suffix.lower() in EDITABLE]
    other = [p.relative_to(folder).as_posix() for p in files if p.suffix.lower() in OTHER_AUDIO]
    return edit, other


def read_album(folder: Path) -> tuple:
    """(AlbumMeta of the album as its files say, [files that could not be read or tagged]). Each track's `source` is
    its path inside the album folder."""
    folder = Path(folder)
    edit, other = album_files(folder)
    tags, skipped = [], list(other)
    for rel in edit:
        t = read_track(folder / rel)
        if t.get("error"):
            skipped.append(rel)
            continue
        t["rel"] = rel
        tags.append(t)
    if not tags:
        raise RetagError(
            "no FLAC, MP3, M4A, OGG or Opus files whose tags can be edited"
            + (f" ({len(other)} other audio files)" if other else "")
        )
    # with no album artist, a compilation's is Various Artists and a guest's song is its artist's (the phone's rule)
    meta = AlbumMeta(
        albumartist=matching.album_artist(
            [t.get("albumartist") for t in tags],
            [t.get("artist") for t in tags],
            any(t.get("compilation") for t in tags),
        ),
        album=_majority([t.get("album") for t in tags]),
        date=_majority([str(t.get("date") or "") for t in tags]),
        genre=_majority([t.get("genre") for t in tags]),
        label=_majority([t.get("label") for t in tags]),
        catalog=_majority([t.get("catalog") for t in tags]),
        mb_release_id=_majority([t.get("mb_release_id") for t in tags]),
        mb_releasegroup_id=_majority([t.get("mb_releasegroup_id") for t in tags]),
        mb_albumartist_id=_majority([t.get("mb_albumartist_id") for t in tags]),
        source_url=_majority([t.get("source_url") for t in tags]),
        originaldate=_majority([str(t.get("originaldate") or "") for t in tags]),
        compilation=_majority([t.get("compilation") for t in tags]),
        comment=_majority([t.get("comment") for t in tags]),
    )
    if tagging.CUSTOM:  # Settings › Custom tags: each the value most songs have ("" for none)
        per = []
        for t in tags:
            try:
                per.append(file_tags(folder / t["rel"], tagging.CUSTOM))
            except Exception:
                per.append({})
        meta.custom = {k: _majority([shown(k, f.get(k)) for f in per]) for k in tagging.CUSTOM}
    for _i, t in enumerate(tags, 1):
        artist = t.get("artist") or ""
        meta.tracks.append(
            TrackMeta(
                source=t["rel"],
                title=t.get("title") or "",
                track=t.get("track") or 0,
                disc=t.get("disc") or 1,
                artist="" if artist == meta.albumartist else artist,
                length=t.get("length") or None,
                mb_track_id=t.get("mb_track_id") or "",
                mb_recording_id=t.get("mb_recording_id") or "",
                composer=t.get("composer") or "",
            )
        )
    meta.sources = {k: "tags" for k in ALBUM_KEYS}
    return meta, skipped


# what a release says about one pressing, never taken into the tags: its label and catalogue number, its release ID and
# release-track IDs. What is true of the album on any pressing is: the release group's title and first year, the artist,
# the songs and their recording IDs, and the release group's ID (which the Health Check uses).
def from_release(meta: AlbumMeta, release: dict) -> tuple:
    """(new AlbumMeta, warnings): `meta` with what a MusicBrainz release says about the album in general applied, and
    nothing about that one pressing (the album keeps its own label and catalogue number; release IDs are removed).
    Tracks keep their files."""
    from . import musicbrainz as mb

    new, warnings = mb.apply_release(meta, release)
    new.custom = dict(meta.custom or {})  # MusicBrainz says nothing of the custom tags: kept as they were
    generic(new, release, meta)
    return new, warnings


def generic(new: AlbumMeta, release: dict, before: AlbumMeta | None = None) -> AlbumMeta:
    """Leave out of `new` what `release` says about its one pressing (in place): the release group's title, the label
    and catalogue number `before` had (none without it), and no release or release-track IDs."""
    group = release.get("release-group") or {}
    new.album = group.get("title") or new.album
    new.label, new.catalog = (before.label, before.catalog) if before is not None else ("", "")
    new.mb_release_id = ""
    for f in ("label", "catalog"):
        new.sources[f] = before.sources.get(f, "tags") if before is not None else ""
    for t in new.tracks:
        t.mb_track_id = ""
    return new


TRACK_ARTISTS = "track_artists"  # the review's "Artist (every track)" row, and its Keep mine


def _artist(meta: AlbumMeta, t: TrackMeta) -> str:
    """The ARTIST `write` puts in the track's file: its own artist, or the album artist when it has none."""
    return t.artist or meta.albumartist


def preview(old: AlbumMeta, new: AlbumMeta) -> list:
    """Every value that would change, as tagging.diff gives them (tracks paired by their file). A track whose artist
    follows the album artist ("" in its TrackMeta) gets a new ARTIST when the album artist changes, which no track row
    shows: those are one album row, TRACK_ARTISTS."""
    out = diff(old, new)
    listed = {x["source"] for x in out if x["scope"] == "track" and x["field"] == "artist"}
    olds = {t.source: t for t in old.tracks}
    hidden = [
        (_artist(old, olds[t.source]), _artist(new, t))
        for t in new.tracks
        if t.source in olds and t.source not in listed and _artist(old, olds[t.source]) != _artist(new, t)
    ]
    if hidden:
        out.append(
            {
                "scope": "album",
                "source": "",
                "field": TRACK_ARTISTS,
                "old": _majority([a for a, _ in hidden]),
                "new": _majority([b for _, b in hidden]),
            }
        )
    return out


# ---- writing ------------------------------------------------------------------------------------------------------


def _current(path: Path) -> dict:
    """The tags of one file that `write` manages, as Vorbis-style keys, each with all its values in order, so the ones
    the editor does not change are written back exactly as they were."""
    return {k: v for k, v in file_tags(path, tagging.edited()).items() if v}


def _wanted(meta: AlbumMeta, t: TrackMeta, totals: dict, disctotal: int, old: AlbumMeta | None = None) -> dict:
    """The values the editor sets for one track, as the editor shows them ("" removes a tag). With `old` (the album as
    read), a comment left as it was isn't set: each file keeps its own (comments often differ song by song)."""
    out = {
        "TITLE": t.title,
        "ARTIST": t.artist or meta.albumartist,
        "ALBUMARTIST": meta.albumartist,
        "ALBUM": meta.album,
        "TRACKNUMBER": str(t.track) if t.track else "",
        "TRACKTOTAL": str(totals.get(t.disc) or ""),
        "DISCNUMBER": str(t.disc) if disctotal > 1 or t.disc > 1 else "",
        "DISCTOTAL": str(disctotal) if disctotal > 1 else "",
        "DATE": meta.date,
        "ORIGINALDATE": meta.originaldate,
        "GENRE": meta.genre,
        "COMPILATION": "1" if shown("COMPILATION", [meta.compilation or ""]) else "",
        "COMMENT": meta.comment,
        "COMPOSER": t.composer,
        "LABEL": meta.label,
        "CATALOGNUMBER": meta.catalog,
        "MUSICBRAINZ_ALBUMID": meta.mb_release_id,
        "MUSICBRAINZ_RELEASEGROUPID": meta.mb_releasegroup_id,
        "MUSICBRAINZ_ALBUMARTISTID": meta.mb_albumartist_id,
        "MUSICBRAINZ_RELEASETRACKID": t.mb_track_id,
        "MUSICBRAINZ_TRACKID": t.mb_recording_id,
    }
    if old is not None and (meta.comment or "") == (old.comment or ""):
        del out["COMMENT"]
    for k, v in (meta.custom or {}).items():  # only the custom tags the album says: a save without them
        if k in tagging.CUSTOM:  # (a MusicBrainz match) leaves each file's as it is
            out[k] = str(v or "")
    return out


ALIASES = {"ALBUMARTIST": "ALBUM ARTIST", "TRACKTOTAL": "TOTALTRACKS", "DISCTOTAL": "TOTALDISCS", "DATE": "YEAR"}


def write(folder: Path, meta: AlbumMeta, *, rename: bool = False, leave: dict | None = None) -> dict:
    """Write `meta` into the album's files. Only the managed tags change, and only in files where one of them actually
    differs. TRACKTOTAL is the larger of what the tags said and the number of tracks there, so an incomplete album keeps
    saying it is incomplete. With `rename`, files are renamed to '<number> - <title>' in the album's own style.
    `leave`: {file: {tags}} left as each file has them (side changes declined in the review, `leave_from_kept`).
    Returns {"written": [files], "unchanged": n, "renamed": [[old, new]], "failures": [...]}."""
    folder = Path(folder)
    totals, disctotal = _totals(folder, meta)
    old = _read_or_none(folder)
    out = {"written": [], "unchanged": 0, "renamed": [], "failures": []}
    for t in meta.tracks:
        path = folder / t.source
        try:
            current, merged = _merge(path, meta, t, totals, disctotal, (leave or {}).get(t.source, ()), old)
            if merged == current:
                out["unchanged"] += 1
                continue
            WRITERS[path.suffix.lower()](path, merged)
            out["written"].append(t.source)
        except Exception as exc:  # one file's trouble never stops the others
            out["failures"].append(f"{t.source}: {type(exc).__name__}: {exc}")
    if rename:
        out["renamed"] = rename_files(folder, meta)
    return out


def _totals(folder: Path, meta: AlbumMeta) -> tuple:
    """({disc: TRACKTOTAL}, DISCTOTAL) as `write` sets them, after checking every file is the album's own."""
    known = {t.source for t in meta.tracks}
    for src in known:
        p = (folder / src).resolve()
        if not p.is_relative_to(folder.resolve()) or not p.is_file() or p.suffix.lower() not in EDITABLE:
            raise RetagError(f"{src!r} is not one of this album's files whose tags can be edited")
    old_totals: dict = {}
    for src in known:
        t = read_track(folder / src)
        old_totals[t.get("disc") or 1] = max(old_totals.get(t.get("disc") or 1, 0), t.get("tracktotal") or 0)
    totals = {}
    for t in meta.tracks:
        count = sum(1 for x in meta.tracks if x.disc == t.disc)
        top = max((x.track for x in meta.tracks if x.disc == t.disc), default=0)
        mb_count = meta.sources.get("tracks") == "musicbrainz"
        totals[t.disc] = count if mb_count else max(count, top, old_totals.get(t.disc, 0))
    return totals, max((t.disc for t in meta.tracks), default=1)


def _read_or_none(folder: Path) -> AlbumMeta | None:
    try:
        return read_album(folder)[0]
    except RetagError:
        return None


def _merge(
    path: Path, meta: AlbumMeta, t: TrackMeta, totals: dict, disctotal: int, leave=(), old: AlbumMeta | None = None
) -> tuple:
    """(the file's managed tags now, what `write` would leave in it), each {KEY: [values]}. A tag whose value reads the
    same as the editor's (`tagging.shown`: the first value, or "Jazz; Soul" for several genres) is left exactly as the
    file has it, every value kept. `leave`: tags left as the file has them (a review's side change declined:
    "files:<TAG>" rows)."""
    current = _current(path)
    merged = dict(current)
    for key, value in _wanted(meta, t, totals, disctotal, old).items():
        value = value or ""
        if key in current and shown(key, current[key]) == value:
            pass  # not changed: kept as it is, a second ARTIST or GENRE with it
        elif value:
            merged[key] = split_values(key, value)
        else:
            merged.pop(key, None)
        merged.pop(ALIASES.get(key, "\0"), None)  # one spelling of each tag, not two that disagree
    for key in leave:
        if key in current:
            merged[key] = current[key]
        else:
            merged.pop(key, None)
    return current, merged


# which review row (preview) covers a change to each tag, and the words for one no row covers
_ALBUM_KEYS = {
    "ALBUMARTIST": "albumartist",
    "ALBUM": "album",
    "DATE": "date",
    "GENRE": "genre",
    "LABEL": "label",
    "ORIGINALDATE": "originaldate",
    "COMPILATION": "compilation",
    "COMMENT": "comment",
    "CATALOGNUMBER": "catalog",
    "MUSICBRAINZ_ALBUMID": "mb_release_id",
    "MUSICBRAINZ_RELEASEGROUPID": "mb_releasegroup_id",
    "MUSICBRAINZ_ALBUMARTISTID": "mb_albumartist_id",
}
_TRACK_KEYS = {
    "TITLE": "title",
    "TRACKNUMBER": "track",
    "DISCNUMBER": "disc",
    "ARTIST": "artist",
    "MUSICBRAINZ_RELEASETRACKID": "mb_track_id",
    "MUSICBRAINZ_TRACKID": "mb_recording_id",
    "COMPOSER": "composer",
}
_WORDS = {
    "ALBUMARTIST": "Album artist",
    "ALBUM": "Album",
    "DATE": "Date",
    "GENRE": "Genre",
    "LABEL": "Label",
    "CATALOGNUMBER": "Catalogue no.",
    "TITLE": "Title",
    "TRACKNUMBER": "Track number",
    "DISCNUMBER": "Disc number",
    "ARTIST": "Artist",
    "TRACKTOTAL": "Number of tracks",
    "DISCTOTAL": "Number of discs",
    "TOTALTRACKS": "Number of tracks",
    "TOTALDISCS": "Number of discs",
    "YEAR": "Date",
    "ALBUM ARTIST": "Album artist",
    "ORIGINALDATE": "Original date",
    "COMPILATION": "Compilation",
    "COMMENT": "Comment",
    "COMPOSER": "Composer",
}


def _said(key: str, values) -> str:
    """A tag's values as the review says them: all of them, "A; B", so a change of a second value shows."""
    if not values:
        return ""
    return shown(key, values) if key in MULTI or key == "COMPILATION" else "; ".join(values)


def unlisted(folder: Path, old: AlbumMeta, new: AlbumMeta, rows: list) -> list:
    """Review rows for what a save of `new` would change in the files that `rows` (from preview) doesn't say: one
        song whose album title differs from the rest, track and disc totals, a second spelling of a tag. Each is
        {"scope": "album", "field": "files:<TAG>", "label", "old", "new", "files"}, said once for all the files it touches
    ."""
    folder = Path(folder)
    album_rows = {x["field"] for x in rows if x["scope"] == "album"}
    track_rows = {(x["source"], x["field"]) for x in rows if x["scope"] == "track"}
    totals, disctotal = _totals(folder, new)
    found: dict = {}
    sources: dict = {}
    for t in new.tracks:
        try:
            current, merged = _merge(folder / t.source, new, t, totals, disctotal, (), old)
        except Exception:  # write reports a file's trouble itself
            continue
        for key in set(current) | set(merged):
            if current.get(key) == merged.get(key):
                continue
            a, b = _said(key, current.get(key)), _said(key, merged.get(key))
            if (
                a == b
                or key.startswith("MUSICBRAINZ_")
                and (_ALBUM_KEYS.get(key) in album_rows or new.mb_releasegroup_id)
            ):
                continue
            f = _ALBUM_KEYS.get(key)
            if f and f in album_rows and (a or "") == (getattr(old, f) or ""):
                continue  # the album's row says it, and this file had the album's value
            if f"custom:{key}" in album_rows and (a or "") == ((old.custom if old else {}).get(key) or ""):
                continue  # the same for a custom tag
            f = _TRACK_KEYS.get(key)
            if f and ((t.source, f) in track_rows or key == "ARTIST" and TRACK_ARTISTS in album_rows):
                continue
            found.setdefault(key, []).append((a, b))
            sources.setdefault(key, []).append(t.source)
    out = []
    for key, pairs in sorted(found.items()):
        n = len(pairs)
        # one file's own before and after: the majority of each side separately paired "3/5" with "5", when the save
        # wrote 3 (of 5); values that differ by file are marked "e.g."
        a, b = Counter(pairs).most_common(1)[0][0]
        varies = len(set(pairs)) > 1
        out.append(
            {
                "scope": "album",
                "source": "",
                "field": f"files:{key}",
                "files": n,
                "sources": sources[key],
                "label": f"{_WORDS.get(key, key.title())} ({n} file{'s' if n != 1 else ''})",
                "old": f"e.g. {a}" if varies and a else a,
                "new": f"e.g. {b}" if varies and b else b,
            }
        )
    return out


# ---- undo ---------------------------------------------------------------------------------------------------------
# Before a save, each file's managed tags are kept as they were (all values, in order, for FLAC and Ogg; as read for
# MP3 and M4A, which the writers then put back the same way), with the renames the save made. `undo` writes them back
# and renames the files to their old names. One record per save, in the data folder's tag-undo/, the last UNDO_KEEP
# albums kept.
# FLAC and MP3 files also keep their metadata bytes as they were (FLAC: everything before the audio frames; MP3: the
# ID3v2 tag), beside the record in <id>.heads/: when the rest of the file is still byte for byte what it was, undo puts
# those bytes back, so the file is exactly what it was before the save, not just tagged the same. Otherwise the tags are written back as above.
UNDO_KEEP = 20
HEAD_LIMIT = 32 << 20  # metadata bigger than this (a huge embedded cover in every song) isn't kept byte for byte


def snapshot(path: Path) -> dict:
    """The managed tags of one file, in the form its writer takes back."""
    if path.suffix.lower() in (".flac", ".ogg", ".opus"):
        from .tagfile import FlacFile, OggFile

        f = FlacFile(path) if path.suffix.lower() == ".flac" else OggFile(path)
        return {k: list(v) for k, v in f.tags.items() if k in tagging.edited() and v}
    return _current(path)


def _head_end(path: Path) -> int:
    """Where a FLAC or MP3 file's metadata ends and its audio starts (0 for an MP3 with no ID3v2 tag)."""
    from .tagfile import FlacFile, id3v2_size

    if path.suffix.lower() == ".flac":
        return FlacFile(path).audio_offset
    with open(path, "rb") as f:
        return id3v2_size(f.read(10))


def _rest_sha1(path: Path, start: int) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        f.seek(start)
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def head(path: Path) -> dict | None:
    """A FLAC or MP3 file's metadata bytes as they are, with the length and SHA-1 of the rest of the file (the audio):
    {"bytes", "rest", "sha1"}. None for other formats or a head over HEAD_LIMIT."""
    path = Path(path)
    if path.suffix.lower() not in (".flac", ".mp3"):
        return None
    end = _head_end(path)
    if end > HEAD_LIMIT:
        return None
    with open(path, "rb") as f:
        data = f.read(end)
    return {"bytes": data, "rest": path.stat().st_size - end, "sha1": _rest_sha1(path, end)}


def _put_head_back(p: Path, kept: dict, data: bytes) -> bool:
    """Put a file's old metadata bytes back when the rest of it is still what it was. False (nothing done) otherwise."""
    from .tagfile import TagError, _rewrite

    try:
        end = _head_end(p)
    except (OSError, TagError):
        return False
    if p.stat().st_size - end != kept.get("rest") or _rest_sha1(p, end) != kept.get("sha1"):
        return False
    _rewrite(p, data, end)
    return True


def _undo_dir(folder: Path, base: Path) -> Path:
    return base / hashlib.sha1(str(Path(folder).resolve()).encode()).hexdigest()[:16]


def keep_for_undo(
    folder: Path, before: dict, result: dict, base: Path, label: str = "", heads: dict | None = None
) -> str:
    """Write the undo record of one save: `before` is {file: snapshot} taken before it, `heads` {file: head} likewise
    (optional), `result` what `write` returned. Returns the record's id ("" when nothing was written or renamed)."""
    changed = set(result.get("written") or []) | {o for o, _ in result.get("renamed") or []}
    if not changed:
        return ""
    renamed = {o: n for o, n in result.get("renamed") or []}
    record = {
        "folder": str(Path(folder).resolve()),
        "time": time.time(),
        "label": label,
        "files": {f: before[f] for f in result.get("written") or [] if f in before},
        "renamed": result.get("renamed") or [],
        "now": {f: renamed.get(f, f) for f in changed},
    }
    d = _undo_dir(folder, base)
    d.mkdir(parents=True, exist_ok=True)
    uid = f"{max(time.time_ns(), _newest(d) + 1):020d}"  # sorts in the order of the saves
    kept = {f: heads[f] for f in record["files"] if heads and heads.get(f)}
    if kept:
        hd = d / f"{uid}.heads"
        hd.mkdir(exist_ok=True)
        record["heads"] = {}
        for i, (f, h) in enumerate(sorted(kept.items())):
            (hd / f"{i}.bin").write_bytes(h["bytes"])
            record["heads"][f] = {"file": f"{i}.bin", "rest": h["rest"], "sha1": h["sha1"]}
    (d / f"{uid}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")  # not Windows' cp1252
    _prune(base)
    return uid


def _newest(d: Path) -> int:
    return max((int(p.stem) for p in d.glob("*.json") if p.stem.isdigit()), default=0)


def _prune(base: Path) -> None:
    """Keep the records of the last UNDO_KEEP albums saved."""
    dirs = sorted(
        (p for p in base.iterdir() if p.is_dir()),
        key=lambda p: max((f.stat().st_mtime for f in p.glob("*.json")), default=0),
    )
    for old in dirs[:-UNDO_KEEP]:
        for f in old.glob("*.json"):
            f.unlink()
        for f in old.glob("*.heads"):
            shutil.rmtree(f, ignore_errors=True)
        try:
            old.rmdir()
        except OSError:
            pass


def last_undo(folder: Path, base: Path) -> dict | None:
    """The newest save of the album that can be undone: {"id", "time", "label", "files"}, or None."""
    d = _undo_dir(folder, base)
    records = sorted(d.glob("*.json")) if d.is_dir() else []
    if not records:
        return None
    r = json.loads(records[-1].read_text(encoding="utf-8"))
    return {"id": records[-1].stem, "time": r["time"], "label": r.get("label", ""), "files": len(r.get("now") or {})}


def undo(folder: Path, base: Path, uid: str = "") -> dict:
    """Undo the album's newest save (or the one named): its tags back as they were, its files back to their names.
    A file gone since, or an old name taken meanwhile, is reported, never overwritten. The record is then removed, so
    the save before it can be undone next. Returns {"restored": [files], "renamed": [[now, old]], "failures": [...]}."""
    folder = Path(folder)
    d = _undo_dir(folder, base)
    records = sorted(d.glob("*.json")) if d.is_dir() else []
    if uid:
        records = [r for r in records if r.stem == uid]
    if not records:
        raise RetagError("there is no save of this album to undo")
    path = records[-1]
    r = json.loads(path.read_text(encoding="utf-8"))
    out = {"restored": [], "renamed": [], "failures": []}
    now = r.get("now") or {}
    heads = r.get("heads") or {}
    hd = path.with_suffix(".heads")
    for src, tags in (r.get("files") or {}).items():
        p = folder / now.get(src, src)
        try:
            if not p.is_file():
                raise FileNotFoundError("gone since the save")
            kept = heads.get(src)
            try:
                data = (hd / kept["file"]).read_bytes() if kept else None
            except OSError:
                data = None
            if data is None or not _put_head_back(p, kept, data):
                WRITERS[p.suffix.lower()](p, tags)
            out["restored"].append(src)
        except Exception as exc:
            out["failures"].append(f"{src}: {type(exc).__name__}: {exc}")
    for old, new in reversed(r.get("renamed") or []):
        a, b = folder / new, folder / old
        if not a.is_file():
            out["failures"].append(f"{new}: gone since the save, not renamed back")
        elif _other_file(b, a):
            out["failures"].append(f"{old}: that name is taken now, {new} keeps its name")
        else:
            os.replace(a, b)
            out["renamed"].append([new, old])
    path.unlink()
    shutil.rmtree(hd, ignore_errors=True)
    return out


def only_empty(old: AlbumMeta, new: AlbumMeta) -> AlbumMeta:
    """`new` with every field `old` already has kept as `old` has it: a match fills in only what is empty. The
    MusicBrainz IDs come in where the album had none."""
    out = meta_from_dict(new.to_dict())
    for f in (
        "albumartist",
        "album",
        "date",
        "originaldate",
        "genre",
        "compilation",
        "label",
        "catalog",
        "comment",
        "mb_release_id",
        "mb_releasegroup_id",
        "mb_albumartist_id",
    ):
        if getattr(old, f):
            setattr(out, f, getattr(old, f))
    out.custom = {**(out.custom or {}), **{k: v for k, v in (old.custom or {}).items() if v}}
    olds = {t.source: t for t in old.tracks}
    for t in out.tracks:
        o = olds.get(t.source)
        if o is None:
            continue
        for f in ("title", "track", "disc", "artist", "composer", "mb_track_id", "mb_recording_id"):
            if getattr(o, f):
                setattr(t, f, getattr(o, f))
    return out


def leave_from_kept(kept: list) -> dict:
    """{file: {tags}} from a review's declined side changes: "files:<TAG>|<file>" in `kept`."""
    out: dict = {}
    for k in kept or []:
        if k.startswith("files:") and "|" in k:
            tag, src = k[len("files:") :].split("|", 1)
            out.setdefault(src, set()).add(tag)
    return out


def keep_fields(old: AlbumMeta, new: AlbumMeta, kept: list) -> AlbumMeta:
    """`new` with the fields the person ticked "keep mine" put back as `old` has them. `kept` holds album fields by
    name ("album") and track fields as "<source>|<field>"."""
    out = meta_from_dict(new.to_dict())
    olds = {t.source: t for t in old.tracks}
    for k in kept or []:
        if k.startswith("files:"):  # a side change declined: left to `write` (leave_from_kept)
            continue
        if k == TRACK_ARTISTS:  # every file keeps the ARTIST it has, whatever the album artist
            for t in out.tracks:
                if t.source in olds and not t.artist:
                    t.artist = _artist(old, olds[t.source])
        elif k.startswith("custom:"):  # a custom tag kept as the album had it
            key = k[len("custom:") :]
            out.custom = {**(out.custom or {}), key: (old.custom or {}).get(key, "")}
        elif "|" in k:
            src, f = k.split("|", 1)
            t = next((x for x in out.tracks if x.source == src), None)
            if t is not None and src in olds and hasattr(t, f):
                setattr(t, f, getattr(olds[src], f))
        elif hasattr(out, k) and not k.startswith("_") and k != "tracks":
            setattr(out, k, getattr(old, k))
    return out


def _other_file(new: Path, old: Path) -> bool:
    """Is the name `new` taken by a file other than `old`? On Windows and macOS a change of letter case only
    ("so what" -> "So What") names the same file, which is not a clash."""
    return new.exists() and not os.path.samefile(new, old)


def plan_renames(folder: Path, meta: AlbumMeta) -> list:
    """[[old, new]]: the files that renaming would rename to '<number> - <title><ext>', in the style the album already
    uses, inside their own subfolder. A name taken by another file is left out (that file is never overwritten)."""
    from .health import track_name

    existing = [t.source for t in meta.tracks]
    multi = len({t.disc for t in meta.tracks}) > 1
    plan, taken = [], set()
    for t in sorted(meta.tracks, key=lambda x: (x.disc, x.track)):
        if not t.title or not t.track:
            continue
        old = Path(folder) / t.source
        new = old.with_name(track_name(existing, t.disc, t.track, t.title, old.suffix, multi))
        if new.name == old.name or new.name.casefold() in taken:
            continue
        if _other_file(new, old):
            continue
        taken.add(new.name.casefold())
        plan.append([t.source, new.relative_to(folder).as_posix()])
    return plan


def rename_files(folder: Path, meta: AlbumMeta) -> list:
    """Carry out plan_renames. Returns [[old, new]] for the files renamed."""
    by_source = {t.source: t for t in meta.tracks}
    done = []
    for old, new in plan_renames(folder, meta):
        if _other_file(Path(folder) / new, Path(folder) / old):  # appeared meanwhile: never overwritten
            continue
        os.replace(Path(folder) / old, Path(folder) / new)
        by_source[old].source = new
        done.append([old, new])
    return done


def meta_from_dict(data: dict) -> AlbumMeta:
    m = AlbumMeta.from_dict(data)
    for t in m.tracks:
        t.track, t.disc = int(t.track or 0), int(t.disc or 1)
    return m
