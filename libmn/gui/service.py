"""The GUI's application core: everything the API can do, without HTTP. server.py is a thin layer over this.

The music folder's index, the albums opened on their own and the last health check live in memory; settings are kept
on disk. The last health check is also read back from its cache when the app opens, and brought up to date in the
background whenever the music folder's drive is plugged in (watch_library).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from .. import (
    __version__,
    binaries,
    customtags,
    estimates,
    health,
    library_index,
    naming,
    paths,
    playlists,
    tagging,
)
from .. import (
    musicbrainz as mb,
)
from . import trace
from .albumcovers import AlbumCovers
from .albums import Albums
from .audioscan import AudioScan
from .capturing import Capturing
from .cds import CDs
from .cleaning import Cleaning
from .connections import Connections
from .decks import Decks
from .forensics import Forensics
from .healthcheck import HealthCheck
from .healthfixes import HealthFixes
from .jobs import JobManager
from .playlistapp import PlaylistApp
from .sending import Sending
from .settings import Settings


def _overlaps(a: Path, b: Path) -> bool:
    """Is one folder the other, or inside it? (Resolved when they're there.)"""
    a = a.resolve() if a.is_dir() else a
    b = b.resolve() if b.is_dir() else b
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _bytes(files: list) -> int:
    total = 0
    for p in files:
        try:
            total += p.stat().st_size
        except OSError:
            continue
    return total


class App(
    Albums,
    HealthCheck,
    HealthFixes,
    AlbumCovers,
    PlaylistApp,
    Forensics,
    Capturing,
    AudioScan,
    Connections,
    Sending,
    Decks,
    CDs,
    Cleaning,
):
    """Everything the API can do, as one object: its state and __init__ are here, and the areas are mixins (the modules imported above)."""

    def __init__(
        self,
        settings: Settings | None = None,
        mb_client: mb.MBClient | None = None,
        broadcast: Callable[[dict], None] | None = None,
    ):
        self.settings = settings or Settings.load()
        self._use_naming()
        self.mb = mb_client or mb.MBClient()
        self._listeners: list = []
        self._lock = threading.RLock()
        self._colour_lock = threading.Lock()  # the one worker sending chosen colours to decks
        self._colour_worker: threading.Thread | None = None
        self._colour_again = False
        if broadcast is not None:
            self._listeners.append(broadcast)
        self.jobs = JobManager(self.broadcast)
        self.library: library_index.LibraryIndex | None = None
        self._scan_job: str | None = None  # the music-folder read in progress, if any
        self._opened: dict = {}  # album folder opened on its own -> its AlbumEntry
        self.health_index: health.HealthReport | None = None
        self.album_checks: dict = {}  # folder -> AlbumHealth, albums checked on their own before a library check
        self._health_job: str | None = None
        self._health_quiet = False  # the running check is the background update, with the last report shown
        self._health_loaded = False  # the last check has been looked for in the cache
        self._library_present: bool | None = None  # the music folder was there at the last look (watch_tick)
        self._watch_stop: threading.Event | None = None
        self.suggestions: dict = {}  # folder -> the best MusicBrainz match found for an album without IDs
        self._suggest_job: str | None = None
        self._sweep_job: str | None = None  # the quality sweep in progress, if any
        self._forensics: dict = {}  # album folder -> findings from the latest audio scan
        self._audio_scan_job: str | None = None  # Scan audio in progress, if any
        self._audio_report_cache: dict | None = None  # audio-reports.json: each album's last Scan audio report
        self.playlists = playlists.Store()
        self._link = None  # Send to phone's network side (phonelink.PhoneLink), started when opened
        self._phone_jobs: list = []  # the phone's offer jobs, for "preparing" in /phone/albums
        self._offering = threading.Lock()  # one offer job at a time, so the last to finish has the latest list
        self._send_sizes: dict = {}  # folder -> ((signature, plays), {format: bytes}): Send's sizes, read from the files
        self._reoffers: set = set()  # offer jobs that only re-make what's on the phone (a send cancels them)
        self._cables: dict = {}  # iPhone serial -> {"serial", "name", "error"?}: plugged-in phones, opened once
        self._measuring: set = set()  # folders waiting to be read for them, by one thread in the background
        self._measure_lock = threading.Lock()
        self.cover_offers: dict = {}  # offer id -> covers.CoverOffer dict, from the last searches
        self._drive = None  # the CD drive (cd/drive.py), looked for at most every few seconds
        self._drive_looked = float("-inf")
        self._cd_job: str | None = None  # the rip or burn in progress: one at a time, the drive is busy
        self._burned = None  # (burn.Prepared, burner) of the last burn, for Verify
        self._capture_job: str | None = None  # the recording or level check in progress: one at a time
        self._capture_live: str | None = None  # the transfer recording now
        self._capture_stop = threading.Event()
        self._matrix_job: str | None = None  # the Connections build in progress, if any
        self._integrity_job: str | None = None  # the damage check in progress, if any
        self._source_cache: dict | None = None  # sources.json: other rippers' logs checked against the audio
        self._verdict_cache: dict | None = None  # quality.json: what Check quality found, per album
        self._decks = None  # Send Music › flacmn deck: the decks paired (deck.Decks)
        self._deck_finder = None  # and those found over Bonjour (deck.Finder), from first asked
        self._room = None  # Tune your room: the measuring in progress (room.Tuning)
        self._added_seen: dict = {}  # added folder id -> it was there at the last look (watch_tick)
        self._added_content: dict = {}  # added folder id -> its top levels at the last look
        self._added_unsorted: dict = {}  # added folder id -> folders in it not in Artist/Album (not listed)
        self._library_gen = 0  # bumped when the folders read change: an older read isn't kept
        self._sync_added()

    def listen(self, fn: Callable[[dict], None]) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    def broadcast(self, event: dict) -> None:
        trace.write("event", event=event)  # nothing unless LIBMN_TRACE is set (trace.py)
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:  # a listener that fails doesn't stop the others
                pass

    def shutdown(self) -> None:
        self._capture_stop.set()  # a side being recorded is closed as a whole file
        if self._watch_stop is not None:
            self._watch_stop.set()
        if self._link is not None:
            self._link.stop()
        if self._deck_finder is not None:
            self._deck_finder.stop()
        if self._drive is not None and hasattr(self._drive, "close"):
            self._drive.close()  # a disc image's open files (Windows can't delete them otherwise)

    def health(self) -> dict:
        return {
            "version": __version__,
            "tools": binaries.status(),
            "library": self.settings.library,
            "library_ok": bool(self.settings.library_path and self.settings.library_path.is_dir()),
            "cache": str(paths.cache_dir()),
            "config": str(paths.config_file()),
        }

    def _use_naming(self) -> None:
        """Settings › Naming is what every folder and file name follows (naming.py): Organize files, Merge, filing,
        CD rips and Digital in."""
        s = self.settings
        naming.use(s.folder_layout, s.song_layout, s.mark_singles)
        s.folder_layout, s.song_layout = naming.current().folder, naming.current().song
        tagging.set_custom(customtags.keys(s.custom_tags))

    def update_settings(self, values: dict) -> dict:
        before = self.settings.library
        rejected = self.settings.update(values)
        self._use_naming()
        if "library" in values and before and before != self.settings.library:
            self.settings.past_libraries = ([before] + [p for p in self.settings.past_libraries if p != before])[:20]
        self.settings.save()
        if "library" in values:
            main = self.settings.library_path
            if main is not None:  # a folder made the main one (or inside it, or holding it) is no
                self.settings.also_read = [
                    a
                    for a in self.settings.added_folders()  # longer also read
                    if not _overlaps(Path(a["path"]).expanduser(), main)
                ]
                self._sync_added()
            self.album_checks = {}
            self.settings.library_volume = self.settings.library_volume_path = ""
            if self.settings.library_path and self.settings.library_path.is_dir():
                self._remember_volume(self.settings.library_path)
            self.settings.save()
            self.health_index, self._health_loaded, self._library_present = None, False, None
            self._suggest_stop()
            self.suggestions = {}
            with self._lock:
                self.library = None
                if self._scan_job:  # a read of the old folder must not stand in for the new one
                    self.jobs.cancel(self._scan_job)
        return {"settings": self.settings.to_dict(), "rejected": rejected}

    def estimates(self) -> dict:
        """Each long job's estimate on this music folder and on the 50 GB example; the library job running or waiting."""
        lib = self.settings.library_path
        scan = None
        if lib and lib.is_dir():
            try:
                self._ensure_library()
                folders = [a.folder for a in (self.library.albums if self.library else [])]
                todo, same = self._scan_plan(folders, force=False)
                scan = {"bytes": sum(_bytes(files) for _f, files in todo), "albums": len(todo), "of": len(folders)}
            except Exception:  # noqa: BLE001 - then the whole library's size times it
                scan = None
        out = estimates.estimates(lib if lib and lib.is_dir() else None, scan=scan)
        j = self.jobs.library_job()
        out["busy"] = j.summary() if j else None
        return out
