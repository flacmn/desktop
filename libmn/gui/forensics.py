"""Album quality, file integrity, source labels and the quality sweep."""

from __future__ import annotations

import json
from pathlib import Path

from .. import (
    decide,
    health,
    integrity,
    library_index,
    paths,
    provenance,
    tagging,
)
from .. import folders as music_folders
from ..events import check
from . import audio
from .errors import NotFound
from .jobs import Job


class Forensics:
    """Mixed into App (service.py): the quality checks; uses its settings, jobs, lock and broadcast."""

    def _forensics_files(self, folder: str) -> tuple:
        album = self._album_dir(folder)
        root = self._root_for(folder)
        files = library_index._audio_files(album) or sorted(
            p
            for p in album.rglob("*")
            if p.is_file() and p.suffix.lower() in library_index.AUDIO and not paths.is_hidden(p, album)
        )
        rel = (lambda p: music_folders.key_of(root, p) or str(p)) if root else (lambda p: str(p))
        return album, files, rel

    def forensics_known(self, folder: str) -> dict:
        """The saved audio scan findings and the damage already found by Health check."""
        _album, files, rel = self._forensics_files(folder)
        return {"known": self._known_facts(folder, self._damage_known(folder, files, rel))}

    def _known_facts(self, folder: str, damage: dict) -> dict | None:
        known = self._forensics.get(folder)
        if known is None:
            with self._lock:
                known = (self._audio_reports()["albums"].get(folder) or {}).get("forensics")
        if not damage:
            return known
        known = {"folder": folder, "tracks": {}, "album": None, **(known or {})}
        known["facts"] = decide.listener_facts(
            known["tracks"], known["album"] or (), self._missing_text(folder), damage
        )
        return known

    def _damage_known(self, folder: str, files: list, rel) -> dict:
        """{path: where} for the album's songs the last damage check (integrity.py) found damaged and that are still
        there, in the album's order: "corrupt audio at 7:58". {} for an album opened on its own."""
        lib = self._root_for(folder)
        report = integrity.load(lib) if lib else None
        if not report:
            return {}
        said = {
            f"{x.get('folder', '')}/{x.get('file', '')}".lstrip("/"): integrity.reason(x.get("detail", ""))
            for x in report.get("damaged") or []
        }
        return {rel(p): said[rel(p)] for p in files if rel(p) in said}

    def _missing_text(self, folder: str) -> str:
        """Health check's missing songs sentence for the album ("Missing track 4"), "" when none or not checked."""
        try:
            self._load_saved_health()
            entry = self.health_index.get(folder) if self.health_index is not None else self.album_checks.get(folder)
        except Exception:
            return ""
        return next((f.text for f in (entry.findings if entry else []) if f.kind == health.MISSING), "")

    def quality_album(self, folder: str, cached_only: bool = False) -> dict:
        """The album's verdict from a few of its tracks' checks (gui/audio.analyze, cached per track). With
        `cached_only`, only checks made before count, so this is instant. With the quality check off nothing is measured
        and only the files' own format says anything."""
        on = self.settings.quality_check
        album = self._album_dir(folder)
        files = library_index._audio_files(album) or sorted(
            p
            for p in album.rglob("*")
            if p.is_file() and p.suffix.lower() in library_index.AUDIO and not paths.is_hidden(p, album)
        )
        tracks = []
        for p in files:
            try:
                tracks.append((p, tagging.read_track_kept(p)))
            except Exception:
                continue
        lossless = [(p, t) for p, t in tracks if t.get("format") in library_index.LOSSLESS]
        hires = any(int(t.get("bits") or 0) > 16 or int(t.get("rate") or 0) > 48000 for _, t in lossless)
        # every song checked so far (Check quality's page checks them all), and the picks checked now unless
        # `cached_only`: the album's verdict is the page's
        picks = set(decide.picks(len(lossless)))
        checks, bits = [], []
        for i, (p, t) in enumerate(lossless if on else ()):
            checks.append(audio.analyze(p) if i in picks and not cached_only else audio.cached_analysis(p))
            if i in picks:
                declared = int(t.get("bits") or 0)
                bits.append((declared, audio.bits_used(p, declared, cached_only=cached_only)))
        q = decide.shown(decide.album_quality(bool(tracks) and not lossless, hires, checks, bits), on)
        with self._lock:  # the verdict kept before, so a page can say what changed
            q["was"] = (self._verdicts().get(folder) or {}).get("verdict", "")
        q["changed"] = self._note_verdict(folder, q)
        return q

    # The verdict reaches the album's card (dot and word), its page's Quality and Health check › Low quality, and
    # survives a restart.
    # Kept under the audio files' signature: once the album's songs change, the old verdict no longer stands; a cover
    # added or replaced (Upload cover, Find covers) leaves it. A verdict kept before
    # then carries only "signature" (audio and covers): it stands while that still matches and is re-signed then.
    def _verdicts_path(self) -> Path:
        return paths.data_dir() / "quality.json"

    def _verdicts(self) -> dict:
        if self._verdict_cache is None:
            try:
                self._verdict_cache = json.loads(self._verdicts_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._verdict_cache = {}
        return self._verdict_cache

    def _entry_signature(self, folder: str) -> str:
        e = next((a for a in (self.library.albums if self.library else []) if a.folder == folder), None)
        return e.audio_signature if e else ""

    def _verdict_stands(self, q: dict, entry) -> bool:
        """Whether a kept verdict is still the album's: its audio files are the ones checked. One kept before the
        audio-only signature stands while the old (audio and covers) signature still matches."""
        if entry is None:
            return True
        if "audio_signature" in q:
            return not (
                q["audio_signature"] and entry.audio_signature and q["audio_signature"] != entry.audio_signature
            )
        return not (q.get("signature") and entry.signature and entry.signature != q["signature"])

    # A tag save or its Undo leaves the audio as it was, but changes each file's size and time, which the signature
    # reads. The verdict that stood before is re-signed with the files as they are after.
    def _verdict_standing(self, folder: str, path: Path) -> bool:
        q = self._verdicts().get(folder)
        if not q or "audio_signature" not in q:
            return False
        try:
            return library_index.unchanged(q["audio_signature"], library_index.album_files(path)) is not None
        except OSError:
            return False

    def _resign_verdict(self, folder: str, path: Path, stood: bool) -> None:
        if not stood:
            return
        try:
            now = library_index.signature(library_index.album_files(path))
        except OSError:
            return
        with self._lock:
            known = self._verdicts()
            if folder in known:
                known[folder] = {**known[folder], "audio_signature": now}
                try:
                    self._verdicts_path().write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass

    def _note_verdict(self, folder: str, q: dict) -> bool:
        """Keep the album's verdict (not "unchecked": a check not made yet changes nothing). True when it changed."""
        if q.get("verdict") in (None, "unchecked"):
            return False
        keep = {
            "verdict": q["verdict"],
            "detail": q.get("detail", ""),
            "cutoff_hz": q.get("cutoff_hz"),
            "top_hz": q.get("top_hz"),
            "codec": q.get("codec"),
            "by": q.get("by"),
            "why": q.get("why"),
            "audio_signature": self._entry_signature(folder),
        }
        with self._lock:
            known = self._verdicts()
            if known.get(folder) == keep:
                return False
            known[folder] = keep
            try:
                paths.data_dir().mkdir(parents=True, exist_ok=True)
                self._verdicts_path().write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return True

    def _noted_verdicts(self) -> dict:
        """{folder: verdict} for the albums the quality check found less than their files say (decide.stated: padded,
        lossy_source by its codec's grid), while their files are the ones checked. Empty with the check off; a verdict
        kept by an earlier scan that is no longer a call (a cliff, dropouts, "lossless") is left out here, not
        rewritten."""
        if not self.settings.quality_check:
            return {}
        entries = {a.folder: a for a in (self.library.albums if self.library else [])}
        with self._lock:
            known = self._verdicts()
            standing = {f: q for f, q in known.items() if self._verdict_stands(q, entries.get(f))}
            # an old-style verdict that still stands is re-signed with the audio files alone, so a cover added later
            # leaves it
            old = [
                f
                for f, q in standing.items()
                if "audio_signature" not in q and f in entries and entries[f].audio_signature
            ]
            for f in old:
                q = dict(standing[f])
                q.pop("signature", None)
                q["audio_signature"] = entries[f].audio_signature
                known[f] = standing[f] = q
            if old:
                try:
                    self._verdicts_path().write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass
        return {f: dict(q) for f, q in standing.items() if decide.stated(q)}

    def integrity(self) -> dict:
        """The last damage check of the music folder, and whether one is running."""
        lib = self.settings.library_path
        report = integrity.load(lib) if lib else None
        return {"running": self._integrity_job, "report": report}

    def integrity_recheck(self) -> dict:
        """Test the last damage check's damaged and misnamed files again, and only those, in the background (Health
        check's "Check these files again"): one that passes now leaves the list."""
        lib = self._library()
        with self._lock:
            if self._integrity_job:
                return {"job_id": self._integrity_job}
            report = integrity.load(lib)
            if not report or not (report.get("damaged") or report.get("misnamed")):
                raise ValueError("no damaged files to check again")

            def run(job: Job):
                try:
                    done = integrity.recheck(lib, report, progress=self.jobs.progress(job), cancel=job.cancelled)
                    integrity.save(done, lib)
                    return {"passed": done.get("passed", 0), "damaged": len(done.get("damaged") or [])}
                finally:
                    with self._lock:
                        self._integrity_job = None
                    self.broadcast({"type": "integrity"})

            self._integrity_job = self.jobs.submit("integrity", "check the damaged files again", run).id
            return {"job_id": self._integrity_job}

    def integrity_check(self) -> dict:
        """Decode every FLAC in the music folder and compare it with its checksum, in the background. An "integrity"
        event follows when it's done."""
        root = self._library()
        with self._lock:
            if self._integrity_job:
                return {"job_id": self._integrity_job}

            def run(job: Job):
                try:
                    report = integrity.scan(
                        root, progress=self.jobs.progress(job), cancel=job.cancelled, previous=integrity.load(root)
                    )
                    integrity.save(report, root)  # a stopped check is kept too, as far as it got
                    return {
                        k: report.get(k, 0) for k in ("files", "checked", "ok", "unchecked", "moved", "stopped")
                    } | {"damaged": len(report["damaged"])}
                finally:
                    with self._lock:
                        self._integrity_job = None
                    self.broadcast({"type": "integrity"})

            self._integrity_job = self.jobs.submit("integrity", "check every FLAC for damage", run).id
            return {"job_id": self._integrity_job}

    def _sources_path(self) -> Path:
        return paths.data_dir() / "sources.json"

    def _sources(self) -> dict:
        if self._source_cache is None:
            try:
                self._source_cache = json.loads(self._sources_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._source_cache = {}
        return self._source_cache

    def source_album(self, folder: str, cached_only: bool = False) -> dict:
        """The album's source ({"source": "cd", "label": "CD", "how": ...}, or {} when not known). Another ripper's log
        is checked against the decoded audio once per version of the album's files, then remembered."""
        album = self._album_dir(folder)
        files = library_index._audio_files(album) or sorted(
            p
            for p in album.rglob("*")
            if p.is_file() and p.suffix.lower() in library_index.AUDIO and not paths.is_hidden(p, album)
        )
        tracks = []
        for p in files:
            try:
                tracks.append(tagging.read_track(p))
            except Exception:
                tracks.append({})
        found = provenance.quick(album, tracks)
        if "pending" not in found:
            return found
        key, sig = str(album), library_index.signature(files)
        with self._lock:
            cached = self._sources().get(key)
        if cached and cached.get("signature") == sig:
            return cached["source"]
        if cached_only:
            return {}
        found = provenance.verify(album, files, tracks)
        with self._lock:
            self._sources()[key] = {"signature": sig, "source": found}
            try:
                paths.data_dir().mkdir(parents=True, exist_ok=True)
                self._sources_path().write_text(json.dumps(self._sources(), ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return found

    def quality_albums(self, folders: list) -> dict:
        """{folder: verdict} from the checks made so far."""
        out = {}
        for f in folders:
            try:
                out[f] = self.quality_album(f, cached_only=True)
            except (NotFound, OSError) as exc:
                out[f] = {"verdict": "unchecked", "detail": str(exc), "checked": 0}
                continue
            if out[f].get("changed"):  # Check quality's page asks once it's done: say it everywhere
                self.broadcast({"type": "quality", "folder": f, "quality": out[f]})
        return out

    def quality_sweep(self, folders: list | None = None) -> dict:
        """Check albums' audio in the background (a few tracks each; done once, then cached): these folders, or the
        whole library. A "quality" event follows each album."""
        with self._lock:
            if self._sweep_job:
                return {"job_id": self._sweep_job}
            if folders is None:
                self._ensure_library()
                folders = [a.folder for a in (self.library.albums if self.library else [])]
            todo = list(folders)

            def run(job: Job):
                emit, done, failed = self.jobs.progress(job), 0, 0
                try:
                    for i, folder in enumerate(todo, 1):
                        check(job.cancelled)
                        emit({"stage": "sweep", "index": i, "total": len(todo), "folder": folder})
                        try:
                            q = self.quality_album(folder)
                            q["source"] = self.source_album(folder)
                            done += 1
                        except Exception:
                            failed += 1
                            continue
                        self.broadcast({"type": "quality", "folder": folder, "quality": q})
                    return {"albums": done, "failed": failed}
                finally:
                    with self._lock:
                        self._sweep_job = None

            self._sweep_job = self.jobs.submit("sweep", f"check {len(todo)} album(s)", run).id
            return {"job_id": self._sweep_job}
