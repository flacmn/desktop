"""Send to phone, the network side: a second, small server on the home network that answers only flacmn on the phone.

The app's own server stays on 127.0.0.1. This one listens on every network address, only while Send to phone is open,
and serves exactly the protocol in the flacmn-mobile repo's docs/receive-from-desktop.md:

    POST /phone/pair   {"code", "device"} -> {"token", "id", "name"}   the 6-digit code shown on this computer; 401
                                          when wrong. id and name are the Bonjour TXT ones, so an address typed on
                                          the phone matches the computer Bonjour finds
    GET  /phone/albums                    -> {"albums": [...]}  the albums on offer (Bearer token)
    GET  /phone/file?album=&path=         -> the file's bytes   only files on offer (Bearer token)
    GET  /phone/matrix                    -> matrix.json.gz     the listening matrix, gzipped JSON (Bearer token);
                                          with an ETag, so If-None-Match gets 304 when it's unchanged; 404 before
                                          one is built (`libmn matrix`)
    POST /phone/routes {"storage": {"free", "total"}}  the phone's space in bytes (Bearer token), to mark a size
                                          that won't fit; any "routes" sent are ignored

Keeping the phone in step (phonesync.py; the protocol doc's "Keeping the phone in step"):

    GET  /phone/albums                    -> also {"remove": [dir]}: folders to take off the phone
    GET  /phone/file  with Range: bytes=n-  -> 206 and the rest, so a cut-off file resumes; every answer has an
                                          ETag (the file's SHA-256, else its size and time) and Last-Modified, and
                                          an If-Range that no longer matches gets the whole file (200): iOS's
                                          background downloader resumes a cut-off file only with these
    POST /phone/have  {"albums": [{"dir", "size"}], "removed": [dir]}   what the phone holds, and what was taken off
                                          on the phone (dropped from On my phone here, so it isn't sent again)
    POST /phone/plays {"plays": [{"dir", "path", "at"}]}  songs played on the phone -> {"added"}
    GET  /phone/playlists                 -> {"playlists": [{"id", "name", "updated", "tracks": [{"dir", "path"}]}]}
    PUT  /phone/playlists  the phone's, merged (newer wins; songs only here are kept) -> the same as GET

Checking each file, what the phone plays, and choosing albums on the phone:

    GET  /phone/albums                    -> each file also has "sha256" (of what is sent); "preparing": true while
                                          albums are being got ready (converted), so the phone asks again
    POST /phone/pair, POST /phone/have    may carry {"platform": "ios", "plays": ["flac", "aac", ...]}: kept per
                                          phone (phone.Pairings); Ogg Vorbis and Opus go as AAC 256 unless every
                                          paired phone plays them
    GET  /phone/library?offset=&limit=    -> {"albums": [{"id", "title", "artist", "year", "quality", "size",
                                          "cover"?, "on_phone"?}], "total", "offset"}: the whole library, A to Z,
                                          a page at a time (500 at most)
    GET  /phone/cover?id=                 -> a small JPEG of the album's cover (the lists' 128 px one)
    POST /phone/want {"albums": [id]}     -> {"added", "albums": [{"id", "format"}]}: put on On my phone at the size
                                          Send Music starts on (Medium), as if picked here, then got ready

Custom tags (owner, 2026-12-09; the protocol doc's "Custom tags"):

    GET  /phone/albums                    -> "custom_tags": [{"name", "key", "options"}] ([] when Settings has none), and
                                          each album its "custom": {KEY: value} (from its first song), for the
                                          phone's filters

At start-up, while the albums On my phone are offered again (`preparing`), these wait for the offer (up to two
minutes), so the phone's plays and playlists are matched against the albums it has; plays and playlists answer 503
rather than an empty answer if it takes longer.

It is found over Bonjour as _flacmn._tcp with TXT id (this computer's, kept) and name. Its port is kept across
launches when it's free, so an address typed on the phone (host:port) keeps working. A wrong code five times over
makes a new one. Only a hash of each phone's token is kept on disk (phone.Pairings). Every step is broadcast as a
{"type": "phone", ...} event for the Send to phone screen.
"""

from __future__ import annotations

import email.utils
import hashlib
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from collections.abc import Callable

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from .. import folders as music_folders, matrix, phone, phonesync, playlists
from . import phonestorage

SERVICE = "_flacmn._tcp.local."
CHUNK = 1 << 20
WRONG_CODES = 5
NET_POLL = 10  # seconds between looks at this computer's addresses (a new Wi-Fi: Bonjour says the new ones)
READY_WAIT = 120  # seconds the sync waits for the albums on the phone to be offered again, at start-up


def lan_addresses() -> list:
    """This computer's IPv4 addresses on its networks (not loopback)."""
    try:
        import ifaddr

        out = [
            ip.ip
            for a in ifaddr.get_adapters()
            for ip in a.ips
            if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254."))
        ]
    except Exception:
        out = []
    if not out:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing address
                out = [s.getsockname()[0]]
        except OSError:
            out = []
    return list(dict.fromkeys(out))


def free_port(preferred: int = 0) -> int:
    """`preferred` when it's free (the port used last time, so an address typed on the phone keeps working), else a
    free one."""
    for want in ([preferred] if preferred else []) + [0]:
        try:
            with socket.socket() as s:
                if sys.platform != "win32":  # as uvicorn binds: a port whose last connections are still
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # closing (TIME_WAIT) is free
                s.bind(("0.0.0.0", want))
                return s.getsockname()[1]
        except OSError:
            continue
    raise OSError("no free port")


class PhoneLink:
    def __init__(
        self,
        broadcast: Callable[[dict], None],
        pairings: phone.Pairings | None = None,
        advertise: bool = True,
        on_phone: phonesync.OnPhone | None = None,
        plays: phonesync.Plays | None = None,
        lists: playlists.Store | None = None,
        root: Callable[[], Path] | None = None,
        colours: Callable[[], dict] | None = None,
        library: Callable[[], list] | None = None,
        want: Callable[[list], dict] | None = None,
        cover: Callable[[str], tuple] | None = None,
        plays_changed: Callable[[], None] | None = None,
        custom: Callable[[list], tuple] | None = None,
    ):
        self.broadcast = broadcast
        self.colours = colours or dict  # {album folder: "#rrggbb"}: colours chosen by hand, sent with the albums
        self.pairings = pairings or phone.Pairings()
        self.on_phone = on_phone or phonesync.OnPhone()
        self.plays = plays or phonesync.Plays()
        self.lists = lists or playlists.Store()
        self.root = root  # the music folder, to match the phone's songs with this library's files
        self.advertise = advertise
        self.library = library  # () -> [{"folder", "title", "artist", "year", "quality", "size", ...}]
        self.want = want  # [folder] -> {"albums": [{"folder", "format"}]}: put on the phone
        self.cover = cover  # folder -> (bytes or Path, mime): a small cover
        self.plays_changed = plays_changed  # a phone said it plays other formats: offer the albums again
        self.custom = custom  # [folder] -> ([categories], {folder: {KEY: value}}): Settings › Custom tags
        self.getting: Callable[[], bool] = lambda: False  # albums being got ready: the phone is told to ask again
        self._ids: dict = {}  # library album id -> folder (library_rows)
        self.name = phone.computer_name()
        self.code = ""
        self.wrong = 0
        self.port = 0
        self.offer: dict = {}  # album id -> phone.SendAlbum
        self.sent: dict = {}  # album id -> {file path: bytes the phone has of it}
        self.cabled: dict = {}  # album folder -> its folder on the phone, copied there by cable (this run)
        self.cabling: set = set()  # album folders going by cable now: not offered over the Wi-Fi meanwhile
        self.stopped: set = set()  # album ids taken back by Stop: their files answer 410, so the phone goes on
        self.seen: dict | None = None  # {"device", "at"}: the last phone that asked for the albums
        self.matrix_path = matrix.default_path()  # built by `libmn matrix`; served as it is
        self._server = None
        self._thread: threading.Thread | None = None
        self._zc = None
        self._addrs: list = []  # the addresses Bonjour says now
        self._watching = threading.Event()  # set to stop the address watch
        self._lock = threading.Lock()
        self._ready = threading.Event()  # cleared while the albums on the phone are being offered again (preparing)
        self._ready.set()

    # ---- running ---------------------------------------------------------------------------------------------------
    def new_code(self) -> str:
        self.code, self.wrong = f"{secrets.randbelow(10**6):06d}", 0
        return self.code

    def start(self) -> dict:
        with self._lock:
            if self._server is None:
                import uvicorn

                self.new_code()
                self.port = free_port(self.pairings.port())
                self.pairings.set_port(self.port)
                config = uvicorn.Config(
                    self.app(),
                    host="0.0.0.0",
                    port=self.port,
                    log_level="warning",
                    lifespan="off",
                    timeout_graceful_shutdown=2,
                )
                self._server = uvicorn.Server(config)
                self._thread = threading.Thread(target=self._server.run, daemon=True, name="phone-link")
                self._thread.start()
                deadline = time.monotonic() + 10
                while not self._server.started and time.monotonic() < deadline:
                    time.sleep(0.05)
                if self.advertise:
                    self._register()
                    self._watching.clear()
                    threading.Thread(target=self._watch_addresses, daemon=True, name="phone-link-addresses").start()
        return self.status()

    def _watch_addresses(self) -> None:
        while not self._watching.wait(NET_POLL):
            try:
                self.refresh_addresses()
            except Exception:  # the next poll tries again
                pass

    def refresh_addresses(self) -> bool:
        """Bonjour again with this computer's addresses when they've changed (a move to another network, Wi-Fi back
        after sleep), so the phone finds it without Send to phone being closed and opened. True when it re-registered."""
        now = lan_addresses()
        with self._lock:
            if self._server is None or not self.advertise or sorted(now) == sorted(self._addrs):
                return False
            self._unregister()
            self._register(now)
        self.broadcast({"type": "phone", "event": "addresses", "addresses": now})
        return True

    def _unregister(self) -> None:
        if self._zc is not None:
            try:
                self._zc.unregister_all_services()
                self._zc.close()
            except Exception:  # zeroconf is already shut down
                pass
            self._zc = None

    def _register(self, addresses: list | None = None) -> None:
        self._addrs = list(addresses if addresses is not None else lan_addresses())
        try:
            from zeroconf import ServiceInfo, Zeroconf

            addrs = [socket.inet_aton(a) for a in self._addrs]
            label = self.name.replace(".", " ")[:60]
            info = ServiceInfo(
                SERVICE,
                f"{label}.{SERVICE}",
                addresses=addrs,
                port=self.port,
                properties={"id": self.pairings.computer_id(), "name": self.name},
                server=f"flacmn-{self.pairings.computer_id()}.local.",
            )
            self._zc = Zeroconf()
            self._zc.register_service(info, allow_name_change=True)
            self._info = info
        except Exception:  # the phone can still be pointed at the address by hand
            self._zc = None
            self.broadcast(
                {
                    "type": "phone",
                    "event": "error",
                    "message": "Bonjour isn't working on this computer: type its address on the phone",
                }
            )

    def stop(self) -> None:
        self._watching.set()
        with self._lock:
            self._unregister()
            if self._server is not None:
                self._server.should_exit = True
                self._server = None
            thread, self._thread = self._thread, None
        if thread is not None:  # stopped means stopped: no file still being served, and
            thread.join(timeout=10)  # the port free for the next start

    def status(self) -> dict:
        return {
            "running": self._server is not None,
            "name": self.name,
            "code": self.code,
            "port": self.port,
            "addresses": lan_addresses(),
            "phones": self.pairings.phones(),
            "seen": self.seen,
            "offer": [self._album_state(a) for a in self.offer.values()],
        }

    def _album_state(self, a: phone.SendAlbum) -> dict:
        held = [have.get(a.dir, 0) for have in self.on_phone.have().values()]
        return {
            "id": a.id,
            "folder": a.folder,
            "title": a.title,
            "artist": a.artist,
            "format": a.format,
            "size": a.size,
            "sent": min(sum(self.sent.get(a.id, {}).values()), a.size),
            "on_phone": any(h >= a.size for h in held) or self.cabled.get(a.folder) == a.dir,
        }

    # ---- the phone's songs as this library's files, and back ---------------------------------------------------------
    def _songs(self) -> dict:
        """(phone dir, path) -> the song's path in the music folder, for every audio file on offer."""
        root = Path(self.root()).resolve() if self.root else None
        out = {}
        for a in self.offer.values():
            for f in a.files:
                if f.path.lower().endswith(tuple(phone.AUDIO)):
                    if root is None:
                        rel = f"{a.folder}/{f.path}"
                    else:  # the main folder's, or an "Also read" folder's ("@<id>/...")
                        rel = music_folders.key_of(root, Path(f.src))
                        if rel is None:
                            continue
                    out[(a.dir, f.path)] = rel
        return out

    def phone_playlists(self) -> dict:
        back = {rel: {"dir": d, "path": p} for (d, p), rel in self._songs().items()}
        out = []
        for pl in self.lists.all():
            out.append(
                {
                    "id": pl.id,
                    "name": pl.name,
                    "updated": int(pl.updated),
                    "tracks": [back[t] for t in pl.tracks if t in back],
                }
            )
            if pl.id == playlists.LIKED_ID:  # each like and unlike of a song on the phone, with its time
                out[-1]["marks"] = [
                    {**back[s], "liked": bool(m[0]), "at": int(m[1])} for s, m in pl.marks.items() if s in back
                ]
        return {"playlists": out}

    def merge_playlists(self, incoming: list) -> dict:
        songs = self._songs()
        on_phone = set(songs.values())
        mine = {pl.id: pl for pl in self.lists.all()}
        for pl in incoming:
            if not isinstance(pl, dict):
                continue
            pid, updated = str(pl.get("id") or ""), float(pl.get("updated") or 0)
            if pl.get("deleted"):
                if pid in mine and pid != playlists.LIKED_ID and updated >= mine[pid].updated:
                    self.lists.delete(pid)
                continue
            tracks = [
                songs[(t.get("dir"), t.get("path"))]
                for t in pl.get("tracks") or []
                if isinstance(t, dict) and (t.get("dir"), t.get("path")) in songs
            ]
            name = str(pl.get("name") or "").strip() or "Playlist"
            if pid == playlists.LIKED_ID:  # merged song by song (playlists.merge_liked)
                marks = {
                    songs[(m.get("dir"), m.get("path"))]: [1 if m.get("liked") else 0, float(m.get("at") or 0)]
                    for m in pl.get("marks") or []
                    if isinstance(m, dict) and (m.get("dir"), m.get("path")) in songs
                }
                self.lists.merge_liked(tracks, marks, on_phone, updated > mine[pid].updated)
                continue
            if not pid:  # made on the phone
                if tracks:
                    self.lists.create(name, tracks)
            elif pid not in mine:  # deleted here: it stays deleted (the phone drops it)
                continue
            elif updated > mine[pid].updated:
                self.lists.update(pid, name=name, tracks=phonesync.merge_tracks(mine[pid].tracks, tracks, on_phone))
        return self.phone_playlists()

    # ---- what is on offer ------------------------------------------------------------------------------------------
    def set_offer(self, albums: list) -> None:
        self.offer = {a.id: a for a in albums}
        self.stopped -= set(self.offer)  # sent again
        self.sent = {a.id: self.sent.get(a.id, {}) for a in albums}
        self._ready.set()
        self.broadcast({"type": "phone", "event": "offer", "status": self.status()})

    def stop_albums(self, folders: list) -> None:
        """Take these albums off the offer mid-send (Stop): a file of theirs the phone asks for next answers 410."""
        gone = {i for i, a in self.offer.items() if a.folder in folders}
        self.set_offer([a for i, a in self.offer.items() if i not in gone])
        self.stopped |= gone

    def preparing(self) -> None:
        """The albums on the phone are being offered again (at start-up): until set_offer (or ready), the phone's sync
        waits, so its plays and playlists are matched against the albums it has, not an empty offer (which would drop
        its plays and empty its synced playlists)."""
        self._ready.clear()

    def ready(self) -> None:
        self._ready.set()

    def _wait_ready(self, strict: bool = False) -> None:
        if not self._ready.wait(READY_WAIT) and strict:
            raise HTTPException(503, "still getting the albums ready; try again in a moment")

    # ---- the phone's API -------------------------------------------------------------------------------------------
    def app(self):
        api = FastAPI(title="flacmn phone link", docs_url=None, redoc_url=None, openapi_url=None)

        def device_of(request: Request) -> str:
            auth = request.headers.get("authorization", "")
            device = self.pairings.device_for(auth[7:].strip() if auth.lower().startswith("bearer ") else "")
            if device is None:
                raise HTTPException(401, "pair this phone first")
            return device

        @api.post("/phone/pair")
        def pair(body: dict = Body(...)):
            code = "".join(ch for ch in str(body.get("code", "")) if ch.isdigit())
            if not self.code or not secrets.compare_digest(code, self.code):
                self.wrong += 1
                if self.wrong >= WRONG_CODES:
                    self.new_code()
                    self.broadcast({"type": "phone", "event": "code", "code": self.code})
                raise HTTPException(401, "that is not the code shown on the computer")
            device = str(body.get("device") or "A phone")[:80]
            had = self.pairings.plays()
            token = self.pairings.add(device, body)  # with what it is and plays, when it says
            if self.pairings.plays() != had and self.plays_changed:
                self.plays_changed()
            self.new_code()  # each code pairs one phone
            self.seen = {"device": device, "at": time.time()}
            self.broadcast({"type": "phone", "event": "paired", "device": device, "status": self.status()})
            return {"token": token, "id": self.pairings.computer_id(), "name": self.name}

        @api.get("/phone/albums")
        def albums(request: Request):
            device = device_of(request)
            self._wait_ready()
            self.seen = {"device": device, "at": time.time()}
            self.broadcast({"type": "phone", "event": "seen", "device": device, "status": self.status()})
            # an album's colour chosen by hand on the computer goes with it, so the phone washes it the same
            chosen = self.colours()
            # Settings › Custom tags with each album's values, and the categories, for the phone's filters (owner,
            # 2026-12-09; flacmn-mobile docs/receive-from-desktop.md, "Custom tags")
            cats, values = self.custom([a.folder for a in self.offer.values()]) if self.custom else ([], {})
            out = {
                "albums": [
                    {
                        **a.offer(),
                        **({"colour": chosen[a.folder]} if a.folder in chosen else {}),
                        **({"custom": values[a.folder]} if a.folder in values else {}),
                    }
                    for a in self.offer.values()
                    if a.folder not in self.cabling  # one way at a time: two writing one folder left parts behind
                ],
                "remove": self.on_phone.removals(),
            }
            if self.custom:
                out["custom_tags"] = cats  # [] too: the phone drops categories removed here
            if self.getting():
                out["preparing"] = True  # albums being got ready: ask again in a moment
            return out

        @api.post("/phone/have")
        def have(request: Request, body: dict = Body(...)):
            device = device_of(request)
            albums = list(body.get("albums") or [])
            held = [a.get("dir") for a in albums if isinstance(a, dict)]
            folders = self.on_phone.taken_off(device, list(body.get("removed") or []), held)  # off the list here
            if folders:
                self.on_phone.drop(folders)
                self.set_offer([a for a in self.offer.values() if a.folder not in folders])
            self.on_phone.set_have(device, albums)
            if self.pairings.set_plays(device, body) and self.plays_changed:
                self.plays_changed()  # e.g. an Android phone: Ogg and Opus as they are
            self.broadcast({"type": "phone", "event": "have", "device": device, "status": self.status()})
            return {"ok": True}

        @api.post("/phone/plays")
        def plays(request: Request, body: dict = Body(...)):
            device = device_of(request)
            self._wait_ready(strict=True)
            songs = self._songs()
            found = [
                (songs[(p.get("dir"), p.get("path"))], int(p.get("at") or 0))
                for p in body.get("plays") or []
                if isinstance(p, dict) and (p.get("dir"), p.get("path")) in songs
            ]
            return {"added": self.plays.add(device, found)}

        @api.get("/phone/playlists")
        def get_playlists(request: Request):
            device_of(request)
            self._wait_ready(strict=True)
            return self.phone_playlists()

        @api.put("/phone/playlists")
        def put_playlists(request: Request, body: dict = Body(...)):
            device_of(request)
            self._wait_ready(strict=True)
            out = self.merge_playlists(list(body.get("playlists") or []))
            self.broadcast({"type": "playlists"})
            return out

        @api.post("/phone/routes")
        def routes(request: Request, body: dict = Body(...)):
            device = device_of(request)
            storage = (
                phonestorage.report_storage(device, body["storage"]) if isinstance(body.get("storage"), dict) else {}
            )
            self.broadcast({"type": "phone", "event": "routes", "device": device})
            return {"storage": storage}

        @api.get("/phone/matrix")
        def listening_matrix(request: Request):
            device_of(request)
            try:
                data = self.matrix_path.read_bytes()
            except OSError:
                raise HTTPException(404, "no listening matrix yet") from None
            tag = '"' + hashlib.sha1(data).hexdigest() + '"'
            if request.headers.get("if-none-match") == tag:
                return Response(status_code=304, headers={"ETag": tag})
            return Response(data, media_type="application/gzip", headers={"ETag": tag})

        @api.get("/phone/file")
        def file(request: Request, album: str, path: str):
            device_of(request)
            a = self.offer.get(album)
            f = next((f for f in a.files if f.path == path), None) if a else None
            if f is None and album in self.stopped:
                raise HTTPException(410, "stopped on the computer")
            if f is None:
                raise HTTPException(404, "not on offer")
            src = Path(f.made or f.src)
            if not src.is_file() or src.stat().st_size != f.size or (f.stamp and src.stat().st_mtime_ns != f.stamp):
                raise HTTPException(404, "the file changed since it was offered; send the album again")
            st = src.stat()
            tag = f'"{f.sha256}"' if f.sha256 else f'"{f.size}-{st.st_mtime_ns}"'
            marks = {
                "ETag": tag,
                "Last-Modified": email.utils.formatdate(st.st_mtime, usegmt=True),
                "Accept-Ranges": "bytes",
            }
            start = 0  # Range: bytes=n- resumes a file the phone has part of
            rng = request.headers.get("range", "")
            if_range = request.headers.get("if-range")  # the part is of another version: the whole file instead
            if if_range and if_range not in (tag, marks["Last-Modified"]):
                rng = ""
            if rng.startswith("bytes=") and rng[6:].rstrip("-").isdigit() and rng.endswith("-"):
                start = int(rng[6:-1])
                if start >= f.size:
                    raise HTTPException(
                        416, "the phone has all of it", headers={"Content-Range": f"bytes */{f.size}", **marks}
                    )

            def stream():
                got = self.sent.setdefault(album, {})  # per file, so a file fetched again isn't counted twice
                with open(src, "rb") as fh:
                    fh.seek(start)
                    got[path] = done = start
                    while chunk := fh.read(CHUNK):
                        done += len(chunk)
                        got[path] = done
                        yield chunk
                self.broadcast({"type": "phone", "event": "progress", "album": self._album_state(a)})

            if start:
                return StreamingResponse(
                    stream(),
                    status_code=206,
                    media_type="application/octet-stream",
                    headers={
                        "Content-Length": str(f.size - start),
                        **marks,
                        "Content-Range": f"bytes {start}-{f.size - 1}/{f.size}",
                    },
                )
            return StreamingResponse(
                stream(), media_type="application/octet-stream", headers={"Content-Length": str(f.size), **marks}
            )

        # ---- the library, for choosing albums on the phone ------------------------------------------------------
        @api.get("/phone/library")
        def library(request: Request, offset: int = 0, limit: int = LIBRARY_PAGE):
            device_of(request)
            if self.library is None:
                raise HTTPException(404, "not offered")
            rows = self.library_rows()
            offset, limit = max(0, offset), max(1, min(LIBRARY_PAGE, limit))
            return {"albums": rows[offset : offset + limit], "total": len(rows), "offset": offset}

        @api.get("/phone/cover")
        def cover(request: Request, id: str):
            device_of(request)
            folder = self._ids.get(id) or self._library_ids().get(id)
            if folder is None or self.cover is None:
                raise HTTPException(404, "no such album")
            try:
                data, mime = self.cover(folder)
            except Exception:
                raise HTTPException(404, "no cover") from None
            body = Path(data).read_bytes() if isinstance(data, Path) else data
            return Response(body, media_type=mime, headers={"Cache-Control": "max-age=86400"})

        @api.post("/phone/want")
        def want(request: Request, body: dict = Body(...)):
            device = device_of(request)
            if self.want is None:
                raise HTTPException(404, "not offered")
            ids = self._library_ids()
            folders = [ids[i] for i in body.get("albums") or [] if isinstance(i, str) and i in ids]
            if not folders:
                return {"added": 0, "albums": []}
            got = self.want(folders)
            self.broadcast({"type": "phone", "event": "want", "device": device, "folders": folders})
            back = {f: i for i, f in ids.items()}
            return {
                "added": len(folders),
                "albums": [
                    {"id": back[a["folder"]], "format": a["format"]}
                    for a in got.get("albums", [])
                    if a.get("folder") in back
                ],
            }

        return api

    def _library_ids(self) -> dict:
        """id -> library folder, for every album in the library (built with library_rows)."""
        if not self._ids:
            self.library_rows()
        return self._ids

    def library_rows(self) -> list:
        """The library's albums as /phone/library lists them, A to Z by artist then title."""
        held = set()
        for have in self.on_phone.have().values():
            held.update(have)
        on = self.on_phone.albums()
        rows, ids = [], {}
        for a in sorted(
            self.library() if self.library else [],
            key=lambda a: (str(a.get("artist", "")).casefold(), str(a.get("title", "")).casefold()),
        ):
            aid = album_id(a["folder"])
            ids[aid] = a["folder"]
            row = {
                "id": aid,
                "title": a.get("title", ""),
                "artist": a.get("artist", ""),
                "year": a.get("year", ""),
                "quality": a.get("quality", ""),
                "size": int(a.get("size") or 0),
            }
            if a.get("mixed"):
                row["mixed"] = True
            if a.get("cover"):
                row["cover"] = f"/phone/cover?id={aid}"
            if a["folder"] in on:
                row["on_phone"] = True  # on "On my phone" here: sent, or being sent
            rows.append(row)
        self._ids = ids
        return rows


LIBRARY_PAGE = 500


def album_id(folder: str) -> str:
    """A library album's id for the phone: short, the same each time, not its folder."""
    return hashlib.sha1(("library\0" + folder).encode()).hexdigest()[:12]
