"""The listening matrix: your library as a graph of albums and everyone credited on them, built here and sent to the
phone as one small file.

Albums are linked through the people and labels they share: the artist, producers, engineers, session musicians,
writers and the label. Each album you own that carries MusicBrainz IDs is looked up with all its credits. Everyone
credited on two or more of your albums brings in a few of their other albums, which you don't own (the phone shows
them faintly), ranked by how many people play them on ListenBrainz. Big labels bring in none: they're on half of
everything, so they say little about taste.

The phone adds everything personal (your plays, what you play together, the ranking by taste), so this file holds no
listening history. It's columnar JSON, gzipped: each kind of thing is a set of parallel lists, and credits refer to
albums and people by their position, so no name or ID is repeated. About 0.5 MB for a 2,000-album library.
"""

from __future__ import annotations

import gzip
import json
import math
import os
import time
from collections import defaultdict
from pathlib import Path
from collections.abc import Callable

from . import creditsfile, paths
from .events import CancelCheck, check
from .listenbrainz import LBError
from .musicbrainz import MBError, credit_name

VERSION = 1
ROLES = ["artist", "producer", "musician", "engineer", "writer", "label"]
KINDS = ["artist", "label"]
LINKS = ["member", "same person", "collaboration"]
PER_PERSON = 8  # albums you don't own kept per contributor (the phone shows 3, by its Hits <-> Deep cuts)
LOOKUPS = 3  # of those, how many a producer, engineer, musician or writer may cost in release lookups
LABEL_MAX = 1000  # a label with more releases than this brings in nothing
SHARED = 2  # credited on this many of your albums before their other albums come in
SUGGEST = 2  # albums you don't own brought in per album of yours by the credit embeddings
SUGGEST_TRIES = 4  # of the nearest not on the map yet, how many may be looked up to find those
SUGGEST_MIN = 0.5  # the least cosine a suggestion may have

# MusicBrainz relationship types -> our roles. Anything else (artwork, liner notes, copyright, booking) isn't taste.
ROLE_OF = {
    "producer": "producer",
    "remixer": "producer",
    "mix-DJ": "producer",
    "instrument": "musician",
    "vocal": "musician",
    "performer": "musician",
    "performing orchestra": "musician",
    "conductor": "musician",
    "chorus master": "musician",
    "concertmaster": "musician",
    "engineer": "engineer",
    "audio": "engineer",
    "mastering": "engineer",
    "sound": "engineer",
    "mix": "engineer",
    "recording": "engineer",
    "programming": "engineer",
    "balance": "engineer",
    "editor": "engineer",
    "composer": "writer",
    "lyricist": "writer",
    "writer": "writer",
    "librettist": "writer",
    "arranger": "writer",
    "instrument arranger": "writer",
    "vocal arranger": "writer",
    "orchestrator": "writer",
}
LINK_OF = {"member of band": "member", "is person": "same person", "collaboration": "collaboration"}
VARIOUS = {"89ad4ac3-39f7-470e-963a-56509c546377"}  # Various Artists; the other placeholders are named "[...]"


def popularity(users: int) -> int:
    """A listener count as 0..255: 16 per doubling, so 255 is about 63,000 listeners."""
    return min(255, round(16 * math.log2(1 + max(0, users))))


def _real(entity: dict) -> bool:
    """A real artist or label: not Various Artists, [unknown], [no label] or another placeholder."""
    return bool(entity.get("id")) and entity["id"] not in VARIOUS and not (entity.get("name") or "").startswith("[")


def release_credits(release: dict) -> list:
    """[(mbid, name, kind, role)] for everyone credited on a release, each once per role: its artists, the people
    linked to it, its songs and their works, guests on its songs, and its labels."""
    out: dict = {}

    def add(entity: dict, kind: str, role: str) -> None:
        if role and _real(entity):
            out.setdefault((entity["id"], role), (entity["id"], entity.get("name") or "", kind, role))

    def related(relations: list) -> None:
        for rel in relations or []:
            if rel.get("target-type") == "artist":
                add(rel.get("artist") or {}, "artist", ROLE_OF.get(rel.get("type", ""), ""))

    main = {(c.get("artist") or {}).get("id") for c in release.get("artist-credit") or []}
    for c in release.get("artist-credit") or []:
        add(c.get("artist") or {}, "artist", "artist")
    related(release.get("relations"))
    for medium in release.get("media") or []:
        for track in medium.get("tracks") or []:
            for c in track.get("artist-credit") or []:
                if (c.get("artist") or {}).get("id") not in main:
                    add(c.get("artist") or {}, "artist", "musician")
            recording = track.get("recording") or {}
            related(recording.get("relations"))
            for rel in recording.get("relations") or []:
                if rel.get("target-type") == "work":
                    related((rel.get("work") or {}).get("relations"))
    for info in release.get("label-info") or []:
        add(info.get("label") or {}, "label", "label")
    return list(out.values())


def _year(date: str) -> int:
    return int(date[:4]) if date[:4].isdigit() else 0


class Builder:
    """Collects albums, people and credits, then writes them out columnar (to_dict)."""

    def __init__(self):
        self.albums: list = []  # {"rg", "release", "title", "artist", "year", "own", "users"}
        self.by_rg: dict = {}  # release group -> index in albums
        self.people: dict = {}  # mbid -> {"name", "kind", "n"}
        self.credits: set = set()  # (album index, person mbid, role)
        self.links: set = set()  # (person mbid, person mbid, link)

    def album(self, rg: str, **fields) -> int:
        if rg in self.by_rg:
            return self.by_rg[rg]
        self.by_rg[rg] = len(self.albums)
        self.albums.append(
            {"rg": rg, "release": "", "title": "", "artist": "", "year": 0, "own": 0, "users": 0, **fields}
        )
        return self.by_rg[rg]

    def person(self, mbid: str, name: str, kind: str) -> None:
        p = self.people.setdefault(mbid, {"name": name, "kind": kind, "n": 0})
        p["name"] = p["name"] or name

    def credit(self, album: int, mbid: str, name: str, kind: str, role: str) -> None:
        self.person(mbid, name, kind)
        self.credits.add((album, mbid, role))

    def to_dict(self, stats: dict) -> dict:
        used = {m for _, m, _ in self.credits}
        order = sorted(used, key=lambda m: (self.people[m]["name"].casefold(), m))
        index = {m: i for i, m in enumerate(order)}
        credits = sorted((a, index[m], ROLES.index(r)) for a, m, r in self.credits)
        links = sorted((index[a], index[b], LINKS.index(k)) for a, b, k in self.links if a in index and b in index)
        col = lambda rows, key: [r[key] for r in rows]
        return {
            "v": VERSION,
            "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "roles": ROLES,
            "kinds": KINDS,
            "link_kinds": LINKS,
            "stats": stats,
            "albums": {
                "rg": col(self.albums, "rg"),
                "release": col(self.albums, "release"),
                "title": col(self.albums, "title"),
                "artist": col(self.albums, "artist"),
                "year": col(self.albums, "year"),
                "own": col(self.albums, "own"),
                "pop": [popularity(a["users"]) for a in self.albums],
            },
            "people": {
                "mbid": order,
                "name": [self.people[m]["name"] for m in order],
                "kind": [KINDS.index(self.people[m]["kind"]) for m in order],
                "n": [self.people[m]["n"] for m in order],
            },
            "credits": {
                "album": [c[0] for c in credits],
                "person": [c[1] for c in credits],
                "role": [c[2] for c in credits],
            },
            "links": {"from": [l[0] for l in links], "to": [l[1] for l in links], "kind": [l[2] for l in links]},
        }


def build(
    index,
    mb,
    lb,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
    per_person: int = PER_PERSON,
    lookups: int = LOOKUPS,
    label_max: int = LABEL_MAX,
    emb=None,
    suggest: int = SUGGEST,
) -> dict:
    """The matrix for a library_index.LibraryIndex, as the dict that write() saves. `mb` is a musicbrainz.MBClient
    and `lb` a listenbrainz.LBClient; both cache, so a second build only asks about what's new. With `emb` (the
    credit embeddings, credits.Embeddings), each of your albums also brings in its nearest albums in the whole
    catalogue that aren't on the map yet, by other artists (_suggest)."""
    say = progress or (lambda _e: None)
    b = Builder()
    stats = {"owned": 0, "unlinked": 0, "failed": 0, "skipped_labels": 0}

    # 1. your albums, with everyone credited on them
    tagged = [a for a in index.albums if a.mb_release_id or a.mb_releasegroup_id]
    stats["unlinked"] = len(index.albums) - len(tagged)
    owned_titles = set()
    for i, entry in enumerate(tagged, 1):
        check(cancel)
        say({"stage": "matrix", "step": "albums", "index": i, "total": len(tagged), "folder": entry.folder})
        try:
            release_id = entry.mb_release_id or _first_release(mb, entry.mb_releasegroup_id)
            release = mb.release_credits(release_id) if release_id else None
        except MBError:
            release = None
        if not release:
            stats["failed"] += 1
            continue
        group = release.get("release-group") or {}
        rg = group.get("id") or entry.mb_releasegroup_id
        if not rg:
            stats["failed"] += 1
            continue
        a = b.album(rg)
        b.albums[a].update(
            release=release.get("id", ""),
            own=1,
            title=group.get("title") or release.get("title") or entry.album,
            artist=credit_name(release.get("artist-credit") or []) or entry.artist,
            year=_year(group.get("first-release-date") or release.get("date") or entry.year or ""),
        )
        owned_titles.add((b.albums[a]["artist"].casefold(), b.albums[a]["title"].casefold()))
        found = release_credits(release)
        for mbid, name, kind, role in found:
            b.credit(a, mbid, name, kind, role)
        _keep_credits(index, entry, rg, release.get("id", ""), found)
    owned = {a for a, row in enumerate(b.albums) if row["own"]}
    stats["owned"] = len(owned)

    on: dict = defaultdict(set)  # person -> the albums of yours they're on
    roles: dict = defaultdict(set)  # person -> their roles on those
    for a, m, r in b.credits:
        on[m].add(a)
        roles[m].add(r)
    shared = sorted((m for m, albums in on.items() if len(albums) >= SHARED), key=lambda m: (-len(on[m]), m))
    artists = sorted({m for m in on if "artist" in roles[m]} | {m for m in shared if b.people[m]["kind"] == "artist"})

    # 2. who your artists and shared contributors are linked to, and what else they're credited on
    credited_on: dict = {}  # person -> {title: [(release id, role)]}
    for i, m in enumerate(artists, 1):
        check(cancel)
        say({"stage": "matrix", "step": "people", "index": i, "total": len(artists), "name": b.people[m]["name"]})
        try:
            data = mb.artist_links(m)
        except MBError:
            continue
        titles: dict = defaultdict(list)
        for rel in data.get("relations") or []:
            kind = rel.get("target-type")
            if kind == "artist" and rel.get("type") in LINK_OF and _real(rel.get("artist") or {}):
                other = rel["artist"]["id"]
                pair = (m, other) if rel.get("direction") != "backward" else (other, m)
                b.links.add((*pair, LINK_OF[rel["type"]]))
            elif kind == "release" and ROLE_OF.get(rel.get("type", "")):
                release = rel.get("release") or {}
                if release.get("id"):
                    titles[(release.get("title") or "").casefold()].append((release["id"], ROLE_OF[rel["type"]]))
        credited_on[m] = titles
        if titles and "artist" not in roles[m]:
            b.people[m]["n"] = len(titles)

    # 3. a few other albums by everyone on two or more of yours
    for i, m in enumerate(shared, 1):
        check(cancel)
        person = b.people[m]
        say({"stage": "matrix", "step": "expanding", "index": i, "total": len(shared), "name": person["name"]})
        try:
            if "artist" in roles[m]:
                _by_artist(b, lb, m, per_person)
            elif person["kind"] == "label":
                _by_label(b, mb, lb, m, per_person, label_max, stats)
            else:
                _by_credits(b, mb, lb, m, credited_on.get(m, {}), per_person, lookups, owned_titles)
        except (MBError, LBError):
            stats["failed"] += 1

    # 4. the nearest albums in the whole catalogue by the credit embeddings, beyond the people you share
    stats["suggested"] = _suggest(b, mb, emb, owned, suggest, say, cancel) if emb is not None and suggest else 0

    # 5. how many people play your own albums
    check(cancel)
    say({"stage": "matrix", "step": "popularity", "index": 1, "total": 1})
    try:
        counts = lb.release_group_popularity([b.albums[a]["rg"] for a in sorted(owned)])
    except LBError:
        counts = {}
    for a in owned:
        b.albums[a]["users"] = counts.get(b.albums[a]["rg"], (0, 0))[1]
    stats["faint"] = len(b.albums) - len(owned)
    stats["people"] = len({m for _, m, _ in b.credits})
    stats["credits"] = len(b.credits)
    return b.to_dict(stats)


def _suggest(b: Builder, mb, emb, owned: set, per_album: int, say, cancel) -> int:
    """For each of your albums, up to `per_album` of its nearest albums in the whole credit-embeddings file that aren't
    on the map yet and aren't by its own artists, each brought in with all its credits, so the map can say who links
    them. Each try costs a release group lookup, and one kept costs a release lookup too (both cached)."""
    from . import credits

    mine = sorted(owned)
    found = credits.scan([b.albums[a]["rg"] for a in mine], emb)
    artists: dict = defaultdict(set)
    for a, m, r in b.credits:
        if r == "artist":
            artists[a].add(m)
    added = 0
    for i, a in enumerate(mine, 1):
        check(cancel)
        say({"stage": "matrix", "step": "nearest", "index": i, "total": len(mine), "name": b.albums[a]["title"]})
        kept = tries = 0
        for rg, score in found.get(b.albums[a]["rg"], []):
            if kept >= per_album or tries >= SUGGEST_TRIES or score < SUGGEST_MIN:
                break
            if rg in b.by_rg:
                continue
            tries += 1
            try:
                group = mb.release_group(rg)
                by = {(c.get("artist") or {}).get("id") for c in group.get("artist-credit") or []}
                if by & artists[a] or not any(_real(c.get("artist") or {}) for c in group.get("artist-credit") or []):
                    continue
                releases = group.get("releases") or []
                official = [r for r in releases if (r.get("status") or "").lower() == "official"] or releases
                release = mb.release_credits(official[0]["id"]) if official else None
            except MBError:
                continue
            if not release:
                continue
            n = _add_faint(
                b,
                rg,
                group.get("title") or release.get("title") or "",
                credit_name(group.get("artist-credit") or []),
                _year(group.get("first-release-date") or ""),
                0,
            )
            b.albums[n]["release"] = release.get("id", "")
            for mbid, name, kind, role in release_credits(release):
                b.credit(n, mbid, name, kind, role)
            kept += 1
            added += 1
    return added


def _keep_credits(index, entry, rg: str, release: str, found: list) -> None:
    """The album's credits beside it, for the album page's Credits button."""
    root = getattr(index, "root", None)
    if not root or not getattr(entry, "folder", ""):
        return
    try:
        creditsfile.write(Path(root) / entry.folder, rg, release, [(m, n, r) for m, n, _k, r in found])
    except Exception:  # a read-only drive or the like: the matrix has them all the same
        pass


def _first_release(mb, release_group_id: str) -> str:
    """An official release of a release group, for albums tagged with only the group's ID."""
    releases = mb.group_releases(release_group_id, limit=25) if release_group_id else []
    official = [r for r in releases if (r.get("status") or "").lower() == "official"] or releases
    return official[0]["id"] if official else ""


def _add_faint(b: Builder, rg: str, title: str, artist: str, year: int, users: int) -> int:
    """An album you don't own, once however many contributors bring it in."""
    a = b.album(rg, title=title, artist=artist, year=year, users=users)
    b.albums[a]["users"] = max(b.albums[a]["users"], users)
    return a


def _by_artist(b: Builder, lb, m: str, per_person: int) -> int:
    added = 0
    groups = lb.top_release_groups(m)
    for g in sorted(groups, key=lambda g: -g["users"]):
        if added >= per_person:
            break
        if g["rg"] in b.by_rg and b.albums[b.by_rg[g["rg"]]]["own"]:
            continue
        a = _add_faint(b, g["rg"], g["title"], g["artist"] or b.people[m]["name"], 0, g["users"])
        b.credit(a, m, b.people[m]["name"], "artist", "artist")
        added += 1
    return added


def _by_label(b: Builder, mb, lb, m: str, per_person: int, label_max: int, stats: dict) -> int:
    data = mb.label_releases(m)
    total = int(data.get("release-count") or 0)
    b.people[m]["n"] = total
    if total > label_max:
        stats["skipped_labels"] += 1
        return 0
    groups: dict = {}
    for r in data.get("releases") or []:
        g = r.get("release-group") or {}
        if g.get("id") and g["id"] not in groups:
            groups[g["id"]] = (
                g.get("title") or r.get("title") or "",
                r.get("artist-credit") or [],
                _year(g.get("first-release-date") or r.get("date") or ""),
            )
    counts = lb.release_group_popularity(list(groups))
    added = 0
    for rg in sorted(groups, key=lambda g: -counts.get(g, (0, 0))[1]):
        if added >= per_person:
            break
        if rg in b.by_rg and b.albums[b.by_rg[rg]]["own"]:
            continue
        title, credit, year = groups[rg]
        a = _add_faint(b, rg, title, credit_name(credit), year, counts.get(rg, (0, 0))[1])
        b.credit(a, m, b.people[m]["name"], "label", "label")
        for c in credit:
            if _real(c.get("artist") or {}):
                b.credit(a, c["artist"]["id"], c["artist"].get("name") or "", "artist", "artist")
        added += 1
    return added


def _by_credits(b: Builder, mb, lb, m: str, titles: dict, per_person: int, lookups: int, owned_titles: set) -> int:
    """A producer's, engineer's, musician's or writer's other albums: the releases they're credited on, grouped by
    title (editions of one album), most played first. Each one costs a release lookup, so only `lookups` are tried."""
    if not titles:
        return 0
    counts = lb.release_popularity([rid for found in titles.values() for rid, _ in found])
    ranked = sorted(titles.items(), key=lambda kv: -sum(counts.get(rid, (0, 0))[1] for rid, _ in kv[1]))
    added = tried = 0
    for _title, found in ranked:
        if added >= per_person or tried >= lookups:
            break
        release_id, role = max(found, key=lambda f: counts.get(f[0], (0, 0))[1])
        tried += 1
        release = mb.release(release_id)
        group = release.get("release-group") or {}
        if not group.get("id"):
            continue
        artist = credit_name(release.get("artist-credit") or [])
        title = group.get("title") or release.get("title") or ""
        if (group["id"] in b.by_rg and b.albums[b.by_rg[group["id"]]]["own"]) or (
            artist.casefold(),
            title.casefold(),
        ) in owned_titles:
            continue
        users = sum(counts.get(rid, (0, 0))[1] for rid, _ in found)
        a = _add_faint(b, group["id"], title, artist, _year(group.get("first-release-date") or ""), users)
        b.credit(a, m, b.people[m]["name"], b.people[m]["kind"], role)
        for c in release.get("artist-credit") or []:
            if _real(c.get("artist") or {}):
                b.credit(a, c["artist"]["id"], c["artist"].get("name") or "", "artist", "artist")
        added += 1
    return added


def default_path() -> Path:
    return paths.data_dir() / "matrix.json.gz"


def write(matrix: dict, path: Path | None = None) -> Path:
    """Save the matrix gzipped (with no timestamp in the gzip header, so the same matrix gives the same bytes)."""
    path = Path(path) if path else default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(matrix, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))
    os.replace(tmp, path)
    return path


def read(path: Path | None = None) -> dict:
    return json.loads(gzip.decompress(Path(path or default_path()).read_bytes()).decode("utf-8"))
