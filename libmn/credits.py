"""Where the credit embeddings plug into Connections.

The embeddings themselves are built outside this app; nothing here makes them. This
module only reads them, so the matrix can say which albums are nearest each other by everyone who made them, not just
by the people two albums share directly.

The file is `credit-embeddings.npz` in the app's data folder, or wherever LIBMN_CREDIT_EMBEDDINGS points, with two
arrays of the same length:

    rg   MusicBrainz release group IDs (strings)
    vec  one vector per release group (float, N x D; any D)

Without the file, or with one that can't be read, Connections works as before: links from shared credits only.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from . import paths

NEAR = 6  # nearest albums kept per album
PULL = 4  # nearest of your own albums each of yours is drawn towards on the map
FILE = "credit-embeddings.npz"


def default_path() -> Path:
    env = os.environ.get("LIBMN_CREDIT_EMBEDDINGS")
    return Path(env).expanduser() if env else paths.data_dir() / FILE


class Embeddings:
    """Album vectors by release group, normalised so a dot product is the cosine."""

    def __init__(self, rg: list, vec, source: str = ""):
        vec = np.asarray(vec, dtype=np.float32)
        if vec.ndim != 2 or len(rg) != len(vec):
            raise ValueError("rg and vec must be the same length, and vec two-dimensional")
        norms = np.linalg.norm(vec, axis=1, keepdims=True)
        self.vec = vec / np.where(norms > 0, norms, 1)
        self.index = {str(r): i for i, r in enumerate(rg)}
        self.source = source

    @property
    def dim(self) -> int:
        return int(self.vec.shape[1])

    def __len__(self) -> int:
        return len(self.index)

    def vector(self, rg: str):
        i = self.index.get(rg)
        return None if i is None else self.vec[i]


def load(path: Path | None = None) -> Embeddings | None:
    """The embeddings, or None when there are none (or the file can't be read)."""
    path = Path(path) if path else default_path()
    try:
        with np.load(path, allow_pickle=False) as data:
            return Embeddings([str(r) for r in data["rg"]], data["vec"], source=path.name)
    except (OSError, KeyError, ValueError):
        return None


CHUNK = 500_000  # catalogue rows scored at a time by scan()


def artists_of(matrix: dict) -> list:
    """Each album's main artists (people credited as "artist"), as sets of indices into the matrix's people."""
    albums = matrix.get("albums") or {}
    out = [set() for _ in albums.get("rg", [])]
    roles = matrix.get("roles") or []
    artist = roles.index("artist") if "artist" in roles else -1
    c = matrix.get("credits") or {}
    for a, p, r in zip(c.get("album", []), c.get("person", []), c.get("role", [])):
        if r == artist and 0 <= a < len(out):
            out[a].add(p)
    return out


def scan(rgs: list, emb: Embeddings, k: int = 30) -> dict:
    """For each release group in `rgs` that has a vector, its k nearest in the whole file (itself left out), best
    first: {rg: [(rg, cosine), ...]}. The catalogue is scored a block at a time, so this takes a second or two for a
    library against millions of albums."""
    have = [(rg, emb.index[rg]) for rg in dict.fromkeys(rgs) if rg in emb.index]
    if not have:
        return {}
    rows = np.array([i for _, i in have])
    q = emb.vec[rows]
    best_s = np.full((len(rows), k), -np.inf, dtype=np.float32)
    best_i = np.zeros((len(rows), k), dtype=np.int64)
    for s in range(0, len(emb.vec), CHUNK):
        sims = q @ emb.vec[s : s + CHUNK].T
        mine = (rows >= s) & (rows < s + sims.shape[1])
        sims[np.flatnonzero(mine), rows[mine] - s] = -np.inf  # an album isn't its own neighbour
        take = min(k, sims.shape[1])
        part = np.argpartition(-sims, take - 1, axis=1)[:, :take]
        cand_s = np.concatenate([best_s, np.take_along_axis(sims, part, axis=1)], axis=1)
        cand_i = np.concatenate([best_i, part + s], axis=1)
        keep = np.argsort(-cand_s, axis=1)[:, :k]
        best_s, best_i = np.take_along_axis(cand_s, keep, axis=1), np.take_along_axis(cand_i, keep, axis=1)
    names = list(emb.index)
    return {
        rg: [(names[j], float(v)) for j, v in zip(best_i[r], best_s[r]) if np.isfinite(v)]
        for r, (rg, _) in enumerate(have)
    }


def nearest(rgs: list, emb: Embeddings, k: int = NEAR, artists: list | None = None) -> dict:
    """For each album in `rgs` (the matrix's albums, in order) that has a vector, its k nearest among the others, as
    the matrix's columnar lists: {"album": [...], "to": [...], "score": [0..100, the cosine]}. Albums without a vector
    are left out, both ways. With `artists` (each album's main artists, as from artists_of), an album's own artists'
    other albums are left out too: they're the same artist, not a connection."""
    have = [(i, emb.vector(rg)) for i, rg in enumerate(rgs)]
    have = [(i, v) for i, v in have if v is not None]
    out: dict = {"album": [], "to": [], "score": []}
    if len(have) < 2:
        return out
    rows = np.array([i for i, _ in have])
    m = np.stack([v for _, v in have])
    sims = m @ m.T
    np.fill_diagonal(sims, -np.inf)
    if artists:
        for r, i in enumerate(rows):
            if artists[i]:
                same = [c for c, j in enumerate(rows) if artists[i] & artists[j]]
                sims[r, same] = -np.inf
    for r, i in enumerate(rows):
        order = np.argsort(-sims[r])[:k]
        for j in order:
            if not np.isfinite(sims[r, j]):
                break
            out["album"].append(int(i))
            out["to"].append(int(rows[j]))
            out["score"].append(int(round(100 * max(0.0, float(sims[r, j])))))
    return out


def attach(matrix: dict, emb: Embeddings | None = None) -> dict:
    """Add "near" (nearest albums by credit embeddings) and "pull" (each of your albums' nearest among your own, for the
    map's layout) to a built matrix when embeddings are there; the matrix is returned either way."""
    emb = emb if emb is not None else load()
    if emb is None:
        matrix.pop("near", None)
        matrix.pop("pull", None)
        return matrix
    rgs = matrix["albums"]["rg"]
    matrix["near"] = nearest(rgs, emb, artists=artists_of(matrix))
    # for the map's layout: each of your albums' nearest among your own, same artist included (they belong together)
    own = matrix["albums"].get("own") or [1] * len(rgs)
    matrix["pull"] = nearest([rg if o else "" for rg, o in zip(rgs, own)], emb, k=PULL)
    matrix.setdefault("stats", {})["embeddings"] = {"source": emb.source, "albums": len(emb), "dim": emb.dim}
    return matrix
