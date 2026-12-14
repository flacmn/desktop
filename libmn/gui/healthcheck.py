"""Library Health Check: the report, albums approved as they are (Ignore), the music folder's drive watched, and the best MusicBrainz match looked for each album without IDs."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path, PurePosixPath

from .. import folders as music_folders
from .. import (
    health,
    integrity,
    library_index,
    paths,
    retag,
    samefiles,
    volumes,
)
from .. import (
    musicbrainz as mb,
)
from ..events import Cancelled, check
from .errors import NotFound
from .jobs import Job


class HealthCheck:
    """Mixed into App (service.py): the Health check's report; uses its settings, jobs, lock and broadcast."""

    # Missing songs, low quality, missing art and duplicates across the music folder (health.py), and the fixes:
    # merge duplicates (and, with phase 2's cover lookup, save a cover).
    def health_report(self) -> dict:
        self._load_saved_health()
        lib = self.settings.library_path
        job, quiet = self._health_job, self._health_quiet
        out = {
            "root": self.settings.library,
            "checked": self.health_index is not None,
            "running": None if quiet else job,
            "refreshing": job if quiet else None,
            "library_ok": bool(lib and lib.is_dir()),
            "album_checks": sorted(self.album_checks),
            "quality_in_main": health.QUALITY_IN_MAIN,
        }
        damage = integrity.load(lib) if lib else None
        out["damage"] = {
            "running": self._integrity_job,
            **(
                {
                    k: damage.get(k)
                    for k in ("checked_at", "stopped", "checked", "files", "ok", "moved", "rechecked_at", "passed")
                }
                if damage
                else {}
            ),
        }
        if self.health_index is not None:
            report = health.with_verdicts(self.health_index, self._noted_verdicts())
            if not self.settings.quality_check:
                report = health.without_quality_notes(report)  # no quality words anywhere with the check off
            approved = self._approved()
            report, kept = health.set_aside(report, approved)
            out.update(report.to_dict())
            out["approved"] = [a.to_dict() for a in kept]
            self._add_damage(out, damage, approved)
            out["same_files"] = self._same_files_report(lib, approved)
            self._add_same_files(out, lib)
            out["clipping"] = self._clipping_report(approved)
            out["counts"]["approved"] = len(out["approved"])
            # what each finding means and what fixes it, said on the page
            for a in [*out.get("albums", []), *out.get("approved", [])]:
                for f in a.get("findings", []):
                    f.update(health.explain(f))
        out["about"] = health.ABOUT
        return out

    def _same_files_report(self, lib: Path | None, approved: set) -> dict:
        """Health check's Same file twice line (samefiles.py): the last check's identical files as they stand now,
        {"checked_at", "groups": [{"keep", "extra", "size", "sha256"}], "copies", "bytes"}; extra copies in an album
        ignored as it is are left out (the fix leaves them too)."""
        cache = self._samefiles_cache()
        last = samefiles.load(cache) if cache is not None else None
        if not last or not lib or not lib.is_dir():
            return {"checked_at": (last or {}).get("checked_at"), "groups": [], "copies": 0, "bytes": 0}
        groups = []
        for g in samefiles.standing(lib.resolve(), last):
            extra = [r for r in g["extra"] if PurePosixPath(r).parent.as_posix() not in approved]
            if extra:
                groups.append({"keep": g["keep"], "extra": extra, "size": g["size"], "sha256": g["sha256"]})
        return {
            "checked_at": last.get("checked_at"),
            "groups": groups,
            "copies": sum(len(g["extra"]) for g in groups),
            "bytes": sum(len(g["extra"]) * g["size"] for g in groups),
        }

    @staticmethod
    def _add_same_files(out: dict, lib: Path | None) -> None:
        """Each folder holding an extra copy (Same file twice) needs attention:
        a fine album row is moved into Worth fixing and counted; a folder the report has no row for gets one. Clipped
        and No ReplayGain stay notes, uncounted."""
        folders = sorted({PurePosixPath(x).parent.as_posix() for g in out["same_files"]["groups"] for x in g["extra"]})
        if not folders:
            return
        rows = {a["folder"]: a for a in out.get("albums", [])}
        counts = out["counts"]
        for folder in folders:
            a = rows.get(folder)
            new = a is None
            if new:
                parts = folder.rsplit("/", 1)
                try:  # its songs, so the page counts it as the server does
                    songs = sum(1 for p in (lib / folder).iterdir() if p.suffix.lower() in library_index.AUDIO)
                except (OSError, TypeError):
                    songs = 1
                a = {
                    "folder": folder,
                    "album": parts[-1] if folder != "." else "",
                    "artist": parts[0] if len(parts) > 1 else "",
                    "findings": [],
                    "kinds": [],
                    "to_fix": [],
                    "group": "",
                    "mb_ids": True,
                    "track_count": songs,
                    "lossless": 0,
                    "in_layout": library_index.in_layout(folder if folder != "." else ""),
                }
                out.setdefault("albums", []).append(a)
                rows[folder] = a
            a["same_files"] = True
            if not a.get("group"):
                counts["attention"] = counts.get("attention", 0) + 1
                if not new and a.get("track_count"):  # a row of the report, counted fine until now
                    counts["healthy"] = counts.get("healthy", 0) - 1
                a["group"] = health.WORTH

    def _clipping_report(self, approved: set) -> dict:
        """Health check's Clipped note: Scan audio's clipping measure (audio.clipping, kept in each album's report) for
        the albums whose songs are still the ones measured: {"albums": [{"folder", "clipped": [song], "measured"}],
        "measured": albums measured}."""
        entries = {a.folder: a for a in (self.library.albums if self.library else [])}
        with self._lock:
            reports = dict(self._audio_reports()["albums"])
        albums, measured = [], 0
        for folder, entry in reports.items():
            c = entry.get("clipping")
            e = entries.get(folder)
            if not c or (e is not None and e.audio_signature and entry.get("signature") != e.audio_signature):
                continue  # measured before clipping was, or the songs changed since
            measured += 1
            if c.get("clipped") and folder not in approved:
                albums.append({"folder": folder, "clipped": list(c["clipped"]), "measured": c.get("measured") or 0})
        albums.sort(key=lambda x: x["folder"].casefold())
        return {"albums": albums, "measured": measured}

    @staticmethod
    def _add_damage(out: dict, damage: dict | None, approved: set) -> None:
        """The last damage check's damaged files (and files that are another format under a .flac name), by album, on
        the report's rows: such an album is in Fix these and counts for attention. A folder the report doesn't have gets a row of its own; an approved album keeps them in the
        approved list instead."""
        if not damage:
            return
        by: dict = {}
        for key in ("damaged", "misnamed"):
            for x in damage.get(key) or []:
                # with where and how much (integrity.measure) and when it was tested, for the row's Details
                by.setdefault(x["folder"], {"damaged": [], "misnamed": []})[key].append(
                    {
                        **{k: x[k] for k in ("at", "more", "affected", "lost", "length", "tested_at") if k in x},
                        "file": x["file"],
                        "detail": integrity.reason(x.get("detail", "")) if key == "damaged" else x.get("detail", ""),
                    }
                )
        if not by:
            return
        rows = {a["folder"]: a for a in out.get("albums", [])}
        kept = {a["folder"]: a for a in out.get("approved", [])}
        counts = out["counts"]
        for folder, found in sorted(by.items()):
            a = rows.get(folder) or kept.get(folder)
            if a is not None:
                # a file the check already says is another format isn't said twice
                said = " ".join(f["text"] for f in a.get("findings", []))
                found["misnamed"] = [x for x in found["misnamed"] if x["file"].rsplit("/", 1)[-1] not in said]
            if not (found["damaged"] or found["misnamed"]):
                continue
            if a is None:
                parts = folder.rsplit("/", 1)
                a = {
                    "folder": folder,
                    "album": parts[-1] if folder != "." else "",
                    "artist": parts[0] if len(parts) > 1 else "",
                    "findings": [],
                    "kinds": [],
                    "to_fix": [],
                    "group": "",
                    "mb_ids": True,
                    "track_count": 0,
                    "lossless": 0,
                }
                if folder in approved:
                    out.setdefault("approved", []).append(a)
                    kept[folder] = a
                else:
                    out.setdefault("albums", []).append(a)
                    rows[folder] = a
            elif folder in approved and folder not in kept:  # approved with nothing else to fix
                out["albums"] = [x for x in out["albums"] if x is not a]
                out.setdefault("approved", []).append(a)
                kept[folder] = a
            a.update(found)
            if folder in kept:
                continue
            if not a.get("group"):
                counts["attention"] = counts.get("attention", 0) + 1
                if a.get("track_count"):  # a row of the report, counted fine until now
                    counts["healthy"] = counts.get("healthy", 0) - 1
            if a.get("group") != health.FIX:
                counts["severe"] = counts.get("severe", 0) + 1
            a["group"] = health.FIX

    # stands while the album's songs are the ones approved: a song added, replaced or changed brings it back.
    def _approved_path(self) -> Path:
        return paths.data_dir() / "approved.json"

    def _read_approved(self) -> dict:
        try:
            data = json.loads(self._approved_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_approved(self, data: dict) -> None:
        paths.data_dir().mkdir(parents=True, exist_ok=True)
        self._approved_path().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def _album_audio(self, folder: str) -> list | None:
        """The album's audio files now (as the library reads them), None when the music folder isn't there."""
        lib = self.settings.library_path
        if not lib or not lib.is_dir():
            return None
        root = lib.resolve()
        base = music_folders.locate(root, folder)[0]
        if music_folders.is_added(folder) and not base.is_dir():
            return None  # its drive is away: the approval stands
        base = base.resolve()
        where = music_folders.join(root, folder).resolve()
        if where != base and base not in where.parents:
            return []
        return library_index.album_files(where, base)

    def _approved(self) -> set:
        """The folders whose approval still stands. One whose songs changed is forgotten (so it isn't approved again
        by changing back); with the drive away, the approvals stand as they were."""
        with self._lock:
            data = self._read_approved()
            standing, gone = set(), []
            for folder, a in data.items():
                files = self._album_audio(folder)
                if files is None or files and library_index.unchanged(a.get("audio_signature"), files):
                    standing.add(folder)
                else:
                    gone.append(folder)
            if gone:
                for f in gone:
                    data.pop(f, None)
                try:
                    self._write_approved(data)
                except OSError:
                    pass
        return standing

    def health_approve(self, folder: str) -> dict:
        """Accept an album with its issues: Health check no longer lists or counts it, until its songs change."""
        files = self._album_audio(folder)
        if not files:
            raise NotFound(f"no songs in {folder!r}")
        with self._lock:
            data = self._read_approved()
            data[folder] = {"audio_signature": library_index.signature(files), "at": time.time()}
            self._write_approved(data)
        self.broadcast({"type": "health"})
        return {"folder": folder, "approved": True}

    def health_approve_many(self, folders: list) -> dict:
        """Ignore all of a group's albums at once (one write, one "health" event); a folder without songs is skipped."""
        done = []
        with self._lock:
            data = self._read_approved()
            for folder in folders:
                files = self._album_audio(folder)
                if files:
                    data[folder] = {"audio_signature": library_index.signature(files), "at": time.time()}
                    done.append(folder)
            self._write_approved(data)
        self.broadcast({"type": "health"})
        return {"folders": done, "approved": True}

    def health_unapprove(self, folder: str) -> dict:
        with self._lock:
            data = self._read_approved()
            data.pop(folder, None)
            self._write_approved(data)
        self.broadcast({"type": "health"})
        return {"folder": folder, "approved": False}

    def health_scan(self, musicbrainz: bool = False) -> dict:
        """Check every album in the background (one check at a time); progress and a "health" event follow. Albums with
        MusicBrainz IDs in their tags are always compared with their release; `musicbrainz` searches for the rest."""
        return self._health_scan(musicbrainz)

    def _health_scan(self, musicbrainz: bool, quiet: bool = False) -> dict:
        root = self._library()
        with self._lock:
            if self._health_job:
                if not quiet:
                    self._health_quiet = False  # asked for: the update in progress now shows as the check
                return {"job_id": self._health_job}
            self._remember_volume(root)

            def run(job: Job):
                try:
                    report = health.scan(
                        root,
                        mb_client=self.mb,
                        search_untagged=musicbrainz,
                        progress=self.jobs.progress(job),
                        cancel=job.cancelled,
                    )
                    self._health_added(report, musicbrainz, self.jobs.progress(job), job.cancelled)
                    if not report.stopped:
                        # the same file twice anywhere in the music folder (samefiles.py): sizes first, hashes only
                        # where two sizes agree, so it adds little to the check
                        try:
                            samefiles.find(
                                root, self._samefiles_cache(), cancel=job.cancelled, progress=self.jobs.progress(job)
                            )
                        except (Cancelled, OSError):
                            pass
                    with self._lock:
                        if self.settings.library_path and self.settings.library_path.resolve() == root:
                            self.health_index = report
                            self.album_checks = {}
                            self._save_health()
                    self._suggest_start([a.folder for a in report.albums if not health.has_mb_ids(a)], fresh=not quiet)
                    return report.counts()
                finally:
                    with self._lock:
                        self._health_job, self._health_quiet = None, False
                    self.broadcast({"type": "health"})

            label = (
                ("health check update" if quiet else "health check")
                + (" with a MusicBrainz search" if musicbrainz else "")
                + f": {root}"
            )
            self._health_quiet = quiet
            # the quiet update after a change runs beside the queue of library jobs (jobs.LIBRARY_KINDS), never behind it
            self._health_job = self.jobs.submit("health-update" if quiet else "health", label, run).id
            return {"job_id": self._health_job}

    def _health_cache(self) -> Path | None:
        lib = self.settings.library_path
        if lib is None:
            return None
        s = self.settings
        return health.cache_path(lib, (s.library_volume, s.library_volume_path) if s.library_volume else None)

    def _samefiles_cache(self) -> Path | None:
        lib = self.settings.library_path
        if lib is None:
            return None
        s = self.settings
        return samefiles.cache_path(lib, (s.library_volume, s.library_volume_path) if s.library_volume else None)

    def _load_saved_health(self) -> None:
        """The last check, read back from its cache once the app has started (the drive needn't be plugged in)."""
        with self._lock:
            if self.health_index is not None or self._health_loaded or not self.settings.library_path:
                return
            self._health_loaded = True
            self.health_index = health.load_report(self.settings.library_path, self._health_cache())

    def _save_health(self) -> None:
        cache = self._health_cache()
        if self.health_index is not None and cache is not None:
            health.save_report(self.health_index, cache)

    WATCH_SECONDS = 3.0

    def _remember_volume(self, root: Path) -> None:
        vid, rel = volumes.volume_of(root)
        if vid and (vid, rel) != (self.settings.library_volume, self.settings.library_volume_path):
            self.settings.library_volume, self.settings.library_volume_path = vid, rel
            self.settings.save()

    def watch_library(self, interval: float = WATCH_SECONDS) -> None:
        """Look at the music folder every few seconds, in the background, until shutdown (watch_tick)."""
        if self._watch_stop is not None:
            return
        stop = self._watch_stop = threading.Event()

        def loop():
            while not stop.is_set():
                try:
                    self.watch_tick()
                except Exception:  # a drive going away mid-look must not end the watching
                    pass
                stop.wait(interval)

        threading.Thread(target=loop, name="library-watch", daemon=True).start()

    def watch_tick(self) -> None:
        """Is the music folder there? A folder on a removable drive that now mounts somewhere else (MUSIC 1, another
        drive letter) is found by its drive's ID and the setting follows it. When the folder comes back (or is there
        when the app opens), the last health check is brought up to date in the background, re-reading only albums
        that changed. A "drive" event follows every change."""
        self._watch_added()
        lib = self.settings.library_path
        if lib is None:
            self._library_present = None
            return
        present = lib.is_dir()
        s = self.settings
        if not present and s.library_volume:
            moved = volumes.find((s.library_volume, s.library_volume_path))
            if moved is not None and moved != lib:
                with self._lock:
                    s.library = str(moved)
                    s.save()
                    self.library = None
                lib, present = moved, True
        if present and present == self._library_present:
            self._watch_content(lib)
        if present == self._library_present:
            return
        first = self._library_present is None
        self._library_present = present
        if present:
            self._remember_volume(lib)
        self._load_saved_health()
        self.broadcast({"type": "drive", "connected": present, "library": s.library})
        if not present:
            return
        if self.health_index is not None:
            try:
                self._health_scan(self.health_index.musicbrainz, quiet=True)
            except ValueError:
                pass
        if not first:
            with self._lock:
                self.library = None
            self.broadcast({"type": "library", "count": 0})

    def _content(self, root: Path) -> tuple:
        """When the music folder, its artists' folders and their albums' folders last changed: an album copied in with
        the Finder, or taken away, changes one of them."""
        out = []
        try:
            for a in os.scandir(root):
                if a.is_dir(follow_symlinks=False) and not library_index.skip_dir(a.name):
                    out.append((a.name, a.stat(follow_symlinks=False).st_mtime_ns))
                    for b in os.scandir(a.path):
                        if b.is_dir(follow_symlinks=False) and not b.name.startswith("."):
                            out.append((a.name + "/" + b.name, b.stat(follow_symlinks=False).st_mtime_ns))
            out.append((".", root.stat().st_mtime_ns))
        except OSError:
            return ()
        return tuple(sorted(out))

    def _watch_content(self, root: Path) -> None:
        """Music added to (or taken from) the music folder outside the app is read in a few seconds, as the app's own
        changes are."""
        now = self._content(root)
        before, self._seen_content = getattr(self, "_seen_content", None), (str(root), now)
        if before is not None and before[0] == str(root) and before[1] != now and now and self.library is not None:
            try:
                self.library_scan()
            except ValueError:
                pass

    def health_check_album(self, folder: str) -> dict:
        """Check one album now, without the rest of the library: offline, plus a lookup or two of its own release when
        its tags carry MusicBrainz IDs. Kept until the next library check, or put into the last one."""
        self._load_saved_health()
        entry = health.check_one(self._library(), folder, self.mb)
        if self.health_index is not None:
            self.health_index.albums = [a for a in self.health_index.albums if a.folder != folder] + [entry]
            self.health_index.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
            health.mark_duplicates(self.health_index)
            self._save_health()
        else:
            self.album_checks[folder] = entry
        if not health.has_mb_ids(entry):
            self._suggest_start([folder])
        self.broadcast({"type": "health"})
        return self.health_album(folder)

    SUGGEST_MIN = 0.75  # a lower best score is no proposal: the album is searched by hand instead

    def _matches(self, path: Path, artist: str = "", album: str = "", lookups: int = 6) -> list:
        """The album's MusicBrainz releases, best first: by its name, then by its songs when the name finds nothing good."""
        meta, _ = retag.read_album(path)
        found = mb.find_matches(self.mb, meta, artist.strip(), album.strip(), lookups=lookups)
        if not found or found[0].score < 0.6:  # a misspelled album name: find the album by its songs
            more = mb.find_matches_by_songs(
                self.mb, meta, artist.strip(), skip={m.release_id for m in found}, lookups=lookups
            )
            found = sorted(found + more, key=lambda m: -m.score)[:8]
        return found

    def _suggest_stop(self) -> None:
        if self._suggest_job:
            self.jobs.cancel(self._suggest_job)
            self._suggest_job = None

    def _suggest_start(self, folders: list, fresh: bool = False) -> None:
        """Look for the best match of each album in `folders`, one after another in the background (MusicBrainz's one
        request a second; answers are cached), each answer broadcast as it comes. `fresh` forgets earlier ones."""
        if fresh:
            self._suggest_stop()
            self.suggestions = {}
        todo = [f for f in folders if self.suggestions.get(f, {}).get("status") not in ("waiting", "searching", "done")]
        if not todo:
            return
        for f in todo:
            self.suggestions[f] = {"status": "waiting"}
        if self._suggest_job:  # the running pass picks up the new ones
            return
        root = self._library()

        def run(job: Job):
            done = 0
            try:
                while True:
                    check(job.cancelled)
                    waiting = [f for f, v in list(self.suggestions.items()) if v.get("status") == "waiting"]
                    if not waiting:
                        return {"albums": done}
                    folder = waiting[0]
                    self.suggestions[folder] = {"status": "searching"}
                    self.broadcast({"type": "suggestion", "folder": folder})
                    try:
                        found = self._matches(music_folders.join(root, folder), lookups=4)
                        best = found[0] if found and found[0].score >= self.SUGGEST_MIN else None
                        answer = {
                            "status": "done",
                            "best": best.to_dict() if best else None,
                            "matches": [m.to_dict() for m in found[:5]],
                        }
                    except (mb.MBError, retag.RetagError, OSError) as exc:
                        answer = {"status": "error", "error": str(exc)}
                    if folder in self.suggestions:  # not confirmed or forgotten meanwhile
                        self.suggestions[folder] = answer
                    done += 1
                    self.broadcast({"type": "suggestion", "folder": folder})
            finally:
                self._suggest_job = None
                for f, v in list(self.suggestions.items()):  # a stopped pass leaves nothing half-done
                    if v.get("status") in ("waiting", "searching"):
                        self.suggestions.pop(f, None)
                self.broadcast({"type": "suggestion", "done": True})

        self._suggest_job = self.jobs.submit("suggest", "MusicBrainz matches for albums without IDs", run).id

    def health_suggestions(self) -> dict:
        items = dict(self.suggestions)
        return {
            "running": bool(self._suggest_job),
            "items": items,
            "done": sum(1 for v in items.values() if v.get("status") in ("done", "error")),
            "total": len(items),
        }

    def album_tags_apply(self, folder: str, release_id: str, only_empty: bool = False) -> dict:
        """A match to confirm: what the album's tags would be from the release (the album, not that pressing), and every
        change, as Edit tags' preview gives them. Nothing is written: saving is album_tags_save, once seen."""
        old, _ = retag.read_album(self._album_dir(folder))
        return self.album_tags_preview(folder, old.to_dict(), release_id, only_empty)
