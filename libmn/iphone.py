"""An iPhone on a cable: flacmn's own folder on it, read and written over USB, so Send to Phone can copy albums there.

No new dependency and nothing GPL: the computer's own Apple service (usbmuxd: built into macOS, part of the Apple
Devices app on Windows) carries the connection. A phone that has trusted this computer lets it open lockdown (port
62078) with the pair record usbmuxd keeps, start house_arrest for flacmn's bundle, and then speak AFC, Apple's file
protocol, inside flacmn's container. That is the same folder Finder shows under the iPhone's Files: flacmn's
Documents, where the phone reads "From flacmn" like albums received over the Wi-Fi.

The phone needn't have flacmn open: it reads the new albums the next time it looks at its folder (on opening).
"""

from __future__ import annotations

import os
import plistlib
import socket
import ssl
import struct
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

BUNDLE = "com.spcmn.flacmn"
RECEIVE = "/Documents/From flacmn"  # flacmn-mobile receiver.dart receiveFolder, under its Documents
LOCKDOWN_PORT = 62078
CHUNK = 1 << 16  # bytes per AFC write
TIMEOUT = 15.0


class CableError(Exception):
    """Said plainly to the user."""


# ---- usbmuxd ---------------------------------------------------------------------------------------------------------
def _usbmuxd_address():
    """("unix", path) or ("tcp", (host, port)): LIBMN_USBMUXD overrides (tests: "tcp:127.0.0.1:1234" or a path)."""
    env = os.environ.get("LIBMN_USBMUXD", "")
    if env.startswith("tcp:"):
        host, _, port = env[4:].rpartition(":")
        return "tcp", (host, int(port))
    if env:
        return "unix", env
    if sys.platform == "win32":
        return "tcp", ("127.0.0.1", 27015)
    return "unix", "/var/run/usbmuxd"


def _mux_socket() -> socket.socket:
    kind, addr = _usbmuxd_address()
    s = None
    try:
        family = getattr(socket, "AF_UNIX", None) if kind == "unix" else socket.AF_INET
        if family is None:  # a Windows Python without Unix sockets has no usbmuxd path to try
            raise OSError("no Unix sockets")
        s = socket.socket(family, socket.SOCK_STREAM)
        s.settimeout(TIMEOUT)
        s.connect(addr)
        return s
    except OSError as exc:
        if s is not None:
            s.close()
        raise CableError(
            "Apple Devices isn't installed" if sys.platform == "win32" else "No USB service for iPhones here"
        ) from exc


def _recv(s, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            raise CableError("The iPhone was unplugged")
        out += chunk
    return bytes(out)


class _Mux:
    """One request-and-answer connection to usbmuxd (plist messages, protocol version 1)."""

    def __init__(self):
        self.s = _mux_socket()
        self.tag = 0

    def ask(self, message: dict) -> dict:
        self.tag += 1
        body = plistlib.dumps(
            {"ClientVersionString": "flacmn", "ProgName": "flacmn", "kLibUSBMuxVersion": 3, **message}
        )
        self.s.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, self.tag) + body)
        length, _, _, _ = struct.unpack("<IIII", _recv(self.s, 16))
        return plistlib.loads(_recv(self.s, length - 16))

    def close(self):
        self.s.close()


def _mux_ask(message: dict) -> dict:
    m = _Mux()
    try:
        return m.ask(message)
    finally:
        m.close()


def _connect(device_id: int, port: int) -> socket.socket:
    """A TCP connection to `port` on the phone, carried over the cable."""
    m = _Mux()
    r = m.ask({"MessageType": "Connect", "DeviceID": device_id, "PortNumber": socket.htons(port)})
    if r.get("Number", 1) != 0:
        m.close()
        raise CableError("The iPhone didn't answer: unlock it and tap Trust")
    return m.s  # the socket is now the connection to the phone


def devices() -> list:
    """[{"id", "serial"}] for each iPhone on a cable (not over the Wi-Fi). [] where there's no USB service."""
    try:
        listed = _mux_ask({"MessageType": "ListDevices"}).get("DeviceList", [])
    except CableError:
        return []
    out = []
    for d in listed:
        p = d.get("Properties", {})
        if p.get("ConnectionType", "USB") == "USB":
            out.append({"id": int(d.get("DeviceID", p.get("DeviceID", 0))), "serial": str(p.get("SerialNumber", ""))})
    return out


# ---- lockdown and house_arrest ---------------------------------------------------------------------------------------
class _Plists:
    """Plist messages each behind a 4-byte big-endian length (lockdown, house_arrest)."""

    def __init__(self, s):
        self.s = s

    def ask(self, message: dict) -> dict:
        body = plistlib.dumps(message)
        self.s.sendall(struct.pack(">I", len(body)) + body)
        (n,) = struct.unpack(">I", _recv(self.s, 4))
        return plistlib.loads(_recv(self.s, n))


def _tls(s: socket.socket, record: dict) -> ssl.SSLSocket:
    """Wrap a connection in TLS with the pair record's host certificate (the phone checks it; we don't check its)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ctx.set_ciphers("ALL:@SECLEVEL=0")  # pair records are signed with SHA-1
    except ssl.SSLError:
        pass
    with tempfile.TemporaryDirectory() as d:
        cert, key = os.path.join(d, "host.pem"), os.path.join(d, "key.pem")
        with open(cert, "wb") as f:
            f.write(record["HostCertificate"])
        with open(key, "wb") as f:
            f.write(record["HostPrivateKey"])
        ctx.load_cert_chain(cert, key)
    return ctx.wrap_socket(s)


@dataclass
class Phone:
    id: int
    serial: str
    name: str = "iPhone"


def _pair_record(serial: str) -> dict:
    r = _mux_ask({"MessageType": "ReadPairRecord", "PairRecordID": serial})
    data = r.get("PairRecordData")
    if not data:
        raise CableError("Unlock the iPhone and tap Trust, then plug it in again")
    return plistlib.loads(data)


def open_folder(device: dict, bundle: str = BUNDLE) -> tuple[Phone, AFC]:
    """flacmn's folder on the phone: its name, and an AFC connection inside flacmn's container."""
    record = _pair_record(device["serial"])
    s = _connect(device["id"], LOCKDOWN_PORT)
    lock = _Plists(s)
    try:
        ask = lambda m: lock.ask({"Label": "flacmn", **m})
        r = ask({"Request": "StartSession", "HostID": record["HostID"], "SystemBUID": record["SystemBUID"]})
        if "Error" in r:
            raise CableError("Unlock the iPhone and tap Trust, then plug it in again")
        if r.get("EnableSessionSSL"):
            lock.s = _tls(s, record)
        name = ask({"Request": "GetValue", "Key": "DeviceName"}).get("Value") or "iPhone"
        svc = ask({"Request": "StartService", "Service": "com.apple.mobile.house_arrest"})
        if "Error" in svc or "Port" not in svc:
            raise CableError("Unlock the iPhone, then plug it in again")
    finally:
        lock.s.close()
        s.close()
    h = _connect(device["id"], int(svc["Port"]))
    if svc.get("EnableServiceSSL"):
        h = _tls(h, record)
    r = _Plists(h).ask({"Command": "VendDocuments", "Identifier": bundle})
    if r.get("Status") != "Complete":
        h.close()
        raise CableError("flacmn isn't on this iPhone")
    return Phone(device["id"], device["serial"], str(name)), AFC(h)


# ---- AFC -------------------------------------------------------------------------------------------------------------
STATUS, DATA, READ_DIR, MAKE_DIR, GET_FILE_INFO, GET_DEVINFO = 1, 2, 3, 9, 10, 11
FILE_OPEN, FILE_OPEN_RES, FILE_READ, FILE_WRITE, FILE_CLOSE, RENAME_PATH, REMOVE_PATH, REMOVE_ALL = (
    13,
    14,
    15,
    16,
    20,
    24,
    8,
    34,
)
RDONLY, WRONLY = 1, 3  # "r"; "w": created, emptied
MAGIC = b"CFA6LPAA"
NOT_FOUND = 8


class AFCError(CableError):
    def __init__(self, code: int):
        super().__init__(f"The iPhone refused (AFC error {code})")
        self.code = code


class AFC:
    """Apple's file protocol: each request a 40-byte header (magic, whole length, header length, number, operation),
    its own data, then any payload; each answer the same, a STATUS (0: done) or the data asked for."""

    def __init__(self, s):
        self.s = s
        self.n = 0

    def _ask(self, op: int, data: bytes = b"", payload: bytes = b"") -> tuple[int, bytes]:
        self.n += 1
        head = 40 + len(data)
        self.s.sendall(MAGIC + struct.pack("<QQQQ", head + len(payload), head, self.n, op) + data + payload)
        magic, whole, _, _, rop = struct.unpack("<8sQQQQ", _recv(self.s, 40))
        if magic != MAGIC:
            raise CableError("The iPhone answered something unexpected")
        body = _recv(self.s, whole - 40)
        if rop == STATUS:
            code = struct.unpack("<Q", body[:8])[0]
            if code:
                raise AFCError(code)
        return rop, body

    @staticmethod
    def _z(*parts: str) -> bytes:
        return b"".join(p.encode("utf-8") + b"\0" for p in parts)

    @staticmethod
    def _pairs(body: bytes) -> dict:
        items = body.split(b"\0")
        return {items[i].decode(): items[i + 1].decode() for i in range(0, len(items) - 1, 2)}

    def info(self) -> dict:
        return self._pairs(self._ask(GET_DEVINFO)[1])

    def free(self) -> int:
        return int(self.info().get("FSFreeBytes", 0))

    def listdir(self, path: str) -> list:
        body = self._ask(READ_DIR, self._z(path))[1]
        return [n.decode() for n in body.split(b"\0") if n and n not in (b".", b"..")]

    def stat(self, path: str) -> dict | None:
        try:
            return self._pairs(self._ask(GET_FILE_INFO, self._z(path))[1])
        except AFCError as exc:
            if exc.code == NOT_FOUND:
                return None
            raise

    def size(self, path: str) -> int | None:
        st = self.stat(path)
        return int(st.get("st_size", 0)) if st is not None else None

    def makedirs(self, path: str) -> None:
        self._ask(MAKE_DIR, self._z(path))

    def rename(self, src: str, dst: str) -> None:
        self._ask(RENAME_PATH, self._z(src, dst))

    def remove(self, path: str) -> None:
        """A file, or a folder and all in it."""
        try:
            self._ask(REMOVE_ALL, self._z(path))
        except AFCError as exc:
            if exc.code != NOT_FOUND:
                raise

    def read(self, path: str) -> bytes | None:
        """A small file whole, or None when it isn't there."""
        try:
            _, body = self._ask(FILE_OPEN, struct.pack("<Q", RDONLY) + self._z(path))
        except AFCError as exc:
            if exc.code == NOT_FOUND:
                return None
            raise
        handle = body[:8]
        out = bytearray()
        try:
            while True:
                _, got = self._ask(FILE_READ, handle + struct.pack("<Q", CHUNK))
                if not got:
                    return bytes(out)
                out += got
        finally:
            self._ask(FILE_CLOSE, handle)

    def read_json(self, path: str) -> dict:
        import json

        try:
            data = json.loads(self.read(path) or b"{}")
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def write(self, path: str, data_or_file, progress: Callable[[int], None] | None = None, cancel=None) -> None:
        """Write a file whole (bytes, or a path on this computer)."""
        _, body = self._ask(FILE_OPEN, struct.pack("<Q", WRONLY) + self._z(path))
        handle = body[:8]
        try:
            if isinstance(data_or_file, (bytes, bytearray)):
                self._ask(FILE_WRITE, handle, bytes(data_or_file))
                return
            done = 0
            with open(data_or_file, "rb") as f:
                while chunk := f.read(CHUNK):
                    if cancel and cancel():
                        raise CableStopped()
                    self._ask(FILE_WRITE, handle, chunk)
                    done += len(chunk)
                    if progress:
                        progress(done)
        finally:
            self._ask(FILE_CLOSE, handle)

    def close(self) -> None:
        self.s.close()


class CableStopped(Exception):
    pass
