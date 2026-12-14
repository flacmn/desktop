"""How long the long jobs may take, said before they start.

Each job is reckoned from the music folder's size: its bytes (the jobs that decode every song are bound by how fast
the drive reads) or its songs and albums (the ones that read tags, or ask MusicBrainz or the CUETools database, one
request at a time). The rates are deliberately on the slow side, for a USB drive: the window says "about", and once a
job runs, the time left comes from its own progress instead (activity.js). Every estimate is also given for the
50 GB example library the warning names, so the two can be compared.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from .paths import is_hidden

AUDIO = {
    ".flac",
    ".mp3",
    ".m4a",
    ".mp4",
    ".aac",
    ".ogg",
    ".oga",
    ".opus",
    ".wav",
    ".aif",
    ".aiff",
    ".ape",
    ".wv",
    ".dsf",
    ".dff",
}
EXAMPLE_BYTES = 50 * 1000**3  # the warning's example: "about 25 minutes for a 50 GB library"
SONG_BYTES = 20 * 1000**2  # a song, when the library has none to go by (FLAC 16/44.1 averages about this)
SONGS_PER_ALBUM = 12

DECODE_BYTES_PER_S = EXAMPLE_BYTES / (25 * 60)  # decoding every song: the damage check's 25 min for 50 GB
LOUDNESS_BYTES_PER_S = DECODE_BYTES_PER_S / 1.2  # decoding, and measuring loudness as it goes
SCAN_BYTES_PER_S = DECODE_BYTES_PER_S  # Scan audio: each song's measure (three excerpts) and its damage
# check (flac -t, the whole file), several songs at once: bound by
# the drive, as the damage check, 25 min for 50 GB. Measured
# on an M2 (internal SSD): 51 CD songs in 10.8 s, about
# 8 min for 2,000 songs; a USB drive reads slower than that
TAGS_S_PER_SONG = 0.05  # reading an album's tags and facts (Health check's first look)
NAMES_S_PER_SONG = 0.01  # reading tags alone (Name songs, Tidy tags, Organize files)
MUSICBRAINZ_S_PER_ALBUM = 1.1  # MusicBrainz answers one request a second
CUETOOLS_S_PER_ALBUM = 1.5  # one CUETools database lookup an album, over the Internet
COVERS_S_PER_ALBUM = 20  # Find covers: MusicBrainz's searches (1 a second) and the Cover
# Art Archive's images for one album
MINIMUM_S = 5

_cache: dict = {}  # root -> (when, size)


def library_size(root: Path, max_age: float = 120.0) -> dict:
    """{"bytes", "audio_bytes", "flac_bytes", "songs", "albums"} of the music folder (albums: folders holding songs),
    kept two minutes. Hidden files (macOS's "._" copies, .DS_Store) don't count."""
    key = str(root)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < max_age:
        return hit[1]
    out = {"bytes": 0, "audio_bytes": 0, "flac_bytes": 0, "songs": 0, "albums": 0}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        songs = 0
        for name in files:
            if is_hidden(Path(name)):
                continue
            try:
                size = os.stat(os.path.join(folder, name)).st_size
            except OSError:
                continue
            out["bytes"] += size
            ext = os.path.splitext(name)[1].lower()
            if ext in AUDIO:
                songs += 1
                out["audio_bytes"] += size
                if ext == ".flac":
                    out["flac_bytes"] += size
        out["songs"] += songs
        out["albums"] += 1 if songs else 0
    _cache[key] = (time.monotonic(), out)
    return out


def seconds(kind: str, size: dict, musicbrainz: bool = False) -> int | None:
    """About how long `kind` (a jobs.LIBRARY_KINDS name) takes on a library of `size`; None for one not reckoned."""
    songs, albums = size.get("songs", 0), size.get("albums", 0)
    s = {
        "integrity": size.get("flac_bytes", 0) / DECODE_BYTES_PER_S,
        "loudness": size.get("audio_bytes", 0) / LOUDNESS_BYTES_PER_S,
        "scan": size.get("scan_bytes", size.get("audio_bytes", 0)) / SCAN_BYTES_PER_S,
        "scan-all": size.get("audio_bytes", 0) / SCAN_BYTES_PER_S,
        "health": songs * TAGS_S_PER_SONG + (albums * MUSICBRAINZ_S_PER_ALBUM if musicbrainz else 0),
        "health-mb": songs * TAGS_S_PER_SONG + albums * MUSICBRAINZ_S_PER_ALBUM,  # with the MusicBrainz search
        "rename": songs * NAMES_S_PER_SONG,
        "tidy": songs * NAMES_S_PER_SONG,
        "organize": songs * NAMES_S_PER_SONG,
        "cdcheck": albums * CUETOOLS_S_PER_ALBUM,
        "covers": albums * COVERS_S_PER_ALBUM,
    }.get(kind)
    return None if s is None else max(MINIMUM_S, int(round(s)))


def example(_size: dict | None = None) -> dict:
    """The 50 GB example library the warning names: the same everywhere, all FLAC at CD quality (2,500 songs of
    about 20 MB, some 200 albums), so its times read the same whatever library this one is."""
    songs = EXAMPLE_BYTES // SONG_BYTES
    return {
        "bytes": EXAMPLE_BYTES,
        "audio_bytes": EXAMPLE_BYTES,
        "flac_bytes": EXAMPLE_BYTES,
        "songs": songs,
        "albums": max(1, songs // SONGS_PER_ALBUM),
    }


def estimates(root: Path | None, musicbrainz: bool = False, scan: dict | None = None) -> dict:
    """What /api/estimates answers: the library's size and, for each long job, its seconds here and in the example.
    `scan` ({"bytes", "albums", "of"}: the audio Scan audio would read, the albums that is, of how many) times "scan" by
    the albums a rescan doesn't skip; "scan-all" is every album (Scan audio again › Everything)."""
    size = library_size(root) if root and Path(root).is_dir() else None
    if size is not None and scan is not None:
        size = {**size, "scan_bytes": scan.get("bytes", 0)}
    ex = example()
    kinds = (
        "health",
        "health-mb",
        "integrity",
        "scan",
        "scan-all",
        "rename",
        "tidy",
        "loudness",
        "cdcheck",
        "organize",
    )
    return {
        "library": size,
        "example": ex,
        "scan": scan,
        "per_album": {"covers": COVERS_S_PER_ALBUM},  # for a job on chosen albums (Find covers for all)
        "jobs": {
            k: {
                "seconds": seconds(k, size, musicbrainz) if size else None,
                "example_seconds": seconds(k, ex, musicbrainz),
            }
            for k in kinds
        },
    }
