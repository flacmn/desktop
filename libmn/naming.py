"""How albums' folders and songs' files are named: a choice of a few layouts in Settings › Naming, not a template language. The default is the layout flacmn has always written, unchanged:

    folder  "album-year"  Artist/Album (Year)      (default)
            "year-album"  Artist/Year - Album
            "album"       Artist/Album
    song    "nn-title"    01 - Title.flac          (default; "2-03 - Title" on an album of two discs in one folder)
            "nn"          01 Title.flac
            "artist"      Artist - 01 - Title.flac

and `mark`: a release tagged RELEASETYPE single or EP gets " [Single]" or " [EP]" after its name, as Digital in and
CD rips always do (tagging.FOLDER_MARK), so a single never shares a folder with its album. Off by default for Organize
files and Merge; filing (Add music, CD, Digital in) marks them whatever it says, as before.

Every layout is <Artist>/<Album>, so library_index.in_layout takes them all. The choice is the app's (`use`, from the
GUI's settings); anything that names a folder or a file asks `current`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

FOLDERS = {"album-year": "Artist/Album (Year)", "year-album": "Artist/Year - Album", "album": "Artist/Album"}
SONGS = {"nn-title": "01 - Title", "nn": "01 Title", "artist": "Artist - 01 - Title"}
FOLDER_MARK = {"single": "[Single]", "ep": "[EP]"}
# a year at the end of an album's name, "(1999)" or "[1999]", or at its start, "1999 - "
YEAR_AT_END = re.compile(r"\s*[(\[]((?:19|20)\d\d)[)\]]\s*$")
YEAR_AT_START = re.compile(r"^((?:19|20)\d\d)\s+-\s+(?=\S)")
MARK_AT_END = re.compile(r"\s*\[(?:single|ep)\]\s*$", re.I)


@dataclass(frozen=True)
class Naming:
    folder: str = "album-year"
    song: str = "nn-title"
    mark: bool = False


_current = Naming()


def current() -> Naming:
    return _current


def use(folder: str = "album-year", song: str = "nn-title", mark: bool = False) -> Naming:
    """Make this the app's naming (an unknown layout is the default)."""
    global _current
    _current = Naming(folder if folder in FOLDERS else "album-year", song if song in SONGS else "nn-title", bool(mark))
    return _current


def release_mark(releasetype: str) -> str:
    """ "[Single]" or "[EP]" for a release of that type ("album; single" counts as its first word), else ""."""
    first = re.split(r"[;,/ ]+", (releasetype or "").strip().lower(), maxsplit=1)[0]
    return FOLDER_MARK.get(first, "")


def place_year(album: str, year: str, folder: str = "") -> str:
    """The album's name with its year where the layout puts it ("" year: the name as it is)."""
    folder = folder or _current.folder
    if not year or folder == "album":
        return album
    return f"{year} - {album}" if folder == "year-album" else f"{album} ({year})"


def has_year(album: str, folder: str = "") -> bool:
    """The name already carries a year where the layout would put one ("(1999)" at its end; "1999 - " at its start too
    for Year - Album)."""
    folder = folder or _current.folder
    return bool(YEAR_AT_END.search(album) or (folder == "year-album" and YEAR_AT_START.match(album)))


def with_mark(name: str, releasetype: str) -> str:
    mark = release_mark(releasetype)
    return f"{name} {mark}" if mark and not name.endswith(mark) else name


def bare(name: str) -> str:
    """An album folder's name without its year (either end) and its [Single]/[EP] mark."""
    name = MARK_AT_END.sub("", name)
    return YEAR_AT_START.sub("", YEAR_AT_END.sub("", name)).strip() or name


def folder_mark(name: str) -> str:
    m = re.search(r"\[(single|ep)\]\s*$", name, re.I)
    return FOLDER_MARK[m.group(1).lower()] if m else ""


def song_name(number: str, title: str, artist: str = "", song: str = "") -> str:
    """A song's file name without its extension: `number` ("01", "2-03"), `title` and `artist` already made safe as a
    file name's parts."""
    song = song or _current.song
    if song == "nn":
        return f"{number} {title}"
    if song == "artist" and artist:
        return f"{artist} - {number} - {title}"
    return f"{number} - {title}"
