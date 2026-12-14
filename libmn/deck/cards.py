"""The cards a deck can be written to, and the guard that keeps every other disk out of reach.

Only whole, physical, external disks are listed: on a Mac an SD card (in the Mac's own slot too) or USB stick, on
Windows a disk on the USB, SD or MMC bus that is neither the boot nor the system disk. Each is then
checked again (`refuse`): never the disk the computer runs from, never one holding a music folder this app has used
(the one now or one before), never one with music on it (`look`: audio files near the top of each of its volumes, a
bounded walk), never anything over MAX_SIZE (a card or stick, not a drive full of music) or under MIN_SIZE. The same
check runs once more just before writing, against the disk as it is then, so a card swapped meanwhile isn't written.
A card is named by its volume and its model ("ALBUMS on USB Flash Drive, 62 GB", `title`) wherever it's shown.

LIBMN_DECK_CARD=/path/card.img lists that file as a card (made, 8 GB and sparse, if missing): to try the whole flow
without one. LIBMN_DECK_CARD_VOLUME=/some/folder stands that folder in for the card's volume (its name and files).
"""

from __future__ import annotations

import json
import os
import shutil
import plistlib
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import binaries

GB = 1000**3
MIN_SIZE = 4 * GB
MAX_SIZE = 512 * GB
FAKE_SIZE = 8 * GB
AUDIO = {
    ".flac",
    ".mp3",
    ".m4a",
    ".wav",
    ".ogg",
    ".opus",
    ".aiff",
    ".aif",
    ".wv",
    ".ape",
    ".alac",
    ".aac",
    ".wma",
    ".dsf",
    ".dff",
}
LOOK_DEPTH = 4  # folders below a volume's top looked in: Artist/Album/Disc 1 and one more
LOOK_ENTRIES = 20000  # entries read at most, per card, so a big drive doesn't hold the list up


@dataclass
class Card:
    id: str  # "disk4" on a Mac, "4" (the disk number) on Windows, "file:<path>"
    device: str  # /dev/disk4, \\.\PhysicalDrive4 or the file
    name: str
    size: int
    bus: str = ""
    removable: bool = True
    internal: bool = False
    system: bool = False  # the disk the computer runs from
    serial: str = ""
    mounts: list = field(default_factory=list)
    volumes: list = field(default_factory=list)  # the volumes' names ("ALBUMS"), as the Finder or Explorer shows them
    why_not: str = ""  # set by refuse(): why it can't be written
    contents: dict = field(default_factory=dict)  # set by refuse(): what look() found on it

    @property
    def title(self) -> str:
        """ "ALBUMS on USB Flash Drive, 62 GB": what the person knows it by, then what it is."""
        names = [v for v in self.volumes if v]
        head = f"{', '.join(names)} on {self.name}" if names else self.name
        return f"{head}, {size_text(self.size)}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ok"] = not self.why_not
        d["title"] = self.title
        d["has"] = has_text(self.contents)
        return d


def size_text(b: int) -> str:
    return f"{b / GB:.1f} GB" if b < 10 * GB else f"{round(b / GB)} GB"


def has_text(c: dict) -> str:
    """What's on a card, in a few words: "Has 1,204 songs", "Has 31 files, 2.1 GB used", "Empty"."""
    if not c or not c.get("looked"):
        return ""
    more = "" if c.get("complete", True) else "over "
    if c.get("songs"):
        n = c["songs"]
        return f"Has {more}{n:,} song{'s' if n != 1 else ''}"
    if c.get("files"):
        n, used = c["files"], c.get("used", 0)
        return f"Has {more}{n:,} file{'s' if n != 1 else ''}" + (
            f", {size_text(used)} used" if used >= 0.05 * GB else ""
        )
    return "Empty"


def look(mounts: list, depth: int = LOOK_DEPTH, limit: int = LOOK_ENTRIES) -> dict:
    """What's on a card's volumes: songs and other files near the top (a bounded walk) and the space used."""
    songs = files = seen = used = 0
    complete = True
    for m in mounts:
        try:
            u = shutil.disk_usage(m)
            used += u.used
        except OSError:
            pass
        stack = [(m, 0)]
        while stack:
            folder, level = stack.pop()
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            for e in entries:
                seen += 1
                if seen > limit:
                    complete = False
                    break
                name = e.name
                if name.startswith(".") or name in ("System Volume Information", "$RECYCLE.BIN"):
                    continue  # the system's own files on any freshly made card
                try:
                    if e.is_dir(follow_symlinks=False):
                        if level < depth:
                            stack.append((e.path, level + 1))
                        else:
                            complete = False
                    elif e.is_file(follow_symlinks=False):
                        files += 1
                        if os.path.splitext(name)[1].lower() in AUDIO:
                            songs += 1
                except OSError:
                    continue
            if seen > limit:
                break
    return {"looked": True, "songs": songs, "files": files, "used": used, "complete": complete}


def _inside(path: str, mount: str) -> bool:
    p = os.path.normcase(os.path.abspath(os.path.expanduser(path)))
    m = os.path.normcase(os.path.abspath(mount))
    return p == m or p.startswith(m.rstrip("\\/") + os.sep)


def refuse(card: Card, library=None) -> str:
    """Why this disk mustn't be written, or "" when it may. `library`: the music folder, or every one this app has
    used (the one now first)."""
    if card.system:
        return "the computer runs from it"
    if card.internal:
        return "it's inside the computer"
    libraries = [library] if isinstance(library, str) else list(library or [])
    for i, lib in enumerate(x for x in libraries if x):
        if any(_inside(lib, m) for m in card.mounts):
            return "your music folder is on it" if i == 0 and libraries[0] else "a music folder you used is on it"
    if card.mounts:
        card.contents = look(card.mounts)
        if card.contents.get("used", 0) > card.size:
            card.contents["used"] = 0  # not the card's own volume (a stand-in folder): not said
        if card.contents.get("songs"):
            return f"it has {has_text(card.contents)[4:]} on it"
    if card.size > MAX_SIZE:
        return f"it's over {MAX_SIZE // GB} GB: a Deck's card or stick, not a drive"
    if card.size < MIN_SIZE:
        return f"it's under {MIN_SIZE // GB} GB"
    return ""


def _run(cmd: list, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, **binaries.NO_WINDOW)


# ---- macOS ---------------------------------------------------------------------------------------------------------
def _plist(cmd: list) -> dict:
    try:
        r = _run(cmd)
        return plistlib.loads(r.stdout) if r.returncode == 0 and r.stdout else {}
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
        return {}


def _mac_system_disk() -> str:
    info = _plist(["diskutil", "info", "-plist", "/"])
    # on APFS the root volume sits on a synthesized disk whose store is the physical one
    store = info.get("APFSPhysicalStores") or []
    parent = info.get("ParentWholeDisk", "")
    if store:
        parent = _plist(
            [
                "diskutil",
                "info",
                "-plist",
                store[0].get("APFSPhysicalStore", "") if isinstance(store[0], dict) else str(store[0]),
            ]
        ).get("ParentWholeDisk", parent)
    return parent


def _mac_cards() -> list:
    # every physical disk: a Mac's own SD slot counts as internal, but its card is removable media
    listing = _plist(["diskutil", "list", "-plist", "physical"])
    system = _mac_system_disk()
    cards = []
    for disk in listing.get("WholeDisks", []):
        info = _plist(["diskutil", "info", "-plist", disk])
        if not info:
            continue
        mounts, names = [], []
        for d in listing.get("AllDisksAndPartitions", []):
            if d.get("DeviceIdentifier") == disk:
                parts = [p for p in d.get("Partitions", []) + d.get("APFSVolumes", []) if p.get("MountPoint")]
                if d.get("MountPoint"):
                    parts.append(d)
                mounts = [p["MountPoint"] for p in parts]
                names = [p.get("VolumeName") or os.path.basename(p["MountPoint"].rstrip("/")) for p in parts]
                names = [n for n in names if n and n.upper() not in ("EFI", "BOOT")]
        removable = (
            bool(info.get("RemovableMedia") or info.get("Removable") or info.get("Ejectable"))
            or info.get("BusProtocol") == "Secure Digital"
        )
        internal = (bool(info.get("Internal")) and not removable) or info.get("VirtualOrPhysical") == "Virtual"
        if internal:
            continue  # the computer's own drives aren't listed at all
        cards.append(
            Card(
                id=disk,
                device=f"/dev/{disk}",
                name=(info.get("MediaName") or info.get("IORegistryEntryName") or disk).strip(),
                size=int(info.get("TotalSize") or info.get("Size") or 0),
                bus=info.get("BusProtocol", ""),
                removable=removable,
                internal=internal,
                system=disk == system,
                mounts=mounts,
                volumes=names,
            )
        )
    return cards


# ---- Windows -------------------------------------------------------------------------------------------------------
WIN_BUSES = {"USB": "USB", "SD": "SD", "MMC": "MMC", 7: "USB", 12: "SD", 13: "MMC"}
WIN_LIST = r"""
$out = @()
foreach ($d in Get-Disk) {
  $parts = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | Where-Object DriveLetter)
  $letters = @($parts | ForEach-Object { "$($_.DriveLetter):\" })
  $labels = @($parts | ForEach-Object { (Get-Volume -DriveLetter $_.DriveLetter -ErrorAction SilentlyContinue).FileSystemLabel } |
              Where-Object { $_ })
  $out += [pscustomobject]@{ Number = $d.Number; Name = $d.FriendlyName; Serial = "$($d.SerialNumber)".Trim();
    Bus = "$($d.BusType)"; Size = [int64]$d.Size; Boot = [bool]$d.IsBoot; System = [bool]$d.IsSystem; Letters = $letters;
    Labels = $labels }
}
ConvertTo-Json -InputObject @($out) -Depth 3 -Compress
"""


def _powershell(script: str, timeout: int = 30) -> str:
    r = _run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script], timeout)
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""


def windows_disks(text: str | None = None) -> list:
    """Every disk Get-Disk lists, as Cards (the guard and the bus filter come after)."""
    try:
        rows = json.loads(text if text is not None else _powershell(WIN_LIST) or "[]")
    except ValueError:
        return []
    if isinstance(rows, dict):
        rows = [rows]
    cards = []
    for r in rows:
        bus = r.get("Bus")
        bus = WIN_BUSES.get(bus, WIN_BUSES.get(int(bus) if str(bus).isdigit() else bus, str(bus or "")))
        cards.append(
            Card(
                id=str(r.get("Number")),
                device=rf"\\.\PhysicalDrive{r.get('Number')}",
                name=(r.get("Name") or "Disk").strip(),
                size=int(r.get("Size") or 0),
                bus=bus,
                removable=bus in ("USB", "SD", "MMC"),
                internal=bus not in ("USB", "SD", "MMC"),
                system=bool(r.get("Boot") or r.get("System")),
                serial=r.get("Serial") or "",
                mounts=list(r.get("Letters") or []),
                volumes=list(r.get("Labels") or []),
            )
        )
    return cards


def _windows_cards() -> list:
    return [c for c in windows_disks() if c.bus in ("USB", "SD", "MMC")]


# ---- all -----------------------------------------------------------------------------------------------------------
def fake_card() -> Card | None:
    path = os.environ.get("LIBMN_DECK_CARD")
    if not path:
        return None
    p = Path(path).expanduser()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as f:
            f.truncate(FAKE_SIZE)
    vol = os.environ.get("LIBMN_DECK_CARD_VOLUME")  # a folder standing in for what's on the card
    return Card(
        id="file:" + str(p),
        device=str(p),
        name=f"Test card ({p.name})",
        size=p.stat().st_size,
        bus="file",
        mounts=[vol] if vol else [],
        volumes=[Path(vol).name] if vol else [],
    )


def supported() -> bool:
    return sys.platform in ("darwin", "win32") or bool(os.environ.get("LIBMN_DECK_CARD"))


def cards(library=None) -> list:
    """The external disks, each with why_not set when it mustn't be written."""
    found = []
    fake = fake_card()
    if fake:
        found.append(fake)
    try:
        if sys.platform == "darwin":
            found += _mac_cards()
        elif sys.platform == "win32":
            found += _windows_cards()
    except (OSError, subprocess.SubprocessError):
        pass
    for c in found:
        c.why_not = refuse(c, library)
    return found


def find(card_id: str, library=None) -> Card:
    for c in cards(library):
        if c.id == card_id:
            return c
    raise LookupError("that card isn't there any more: put it back in, or choose it again")
