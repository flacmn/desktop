"""One song of Scan audio (service.App.audio_scan), run on a worker: a thread of the app, or a process of its own (a
worker process imports only this, audio and integrity, not the app). Kept apart from service.py for that reason.

Scan audio answers: is any file damaged (integrity.test_file, confirmed before it says so)? With the quality check on
it also asks whether the album is what its files say (audio.analyze, read by decide.py).
Clipping is measured on the excerpts audio.analyze decodes anyway, no decode of its own.
"""

from __future__ import annotations

from pathlib import Path


def scan_song(path, quality: bool = True) -> dict:
    """{"measured": bool, "damage": (status, detail) or None, "measure": {...}, "clipping": {...}}: the song's measure (audio.analyze,
    kept per file in the cache; lossless files only, as the verdict reads only those) and, for a FLAC, the damage
    check's answer (integrity.test_file); a damaged FLAC also says where and how much (integrity.measure). With
    `quality` off the song's audio is not analysed, only tested for damage."""
    from .. import integrity, library_index, tagging
    from . import audio

    p = Path(path)
    out: dict = {"measured": False, "damage": None}
    try:
        lossless = tagging.read_track(p).get("format") in library_index.LOSSLESS
    except Exception:  # noqa: BLE001 - as service._lossless
        lossless = False
    if lossless and quality:
        try:
            a = audio.analyze(p)
            out["measured"] = True
            out["clipping"] = a.get("clipping")  # measured on the same excerpts (audio.clipping)
        except Exception:  # noqa: BLE001 - said as "Couldn't tell" on the report
            pass
    if p.suffix.lower() == ".flac":
        try:
            out["damage"] = tuple(integrity.test_file(p))
        except Exception as exc:  # noqa: BLE001 - left for the damage pass to test again
            out["damage"] = None
            out["error"] = str(exc) or type(exc).__name__
        if out["damage"] and out["damage"][0] == integrity.DAMAGED:
            try:
                out["measure"] = integrity.measure(p)
            except Exception:  # noqa: BLE001 - the measure is extra
                out["measure"] = {}
    return out
