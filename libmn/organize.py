"""Organize files (Health check › Organize files): sort the songs that aren't in the library's layout into it.

The layout is <Artist>/<Album> (library_index.in_layout): the Albums tab lists only albums there. Everything else in the
music folder (songs straight in it, an artist's folder with songs loose in it, a "Downloads" folder, an album a level
too deep) is a *source*. `pool` lists the library as it is (artists and their albums) and every source with its songs'
tags, and suggests where each song goes: by its ALBUMARTIST/ARTIST and ALBUM tags, else by the folder's name
("Artist - Album", or <Artist>/.../<Album>), into the album already there when there is one (matching.cluster_key),
else a new <Artist>/<Album (Year)> folder.

The user places songs (or takes the suggestions) on a mockup of the library, then `plan` says every move, and `apply`
does them, only with the plan's token, so nothing moves that wasn't seen. Nothing is overwritten, nothing is deleted
but the Finder's and Windows' own junk (.DS_Store, ._ files, Thumbs.db, desktop.ini) in a folder emptied by the moves.
Every move is written to a journal in the data folder first, and `undo` puts each file back.

A move is a rename inside the music folder: instant, and the file is the same file (its tags are not touched).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter
from pathlib import Path, PurePosixPath
from collections.abc import Callable

from . import matching, naming, paths
from .events import CancelCheck, check
from .library_index import (
    AUDIO,
    NOT_ARTISTS,
    YEAR_SUFFIX,
    _audio_files,
    album_files,
    album_folders,
    in_layout,
    skip_dir,
)
from .names import clean_album_title, file_component, folder_component
from .tagging import DISC_DIR, READ_EXTS, read_track

TAGGED = READ_EXTS
JUNK = {".ds_store", "thumbs.db", "desktop.ini"}


class OrganizeError(ValueError):
    pass


def is_junk(name: str) -> bool:
    return name.startswith(".") or name.lower() in JUNK


# ---- what there is ---------------------------------------------------------------------------------------------------


def _song(root: Path, folder: Path, p: Path) -> dict:
    t = read_track(p) if p.suffix.lower() in TAGGED else {"format": p.suffix.lstrip(".").upper()}
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    date = str(t.get("date") or "")
    return {
        "path": p.relative_to(root).as_posix(),
        "name": p.relative_to(folder).as_posix(),
        "size": size,
        "title": t.get("title") or "",
        "artist": t.get("albumartist") or t.get("artist") or "",
        "albumartist": t.get("albumartist") or "",
        "album": t.get("album") or "",
        "year": date[:4] if re.match(r"\d{4}", date) else "",
        "track": t.get("track") or 0,
        "disc": t.get("disc") or 0,
        "format": t.get("format", ""),
        "releasetype": t.get("releasetype") or "",
        "bits": t.get("bits") or 0,
        "rate": t.get("rate") or 0,
        "kbps": t.get("kbps") or 0,
        "error": t.get("error", ""),
        "compilation": bool(t.get("compilation")),
    }


def _any_audio(folder: Path) -> bool:
    for _dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not skip_dir(d)]
        if any(Path(n).suffix.lower() in AUDIO and not n.startswith(".") for n in filenames):
            return True
    return False


def layout(root: Path) -> list:
    """The library as it is: [{"name": artist folder, "albums": [album folder names]}], sorted. An artist's folder
    holds album folders (songs in them or their disc folders). A folder of songs ("Artist - Album"), one of disc
    folders, or one whose songs are deeper ("Electronic/IDM/...") is a source to sort, not an artist; a folder with no
    songs anywhere in it ("Empty Folder", one of only WMA or a booklet), or one named like "Compilations" or
    "Downloads", or one whose every album is named "Other Artist - Album" ("Ape Rip/Teodor Blum - Ironwork"), is no
    artist either."""
    out = []
    try:
        artists = sorted(
            (
                d
                for d in root.iterdir()
                if d.is_dir()
                and not d.is_symlink()
                and not is_junk(d.name)
                and not skip_dir(d.name)
                and d.name.casefold() not in GENERIC | PLACEHOLDERS
            ),
            key=lambda d: d.name.casefold(),
        )
    except OSError:
        return []
    for d in artists:
        try:
            subs = [
                a
                for a in d.iterdir()
                if a.is_dir()
                and not a.is_symlink()
                and not is_junk(a.name)
                and not skip_dir(a.name)
                and not DISC_DIR.search(a.name)
            ]
        except OSError:
            subs = []
        albums = sorted((a.name for a in subs if album_files(a)), key=str.casefold)
        if not albums:  # nothing in it, or songs but not in album folders (something to sort)
            continue
        if all(" - " in n and matching.normalize(n.split(" - ", 1)[0]) != matching.normalize(d.name) for n in albums):
            continue  # "Ape Rip/Teodor Blum - Ironwork": every album in it is named for someone else

        out.append({"name": d.name, "albums": albums})
    return out


def pool(root: Path, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None) -> dict:
    """{"artists": layout(root), "sources": [{"folder", "songs": [song], "suggest": [placement]}], "unreadable"}. A
    placement: {"artist", "album", "year", "folder" (where it goes), "new" (a folder to make), "why", "paths"}."""
    root = Path(root)
    unreadable: list = []
    folders = [
        (f, files)
        for f, files in album_folders(root, cancel=cancel, unreadable=unreadable)
        if not in_layout(f.relative_to(root).as_posix())
    ]
    artists = layout(root)
    sources = []
    for i, (folder, files) in enumerate(folders, 1):
        check(cancel)
        if progress is not None:
            progress(
                {"stage": "organize", "index": i, "total": len(folders), "folder": folder.relative_to(root).as_posix()}
            )
        songs = [_song(root, folder, p) for p in files]
        rel = folder.relative_to(root).as_posix()
        sources.append({"folder": rel, "songs": songs, "suggest": suggest(rel, songs, artists), "doubles": []})
    keep_apart(root, sources)
    already_there(root, sources)
    # an artist's own folder with an album too deep in it ("Stevie Wonder/Songs/Extra/CD 1"): still that artist's,
    # as the songs' tags say (where "Electronic/IDM/Aphex Twin/..." isn't)
    names = {a["name"] for a in artists}
    for src in sources:
        top = PurePosixPath(src["folder"]).parts[0] if src["folder"] != "." else ""
        if (
            top
            and top not in names
            and len(PurePosixPath(src["folder"]).parts) > 1
            and any(matching.normalize(g["artist"]) == matching.normalize(top) for g in src["suggest"])
        ):
            artists.append({"name": top, "albums": []})
            names.add(top)
    artists.sort(key=lambda a: a["name"].casefold())
    return {
        "root": str(root),
        "artists": artists,
        "sources": sources,
        "unreadable": unreadable,
        "cannot": cannot_sort(root, cancel),
    }


# files that look like music but can't be sorted, and what to do about each (they'd otherwise just be missing)
CANNOT = {
    ".zip": "a zip: open it, then Look again",
    ".rar": "an archive: open it, then Look again",
    ".7z": "an archive: open it, then Look again",
    ".part": "still downloading, or the download stopped",
    ".crdownload": "still downloading, or the download stopped",
    ".download": "still downloading",
    ".wma": "WMA: not playable here",
    ".m4p": "protected by iTunes DRM: can't be played",
    ".dsf": "DSD: not played here",
    ".dff": "DSD: not played here",
    ".mid": "MIDI, not a recording",
    ".midi": "MIDI, not a recording",
}


def cannot_sort(root: Path, cancel: CancelCheck | None = None) -> list:
    """[{"path", "reason"}]: archives, unfinished downloads and formats the app doesn't play, anywhere in the music
    folder."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        check(cancel)
        dirnames[:] = sorted(d for d in dirnames if not skip_dir(d))
        for n in sorted(filenames):
            reason = CANNOT.get(Path(n).suffix.lower())
            if reason and not n.startswith("."):
                out.append({"path": (Path(dirpath) / n).relative_to(root).as_posix(), "reason": reason})
    out += [{"path": d, "reason": "empty folder"} for d in empty_folders(root, cancel)]
    return out[:200]


LEFTOVERS = {"thumbs.db", "desktop.ini", "ehthumbs.db"}  # Windows' own: a folder with only these is empty


def empty_folders(root: Path, cancel: CancelCheck | None = None) -> list:
    """Folders in the music folder holding nothing (or only hidden files and Windows' Thumbs.db / desktop.ini),
    the highest of each empty branch, as paths from the music folder."""
    full: set = set()  # folders with something in them, at any depth
    seen: list = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        check(cancel)
        here = Path(dirpath)
        if any(skip_dir(part) for part in here.relative_to(root).parts):
            full.add(here)
            continue
        if any(not n.startswith(".") and n.lower() not in LEFTOVERS for n in filenames) or any(
            here / d in full for d in dirnames
        ):
            full.add(here)
        elif here != root:
            seen.append(here)
    empty = set(seen)
    return sorted(p.relative_to(root).as_posix() for p in empty if p.parent not in empty)


LOSSLESS_FORMATS = {"FLAC", "ALAC", "WAV", "AIFF", "AIF", "WV", "APE"}


def _titles(songs: list) -> set:
    from .tagging import title_from_name

    return {matching.normalize(s["title"] or title_from_name(PurePosixPath(s["name"]).stem)) for s in songs} - {""}


def _rank(songs: list) -> tuple:
    """The better copy of an album: lossless first, then more bits, a higher rate, a higher bitrate."""
    best = lambda k: max((s[k] for s in songs), default=0)
    return (any(s["format"] in LOSSLESS_FORMATS for s in songs), best("bits"), best("rate"), best("kbps"))


def keep_apart(root: Path, sources: list) -> None:
    """Two copies of one album (a FLAC download and an MP3 one) aren't suggested into the same folder: the better
    copy is, the other is left where it is with a note in its "doubles". An album already in the library with the
    same songs isn't suggested again either."""
    from .tagging import title_from_name

    # by album, not by the folder suggested: "Silver Thread" (from a folder name) and "Silver Thread (2017)" (from tags)
    # are one album
    by_album: dict = {}
    for s in sources:
        for g in s["suggest"]:
            songs = [x for x in s["songs"] if x["path"] in set(g["paths"])]
            key = (matching.normalize(g["artist"]), matching.cluster_key(g["artist"], g["album"]))
            by_album.setdefault(key, []).append((s, g, songs))
    for groups in by_album.values():
        groups.sort(key=lambda x: _rank(x[2]), reverse=True)
        folder = groups[0][1]["folder"]
        have: set = set()
        for there in {root / g["folder"] for _s, g, _x in groups}:
            if there.is_dir():
                have |= {matching.normalize(title_from_name(p.stem)) for p in album_files(there)} - {""}
        kept: list = []
        for s, g, songs in groups:
            titles = _titles(songs)
            disc = _disc_of(s["folder"])
            same = next(
                (
                    k
                    for k in kept
                    if len(titles & k[1]) * 2 >= min(len(titles), len(k[1])) > 0
                    and not (disc and k[2] and disc != k[2])
                ),
                None,
            )  # CD1 and CD2 are discs, not copies
            if same is None and have and len(titles & have) * 2 >= min(len(titles), len(have)) > 0:
                same = (folder, have)
            if same is None:
                kept.append((s["folder"], titles, disc))
                g["folder"], g["new"] = folder, groups[0][1]["new"]  # every disc and part goes to one folder
                continue
            s["suggest"].remove(g)
            s["doubles"].append({"folder": folder, "of": same[0]})


def _disc_of(folder: str) -> int:
    """The disc a source folder's name says ("Lowlands CD2" -> 2), 0 when none."""
    m = DISC_DIR.search(PurePosixPath(folder).name) if folder != "." else None
    return int(m.group(1)) if m else 0


def already_there(root: Path, sources: list) -> None:
    """A song whose suggested album already has a file of that name (the same song, as an earlier move left it) isn't
    suggested: the move could only fail. It's marked "already" (that album's folder) instead."""
    for s in sources:
        for g in list(s["suggest"]):
            there = root / g["folder"]
            if not there.is_dir():
                continue
            names = {p.name.casefold() for p in there.rglob("*") if p.is_file()}
            dup = [p for p in g["paths"] if PurePosixPath(p).name.casefold() in names]
            if not dup:
                continue
            g["paths"] = [p for p in g["paths"] if p not in dup]
            for x in s["songs"]:
                if x["path"] in dup:
                    x["already"] = g["folder"]
            if not g["paths"]:
                s["suggest"].remove(g)


# ---- where things go -------------------------------------------------------------------------------------------------


def album_name(album: str, year: str = "", releasetype: str = "") -> str:
    """The album's folder name in the chosen layout (naming.py): "Album (Year)" by default, "Year - Album" or
    "Album"; the name alone when the year isn't known. A single or EP gets " [Single]"/" [EP]" when Settings says."""
    album = clean_album_title(album) or album.strip()
    name = album if naming.has_year(album) else naming.place_year(album, year)
    if naming.current().mark:
        name = naming.with_mark(name, releasetype)
    return folder_component(name)


def target(artists: list, artist: str, album: str, year: str = "", releasetype: str = "") -> tuple:
    """(folder, new): where an album by `artist` goes: the album already in the library when there is one (the same
    name, ignoring case, years and edition words), else a new <Artist>/<Album (Year)> folder (the chosen layout), in
    the artist's folder already there when there is one. With singles and EPs marked, a single only goes into a
    folder marked [Single] and an album never does."""
    artist_dir = folder_component(artist)
    if not artist_dir or not folder_component(album):
        raise OrganizeError("an album needs an artist and a name")
    a = next((x for x in artists if x["name"].casefold() == artist_dir.casefold()), None) or next(
        (x for x in artists if matching.normalize(x["name"]) == matching.normalize(artist)), None
    )
    if a is not None:
        artist_dir = a["name"]
        key = matching.cluster_key(artist, album)
        if naming.current().mark:
            want = naming.release_mark(releasetype)
            same = lambda n: matching.cluster_key(artist, naming.bare(n)) == key and naming.folder_mark(n) == want
        else:
            same = lambda n: matching.cluster_key(artist, YEAR_SUFFIX.sub("", n)) == key
        hit = next((n for n in a["albums"] if same(n)), None)
        if hit:
            return f"{artist_dir}/{hit}", False
    return f"{artist_dir}/{album_name(album, year, releasetype)}", True


VARIOUS = "Various Artists"

# names that say nothing about an artist or album: placeholders players write, and the folders music collects in
PLACEHOLDERS = {
    "unknown artist",
    "unknown album",
    "unknown",
    "untitled",
    "various",
    "no artist",
    "no album",
    "artist",
    "album",
    "track",
}
GENERIC = {
    "downloads",
    "download",
    "music",
    "my music",
    "media",
    "media.localized",
    "itunes",
    "itunes media",
    "compilations",
    "albums",
    "new folder",
    "untitled folder",
    "desktop",
    "mp3",
    "flac",
    "lossless",
    "rips",
    "unsorted",
    "misc",
    "other",
    "stuff",
    "incoming",
    "torrents",
    "documents",
} | NOT_ARTISTS


def _says(name: str) -> str:
    """The name, or "" when it's a placeholder ("Unknown Album") or a folder music collects in ("Downloads")."""
    n = (name or "").strip()
    return "" if n.casefold() in PLACEHOLDERS | GENERIC else n


# a bracketed note of the files' format at the end of a folder's name: "[FLAC]", "[MP3 V0]", "[24-96 HD]", "(MP3)"
FORMAT_WORDS = re.compile(
    r"\s*[(\[][^)\]]*\b(?:flac|mp3|aac|alac|m4a|ogg|opus|wav|aiff|ape|wv|wavpack|dsd\d*|v0|v2|"
    r"320k?|256k?|192k?|128k?|kbps|cbr|vbr|hd|hi-?res|lossless|\d{2}[-/ ]\d{2,3}|\d{2}[- ]?bit)\b"
    r"[^)\]]*[)\]]\s*$",
    re.I,
)


def strip_format_words(name: str) -> str:
    """A folder's name without format notes and the year at its end: "Silver Thread (2017) [FLAC]" -> "Silver Thread"."""
    prev = None
    while prev != name:
        prev, name = name, YEAR_SUFFIX.sub("", FORMAT_WORDS.sub("", name)).strip()
    return name or prev


def _from_folder(rel: str, songs: list) -> tuple:
    """(artist, album) from a source folder's name, ("", "") when it says nothing: "Artist - Album", or <Album> with
    the artist from the songs' tags, else from the folder it's in (<Artist>/<Album>, a disc word like "CD1" taken
    off). Placeholders ("Unknown Artist") and folders like "Downloads" say nothing."""
    parts = PurePosixPath(rel).parts if rel != "." else ()
    if not parts:
        return "", ""
    name = strip_format_words(parts[-1])
    if " - " in name:
        artist, album = name.split(" - ", 1)
        album = DISC_DIR.sub("", album).strip(" -_") or album  # "Artist - Album CD1": the album, its disc kept
        artist, album = _says(artist.strip()), _says(album.strip())
        return (artist, album) if artist and album else ("", "")
    album = _says(DISC_DIR.sub("", name).strip(" -_") or name)
    if not album:
        return "", ""
    tag_artists = Counter(_says(s["artist"]) for s in songs if _says(s["artist"])).most_common(1)
    if tag_artists:
        return tag_artists[0][0], album
    artist = _says(parts[-2]) if len(parts) >= 2 else ""
    return (artist, album) if artist else ("", "")


def suggest(rel: str, songs: list, artists: list) -> list:
    """Where a source's songs go, as placements (see `pool`). Songs whose tags name their album go with it; the rest
    by the folder's name; songs neither says anything about (or that can't be read) are left for the user."""
    groups: dict = {}
    fallback = _from_folder(rel, songs)
    folder_year = (
        next(
            (
                m.group(1)
                for part in [PurePosixPath(rel).name]
                for m in [re.search(r"[(\[]((?:19|20)\d\d)[)\]]", part)]
                if m
            ),
            "",
        )
        if rel != "."
        else ""
    )
    # a compilation with no album artist: one album by Various Artists, not one album per track artist, by the phone's
    # rule: no artist on more than half its songs, a guest counted as the main artist; and an album mostly one artist's
    # goes under that artist
    by_album: dict = {}
    for s in songs:
        if not s["error"] and _says(s["album"]) and not _says(s.get("albumartist", "")) and _says(s["artist"]):
            by_album.setdefault(matching.normalize(s["album"]), []).append(s)
    lead = {}
    for a, ss in by_album.items():
        who = [s["artist"] for s in ss]
        lead[a] = (
            VARIOUS
            if matching.is_compilation(who, any(s.get("compilation") for s in ss))
            else matching.lead_artist(who)
        )
    for s in songs:
        if s["error"]:
            continue
        artist, album = _says(s["artist"]), _says(s["album"])
        if album and artist and not _says(s.get("albumartist", "")) and lead.get(matching.normalize(album)):
            artist = lead[matching.normalize(album)]
        if artist and album:
            key, why = (artist, album), "tags"
        elif all(fallback):
            key, why = (artist or fallback[0], album or fallback[1]), "folder name"
        else:
            continue
        g = groups.setdefault(
            (matching.normalize(key[0]), matching.cluster_key(*key)),
            {"artist": key[0], "album": key[1], "why": why, "paths": [], "years": [], "types": []},
        )
        g["paths"].append(s["path"])
        g["years"].append(s["year"] or (folder_year if why == "folder name" else ""))
        g["types"].append(s.get("releasetype") or "")
    out = []
    for g in groups.values():
        year = Counter(y for y in g.pop("years") if y).most_common(1)
        g["year"] = year[0][0] if year else ""
        kind = Counter(t for t in g.pop("types") if t).most_common(1)
        g["releasetype"] = kind[0][0] if kind else ""
        try:
            g["folder"], g["new"] = target(artists, g["artist"], g["album"], g["year"], g["releasetype"])
        except OrganizeError:
            continue
        out.append(g)
    return out


# ---- the plan --------------------------------------------------------------------------------------------------------


def _inside(root: Path, rel: str) -> Path:
    p = PurePosixPath(str(rel).replace("\\", "/"))
    if p.is_absolute() or not p.parts or ".." in p.parts or any(part.startswith(".") for part in p.parts):
        raise OrganizeError(f"{rel!r} is not in the music folder")
    return root / p


def _clean_folder(folder: str) -> str:
    parts = [folder_component(x) for x in PurePosixPath(str(folder).replace("\\", "/")).parts]
    if len(parts) != 2 or not all(parts) or ".." in parts:
        raise OrganizeError(f"{folder!r} is not an <Artist>/<Album> folder")
    return "/".join(parts)


def plan(root: Path, assignments: list, rename: bool = False) -> dict:
    """Every move the assignments make: [{"paths": [song paths], "folder": "<Artist>/<Album>"}] (or "artist", "album",
    "year" for a folder worked out by `target`). Returns {"moves": [{"from", "to", "with"}], "albums": [{"folder",
    "new", "songs"}], "problems": [{"path", "reason"}], "left": [folders that keep other files], "token"}.
    A song keeps its file name, or with `rename` is named from its tags ("01 - Title.flac", `song_file_name`) when they
    give its number and title; songs from two or more disc folders keep those folders (CD1/, CD2/). When every song of
    a folder goes to one album, its cover, logs and other files go with them ("with": true)."""
    root = Path(root)
    artists = layout(root)
    moves, problems, albums, taken = [], [], {}, set()
    resolved: list = []
    for a in assignments:
        try:
            folder = (
                _clean_folder(a["folder"])
                if a.get("folder")
                else target(
                    artists,
                    str(a.get("artist") or ""),
                    str(a.get("album") or ""),
                    str(a.get("year") or ""),
                    str(a.get("releasetype") or ""),
                )[0]
            )
        except OrganizeError as exc:
            problems += [{"path": p, "reason": str(exc)} for p in a.get("paths") or []]
            continue
        files = []
        for rel in a.get("paths") or []:
            try:
                p = _inside(root, rel)
            except OrganizeError as exc:
                problems.append({"path": str(rel), "reason": str(exc)})
                continue
            if not p.is_file() or p.is_symlink():
                problems.append({"path": rel, "reason": "not a file in the music folder any more"})
                continue
            files.append(p)
        resolved.append((folder, files))
    # the songs going to one album, from every assignment: from two or more disc folders ("CD1/", or "Lowlands CD1"
    # and "Lowlands CD2" side by side), they keep a disc folder each
    parents_of: dict = {}
    for folder, files in resolved:
        parents_of.setdefault(folder, set()).update(p.parent for p in files)
    for folder, files in resolved:
        parents = parents_of[folder]
        keep_discs = len(parents) > 1 and all(DISC_DIR.search(d.name) and d != root for d in parents)
        dest, before = root / folder, len(moves)
        names = _tag_names(files, keep_discs) if rename else {}
        for p in files:
            name = names.get(p, p.name)
            to = dest / disc_folder(p.parent.name) / name if keep_discs else dest / name
            if to == p:
                continue
            key = to.as_posix().casefold()
            if key in taken or to.exists():
                problems.append(
                    {"path": p.relative_to(root).as_posix(), "reason": f"{folder} already has a file named {to.name}"}
                )
                continue
            taken.add(key)
            moves.append({"from": p.relative_to(root).as_posix(), "to": to.relative_to(root).as_posix(), "with": False})
        info = albums.setdefault(folder, {"folder": folder, "new": not dest.is_dir(), "songs": 0})
        info["songs"] += len(moves) - before

    # a folder all of whose songs go to one album: its other files (cover, booklet, logs) go too. A song in a disc
    # folder (CD1/) belongs to the folder above it, whose cover is the album's.
    def album_dir(d: Path) -> Path:
        return (
            d.parent if d != root and DISC_DIR.search(d.name) and d.parent != root and not _audio_files(d.parent) else d
        )

    going: dict = {}
    for m in moves:
        going.setdefault(album_dir((root / m["from"]).parent), set()).add("/".join(m["to"].split("/")[:2]))
    moving = {m["from"] for m in moves}
    left = []
    for folder, dests in going.items():
        if folder == root:
            continue
        songs = [p.relative_to(root).as_posix() for p in album_files(folder, root)]
        # its own files, those in its disc folders (a cover in CD1/), which keep their disc folder when the songs do,
        # and those in folders with no songs in them (Scans/booklet.pdf), which go as they are
        own = lambda p: p.parent == folder or (p.parent.parent == folder and DISC_DIR.search(p.parent.name))  # noqa: B023 - called inside the iteration
        rest = [p for p in _rest(folder) if own(p) or not _any_audio(folder / p.relative_to(folder).parts[0])]
        whole = len(dests) == 1 and all(s in moving for s in songs)
        if whole:
            dest = root / next(iter(dests))
            discs_kept = {m["to"].split("/")[2] for m in moves if not m["with"] and m["to"].count("/") >= 3}
            for p in rest:
                if not own(p):
                    to = dest / p.relative_to(folder)
                elif p.parent != folder and disc_folder(p.parent.name) in discs_kept:
                    to = dest / disc_folder(p.parent.name) / p.name
                else:
                    to = dest / p.name
                if to.exists() or to.as_posix().casefold() in taken:
                    continue
                taken.add(to.as_posix().casefold())
                moves.append(
                    {"from": p.relative_to(root).as_posix(), "to": to.relative_to(root).as_posix(), "with": True}
                )
        carried = {m["from"] for m in moves}
        if any(s not in moving for s in songs) or any(
            p.relative_to(root).as_posix() not in carried for p in _rest(folder)
        ):
            left.append(folder.relative_to(root).as_posix())
    out = {
        "moves": moves,
        "albums": sorted(albums.values(), key=lambda x: x["folder"].casefold()),
        "problems": problems,
        "left": sorted(left),
    }
    out["token"] = _token(root, moves)
    return out


def disc_folder(name: str) -> str:
    """The disc folder a song keeps in its album: "CD1" or "Disc 2" as it is; "Lowlands CD1" (a whole album folder
    named for its disc) as "CD1"."""
    m = DISC_DIR.search(name)
    if not m or not DISC_DIR.sub("", name).strip(" -_()[]"):
        return name
    return f"CD{int(m.group(1))}"


def _rest(folder: Path) -> list:
    """The files in a folder (and the folders below it) that aren't audio or junk."""
    out = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not is_junk(d)]
        out += [Path(dirpath) / n for n in filenames if not is_junk(n) and Path(n).suffix.lower() not in AUDIO]
    return out


def _token(root: Path, moves: list) -> str:
    h = hashlib.sha1()
    for m in moves:
        try:
            st = (root / m["from"]).stat()
            h.update(f"{m['from']}\0{m['to']}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogateescape"))
        except OSError:
            h.update(f"{m['from']}\0gone\n".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


# ---- moving, and putting back ----------------------------------------------------------------------------------------


def journal_dir() -> Path:
    return paths.data_dir() / "organize"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _empty_of_all_but_junk(folder: Path) -> bool:
    return all(is_junk(n) for _dirpath, _dirs, filenames in os.walk(folder) for n in filenames)


def _clear(folder: Path) -> None:
    """Delete a folder holding nothing but junk (.DS_Store, ._ files, empty folders)."""
    for dirpath, dirnames, filenames in os.walk(folder, topdown=False):
        for n in filenames:
            os.remove(os.path.join(dirpath, n))
        for d in dirnames:
            os.rmdir(os.path.join(dirpath, d))
    os.rmdir(folder)


def apply(root: Path, assignments: list, token: str, *, journal: Path | None = None, rename: bool = False) -> dict:
    """Do the moves `plan` showed (refused if anything changed since: the token differs). Returns {"journal", "moved":
    [[from, to]], "removed": [folders emptied and taken away], "problems"}."""
    root = Path(root)
    p = plan(root, assignments, rename=rename)
    if not p["moves"]:
        raise OrganizeError("nothing to move")
    if p["token"] != token:
        raise OrganizeError("the music folder changed since the preview: preview again")
    return _carry_out(root, p["moves"], p["problems"], token, journal=journal, tidy=True)


def _same_file(a: Path, b: Path) -> bool:
    """`b` is `a` under another spelling (a rename that changes only capitals, on a disk that ignores them)."""
    try:
        return a.samefile(b)
    except OSError:
        return False


def _carry_out(
    root: Path,
    moves: list,
    problems: list,
    token: str,
    *,
    journal: Path | None = None,
    tidy: bool = True,
    kind: str = "organize",
) -> dict:
    """Make the moves, each written to a journal first so `undo` can put them back. With `tidy`, the folders the moves
    emptied (but for the Finder's junk) are taken away."""
    journal = journal or journal_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{token[:8]}.json"
    record = {
        "root": str(root),
        "at": time.time(),
        "kind": kind,
        "moves": [[m["from"], m["to"]] for m in moves],
        "made": [],
        "removed": [],
        "done": False,
    }
    _write(journal, record)  # before the first move: a crash leaves a journal to undo from
    moved, problems = [], list(problems)
    for m in moves:
        src, dst = root / m["from"], root / m["to"]
        try:
            for d in reversed([dst.parent, *dst.parent.parents]):
                if d.is_relative_to(root) and d != root and not d.exists():
                    d.mkdir()
                    record["made"].append(d.relative_to(root).as_posix())
            if dst.exists() and not _same_file(src, dst):
                raise FileExistsError(dst.name)
            os.rename(src, dst)
            moved.append([m["from"], m["to"]])
        except OSError as exc:
            problems.append({"path": m["from"], "reason": f"not moved ({exc.strerror or type(exc).__name__})".lower()})
    # folders the moves emptied (and their parents, up to the music folder) go, with only junk left in them
    sources = sorted({(root / f).parent for f, _ in moved}, key=lambda d: len(d.parts), reverse=True) if tidy else []
    for folder in sources:
        for d in [folder, *folder.parents]:
            if d == root or not d.is_relative_to(root) or not d.is_dir():
                break
            try:
                if not _empty_of_all_but_junk(d):
                    break
                _clear(d)
                record["removed"].append(d.relative_to(root).as_posix())
            except OSError:
                break
    record["moves"], record["done"] = moved, True
    _write(journal, record)
    return {"journal": journal.name, "moved": moved, "removed": record["removed"], "problems": problems}


# ---- naming the songs from their tags ("01 - Title.flac") --------------------------------------------------------------

COVER_NAMES = {"folder", "front", "albumart", "albumartlarge", "albumartsmall", "cover front", "front cover"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}


def song_file_name(track: int, disc: int, title: str, ext: str, multi_disc: bool, artist: str = "") -> str:
    """A song's file name in the chosen layout (naming.py): "01 - Title.flac" by default, "01 Title.flac" or
    "Artist - 01 - Title.flac"; "2-03 - Title.flac" on an album of more than one disc whose songs share a folder (in
    disc folders, CD2/03 - Title.flac)."""
    number = f"{disc or 1}-{track:02d}" if multi_disc else f"{track:02d}"
    return naming.song_name(number, file_component(title) or "Track", file_component(artist)) + ext.lower()


def _tag_names(files: list, in_disc_folders: bool) -> dict:
    """{path: its name from its tags} for the songs whose tags give a track number and a title."""
    tags = {}
    for p in files:
        if p.suffix.lower() in TAGGED:
            t = read_track(p)
            if not t.get("error") and t.get("title") and int(t.get("track") or 0) > 0:
                tags[p] = t
    multi = not in_disc_folders and len({int(t.get("disc") or 1) for t in tags.values()}) > 1
    return {
        p: song_file_name(
            int(t["track"]),
            int(t.get("disc") or 1),
            t["title"],
            p.suffix,
            multi,
            t.get("artist") or t.get("albumartist") or "",
        )
        for p, t in tags.items()
    }


def rename_plan(
    root: Path,
    folders: list | None = None,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> dict:
    """The renames that name every song of the albums in the layout (or of `folders`, "Artist/Album") from its tags,
    and an album's one cover image "cover.jpg" (a "folder.jpg" or "front.png" when there's no cover.* yet). Songs
    whose tags give no track number or title keep their names. Answers as `plan`: {"moves", "albums": [{"folder",
    "songs", "kept"}], "problems", "token"}."""
    root = Path(root)
    if folders is None:
        folders = [f"{a['name']}/{n}" for a in layout(root) for n in a["albums"]]
    moves, problems, albums, looked = [], [], [], []
    stopped = False
    for i, rel in enumerate(folders, 1):
        if cancel is not None and cancel():
            stopped = True  # cancelled: the albums looked at so far make the plan (`looked`, applied as such)
            break
        looked.append(rel)
        if progress is not None:
            progress({"stage": "rename", "index": i, "total": len(folders), "folder": rel})
        try:
            folder = _inside(root, rel)
        except OrganizeError as exc:
            problems.append({"path": rel, "reason": str(exc)})
            continue
        files = album_files(folder)
        if not files:
            continue
        in_discs = any(p.parent != folder for p in files)
        names = _tag_names(files, in_discs)
        taken = {p.name.casefold() for p in files}
        before = len(moves)
        for p in files:
            name = names.get(p)
            if not name or name == p.name:
                continue
            to = p.with_name(name)
            if name.casefold() != p.name.casefold() and (name.casefold() in taken or to.exists()):
                problems.append(
                    {"path": p.relative_to(root).as_posix(), "reason": f"another file is already named {name}"}
                )
                continue
            taken.add(name.casefold())
            moves.append({"from": p.relative_to(root).as_posix(), "to": to.relative_to(root).as_posix(), "with": False})
        try:
            images = [
                p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS and not is_junk(p.name)
            ]
        except OSError:
            images = []
        if not any(p.stem.casefold() == "cover" for p in images):
            named = [p for p in images if p.stem.casefold() in COVER_NAMES]
            if len(named) == 1:
                p = named[0]
                ext = ".jpg" if p.suffix.lower() == ".jpeg" else p.suffix.lower()
                moves.append(
                    {
                        "from": p.relative_to(root).as_posix(),
                        "to": p.with_name("cover" + ext).relative_to(root).as_posix(),
                        "with": True,
                    }
                )
        songs = sum(1 for m in moves[before:] if not m["with"])
        if len(moves) > before:
            albums.append({"folder": rel, "songs": songs, "kept": len(files) - len(names)})
    out = {"moves": moves, "albums": albums, "problems": problems, "token": _token(root, moves)}
    if stopped:
        out.update(stopped=True, folders=looked, total=len(folders))
    return out


def apply_renames(root: Path, folders: list | None, token: str) -> dict:
    """Do the renames `rename_plan` showed, refused if anything changed since. Answers as `apply`, and Undo last
    organize puts the names back."""
    root = Path(root)
    p = rename_plan(root, folders)
    if not p["moves"]:
        raise OrganizeError("nothing to rename")
    if p["token"] != token:
        raise OrganizeError("the music folder changed since the preview: look again")
    return _carry_out(root, p["moves"], p["problems"], token, tidy=False, kind="rename")


def history() -> list:
    """The organizes done, newest first: [{"journal", "at", "moves", "undone"}]."""
    out = []
    for p in sorted(journal_dir().glob("*.json"), reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append(
            {
                "journal": p.name,
                "at": data.get("at", 0),
                "moves": len(data.get("moves", [])),
                "root": data.get("root", ""),
                "undone": bool(data.get("undone")),
                "kind": data.get("kind", "organize"),
            }
        )
    return out


def undo(root: Path, name: str) -> dict:
    """Put every file an organize moved back where it was, remake the folders it took away, and take away the
    folders it made (when nothing else is in them). A merge's journal (health.apply_merge) is undone the same way:
    its files come back from the Trash too (their paths there are absolute), and its songs get their album tags back.
    Returns {"moved": [[from, to]], "problems"}."""
    root = Path(root)
    if "/" in name or "\\" in name or not name.endswith(".json"):
        raise OrganizeError(f"no organize {name!r}")
    path = journal_dir() / name
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise OrganizeError(f"no organize {name!r}") from None
    if record.get("undone"):
        raise OrganizeError("that organize was undone already")
    if Path(record.get("root", "")) != root:
        raise OrganizeError(f"that organize was in {record.get('root')}, not this music folder")
    moved, problems = [], []
    for src, dst in reversed(record.get("moves", [])):
        a, b = root / src, root / dst
        if not b.is_file():
            problems.append({"path": dst, "reason": "not there any more"})
            continue
        if a.exists() and not _same_file(a, b):
            problems.append({"path": src, "reason": "something else is there now"})
            continue
        try:
            a.parent.mkdir(parents=True, exist_ok=True)
            os.rename(b, a)
            moved.append([dst, src])
        except OSError as exc:
            problems.append({"path": dst, "reason": f"not moved back ({exc.strerror or type(exc).__name__})".lower()})
    # a merge (health.apply_merge) changed the album tags of the songs it moved in: they get their own back
    back = {b: a for b, a in moved}
    for dst, artist, album in record.get("retagged", []):
        if dst in back:
            try:
                from .health import _retag_album

                _retag_album(root / back[dst], artist, album)
            except Exception:
                problems.append({"path": back[dst], "reason": "moved back, but its album tags weren't put back"})
    for rel in sorted(record.get("made", []), key=lambda r: r.count("/"), reverse=True):
        d = root / rel
        try:
            if d.is_dir() and _empty_of_all_but_junk(d):
                _clear(d)
        except OSError:
            pass
    record["undone"] = True
    _write(path, record)
    return {"moved": moved, "problems": problems}


def renamed(moved: list) -> dict:
    """{old song path: new} for the songs (audio files) among moves, to carry playlists and plays along."""
    return {a: b for a, b in moved if PurePosixPath(a).suffix.lower() in AUDIO}
