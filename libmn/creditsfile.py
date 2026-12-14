"""An album's credits, kept beside it in its folder: `.flacmn-credits.json`, written once the album is matched to MusicBrainz (the Connections build looks up
every credit on it) and read by the album page's Credits button.

Hidden, so it isn't one of the album's own files: Send Music, the Deck and Copy to a folder never send it, and nothing
of Connections goes to the phone. Kept
apart from `.flacmn.json`, which is the phone's. Organize files treats it as junk like .DS_Store: a moved album leaves
it behind and the next build writes it again.

    {"version": 1, "rg": "<release group MBID>", "release": "<release MBID>", "source": "MusicBrainz",
     "saved": "2025-01-31", "credits": [{"role": "producer", "people": [{"name": "Mike Dean", "mbid": "..."}]}, ...]}

Roles: artist, producer, writer, musician, engineer, label (matrix.ROLE_OF), in that order; names A to Z.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from collections.abc import Iterable

NAME = ".flacmn-credits.json"
VERSION = 1
ORDER = ("artist", "producer", "writer", "musician", "engineer", "label")


def shape(credits: Iterable) -> list:
    """[(mbid, name, role)] -> [{"role", "people": [{"name", "mbid"}]}] in ORDER, names A to Z, each person once a role."""
    by: dict = {}
    for mbid, name, role in credits:
        if name and role:
            by.setdefault(role, {})[mbid or name] = {"name": name, "mbid": mbid or ""}
    order = list(ORDER) + sorted(set(by) - set(ORDER))
    return [{"role": r, "people": sorted(by[r].values(), key=lambda p: p["name"].casefold())} for r in order if r in by]


def write(folder, rg: str, release: str, credits: Iterable, source: str = "MusicBrainz") -> Path | None:
    """Writes the file when it says something new (a write that changes nothing leaves it, and its date, alone).
    Returns its path, or None when the folder is gone or can't be written."""
    folder = Path(folder)
    if not folder.is_dir():
        return None
    body = {"version": VERSION, "rg": rg or "", "release": release or "", "source": source, "credits": shape(credits)}
    path = folder / NAME
    old = read(folder)
    if old and {k: old.get(k) for k in body} == body:
        return path
    body["saved"] = time.strftime("%Y-%m-%d")
    tmp = folder / (NAME + ".part")
    try:
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        return None
    return path


def read(folder) -> dict | None:
    """The file's contents, or None when there's none (or it isn't one this reads)."""
    try:
        data = json.loads((Path(folder) / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == VERSION else None
