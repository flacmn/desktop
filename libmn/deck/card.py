"""A flacmn deck's SD card as it will be written: Raspberry Pi OS Lite with the deck's first start added.

The image itself is never changed (it's kept, verified, for the next card): what Set up a deck adds goes into an
Overlay, the image's bytes with some pages replaced, which writing reads through. On the boot partition it adds:
    firstrun.sh   flacmn-pi's deploy/firstrun.sh, from the deck bundle
    flacmn.env    the user's choices (DeckOptions.env)
    flacmn.tgz    the deck bundle (flacmn-pi's tools/make_bundle.py)
and to cmdline.txt the Wi-Fi country and the systemd.run= that starts firstrun.sh once, as Raspberry Pi Imager does.
What firstrun.sh then does is flacmn-pi's docs/sd-card.md.
"""

from __future__ import annotations

import io
import re
import struct
import tarfile
from dataclasses import dataclass

from .fat import Fat

FIRSTRUN = " systemd.run=/boot/firstrun.sh systemd.run_success_action=reboot systemd.unit=kernel-command-line.target"
# What flacmn-pi's deploy/deck-setup.sh installs for each. One flacmn deck: a Pi 4 with the Raspberry
# Pi DAC Pro; the others are for trying it out. (deck-setup.sh still takes "pro" from older cards.)
MODELS = {
    "deck": "Deck (Raspberry Pi 4 with the Raspberry Pi DAC Pro)",
    "jack": "Pi 4 headphone jack (for trying it out)",
    "streamer": "Streams to the phone only (no screen or knobs)",
}
FAT_TYPES = (0x04, 0x06, 0x0B, 0x0C, 0x0E)
PAGE = 4096


class Overlay:
    """An image file read as if some of its bytes were replaced (kept in 4 KB pages, in memory)."""

    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        self.f.seek(0, 2)
        self.size = self.f.tell()
        self.pages: dict = {}

    def close(self) -> None:
        self.f.close()

    def _page(self, n: int) -> bytes:
        if n in self.pages:
            return self.pages[n]
        self.f.seek(n * PAGE)
        return self.f.read(PAGE).ljust(PAGE, b"\0")

    def pread(self, offset: int, n: int) -> bytes:
        if not any(offset // PAGE <= p <= (offset + n - 1) // PAGE for p in self.pages):
            self.f.seek(offset)
            return self.f.read(n)
        out = bytearray()
        pos, end = offset, offset + n
        while pos < end:
            p, at = divmod(pos, PAGE)
            take = min(PAGE - at, end - pos)
            out += self._page(p)[at : at + take]
            pos += take
        return bytes(out[: max(0, min(n, self.size - offset))])

    def pwrite(self, offset: int, data: bytes) -> None:
        pos, i = offset, 0
        while i < len(data):
            p, at = divmod(pos, PAGE)
            take = min(PAGE - at, len(data) - i)
            page = bytearray(self._page(p))
            page[at : at + take] = data[i : i + take]
            self.pages[p] = bytes(page)
            pos, i = pos + take, i + take

    def save_pages(self, path) -> None:
        """The replaced pages, for the Windows writer (it runs as its own, elevated, process)."""
        with open(path, "wb") as f:
            for n in sorted(self.pages):
                f.write(struct.pack("<Q", n) + self.pages[n])

    def load_pages(self, path) -> None:
        with open(path, "rb") as f:
            while head := f.read(8):
                (n,) = struct.unpack("<Q", head)
                self.pages[n] = f.read(PAGE)


def partitions(dev) -> list:
    """(type, start byte, size in bytes) of each MBR partition."""
    mbr = dev.pread(0, 512)
    if mbr[510:512] != b"\x55\xaa":
        raise ValueError("the image has no partition table")
    out = []
    for i in range(4):
        e = mbr[446 + i * 16 : 462 + i * 16]
        kind, start, count = e[4], *struct.unpack_from("<II", e, 8)
        if kind:
            out.append((kind, start * 512, count * 512))
    return out


def boot_partition(dev) -> Fat:
    for kind, start, _size in partitions(dev):
        if kind in FAT_TYPES:
            return Fat(dev, start)
    raise ValueError("the image has no boot partition")


@dataclass
class DeckOptions:
    model: str = "deck"
    hostname: str = "flacmn"
    wifi_ssid: str = ""
    wifi_password: str = ""
    wifi_country: str = ""
    ssh_key: str = ""  # this computer's public key, when the user turns SSH on
    timezone: str = ""
    user: str = "flacmn"

    @classmethod
    def from_dict(cls, d: dict) -> DeckOptions:
        o = cls(
            **{
                k: str(d[k]).strip() if k != "wifi_password" else str(d[k])
                for k in cls.__dataclass_fields__
                if d.get(k) is not None
            }
        )
        o.hostname = o.hostname.lower()
        o.wifi_country = o.wifi_country.upper()
        o.check()
        return o

    def check(self) -> None:
        if self.model not in MODELS:
            raise ValueError(f"unknown model {self.model!r}")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", self.hostname):
            raise ValueError("the name can have letters, numbers and dashes (not at either end), up to 63")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", self.user):
            raise ValueError("unusable account name")
        if self.wifi_ssid:
            if len(self.wifi_ssid.encode("utf-8")) > 32:
                raise ValueError("a Wi-Fi network's name is at most 32 bytes")
            p = self.wifi_password
            if p and not (8 <= len(p) <= 63 and p.isprintable() and p.isascii()):
                raise ValueError("a Wi-Fi password is 8 to 63 letters, numbers or symbols")
            if not re.fullmatch(r"[A-Z]{2}", self.wifi_country):
                raise ValueError("choose the country the Deck is in (for its Wi-Fi channels)")
        if self.ssh_key and not re.fullmatch(r"(ssh|ecdsa|sk)-[\w@.-]+ [A-Za-z0-9+/=]+( [^\n\r]*)?", self.ssh_key):
            raise ValueError("that isn't an SSH public key")
        if self.timezone and not re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*", self.timezone):
            self.timezone = ""

    def env(self) -> str:
        """flacmn.env: shell variables, each single-quoted (firstrun.sh reads it with `.`)."""

        def q(v: str) -> str:
            v = v.replace("\0", "").replace("\r", "").replace("\n", "")
            return "'" + v.replace("'", "'\\''") + "'"

        rows = [
            ("HOSTNAME", self.hostname),
            ("USER", self.user),
            ("MODEL", self.model),
            ("WIFI_SSID", self.wifi_ssid),
            ("WIFI_PASSWORD", self.wifi_password if self.wifi_ssid else ""),
            ("WIFI_COUNTRY", self.wifi_country),
            ("SSH_KEY", self.ssh_key),
            ("TIMEZONE", self.timezone),
        ]
        return "# flacmn deck's first start (written by flacmn desktop; deleted once read)\n" + "".join(
            f"FLACMN_{k}={q(v)}\n" for k, v in rows
        )


def bundle_firstrun(bundle: bytes) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tar:
        member = tar.extractfile("deploy/firstrun.sh")
        if member is None:
            raise ValueError("the deck bundle has no deploy/firstrun.sh")
        return member.read()


def customise(dev, options: DeckOptions, bundle: bytes) -> dict:
    """Add the deck's first start to the image read through `dev` (an Overlay). Returns what was written."""
    fat = boot_partition(dev)
    if not fat.exists("cmdline.txt"):
        raise ValueError("this doesn't look like a Raspberry Pi OS image (no cmdline.txt)")
    cmdline = fat.read_file("cmdline.txt").decode("utf-8", "replace").strip().split("\n")[0]
    cmdline = re.sub(r" systemd\.run.*", "", cmdline)  # a card written before, read back
    cmdline = re.sub(r" ?cfg80211\.ieee80211_regdom=\S*", "", cmdline).strip()
    if options.wifi_country:
        cmdline += " cfg80211.ieee80211_regdom=" + options.wifi_country
    cmdline += FIRSTRUN
    fat.write_file("cmdline.txt", (cmdline + "\n").encode())
    fat.write_file("firstrun.sh", bundle_firstrun(bundle).replace(b"\r\n", b"\n"))
    fat.write_file("flacmn.env", options.env().encode("utf-8"))
    fat.write_file("flacmn.tgz", bundle)
    return {"cmdline": cmdline, "files": ["cmdline.txt", "firstrun.sh", "flacmn.env", "flacmn.tgz"]}
