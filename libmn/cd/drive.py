"""CD drives: what the ripper and the burn check read from.

A Drive reads the table of contents and raw audio sectors (2352 bytes: 588 stereo samples, 16-bit little-endian, as
CDDA comes off the disc) and ejects. Two kinds:

  ImageDrive   a disc image (.bin + .cue) standing in for a CD, for tests and for trying the CD screens without a
               drive. It can read early or late like a real drive (its read offset), keep a read cache like one, and
               fail like a scratched disc: sectors that read wrong a few times and then right, sectors that never
               read the same twice, sectors that can't be read at all, or wrong reads at random.
  MacDrive     a CD in a Mac's drive, read through the audio CD macOS mounts (each track an AIFF file, plus the
               disc's .TOC.plist); a blank CD-R/RW is seen through `drutil status`, for burning.

`find_drive()` picks the drive the app uses: $LIBMN_CD_IMAGE (a .cue file) when set, else the Mac's drive while a CD
is in it. $LIBMN_CD_ERRORS adds read errors to an image (ReadErrors.parse), so the screens can show re-reads.
"""

from __future__ import annotations

import os
import random
import re
import shlex
import subprocess
import sys
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from .. import binaries
from .toc import (
    COPY_PERMITTED,
    DATA,
    FOUR_CHANNEL,
    LEAD_IN,
    PRE_EMPHASIS,
    SECTOR_BYTES,
    Toc,
    TocTrack,
    clean_isrc,
    clean_mcn,
    parse_msf,
)


class DriveError(OSError):
    pass


class ReadError(DriveError):
    """A sector the drive could not read at all."""

    def __init__(self, lba: int, message: str = ""):
        super().__init__(message or f"could not read sector {lba}")
        self.lba = lba


class NoDisc(DriveError):
    pass


class Drive:
    """What every drive offers. Sectors are LBAs (0 is the first sector of track 1's area, after the lead-in)."""

    kind = "drive"
    name = "CD drive"

    def read_toc(self) -> Toc:
        raise NotImplementedError

    def read_sectors(self, lba: int, count: int) -> bytes:
        """`count` raw CDDA sectors from `lba`; raises ReadError at a sector that can't be read."""
        raise NotImplementedError

    def eject(self) -> None:
        raise NotImplementedError

    def has_disc(self) -> bool:
        try:
            self.read_toc()
            return True
        except NoDisc:
            return False

    def info(self) -> dict:
        return {"kind": self.kind, "name": self.name}


# ---- cue sheets ---------------------------------------------------------------------------------------------------------


@dataclass
class Segment:
    """A stretch of the disc: `sectors` sectors from disc LBA `start`, taken from a file at `file_sector`, or
    silence (file None) for a cue sheet's PREGAP and POSTGAP, which are not in the file."""

    start: int
    sectors: int
    file: Path | None = None
    file_sector: int = 0


@dataclass
class CueImage:
    toc: Toc
    segments: list = field(default_factory=list)


FLAG_BITS = {"PRE": PRE_EMPHASIS, "DCP": COPY_PERMITTED, "4CH": FOUR_CHANNEL}


def _words(line: str) -> list:
    try:
        return shlex.split(line, posix=True)
    except ValueError:
        return line.split()


def parse_cue(path: Path) -> CueImage:
    """Read a single-session cue sheet of raw 2352-byte files (FILE ... BINARY): tracks, INDEX 00/01, PREGAP and
    POSTGAP, FLAGS PRE/DCP/4CH, ISRC, CATALOG, and CD-Text as TITLE and PERFORMER."""
    path = Path(path)
    text = path.read_bytes().decode("utf-8-sig", "replace")
    toc = Toc()
    files: list = []  # [(Path, sectors, [track dicts])]
    current: dict | None = None
    for raw in text.splitlines():
        w = _words(raw.strip())
        if not w:
            continue
        cmd = w[0].upper()
        if cmd == "FILE":
            if len(w) < 3 or w[-1].upper() not in ("BINARY",):
                raise DriveError(f"{path.name}: only raw BINARY files are supported ({raw.strip()})")
            f = (path.parent / w[1]).resolve()
            if not f.is_file():
                raise DriveError(f"{path.name}: {w[1]} is missing")
            files.append((f, -(-f.stat().st_size // SECTOR_BYTES), []))
            current = None
        elif cmd == "TRACK":
            if not files:
                raise DriveError(f"{path.name}: TRACK before FILE")
            mode = w[2].upper() if len(w) > 2 else "AUDIO"
            if mode not in ("AUDIO", "MODE1/2352", "MODE2/2352"):
                raise DriveError(f"{path.name}: track mode {mode} is not supported (2352-byte sectors only)")
            current = {
                "number": int(w[1]),
                "control": 0 if mode == "AUDIO" else DATA,
                "index": {},
                "pregap": 0,
                "postgap": 0,
                "isrc": "",
                "title": "",
                "performer": "",
            }
            files[-1][2].append(current)
        elif cmd == "INDEX" and current is not None:
            current["index"][int(w[1])] = parse_msf(w[2])
        elif cmd == "PREGAP" and current is not None:
            current["pregap"] = parse_msf(w[1])
        elif cmd == "POSTGAP" and current is not None:
            current["postgap"] = parse_msf(w[1])
        elif cmd == "FLAGS" and current is not None:
            for flag in w[1:]:
                current["control"] |= FLAG_BITS.get(flag.upper(), 0)
        elif cmd == "ISRC" and current is not None:
            current["isrc"] = clean_isrc(w[1] if len(w) > 1 else "")
        elif cmd == "CATALOG":
            toc.mcn = clean_mcn(w[1] if len(w) > 1 else "")
        elif cmd in ("TITLE", "PERFORMER"):
            value = w[1] if len(w) > 1 else ""
            if current is None:
                setattr(toc, cmd.lower(), value)
            else:
                current[cmd.lower()] = value
    segments, disc = [], 0
    for f, file_sectors, tracks in files:
        pos = 0  # where in the file the next segment starts
        for t in tracks:
            if 1 not in t["index"]:
                raise DriveError(f"{path.name}: track {t['number']} has no INDEX 01")
            one = t["index"][1]
            zero = t["index"].get(0, one)
            if t["pregap"]:  # silence before INDEX 01 that the file doesn't hold
                if one > pos:
                    segments.append(Segment(disc, one - pos, f, pos))
                    disc += one - pos
                    pos = one
                segments.append(Segment(disc, t["pregap"], None))
                disc += t["pregap"]
            start = disc + (one - pos)
            toc.tracks.append(
                TocTrack(
                    t["number"],
                    start,
                    t["control"],
                    pregap=(one - zero) + t["pregap"],
                    isrc=t["isrc"],
                    title=t["title"],
                    performer=t["performer"],
                )
            )
            if t["postgap"] and t is not tracks[-1]:
                raise DriveError(f"{path.name}: a POSTGAP is only supported on the last track of a file")
        if file_sectors > pos:  # the rest of the file, then the last track's POSTGAP
            segments.append(Segment(disc, file_sectors - pos, f, pos))
            disc += file_sectors - pos
        if tracks and tracks[-1]["postgap"]:
            segments.append(Segment(disc, tracks[-1]["postgap"], None))
            disc += tracks[-1]["postgap"]
    toc.leadout = disc
    if not toc.tracks:
        raise DriveError(f"{path.name}: no tracks")
    return CueImage(toc, segments)


# ---- read errors, for a disc image ----------------------------------------------------------------------------------------


@dataclass
class ReadErrors:
    """How an ImageDrive goes wrong, like a scratched disc in a real drive.

    flaky       {lba: n}  the first n reads of the sector come back wrong, then it reads right
    bad         {lba}     the sector comes back differently wrong on every read: it never settles
    unreadable  {lba}     the drive reports an error for the sector every time
    rate        0..1      the chance that any read of a sector comes back wrong, once
    cache       sectors   the drive keeps this many recently read sectors and returns them without reading the disc
                          again, wrong or not (a ripper has to read elsewhere to flush it)
    """

    flaky: dict = field(default_factory=dict)
    bad: set = field(default_factory=set)
    unreadable: set = field(default_factory=set)
    rate: float = 0.0
    cache: int = 0
    seed: int = 1

    @classmethod
    def parse(cls, text: str) -> ReadErrors:
        """From a short spec such as "flaky=1200x2,1201x3;bad=4000-4002;unreadable=5000;rate=0.001;cache=400"."""
        out = cls()
        for part in filter(None, (p.strip() for p in (text or "").split(";"))):
            key, _, value = part.partition("=")
            key = key.strip().lower()
            if key == "rate":
                out.rate = float(value)
            elif key == "cache":
                out.cache = int(value)
            elif key == "seed":
                out.seed = int(value)
            elif key in ("flaky", "bad", "unreadable"):
                for item in filter(None, (v.strip() for v in value.split(","))):
                    lbas, _, times = item.partition("x")
                    a, _, b = lbas.partition("-")
                    for lba in range(int(a), int(b or a) + 1):
                        if key == "flaky":
                            out.flaky[lba] = int(times or 1)
                        else:
                            getattr(out, key).add(lba)
            else:
                raise ValueError(f"unknown read error setting {key!r}")
        return out

    @property
    def any(self) -> bool:
        return bool(self.flaky or self.bad or self.unreadable or self.rate)


class ImageDrive(Drive):
    """A disc image as a drive. `offset` makes it read like a drive with that read offset (in samples): reading
    sector X returns the disc's samples from X*588 - offset, so a rip corrects it with the same offset."""

    kind = "image"

    def __init__(self, cue: Path, errors: ReadErrors | None = None, offset: int = 0, name: str = ""):
        self.cue = Path(cue)
        self.image = parse_cue(self.cue)
        self.errors = errors or ReadErrors()
        self.offset = int(offset)
        self.name = name or f"Disc image {self.cue.name}"
        self._rng = random.Random(self.errors.seed)
        self._reads: dict = {}  # lba -> reads from the "disc" (not the cache)
        self._cache: OrderedDict = OrderedDict()
        self._handles: dict = {}
        self.physical_reads = 0
        self.ejected = False

    def read_toc(self) -> Toc:
        if self.ejected:
            raise NoDisc("no disc in the drive")
        return self.image.toc

    def eject(self) -> None:
        self.ejected = True
        self.close()

    def close(self) -> None:
        for fh in self._handles.values():
            fh.close()
        self._handles.clear()

    def __del__(self):
        try:
            self.close()
        except Exception:  # a destructor can't report
            pass

    def _bytes(self, start: int, length: int) -> bytes:
        """The disc's own audio bytes [start, start + length), zeros outside the disc and in silent segments."""
        out = bytearray(length)
        end = start + length
        for seg in self.image.segments:
            a, b = seg.start * SECTOR_BYTES, (seg.start + seg.sectors) * SECTOR_BYTES
            lo, hi = max(a, start), min(b, end)
            if lo >= hi or seg.file is None:
                continue
            fh = self._handles.get(seg.file)
            if fh is None:
                fh = self._handles[seg.file] = open(seg.file, "rb")
            fh.seek(seg.file_sector * SECTOR_BYTES + (lo - a))
            chunk = fh.read(hi - lo)
            out[lo - start : lo - start + len(chunk)] = chunk
        return bytes(out)

    def _sector(self, lba: int) -> bytes:
        if lba in self._cache:
            self._cache.move_to_end(lba)
            return self._cache[lba]
        if lba in self.errors.unreadable:
            raise ReadError(lba)
        self.physical_reads += 1
        n = self._reads[lba] = self._reads.get(lba, 0) + 1
        data = self._bytes(lba * SECTOR_BYTES - self.offset * 4, SECTOR_BYTES)
        wrong = (
            lba in self.errors.bad
            or n <= self.errors.flaky.get(lba, 0)
            or (self.errors.rate and self._rng.random() < self.errors.rate)
        )
        if wrong:
            data = self._garble(data)
        if self.errors.cache:
            self._cache[lba] = data
            while len(self._cache) > self.errors.cache:
                self._cache.popitem(last=False)
        return data

    def _garble(self, data: bytes) -> bytes:
        """What a scratch does: a run of samples comes back wrong (never the same way twice)."""
        out = bytearray(data)
        at = self._rng.randrange(0, SECTOR_BYTES - 64, 4)
        run = self._rng.randrange(4, 64, 4)
        out[at : at + run] = bytes(self._rng.randrange(256) for _ in range(run))
        if bytes(out) == data:  # never "wrong" by chance the same as right
            out[at] ^= 0x55
        return bytes(out)

    def read_sectors(self, lba: int, count: int) -> bytes:
        if self.ejected:
            raise NoDisc("no disc in the drive")
        toc = self.image.toc
        if lba < 0 or lba + count > toc.leadout:
            raise ReadError(max(lba, 0) if lba < 0 else toc.leadout, "outside the disc")
        return b"".join(self._sector(x) for x in range(lba, lba + count))

    def info(self) -> dict:
        return {**super().info(), "image": str(self.cue), "simulated_errors": self.errors.any}


# ---- a real drive on a Mac ------------------------------------------------------------------------------------------------


def _run(cmd: list, timeout: int = 15) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **binaries.NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_full_toc(raw: bytes) -> Toc | None:
    """A TOC from the drive's full TOC (READ TOC format 2, as MMC defines it): a 4-byte header, then an 11-byte
    descriptor per entry: session, ADR/control, TNO, POINT, Min, Sec, Frame, zero, PMin, PSec, PFrame. POINT 1–99 is
    a track starting at PMSF; A2 is the lead-out. On a multi-session (enhanced) CD the first session's lead-out is
    kept, since that is where its audio ends; the data track after it is listed with its own start."""
    tracks, leadouts = [], {}
    for at in range(4, len(raw) - 10, 11):
        session, adr_ctl, _tno, point, _m, _s, _f, _z, pm, ps, pf = raw[at : at + 11]
        if adr_ctl >> 4 != 1:
            continue
        lba = (pm * 60 + ps) * 75 + pf - LEAD_IN
        if 1 <= point <= 99:
            tracks.append(TocTrack(point, lba, adr_ctl & 0x0F))
        elif point == 0xA2:
            leadouts[session] = lba
    if not tracks or not leadouts:
        return None
    tracks.sort(key=lambda t: t.number)
    return Toc(tracks, leadout=leadouts[max(leadouts)])


def parse_toc_plist(data: dict) -> Toc | None:
    """A TOC from the .TOC.plist macOS puts at the top of a mounted audio CD: the raw full TOC when it is there,
    else its session list ("Sessions" → "Track Array" with "Point" and "Start Block", "Leadout Block")."""
    raw = data.get("Format 0x02 TOC Data")
    if isinstance(raw, (bytes, bytearray)):
        toc = parse_full_toc(bytes(raw))
        if toc:
            return toc
    tracks, leadout = [], 0
    for session in data.get("Sessions") or []:
        for t in session.get("Track Array") or []:
            control = (
                (DATA if t.get("Data") else 0)
                | (PRE_EMPHASIS if t.get("Pre-Emphasis Enabled") else 0)
                | (COPY_PERMITTED if t.get("Digital Copies Allowed") else 0)
                | (FOUR_CHANNEL if t.get("Four Channel Audio") else 0)
            )
            tracks.append(
                TocTrack(int(t["Point"]), int(t["Start Block"]) - LEAD_IN, control)
            )  # its blocks count the lead-in
        leadout = leadout or int(session.get("Leadout Block") or 0) - LEAD_IN
    if not tracks or not leadout:
        return None
    tracks.sort(key=lambda t: t.number)
    return Toc(tracks, leadout=leadout)


def aiff_layout(head: bytes) -> tuple:
    """(where the samples start, how many bytes of them, little-endian?) from the start of an AIFF/AIFF-C file. macOS
    shows each track of an audio CD as one; AIFF is big-endian, AIFF-C 'sowt' is little-endian like the disc."""
    if head[:4] != b"FORM" or head[8:12] not in (b"AIFF", b"AIFC"):
        raise DriveError("not an AIFF file")
    little = False
    at = 12
    while at + 8 <= len(head):
        cid, size = head[at : at + 4], int.from_bytes(head[at + 4 : at + 8], "big")
        if cid == b"COMM" and head[8:12] == b"AIFC":
            little = head[at + 8 + 18 : at + 8 + 22] == b"sowt"
        if cid == b"SSND":
            skip = int.from_bytes(head[at + 8 : at + 12], "big")
            return at + 16 + skip, size - 8 - skip, little
        at += 8 + size + (size & 1)
    raise DriveError("no audio in the AIFF file")


class MacDrive(Drive):
    """A CD in a drive on a Mac (built in, or USB), read through the audio CD macOS mounts itself (cddafs): each track
    shows as an AIFF file, and the hidden .TOC.plist holds the disc's table of contents. Reading those files is
    reading the disc's audio sectors, so no extra tool, driver or permission is needed and Music and the Finder can
    keep the disc mounted. Reads bypass the file cache (F_NOCACHE), so the rip's second pass and re-reads go back to
    the disc. What this route can't give: the pregap before track 1 (a hidden track reads as silence), the C2 error
    pointers, and ISRCs and the catalogue number from the sub-channel.

    A blank CD-R/RW is seen through `drutil status`, for burning.
    """

    ready = True
    kind = "mac"

    def __init__(self, name: str = "CD drive", bsd: str = "", mount: str = "", blank: bool = False):
        self.name, self.bsd, self.mount, self.blank = name, bsd, mount, blank
        self._toc: Toc | None = None
        self._files: dict | None = None  # track number -> (path, data offset, data bytes, little-endian)

    # -- the mounted disc
    def _root(self) -> Path:
        if not self.mount or not Path(self.mount, ".TOC.plist").is_file():
            raise NoDisc("there is no audio CD in the drive")
        return Path(self.mount)

    def read_toc(self) -> Toc:
        if self._toc is None:
            import plistlib

            root = self._root()
            try:
                data = plistlib.loads(Path(root, ".TOC.plist").read_bytes())
            except (OSError, ValueError) as exc:
                raise DriveError(f"could not read the disc's table of contents: {exc}") from exc
            toc = parse_toc_plist(data)
            if toc is None:
                raise DriveError("the disc's table of contents is empty")
            toc.title = Path(self.mount).name if Path(self.mount).name not in ("Audio CD", "") else ""
            self._toc = toc
        return self._toc

    def _track_files(self) -> dict:
        if self._files is None:
            files = {}
            for f in self._root().iterdir():
                m = re.match(r"(\d+)\b", f.name)
                if m and f.suffix.lower() in (".aiff", ".aif", ".aifc"):
                    with open(f, "rb") as fh:
                        files[int(m.group(1))] = (f, *aiff_layout(fh.read(4096)))
            self._files = files
        return self._files

    def _read_track(self, number: int, start_byte: int, length: int) -> bytes:
        path, offset, size, little = self._track_files()[number]
        start_byte = max(0, start_byte)
        out = bytearray(length)
        n = max(0, min(length, size - start_byte))
        if n:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            try:
                try:
                    import fcntl

                    fcntl.fcntl(fd, getattr(fcntl, "F_NOCACHE", 48), 1)
                except (ImportError, OSError):
                    pass
                if hasattr(os, "pread"):
                    chunk = os.pread(fd, n, offset + start_byte)
                else:  # Windows
                    os.lseek(fd, offset + start_byte, os.SEEK_SET)
                    chunk = os.read(fd, n)
            finally:
                os.close(fd)
            if not little:
                import array

                a = array.array("h", chunk[: len(chunk) & ~1])
                a.byteswap()
                chunk = a.tobytes()
            out[: len(chunk)] = chunk
        return bytes(out)

    def read_sectors(self, lba: int, count: int) -> bytes:
        toc = self.read_toc()
        if lba < 0 or lba + count > toc.leadout:
            raise ReadError(max(lba, 0) if lba < 0 else toc.leadout, "outside the disc")
        files = self._track_files()
        out = bytearray()
        x, end = lba, lba + count
        starts = sorted((t.start, t.number) for t in toc.audio_tracks if t.number in files)
        while x < end:
            owner = None
            for s, n in starts:
                if s <= x:
                    owner = (s, n)
            if owner is None:  # before track 1: the pregap, which the files don't hold
                upto = min(end, starts[0][0] if starts else end)
                out += bytes((upto - x) * SECTOR_BYTES)
                x = upto
                continue
            s, n = owner
            nxt = next((s2 for s2, _ in starts if s2 > s), toc.leadout)
            upto = min(end, nxt)
            try:
                out += self._read_track(n, (x - s) * SECTOR_BYTES, (upto - x) * SECTOR_BYTES)
            except FileNotFoundError as exc:
                raise NoDisc("the disc was ejected") from exc
            except OSError as exc:
                raise ReadError(x, f"could not read sector {x}: {exc.strerror or exc}") from exc
            x = upto
        return bytes(out)

    def eject(self) -> None:
        if self.bsd:
            _run(["diskutil", "eject", self.bsd], timeout=60)
        else:
            _run(["drutil", "eject"], timeout=60)
        self.mount, self._toc, self._files = "", None, None

    def has_disc(self) -> bool:
        return bool(self.mount and Path(self.mount, ".TOC.plist").is_file()) or self.blank

    def disc_kind(self) -> str:
        """ "audio" for an audio CD, "blank" for a blank CD-R/RW, "" for none."""
        if self.mount and Path(self.mount, ".TOC.plist").is_file():
            return "audio"
        return "blank" if self.blank else ""

    def info(self) -> dict:
        return {**super().info(), "bsd": self.bsd, "mount": self.mount, "disc": self.disc_kind()}


CDDAFS = re.compile(r"^(/dev/\S+) on (.+) \(cddafs\b")


def audio_cds() -> list:
    """Audio CDs macOS has mounted: [(bsd device, mount point)]."""
    if sys.platform != "darwin":
        return []
    return [(m.group(1), m.group(2)) for m in map(CDDAFS.match, _run(["/sbin/mount"]).splitlines()) if m]


def parse_drutil_status(text: str) -> dict:
    """What `drutil status` says about the disc in the first drive: {"type", "blank", "device"}, {} with none."""
    if not text.strip() or re.search(r"No Media Inserted|No burning device", text, re.I):
        return {}
    kind = re.search(r"Type:\s*(\S+)", text)
    device = re.search(r"Name:\s*(/dev/\S+)", text)
    used = re.search(r"Space Used:\s*(\S+)", text)
    writable = re.search(r"Writability:\s*(.*)", text)
    blank = bool(writable and "blank" in writable.group(1).lower()) or bool(
        kind and kind.group(1).upper().startswith("CD-R") and used and used.group(1) == "00:00:00"
    )
    return {"type": kind.group(1) if kind else "", "blank": blank, "device": device.group(1) if device else ""}


def mac_drives() -> list:
    """The CD/DVD drives macOS lists (`drutil list`): [MacDrive], [] when there are none or this isn't a Mac."""
    if sys.platform != "darwin":
        return []
    drives = []
    for line in _run(["drutil", "list"], timeout=10).splitlines()[
        1:
    ]:  # after the header: "1  HL-DT-ST DVDRAM GP65NB60  ..."
        m = re.match(r"\s*\d+\s+(.+?)\s{2,}(.+?)\s{2,}", line)
        if m:
            drives.append(MacDrive(f"{m.group(1)} {m.group(2)}".strip()))
    return drives


def mac_disc() -> MacDrive | None:
    """The Mac's drive when a CD is in it (an audio CD, or a blank one to burn), else None."""
    cds = audio_cds()
    drives = mac_drives()
    if cds:
        bsd, mount = cds[0]
        return MacDrive(drives[0].name if drives else "CD drive", bsd, mount)
    if drives:
        status = parse_drutil_status(_run(["drutil", "status"], timeout=10))
        if status.get("blank"):
            return MacDrive(drives[0].name, status.get("device", ""), blank=True)
    return None


def find_drive() -> Drive | None:
    """The drive the app uses: a disc image from $LIBMN_CD_IMAGE, else the Mac's drive while a CD is in it, else None
    (so the CD tab is there only while there's a disc to rip or burn)."""
    image = os.environ.get("LIBMN_CD_IMAGE", "").strip()
    if image:
        return ImageDrive(
            Path(image).expanduser(),
            ReadErrors.parse(os.environ.get("LIBMN_CD_ERRORS", "")),
            offset=int(os.environ.get("LIBMN_CD_IMAGE_OFFSET", "0") or 0),
        )
    return mac_disc()
