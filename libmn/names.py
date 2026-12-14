"""Turn an archive item's title and tags into the Artist and Album names a music library uses.

archive.org titles are free-form, so names are derived in this order and always shown for confirmation:
an explicit override, then the FLAC tags, then the item's creator, then the title split at " - ".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Iterable

from .matching import guess_artist_album, normalize

CATALOGUE = re.compile(r"^[A-Za-z]{2,}[-_ ]?\d{2,}[A-Za-z0-9]*$")  # warpcd101, LICD051992, TFCK-87955
BRACKETED = re.compile(r"\s*[(\[]([^)\]]*)[)\]]\s*$")
YEAR_ONLY = re.compile(r"^(?:19|20)\d\d$")


@dataclass
class Names:
    artist: str
    album: str
    source: str  # "override" | "tags" | "title" | "creator"

    @property
    def guessed(self) -> bool:
        return self.source != "override"


def clean_album_title(album: str) -> str:
    """Drop trailing years, catalogue numbers, barcodes and edition/format tags:
    'Geogaddi (warpcd101)' -> 'Geogaddi', 'Kind of Blue (1959) [FLAC]' -> 'Kind of Blue'. A parenthesis that is part
    of the title ('Hot Rats (Live)') is kept."""
    text = album.strip()
    while True:
        m = BRACKETED.search(text)
        if not m or m.start() == 0:
            break
        inner = m.group(1).strip()
        droppable = (
            YEAR_ONLY.match(inner)
            or CATALOGUE.match(inner)
            or re.search(r"\d{6,}", inner)
            or normalize(f"({inner})") == ""
        )
        if not droppable:
            break
        text = text[: m.start()].rstrip()
    text = re.sub(r"^(?:19|20)\d\d\s*[-–—]\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def derive_names(title: str, creator: str = "", tag_artist: str = "", tag_album: str = "") -> Names:
    artist, album = guess_artist_album(title, creator, tag_artist, tag_album)
    if tag_artist and tag_album or creator and tag_album:
        source = "tags"
    elif creator:
        source = "creator"
    else:
        source = "title"
    return Names(artist.strip(), clean_album_title(album), source)


def canonical_artist(artist: str, known: Iterable[str]) -> str:
    """Use the spelling already in the library/inventory ('Boards of Canada', not 'Boards Of Canada')."""
    for existing in known:
        if existing.casefold() == artist.casefold():
            return existing
    return artist


DROPPED = re.compile(r"[\x00-\x1f<>?*]")


MAX_NAME_BYTES = 200  # macOS, Linux and the phone allow 255 bytes a name: room for "1-01 - ", ".flac", ".part"


def folder_component(name: str) -> str:
    """A single safe folder name: no separators, no illegal characters, never '.', '..' or empty. Written the way a
    person would: "AC/DC" -> "AC-DC", "Live: At Donington?" -> "Live - At Donington", quotes as apostrophes; at most 150 characters and 200 bytes as
    UTF-8 (150 Japanese characters are 450 bytes).
    (organize.js's `clean` does the same in the page.)"""
    s = name.replace("/", "-").replace("\\", "-").replace("|", "-").replace(":", " - ").replace('"', "'")
    cleaned = re.sub(r"\s+", " ", DROPPED.sub("", s)).strip().rstrip(".").lstrip(". ").strip()
    cleaned = cleaned[:150]
    if len(cleaned.encode("utf-8")) > MAX_NAME_BYTES:  # cut on a whole character, never mid-letter
        cleaned = cleaned.encode("utf-8")[:MAX_NAME_BYTES].decode("utf-8", "ignore").rstrip(". ")
    return cleaned


def file_component(title: str) -> str:
    """A song's title as part of its file name: as folder_component, but a final dot stays ("Two A.M." ->
    "01 - Two A.M..m4a"): the extension follows it, so it isn't the name's end."""
    dots = len(title) - len(title.rstrip().rstrip("."))
    base = folder_component(title)
    return base + "." * min(dots, 3) if base else base


def parse_override(spec: str) -> tuple:
    """'the-mars-volta-...=The Mars Volta | Frances the Mute' -> (identifier, artist, album)."""
    ident, sep, rest = spec.partition("=")
    artist, bar, album = rest.partition("|")
    if not (sep and bar and ident.strip() and artist.strip() and album.strip()):
        raise ValueError(f"--as expects IDENTIFIER=Artist | Album, got {spec!r}")
    return ident.strip(), artist.strip(), album.strip()
