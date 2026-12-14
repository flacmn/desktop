"""MusicBrainz for records and tapes: finding the release a transfer is of, and which tracks are on which side.

On MusicBrainz a vinyl or cassette release numbers its tracks by side, one medium per disc (a
double LP is two media, sides A to D). Those letters say which tracks belong to which recorded side. A release whose
tracks are numbered 1, 2, 3... is shared out by length instead: each recorded side takes the tracks whose lengths add
up closest to its own.

The tags are the release's, pressing included (label, catalogue number, release ID), as a ripped CD keeps its own:
a record is one pressing, and MEDIA says which format it was ("12\\" Vinyl", "Cassette").
"""

from __future__ import annotations

import re
from ..musicbrainz import MBError, credit_name, format_summary
from ..tagging import AlbumMeta, TrackMeta

FORMATS = {  # words in a medium's MusicBrainz format, per source
    "vinyl": ("vinyl", '"', "lp", "shellac", "acetate", "flexi"),
    "tape": ("cassette", "reel", "8-track", "dcc", "tape"),
    "minidisc": ("minidisc",),
}
MEDIA_NAME = {"vinyl": "Vinyl", "tape": "Cassette", "minidisc": "MiniDisc", "digital": ""}
SIDE = re.compile(r"^\s*([A-Za-z]{1,2})\s*\d*[a-z]?\s*$")
VIDEO = ("dvd-video", "blu-ray", "dvd", "vhs")
TYPES = ("album", "single", "ep")  # the release group's primary type, as the tags keep it


def release_type(release: dict) -> str:
    t = ((release.get("release-group") or {}).get("primary-type") or "").lower()
    return t if t in TYPES else ""


def fits(fmt: str, source: str) -> bool:
    words = FORMATS.get(source, ())
    return bool(words) and any(w in (fmt or "").lower() for w in words)


def _summary(r: dict, source: str) -> dict:
    label_info = (r.get("label-info") or [{}])[0] or {}
    formats = format_summary(r)
    return {
        "release_id": r.get("id", ""),
        "title": r.get("title", ""),
        "artist": credit_name(r.get("artist-credit") or []),
        "date": r.get("date", ""),
        "country": r.get("country", ""),
        "barcode": r.get("barcode") or "",
        "label": (label_info.get("label") or {}).get("name", ""),
        "catalog": label_info.get("catalog-number") or "",
        "formats": formats,
        "tracks": sum(m.get("track-count") or 0 for m in r.get("media", [])),
        "fits": any(fits(m.get("format") or "", source) for m in r.get("media", [])),
        "status": r.get("status", ""),
        "type": release_type(r),
    }


def search(client, source: str, artist: str = "", album: str = "", code: str = "", limit: int = 25) -> dict:
    """Releases for this artist and album (or barcode or catalogue number), those in the source's format first."""
    out = {"matches": [], "error": ""}
    try:
        if code.strip():
            digits = re.sub(r"\D", "", code)
            q = (
                f"barcode:{digits}"
                if len(digits) >= 8 and digits == code.strip().replace(" ", "")
                else 'catno:"' + code.strip().replace('"', "") + '"'
            )
            found = client.search_release_query(q, limit)
        else:
            found = client.search_releases(artist, album, limit)
    except MBError as exc:
        out["error"] = str(exc)
        return out
    matches = [_summary(r, source) for r in found]
    matches.sort(key=lambda m: (not m["fits"], (m["status"] or "Official") != "Official", m["date"] or "9999"))
    out["matches"] = matches
    return out


def side_of(number: str) -> str:
    m = SIDE.match(number or "")
    return m.group(1).upper() if m else ""


def plan(release: dict, source: str) -> dict:
    """The tags a release gives, and its tracks by side: {"meta": AlbumMeta dict, "sides": [{"name", "tracks":
    [source keys]}] (empty when the release doesn't say), "media": the format for MEDIA, "release": summary}."""
    media = [m for m in release.get("media", []) if (m.get("format") or "").lower() not in VIDEO]
    chosen = [m for m in media if fits(m.get("format") or "", source)] or media
    label_info = (release.get("label-info") or [{}])[0] or {}
    credits = release.get("artist-credit") or []
    group = release.get("release-group") or {}
    meta = AlbumMeta(
        albumartist=credit_name(credits),
        album=release.get("title", ""),
        date=group.get("first-release-date") or release.get("date", ""),
        label=(label_info.get("label") or {}).get("name", ""),
        catalog=label_info.get("catalog-number") or "",
        mb_release_id=release.get("id", ""),
        mb_releasegroup_id=group.get("id", ""),
        mb_albumartist_id=(credits[0].get("artist") or {}).get("id", "") if credits else "",
        releasetype=release_type(release),
    )
    meta.sources = {
        f: "musicbrainz" for f in ("albumartist", "album", "date", "label", "catalog", "tracks", "releasetype")
    }
    sides: dict = {}
    lettered = True
    n = 0
    for m in chosen:
        disc = int(m.get("position") or 1)
        for i, t in enumerate(m.get("tracks", []), 1):
            n += 1
            rec = t.get("recording") or {}
            ms = t.get("length") or rec.get("length")
            artist = credit_name(t.get("artist-credit") or rec.get("artist-credit") or [])
            key = f"t{n:02d}"
            meta.tracks.append(
                TrackMeta(
                    key,
                    t.get("title") or rec.get("title") or f"Track {n}",
                    int(t.get("position") or i),
                    disc,
                    "" if not artist or artist == meta.albumartist else artist,
                    round(ms / 1000, 2) if ms else None,
                    t.get("id", ""),
                    rec.get("id", ""),
                )
            )
            side = side_of(t.get("number") or "")
            lettered = lettered and bool(side)
            sides.setdefault(side, []).append(key)
    formats = sorted({m.get("format") or "" for m in chosen} - {""})
    return {
        "meta": meta.to_dict(),
        "sides": [{"name": k, "tracks": v} for k, v in sides.items()] if lettered else [],
        "media": formats[0] if len(formats) == 1 else (" + ".join(formats) or MEDIA_NAME.get(source, "")),
        "release": _summary(release, source),
    }


def share_by_length(lengths: list, side_seconds: list) -> list:
    """Tracks (by their lengths, in order) shared out to sides in order: each side takes the run of tracks whose
    lengths add up closest to its own music. Returns a list of track counts, one per side; the last side takes the
    rest."""
    counts, i = [], 0
    for k, target in enumerate(side_seconds):
        if k == len(side_seconds) - 1:
            counts.append(len(lengths) - i)
            break
        best, total, take = None, 0.0, 0
        for j in range(i, len(lengths)):
            total += lengths[j] or 0
            if best is None or abs(total - target) < best:
                best, take = abs(total - target), j - i + 1
        counts.append(take)
        i += take
    return counts


def blank(sides: list) -> dict:
    """Tags to type in: one track per segment, numbered on through the sides."""
    meta = AlbumMeta()
    n = 0
    for side in sides:
        for _ in range(side["segments"]):
            n += 1
            meta.tracks.append(TrackMeta(f"t{n:02d}", f"Track {n}", n))
    return meta.to_dict()
