"""Just enough FAT16/FAT32 to put a few files on a Raspberry Pi image's boot partition before it's written to a card.

Set up a deck adds firstrun.sh, flacmn.env and flacmn.tgz to the image's boot partition and edits cmdline.txt
(card.customise). That is done in the image, before writing, so it needs no mounting, no admin rights and no
filesystem driver on the computer: the same on a Mac and on Windows.

Only the root folder, and only short (8.3) names for new files: all lower or all upper case in each part, kept as
the NT lower-case flags Linux shows them by. An existing file is found by its long name or its short one.
`dev` is anything with pread(offset, n) and pwrite(offset, data) (card.Overlay).
"""

from __future__ import annotations

import struct
import time

SHORT_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_~!#$%&'()-@^`{}")


class FatError(Exception):
    pass


def short_name(name: str) -> tuple:
    """(the 11 bytes of an 8.3 name, its NT case flags) for a name that fits as one, else FatError."""
    base, dot, ext = name.rpartition(".") if "." in name else (name, "", "")
    if not base or len(base) > 8 or len(ext) > 3 or "." in base:
        raise FatError(f"{name!r} isn't an 8.3 name")
    flags = 0
    for part, flag in ((base, 0x08), (ext, 0x10)):
        if part.islower():
            flags |= flag
        elif not (part.isupper() or not any(c.isalpha() for c in part)):
            raise FatError(f"{name!r} mixes cases")
        if any(c not in SHORT_OK for c in part.upper()):
            raise FatError(f"{name!r} has characters a short name can't")
    return (base.upper().ljust(8) + ext.upper().ljust(3)).encode("ascii"), flags


def dos_time(t: float) -> tuple:
    lt = time.localtime(t)
    return (
        ((lt.tm_year - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday,
        (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2),
    )


class Fat:
    def __init__(self, dev, offset: int = 0):
        self.dev, self.offset = dev, offset
        bs = dev.pread(offset, 512)
        if len(bs) < 512 or bs[510:512] != b"\x55\xaa":
            raise FatError("no FAT boot sector there")
        (self.bps,) = struct.unpack_from("<H", bs, 11)
        self.spc = bs[13]
        reserved, nfats, root_entries, total16, media, fatsz16 = struct.unpack_from("<HBHHBH", bs, 14)
        total32, fatsz32, _flags, _ver, self.root_cluster, self.fsinfo = struct.unpack_from("<IIHHIH", bs, 32)
        if self.bps not in (512, 1024, 2048, 4096) or self.spc == 0 or nfats == 0:
            raise FatError("not a FAT filesystem")
        fatsz, total = fatsz16 or fatsz32, total16 or total32
        root_secs = (root_entries * 32 + self.bps - 1) // self.bps
        self.fat_start = reserved * self.bps
        self.fat_size = fatsz * self.bps
        self.nfats = nfats
        self.root_start = (reserved + nfats * fatsz) * self.bps  # FAT16's fixed root folder
        self.root_size = root_secs * self.bps
        self.data_start = self.root_start + self.root_size
        self.cluster_size = self.spc * self.bps
        self.clusters = (total - reserved - nfats * fatsz - root_secs) // self.spc
        if self.clusters < 4085:
            raise FatError("FAT12 isn't supported")
        self.bits = 16 if self.clusters < 65525 else 32
        self.fat = bytearray(dev.pread(offset + self.fat_start, self.fat_size))
        self.dirty = False

    # ---- the table -------------------------------------------------------------------------------------------------
    def _get(self, n: int) -> int:
        if self.bits == 16:
            return struct.unpack_from("<H", self.fat, n * 2)[0]
        return struct.unpack_from("<I", self.fat, n * 4)[0] & 0x0FFFFFFF

    def _set(self, n: int, value: int) -> None:
        if self.bits == 16:
            struct.pack_into("<H", self.fat, n * 2, value & 0xFFFF)
        else:
            old = struct.unpack_from("<I", self.fat, n * 4)[0]
            struct.pack_into("<I", self.fat, n * 4, (old & 0xF0000000) | (value & 0x0FFFFFFF))
        self.dirty = True

    def _end(self, value: int) -> bool:
        return value >= (0xFFF8 if self.bits == 16 else 0x0FFFFFF8)

    def chain(self, first: int) -> list:
        out, n = [], first
        while 2 <= n < self.clusters + 2 and not self._end(n):
            out.append(n)
            if len(out) > self.clusters:
                raise FatError("a cluster chain loops")
            n = self._get(n)
        return out

    def _allocate(self, count: int) -> list:
        free = []
        for n in range(2, self.clusters + 2):
            if self._get(n) == 0:
                free.append(n)
                if len(free) == count:
                    break
        if len(free) < count:
            raise FatError("the boot partition is full")
        for a, b in zip(free, free[1:]):
            self._set(a, b)
        self._set(free[-1], 0xFFFF if self.bits == 16 else 0x0FFFFFFF)
        return free

    def _free(self, clusters: list) -> None:
        for n in clusters:
            self._set(n, 0)

    def _cluster_at(self, n: int) -> int:
        return self.offset + self.data_start + (n - 2) * self.cluster_size

    # ---- the root folder -------------------------------------------------------------------------------------------
    def _root_slots(self):
        """(absolute offset of each 32-byte entry) in the root folder, in order."""
        if self.bits == 16:
            for i in range(self.root_size // 32):
                yield self.offset + self.root_start + i * 32
        else:
            for c in self.chain(self.root_cluster):
                base = self._cluster_at(c)
                for i in range(self.cluster_size // 32):
                    yield base + i * 32

    def entries(self):
        """(names, offset of the short entry, entry bytes) of each file and folder in the root."""
        lfn: list = []
        for off in self._root_slots():
            e = self.dev.pread(off, 32)
            if e[0] == 0:
                return
            if e[0] == 0xE5:
                lfn = []
                continue
            if e[11] == 0x0F:
                part = (e[1:11] + e[14:26] + e[28:32]).decode("utf-16-le", "replace")
                lfn.insert(0, part.split("\0")[0])
                continue
            if e[11] & 0x08:  # the volume label
                lfn = []
                continue
            base, ext = e[0:8].decode("latin-1").rstrip(), e[8:11].decode("latin-1").rstrip()
            if e[12] & 0x08:
                base = base.lower()
            if e[12] & 0x10:
                ext = ext.lower()
            short = base + ("." + ext if ext else "")
            names = {short.lower()} | ({"".join(lfn).lower()} if lfn else set())
            lfn = []
            yield names, off, e

    def _find(self, name: str):
        for names, off, e in self.entries():
            if name.lower() in names:
                return off, e
        return None, None

    def exists(self, name: str) -> bool:
        return self._find(name)[0] is not None

    def read_file(self, name: str) -> bytes:
        off, e = self._find(name)
        if off is None:
            raise FatError(f"{name} isn't on the boot partition")
        size = struct.unpack_from("<I", e, 28)[0]
        first = struct.unpack_from("<H", e, 20)[0] << 16 | struct.unpack_from("<H", e, 26)[0]
        data = b"".join(self.dev.pread(self._cluster_at(c), self.cluster_size) for c in self.chain(first))
        return data[:size]

    def _free_slot(self) -> int:
        for off in self._root_slots():
            if self.dev.pread(off, 1)[0] in (0, 0xE5):
                return off
        if self.bits == 16:
            raise FatError("the boot partition's root folder is full")
        last = self.chain(self.root_cluster)[-1]
        (new,) = self._allocate(1)
        self._set(last, new)
        self.dev.pwrite(self._cluster_at(new), bytes(self.cluster_size))
        return self._cluster_at(new)

    def write_file(self, name: str, data: bytes, when: float = None) -> None:
        """Replace a root file's contents, or add the file (an 8.3 name)."""
        off, e = self._find(name)
        if off is None:
            raw, flags = short_name(name)
            off = self._free_slot()
            e = bytearray(32)
            e[0:11], e[11], e[12] = raw, 0x20, flags
        else:
            e = bytearray(e)
            first = struct.unpack_from("<H", e, 20)[0] << 16 | struct.unpack_from("<H", e, 26)[0]
            self._free(self.chain(first))
        clusters = self._allocate(-(-len(data) // self.cluster_size)) if data else []
        for i, c in enumerate(clusters):
            piece = data[i * self.cluster_size : (i + 1) * self.cluster_size]
            self.dev.pwrite(self._cluster_at(c), piece.ljust(self.cluster_size, b"\0"))
        first = clusters[0] if clusters else 0
        d, t = dos_time(time.time() if when is None else when)
        struct.pack_into(
            "<HHHHHHHI", e, 14, t, d, d, first >> 16 if self.bits == 32 else 0, t, d, first & 0xFFFF, len(data)
        )
        self.dev.pwrite(off, bytes(e))
        self.flush()

    def flush(self) -> None:
        if not self.dirty:
            return
        for i in range(self.nfats):
            self.dev.pwrite(self.offset + self.fat_start + i * self.fat_size, bytes(self.fat))
        if self.bits == 32 and self.fsinfo not in (0, 0xFFFF):
            at = self.offset + self.fsinfo * self.bps
            info = bytearray(self.dev.pread(at, 512))
            if info[0:4] == b"RRaA" and info[484:488] == b"rrAa":
                struct.pack_into("<II", info, 488, 0xFFFFFFFF, 0xFFFFFFFF)  # free count and next free: unknown
                self.dev.pwrite(at, bytes(info))
        self.dirty = False
