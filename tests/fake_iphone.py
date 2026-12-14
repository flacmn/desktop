"""A stand-in iPhone on a cable for tests: usbmuxd (TCP), lockdown with TLS, house_arrest and AFC over a folder."""

from __future__ import annotations

import os
import plistlib
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

from libmn import iphone

HOUSE_ARREST = 49152


def certificate(where: Path) -> tuple[bytes, bytes]:
    """A self-signed certificate and key, PEM (openssl)."""
    cert, key = where / "c.pem", where / "k.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            "/CN=t",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    return cert.read_bytes(), key.read_bytes()


def have_openssl() -> bool:
    return shutil.which("openssl") is not None


class FakeIPhone:
    def __init__(self, container: Path, *, trusted=True, flacmn=True, name="Sam's iPhone"):
        self.container = container  # what house_arrest vends: Documents/ inside
        self.trusted, self.flacmn, self.name = trusted, flacmn, name
        self.tmp = tempfile.TemporaryDirectory()
        self.cert, self.key = certificate(Path(self.tmp.name))
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        self.writes = 0
        self.stop_after_writes = None  # called after this many FILE_WRITEs (a test's Stop)
        self.on_stop = None
        threading.Thread(target=self._serve, daemon=True).start()

    def env(self) -> dict:
        return {"LIBMN_USBMUXD": f"tcp:127.0.0.1:{self.port}"}

    def close(self):
        self.server.close()
        self.tmp.cleanup()

    # ---- usbmuxd
    def _serve(self):
        while True:
            try:
                c, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._mux, args=(c,), daemon=True).start()

    def _mux(self, c):
        try:
            length, _, _, tag = struct.unpack("<IIII", iphone._recv(c, 16))
            m = plistlib.loads(iphone._recv(c, length - 16))
            reply = lambda d: c.sendall(struct.pack("<IIII", 16 + len(b := plistlib.dumps(d)), 1, 8, tag) + b)
            t = m["MessageType"]
            if t == "ListDevices":
                reply(
                    {"DeviceList": [{"DeviceID": 7, "Properties": {"SerialNumber": "SER1", "ConnectionType": "USB"}}]}
                )
            elif t == "ReadPairRecord":
                rec = {"HostCertificate": self.cert, "HostPrivateKey": self.key, "HostID": "H", "SystemBUID": "B"}
                reply({"PairRecordData": plistlib.dumps(rec)} if self.trusted else {"Number": 2})
            elif t == "Connect":
                port = socket.ntohs(m["PortNumber"])
                reply({"MessageType": "Result", "Number": 0})
                if port == iphone.LOCKDOWN_PORT:
                    self._open = None
                    try:
                        self._lockdown(c)
                    finally:
                        if self._open is not None:
                            self._open.close()
                elif port == HOUSE_ARREST:
                    self._house_arrest(c)
        except (OSError, iphone.CableError, ssl.SSLError):
            pass
        finally:
            c.close()

    def _tls(self, c):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        d = Path(self.tmp.name)
        ctx.load_cert_chain(d / "c.pem", d / "k.pem")
        return ctx.wrap_socket(c, server_side=True)

    def _lockdown(self, c):
        p = iphone._Plists(c)
        while True:
            try:
                (n,) = struct.unpack(">I", iphone._recv(p.s, 4))
            except iphone.CableError:
                return
            m = plistlib.loads(iphone._recv(p.s, n))
            r = m.get("Request")
            if r == "StartSession":
                out = {"SessionID": "S", "EnableSessionSSL": True}
            elif r == "GetValue":
                out = {"Value": self.name}
            elif r == "StartService":
                out = {"Port": HOUSE_ARREST, "EnableServiceSSL": False}
            else:
                out = {"Error": "Unknown"}
            b = plistlib.dumps(out)
            p.s.sendall(struct.pack(">I", len(b)) + b)
            if r == "StartSession":
                p.s = self._tls(c)
                self._open = p.s

    def _house_arrest(self, c):
        p = iphone._Plists(c)
        (n,) = struct.unpack(">I", iphone._recv(c, 4))
        m = plistlib.loads(iphone._recv(c, n))
        ok = self.flacmn and m.get("Identifier") == iphone.BUNDLE
        b = plistlib.dumps({"Status": "Complete"} if ok else {"Error": "ApplicationLookupFailed"})
        c.sendall(struct.pack(">I", len(b)) + b)
        if ok:
            self._afc(c)
        del p

    # ---- AFC over the container folder
    def _afc(self, c):
        files: dict = {}
        path = lambda b: self.container / b.split(b"\0")[0].decode().lstrip("/")
        while True:
            try:
                magic, whole, head, num, op = struct.unpack("<8sQQQQ", iphone._recv(c, 40))
            except iphone.CableError:
                return
            data = iphone._recv(c, head - 40)
            payload = iphone._recv(c, whole - head)
            status, out = 0, b""
            rop = iphone.DATA
            try:
                if op == iphone.GET_FILE_INFO:
                    f = path(data)
                    if not f.exists():
                        status = iphone.NOT_FOUND
                    else:
                        out = iphone.AFC._z(
                            "st_size", str(f.stat().st_size), "st_ifmt", "S_IFDIR" if f.is_dir() else "S_IFREG"
                        )
                elif op == iphone.READ_DIR:
                    out = iphone.AFC._z(".", "..", *sorted(x.name for x in path(data).iterdir()))
                elif op == iphone.MAKE_DIR:
                    path(data).mkdir(parents=True, exist_ok=True)
                elif op == iphone.GET_DEVINFO:
                    out = iphone.AFC._z("FSTotalBytes", "1000000000", "FSFreeBytes", "500000000")
                elif op == iphone.FILE_OPEN:
                    mode = struct.unpack("<Q", data[:8])[0]
                    f = path(data[8:])
                    if mode == iphone.RDONLY and not f.exists():
                        status = iphone.NOT_FOUND
                    else:
                        h = len(files) + 1
                        files[h] = open(f, "rb" if mode == iphone.RDONLY else "wb")
                        rop, out = iphone.FILE_OPEN_RES, struct.pack("<Q", h)
                elif op == iphone.FILE_READ:
                    h, n = struct.unpack("<QQ", data[:16])
                    out = files[h].read(n)
                elif op == iphone.FILE_WRITE:
                    files[struct.unpack("<Q", data[:8])[0]].write(payload)
                    self.writes += 1
                    if self.stop_after_writes is not None and self.writes >= self.stop_after_writes and self.on_stop:
                        self.on_stop()
                elif op == iphone.FILE_CLOSE:
                    files.pop(struct.unpack("<Q", data[:8])[0]).close()
                elif op == iphone.RENAME_PATH:
                    a, b = data.split(b"\0")[:2]
                    os.replace(path(a), path(b))
                elif op == iphone.REMOVE_ALL:
                    f = path(data)
                    if f.is_dir():
                        shutil.rmtree(f)
                    elif f.exists():
                        f.unlink()
                    else:
                        status = iphone.NOT_FOUND
                else:
                    status = 1
            except OSError:
                status = 1
            if (
                status
                or rop == iphone.DATA
                and op in (iphone.MAKE_DIR, iphone.FILE_WRITE, iphone.FILE_CLOSE, iphone.RENAME_PATH, iphone.REMOVE_ALL)
            ):
                rop, out = iphone.STATUS, struct.pack("<Q", status)
            if rop == iphone.FILE_OPEN_RES:
                c.sendall(iphone.MAGIC + struct.pack("<QQQQ", 48, 48, num, rop) + out)
            else:
                c.sendall(iphone.MAGIC + struct.pack("<QQQQ", 40 + len(out), 40, num, rop) + out)
