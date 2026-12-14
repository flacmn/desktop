"""Scan audio: is the album what its files say, every song measured, the reports kept per album."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from pathlib import Path

from .. import (
    decide,
    estimates,
    integrity,
    library_index,
    paths,
    tagging,
)
from . import audio
from .jobs import Job

# Scan audio measures this many songs at once, across albums: a core kept free for the app, at most 6 (each song also
# runs ffmpeg and flac beside it)
SCAN_WORKERS = max(1, min(6, (os.cpu_count() or 2) - 1))


# processes: on a 6-core i5 threads gained 1.95x over one song at a time, processes 2.1x (memory-bound numpy either way)
SCAN_POOL = "processes"


def _lossless(p: Path) -> bool:
    """A lossless file by its own format (an .m4a may be ALAC), as quality_album decides."""
    try:
        return tagging.read_track(p).get("format") in library_index.LOSSLESS
    except Exception:
        return False


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _where_damaged(detail: str, m: dict) -> str:
    """A damaged song in the damage check's words, with how much is lost: "corrupt audio at 7:58 · 0.19 s lost"."""
    where = integrity.reason(detail or "")
    lost = m.get("lost")
    if lost:
        where += f"{' · ' if where else ''}{lost:.2f} s lost"
    return where


def _report_problem(entry: dict, quality: bool = False) -> bool:
    """A Scan audio report that found something: damage, a problem a listener acts on (decide.listener_facts; mono is a
    fact, not a problem), or with the quality check on a call it makes (decide.stated)."""
    if quality and decide.stated(entry.get("quality")):
        return True
    facts = (((entry.get("forensics") or {}).get("facts")) or {}).get("facts") or []
    # mono and clipping are facts, not problems: clipping is how many masters are made (Health check's note says it)
    return any(f.get("kind") not in ("mono", "clipped") for f in facts)


# the thresholds each measure on the Audio report is read against (decide.py), so the page never keeps its own copies
REPORT_LIMITS = {
    "grid_firm": decide.GRID_FIRM,
    "grid_two": decide.GRID_TWO,
    "mp3_grid_firm": decide.MP3_GRID_FIRM,
    "cliff_db": decide.CLIFF_DB,
    "high_lowpass_hz": decide.HIGH_LOWPASS_HZ,
}


def _plain_damage(forensics: dict) -> dict:
    """A report kept before integrity.reason read FFmpeg's words: each damaged song's "where" in plain words again
    ("[aist#0:0/mp3 @ 0000…] Error submitting packet…" is "corrupt audio")."""
    from .. import integrity

    def plain(w: str) -> str:
        return " · ".join(integrity.reason(p) if ("@" in p or "Error" in p) else p for p in str(w).split(" · "))

    facts = (forensics.get("facts") or {}).get("facts")
    if not facts:
        return forensics
    out = [{**f, "where": {k: plain(v) for k, v in f["where"].items()}} if f.get("where") else f for f in facts]
    return {**forensics, "facts": {**forensics["facts"], "facts": out}}


class AudioScan:
    """Mixed into App (service.py): Scan audio; uses its settings, jobs, lock and broadcast."""

    # decide.track_verdict; the album's verdict, quality_album, kept in quality.json as before), and is any file damaged
    # (integrity.test_file on every FLAC, confirmed before it says so; where and how much, integrity.measure). checkmn's
    # other checks (speed, pre-emphasis, channels, gaps, dropouts, loudness, DC, HDCD) don't run here; clipping is
    # measured on the excerpts the verdict decodes.
    # For the whole library the damage report (integrity.py) that Check library's Damaged files line reads is then
    # built from those answers. Each album's report is kept in audio-reports.json in the data folder
    # under its audio files' signature, so the album's page shows it without measuring anything.
    def _audio_reports_path(self) -> Path:
        return paths.data_dir() / "audio-reports.json"

    def _audio_reports(self) -> dict:
        """{"albums": {folder: {"signature", "at", "quality", "forensics"}}, "last": {"at", "albums", "stopped"}}."""
        if self._audio_report_cache is None:
            try:
                data = json.loads(self._audio_reports_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            self._audio_report_cache = {"albums": data.get("albums") or {}, "last": data.get("last") or {}}
        return self._audio_report_cache

    def _save_audio_reports(self) -> None:
        try:
            paths.data_dir().mkdir(parents=True, exist_ok=True)
            tmp = self._audio_reports_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(self._audio_reports(), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._audio_reports_path())
        except OSError:
            pass

    def _finish_album(self, folder: str, files: list, rel, results: list, heard: dict | None) -> dict:
        """An album whose songs are all measured (`results`: each file's scanwork.scan_song answer in `files`' order,
        None for a song whose worker failed): its verdict, its damaged songs and its report, kept. Each FLAC's damage
        answer goes into `heard` (for the library's damage report). Called one album at a time."""
        damage = {}
        for p, r in zip(files, results):
            said = (r or {}).get("damage")
            if not said:
                continue
            if heard is not None:
                try:
                    heard[str(p.resolve())] = tuple(said[:2])
                except OSError:
                    pass
            if said[0] == integrity.DAMAGED:
                damage[rel(p)] = _where_damaged(said[1], (r or {}).get("measure") or {})
        try:
            q = self.quality_album(folder)
        except Exception:  # noqa: BLE001 - a pick that can't be read: the songs measured decide
            q = self.quality_album(folder, cached_only=True)
        # clipping, measured on the songs' excerpts (audio.clipping): said as checkmn's finding was (decide._fact_of)
        clips, measured = {}, 0
        for p, r in zip(files, results):
            if (r or {}).get("clipping") is not None:
                measured += 1
                f = decide.clipping_finding(r["clipping"])
                if f:
                    clips[rel(p)] = {"findings": [f]}
        out = {
            "folder": folder,
            "tracks": {},
            "album": [],
            "facts": decide.listener_facts(clips, (), self._missing_text(folder), damage),
        }
        entry = {
            "signature": library_index.signature(files),
            "at": time.time(),
            "quality": q,
            "quality_check": self.settings.quality_check,
            "forensics": out,
            "clipping": {
                "measured": measured,
                "clipped": [k for k, v in clips.items() if decide._fact_of(v["findings"][0]) == "clipped"],
            },
        }
        with self._lock:
            self._forensics[folder] = out
            self._audio_reports()["albums"][folder] = entry
            self._save_audio_reports()
        self.broadcast({"type": "quality", "folder": folder, "quality": q})
        self.broadcast({"type": "audio-report", "folder": folder})
        return entry

    def _scan_songs(
        self,
        folders: list,
        cancel: Callable[[], bool],
        say: Callable[[dict], None],
        album_done: Callable[[str, dict | None, str | None], None],
        heard: dict | None = None,
    ) -> None:
        """Scan audio's album pass: every song of these albums measured (audio.analyze) and tested for damage, several at
        once across albums (SCAN_WORKERS), each album finished as soon as its last song is (album_done(folder, entry,
        None), or (folder, None, reason) for one that can't be listed or finished). say({...}) hears each song as it
        finishes. Cancelled, no new song is started; the songs running finish, and an album they complete is kept: only
        whole albums are kept, never a part of one."""
        from . import scanwork

        quality = self.settings.quality_check
        albums = []  # [(folder, files, rel)]
        for folder in folders:
            try:
                _album, files, rel = self._forensics_files(folder)
            except Exception as exc:  # noqa: BLE001 - said per album, the scan goes on
                album_done(folder, None, str(exc) or type(exc).__name__)
                continue
            albums.append((folder, files, rel))
        results = [[None] * len(files) for _f, files, _r in albums]
        left = [len(files) for _f, files, _r in albums]
        total = sum(left)
        count = {"songs": 0, "albums": 0}
        say({"index": 0, "total": total, "song": 0, "songs": total, "album": 0, "albums": len(albums)})

        def finish(i: int) -> None:
            folder, files, rel = albums[i]
            try:
                entry = self._finish_album(folder, files, rel, results[i], heard)
            except Exception as exc:  # noqa: BLE001 - said per album, the scan goes on
                album_done(folder, None, str(exc) or type(exc).__name__)
                return
            count["albums"] += 1
            album_done(folder, entry, None)

        for i, n in enumerate(left):  # an album with no songs has nothing to wait for
            if n == 0 and not cancel():
                finish(i)
        # albums in order (each is kept as soon as it's whole), an album's longest songs first (the last ones to
        # finish set its time); the results go back in the files' order
        queue = iter(
            [
                (i, j, files[j])
                for i, (_f, files, _r) in enumerate(albums)
                for j in sorted(range(len(files)), key=lambda k, files=files: -_size(files[k]))
            ]
        )
        workers = max(1, SCAN_WORKERS)
        running: dict = {}
        pool_of = (
            (lambda: ProcessPoolExecutor(workers))
            if SCAN_POOL == "processes"
            else (lambda: ThreadPoolExecutor(workers, thread_name_prefix="libmn-scan"))
        )
        with pool_of() as pool:

            def hand_out() -> None:
                while len(running) < workers * 2 and not cancel():
                    item = next(queue, None)
                    if item is None:
                        return
                    running[pool.submit(scanwork.scan_song, str(item[2]), quality)] = item

            hand_out()
            while running:
                finished, _ = wait(running, return_when=FIRST_COMPLETED)
                for fut in finished:
                    i, j, p = running.pop(fut)
                    try:
                        results[i][j] = fut.result()
                    except Exception:  # noqa: BLE001 - a worker process that died: the song unread
                        results[i][j] = None
                    left[i] -= 1
                    count["songs"] += 1
                    say(
                        {
                            "index": count["songs"],
                            "total": total,
                            "song": count["songs"],
                            "songs": total,
                            "album": count["albums"],
                            "albums": len(albums),
                            "folder": albums[i][0],
                            "file": p.name,
                        }
                    )
                    if left[i] == 0:  # whole: kept, even when Cancel came while its last song ran
                        finish(i)
                hand_out()

    def _scan_plan(self, folders: list, force: bool) -> tuple:
        """(to scan, unchanged) for a whole-library Scan audio: [(folder, its audio files)] and [(folder, files, its
        kept entry)]. An album whose kept report was made on the files it has now (the entry's `signature` is
        library_index.signature of them) is unchanged and skipped, unless `force`."""
        with self._lock:
            kept = dict(self._audio_reports()["albums"])
        todo, same = [], []
        for folder in folders:
            try:
                _album, files, _rel = self._forensics_files(folder)
            except Exception:  # noqa: BLE001 - scanned, and said per album as before
                todo.append((folder, []))
                continue
            entry = kept.get(folder)
            # a report made with the quality check off has no quality in it: on, the album is scanned again
            if (
                not force
                and entry
                and files
                and entry.get("signature") == library_index.signature(files)
                and (entry.get("quality_check") or not self.settings.quality_check)
            ):
                same.append((folder, files, entry))
            else:
                todo.append((folder, files))
        return todo, same

    def _scan_seconds(self, folders: list) -> float | None:
        """Scan audio's estimate for these albums alone: their audio's bytes at the scan's pace."""
        total = 0
        for folder in folders:
            try:
                _album, files, _rel = self._forensics_files(folder)
                total += sum(p.stat().st_size for p in files)
            except Exception:  # noqa: BLE001 - no estimate for an album that can't be listed
                continue
        return round(total / estimates.SCAN_BYTES_PER_S, 1) if total else None

    def audio_scan(self, folders: list | None = None, force: bool = False) -> dict:
        """Scan audio, in the background on the library jobs' queue: these albums, or every album and then the damage
        check of every FLAC. With no folders, an album unchanged since its last scan is skipped (counted as done, its
        damage carried from the last check) unless `force` (Scan audio again › Everything); albums asked by name are
        always scanned. Cancelled, it ends "stopped" with the albums done kept."""
        whole = folders is None
        with self._lock:
            if self._audio_scan_job:
                return {"job_id": self._audio_scan_job}
            if whole:
                self._ensure_library()
                folders = [a.folder for a in (self.library.albums if self.library else [])]
            todo = list(folders)
            root = self._library() if whole else None

            def run(job: Job):
                emit = self.jobs.progress(job)
                done, failed, problems = 0, [], 0
                heard: dict = {}  # FLAC -> the album pass's damage answer (integrity.test_file)
                # a rescan of the library skips the albums unchanged since their last scan; progress, the total and
                # the estimate count only the albums scanned (timed by their own size, never the library's estimate)
                if whole:
                    plan, same = self._scan_plan(todo, force)
                    scan = [f for f, _files in plan]
                else:
                    scan, same = todo, []
                guess = self._scan_seconds(scan)
                # progress counts songs as they finish (several at once, across albums), and albums as they're kept
                emit({"stage": "albums", "album": 0, "albums": len(scan), "estimate": guess, "skipped": len(same)})
                problems += sum(1 for _f, _files, entry in same if _report_problem(entry, self.settings.quality_check))
                tally = {"done": 0, "problems": 0}

                def album_done(folder: str, entry: dict | None, reason: str | None) -> None:
                    if entry is None:
                        failed.append({"folder": folder, "reason": reason})
                        return
                    tally["done"] += 1
                    tally["problems"] += 1 if _report_problem(entry, self.settings.quality_check) else 0

                try:
                    self._scan_songs(
                        scan,
                        job.cancelled,
                        lambda e: emit(
                            {"stage": "albums", **e, "album": tally["done"], "estimate": guess, "skipped": len(same)}
                        ),
                        album_done,
                        heard,
                    )
                    done, problems = tally["done"], problems + tally["problems"]
                    damaged = None
                    if whole and not job.cancelled():
                        # built from what the album pass tested: only the FLACs it didn't reach (loose files,
                        # folders to sort) are tested here
                        previous = integrity.load(root)
                        known: dict = {}
                        for _f, files, entry in same:  # unchanged albums: the last check's word, when it can vouch
                            known.update(integrity.carried(root, previous, files, entry.get("at") or 0))
                        known.update(heard)
                        report = integrity.from_findings(
                            root,
                            known,
                            progress=lambda e: emit({**e, "stage": "damage"}),
                            cancel=job.cancelled,
                            previous=previous,
                        )
                        integrity.save(report, root)
                        self.broadcast({"type": "integrity"})
                        damaged = len(report.get("damaged") or [])
                    stopped = job.cancelled()
                    if whole:
                        with self._lock:
                            self._audio_reports()["last"] = {
                                "at": time.time(),
                                "albums": done + len(same),
                                "of": len(todo),
                                "scanned": done,
                                "skipped": len(same),
                                "stopped": stopped,
                            }
                            self._save_audio_reports()
                    return {
                        "albums": done + len(same),
                        "total": len(todo),
                        "scanned": done,
                        "skipped": len(same),
                        "failed": failed,
                        "problems": problems,
                        "damaged": damaged,
                        "stopped": stopped,
                    }
                finally:
                    with self._lock:
                        self._audio_scan_job = None
                    self.broadcast({"type": "audio-report"})

            label = "scan every album's audio" if whole else f"scan {len(todo)} album(s)"
            self._audio_scan_job = self.jobs.submit("scan", label, run).id
            return {"job_id": self._audio_scan_job}

    def audio_report(self, folder: str) -> dict:
        """The album's last Scan audio report for its page: {"scanned": False} before one; else when, whether the
        audio changed since ("stale"), the verdict, the problems, and each song's measurements (cached, nothing
        measured here)."""
        album, files, rel = self._forensics_files(folder)
        with self._lock:
            entry = self._audio_reports()["albums"].get(folder)
        if not entry:
            return {"scanned": False, "scanning": self._audio_scan_job}
        tracks = {}
        for p in files:
            a = audio.cached_analysis(p) if self.settings.quality_check and _lossless(p) else None
            if a:
                tracks[rel(p)] = {**a, "call": decide.track_verdict(a)}
        return {
            "scanned": True,
            "at": entry["at"],
            "stale": entry.get("signature") != library_index.signature(files),
            "quality": decide.shown(entry.get("quality"), self.settings.quality_check),
            "forensics": _plain_damage(entry.get("forensics") or {}),
            "tracks": tracks,
            "quality_check": self.settings.quality_check,
            "limits": REPORT_LIMITS,
            "scanning": self._audio_scan_job,
        }

    def audio_summary(self) -> dict:
        """Tools › Scan audio's page: when the library was last scanned and every album whose report found something
        (a verdict less than its files say, or a problem a listener acts on)."""
        self._ensure_library()
        on = self.settings.quality_check
        entries = {a.folder: a for a in (self.library.albums if self.library else [])}
        with self._lock:
            data = self._audio_reports()
            albums = dict(data["albums"])
            last = dict(data["last"])
        found = []
        for folder, entry in albums.items():
            e = entries.get(folder)
            if not e or not _report_problem(entry, on):
                continue
            q = decide.shown(entry.get("quality"), on)
            found.append(
                {
                    "folder": folder,
                    "album": e.album or folder,
                    "artist": e.artist,
                    "verdict": q.get("verdict"),
                    "quality": q,
                    "facts": [
                        f.get("kind") for f in ((entry.get("forensics") or {}).get("facts") or {}).get("facts") or []
                    ],
                    "at": entry.get("at"),
                }
            )
        found.sort(key=lambda x: (x["artist"] or "").lower() + "/" + (x["album"] or "").lower())
        scanned = sum(1 for f in albums if f in entries)
        return {
            "last": last,
            "scanned": scanned,
            "albums": len(entries),
            "found": found,
            "running": self._audio_scan_job,
        }
