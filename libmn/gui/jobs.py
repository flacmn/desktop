"""Background work for the GUI: one-off jobs (library scan, MusicBrainz lookup).

Every change is broadcast as an event dict, which the server forwards to the UI over a WebSocket:
    {"type": "job", "job": {...}}                          a job was queued, started, finished, failed or cancelled
    {"type": "progress", "job_id": ..., "stage": ...}      engine progress (events.py), throttled
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from collections.abc import Callable

from ..events import Cancelled

Broadcast = Callable[[dict], None]
PROGRESS_INTERVAL = 0.15  # seconds between progress events of one job (the last one always goes out)

# The long jobs that read or rewrite the whole library run one at a time, in the order asked, on a queue of their own.
# While one is queued or running, a change to the library's files from the window (Save tags, Organize, Rename, Undo) is
# refused with what it waits for (`guard`, HTTP 409). The quiet Health check update after a change ("health-update")
# isn't one of them.
LIBRARY_KINDS = frozenset(
    {
        "health",
        "integrity",
        "rename",
        "tidy",
        "loudness",
        "cdcheck",
        "organize",
        "confirm",
        "health-merge",
        "same-files",
        "scan",
    }
)
# what the window calls each library job, in the activity strip and in what a change waits for
TITLES = {
    "health": "Check library",
    "integrity": "Check files for damage",
    "rename": "Name songs",
    "tidy": "Clean tags",
    "scan": "Scan audio",
    "loudness": "Even loudness",
    "cdcheck": "Check CD rips",
    "organize": "Organize files",
    "confirm": "Saving MusicBrainz matches",
    "health-merge": "Merging folders",
    "same-files": "Moving extra copies",
}


def error_words(exc: BaseException) -> str:
    """A failed job's error as the person reads it: the app's own errors (and ValueError, which they are said with) in
    their words alone, never "BurnError: ..."; anything unexpected with its kind, to report."""
    if str(exc) and (isinstance(exc, ValueError) or type(exc).__module__.startswith("libmn")):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


class Busy(Exception):
    """A change to the library's files while a library job is queued or running."""


@dataclass
class Job:
    id: str
    kind: str  # search | test | deep | musicbrainz | library | analyze
    label: str
    state: str = "queued"  # queued | running | done | stopped | failed | cancelled
    started: float = 0.0  # when it began running (the time left is reckoned from here)
    progress: dict = field(default_factory=dict)
    result: object = None
    error: str = ""
    created: float = field(default_factory=time.time)
    finished: float = 0.0
    quiet: bool = False  # a read the screen shows itself: no "finished" line in the activity strip
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def summary(self, with_result: bool = False) -> dict:
        d = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "state": self.state,
            "progress": self.progress,
            "error": self.error,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "library": self.kind in LIBRARY_KINDS,
            "title": TITLES.get(self.kind, ""),
            "quiet": self.quiet,
            # Stop was pressed and the job is finishing what it's on (it ends "stopped", its work kept)
            "stopping": self.state == "running" and self.cancelled(),
        }
        if with_result:
            d["result"] = self.result
        return d

    def cancelled(self) -> bool:
        return self._cancel.is_set()


class JobManager:
    def __init__(self, broadcast: Broadcast, workers: int = 4):
        self.broadcast = broadcast
        self.jobs: dict = {}
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="libmn-job")
        self.library_pool = ThreadPoolExecutor(1, thread_name_prefix="libmn-library")  # LIBRARY_KINDS, in turn
        self._last_progress: dict = {}

    def _send(self, job: Job) -> None:
        self.broadcast({"type": "job", "job": job.summary(with_result=job.state in ("done", "stopped"))})

    def library_job(self) -> Job | None:
        """The library job running now, else the first one waiting; None when there's none."""
        live = [j for j in self.jobs.values() if j.kind in LIBRARY_KINDS and j.state in ("queued", "running")]
        return min(live, key=lambda j: (j.state != "running", j.created)) if live else None

    def guard(self, what: str) -> None:
        """Refuse a change to the library's files while a library job is queued or running. The library job itself (on
        the library queue's thread: saving MusicBrainz matches saves tags) is the one writer allowed."""
        if threading.current_thread().name.startswith("libmn-library"):
            return
        j = self.library_job()
        if j is not None:
            name = TITLES.get(j.kind, j.label)
            raise Busy(
                f"{name} is {'running' if j.state == 'running' else 'waiting to run'}: {what} after it, or cancel it."
            )

    def progress(self, job: Job) -> Callable[[dict], None]:
        def emit(event: dict) -> None:
            # a new step always goes out: a slow one (MusicBrainz) after a quick run of the last would otherwise show
            # the last step's words until it ends
            new_step = (event.get("stage"), event.get("step")) != (
                (job.progress or {}).get("stage"),
                (job.progress or {}).get("step"),
            )
            job.progress = event
            now = time.monotonic()
            final = event.get("state") in ("verified", "have") or event.get("stage") in (
                "found",
                "inspected",
                "decoded",
                "deep_done",
                "saved",
            )
            if final or new_step or now - self._last_progress.get(job.id, 0) >= PROGRESS_INTERVAL:
                self._last_progress[job.id] = now
                self.broadcast({"type": "progress", "job_id": job.id, **event})

        return emit

    def submit(self, kind: str, label: str, fn: Callable[[Job], object], quiet: bool = False) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, label=label, quiet=quiet)
        self.jobs[job.id] = job
        self._send(job)

        def run():
            if job.cancelled():
                job.state = "cancelled"
            else:
                job.state, job.started = "running", time.time()
                self._send(job)
                try:
                    job.result = fn(job)
                    # cancelled, a job that returns what it did so far ends "stopped" with that result kept; one that
                    # returns nothing, "cancelled"
                    job.state = ("stopped" if job.result is not None else "cancelled") if job.cancelled() else "done"
                except Cancelled:
                    job.state = "cancelled"
                except Exception as exc:  # a job's failure is reported, never kills the server
                    job.state, job.error = "failed", error_words(exc)
                    traceback.print_exc()
            job.finished = time.time()
            self._send(job)
            self._prune()

        (self.library_pool if kind in LIBRARY_KINDS else self.pool).submit(run)
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.state in ("done", "stopped", "failed", "cancelled"):
            return False
        job._cancel.set()
        if job.state == "queued":  # never started: it ends now, and the queue moves on past it
            job.state, job.finished = "cancelled", time.time()
        self._send(job)  # running: every screen says "Stopping…" until it ends
        return True

    def _prune(self, keep: int = 300) -> None:
        done = [j for j in self.jobs.values() if j.state in ("done", "stopped", "failed", "cancelled")]
        for j in sorted(done, key=lambda j: j.finished)[:-keep] if len(done) > keep else []:
            self.jobs.pop(j.id, None)
            self._last_progress.pop(j.id, None)


# ---- the download queue ------------------------------------------------------------------------------------------
