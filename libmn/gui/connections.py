"""Connections: the listening matrix (matrix.py), drawn as a map."""

from __future__ import annotations

from .. import (
    credits,
    library_index,
    matrix,
    retag,
    tagging,
)
from .jobs import Job


class Connections:
    """Mixed into App (service.py): Connections; uses its settings, jobs, lock and broadcast."""

    def matrix(self) -> dict:
        """The last matrix built, with each of your albums matched to its folder by its MusicBrainz IDs (so the map
        can show its cover and play it); {"built": False} before the first build."""
        lib = self.settings.library_path
        base = {"building": self._matrix_job, "library_ok": bool(lib and lib.is_dir())}
        try:
            data = matrix.read()
        except (OSError, ValueError):
            return {**base, "built": False}
        self._ensure_library()
        folders: dict = {}
        for e in self.library.albums if self.library else []:
            for key in (e.mb_releasegroup_id, e.mb_release_id):
                if key:
                    folders.setdefault(key, e.folder)
        albums = data.get("albums") or {}
        albums["folder"] = [
            folders.get(rg) or folders.get(rel) or ""
            for rg, rel in zip(albums.get("rg", []), albums.get("release", []))
        ]
        return {**base, **data, "built": True}

    def matrix_build(self) -> dict:
        """Build (or bring up to date) the matrix in the background: every album with MusicBrainz tags looked up with
        its credits, plus a few more albums by the people on two or more of yours. Answers are cached, so only new
        albums cost lookups. A "matrix" event follows when it is done."""
        root = self._library()
        with self._lock:
            if self._matrix_job:
                return {"job_id": self._matrix_job}

            def run(job: Job):
                from ..listenbrainz import LBClient

                try:
                    index = library_index.scan(root, cancel=job.cancelled)
                    emb = credits.load()
                    data = matrix.build(
                        index, self.mb, LBClient(), progress=self.jobs.progress(job), cancel=job.cancelled, emb=emb
                    )
                    matrix.write(credits.attach(data, emb))
                    return data["stats"]
                finally:
                    with self._lock:
                        self._matrix_job = None
                    self.broadcast({"type": "matrix"})

            self._matrix_job = self.jobs.submit("matrix", "build Connections", run).id
            return {"job_id": self._matrix_job}

    def link(self):
        if self._link is None:
            from .phonelink import PhoneLink

            self._link = PhoneLink(
                self.broadcast,
                root=self._library,
                colours=self._chosen_colours,
                library=self._phone_library,
                want=self.phone_want,
                cover=lambda folder: self.library_cover(folder=folder, thumb=True),
                plays_changed=self._phone_plays_changed,
                custom=self._phone_custom,
            )
        return self._link

    def _phone_custom(self, folders: list) -> tuple:
        """Offer each album's custom tags from its first song, cached while that file is unchanged."""
        cats = self.settings.custom_tags or []
        keys = tuple(c["key"] for c in cats)
        out: dict = {}
        if not keys:
            return [], out
        cache = self.__dict__.setdefault("_custom_cache", {})
        for folder in folders:
            try:
                path = self._album_dir(folder)
                files = retag.album_files(path)[0]
                if not files:
                    continue
                first = path / files[0]
                stamp = (str(first), first.stat().st_mtime_ns, keys)
                if cache.get(folder, (None,))[0] != stamp:
                    tags = tagging.file_tags(first, keys)
                    cache[folder] = (stamp, {k: tagging.shown(k, tags[k]) for k in keys if tags.get(k)})
                if cache[folder][1]:
                    out[folder] = cache[folder][1]
            except Exception:  # an album away or unreadable: sent without them
                continue
        return [{"name": c["name"], "key": c["key"], "options": c["options"]} for c in cats], out
