"""Moving an album folder aside safely: to the Trash (never deleted), carrying across what isn't audio first.

Used by the duplicate merge (health.apply_merge). Taken from flacmn's album replacement, without the download.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

LOSSY = (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma")
OTHER_LOSSLESS = (".wav", ".aiff", ".aif", ".ape", ".wv", ".alac")
AUDIO = LOSSY + OTHER_LOSSLESS + (".flac",)
IGNORED = {".ds_store", "thumbs.db", "desktop.ini"}
FALLBACK_TRASH = ".libmn-replaced"


def trash_destination(existing: Path, library: Path, trash: Path | None = None) -> Path:
    """Where the old folder goes: the user's Trash (recoverable), else a hidden folder inside the library."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"{existing.name} (replaced by flacmn library {stamp})"
    trash = trash or (Path(os.environ["LIBMN_TRASH"]) if os.environ.get("LIBMN_TRASH") else None)
    for base in [trash] if trash is not None else [Path("~/.Trash").expanduser()]:
        if base.is_dir() and os.access(base, os.W_OK):
            return base / name
    return library / FALLBACK_TRASH / existing.parent.name / name
