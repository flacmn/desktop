"""Everyone credited on every album, read from a file in place of MusicBrainz, so Proximity needs no lookups: about a millisecond an album, offline.

The file is album-credits.sqlite, written beside the credit embeddings by the build that makes them (its step 1 rolls MusicBrainz's credits up into albums), or from the MusicBrainz dump. It's SQLite
(the standard library reads it, a row at a time, without loading the file), and its tables are:

    albums  (id INTEGER PRIMARY KEY, rg TEXT UNIQUE, title TEXT, artist TEXT, year INTEGER, type TEXT)
            rg: the MusicBrainz release group ID, as in credit-embeddings.npz; artist: the credit as written
            ("Kanye West feat. …"); type: "Album", "Album+Live", "EP", "Album+Compilation" ... (primary, then the
            secondary types after "+"); year: the first release's, 0 when unknown
    people  (id INTEGER PRIMARY KEY, mbid TEXT UNIQUE, name TEXT, label INTEGER)
            label: 1 for a record label, 0 for a person or group
    credits (album INTEGER, person INTEGER, role TEXT, PRIMARY KEY (album, person, role)) WITHOUT ROWID
            role: artist, producer, writer, musician, engineer or label; the album's main artists are its "artist"
            credits; index credits_person ON credits(person, album)
    links   (a INTEGER, b INTEGER, kind TEXT)    optional: "member" (a is a member of b), "same person",
            "collaboration"
    meta    (key TEXT PRIMARY KEY, value TEXT)  "version" (1), "source", "built"

`write` makes one from Python lists (the tests, and a build that has its tables in memory). Rebuild it with the
embeddings, so the two hold the same albums.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from collections.abc import Iterable

from .. import paths

NAME = "album-credits.sqlite"
VERSION = 1
SCHEMA = """
CREATE TABLE albums (id INTEGER PRIMARY KEY, rg TEXT UNIQUE NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL,
                     year INTEGER NOT NULL DEFAULT 0, type TEXT NOT NULL DEFAULT '');
CREATE TABLE people (id INTEGER PRIMARY KEY, mbid TEXT UNIQUE NOT NULL, name TEXT NOT NULL, label INTEGER NOT NULL DEFAULT 0);
CREATE TABLE credits (album INTEGER NOT NULL, person INTEGER NOT NULL, role TEXT NOT NULL,
                      PRIMARY KEY (album, person, role)) WITHOUT ROWID;
CREATE TABLE links (a INTEGER NOT NULL, b INTEGER NOT NULL, kind TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
INDEXES = """
CREATE INDEX credits_person ON credits (person, album);
CREATE INDEX links_a ON links (a);
CREATE INDEX links_b ON links (b);
"""
PER_PERSON = 300  # a person's albums looked at for a chain, at most (a session player's thousands aren't)


def default_path() -> Path:
    env = os.environ.get("LIBMN_ALBUM_CREDITS")
    return Path(env).expanduser() if env else paths.data_dir() / NAME


class AlbumCredits:
    """The file, open read-only; one connection shared under a lock (SQLite's reads are fast enough)."""

    def __init__(self, path):
        self.path = Path(path)
        self._db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
        self._lock = threading.Lock()
        try:
            self.version = int(self._q1("SELECT value FROM meta WHERE key = 'version'") or 0)
        except sqlite3.Error:
            self.version = 0
        if self.version != VERSION:
            self._db.close()
            raise ValueError(f"{self.path.name}: version {self.version}, this reads {VERSION}")
        self.has_links = bool(self._q1("SELECT 1 FROM links LIMIT 1"))

    def _q(self, sql: str, args: Iterable = ()) -> list:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def _q1(self, sql: str, args: Iterable = ()):
        rows = self._q(sql, args)
        return rows[0][0] if rows else None

    def close(self) -> None:
        self._db.close()

    def album(self, rg: str) -> dict | None:
        """The album as engine.Lab.look_up gives it: its title, artist, year, type, main artists' MBIDs and everyone
        credited, [(mbid, name, [roles])]. None when it isn't in the file."""
        row = self._q("SELECT id, title, artist, year, type FROM albums WHERE rg = ?", (rg,))
        if not row:
            return None
        aid, title, artist, year, kind = row[0]
        cred: dict = {}
        for mbid, name, role in self._q(
            "SELECT p.mbid, p.name, c.role FROM credits c JOIN people p ON p.id = c.person WHERE c.album = ?", (aid,)
        ):
            cred.setdefault((mbid, name), set()).add(role)
        return {
            "a": None,
            "rg": rg,
            "release": "",
            "title": title,
            "artist": artist,
            "own": False,
            "folder": "",
            "colour": "",
            "year": int(year or 0),
            "type": kind or "Album",
            "main": {m for (m, _n), r in cred.items() if "artist" in r},
            "credits": [(m, n, sorted(r)) for (m, n), r in cred.items()],
        }

    def ids(self, mbids: Iterable[str]) -> dict:
        """{mbid: person id} for those in the file (not labels)."""
        mbids = [m for m in set(mbids) if m]
        out: dict = {}
        for s in range(0, len(mbids), 500):
            part = mbids[s : s + 500]
            marks = ",".join("?" * len(part))
            out.update(self._q(f"SELECT mbid, id FROM people WHERE label = 0 AND mbid IN ({marks})", part))
        return {m: i for m, i in out.items()}

    def link(self, mine: dict, theirs: dict) -> tuple | None:
        """One step: (my person id, their person id, kind, mine is the member) for a link between someone on each."""
        if not self.has_links or not mine or not theirs:
            return None
        a, b = ",".join(map(str, mine)), ",".join(map(str, theirs))
        row = self._q(
            f"SELECT a, b, kind FROM links WHERE (a IN ({a}) AND b IN ({b})) OR (a IN ({b}) AND b IN ({a})) LIMIT 1"
        )
        if not row:
            return None
        x, y, kind = row[0]
        return (x, y, kind, True) if x in mine else (y, x, kind, False)

    def third(self, mine: Iterable[int], theirs: Iterable[int], skip: Iterable[str] = ()) -> dict | None:
        """Two steps: a studio album, not one of `skip`, that someone on each side worked on (not as a label): no
        compilations, live albums or the like. {"rg", "title", "artist", "year", "p", "q", "p_roles", "q_roles"}."""
        mine, theirs = list(mine), list(theirs)
        if not mine or not theirs:
            return None
        skip = list(skip)
        m, t = ",".join(map(str, mine)), ",".join(map(str, theirs))
        rows = self._q(
            f"SELECT a.id, a.rg, a.title, a.artist, a.year, c1.person, c2.person FROM credits c1 "
            f"JOIN credits c2 ON c2.album = c1.album JOIN albums a ON a.id = c1.album "
            f"WHERE c1.person IN ({m}) AND c2.person IN ({t}) AND c1.person != c2.person "
            f"AND c1.role != 'label' AND c2.role != 'label' AND a.type = 'Album' "
            + (f"AND a.rg NOT IN ({','.join('?' * len(skip))}) " if skip else "")
            + "LIMIT 200",
            skip,
        )
        from .engine import made, studio, various

        seen = set()
        for aid, rg, title, artist, year, p, q in rows:  # studio albums only, as everywhere
            if (aid, p, q) in seen or not studio("Album", title) or various(artist):
                continue
            seen.add((aid, p, q))
            pr, qr = self.roles(aid, p), self.roles(aid, q)
            if made(pr) and made(qr):  # not a writer credit alone (a cover)
                return {
                    "rg": rg,
                    "title": title,
                    "artist": artist,
                    "year": int(year or 0),
                    "p": p,
                    "q": q,
                    "p_roles": pr,
                    "q_roles": qr,
                }
        return None

    def roles(self, album: int, person: int) -> list:
        return [r for (r,) in self._q("SELECT role FROM credits WHERE album = ? AND person = ?", (album, person))]

    def name(self, pid: int) -> str:
        return self._q1("SELECT name FROM people WHERE id = ?", (pid,)) or ""


def load(path=None) -> AlbumCredits | None:
    """The file, or None when there's none."""
    path = Path(path) if path else default_path()
    return AlbumCredits(path) if path.is_file() else None


def write(path, albums: list, people: list, credits: list, links: Iterable = (), source: str = "") -> Path:
    """Writes the file: albums [(rg, title, artist, year, type)], people [(mbid, name, label)], credits [(album index,
    person index, role)], links [(person index, person index, kind)], indexes into the two lists."""
    import time

    path = Path(path)
    tmp = path.with_name(path.name + ".part")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO albums VALUES (?, ?, ?, ?, ?, ?)", ((i, *a) for i, a in enumerate(albums)))
        db.executemany(
            "INSERT INTO people VALUES (?, ?, ?, ?)", ((i, m, n, int(bool(l))) for i, (m, n, l) in enumerate(people))
        )
        db.executemany("INSERT OR IGNORE INTO credits VALUES (?, ?, ?)", credits)
        db.executemany("INSERT INTO links VALUES (?, ?, ?)", links)
        db.executemany(
            "INSERT INTO meta VALUES (?, ?)",
            [("version", str(VERSION)), ("source", source), ("built", time.strftime("%Y-%m-%d"))],
        )
        db.executescript(INDEXES)
        db.commit()
    finally:
        db.close()
    os.replace(tmp, path)
    return path
