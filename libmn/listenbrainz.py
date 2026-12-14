"""How many people play an album or an artist, from ListenBrainz's popularity API (api.listenbrainz.org/1/popularity).

ListenBrainz is MetaBrainz's listening-history service; its counts are keyed by MusicBrainz IDs, so they join to the
IDs our files carry. Used by the listening matrix (matrix.py) to rank the albums you don't own. Requests are paced
like MusicBrainz's (about one a second, longer when ListenBrainz says to wait) and every answer is cached on disk.

The response shapes here were read from ListenBrainz's documentation through search results, not from a live answer
(the session that wrote this couldn't reach it), so they're parsed defensively: check them against a real reply.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import requests

from . import paths
from .musicbrainz import USER_AGENT

API = "https://api.listenbrainz.org/1"
TTL = 30 * 24 * 3600
MIN_INTERVAL = 1.05
BATCH = 100  # MBIDs per popularity request


class LBError(RuntimeError):
    pass


def _counts(item: dict) -> tuple:
    return int(item.get("total_listen_count") or 0), int(item.get("total_user_count") or 0)


class LBClient:
    def __init__(
        self,
        cache_dir: Path | None = None,
        session=None,
        user_agent: str = USER_AGENT,
        min_interval: float = MIN_INTERVAL,
        keep: bool = False,
    ):
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.keep = keep  # True: an answer once fetched is used for good
        self.cache_dir = Path(cache_dir) if cache_dir else paths.cache_dir() / "listenbrainz"
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last = 0.0

    def _request(self, path: str, body=None):
        key = hashlib.sha1(json.dumps([path, body], sort_keys=True).encode()).hexdigest()
        cached = self.cache_dir / key[:2] / f"{key}.json"
        try:
            if self.keep or time.time() - cached.stat().st_mtime <= TTL:
                return json.loads(cached.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        delay, err = 2.0, ""
        for attempt in range(4):
            with self._lock:
                wait = self._last + self.min_interval - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            try:
                if body is None:
                    resp = self.session.get(f"{API}{path}", timeout=(10, 30))
                else:
                    resp = self.session.post(f"{API}{path}", json=body, timeout=(10, 30))
            except (requests.ConnectionError, requests.Timeout) as exc:
                err = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    data = resp.json()
                    try:
                        cached.parent.mkdir(parents=True, exist_ok=True)
                        tmp = cached.with_name(f"{cached.name}.{os.getpid()}.tmp")
                        tmp.write_text(json.dumps(data), encoding="utf-8")
                        os.replace(tmp, cached)
                    except OSError:
                        pass
                    return data
                if resp.status_code in (400, 404):
                    raise LBError(f"HTTP {resp.status_code} for {path}")
                err = f"HTTP {resp.status_code}"
                if resp.status_code == 429:  # ListenBrainz says how long until the limit resets
                    try:
                        time.sleep(min(60.0, float(resp.headers.get("X-RateLimit-Reset-In", delay))))
                    except ValueError:
                        time.sleep(delay)
                    continue
                if resp.status_code not in (500, 502, 503, 504):
                    raise LBError(f"{err} for {path}")
            if attempt < 3:
                time.sleep(delay)
                delay *= 2
        raise LBError(f"ListenBrainz did not answer: {err}")

    def top_release_groups(self, artist_id: str) -> list:
        """An artist's albums, most played first: [{"rg", "title", "artist", "artist_ids", "listens", "users"}]."""
        try:
            data = self._request(f"/popularity/top-release-groups-for-artist/{artist_id}")
        except LBError as exc:
            if "HTTP 404" in str(exc):
                return []
            raise
        out = []
        for item in data if isinstance(data, list) else data.get("payload", data.get("release_groups", [])) or []:
            rg = item.get("release_group") or {}
            mbid = item.get("release_group_mbid") or rg.get("release_group_mbid") or rg.get("mbid") or ""
            if not mbid:
                continue
            artist = item.get("artist") or {}
            ids = (
                artist.get("artist_mbids")
                or [a.get("artist_mbid") for a in artist.get("artists") or [] if a.get("artist_mbid")]
                or item.get("artist_mbids")
                or []
            )
            listens, users = _counts(item)
            out.append(
                {
                    "rg": mbid,
                    "title": rg.get("name") or item.get("release_group_name") or "",
                    "artist": artist.get("artist_credit_name") or artist.get("name") or item.get("artist_name") or "",
                    "artist_ids": list(ids),
                    "listens": listens,
                    "users": users,
                }
            )
        return out

    def _popularity(self, kind: str, ids: list) -> dict:
        """{mbid: (listens, users)} for release groups or releases; an MBID ListenBrainz has no counts for is left
        out."""
        out: dict = {}
        ids = list(dict.fromkeys(i for i in ids if i))
        for start in range(0, len(ids), BATCH):
            chunk = ids[start : start + BATCH]
            data = self._request(f"/popularity/{kind}", {f"{kind.replace('-', '_')}_mbids": chunk})
            items = data if isinstance(data, list) else data.get("payload", [])
            for mbid, item in zip(chunk, items):
                if not isinstance(item, dict):
                    continue
                key = item.get(f"{kind.replace('-', '_')}_mbid") or mbid
                if item.get("total_user_count") is not None or item.get("total_listen_count") is not None:
                    out[key] = _counts(item)
        return out

    def release_group_popularity(self, ids: list) -> dict:
        return self._popularity("release-group", ids)

    def release_popularity(self, ids: list) -> dict:
        return self._popularity("release", ids)
