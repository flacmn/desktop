"""Connections' API, added to flacmn desktop's server (gui/server.py create_app's `extend`), and its page's files at
/connectionslab/. It reads the matrix the desktop app builds (Connections' Build, or `libmn matrix`) and the credit
embeddings, read once in the background (about a minute and 1.5 GB for the full file).

    GET  /api/connlab/state                         -> {"matrix", "owned": [...], "embeddings": "loading"|"ready"|"none",
                                                        "credits": "ready"|"none"}
    GET  /api/connlab/album?a=&role=&deep=&others=        -> {"album", "credits", "counts", "rows": [...]}
    POST /api/connlab/proximity {"a", "from", "kind"} -> {"job_id"}; result {"rows", "deep", "next"}  (from: a rank)
    GET  /api/connlab/links?rg=&artist=&title=      -> {"links": [{"site", "url"}], "search"}  where to get it, kept
                                                       in connections-shops.json once found
    GET  /api/connlab/sync                          -> {"folder", "new", "gone", "unmatched", "job"}  how the music
                                                       folder differs from the albums Connections has
    POST /api/connlab/build                         -> {"job_id"}  your albums looked up with their credits, into
                                                       connections-lab-matrix.json.gz in the data folder (one at a
                                                       time: a second ask gets the running job)
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from fastapi import Body
from fastapi.staticfiles import StaticFiles

from .. import credits, creditsfile, matrix, paths
from . import albumcredits, covers as covers_mod, engine, shops

STATIC = Path(__file__).resolve().parent / "static"
PAGE = STATIC / "index.html"
SHOPS = "connections-shops.json"  # each album's shop links, kept once found


LAB_MATRIX = "connections-lab-matrix.json.gz"
STARTED_OVER = "connections-started-over"  # after Start over, only Add albums' own matrix is read


def lab_matrix_path() -> Path:
    return paths.data_dir() / LAB_MATRIX


def matrix_path() -> Path:
    """The matrix to read: the one this app built from your music folder (Add albums) when it's newer than the one
    given (--matrix, else the desktop's)."""
    env = os.environ.get("LIBMN_CONNECTIONS_MATRIX")
    mine = lab_matrix_path()
    if not env and (paths.data_dir() / STARTED_OVER).is_file():
        return mine
    given = Path(env).expanduser() if env else matrix.default_path()
    try:
        if mine.is_file() and (not given.is_file() or mine.stat().st_mtime >= given.stat().st_mtime):
            return mine
    except OSError:
        pass
    return given


class Holder:
    """The lab, made once from the matrix, and the embeddings read in the background and handed to it when ready."""

    def __init__(self, core):
        self.core = core
        self.lab = None
        self.problem = ""
        self.embeddings = "none"
        self.embeddings_error = ""
        self.credits_state, self.credits_error = "none", ""
        self._lock = threading.Lock()
        self._space = None
        self.root = None  # the music folder your albums were matched to

    def get(self):
        with self._lock:
            if self.lab is not None or self.problem:
                return self.lab
            try:
                data = matrix.read(matrix_path())
            except (OSError, ValueError):
                self.problem = "no-matrix"
                return None
            self.root = getattr(self.core.settings, "library_path", None)
            data["albums"]["folder"], data["albums"]["colour"] = self._folders(data["albums"])
            # no Hide any more: connections-hidden.json is kept but not read
            self.lab = engine.Lab(data, mb=getattr(self.core, "mb", None), hidden=set(), credits=self._album_credits())
            if self._space is not None:  # read once: a new music folder or matrix doesn't read it again
                self.lab.space, self.lab._rows = self._space, None
            else:
                self._start_embeddings()
            return self.lab

    def reset(self) -> None:
        """Read the matrix and your albums' folders again (a new music folder, or albums added); the embeddings stay."""
        with self._lock:
            self.lab, self.problem = None, ""

    def _album_credits(self):
        """album-credits.sqlite when there is one (Proximity then needs no MusicBrainz lookups)."""
        try:
            found = albumcredits.load()
        except Exception as exc:  # an unreadable or older file: MusicBrainz as before
            self.credits_error = str(exc)
            return None
        self.credits_state = "ready" if found is not None else "none"
        return found

    def _folders(self, albums: dict) -> tuple:
        """Each of your albums' folder and colour (the one chosen on the desktop, else its cover's), by its
        MusicBrainz IDs, so the page can show its cover and wash its band."""
        found: dict = {}
        try:
            self.core._ensure_library()
            chosen = self.core._chosen_colours()
            for e in self.core.library.albums if self.core.library else []:
                for key in (e.mb_releasegroup_id, e.mb_release_id):
                    if key:
                        found.setdefault(key, (e.folder, chosen.get(e.folder) or e.colour or ""))
        except Exception:  # no music folder: no covers or colours, the rest works
            pass
        pairs = [
            found.get(rg) or found.get(rel) or ("", "")
            for rg, rel in zip(albums.get("rg", []), albums.get("release", []))
        ]
        return [f for f, _ in pairs], [c for _, c in pairs]

    def _start_embeddings(self) -> None:
        path = credits.default_path()
        if not path.is_file():
            self.embeddings = "none"
            return
        self.embeddings = "loading"

        def run():
            try:
                space = engine.load_space(path)
            except Exception as exc:  # an unreadable file: the rest works without it
                self.embeddings, self.embeddings_error = "none", str(exc)
                return
            with self._lock:
                self._space = space
                if self.lab is not None:
                    self.lab.space, self.lab._rows = space, None
                self.embeddings = "ready" if space is not None else "none"
            self.core.broadcast({"type": "connlab", "embeddings": self.embeddings})

        threading.Thread(target=run, name="connlab-embeddings", daemon=True).start()


def extend(api, core) -> None:
    holder = Holder(core)
    api.state.connlab = holder
    covers = covers_mod.Covers()

    def warm_rows(rows) -> None:
        """Covers of the albums listed that you don't own, fetched ahead (covers.py)."""
        covers.warm([r.get("rg") for r in rows or [] if isinstance(r, dict) and not r.get("folder")])

    def own_thumb(folder: str) -> None:
        core.library_cover("", folder, True, 0)

    # an album you don't own: its Cover Art Archive cover, kept on disk once fetched
    @api.get("/api/connlab/cover")
    def cover(rg: str):
        from fastapi import Response

        data = covers.get(rg)
        if data is None:
            return Response(status_code=404)
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "max-age=31536000"})

    @api.get("/api/connlab/state")
    def state():
        lab = holder.get()
        if lab is not None and hasattr(core, "library_cover"):  # your albums' thumbnails made ahead
            covers.warm_own(own_thumb, [o.get("folder") for o in lab.owned() if o.get("folder")])
        return {
            "matrix": lab is not None,
            "problem": holder.problem,
            "path": str(matrix_path()),
            "built": (lab.m.get("built") if lab else ""),
            "owned": lab.owned() if lab else [],
            "roles": lab.roles if lab else [],
            "embeddings": holder.embeddings,
            "credits": holder.credits_state,
            "embeddings_error": holder.embeddings_error,
            "embeddings_path": str(credits.default_path()),
            "hidden": sorted(lab.hidden) if lab else [],
        }

    # Add albums: the music folder's albums looked up on MusicBrainz with everyone credited on them (as the desktop's
    # Connections build, without its suggestions), written to this app's own matrix file, then read. Every answer
    # fetched is kept for good (keep=True), so a second Add albums asks MusicBrainz only about albums (and people)
    # new to the folder; the rest is read from the disk cache.
    clients: dict = {}

    def build_clients():
        if not clients:
            from ..listenbrainz import LBClient
            from ..musicbrainz import MBClient

            clients["mb"], clients["lb"] = MBClient(keep=True), LBClient(keep=True)
        return clients["mb"], clients["lb"]

    def known_albums() -> set:
        """The release and release group IDs already in this app's matrix."""
        try:
            old = matrix.read(lab_matrix_path())
        except Exception:
            return set()
        cols = old.get("albums") or {}
        own = cols.get("own") or []
        ids = set()
        for i, rg in enumerate(cols.get("rg") or []):
            if i < len(own) and own[i]:
                ids.add(rg)
                rel = (cols.get("release") or [""] * (i + 1))[i]
                if rel:
                    ids.add(rel)
        return ids

    # Connections follows the music folder: the page asks how the folder differs from the albums it has and, when it
    # does, starts the build itself. A Settings change of folder rematches your albums' covers at once.
    owned_cache: dict = {}

    def owned_ids() -> list:
        """(release group, release) of each album marked yours in the matrix read, kept while the file is unchanged."""
        p = matrix_path()
        try:
            key = (str(p), p.stat().st_mtime)
        except OSError:
            return []
        if owned_cache.get("key") != key:
            try:
                cols = matrix.read(p).get("albums") or {}
            except Exception:
                cols = {}
            own, rgs = cols.get("own") or [], cols.get("rg") or []
            rels = cols.get("release") or [""] * len(rgs)
            owned_cache.update(
                key=key,
                ids=[(rg, rels[i] if i < len(rels) else "") for i, rg in enumerate(rgs) if i < len(own) and own[i]],
            )
        return owned_cache["ids"]

    build_job: dict = {}

    def running_build():
        j = core.jobs.get(build_job.get("id", "")) if build_job.get("id") else None
        return j if j is not None and j.state in ("queued", "running") else None

    @api.get("/api/connlab/sync")
    def sync():
        root = core.settings.library_path
        if holder.root is not None and root != holder.root:
            holder.reset()
        j = running_build()
        out = {"folder": str(root) if root else "", "new": 0, "gone": 0, "unmatched": 0, "job": j.id if j else None}
        if not root or not root.is_dir():
            return out
        core._ensure_library()
        albums = core.library.albums if core.library else []
        have = owned_ids()
        mine = {x for pair in have for x in pair if x}
        in_folder = set()
        for e in albums:
            ids = {e.mb_release_id, e.mb_releasegroup_id} - {"", None}
            if not ids:
                out["unmatched"] += 1
                continue
            in_folder |= ids
            if not ids & mine:
                out["new"] += 1
        out["gone"] = sum(1 for rg, rel in have if rg not in in_folder and (not rel or rel not in in_folder))
        return out

    @api.post("/api/connlab/build")
    def build():
        root = core._library()
        j = running_build()
        if j is not None:
            return {"job_id": j.id}

        def run(job):
            from .. import library_index

            mb, lb = build_clients()
            known = known_albums()
            index = library_index.scan(root, cancel=job.cancelled)
            new = sum(
                1
                for e in index.albums
                if (e.mb_release_id or e.mb_releasegroup_id)
                and not ({e.mb_release_id, e.mb_releasegroup_id} - {""}) & known
            )
            data = matrix.build(index, mb, lb, progress=core.jobs.progress(job), cancel=job.cancelled)
            if job.cancelled():
                return {"stopped": True}
            matrix.write(data, lab_matrix_path())
            holder.reset()
            return {**data.get("stats", {}), "new": new}

        j = core.jobs.submit("connlab-build", "find your albums' credits", run)
        build_job["id"] = j.id
        return {"job_id": j.id}

    def auto(stop: threading.Event, first: float = 5.0, every: float = 60.0) -> None:
        """Connections keeps up with the music folder by itself, without its page open: once the albums are read, new
        albums are looked up (the build) and the lab and embeddings are read, every minute while the app runs."""
        wait = first
        while not stop.wait(wait):
            wait = every
            try:
                root = core.settings.library_path
                if not root or not root.is_dir():
                    continue
                core._ensure_library()
                if core.library is None:
                    continue
                s = sync()
                if not s["job"] and (s["new"] or s["gone"]):
                    build()
                elif not s["job"] and matrix_path().is_file():
                    holder.get()  # the lab and the embeddings, ready before the page is opened
            except Exception:  # a drive going away mid-look: tried again next time
                pass

    def start(first: float = 5.0) -> threading.Event:
        stop = threading.Event()
        threading.Thread(target=auto, args=(stop, first), name="connlab-auto", daemon=True).start()
        return stop

    api.state.connlab_start = start

    def keep_beside(lab, a: int) -> None:
        """One of your albums: its credits kept beside it too, for the desktop's Credits button (creditsfile.py), so an
        album matched before that existed gets the file when it's opened here."""
        if not lab.own[a] or not lab.folder[a] or not hasattr(core, "_library"):
            return
        try:
            creditsfile.write(core._library() / lab.folder[a], lab.rg[a], lab.release[a], lab.credit_triples(a))
        except Exception:  # the file is a convenience; the album opens without it
            pass

    @api.get("/api/connlab/album")
    def album(a: int, role: str = "", deep: bool = False, others: bool = False):
        lab = holder.get()
        if lab is None or not 0 <= a < len(lab.rg):
            raise ValueError("no such album")
        keep_beside(lab, a)
        rows = lab.connections(a, role, deep, others, ranked=False)
        warm_rows(rows)
        return {
            "album": lab.album(a),
            "credits": lab.album_credits(a),
            "counts": lab.counts(a, deep, others),
            "rows": rows,
            "embeddings": holder.embeddings,
            "in_embeddings": lab.row(a) is not None,
        }

    @api.post("/api/connlab/proximity")
    def proximity(body: dict = Body(...)):
        lab = holder.get()
        a, band, start = int(body.get("a", -1)), str(body.get("band", "")), max(0, int(body.get("from", 0) or 0))
        kind = body.get("kind") if body.get("kind") in ("rows", "deep") else ""
        if lab is None or not 0 <= a < len(lab.rg):
            raise ValueError("no such album")

        def run(job):
            got = lab.proximity(
                a,
                band,
                progress=core.jobs.progress(job),
                cancel=job.cancelled,
                start=start,
                kind=kind,
                want=engine.DEEP_WANT,
            )
            if isinstance(got, dict):
                warm_rows((got.get("rows") or []) + (got.get("deep") or []))
            return got

        return {"job_id": core.jobs.submit("connlab", f"find albums near {lab.title[a]}", run).id}

    # shop links kept for good once found: connections-shops.json in the data folder, by release group; an answer from a
    # busy MusicBrainz isn't kept
    shops_kept: dict = {}
    shops_lock = threading.Lock()

    def shops_file() -> Path:
        return paths.data_dir() / SHOPS

    def read_shops() -> dict:
        if not shops_kept:
            try:
                got = json.loads(shops_file().read_text(encoding="utf-8"))
                shops_kept.update(got if isinstance(got, dict) else {})
            except (OSError, ValueError):
                pass
            shops_kept.setdefault("", None)  # read once, even when there's no file
        return shops_kept

    @api.get("/api/connlab/links")
    def links(rg: str = "", artist: str = "", title: str = ""):
        with shops_lock:
            kept = read_shops().get(rg) if rg else None
        if kept:
            return kept
        got = shops.links(getattr(core, "mb", None), rg, artist, title)
        if rg and not got.get("problem"):
            with shops_lock:
                read_shops()[rg] = got
                data = {k: v for k, v in shops_kept.items() if k}
                try:
                    f = shops_file()
                    f.parent.mkdir(parents=True, exist_ok=True)
                    tmp = f.with_name(f.name + ".tmp")
                    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, f)
                except OSError:
                    pass
        return got

    api.mount("/connectionslab", StaticFiles(directory=STATIC), name="connectionslab")
