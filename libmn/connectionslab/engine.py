"""Connections, worked out on its own.

Reads the matrix the desktop app builds (matrix.py) and, when there is one, the credit embeddings (credits.py's file),
and answers three questions about one of your albums:

  connections(a)    the albums it shares people with, as a list: by category (artist, producer, writer...), most
                    people shared first, each with one plain reason ("Nigel Godrich produced both").
  proximity(a)      albums you don't own that share no one with it but sit near it by everyone who made them, at
                    the distance asked (Close, Far, Farther), each with the chain of people that leads there (two
                    steps at most) when one can be found.
  deep cuts         its connections that are far apart by the embeddings: linked by someone, otherwise unalike.

Closeness is a word, never a 0..100 score: the embeddings' cosines bunch above 0.9, so the place an album takes among
every album in the file (its rank by cosine) is what's used (CLOSE, FAR).

Rules: never an album by the same artist; studio albums only; no album in two sections.
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from pathlib import Path
from collections.abc import Callable, Iterable

import numpy as np

# how much each kind of credit says about an album's sound (connections.js' WEIGHT): ties in the list go to these
WEIGHT = {"artist": 1.0, "producer": 0.9, "writer": 0.6, "musician": 0.6, "engineer": 0.45, "label": 0.15}
HUB_MAX = 80  # someone on more albums of the matrix than this (a big label) links nothing
VARIOUS = {"89ad4ac3-39f7-470e-963a-56509c546377"}

# closeness by rank among every album in the embeddings file (1 = the nearest)
CLOSE = 500  # the nearest 500 of ~4 million: Close
FAR = 5000  # up to 5,000: Far; beyond: Farther
BANDS = {"close": (0, CLOSE), "far": (CLOSE, FAR), "farther": (FAR, 20 * FAR)}
WORDS = (("Close", CLOSE), ("Far", FAR), ("Farther", None))
PROXIMITY_WANT = 10  # albums shown in Proximity, at each distance
PROXIMITY_TRIES = 40  # albums looked up at most to find them (each is one or two MusicBrainz lookups)
PROXIMITY_CHECK = 3000  # with album-credits.sqlite (no lookups): albums sharing no one looked at, at most
SCAN = 100_000  # Proximity looks among the nearest this many by the embeddings
DEEP_WANT = 10  # Deep cuts shown at first, then 10 more at each "Generate more" (the page)

NOT_STUDIO = re.compile(
    r"\b(live|unplugged|mixtape|remix(es|ed)?|demos?|e\.?p\.?|sessions|greatest hits|best of|"
    r"anthology|collection|instrumentals|sampler|8-bit versions|bootlegs?|edits|"
    # reissues: "(Gold Cup Edition)", "(Deluxe)", "(2011 Remaster)", "(20th Anniversary)",
    # "(Expanded)", "(Reissue)"
    r"editions?|deluxe|remaster(ed|s)?|reissued?|anniversary|expanded|bonus tracks?|"
    # radio shows and DJ mixes: a title starting with a date is a broadcast or bootleg
    r"radio show|bbc radio|essential mix|dj[ -‐]?kicks|fabric(live)? ?\d+|continuous mix|mixed by|"
    r"broadcast|in concert|peel sessions?)\b|^\s*\d{4}-\d{2}-\d{2}\b",
    re.I,
)


def word(rank: int | None) -> str:
    if rank is None:
        return ""
    for w, limit in WORDS:
        if limit is None or rank <= limit:
            return w
    return ""


def studio(kind: str, title: str) -> bool:
    """A studio album: MusicBrainz's type "Album" with no secondary type (live, compilation, mixtape, remix...), and no
    title that says otherwise ("Live at...", "... Remixes"; older matrices have no type, so then the title alone)."""
    if kind and kind != "Album":
        return False
    return not NOT_STUDIO.search(title or "")


# ---- the credit embeddings, kept lean: float16, IDs as bytes, no dictionary of millions ---------------------------
class Space:
    CHUNK = 500_000

    def __init__(self, rg, vec, source: str = ""):
        self.rg = np.asarray(rg).astype("S36")
        self.vec = np.asarray(vec)
        if self.vec.dtype not in (np.float16, np.float32):
            self.vec = self.vec.astype(np.float32)
        if self.vec.ndim != 2 or len(self.rg) != len(self.vec):
            raise ValueError("rg and vec must be the same length, and vec two-dimensional")
        self.source = source
        self._sims: dict = {}  # row -> (sims, sorted sims), the last few asked
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self.rg)

    def rows(self, rgs: Iterable[str]) -> dict:
        """{rg: row} for those of `rgs` in the file."""
        want = np.array(sorted({r for r in rgs if r}), dtype="S36")
        if not len(want):
            return {}
        hit = np.flatnonzero(np.isin(self.rg, want))
        return {self.rg[i].decode(): int(i) for i in hit}

    def name(self, row: int) -> str:
        return self.rg[row].decode()

    def sims(self, row: int):
        """The cosine of this album with every album in the file (itself -inf), and the same sorted ascending."""
        with self._lock:
            if row in self._sims:
                return self._sims[row]
        q = self.vec[row].astype(np.float32)
        q = q / (np.linalg.norm(q) or 1)
        out = np.empty(len(self.vec), dtype=np.float32)
        for s in range(0, len(self.vec), self.CHUNK):
            block = self.vec[s : s + self.CHUNK].astype(np.float32)
            norms = np.linalg.norm(block, axis=1)
            out[s : s + len(block)] = (block @ q) / np.where(norms > 0, norms, 1)
        out[row] = -np.inf
        found = (out, np.sort(out))
        with self._lock:
            if len(self._sims) >= 6:
                self._sims.pop(next(iter(self._sims)))
            self._sims[row] = found
        return found

    def rank(self, row: int, other: int) -> int:
        """Where `other` stands among every album by closeness to `row`: 1 is the nearest."""
        sims, ordered = self.sims(row)
        return int(len(ordered) - np.searchsorted(ordered, sims[other], side="right")) + 1

    def ranked(self, row: int, start: int, stop: int) -> list:
        """The rows ranked start+1..stop by closeness to `row`, nearest first."""
        sims, _ = self.sims(row)
        stop = min(stop, len(sims) - 1)
        if stop <= start:
            return []
        top = np.argpartition(-sims, stop - 1)[:stop]
        top = top[np.argsort(-sims[top], kind="stable")]
        return [int(i) for i in top[start:stop]]


def load_space(path) -> Space | None:
    """The embeddings file (credits.py's format: `rg`, `vec`), kept as float16. None when there's no file."""
    path = Path(path)
    if not path.is_file():
        return None
    with np.load(path, allow_pickle=False) as data:
        rg = data["rg"].astype("S36")
        vec = data["vec"]
        if vec.dtype != np.float16:
            vec = vec.astype(np.float16)
    return Space(rg, vec, source=path.name)


# ---- the matrix as a graph of albums and people -------------------------------------------------------------------
class Lab:
    def __init__(self, matrix: dict, space: Space | None = None, mb=None, hidden: set | None = None, credits=None):
        self.m = matrix
        A = matrix.get("albums") or {}
        n = len(A.get("rg", []))
        col = lambda k, d: list(A.get(k) or [d] * n)
        self.rg, self.title, self.artist = col("rg", ""), col("title", ""), col("artist", "")
        self.year, self.own, self.kind = col("year", 0), col("own", 0), col("type", "")
        self.release, self.folder, self.colour = col("release", ""), col("folder", ""), col("colour", "")
        P = matrix.get("people") or {}
        self.pid, self.pname = list(P.get("mbid") or []), list(P.get("name") or [])
        kinds = list(matrix.get("kinds") or ["artist", "label"])
        self.label = [
            kinds[k] == "label" if 0 <= k < len(kinds) else False for k in (P.get("kind") or [0] * len(self.pid))
        ]
        self.roles = list(matrix.get("roles") or [])
        self.by_album: list = [defaultdict(set) for _ in range(n)]  # album -> person -> roles
        self.on: dict = defaultdict(set)  # person -> albums
        c = matrix.get("credits") or {}
        for a, p, r in zip(c.get("album", []), c.get("person", []), c.get("role", [])):
            if 0 <= a < n:
                self.by_album[a][p].add(self.roles[r])
                self.on[p].add(a)
        self.links: dict = defaultdict(set)  # person -> {(person, kind)}
        L = matrix.get("links") or {}
        kinds = list(matrix.get("link_kinds") or [])
        for f, t, k in zip(L.get("from", []), L.get("to", []), L.get("kind", [])):
            kind = kinds[k] if 0 <= k < len(kinds) else ""
            self.links[f].add((t, kind, True))  # "member": from is a member of to
            self.links[t].add((f, kind, False))
        self.index = {rg: i for i, rg in enumerate(self.rg)}
        self.owned_names = {(self.artist[a].casefold(), self.title[a].casefold()) for a in range(n) if self.own[a]}
        self.space, self.mb = space, mb
        self.credits = credits  # albumcredits.AlbumCredits: every album's credits, in place of MusicBrainz
        self.hidden = hidden if hidden is not None else set()
        self._rows: dict | None = None
        self._extra: dict = {}  # rg -> looked-up album you don't own, for Proximity

    # -- who's who
    def main(self, a: int) -> set:
        return {p for p, r in self.by_album[a].items() if "artist" in r}

    def same_artist(self, a: int, b: int) -> bool:
        if self.main(a) & self.main(b):
            return True
        x, y = self.artist[a].casefold().strip(), self.artist[b].casefold().strip()
        return bool(x) and x == y and x != "various artists"

    def hub(self, p: int) -> bool:
        return len(self.on[p]) > HUB_MAX

    def people(self, a: int) -> dict:
        return {p: r for p, r in self.by_album[a].items() if not self.hub(p)}

    # -- closeness
    def row(self, a: int) -> int | None:
        if self.space is None:
            return None
        if self._rows is None:
            self._rows = self.space.rows(self.rg)
        return self._rows.get(self.rg[a])

    def rank(self, a: int, b: int) -> int | None:
        ra, rb = self.row(a), self.row(b)
        return None if ra is None or rb is None else self.space.rank(ra, rb)

    # -- what the page lists
    def album(self, a: int) -> dict:
        return {
            "a": a,
            "rg": self.rg[a],
            "release": self.release[a],
            "title": self.title[a],
            "artist": self.artist[a],
            "year": self.year[a],
            "own": bool(self.own[a]),
            "folder": self.folder[a],
            "colour": self.colour[a],
        }

    CREDIT_ORDER = ("artist", "producer", "writer", "musician", "engineer", "label")

    def album_credits(self, a: int) -> list:
        """Everyone credited on `a`, as the matrix keeps them (MusicBrainz's, once the album is matched): [{"role", "names"}]
        in CREDIT_ORDER, names A to Z."""
        by: dict = defaultdict(set)
        for p, roles in self.by_album[a].items():
            for r in roles:
                by[r].add(self.pname[p] if 0 <= p < len(self.pname) else "")
        order = list(self.CREDIT_ORDER) + sorted(set(by) - set(self.CREDIT_ORDER))
        return [{"role": r, "names": sorted((n for n in by[r] if n), key=str.casefold)} for r in order if by.get(r)]

    def credit_triples(self, a: int) -> list:
        """[(mbid, name, role)] for everyone credited on `a`, as creditsfile.write takes them."""
        return [
            (self.pid[p] if 0 <= p < len(self.pid) else "", self.pname[p] if 0 <= p < len(self.pname) else "", r)
            for p, roles in self.by_album[a].items()
            for r in roles
        ]

    def owned(self) -> list:
        out = []
        for a in range(len(self.rg)):
            if self.own[a]:
                out.append({**self.album(a), "n": len(self.connections(a, ranked=False))})
        return sorted(out, key=lambda x: (x["title"].casefold(), x["artist"].casefold()))

    def connections(
        self, a: int, role: str = "", deep: bool = False, others: bool = False, ranked: bool | None = None
    ) -> list:
        """The albums `a` shares people with (not by its own artist, studio albums, not set aside), most people shared
        first (in `role` when one is given, ties by what those people did), each with its reason and closeness. With
        `deep`, only those Far or Farther by the embeddings, farthest first. `ranked=False` leaves out the rank and
        closeness (each album's rank is a pass over every vector in the file: 25 s for 147 albums' counts)."""
        if ranked is None:
            ranked = True
        mine = self.people(a)
        cands = set()
        for p in mine:
            cands |= self.on[p]
        out = []
        for b in cands:
            if b == a or self.rg[b] in self.hidden or self.same_artist(a, b) or not studio(self.kind[b], self.title[b]):
                continue
            if others and self.own[b]:  # "Hide my albums": only what's not in your library
                continue
            theirs = self.by_album[b]
            shared = [(p, sorted(mine[p]), sorted(theirs[p])) for p in mine if p in theirs]
            if role:
                shared = [s for s in shared if role in s[1] or role in s[2]]
            if not shared:
                continue
            shared.sort(
                key=lambda s: (
                    -(bool(role) and role in s[1] and role in s[2]),
                    -_weight(s, role),
                    self.pname[s[0]].casefold(),
                )
            )
            rank = self.rank(a, b) if ranked or deep else None
            out.append(
                {
                    **self.album(b),
                    "count": len(shared),
                    "weight": round(sum(_weight(s, role) for s in shared), 3),
                    "people": [{"p": p, "name": self.pname[p], "here": h, "there": t} for p, h, t in shared],
                    "reason": reason([(self.pname[p], h, t) for p, h, t in shared], role),
                    "rank": rank,
                    "closeness": word(rank),
                    "roles": sorted({r for _, h, t in shared for r in (*h, *t)}, key=_role_order),
                }
            )
        if deep:  # a label alone is no deep cut: half of Columbia's catalogue is far from anything
            out = [r for r in out if r["rank"] is not None and r["rank"] > CLOSE and set(r["roles"]) - {"label"}]
            out.sort(key=lambda r: (-r["rank"], -r["count"]))
        else:
            out.sort(key=lambda r: (-r["count"], -r["weight"], r["title"].casefold()))
        return out

    def counts(self, a: int, deep: bool = False, others: bool = False) -> dict:
        """How many albums each category links `a` to (and all of them, under "")."""
        rows = self.connections(a, deep=deep, others=others, ranked=False)
        out = {"": len(rows)}
        for r in self.roles:
            out[r] = sum(1 for x in rows if r in x["roles"])
        return out

    # -- Proximity: near by the embeddings, sharing no one
    def proximity(
        self,
        a: int,
        band: str = "",
        want: int = PROXIMITY_WANT,
        tries: int = PROXIMITY_TRIES,
        progress: Callable[[dict], None] | None = None,
        cancel: Callable[[], bool] | None = None,
        start: int = 0,
        kind: str = "",
    ) -> dict:
        """Albums near `a` by the credit embeddings that share no one with it, nearest first, in two lists: "rows", those a path of
        people leads to, all of them among those checked, then "deep", the nearest with no path, all of those too. One call checks PROXIMITY_CHECK albums from rank
        `start`; "next" is the rank to go on from (None at the end of SCAN). `band` is ignored.

        With `kind` ("rows" or "deep") it gathers that list alone and stops at `want` of it: The Life of Pablo had a path to 2,516 of its nearest 3,000, which took 130 s."""
        say = progress or (lambda _e: None)
        if self.space is None:
            return {"rows": [], "deep": [], "problem": "no-embeddings"}
        ra = self.row(a)
        if ra is None:
            return {"rows": [], "deep": [], "problem": "not-in-embeddings"}
        ranked = self.space.ranked(ra, start, SCAN)
        linked = {b for p in self.people(a) for b in self.on[p]}
        mine = set(self.by_album[a])
        mine_ids = {self.pid[p] for p in mine}
        main_ids = {self.pid[p] for p in self.main(a)}
        rows, deep, looked, checked = [], [], 0, 0
        nxt = None
        local = self.credits is not None
        for n, row in enumerate(ranked, 1):
            if looked >= tries or checked >= PROXIMITY_CHECK or (cancel and cancel()):
                nxt = start + n - 1
                break
            rg = self.space.name(row)
            if rg in self.hidden:
                continue
            b = self.index.get(rg)
            if b is not None:
                if self.own[b] or b in linked or self.same_artist(a, b) or not studio(self.kind[b], self.title[b]):
                    continue
                if mine & set(self.by_album[b]):
                    continue
                found = {
                    **self.album(b),
                    "credits": [(self.pid[p], self.pname[p], sorted(r)) for p, r in self.by_album[b].items()],
                }
            else:
                found = self.credits.album(rg) if local else None
                if found is None:
                    if local or self.mb is None:  # the file holds every album in the embeddings
                        continue
                    looked += 1
                    say({"stage": "proximity", "index": looked, "total": tries, "rank": n})
                    found = self.look_up(rg)
                if not found or not studio(found["type"], found["title"]):
                    continue
                if (
                    found["main"] & main_ids
                    or (found["artist"].casefold(), found["title"].casefold()) in self.owned_names
                ):
                    continue
                if found["artist"].casefold().strip() == self.artist[a].casefold().strip():
                    continue
                if mine_ids & {pid for pid, _, _ in found["credits"]}:
                    continue
            checked += 1
            if local and checked % 100 == 0:
                say(
                    {"stage": "proximity", "index": checked, "total": PROXIMITY_CHECK, "rank": start + n, "local": True}
                )
            chain = self.chain(a, found["credits"], found["title"])
            if kind and (kind == "rows") != bool(chain):
                continue
            (rows if chain else deep).append(
                {k: v for k, v in found.items() if k not in ("credits", "main", "type")}
                | {"rank": self.space.rank(ra, row), "closeness": word(self.space.rank(ra, row)), "chain": chain}
            )
            if kind and len(rows if kind == "rows" else deep) >= want:
                nxt = start + n
                break
        return {
            "rows": rows,
            "deep": deep,
            "looked_up": looked,
            "checked": checked,
            "local": local,
            "of": len(self.space),
            "next": nxt,
        }

    def look_up(self, rg: str) -> dict | None:
        """An album you don't own, with everyone credited on it, from MusicBrainz (its client caches)."""
        if rg in self._extra:
            return self._extra[rg]
        from ..matrix import _real, _year, release_credits
        from ..musicbrainz import MBError, credit_name

        try:
            group = self.mb.release_group(rg)
            releases = group.get("releases") or []
            official = [r for r in releases if (r.get("status") or "").lower() == "official"] or releases
            release = self.mb.release_credits(official[0]["id"]) if official else {}
        except MBError:
            return None
        if not group:
            return None
        kind = group.get("primary-type") or ""
        if group.get("secondary-types"):
            kind += "+" + "+".join(group["secondary-types"])
        artists = [c.get("artist") or {} for c in group.get("artist-credit") or []]
        cred: dict = {}
        for mbid, name, _kind, role in release_credits(release or {}):
            cred.setdefault((mbid, name), set()).add(role)
        found = {
            "a": None,
            "rg": rg,
            "release": (release or {}).get("id", ""),
            "title": group.get("title") or "",
            "artist": credit_name(group.get("artist-credit") or []),
            "own": False,
            "folder": "",
            "colour": "",
            "year": _year(group.get("first-release-date") or ""),
            "type": kind or "Album",
            "main": {x["id"] for x in artists if _real(x)},
            "credits": [(mbid, name, sorted(roles)) for (mbid, name), roles in cred.items()],
        }
        self._extra[rg] = found
        return found

    def chain(self, a: int, credits: list, there: str = "") -> dict | None:
        """How album `a` leads to an album it shares no one with (titled `there`), in two steps at most: someone on `a`
        is in a band with, or is, someone on it; or someone on `a` and someone on it both worked on a third album,
        through the matrix first, then album-credits.sqlite. {"text", "lines", "steps"}, None when there's none.
        Each line says one person and what they did on each album."""
        found = self._chain_matrix(a, credits, there)
        if found is None and self.credits is not None:
            found = self._chain_file(a, credits, there)
        return found

    def _chain_file(self, a: int, credits: list, there: str) -> dict | None:
        mine_roles = {
            self.pid[p]: (self.pname[p], r) for p, r in self.people(a).items() if not self.label[p] and not self.hub(p)
        }
        their_roles = {mbid: (name, roles) for mbid, name, roles in credits if roles != ["label"]}
        mine = {i: mine_roles[m] for m, i in self.credits.ids(mine_roles).items()}
        theirs = {i: their_roles[m] for m, i in self.credits.ids(their_roles).items()}
        here = self.title[a]
        hit = self.credits.link(mine, theirs)
        if hit:
            p, q, kind, member = hit
            return link_chain(mine[p], theirs[q], kind, member, here, there)
        hit = self.credits.third(mine, theirs, skip=[self.rg[a]])
        if not hit:
            return None
        via = {"title": hit["title"], "artist": hit["artist"], "year": hit["year"]}
        return third_chain(mine[hit["p"]], hit["p_roles"], theirs[hit["q"]], hit["q_roles"], via, here, there)

    def _chain_matrix(self, a: int, credits: list, there: str) -> dict | None:
        by_id = {pid: i for i, pid in enumerate(self.pid)}
        theirs = {
            by_id[mbid]: (name, roles) for mbid, name, roles in credits if mbid in by_id and not self.label[by_id[mbid]]
        }
        if not theirs:
            return None
        mine = {p: r for p, r in self.people(a).items() if not self.label[p]}
        here = self.title[a]
        # one step: a link between the two people (member of, same person, collaboration)
        for p in sorted(mine, key=lambda p: -max(WEIGHT.get(r, 0) for r in mine[p])):
            for q, kind, out in self.links.get(p, ()):
                if q in theirs:
                    return link_chain((self.pname[p], mine[p]), theirs[q], kind, out, here, there)
        # two steps: a third album both worked on, your own albums first
        best = None
        for p, roles_p in mine.items():
            for c in self.on[p]:
                if (
                    c == a
                    or not studio(self.kind[c], self.title[c])
                    or not made(self.by_album[c][p])
                    or various(self.artist[c])
                ):
                    continue
                for q in self.by_album[c]:
                    if q == p or q not in theirs or self.hub(q) or self.label[q] or not made(self.by_album[c][q]):
                        continue
                    score = (
                        self.own[c],
                        max(WEIGHT.get(r, 0) for r in roles_p) + max(WEIGHT.get(r, 0) for r in self.by_album[c][q]),
                    )
                    if best is None or score > best[0]:
                        best = (score, p, c, q)
        if best is None:
            return None
        _, p, c, q = best
        via = {"title": self.title[c], "artist": self.artist[c], "year": self.year[c]}
        found = third_chain(
            (self.pname[p], mine[p]), self.by_album[c][p], theirs[q], self.by_album[c][q], via, here, there
        )
        found["album"] = self.album(c)
        return found


def various(artist: str) -> bool:
    """A various-artists album links everyone on it to everyone else: never the album between in a chain."""
    return (artist or "").strip().casefold() in ("various artists", "various")


def made(roles) -> bool:
    """Worked on the album itself: a writer credit alone is often only a song it covers (a lounge album of Ye's
    songs), so it doesn't make a chain."""
    return bool(set(roles) - {"writer", "label"})


def roles_said(roles) -> str:
    """ "producer", "producer and engineer": the two that say most, in ROLE_ORDER."""
    rs = sorted({r for r in roles if r != "label"}, key=_role_order)
    return " and ".join(rs[:2]) or "credited"


def link_chain(mine: tuple, theirs: tuple, kind: str, mine_first: bool, here: str, there: str) -> dict:
    """One path of arrows, each person's role in brackets on the
    album beside them, then what links the two."""
    (pn, pr), (qn, qr) = mine, theirs
    if kind == "member":
        rel = f"{pn} is in {qn}" if mine_first else f"{qn} is in {pn}"
    elif kind == "same person":
        rel = f"{pn} is also credited as {qn}"
    else:
        rel = f"{pn} works with {qn}"
    path = f"{here} → {pn} ({roles_said(pr)}) ↔ {qn} ({roles_said(qr)}) → {there or 'this'}"
    return {"steps": [pn, qn], "lines": [path, rel], "text": f"{path}; {rel}"}


def third_chain(mine: tuple, p_via, theirs: tuple, q_via, via: dict, here: str, there: str) -> dict:
    """Two people who both worked on a third album, as one path of arrows: the role in brackets is
    the person's on the album to their right."""
    (pn, _), (qn, qr) = mine, theirs
    album = via["title"] + (
        f" ({via['artist']}, {via['year']})" if via.get("year") else f" ({via['artist']})" if via.get("artist") else ""
    )
    path = f"{here} → {pn} ({roles_said(p_via)}) → {via['title']} → {qn} ({roles_said(qr)}) → {there or 'this'}"
    return {"steps": [pn, via["title"], qn], "via": via, "lines": [path], "via_text": album, "text": path}


ROLE_ORDER = ["artist", "producer", "writer", "musician", "engineer", "label"]
VERB_BOTH = {
    "producer": "produced both",
    "writer": "wrote on both",
    "musician": "plays on both",
    "engineer": "engineered both",
    "artist": "is on both",
}
NOUN = {
    "artist": "artist",
    "producer": "producer",
    "writer": "writer",
    "musician": "musician",
    "engineer": "engineer",
    "label": "label",
}


def _role_order(r: str) -> int:
    return ROLE_ORDER.index(r) if r in ROLE_ORDER else len(ROLE_ORDER)


def _weight(shared: tuple, role: str = "") -> float:
    _, here, there = shared
    roles = set(here) | set(there)
    if role:
        return WEIGHT.get(role, 0)
    return max(WEIGHT.get(r, 0) for r in roles)


def _top(roles: list) -> str:
    return min(roles, key=_role_order) if roles else ""


def phrase(name: str, here: list, there: list, role: str = "") -> str:
    """One person's part in a link, in plain words: "Nigel Godrich produced both", "Pharrell: artist here, producer
    there", "Both on Warp". With `role` (the category chosen), that part of what they did comes first."""
    h = role if role in here else _top(here)
    t = role if role in there else _top(there)
    if h == t:
        return f"Both on {name}" if h == "label" else f"{name} {VERB_BOTH.get(h, 'is on both')}"
    if "label" in (h, t):
        return f"{name}, label"
    return f"{name}: {NOUN.get(h, h)} here, {NOUN.get(t, t)} there"


def reason(shared: list, role: str = "", show: int = 2) -> str:
    """The reason line for a link: its first people's parts, then how many more."""
    parts = [phrase(*s, role=role) for s in shared[:show]]
    more = len(shared) - show
    return "; ".join(parts) + (f"; and {more} more" if more > 0 else "")
