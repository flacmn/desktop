"""The window's side of the cleaning tools (Health check's Clean up and Inbox): App's methods for them, as a mixin.

Clean up, across the library: name the songs from their tags (organize.rename_plan, undone as an organize is), tidy
the tags (tidy.py, with its own Undo), write ReplayGain (loudness.py) and check CD rips against the CUETools database
(cdcheck.py). The Inbox (inbox.py): albums arriving from Add music › Files or a watched folder, looked over in the
background one at a time, then filed when the user says.
"""

from __future__ import annotations

from pathlib import Path

from .. import cdcheck, inbox, library_index, loudness, organize, tidy
from ..events import Cancelled
from .jobs import Job


class Cleaning:
    """Mixed into App (service.py): uses its settings, jobs, MusicBrainz client, lock and broadcast."""

    # ---- naming the songs --------------------------------------------------------------------------------------
    def rename_look(self) -> dict:
        root = self._library()

        def run(job: Job):
            return organize.rename_plan(root, progress=self.jobs.progress(job), cancel=job.cancelled)

        return {"job_id": self.jobs.submit("rename", "look at the songs' names", run).id}

    def rename_apply(self, token: str, folders: list | None = None) -> dict:
        """Rename as the look showed; `folders` when the look was stopped part way (only the albums it looked at)."""
        root = self._library()
        self.jobs.guard("rename songs")
        with self._lock:
            result = organize.apply_renames(root, folders or None, token)
            self._organized(root, result["moved"])
        return result

    # ---- tidy tags ---------------------------------------------------------------------------------------------
    def tidy_look(self) -> dict:
        root = self._library()

        def run(job: Job):
            found = tidy.scan(root, mb_client=self.mb, progress=self.jobs.progress(job), cancel=job.cancelled)
            self._tidy_found = (str(root), found["changes"])
            return summarise_tidy(found)

        return {"job_id": self.jobs.submit("tidy", "look over the tags", run).id}

    def tidy_apply(self, rules: list) -> dict:
        root = self._library()
        found = getattr(self, "_tidy_found", None)
        if not found or found[0] != str(root):
            raise ValueError("look over the tags first")
        chosen = [c for c in found[1] if c["rule"] in set(rules)]
        if not chosen:
            raise ValueError("choose at least one kind of fix")

        def run(job: Job):
            try:
                return tidy.apply(root, chosen, progress=self.jobs.progress(job), cancel=job.cancelled)
            finally:
                self._tidy_found = None
                self._cleaned()

        return {"job_id": self.jobs.submit("tidy", f"tidy {len(chosen)} tags", run).id}

    def tidy_history(self) -> dict:
        return {"tidies": tidy.history(self._library())}

    def tidy_undo(self, journal: str) -> dict:
        root = self._library()
        self.jobs.guard("undo the tidy")
        try:
            return tidy.undo(root, journal)
        finally:
            self._cleaned()

    # ---- loudness ----------------------------------------------------------------------------------------------
    def loudness_run(self, again: bool = False, folders: list | None = None) -> dict:
        """Measure every album without ReplayGain (with `again`, every album) and write its tags, in the background.
        With `folders` (Health check's No ReplayGain line, "Even loudness for all"), those albums only, each measured
        whatever tags it has; the report's line forgets them as they're written."""
        root = self._library()
        with self._lock:
            if getattr(self, "_loudness_job", None):
                return {"job_id": self._loudness_job}

            def run(job: Job):
                emit = self.jobs.progress(job)
                albums = (
                    list(dict.fromkeys(folders))
                    if folders is not None
                    else [f"{a['name']}/{n}" for a in organize.layout(root) for n in a["albums"]]
                )
                done, skipped, failed, stopped = 0, 0, [], False
                try:
                    for i, rel in enumerate(albums, 1):
                        if job.cancelled():  # stop between albums: those measured keep their tags
                            stopped = True
                            break
                        emit({"stage": "loudness", "step": "album", "index": i, "total": len(albums), "folder": rel})
                        where = (root / rel).resolve()
                        if not where.is_relative_to(root) or not where.is_dir():
                            failed.append({"folder": rel, "reason": "not in the music folder"})
                            continue
                        files = library_index.album_files(where)
                        if not again and folders is None and loudness.has_gain(files):
                            skipped += 1
                            continue
                        try:
                            loudness.album(files, cancel=job.cancelled)
                            done += 1
                            self._gain_written(rel)
                        except Cancelled:  # stopped inside an album: its tags weren't written
                            stopped = True
                            break
                        except loudness.LoudnessError as exc:
                            failed.append({"folder": rel, "reason": str(exc)})
                finally:
                    with self._lock:
                        self._loudness_job = None
                    if done:
                        self._cleaned()
                return {"albums": len(albums), "measured": done, "had": skipped, "failed": failed, "stopped": stopped}

            self._loudness_job = self.jobs.submit("loudness", "measure loudness", run).id
            return {"job_id": self._loudness_job}

    def _gain_written(self, folder: str) -> None:
        """Health check's report learns that an album's songs carry ReplayGain now (its No ReplayGain line), without
        reading the album again."""
        with self._lock:
            entry = self.health_index.get(folder) if getattr(self, "health_index", None) is not None else None
            if entry is None:
                return
            for t in entry.tracks:
                if t.get("replaygain") is False:
                    t["replaygain"] = True
            self._save_health()
        self.broadcast({"type": "health"})

    # ---- CD rips against the CUETools database -----------------------------------------------------------------
    def cdcheck_run(self) -> dict:
        """Check every album that could be a CD rip and has no source yet against the CUETools database."""
        root = self._library()

        def run(job: Job):
            emit = self.jobs.progress(job)
            albums = [f"{a['name']}/{n}" for a in organize.layout(root) for n in a["albums"]]
            out = {
                "albums": 0,
                "match": [],
                "no-match": [],
                "unknown": 0,
                "not-cd": 0,
                "had": 0,
                "stopped": False,
                "total": len(albums),
            }
            for i, rel in enumerate(albums, 1):
                if job.cancelled():  # stop between albums: the ones checked keep their result
                    out["stopped"] = True
                    break
                emit({"stage": "cdcheck", "step": "album", "index": i, "total": len(albums), "folder": rel})
                folder = root / rel
                from .. import provenance

                if provenance.quick(folder, []).get("source"):
                    out["had"] += 1
                    continue
                try:
                    r = cdcheck.check_album(folder, cancel=job.cancelled)
                except Cancelled:
                    out["stopped"] = True
                    break
                except ConnectionError as exc:
                    out["error"] = str(exc)
                    break
                out["albums"] += 1
                v = r["verdict"]
                if v in ("match", "no-match"):
                    out[v].append({"folder": rel, "detail": r["detail"], "confidence": r.get("confidence", 0)})
                else:
                    out[v] = out.get(v, 0) + 1
            if out["match"]:
                self._cleaned()
            return out

        return {"job_id": self.jobs.submit("cdcheck", "check CD rips", run).id}

    def _cleaned(self) -> None:
        """After files were rewritten: the library and its check are read again."""
        with self._lock:
            self.library = None
        self.broadcast({"type": "library", "changed": ""})

    # ---- the Inbox ---------------------------------------------------------------------------------------------
    def inbox_list(self) -> dict:
        root = self._library()
        items = inbox.listing(root)
        if any(x.get("state") in ("new",) for x in items):
            self._inbox_prepare_all()
        preparing = getattr(self, "_inbox_job", None)
        job = self.jobs.jobs.get(preparing) if preparing else None
        return {
            "items": items,
            "preparing": preparing,
            "progress": (job.progress or None) if job is not None else None,
        }  # where the look-over is now, for a
        # page opened after it started

    def _inbox_prepare_all(self) -> str | None:
        """Look over every new album in the Inbox, one after another, in the background."""
        root = self._library()
        with self._lock:
            if getattr(self, "_inbox_job", None):
                return self._inbox_job

            def run(job: Job):
                emit, done = self.jobs.progress(job), 0
                try:
                    while True:
                        todo = [x for x in inbox.listing(root) if x.get("state") == "new"]
                        if not todo:
                            break
                        item = todo[0]
                        emit({"stage": "inbox", "step": "album", "folder": item.get("name", ""), "left": len(todo)})
                        try:
                            inbox.prepare(
                                root,
                                item["id"],
                                self.mb,
                                albums=self._inbox_albums(root),
                                progress=emit,
                                cancel=job.cancelled,
                            )
                        except Exception:  # an album that can't be prepared is left for the next look
                            pass
                        done += 1
                        self.broadcast({"type": "inbox"})
                finally:
                    with self._lock:
                        self._inbox_job = None
                    self.broadcast({"type": "inbox"})
                return {"prepared": done}

            self._inbox_job = self.jobs.submit("inbox", "look over new albums", run).id
            return self._inbox_job

    def _inbox_albums(self, root: Path) -> list | None:
        """The library as the window has read it, for the Inbox to find an album it already has; None to read it."""
        lib = self.library
        return lib.albums if lib is not None and Path(lib.root) == Path(root) else None

    def inbox_item(self, item_id: str) -> dict:
        item = inbox.load(item_id)
        if not item:
            raise ValueError("that album isn't waiting to be filed any more")
        return item

    def inbox_use(self, item_id: str, release_id: str) -> dict:
        root = self._library()
        item = self.inbox_item(item_id)
        if release_id:
            return inbox.use(root, item, release_id, self.mb)
        return inbox.drop_proposal(root, item)

    def inbox_file(self, item_id: str, as_it_is: bool = False, replace: bool = False) -> dict:
        """File an album; with `replace`, one the library already has takes the place of the library's copy (which
        goes to the Trash). An album the library has is otherwise refused, and the Inbox says so."""
        root = self._library()
        try:
            with self._lock:
                out = inbox.file_album(root, item_id, as_it_is=as_it_is, replace=replace)
        except inbox.InboxError:
            self.broadcast({"type": "inbox"})  # it may be marked "Already in your library" now
            raise
        self._cleaned()
        self.broadcast({"type": "inbox"})
        return out

    def inbox_file_all(self) -> dict:
        """File every album whose MusicBrainz match is good enough to be proposed."""
        root = self._library()
        filed, problems = [], []
        for item in inbox.listing(root):
            if item.get("state") == "ready" and item.get("proposal") and not item.get("duplicate"):
                try:
                    filed.append(inbox.file_album(root, item["id"])["folder"])
                except (inbox.InboxError, OSError) as exc:
                    problems.append({"name": item.get("name", ""), "reason": str(exc)})
        if filed:
            self._cleaned()
        self.broadcast({"type": "inbox"})
        return {"filed": filed, "problems": problems}

    def inbox_remove(self, item_id: str) -> dict:
        where = inbox.remove(self._library(), item_id)
        self.broadcast({"type": "inbox"})
        return {"trash": where}

    def inbox_again(self, item_id: str) -> dict:
        """Look the album over again (MusicBrainz may know it now)."""
        item = self.inbox_item(item_id)
        item["state"] = "new"
        inbox.save(item)
        return {"job_id": self._inbox_prepare_all()}

    def inbox_cover_upload(self, item_id: str, data: bytes) -> dict:
        """An image chosen on this computer as the Inbox album's cover (inbox.set_cover)."""
        item = inbox.set_cover(item_id, data)
        self.broadcast({"type": "inbox"})
        return item

    def inbox_cover(self, item_id: str) -> Path:
        item = self.inbox_item(item_id)
        cover = item.get("cover") or {}
        root = self._library()
        if cover.get("found") and cover.get("file"):
            p = inbox.meta_dir() / cover["file"]
            if p.is_file():
                return p
        from ..tagging import folder_cover

        p = folder_cover(inbox.folder_of(root, item_id))
        if p is None:
            raise ValueError("no cover")
        return p

    def inbox_import(self, albums: list) -> str:
        """Add music › Files: copy the chosen albums (as import_plan listed them) into the Inbox."""
        root = self._library()

        def run(job: Job):
            emit, done, skipped = self.jobs.progress(job), [], []
            try:
                for i, item in enumerate(albums, 1):
                    emit(
                        {
                            "stage": "import",
                            "step": "album",
                            "index": i,
                            "total": len(albums),
                            "folder": item.get("target", ""),
                        }
                    )
                    name = Path(item.get("src", "")).name or item.get("target", "")
                    try:
                        new = inbox.add_folder(
                            root,
                            Path(item["src"]),
                            name=name,
                            source=item.get("src", ""),
                            progress=emit,
                            cancel=job.cancelled,
                        )
                    except inbox.InboxError as exc:  # the very same files are in the Inbox already
                        skipped.append({"folder": item.get("target", ""), "reason": str(exc)})
                        continue
                    done.append({"id": new["id"], "folder": item.get("target", ""), "files": 0, "damaged": []})
            finally:
                if done:
                    self.broadcast({"type": "inbox"})
                    self._inbox_prepare_all()
            return {"albums": done, "inbox": True, "skipped": skipped}

        return self.jobs.submit("import", f"copy {len(albums)} album(s) to file", run).id


def summarise_tidy(found: dict, examples: int = 40) -> dict:
    """What the window shows of a tidy look: each rule with its count and some of its changes."""
    by_rule: dict = {}
    for c in found["changes"]:
        by_rule.setdefault(c["rule"], []).append(c)
    rules = []
    for r in found["rules"]:
        items = by_rule.get(r["rule"], [])
        rules.append(
            {
                **r,
                "albums": len({c["album"] for c in items}),
                "examples": [
                    {"album": c["album"], "path": c["path"], "key": c["key"], "old": c["old"], "new": c["new"]}
                    for c in items[:examples]
                ],
            }
        )
    return {
        "rules": rules,
        "songs": found["songs"],
        "albums": found["albums"],
        "changes": len(found["changes"]),
        "stopped": bool(found.get("stopped")),
        "total": found.get("total", found["albums"]),
    }
