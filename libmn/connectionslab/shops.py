"""Where to get an album you don't own:
the shops MusicBrainz lists for it (its url relationships: "purchase for download", "free streaming", Discogs...),
from the release group and every official release of it, else a search on Bandcamp for its artist and title.
One MusicBrainz request an album (a browse of its official releases, the group's own links with them), on asking,
kept by the client's cache; one retry and a short timeout, so a busy MusicBrainz costs seconds, not 17.
"""

from __future__ import annotations

from urllib.parse import quote_plus, urlparse

from ..musicbrainz import WS

# site by host, in the order they're offered: buy lossless first, then where it streams, then the catalogue
SITES = (
    ("bandcamp.com", "Bandcamp"),
    ("qobuz.com", "Qobuz"),
    ("7digital.com", "7digital"),
    ("hdtracks.com", "HDtracks"),
    ("music.apple.com", "Apple Music"),
    ("itunes.apple.com", "Apple Music"),
    ("tidal.com", "Tidal"),
    ("open.spotify.com", "Spotify"),
    ("deezer.com", "Deezer"),
    ("soundcloud.com", "SoundCloud"),
    ("youtube.com", "YouTube"),
    ("music.youtube.com", "YouTube"),
    ("discogs.com", "Discogs"),
)
ORDER = {name: i for i, (_h, name) in enumerate(SITES)}
RELEASES = 100  # official releases read in the one request (MusicBrainz's most a page)
FAST = {"tries": 2, "timeout": (3, 5)}


def site(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    for h, name in SITES:
        if host == h or host.endswith("." + h):
            return name
    return None


def _urls(entity: dict) -> list:
    return [
        ((r.get("url") or {}).get("resource") or "")
        for r in entity.get("relations") or []
        if r.get("target-type") == "url"
    ]


def search(artist: str, title: str) -> dict:
    q = quote_plus(f"{artist} {title}".strip())
    return {"site": "Bandcamp", "url": f"https://bandcamp.com/search?q={q}&item_type=a", "search": True}


def links(mb, rg: str, artist: str = "", title: str = "") -> dict:
    """{"links": [{"site", "url"}], best first, one per site; "search": a Bandcamp search when there's no Bandcamp
    link}. Without MusicBrainz (offline, busy), the search alone and "problem"."""
    found: dict = {}
    problem = ""
    if mb is not None and rg:
        try:
            data = mb._get(
                f"{WS}/release",
                {
                    "release-group": rg,
                    "status": "official",
                    "limit": RELEASES,
                    "inc": "url-rels+release-groups+release-group-level-rels",
                },
                **FAST,
            )
            releases = data.get("releases") or []
            urls = _urls((releases[0].get("release-group") or {}) if releases else {})
            for r in releases:
                urls += _urls(r)
            for url in urls:
                name = site(url)
                if name and name not in found:
                    found[name] = url
        except Exception:  # MusicBrainz busy or out of reach: the search still works
            problem = "musicbrainz"
    out = [{"site": n, "url": u} for n, u in sorted(found.items(), key=lambda kv: ORDER[kv[0]])]
    return {"links": out, "search": None if "Bandcamp" in found else search(artist, title), "problem": problem}
