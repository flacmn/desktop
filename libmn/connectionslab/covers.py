"""Covers in Connections, fast on scroll.

An album you don't own: its Cover Art Archive front (250 px) fetched once by the server and kept for good in the cache
folder (`connlab-covers/<release group>.jpg`; a missing cover is remembered for a week), served from there. Covers are
fetched ahead in the background as soon as a list of albums is known (`warm`), a few at a time, so they're on disk
before they're scrolled to. Your own albums' thumbnails are made ahead the same way (`warm_own`).
"""

from __future__ import annotations

import queue
import re
import threading
import time
from pathlib import Path

import requests

from .. import paths

CAA = "https://coverartarchive.org/release-group/{rg}/front-250"
MISSING_FOR = 7 * 24 * 3600
WORKERS = 4
_RG = re.compile(r"^[0-9a-f-]{36}$")


def folder() -> Path:
    return paths.cache_dir() / "connlab-covers"


def _path(rg: str) -> Path:
    return folder() / f"{rg}.jpg"


def _missing(rg: str) -> Path:
    return folder() / f"{rg}.none"


class Covers:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "flacmn-desktop (Connections covers)")
        self._q: queue.Queue = queue.Queue()
        self._wanted: set = set()
        self._lock = threading.Lock()
        self._workers: list = []

    def get(self, rg: str) -> bytes | None:
        """The cover's bytes, fetched now if it isn't kept yet; None when it has none (or the archive is out of reach)."""
        if not _RG.match(rg or ""):
            return None
        p = _path(rg)
        try:
            return p.read_bytes()
        except OSError:
            pass
        try:
            if time.time() - _missing(rg).stat().st_mtime < MISSING_FOR:
                return None
        except OSError:
            pass
        return self._fetch(rg)

    def _fetch(self, rg: str) -> bytes | None:
        try:
            r = self.session.get(CAA.format(rg=rg), timeout=(4, 15))
        except requests.RequestException:
            return None  # out of reach: asked again next time
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        if r.status_code == 404:
            _missing(rg).write_text("", encoding="utf-8")
            return None
        if r.status_code != 200 or not r.content:
            return None
        tmp = _path(rg).with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_bytes(r.content)
        tmp.replace(_path(rg))
        return r.content

    def warm(self, rgs) -> None:
        """Fetches these covers in the background, in the order given, a few at a time."""
        with self._lock:
            for rg in rgs:
                if rg and _RG.match(rg) and rg not in self._wanted and not _path(rg).is_file():
                    self._wanted.add(rg)
                    self._q.put(("caa", rg))
            self._start()

    def warm_own(self, make, folders) -> None:
        """Your albums' thumbnails made ahead (`make(folder)`, the desktop's cached thumbnail)."""
        with self._lock:
            for f in folders:
                if f and ("own", f) not in self._wanted:
                    self._wanted.add(("own", f))
                    self._q.put(("own", (make, f)))
            self._start()

    def _start(self) -> None:
        self._workers = [t for t in self._workers if t.is_alive()]
        while len(self._workers) < WORKERS:
            t = threading.Thread(target=self._run, name="connlab-covers", daemon=True)
            t.start()
            self._workers.append(t)

    def _run(self) -> None:
        while True:
            try:
                kind, item = self._q.get(timeout=30)
            except queue.Empty:
                return
            try:
                if kind == "caa":
                    if self.get(item) is None:
                        with self._lock:
                            self._wanted.discard(item)  # out of reach: may be asked again
                else:
                    make, f = item
                    make(f)
            except Exception:  # one cover that can't be made leaves the rest
                pass
