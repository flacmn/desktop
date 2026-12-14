"""What the Health check offers to do about a finding: pressing info, confirming a match, renaming, merging, same file twice, and Organize files."""

from __future__ import annotations

import time
from pathlib import Path, PurePosixPath

from .. import folders as music_folders
from .. import (
    health,
    integrity,
    library_index,
    organize,
    phonesync,
    retag,
    samefiles,
    tagging,
)
from .. import (
    musicbrainz as mb,
)
from ..events import check
from .errors import NotFound
from .jobs import Job


class HealthFixes:
    """Mixed into App (service.py): the Health check's fixes; uses its settings, jobs, lock and broadcast."""

    def album_pressings(self, folder: str) -> dict:
        """The pressings of the album's release group (a job), those with as many tracks as the album first. An album
        not matched to MusicBrainz yet has none to offer ("needs_match")."""
        path = self._album_dir(folder)

        def run(job: Job):
            meta, _ = retag.read_album(path)
            if not meta.mb_releasegroup_id:
                return {"folder": folder, "needs_match": True, "pressings": []}
            total, out = len(meta.tracks), []
            for r in self.mb.group_pressings(meta.mb_releasegroup_id):
                label, catno = mb._label(r)
                tracks = sum(m.get("track-count") or 0 for m in r.get("media", []))
                out.append(
                    {
                        "release_id": r.get("id", ""),
                        "title": r.get("title", ""),
                        "date": r.get("date", ""),
                        "country": r.get("country", ""),
                        "formats": mb.format_summary(r),
                        "label": label,
                        "catalog": catno,
                        "barcode": r.get("barcode") or "",
                        "status": r.get("status") or "",
                        "tracks": tracks,
                        "same_tracks": tracks == total,
                    }
                )
            out.sort(key=lambda x: (not x["same_tracks"], x["date"] or "9999"))
            return {"folder": folder, "needs_match": False, "pressings": out, "tracks": total}

        return {"job_id": self.jobs.submit("pressings", f"pressings of {folder}", run).id}

    def album_pressing_use(self, folder: str, release_id: str) -> dict:
        """Write which pressing the album is: its label, catalogue number and release ID, and each track's release-track
        ID when the track counts agree. Nothing else changes."""
        meta, _ = retag.read_album(self._album_dir(folder))
        release = self.mb.release(release_id)
        new = retag.meta_from_dict(meta.to_dict())
        label, catno = mb._label(release)
        new.label, new.catalog = label or new.label, catno or new.catalog
        new.mb_release_id = release.get("id", release_id)
        new.mb_releasegroup_id = (release.get("release-group") or {}).get("id", "") or new.mb_releasegroup_id
        flat = [t for disc in mb.release_tracks(release) for t in disc]
        if len(flat) == len(new.tracks):
            for t, (_title, _secs, track_id, rec_id, _artist) in zip(
                sorted(new.tracks, key=lambda t: (t.disc, t.track)), flat
            ):
                t.mb_track_id, t.mb_recording_id = track_id, t.mb_recording_id or rec_id
        return self.album_tags_save(folder, new.to_dict(), label="pressing info")

    def health_confirm_preview(self, items: list) -> dict:
        """Confirm all, before anything is written (a job): for each [{"folder", "release_id"}] the tags it would have
        and what changes, to be looked over and then saved with health_confirm."""

        def run(job: Job):
            emit, out = self.jobs.progress(job), []
            for i, it in enumerate(items, 1):
                check(job.cancelled)
                emit({"stage": "preview", "index": i, "total": len(items), "folder": it["folder"]})
                try:
                    p = self.album_tags_apply(it["folder"], it["release_id"], bool(it.get("only_empty")))
                    out.append({"folder": it["folder"], "release_id": it["release_id"], **p})
                except (mb.MBError, retag.RetagError, NotFound, OSError) as exc:
                    out.append({"folder": it["folder"], "release_id": it["release_id"], "error": str(exc)})
            return {"items": out}

        return {"job_id": self.jobs.submit("confirm-preview", f"review {len(items)} MusicBrainz matches", run).id}

    def health_confirm(self, items: list) -> dict:
        """Save many matches already looked over (a job): [{"folder", "meta", "kept"?}], each as its preview gave it,
        one album after another, each one's save kept for Undo."""

        def run(job: Job):
            emit, saved, failed = self.jobs.progress(job), [], []
            for i, it in enumerate(items, 1):
                check(job.cancelled)
                emit({"stage": "confirm", "index": i, "total": len(items), "folder": it["folder"]})
                if not isinstance(it.get("meta"), dict):
                    failed.append(f"{it['folder']}: not reviewed, so not saved")
                    continue
                try:
                    r = self.album_tags_save(it["folder"], it["meta"], kept=it.get("kept"), label="MusicBrainz match")
                    saved.append({"folder": it["folder"], "undo": r["undo"]})
                except (retag.RetagError, NotFound, OSError) as exc:
                    failed.append(f"{it['folder']}: {exc}")
            return {"saved": [x["folder"] for x in saved], "undo": saved, "failed": failed}

        return {"job_id": self.jobs.submit("confirm", f"save {len(items)} MusicBrainz matches", run).id}

    def health_confirm_undo(self, items: list) -> dict:
        """Undo a Confirm all: [{"folder", "undo"}] as health_confirm gave them."""
        done, failed = [], []
        for it in items:
            try:
                r = self.album_tags_undo(it["folder"], it.get("undo") or "")
                done.append(it["folder"])
                failed += [f"{it['folder']}: {f}" for f in r["failures"]]
            except (retag.RetagError, NotFound, OSError) as exc:
                failed.append(f"{it['folder']}: {exc}")
        return {"undone": done, "failed": failed}

    def _health_entry(self, folder: str) -> health.AlbumHealth:
        entry = self.health_index.get(folder) if self.health_index is not None else None
        entry = entry or self.album_checks.get(folder)
        if entry is None:
            raise NotFound(f"no health check of {folder!r}: run the check first")
        return entry

    def _health_refresh(self, folder: str, gone: tuple = ()) -> None:
        """Check one album again after a fix (and forget any albums merged away), keeping the rest of the report."""
        self._load_saved_health()
        if self.health_index is None:
            if folder in self.album_checks:
                try:
                    self.album_checks[folder] = health.check_one(self._library(), folder, self.mb)
                except health.HealthError:
                    self.album_checks.pop(folder, None)
                self.broadcast({"type": "health"})
            return
        root = self._library()
        self.health_index.albums = [a for a in self.health_index.albums if a.folder not in gone]
        try:
            fresh = health.check_one(
                root,
                folder,
                self.mb if self.health_index.mb_tags else None,
                search_untagged=self.health_index.musicbrainz,
            )
        except health.HealthError:
            fresh = None
            self.health_index.albums = [a for a in self.health_index.albums if a.folder != folder]
            gone = (*gone, folder)
        else:
            self.health_index.albums = [fresh if a.folder == folder else a for a in self.health_index.albums]
        health.mark_duplicates(self.health_index)
        self._save_health()
        self.library = None  # the music folder changed: read again on next use
        self.broadcast({"type": "health"})

    def health_album(self, folder: str) -> dict:
        entry = self._health_entry(folder)
        out = entry.to_dict(tracks=True)
        out["tracks"] = health.sorted_tracks(entry)
        out["cover"] = (
            f"{folder}/{entry.cover_file}" if entry.cover_file else self._folder_cover(self._library(), folder)
        )
        return out

    def health_rename_misnamed(self, folders: list) -> dict:
        """Give the misnamed files in these album folders their real extension (Tools › Health check, by problem:
        "Rename to .mp3"); playlists, plays and the report follow, as after Organize files. Undo with
        `health_rename_undo` and the answer's `renamed`."""
        self._main_only(folders, "Rename")
        root = self._library()
        self.jobs.guard("rename the files")
        with self._lock:
            result = health.fix_misnamed(root, list(folders))
            self._renamed(root, result["renamed"])
        return result

    def health_rename_undo(self, renamed: list) -> dict:
        root = self._library()
        self.jobs.guard("undo the rename")
        with self._lock:
            result = health.undo_misnamed(root, [list(x) for x in renamed])
            self._renamed(root, result["renamed"])
        return result

    def _renamed(self, root: Path, pairs: list) -> None:
        """After a rename: the damage check's report forgets the old names, and the rest follows as after a move."""
        if not pairs:
            return
        gone = {a for a, _ in pairs}
        report = integrity.load(root)
        if report and report.get("misnamed"):
            report["misnamed"] = [
                x
                for x in report["misnamed"]
                if PurePosixPath(x.get("folder", ""), x.get("file", "")).as_posix() not in gone
            ]
            integrity.save(report, root)
        self._organized(root, [tuple(p) for p in pairs])

    def health_merge_plan(self, folders: list) -> dict:
        self._main_only(folders, "Merge")
        return health.plan_merge(self._library(), folders)

    def health_merge(self, folders: list, token: str) -> dict:
        self._main_only(folders, "Merge")
        root = self._library()

        def run(job: Job):
            result = health.apply_merge(root, folders, token, progress=self.jobs.progress(job))
            # playlists and plays follow the songs moved; the folders touched are checked again (as after Organize);
            # the journal is Undo's (organize.undo, POST /api/organize/undo)
            with self._lock:
                self._organized(root, result["moved"] + [[a, a] for a, _ in result["trashed"]])
            return result

        return {"job_id": self.jobs.submit("health-merge", f"merge {len(folders)} folder(s)", run).id}

    def health_same_files_plan(self) -> dict:
        cache = self._samefiles_cache()
        if cache is None:
            raise ValueError("choose a library folder in Settings first")
        return samefiles.plan(self._library(), cache, skip_folders=self._approved())

    def health_same_files(self, token: str) -> dict:
        """Move the extra copies the plan listed to the Trash (a job); its journal is Undo's (organize.undo, POST
        /api/organize/undo), as a merge's is."""
        root, cache = self._library(), self._samefiles_cache()
        skip = self._approved()

        def run(job: Job):
            result = samefiles.apply(root, cache, token, skip_folders=skip, progress=self.jobs.progress(job))
            with self._lock:
                self._organized(root, [[a, a] for a, _ in result["trashed"]])
            return result

        return {"job_id": self.jobs.submit("same-files", "move extra copies to the Trash", run).id}

    def organize_pool(self) -> dict:
        """Read the songs not in the layout, with their tags and where each could go (a job)."""
        root = self._library()

        def run(job: Job):
            return organize.pool(root, progress=self.jobs.progress(job), cancel=job.cancelled)

        return {"job_id": self.jobs.submit("organize", "read the songs to organize", run, quiet=True).id}

    def organize_plan(self, assignments: list, rename: bool | None = None) -> dict:
        rename = self.settings.sort_names if rename is None else rename
        return organize.plan(self._library(), assignments, rename=rename)

    def organize_apply(self, assignments: list, token: str, rename: bool | None = None) -> dict:
        root = self._library()
        self.jobs.guard("move files")
        rename = self.settings.sort_names if rename is None else rename
        with self._lock:
            result = organize.apply(root, assignments, token, rename=rename)
            self._organized(root, result["moved"])
        return result

    def organize_undo(self, journal: str) -> dict:
        root = self._library()
        self.jobs.guard("undo the sort")
        with self._lock:
            result = organize.undo(root, journal)
            self._organized(root, result["moved"])
        return result

    def organize_history(self) -> dict:
        root = str(self._library())
        return {"organizes": [x for x in organize.history() if x["root"] == root]}

    def _organized(self, root: Path, moved: list) -> None:
        """After songs moved: playlists, plays and On my phone follow them (an album on the phone keeps its folder
        there, so the phone copies nothing again), and the library and its check are read again. A move to or from
        the Trash (a merge, or its Undo) counts only by its end in the music folder."""
        moved = [
            [a if not Path(a).is_absolute() else b, b if not Path(b).is_absolute() else a]
            for a, b in moved
            if not (Path(a).is_absolute() and Path(b).is_absolute())
        ]
        songs = organize.renamed(moved)
        if songs:

            def follow(lists):
                for p in lists:
                    p.tracks = [songs.get(t, t) for t in p.tracks]
                    p.marks = {songs.get(t, t): m for t, m in p.marks.items()}

            self.playlists._change(follow)
            plays = phonesync.Plays()
            with phonesync._lock:
                if plays.path.exists():
                    kept = plays.all()
                    phonesync._write(
                        plays.path, {"version": 1, "plays": [[songs.get(t, t), at, dev] for t, at, dev in kept]}
                    )
            # an album folder whose songs all went to one place: On my phone (and a playlist's cover) goes with it
            by_folder: dict = {}
            for a, b in songs.items():
                by_folder.setdefault(str(PurePosixPath(a).parent), set()).add(str(PurePosixPath(b).parent))
            gone = {a: next(iter(b)) for a, b in by_folder.items() if len(b) == 1 and not (root / a).is_dir()}
            if gone:

                def carry(data):
                    for a, b in gone.items():
                        if a in data["albums"] and b not in data["albums"]:
                            data["albums"][b] = data["albums"].pop(a)

                (self._link.on_phone if self._link is not None else phonesync.OnPhone())._change(carry)

                def covers(lists):
                    for p in lists:
                        if p.cover.get("album") in gone:
                            p.cover = {"album": gone[p.cover["album"]]}

                self.playlists._change(covers)
        self.library = None
        self._load_saved_health()
        if self.health_index is not None:  # the albums the moves touched are checked again, the rest kept

            def album(rel: str) -> str:  # a song's album folder: its own, or the one above a disc folder
                d = (root / rel).parent
                if (
                    d != root
                    and tagging.DISC_DIR.search(d.name)
                    and d.parent != root
                    and not library_index._audio_files(d.parent)
                ):
                    d = d.parent
                return d.relative_to(root).as_posix()

            def has_songs(f: str) -> bool:  # an "Also read" folder's album too ("@<id>/...")
                where = music_folders.join(root, f)
                return where.is_dir() and bool(library_index.album_files(where, music_folders.locate(root, f)[0]))

            touched = {album(x) for pair in moved for x in pair}
            fresh = {}
            for folder in sorted(f for f in touched if has_songs(f)):
                try:
                    fresh[folder] = health.check_one(root, folder)
                except health.HealthError:
                    pass
            kept = [a for a in self.health_index.albums if a.folder not in fresh and has_songs(a.folder)]
            self.health_index.albums = sorted(
                kept + list(fresh.values()), key=lambda a: (a.artist.casefold(), a.year, a.album.casefold())
            )
            self.health_index.checked_at = time.time()  # the moved folders were checked now
            health.mark_duplicates(self.health_index)
            self._save_health()
            self.broadcast({"type": "health"})
        self.library_scan()
        self.broadcast({"type": "library"})
