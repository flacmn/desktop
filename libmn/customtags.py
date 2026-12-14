"""Custom tags (owner, 2026-12-09): categories made in Settings › Custom tags, each a name and the options it can take
("BPM": "Under 90", "90-120", "Over 120"). Edit tags shows each as a box with a dropdown of its options; the album's
choice is written to every song as a tag of the category's name in capitals (a Vorbis comment, an MP3's TXXX frame, an
M4A's "----:com.apple.iTunes:" item: tagging.CUSTOM), and sent to the phone with the album, where they can be filters.

Nothing is measured: a category is only the words chosen for it.
"""

from __future__ import annotations

import re

MAX_CATEGORIES = 20
MAX_OPTIONS = 100
MAX_LEN = 60

# tags flacmn or the players already use for something else: a category can't be named for one of them
RESERVED = {
    "TITLE",
    "ARTIST",
    "ARTISTS",
    "ALBUMARTIST",
    "ALBUM ARTIST",
    "ALBUM",
    "TRACKNUMBER",
    "TRACKTOTAL",
    "TOTALTRACKS",
    "DISCNUMBER",
    "DISCTOTAL",
    "TOTALDISCS",
    "DATE",
    "YEAR",
    "ORIGINALDATE",
    "ORIGINALYEAR",
    "GENRE",
    "LABEL",
    "CATALOGNUMBER",
    "COMPILATION",
    "COMMENT",
    "DESCRIPTION",
    "COMPOSER",
    "RELEASETYPE",
    "RELEASESTATUS",
    "ISRC",
    "BARCODE",
    "ENCODER",
    "ENCODED-BY",
    "LYRICS",
    "UNSYNCEDLYRICS",
    "COVERART",
    "METADATA_BLOCK_PICTURE",
    "IAFLAC_SOURCE",
    "MEDIA",
    "SCRIPT",
    "LANGUAGE",
    "COPYRIGHT",
    "PERFORMER",
    "CONDUCTOR",
    "LYRICIST",
    "ARRANGER",
}
RESERVED_PREFIXES = ("MUSICBRAINZ_", "MUSICBRAINZ ", "REPLAYGAIN_", "R128_", "ACOUSTID", "ITUNES", "FLACMN")


def key_of(name: str) -> str:
    """The tag a category is written as: its name in capitals, letters, digits, spaces, "_" and "-" only ("Bpm range"
    -> "BPM RANGE"). "" when nothing is left."""
    k = re.sub(r"[^A-Z0-9 _-]", "", str(name or "").upper())
    return re.sub(r"\s+", " ", k).strip()


def reserved(key: str) -> bool:
    return key in RESERVED or key.startswith(RESERVED_PREFIXES)


def clean(value) -> list | None:
    """Settings' custom_tags as saved: [{"name", "options": [str]}], each name's tag unique and not reserved, options
    unique (case aside) and non-empty. None when `value` isn't a list of categories at all (the setting is refused)."""
    if not isinstance(value, list):
        return None
    out, keys = [], set()
    for c in value[:MAX_CATEGORIES]:
        if not isinstance(c, dict):
            return None
        name = re.sub(r"\s+", " ", str(c.get("name") or "")).strip()[:MAX_LEN]
        key = key_of(name)
        if not key or key in keys or reserved(key):
            continue
        keys.add(key)
        opts, seen = [], set()
        raw = c.get("options") if isinstance(c.get("options"), list) else []
        for o in raw[:MAX_OPTIONS]:
            o = re.sub(r"\s+", " ", str(o or "")).strip()[:MAX_LEN]
            if o and o.casefold() not in seen:
                seen.add(o.casefold())
                opts.append(o)
        out.append({"name": name, "key": key, "options": opts})
    return out


def problem(name: str, existing: list) -> str:
    """Why a new category can't be called `name`, in words, or ""."""
    key = key_of(name)
    if not key:
        return "Use letters or numbers"
    if reserved(key):
        return f"{key} is a tag flacmn already uses"
    if any(key_of(c.get("name")) == key for c in existing or []):
        return f"There's already a {name}"
    return ""


def keys(categories: list) -> tuple:
    return tuple(c["key"] for c in clean(categories) or [])
