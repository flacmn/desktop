"""Send Music › flacmn deck: albums from this library onto a flacmn deck's own SD card, over the
home network. The deck's side is the flacmn-pi repo's piplayer/phone.py; the protocol is its docs/receive-albums.md:

    POST   /phone/pair          {"code", "device"} -> {"token", "id", "name"}   the 6-digit code on the deck's screen
    GET    /phone/info          -> {..., "receive": {"free"}}     "receive" only when the deck takes albums (Bearer)
    GET    /phone/receive?album=Artist/Album             -> {"files": {path: size}}   what it has of an album
    PUT    /phone/receive?album=&path=   the file's bytes (Content-Length) -> 201 / 200 {"have": true} / 409 / 507 / 415
    POST   /phone/receive/done  {"album"}                -> the deck reads its library again
    POST   /phone/colours       {"colours": [{"album", "artist", "title", "colour"}]}   every album colour chosen by
                                hand here, so the deck (and a phone streaming from it) washes them the same

The deck is found over Bonjour as _flacmn._tcp (the service phones use, TXT id and name "flacmn deck on <host>"),
the same type this computer advertises for Send to phone: our own entry, and other computers' ("flacmn on ..."), are
left out. An address can also be typed (the deck's home port is 8780). The token is kept in decks.json in the app's
data folder. Albums go one at a time, their files one at a time, as they are (the deck plays lossless), each file
the deck already has at that size skipped, so a cut-off send carries on where it stopped.
"""

from __future__ import annotations

import http.client
import json
import os
import select
import socket
import threading
import time
import urllib.parse
from pathlib import Path
from collections.abc import Callable

from .. import paths
from ..events import Cancelled, CancelCheck

SERVICE = "_flacmn._tcp.local."
PORT = 8780
CHUNK = 1 << 18
CONTINUE_WAIT = 3  # seconds to wait for "100 Continue" (or a refusal) before sending a file's body anyway
# what the deck takes (docs/receive-albums.md): anything else is answered 415, so it isn't sent
TAKES = {
    ".flac",
    ".m4a",
    ".mp3",
    ".wav",
    ".aif",
    ".aiff",
    ".ogg",
    ".opus",
    ".wv",
    ".ape",
    ".dsf",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".cue",
    ".log",
    ".txt",
    ".pdf",
}
NOT_PLAYED = {".wv", ".ape", ".dsf"}  # kept by the deck, but its library doesn't read them yet


class DeckError(RuntimeError):
    def __init__(self, message: str, status: int = 0, body: dict | None = None):
        super().__init__(message)
        self.status = status
        self.body = body or {}


def takes(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in TAKES


def device_name() -> str:
    """This computer's name as the deck lists it."""
    from ..phone import computer_name

    name = computer_name()
    return name[len("flacmn on ") :] if name.startswith("flacmn on ") else name


# ---- talking to one deck ---------------------------------------------------------------------------------------------


class Client:
    def __init__(self, host: str, port: int = PORT, token: str = "", timeout: float = 30):
        self.host, self.port, self.token, self.timeout = host, int(port or PORT), token, timeout

    def _conn(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"Accept": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return {**h, **(extra or {})}

    @staticmethod
    def _url(path: str, query: dict | None = None) -> str:
        return path + ("?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote) if query else "")

    @staticmethod
    def _answer(resp: http.client.HTTPResponse) -> dict:
        raw = resp.read()
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if resp.status >= 400:
            said = body.get("error") or body.get("detail") or resp.reason or "no answer"
            raise DeckError(str(said), resp.status, body)
        return body

    def request(self, method: str, path: str, query: dict | None = None, body: dict | None = None) -> dict:
        conn = self._conn()
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request(
                method,
                self._url(path, query),
                body=data,
                headers=self._headers({"Content-Type": "application/json"} if data is not None else None),
            )
            return self._answer(conn.getresponse())
        except (OSError, http.client.HTTPException) as exc:
            raise DeckError(unreachable(self.host, exc)) from exc
        finally:
            conn.close()

    def pair(self, code: str, device: str) -> dict:
        """-> {"token", "id", "name"}; the token is kept on this client."""
        try:
            r = self.request("POST", "/phone/pair", body={"code": code, "device": device})
        except DeckError as exc:
            if exc.status == 401:
                raise DeckError("That isn't the code the Deck shows", 401) from exc
            raise
        if not r.get("token"):
            raise DeckError("The Deck didn't give a token")
        self.token = r["token"]
        return r

    def info(self) -> dict:
        return self.request("GET", "/phone/info")

    def listing(self, album: str) -> dict:
        files = self.request("GET", "/phone/receive", {"album": album}).get("files") or {}
        return {str(k): int(v) for k, v in files.items() if isinstance(v, (int, float))}

    def done(self, album: str) -> dict:
        return self.request("POST", "/phone/receive/done", body={"album": album})

    def colours(self, entries: list) -> int | None:
        """Give the deck every album colour chosen by hand here (the list replaces what it had). -> how many it kept,
        None from a deck too old to take them (404)."""
        try:
            return int(self.request("POST", "/phone/colours", body={"colours": entries}).get("colours") or 0)
        except DeckError as exc:
            if exc.status == 404:
                return None
            raise

    def delete(self, album: str) -> dict:
        return self.request("DELETE", "/phone/receive", {"album": album})

    def _continue(self, conn: http.client.HTTPConnection) -> bool:
        """After headers sent with `Expect: 100-continue`: True when the deck says go on (or says nothing within
        CONTINUE_WAIT, as a server that ignores Expect would), False when its final answer is already there (have,
        or a refusal: 400, 401, 403, 409, 415, 507), left on the connection for getresponse()."""
        sock = conn.sock
        if sock is None or not select.select([sock], [], [], CONTINUE_WAIT)[0]:
            return True
        head = sock.recv(12, socket.MSG_PEEK)
        if not head.startswith(b"HTTP/1.1 100") and not head.startswith(b"HTTP/1.0 100"):
            return False
        seen = b""
        while b"\r\n\r\n" not in seen and len(seen) < 4096:  # the interim answer, to its blank line, no further
            got = sock.recv(1)
            if not got:
                raise DeckError("The Deck closed the connection")
            seen += got
        return True

    def put_file(
        self,
        album: str,
        path: str,
        src: Path,
        size: int,
        step: Callable[[int], None] | None = None,
        cancel: CancelCheck | None = None,
    ) -> str:
        """Send one file. -> "sent", or "have" when the deck has it at that size already. The deck decides from the
        headers (`Expect: 100-continue`), so a refused file's body isn't sent; each file has its own connection, so
        one the deck closed after a refusal never carries the next. Cancel closes the connection mid-file (the deck
        drops its .part)."""
        conn = self._conn()
        try:
            conn.putrequest(
                "PUT", self._url("/phone/receive", {"album": album, "path": path}), skip_accept_encoding=True
            )
            for k, v in self._headers(
                {"Content-Type": "application/octet-stream", "Content-Length": str(size), "Expect": "100-continue"}
            ).items():
                conn.putheader(k, v)
            conn.endheaders()
            if not self._continue(conn):
                body = self._answer(conn.getresponse())
                return "have" if body.get("have") else "sent"
            broken = None
            with open(src, "rb") as f:
                while True:
                    if cancel and cancel():
                        raise Cancelled()
                    block = f.read(CHUNK)
                    if not block:
                        break
                    try:
                        conn.send(block)
                    except OSError as exc:  # the deck answered early (have, 409, 507) and closed
                        broken = exc
                        break
                    if step:
                        step(len(block))
            try:
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                raise DeckError(f"The Deck stopped taking {path}: {unreachable(self.host, broken or exc)}") from exc
            body = self._answer(resp)
            return "have" if body.get("have") else "sent"
        except DeckError as exc:
            raise DeckError(_why(exc, path), exc.status, exc.body) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise DeckError(unreachable(self.host, exc)) from exc
        finally:
            conn.close()


def unreachable(host: str, exc: BaseException) -> str:
    """Why a Deck didn't answer, in plain words, never the system's."""
    if isinstance(exc, socket.gaierror):
        return f"No Deck called {host} on this network"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return f"The Deck at {host} didn't answer: check it's on and on this Wi-Fi"
    if isinstance(exc, ConnectionRefusedError):
        return f"The Deck at {host} isn't taking connections: check it's on and has finished starting"
    if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, http.client.HTTPException)):
        return f"The Deck at {host} stopped answering: try again"
    return f"Can't reach the Deck at {host} on this network: check it's on and on this Wi-Fi"


def _why(exc: DeckError, path: str) -> str:
    """What a refusal means, in words."""
    if exc.status == 409:
        return f"The Deck already has a different {path}: delete the album on the Deck first"
    if exc.status == 507:
        return "Not enough room on the Deck's SD card"
    if exc.status == 415:
        return f"The Deck doesn't take files like {path}"
    if exc.status == 401:
        return "The Deck no longer knows this computer: pair again"
    return str(exc)


def send_album(
    client: Client,
    album: str,
    files: list,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> dict:
    """Send one album's files ([(path inside the album, file, size)], as sendout.album_files gives them) to
    <received>/<album>/, skipping what the deck has, then say it's done. -> {"album", "sent", "have", "bytes",
    "skipped": [files the deck doesn't take]}."""
    emit = progress or (lambda e: None)
    have = client.listing(album)
    wanted = [(rel, src, size) for rel, src, size in files if takes(rel)]
    skipped = [rel for rel, _, _ in files if not takes(rel)]
    total = sum(size for _, _, size in wanted)
    out = {
        "album": album,
        "sent": 0,
        "have": 0,
        "bytes": 0,
        "skipped": skipped,
        "not_played": [rel for rel, _, _ in wanted if os.path.splitext(rel)[1].lower() in NOT_PLAYED],
    }
    if not wanted:
        raise DeckError("Nothing in this album is a file the Deck keeps")
    done = 0
    for i, (rel, src, size) in enumerate(wanted, 1):
        if have.get(rel) == size:
            out["have"] += 1
            done += size
            emit({"step": "file", "file": rel, "index": i, "total": len(wanted), "done": done, "bytes": total})
            continue

        def step(n, rel=rel, i=i):
            nonlocal done
            done += n
            emit({"step": "file", "file": rel, "index": i, "total": len(wanted), "done": done, "bytes": total})

        before = done
        r = client.put_file(album, rel, src, size, step, cancel)
        done = before + size
        if r == "have":
            out["have"] += 1
        else:
            out["sent"] += 1
            out["bytes"] += size
    client.done(album)
    return out


# ---- the decks this computer knows ----------------------------------------------------------------------------------


class Decks:
    """decks.json in the app's data folder: each paired deck's id, name, address and token."""

    def __init__(self, path: Path | None = None):
        self.path = path or (paths.data_dir() / "decks.json")
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("decks"), dict) else {"decks": {}}
        except (OSError, ValueError):
            return {"decks": {}}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # a token: only this user reads it
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, self.path)

    def get(self, deck_id: str) -> dict | None:
        return self._read()["decks"].get(deck_id)

    def put(self, deck_id: str, name: str, host: str, port: int, token: str) -> dict:
        with self._lock:
            data = self._read()
            entry = {
                "id": deck_id,
                "name": name,
                "host": host,
                "port": int(port),
                "token": token,
                "paired": time.time(),
            }
            data["decks"][deck_id] = entry
            self._write(data)
            return entry

    def moved(self, deck_id: str, host: str, port: int) -> None:
        """Bonjour found a paired deck at a new address."""
        with self._lock:
            data = self._read()
            d = data["decks"].get(deck_id)
            if d and (d.get("host"), d.get("port")) != (host, int(port)):
                d["host"], d["port"] = host, int(port)
                self._write(data)

    def forget(self, deck_id: str) -> None:
        with self._lock:
            data = self._read()
            if data["decks"].pop(deck_id, None) is not None:
                self._write(data)

    def all(self) -> list:
        """Every paired deck, without its token."""
        return [{k: v for k, v in d.items() if k != "token"} for d in self._read()["decks"].values()]

    def client(self, deck_id: str, timeout: float = 30) -> Client:
        d = self.get(deck_id)
        if not d:
            raise DeckError("This Deck isn't paired")
        return Client(d["host"], d["port"], d.get("token", ""), timeout)


# ---- finding decks on the network -----------------------------------------------------------------------------------


class Finder:
    """Decks on the home network, over Bonjour, while Send Music › flacmn deck is open. `own_id`: this computer's
    own _flacmn._tcp entry (Send to phone), left out."""

    def __init__(self, own_id: str = "", on_change: Callable[[], None] | None = None):
        self.own_id = own_id
        self.on_change = on_change or (lambda: None)
        self.found: dict = {}  # service name -> {"id", "name", "host", "port"}
        self.error = ""
        self._zc = None
        self._browser = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._zc is not None:
                return
            try:
                from zeroconf import ServiceBrowser, Zeroconf

                self._zc = Zeroconf()
                self._browser = ServiceBrowser(self._zc, SERVICE, handlers=[self._changed])
            except Exception:  # an address can still be typed
                self._zc, self.error = None, "Bonjour isn't working on this computer: type the Deck's address"

    def stop(self) -> None:
        with self._lock:
            zc, self._zc, self._browser = self._zc, None, None
        if zc is not None:
            try:
                zc.close()
            except Exception:  # closing a socket that is already gone
                pass

    def _changed(self, zeroconf, service_type, name, state_change) -> None:
        from zeroconf import ServiceStateChange

        if state_change is ServiceStateChange.Removed:
            if self.found.pop(name, None) is not None:
                self.on_change()
            return
        threading.Thread(target=self._resolve, args=(zeroconf, service_type, name), daemon=True).start()

    def _resolve(self, zeroconf, service_type, name) -> None:
        try:
            info = zeroconf.get_service_info(service_type, name, timeout=3000)
        except Exception:
            info = None
        if info is None:
            return
        entry = describe(info.properties or {}, info.parsed_addresses(), info.port, name)
        if entry is None or entry["id"] == self.own_id:
            return
        self.found[name] = entry
        self.on_change()

    def decks(self) -> list:
        return sorted(self.found.values(), key=lambda d: d["name"].lower())


def describe(props: dict, addresses: list, port: int, service_name: str = "") -> dict | None:
    """A Bonjour entry as a deck, or None when it's another computer running flacmn (its Send to phone)."""
    flat = {(k.decode("utf-8", "replace") if isinstance(k, bytes) else str(k)): v for k, v in props.items()}

    def text(k):
        v = flat.get(k)
        return v.decode("utf-8", "replace") if isinstance(v, bytes) else (v or "")

    name = text("name") or service_name.split("._")[0]
    if name.startswith("flacmn on "):
        return None
    v4 = [a for a in addresses if ":" not in a]
    host = (v4 or addresses or [""])[0]
    if not host:
        return None
    return {"id": text("id") or f"{host}:{port}", "name": name, "host": host, "port": int(port)}


def resolve_address(text: str) -> tuple:
    """ "192.168.1.20", "deck.local:8780" -> (host, port)."""
    text = text.strip()
    if not text:
        raise DeckError("Type the Deck's address")
    if text.startswith("["):  # [ipv6]:port
        host, _, rest = text[1:].partition("]")
        return host, int(rest.lstrip(":") or PORT)
    host, sep, port = text.rpartition(":")
    if sep and port.isdigit() and ":" not in host:
        return host, int(port)
    return text, PORT
