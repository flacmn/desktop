"""Reading and writing tags in FLAC, MP3 (ID3v2), MP4/M4A and Ogg Vorbis/Opus files, with no GPL code (and reading
WavPack's and Monkey's Audio's stream headers and APEv2 tags).

Written from the formats' own specifications (the FLAC format, ID3v2.3 and ID3v2.4, ISO/IEC 14496-12 with Apple's
iTunes metadata atoms, the Ogg encapsulation (RFC 3533) with the Vorbis I and Opus (RFC 7845) comment headers, the WavPack 4
block header, Monkey's Audio's descriptor and APEv2), not
from any other tag library. Only metadata changes: the audio bytes are never touched.
A write either fits in the file's existing metadata space (padding, a free atom) and is made in place, or the file
is rewritten to a temporary file beside it and swapped in, so a failure never leaves a half-written file.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import tempfile
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path

from .flac_probe import PADDING, PICTURE, STREAMINFO, VORBIS_COMMENT, StreamInfo, parse_streaminfo

NEW_PADDING = 4096  # space left after the metadata when a file has to be rewritten, for the next edit
COPY_CHUNK = 1 << 20


class TagError(ValueError):
    """The file isn't the format it should be, or its metadata can't be read or written."""


# ---- shared ---------------------------------------------------------------------------------------------------------


def _rewrite(path: Path, head: bytes, rest_from: int, tail: bytes = b"") -> None:
    """Replace `path` with `head` + the original bytes from `rest_from` on + `tail`, through a temporary file in the
    same folder, keeping the file's permissions."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".libmn-tags-", suffix=path.suffix, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out, open(path, "rb") as src:
            out.write(head)
            src.seek(rest_from)
            shutil.copyfileobj(src, out, COPY_CHUNK)
            out.write(tail)
            out.flush()
            os.fsync(out.fileno())
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _overwrite(path: Path, offset: int, data: bytes) -> None:
    """Write `data` over the file at `offset`, in place (the file's size doesn't change)."""
    with open(path, "r+b") as f:
        f.seek(offset)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _syncsafe(b: bytes) -> int:
    return (b[0] & 0x7F) << 21 | (b[1] & 0x7F) << 14 | (b[2] & 0x7F) << 7 | (b[3] & 0x7F)


def _to_syncsafe(n: int) -> bytes:
    if n >= 1 << 28:
        raise TagError("ID3 tag or frame too large")
    return bytes(((n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F))


def id3v2_size(head: bytes) -> int:
    """Bytes taken by an ID3v2 tag at the start of `head` (header, body and footer), 0 when there's none."""
    if len(head) >= 10 and head[:3] == b"ID3" and head[3] in (2, 3, 4):
        return 10 + _syncsafe(head[6:10]) + (10 if head[3] == 4 and head[5] & 0x10 else 0)
    return 0


@dataclass
class Picture:
    """An embedded picture, as a FLAC PICTURE block describes it (ID3's APIC and MP4's covr carry a subset)."""

    data: bytes = b""
    mime: str = "image/jpeg"
    type: int = 3  # 3: front cover
    desc: str = ""
    width: int = 0
    height: int = 0
    depth: int = 0
    colors: int = 0

    @classmethod
    def from_flac(cls, body: bytes) -> Picture:
        try:
            ptype, n = struct.unpack(">II", body[:8])
            pos = 8
            mime = body[pos : pos + n].decode("ascii", "replace")
            pos += n
            (n,) = struct.unpack(">I", body[pos : pos + 4])
            desc = body[pos + 4 : pos + 4 + n].decode("utf-8", "replace")
            pos += 4 + n
            width, height, depth, colors, n = struct.unpack(">IIIII", body[pos : pos + 20])
            data = body[pos + 20 : pos + 20 + n]
        except struct.error as exc:
            raise TagError("PICTURE block is truncated") from exc
        return cls(data, mime, ptype, desc, width, height, depth, colors)

    def flac_bytes(self) -> bytes:
        mime, desc = self.mime.encode("ascii", "replace"), self.desc.encode("utf-8")
        return (
            struct.pack(">II", self.type, len(mime))
            + mime
            + struct.pack(">I", len(desc))
            + desc
            + struct.pack(">IIIII", self.width, self.height, self.depth, self.colors, len(self.data))
            + self.data
        )


# ---- FLAC -----------------------------------------------------------------------------------------------------------


class FlacFile:
    """A FLAC file's metadata blocks. Vorbis comments keep their order and case; keys compare case-insensitively.

    `comments` is None when the file has no VORBIS_COMMENT block (add one by setting a tag)."""

    def __init__(self, path):
        self.path = Path(path)
        with open(self.path, "rb") as f:
            head = f.read(10)
            self.prefix = id3v2_size(head)  # an ID3v2 tag some taggers put before "fLaC"; kept as is
            f.seek(self.prefix)
            if f.read(4) != b"fLaC":
                raise TagError(f"{self.path.name} is not a FLAC file")
            self.blocks: list = []  # [[block_type, body]] in file order, without PADDING
            self.padding = 0
            last = False
            while not last:
                header = f.read(4)
                if len(header) < 4:
                    raise TagError(f"{self.path.name}: metadata blocks are truncated")
                last, btype, size = bool(header[0] & 0x80), header[0] & 0x7F, int.from_bytes(header[1:4], "big")
                if btype == 127:
                    raise TagError(f"{self.path.name}: invalid metadata block")
                if btype == PADDING:
                    f.seek(size, os.SEEK_CUR)
                    self.padding += 4 + size
                    continue
                body = f.read(size)
                if len(body) < size:
                    raise TagError(f"{self.path.name}: metadata block {btype} is truncated")
                self.blocks.append([btype, body])
            self.audio_offset = f.tell()
            f.seek(0, os.SEEK_END)
            self.file_size = f.tell()
        if self.audio_offset > self.file_size:  # metadata (padding) running past the end: cut short
            raise TagError(f"{self.path.name}: cut short (the metadata runs past the end)")
        if not self.blocks or self.blocks[0][0] != STREAMINFO:
            raise TagError(f"{self.path.name}: no STREAMINFO block")
        self.streaminfo: StreamInfo = parse_streaminfo(self.blocks[0][1])
        self.vendor = "libmn"
        self.comments: list | None = None  # [(key, value)]
        self.pictures: list = []
        for btype, body in self.blocks:
            if btype == VORBIS_COMMENT and self.comments is None:
                self.vendor, self.comments = _parse_vorbis(body)
            elif btype == PICTURE:
                self.pictures.append(Picture.from_flac(body))

    # tags
    @property
    def tags(self) -> dict:
        """Upper-cased keys, each with its values in order."""
        out: dict = {}
        for k, v in self.comments or []:
            out.setdefault(k.upper(), []).append(v)
        return out

    def first(self, key: str, default: str = "") -> str:
        values = self.tags.get(key.upper())
        return values[0] if values else default

    def __delitem__(self, key: str) -> None:
        if self.comments is not None:
            self.comments = [(k, v) for k, v in self.comments if k.upper() != key.upper()]

    def __setitem__(self, key: str, value) -> None:
        values = [value] if isinstance(value, str) else list(value)
        if "=" in key or not key or any(ord(c) < 0x20 or ord(c) > 0x7D for c in key):
            raise TagError(f"{key!r} is not a valid Vorbis comment name")
        del self[key]
        self.comments = (self.comments or []) + [(key, str(v)) for v in values]

    def clear_pictures(self) -> None:
        self.pictures = []

    def add_picture(self, pic: Picture) -> None:
        self.pictures.append(pic)

    # info
    @property
    def length(self) -> float:
        return self.streaminfo.duration

    @property
    def bitrate(self) -> int:
        """Bits per second of the audio frames (the file size after the metadata, over the length)."""
        return int((self.file_size - self.audio_offset) * 8 / self.length) if self.length else 0

    # writing
    def save(self) -> None:
        blocks = [b for b in self.blocks if b[0] not in (VORBIS_COMMENT, PICTURE)]
        if self.comments is not None:
            blocks.insert(1, [VORBIS_COMMENT, _vorbis_bytes(self.vendor, self.comments)])
        blocks += [[PICTURE, p.flac_bytes()] for p in self.pictures]
        for _btype, body in blocks:
            if len(body) >= 1 << 24:
                raise TagError(f"{self.path.name}: a metadata block would be over 16 MB (is the cover too big?)")
        needed = sum(4 + len(body) for _, body in blocks)
        space = self.audio_offset - self.prefix - 4
        if needed == space:
            pad = None
        elif needed + 4 <= space:
            pad = space - needed - 4
        else:
            pad = NEW_PADDING
        out = bytearray()
        items = blocks + ([[PADDING, bytes(pad)]] if pad is not None else [])
        for i, (btype, body) in enumerate(items):
            out += bytes([btype | (0x80 if i == len(items) - 1 else 0)]) + len(body).to_bytes(3, "big") + body
        if len(out) == space:
            _overwrite(self.path, self.prefix + 4, bytes(out))
        else:
            with open(self.path, "rb") as f:
                lead = f.read(self.prefix + 4)
            _rewrite(self.path, lead + bytes(out), self.audio_offset)
        self.__init__(self.path)


def _parse_vorbis(body: bytes) -> tuple:
    try:
        (n,) = struct.unpack("<I", body[:4])
        vendor = body[4 : 4 + n].decode("utf-8", "replace")
        pos = 4 + n
        (count,) = struct.unpack("<I", body[pos : pos + 4])
        pos += 4
        comments = []
        for _ in range(count):
            (n,) = struct.unpack("<I", body[pos : pos + 4])
            entry = body[pos + 4 : pos + 4 + n].decode("utf-8", "replace")
            pos += 4 + n
            key, sep, value = entry.partition("=")
            if sep:
                comments.append((key, value))
    except struct.error as exc:
        raise TagError("VORBIS_COMMENT block is truncated") from exc
    return vendor, comments


def _vorbis_bytes(vendor: str, comments: list) -> bytes:
    v = vendor.encode("utf-8")
    out = bytearray(struct.pack("<I", len(v)) + v + struct.pack("<I", len(comments)))
    for key, value in comments:
        e = f"{key}={value}".encode()
        out += struct.pack("<I", len(e)) + e
    return bytes(out)


# ---- ID3v2 (MP3) ----------------------------------------------------------------------------------------------------

ENCODINGS = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}
V22_IDS = {
    "TT1": "TIT1",
    "TT2": "TIT2",
    "TT3": "TIT3",
    "TP1": "TPE1",
    "TP2": "TPE2",
    "TP3": "TPE3",
    "TP4": "TPE4",
    "TAL": "TALB",
    "TRK": "TRCK",
    "TPA": "TPOS",
    "TYE": "TDRC",
    "TCO": "TCON",
    "TCM": "TCOM",
    "TPB": "TPUB",
    "TRC": "TSRC",
    "TCR": "TCOP",
    "TEN": "TENC",
    "TBP": "TBPM",
    "TLA": "TLAN",
    "TLE": "TLEN",
    "TOR": "TDOR",
    "TXX": "TXXX",
    "COM": "COMM",
    "ULT": "USLT",
    "UFI": "UFID",
    "WXX": "WXXX",
}
V23_DROPPED = {"RVAD", "EQUA", "TRDA", "TSIZ"}
PIC_MIME = {"JPG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "BMP": "image/bmp"}


def _unsync(data: bytes) -> bytes:
    return data.replace(b"\xff\x00", b"\xff")


def _terminator(enc: int) -> bytes:
    return b"\x00\x00" if enc in (1, 2) else b"\x00"


def _split(data: bytes, enc: int) -> tuple:
    """(text before the first terminator, the bytes after it)."""
    term = _terminator(enc)
    if len(term) == 1:
        i = data.find(term)
        return (data, b"") if i < 0 else (data[:i], data[i + 1 :])
    for i in range(0, len(data) - 1, 2):
        if data[i : i + 2] == term:
            return data[:i], data[i + 2 :]
    return data, b""


def _decode(raw: bytes, enc: int) -> str:
    if enc == 1 and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16-le", "replace")  # a UTF-16 string with no BOM: read as little-endian
    return raw.decode(ENCODINGS.get(enc, "latin-1"), "replace")


@dataclass
class Frame:
    """One ID3v2.4 frame: its id, its body, and its status flags (format flags are resolved on reading)."""

    id: str
    body: bytes
    flags: int = 0

    @property
    def desc(self) -> str:
        """What tells frames of one id apart: TXXX/WXXX/APIC/COMM/USLT's description, UFID's owner."""
        b = self.body
        if self.id == "UFID":
            return b.split(b"\x00", 1)[0].decode("latin-1")
        if not b:
            return ""
        enc = b[0]
        if self.id in ("TXXX", "WXXX"):
            return _decode(_split(b[1:], enc)[0], enc)
        if self.id in ("COMM", "USLT"):
            return _decode(_split(b[4:], enc)[0], enc)
        if self.id == "APIC":
            mime, rest = _split(b[1:], 0)
            return _decode(_split(rest[1:], enc)[0], enc)
        return ""

    @property
    def key(self) -> str:
        """The frame's key as tag tools write it: "TIT2", "TXXX:MusicBrainz Album Id", "APIC:Front cover"."""
        return f"{self.id}:{self.desc}" if self.id in ("TXXX", "WXXX", "APIC", "COMM", "USLT", "UFID") else self.id

    @property
    def text(self) -> list:
        """A text frame's values (TXXX: its value after the description)."""
        b = self.body
        if not b or not self.id.startswith("T"):
            return []
        enc, data = b[0], b[1:]
        if self.id == "TXXX":
            data = _split(data, enc)[1]
        values = []
        while data:
            raw, data = _split(data, enc)
            values.append(_decode(raw, enc))
        while values and values[-1] == "":
            values.pop()
        return values

    @property
    def data(self) -> bytes:
        """APIC's picture, or UFID's identifier."""
        b = self.body
        if self.id == "UFID":
            return b.split(b"\x00", 1)[1] if b"\x00" in b else b""
        if self.id == "APIC" and b:
            enc = b[0]
            mime, rest = _split(b[1:], 0)
            return _split(rest[1:], enc)[1]
        return b""

    @property
    def mime(self) -> str:
        if self.id == "APIC" and self.body:
            return _split(self.body[1:], 0)[0].decode("latin-1")
        return ""

    @property
    def picture_type(self) -> int:
        if self.id == "APIC" and self.body:
            rest = _split(self.body[1:], 0)[1]
            return rest[0] if rest else 0
        return 0


def text_frame(frame_id: str, text) -> Frame:
    values = [text] if isinstance(text, str) else list(text)
    return Frame(frame_id, b"\x03" + "\x00".join(str(v) for v in values).encode("utf-8"))


def txxx_frame(desc: str, text) -> Frame:
    values = [text] if isinstance(text, str) else list(text)
    return Frame("TXXX", b"\x03" + desc.encode("utf-8") + b"\x00" + "\x00".join(str(v) for v in values).encode("utf-8"))


def comm_frame(text: str, desc: str = "", lang: str = "eng") -> Frame:
    """A comment (COMM) frame: its language, its description ("" for the comment players show) and its text."""
    return Frame(
        "COMM",
        b"\x03"
        + lang.encode("latin-1")[:3].ljust(3, b" ")
        + desc.encode("utf-8")
        + b"\x00"
        + str(text).encode("utf-8"),
    )


def comm_text(frame: Frame) -> str:
    """A COMM frame's text (after its language and description)."""
    b = frame.body
    if len(b) < 4:
        return ""
    enc = b[0]
    return _decode(_split(b[4:], enc)[1], enc).rstrip("\x00")


def ufid_frame(owner: str, ident: str) -> Frame:
    return Frame("UFID", owner.encode("latin-1") + b"\x00" + ident.encode("ascii", "replace"))


def apic_frame(data: bytes, mime: str = "image/jpeg", ptype: int = 3, desc: str = "Front cover") -> Frame:
    return Frame(
        "APIC", b"\x03" + mime.encode("latin-1") + b"\x00" + bytes([ptype]) + desc.encode("utf-8") + b"\x00" + data
    )


class ID3:
    """The ID3v2 tag at the start of a file, read as v2.4 (v2.2 and v2.3 frames are upgraded) and written as v2.4."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.frames: list = []
        self.size_on_disk = 0
        self.version = 4
        if self.path is not None:
            self._load()

    def _load(self) -> None:
        with open(self.path, "rb") as f:
            head = f.read(10)
            self.size_on_disk = id3v2_size(head)
            if not self.size_on_disk:
                return
            data = f.read(_syncsafe(head[6:10]))
        major, flags = head[3], head[5]
        self.version = major
        if major < 4 and flags & 0x80:
            data = _unsync(data)
        pos = 0
        if flags & 0x40 and major >= 3:
            pos = 4 + struct.unpack(">I", data[:4])[0] if major == 3 else _syncsafe(data[:4])
        frames, dates = [], {}
        while pos < len(data):
            if major == 2:
                if pos + 6 > len(data) or data[pos] == 0:
                    break
                fid = data[pos : pos + 3].decode("latin-1", "replace")
                size, fflags, pos = int.from_bytes(data[pos + 3 : pos + 6], "big"), 0, pos + 6
            else:
                if pos + 10 > len(data) or data[pos] == 0:
                    break
                fid = data[pos : pos + 4].decode("latin-1", "replace")
                raw = data[pos + 4 : pos + 8]
                size = _syncsafe(raw) if major == 4 else struct.unpack(">I", raw)[0]
                fflags = struct.unpack(">H", data[pos + 8 : pos + 10])[0]
                pos += 10
            body = data[pos : pos + size]
            pos += size
            if len(body) < size or not fid.isalnum():
                break
            frame = self._upgrade(major, fid, fflags, body)
            if frame is None:
                continue
            if frame.id in ("TYER", "TDAT", "TIME"):
                dates[frame.id] = (frame.text or [""])[0]
                continue
            frames.append(frame)
        if dates.get("TYER") and not any(fr.id == "TDRC" for fr in frames):
            when = dates["TYER"]
            d = dates.get("TDAT", "")
            if len(d) == 4 and d.isdigit():
                when += f"-{d[2:]}-{d[:2]}"
                t = dates.get("TIME", "")
                if len(t) == 4 and t.isdigit():
                    when += f"T{t[:2]}:{t[2:]}"
            frames.append(text_frame("TDRC", when))
        self.frames = frames

    @staticmethod
    def _upgrade(major: int, fid: str, fflags: int, body: bytes) -> Frame | None:
        if major == 2:
            if fid == "PIC" and len(body) >= 5:
                enc, fmt, rest = body[0], body[1:4].decode("latin-1").upper(), body[4:]
                mime = PIC_MIME.get(fmt, "image/" + fmt.lower())
                return Frame("APIC", bytes([enc]) + mime.encode("latin-1") + b"\x00" + rest)
            fid = V22_IDS.get(fid, "")
            return Frame(fid, body) if fid else None
        if major == 3:
            if fflags & 0x0040:  # encrypted: can't be read or carried over
                return None
            if fflags & 0x0080:
                try:
                    body = zlib.decompress(body[4:])
                except zlib.error:
                    return None
            if fflags & 0x0020:
                body = body[1:]
            if fid in V23_DROPPED:
                return None
            fid = {"TORY": "TDOR", "IPLS": "TIPL"}.get(fid, fid)
            return Frame(fid, body, (fflags >> 1) & 0x7000)
        if fflags & 0x0004:  # v2.4 encrypted
            return None
        if fflags & 0x0040:
            body = body[1:]
        if fflags & 0x0002:
            body = _unsync(body)
        if fflags & 0x0001:
            body = body[4:]
        if fflags & 0x0008:
            try:
                body = zlib.decompress(body)
            except zlib.error:
                return None
        return Frame(fid, body, fflags & 0x7000)

    # access
    def keys(self) -> list:
        return [fr.key for fr in self.frames]

    def getall(self, key: str) -> list:
        return [fr for fr in self.frames if fr.key == key or (":" not in key and fr.id == key)]

    def get(self, key: str) -> Frame | None:
        found = self.getall(key)
        return found[0] if found else None

    def text(self, key: str) -> str:
        fr = self.get(key)
        values = fr.text if fr is not None else []
        return values[0] if values else ""

    def delall(self, key: str) -> None:
        self.frames = [fr for fr in self.frames if not (fr.key == key or (":" not in key and fr.id == key))]

    def add(self, frame: Frame) -> None:
        if frame.id.startswith("T") and frame.id != "TXXX" or frame.id in ("TXXX", "APIC", "UFID", "COMM"):
            self.delall(frame.key)
        self.frames.append(frame)

    def setall(self, key: str, frames: list) -> None:
        self.delall(key)
        self.frames += frames

    # writing
    def save(self, path=None) -> None:
        path = Path(path or self.path)
        body = bytearray()
        for fr in self.frames:
            body += fr.id.encode("latin-1") + _to_syncsafe(len(fr.body)) + struct.pack(">H", fr.flags) + fr.body
        with open(path, "rb") as f:
            old = id3v2_size(f.read(10))
        space = old - 10
        if old and len(body) <= space:
            data = b"ID3\x04\x00\x00" + _to_syncsafe(space) + bytes(body) + bytes(space - len(body))
            _overwrite(path, 0, data)
        else:
            pad = 1024
            data = b"ID3\x04\x00\x00" + _to_syncsafe(len(body) + pad) + bytes(body) + bytes(pad)
            _rewrite(path, data, old)
        self.path = path
        self._load()


# ---- MP3 stream info ------------------------------------------------------------------------------------------------

_BITRATES = {  # (MPEG-1?, layer): kbps by index
    (True, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (True, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (True, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (False, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (False, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
_BITRATES[(False, 3)] = _BITRATES[(False, 2)]
_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


@dataclass
class Mp3Info:
    length: float
    bitrate: int  # bits per second
    sample_rate: int
    channels: int
    mode: str  # "CBR", "VBR", "ABR" or "" when the file doesn't say


def _frame_header(h: bytes) -> tuple | None:
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return None
    version, layer_bits = (h[1] >> 3) & 3, (h[1] >> 1) & 3
    br_i, sr_i, pad = h[2] >> 4, (h[2] >> 2) & 3, (h[2] >> 1) & 1
    if version == 1 or layer_bits == 0 or br_i in (0, 15) or sr_i == 3:
        return None
    layer, v1 = 4 - layer_bits, version == 3
    bitrate, rate = _BITRATES[(v1, layer)][br_i] * 1000, _RATES[version][sr_i]
    channels = 1 if (h[3] >> 6) == 3 else 2
    if layer == 1:
        size, spf = (12 * bitrate // rate + pad) * 4, 384
    else:
        spf = 1152 if (layer == 2 or v1) else 576
        size = (144 if spf == 1152 else 72) * bitrate // rate + pad
    return v1, layer, bitrate, rate, channels, size, spf


def mp3_info(path) -> Mp3Info:
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(10)
        start = id3v2_size(head)
        f.seek(start)
        buf = f.read(256 * 1024)
        f.seek(0, os.SEEK_END)
        size = f.tell()
        tag_v1 = 0
        if size >= 128:
            f.seek(size - 128)
            tag_v1 = 128 if f.read(3) == b"TAG" else 0
    pos, hdr = 0, None
    while pos < len(buf) - 4:
        i = buf.find(b"\xff", pos)
        if i < 0 or i > len(buf) - 4:
            break
        hdr = _frame_header(buf[i : i + 4])
        if hdr and (i + hdr[5] + 4 > len(buf) or _frame_header(buf[i + hdr[5] : i + hdr[5] + 4])):
            pos = i
            break
        hdr, pos = None, i + 1
    if hdr is None:
        raise TagError(f"{path.name}: no MPEG audio frame found")
    v1, layer, bitrate, rate, channels, fsize, spf = hdr
    if pos + fsize > len(buf) and len(buf) < 256 * 1024:  # not even one whole frame before the file ends
        raise TagError(f"{path.name}: cut short (no whole MPEG audio frame)")
    frame = buf[pos : pos + max(fsize, 200)]
    audio_bytes = size - start - pos - tag_v1
    mode = ""
    xing_at = 4 + ((32 if channels == 2 else 17) if v1 else (17 if channels == 2 else 9))
    length = 0.0
    tag = frame[xing_at : xing_at + 4]
    if layer == 3 and tag in (b"Xing", b"Info"):
        flags = struct.unpack(">I", frame[xing_at + 4 : xing_at + 8])[0]
        p = xing_at + 8
        frames = nbytes = None
        if flags & 1:
            frames = struct.unpack(">I", frame[p : p + 4])[0]
            p += 4
        if flags & 2:
            nbytes = struct.unpack(">I", frame[p : p + 4])[0]
            p += 4
        p += (100 if flags & 4 else 0) + (4 if flags & 8 else 0)
        mode = "CBR" if tag == b"Info" else "VBR"
        lame = frame[p : p + 10]
        if len(lame) == 10 and lame[:4] in (b"LAME", b"Lavf", b"Lavc", b"L3.9", b"GOGO"):
            method = lame[9] & 0x0F
            mode = {1: "CBR", 8: "CBR", 2: "ABR", 9: "ABR", 3: "VBR", 4: "VBR", 5: "VBR", 6: "VBR"}.get(method, mode)
        if frames:
            length = frames * spf / rate
            if mode != "CBR":
                # the header frame is counted in the byte total but not in the frame count
                body = max(0, (nbytes if nbytes else audio_bytes) - fsize)
                bitrate = int(round(body * 8 / length))
            if len(lame) == 10 and len(frame) >= p + 24:
                delay_pad = int.from_bytes(frame[p + 21 : p + 24], "big")  # encoder delay and padding, 12 bits each
                gapless = frames * spf - (delay_pad >> 12) - (delay_pad & 0xFFF)
                if lame[:4] == b"LAME" and gapless > 0:
                    length = gapless / rate
    elif frame[36:40] == b"VBRI":
        nbytes, frames = struct.unpack(">II", frame[46:54])
        mode = "VBR"
        if frames:
            length = frames * spf / rate
            bitrate = int(nbytes * 8 / length)
    if not length:
        length = audio_bytes * 8 / bitrate if bitrate else 0.0
    return Mp3Info(length, bitrate, rate, channels, mode)


# ---- MP4 / M4A ------------------------------------------------------------------------------------------------------

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"ilst", b"edts", b"dinf"}
FREE_NAME = "com.apple.iTunes"


def _atoms(data: bytes, start: int = 0, end: int | None = None):
    """(name, offset, header size, total size) of each atom in data[start:end]."""
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, name = struct.unpack(">I4s", data[pos : pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size, hdr = struct.unpack(">Q", data[pos + 8 : pos + 16])[0], 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            raise TagError(f"bad MP4 atom {name!r}")
        yield name, pos, hdr, size
        pos += size


def _meta_children_at(data: bytes, off: int, hdr: int) -> int:
    """Where a meta atom's children start: after a version/flags word (iTunes, ISO) or straight away (QuickTime)."""
    return off + hdr + (0 if data[off + hdr + 4 : off + hdr + 8] in (b"hdlr", b"ilst") else 4)


def _data_atom(kind: int, payload: bytes) -> bytes:
    return struct.pack(">I4sII", 16 + len(payload), b"data", kind, 0) + payload


def _atom(name: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), name) + body


def _freeform(name: str, value) -> bytes:
    values = [value] if isinstance(value, str) else list(value)
    return _atom(
        b"----",
        _atom(b"mean", b"\0\0\0\0" + FREE_NAME.encode())
        + _atom(b"name", b"\0\0\0\0" + name.encode("utf-8"))
        + b"".join(_data_atom(1, str(v).encode("utf-8")) for v in values),
    )


@dataclass
class Mp4Item:
    """One iTunes metadata item: its atom name ("©nam", "trkn", "----:com.apple.iTunes:LABEL") and its data atoms
    as (type, payload)."""

    key: str
    values: list = field(default_factory=list)
    raw: bytes = b""  # the item's atom as it was in the file, written back unchanged if not replaced


class Mp4File:
    """An MP4/M4A file's moov atom: the audio's description and the iTunes metadata items."""

    def __init__(self, path):
        self.path = Path(path)
        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            self.file_size = f.tell()
            f.seek(0)
            self.top = []  # (name, offset, size)
            pos = 0
            while pos + 8 <= self.file_size:
                f.seek(pos)
                size, name = struct.unpack(">I4s", f.read(8))
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                elif size == 0:
                    size = self.file_size - pos
                if size < 8 or pos + size > self.file_size:
                    raise TagError(f"{self.path.name}: bad MP4 atom {name!r} at {pos}")
                self.top.append((name, pos, size))
                pos += size
            moov = next(((o, s) for n, o, s in self.top if n == b"moov"), None)
            if not self.top or self.top[0][0] != b"ftyp" or moov is None:
                raise TagError(f"{self.path.name} is not an MP4 file with a moov atom")
            f.seek(moov[0])
            self.moov_offset, self.moov = moov[0], f.read(moov[1])
        self.items: list = []
        self.codec = ""
        self.sample_rate = self.channels = self.bits = self.bitrate = 0
        self.length = 0.0
        self._read_audio()
        self._read_items()

    # reading
    def _find(self, data: bytes, path: list, start: int = 8, end: int | None = None):
        """Offsets (offset, header, size) of the atom at `path` under data[start:end], or None."""
        for name, off, hdr, size in _atoms(data, start, end):
            if name == path[0]:
                if len(path) == 1:
                    return off, hdr, size
                inner = _meta_children_at(data, off, hdr) if name == b"meta" else off + hdr
                return self._find(data, path[1:], inner, off + size)
        return None

    def _read_audio(self) -> None:
        m = self.moov
        for name, off, hdr, size in _atoms(m, 8):
            if name != b"trak":
                continue
            h = self._find(m, [b"mdia", b"hdlr"], off + hdr, off + size)
            if not h or m[h[0] + h[1] + 8 : h[0] + h[1] + 12] != b"soun":
                continue
            md = self._find(m, [b"mdia", b"mdhd"], off + hdr, off + size)
            if md:
                b = m[md[0] + md[1] : md[0] + md[2]]
                if b[0] == 1:
                    scale, dur = struct.unpack(">IQ", b[20:32])
                else:
                    scale, dur = struct.unpack(">II", b[12:20])
                self.length = dur / scale if scale else 0.0
            sd = self._find(m, [b"mdia", b"minf", b"stbl", b"stsd"], off + hdr, off + size)
            if sd:
                entry = sd[0] + sd[1] + 8
                esize, fmt = struct.unpack(">I4s", m[entry : entry + 8])
                self.channels, self.bits = struct.unpack(">HH", m[entry + 24 : entry + 28])
                self.sample_rate = struct.unpack(">I", m[entry + 32 : entry + 36])[0] >> 16
                qt_version = struct.unpack(">H", m[entry + 16 : entry + 18])[0]  # QuickTime sound entries v1, v2
                children = (entry + 36 + {1: 16, 2: 36}.get(qt_version, 0), entry + esize)
                if fmt == b"alac":
                    self.codec = "alac"
                    a = self._find(m, [b"alac"], *children)
                    if a and a[2] >= a[1] + 28:
                        c = m[a[0] + a[1] + 4 : a[0] + a[2]]
                        self.bits, self.channels = c[5], c[9]
                        avg, rate = struct.unpack(">II", c[16:24])
                        self.sample_rate = rate or self.sample_rate
                        self.bitrate = avg
                elif fmt == b"mp4a":
                    self.codec = "mp4a"
                    e = self._find(m, [b"esds"], *children)
                    if e:
                        self.bitrate = _esds_bitrate(m[e[0] + e[1] + 4 : e[0] + e[2]])
                else:
                    self.codec = fmt.decode("latin-1", "replace")
            if not self.bitrate:
                self.bitrate = self.sample_rate * self.bits * self.channels if self.codec == "alac" else 0
            break

    def _ilst(self):
        return self._find(self.moov, [b"udta", b"meta", b"ilst"])

    def _read_items(self) -> None:
        found = self._ilst()
        if not found:
            return
        off, hdr, size = found
        m = self.moov
        for name, ioff, ihdr, isize in _atoms(m, off + hdr, off + size):
            key = name.decode("latin-1")
            values, mean, nm = [], "", ""
            for cname, coff, chdr, csize in _atoms(m, ioff + ihdr, ioff + isize):
                body = m[coff + chdr : coff + csize]
                if cname == b"data" and len(body) >= 8:
                    values.append((struct.unpack(">I", body[:4])[0] & 0xFFFFFF, body[8:]))
                elif cname == b"mean":
                    mean = body[4:].decode("utf-8", "replace")
                elif cname == b"name":
                    nm = body[4:].decode("utf-8", "replace")
            if name == b"----":
                key = f"----:{mean}:{nm}"
            self.items.append(Mp4Item(key, values, m[ioff : ioff + isize]))

    def get(self, key: str) -> list:
        """The payloads of an item's data atoms."""
        return [payload for item in self.items if item.key == key for _, payload in item.values]

    def text(self, key: str) -> str:
        values = self.get(key)
        return values[0].decode("utf-8", "replace") if values else ""

    def texts(self, key: str) -> list:
        """Every text value of an item, in order (an item holds one data atom per value: two genres are two)."""
        return [
            payload.decode("utf-8", "replace")
            for item in self.items
            if item.key == key
            for kind, payload in item.values
            if kind == 1
        ]

    def pair(self, key: str) -> tuple:
        """trkn and disk: (number, total)."""
        values = self.get(key)
        if values and len(values[0]) >= 6:
            return struct.unpack(">HH", values[0][2:6])
        return 0, 0

    @property
    def covers(self) -> list:
        return self.get("covr")

    # editing
    def remove(self, key: str) -> None:
        self.items = [i for i in self.items if i.key != key]

    def set_text(self, key: str, value) -> None:
        """One text value, or a list of them (each its own data atom, as iTunes and Picard write several genres)."""
        self.remove(key)
        values = [value] if isinstance(value, str) else [str(v) for v in value]
        if not values:
            return
        data = [(1, v.encode("utf-8")) for v in values]
        if key.startswith("----:"):
            name = key.split(":", 2)[2]
            self.items.append(Mp4Item(key, data, _freeform(name, values)))
        else:
            name = key.encode("latin-1")
            self.items.append(Mp4Item(key, data, _atom(name, b"".join(_data_atom(1, p) for _, p in data))))

    def set_flag(self, key: str, on: bool) -> None:
        """A one-byte flag item (cpil: part of a compilation), type 21 as iTunes writes it."""
        self.remove(key)
        payload = b"\x01" if on else b"\x00"
        self.items.append(Mp4Item(key, [(21, payload)], _atom(key.encode("latin-1"), _data_atom(21, payload))))

    def flag(self, key: str) -> bool | None:
        """A flag item's value, None when the file hasn't the item."""
        values = self.get(key)
        return bool(values[0].strip(b"\x00")) if values else None

    def set_pair(self, key: str, number: int, total: int) -> None:
        self.remove(key)
        payload = struct.pack(">HHH", 0, number, total) + (b"\0\0" if key == "trkn" else b"")
        self.items.append(Mp4Item(key, [(0, payload)], _atom(key.encode("latin-1"), _data_atom(0, payload))))

    def set_cover(self, data: bytes, mime: str) -> None:
        self.remove("covr")
        kind = 14 if mime == "image/png" else 13
        self.items.append(Mp4Item("covr", [(kind, data)], _atom(b"covr", _data_atom(kind, data))))

    # writing
    def save(self) -> None:
        ilst = _atom(b"ilst", b"".join(i.raw for i in self.items))
        new_moov = self._with_ilst(ilst)
        delta = len(new_moov) - len(self.moov)
        moov_end = self.moov_offset + len(self.moov)
        after = [(n, o, s) for n, o, s in self.top if o >= moov_end]
        free_after = after[0] if after and after[0][0] in (b"free", b"skip") and after[0][1] == moov_end else None
        if delta == 0:
            _overwrite(self.path, self.moov_offset, new_moov)
        elif free_after and (delta == free_after[2] or free_after[2] - delta >= 8):
            rest = free_after[2] - delta  # the free atom shrinks (or grows) by what moov gains
            _overwrite(self.path, self.moov_offset, new_moov + (_atom(b"free", bytes(rest - 8)) if rest else b""))
        elif delta < 0 and -delta >= 8:
            _overwrite(self.path, self.moov_offset, new_moov + _atom(b"free", bytes(-delta - 8)))
        else:
            shift_mdat = any(n == b"mdat" for n, o, s in after)
            padding = _atom(b"free", bytes(NEW_PADDING - 8))
            skip = moov_end + (free_after[2] if free_after else 0)
            if shift_mdat:
                moved = (self.moov_offset + len(new_moov) + len(padding)) - skip
                new_moov = _shift_chunk_offsets(new_moov, moved, skip)
            with open(self.path, "rb") as f:
                lead = f.read(self.moov_offset)
            _rewrite(self.path, lead + new_moov + padding, skip)
        self.__init__(self.path)

    def _with_ilst(self, ilst: bytes) -> bytes:
        """moov with its udta/meta/ilst replaced (or added), every enclosing atom's size updated."""
        m = self.moov
        udta = self._find(m, [b"udta"])
        if udta is None:
            return _resize(m[:8], m[8:] + _atom(b"udta", _new_meta(ilst)))
        uoff, uhdr, usize = udta
        meta = self._find(m, [b"meta"], uoff + uhdr, uoff + usize)
        if meta is None:
            new_udta = _resize(m[uoff : uoff + uhdr], m[uoff + uhdr : uoff + usize] + _new_meta(ilst))
        else:
            moff, mhdr, msize = meta
            start = _meta_children_at(m, moff, mhdr)
            old = self._find(m, [b"ilst"], start, moff + msize)
            children = m[start : moff + msize]
            if old is None:
                children += ilst
            else:
                children = m[start : old[0]] + ilst + m[old[0] + old[2] : moff + msize]
            new_meta = _resize(m[moff:start], children)
            new_udta = _resize(m[uoff : uoff + uhdr], m[uoff + uhdr : moff] + new_meta + m[moff + msize : uoff + usize])
        head = 16 if m[:4] == b"\0\0\0\x01" else 8
        return _resize(m[:head], m[head:uoff] + new_udta + m[uoff + usize :])


def _resize(header: bytes, body: bytes) -> bytes:
    """An atom (or a meta atom's header with its version word) with its size set for `body`."""
    name = header[4:8]
    extra = header[16:] if header[:4] == b"\0\0\0\x01" else header[8:]  # meta's version/flags
    total = 8 + len(extra) + len(body)
    if total >= 1 << 32:
        raise TagError("MP4 atom too large")
    return struct.pack(">I4s", total, name) + extra + body


def _new_meta(ilst: bytes) -> bytes:
    hdlr = _atom(b"hdlr", b"\0\0\0\0" + b"\0\0\0\0" + b"mdir" + b"appl" + bytes(9))
    return _atom(b"meta", b"\0\0\0\0" + hdlr + ilst)


def _shift_chunk_offsets(moov: bytes, delta: int, after: int) -> bytes:
    """moov with every stco/co64 entry at or past `after` moved by `delta` bytes (the audio after moov moved when moov
    grew in front of it; audio before moov stays where it was)."""
    out = bytearray(moov)

    def walk(start: int, end: int) -> None:
        for name, off, hdr, size in _atoms(bytes(out), start, end):
            if name in (b"trak", b"mdia", b"minf", b"stbl"):
                walk(off + hdr, off + size)
            elif name in (b"stco", b"co64"):
                count = struct.unpack(">I", out[off + hdr + 4 : off + hdr + 8])[0]
                pos = off + hdr + 8
                width, fmt = (4, ">I") if name == b"stco" else (8, ">Q")
                for i in range(count):
                    p = pos + i * width
                    value = struct.unpack(fmt, out[p : p + width])[0]
                    value += delta if value >= after else 0
                    if value < 0 or (width == 4 and value >= 1 << 32):
                        raise TagError("audio offsets don't fit after the move (file over 4 GB?)")
                    out[p : p + width] = struct.pack(fmt, value)

    walk(8 if moov[:4] != b"\0\0\0\x01" else 16, len(moov))
    return bytes(out)


def _esds_bitrate(body: bytes) -> int:
    """avgBitrate (else maxBitrate) from an esds atom's DecoderConfigDescriptor."""

    def descriptor(pos: int):
        tag = body[pos]
        pos += 1
        size = 0
        for _ in range(4):
            b = body[pos]
            pos += 1
            size = (size << 7) | (b & 0x7F)
            if not b & 0x80:
                break
        return tag, pos, size

    try:
        tag, pos, size = descriptor(0)
        if tag != 3:
            return 0
        flags = body[pos + 2]
        pos += 3
        if flags & 0x80:
            pos += 2
        if flags & 0x40:
            pos += 1 + body[pos]
        if flags & 0x20:
            pos += 2
        tag, pos, size = descriptor(pos)
        if tag != 4:
            return 0
        max_br, avg_br = struct.unpack(">II", body[pos + 5 : pos + 13])
        return avg_br or max_br
    except (IndexError, struct.error):
        return 0


# ---- Ogg Vorbis and Opus --------------------------------------------------------------------------------------------

OGG_CRC = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7) if _r & 0x80000000 else (_r << 1)
    OGG_CRC.append(_r & 0xFFFFFFFF)
NO_GRANULE = 0xFFFFFFFFFFFFFFFF  # a page on which no packet ends


def _ogg_crc(page: bytes) -> int:
    crc = 0
    for b in page:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ OGG_CRC[((crc >> 24) ^ b) & 0xFF]
    return crc


@dataclass
class OggPage:
    flags: int
    granule: int
    serial: int
    seq: int
    lacing: bytes
    data: bytes
    offset: int = 0

    @property
    def size(self) -> int:
        return 27 + len(self.lacing) + len(self.data)

    def bytes(self) -> bytes:
        head = struct.pack("<4sBBQIII", b"OggS", 0, self.flags, self.granule, self.serial, self.seq, 0)
        page = bytearray(head + bytes([len(self.lacing)]) + self.lacing + self.data)
        struct.pack_into("<I", page, 22, _ogg_crc(page))
        return bytes(page)


def _read_page(f, name: str, check: bool = False) -> OggPage | None:
    """The next page; with `check`, its checksum must be right (a page that is rewritten gets a new one)."""
    offset = f.tell()
    head = f.read(27)
    if not head:
        return None
    if len(head) < 27 or head[:4] != b"OggS":
        raise TagError(f"{name}: not an Ogg page at byte {offset}")
    _, _, flags, granule, serial, seq, crc, nseg = struct.unpack("<4sBBQIIIB", head)
    lacing = f.read(nseg)
    data = f.read(sum(lacing))
    if len(lacing) < nseg or len(data) < sum(lacing):
        raise TagError(f"{name}: an Ogg page is cut short")
    if check and _ogg_crc(head[:22] + bytes(4) + head[26:] + lacing + data) != crc:
        raise TagError(f"{name}: damaged page")
    return OggPage(flags, granule, serial, seq, lacing, data, offset)


def _paginate(packets: list, serial: int, seq: int) -> list:
    """Header packets laid out on pages of their own (each packet may span pages; at most 255 segments a page)."""
    lacing, pages, cont = [], [], False
    for _i, packet in enumerate(packets):
        n = len(packet)
        segs = [255] * (n // 255) + [n % 255]
        pos = 0
        for j, seg in enumerate(segs):
            lacing.append((seg, packet[pos : pos + seg], j == len(segs) - 1))
            pos += seg
    chunk = []
    for k, item in enumerate(lacing):
        chunk.append(item)
        if len(chunk) == 255 or k == len(lacing) - 1:
            ends = chunk[-1][2] or any(c[2] for c in chunk)
            pages.append(
                OggPage(
                    0x01 if cont else 0,
                    0 if ends else NO_GRANULE,
                    serial,
                    seq + len(pages),
                    bytes(c[0] for c in chunk),
                    b"".join(c[1] for c in chunk),
                )
            )
            cont = not chunk[-1][2]
            chunk = []
    return pages


class OggFile:
    """The comment header of an Ogg Vorbis (.ogg) or Opus (.opus) file: Vorbis comments, as FLAC's, with covers as
    METADATA_BLOCK_PICTURE comments. Only the header pages are rewritten; audio pages keep their bytes (when the header
    takes more or fewer pages, the later pages' sequence numbers and checksums are written again)."""

    def __init__(self, path):
        self.path = Path(path)
        name = self.path.name
        with open(self.path, "rb") as f:
            first = _read_page(f, name)
            if first is None or not first.flags & 0x02:
                raise TagError(f"{name} is not an Ogg file")
            self.serial = first.serial
            ident = first.data
            if ident.startswith(b"\x01vorbis"):
                self.codec, wanted = "vorbis", 3
                self.channels = ident[11]
                (self.sample_rate,) = struct.unpack("<I", ident[12:16])
                self.preskip = 0
            elif ident.startswith(b"OpusHead"):
                self.codec, wanted = "opus", 2
                self.channels = ident[9]
                (self.preskip,) = struct.unpack("<H", ident[10:12])
                self.sample_rate = 48000  # Opus always decodes at 48 kHz
            elif ident.startswith(b"\x7fFLAC") and ident[9:13] == b"fLaC" and len(ident) >= 51:
                # Ogg FLAC: the first packet holds STREAMINFO, then one packet for each other metadata block
                self.codec, wanted = "flac", 0
                packed = struct.unpack(">Q", ident[27:35])[0]
                self.sample_rate = packed >> 44
                self.channels = ((packed >> 41) & 7) + 1
                self.bits = ((packed >> 36) & 0x1F) + 1
                self.preskip = 0
            else:
                raise TagError(f"{name}: an Ogg stream that is not Vorbis, Opus or FLAC")
            self.ident_page = first
            packets, current, page = [ident], b"", first
            self.header_pages = [first]
            count = int.from_bytes(ident[7:9], "big") if self.codec == "flac" else 0

            def headers_left():
                if self.codec != "flac":
                    return len(packets) < wanted
                # the last-block flag, or the count of header packets the first packet gives (0: not given)
                last = (packets[-1][0] if len(packets) > 1 else ident[13]) & 0x80
                counted = count and len(packets) - 1 >= count
                return not (last or counted)

            while headers_left():
                page = _read_page(f, name)
                if page is None:
                    raise TagError(f"{name}: the Ogg headers are cut short")
                if page.serial != self.serial:
                    raise TagError(f"{name}: more than one stream")  # rewriting the headers would drop the others' pages
                self.header_pages.append(page)
                pos = 0
                for seg in page.lacing:
                    current += page.data[pos : pos + seg]
                    pos += seg
                    if seg < 255:
                        if not headers_left() or (self.codec == "flac" and current[:1] in (b"\xff", b"\x7f")):
                            raise TagError(f"{name}: audio begins on a header page")  # 0xff is a frame, never a block
                        packets.append(current)
                        current = b""
                if current and not headers_left():
                    raise TagError(f"{name}: audio begins on a header page")
            if self.codec == "flac" and count and (len(packets) - 1 != count or not packets[-1][0] & 0x80):
                raise TagError(f"{name}: the header count and the last-block flag disagree")
            self.audio_offset = f.tell()
            f.seek(0, os.SEEK_END)
            self.file_size = f.tell()
            f.seek(0)
            self._seen = (self.file_size, hashlib.sha1(f.read(self.audio_offset)).digest())
        self.packets = packets
        self._length = None
        if self.codec == "flac":
            self._open_flac_blocks(name)
            return
        comment = packets[1]
        magic = b"\x03vorbis" if self.codec == "vorbis" else b"OpusTags"
        if not comment.startswith(magic):
            raise TagError(f"{name}: no comment header")
        self.vendor, self.comments = _parse_vorbis(comment[len(magic) :])
        body = comment[len(magic) :]
        self._trailer = body[self._comments_end(body) :]  # Opus padding, Vorbis's framing bit

    def _open_flac_blocks(self, name: str) -> None:
        """Ogg FLAC: the Vorbis comment block (type 4) is read; picture blocks (type 6) are kept as the cover list."""
        self._trailer = b""
        self._comment_at = next((i for i, p in enumerate(self.packets) if i and p[0] & 0x7F == 4), None)
        if self._comment_at is None:
            raise TagError(f"{name}: no comment block")
        self.vendor, self.comments = _parse_vorbis(self.packets[self._comment_at][4:])
        self._flac_pictures = [p[4:] for i, p in enumerate(self.packets) if i and p[0] & 0x7F == 6]

    @staticmethod
    def _comments_end(body: bytes) -> int:
        (n,) = struct.unpack("<I", body[:4])
        pos = 4 + n
        (count,) = struct.unpack("<I", body[pos : pos + 4])
        pos += 4
        for _ in range(count):
            (n,) = struct.unpack("<I", body[pos : pos + 4])
            pos += 4 + n
        return pos

    # tags: the same as FlacFile's, the pictures kept among the comments
    tags = FlacFile.tags
    first = FlacFile.first
    __delitem__ = FlacFile.__delitem__
    __setitem__ = FlacFile.__setitem__

    @property
    def pictures(self) -> list:
        import base64

        out = []
        for body in getattr(self, "_flac_pictures", []):  # Ogg FLAC's own picture blocks
            try:
                out.append(Picture.from_flac(body))
            except Exception:
                continue
        for k, v in self.comments or []:
            if k.upper() == "METADATA_BLOCK_PICTURE":
                try:
                    out.append(Picture.from_flac(base64.b64decode(v)))
                except Exception:
                    continue
        return out

    def clear_pictures(self) -> None:
        del self["METADATA_BLOCK_PICTURE"]
        if self.codec == "flac":
            self._flac_pictures = []

    def add_picture(self, pic: Picture) -> None:
        import base64

        if self.codec == "flac":
            self._flac_pictures.append(pic.flac_bytes())
            return
        self.comments = (self.comments or []) + [
            ("METADATA_BLOCK_PICTURE", base64.b64encode(pic.flac_bytes()).decode("ascii"))
        ]

    # info
    @property
    def length(self) -> float:
        if self._length is None:
            granule = 0
            with open(self.path, "rb") as f:  # the last page of this stream that has a granule position
                f.seek(max(self.audio_offset, self.file_size - 256 * 1024))
                tail = f.read()
            pos = tail.rfind(b"OggS")
            while pos >= 0:
                if pos + 27 <= len(tail):
                    g, serial = struct.unpack("<QI", tail[pos + 6 : pos + 18])
                    if serial == self.serial and g != NO_GRANULE:
                        granule = g
                        break
                pos = tail.rfind(b"OggS", 0, pos)
            self._length = max(0, granule - self.preskip) / self.sample_rate if self.sample_rate else 0.0
        return self._length

    @property
    def bitrate(self) -> int:
        """Vorbis: the encoder's nominal bitrate when it gave one (as players show it); else the audio's size over its
        length."""
        if self.codec == "vorbis":
            (nominal,) = struct.unpack("<i", self.packets[0][20:24])
            if nominal > 0:
                return nominal
        return int((self.file_size - self.audio_offset) * 8 / self.length) if self.length else 0

    # writing
    def _flac_header_packets(self) -> list:
        """Ogg FLAC's packets after STREAMINFO: the other blocks as they were, the comment block made again, the
        pictures last, the last-block flag on the final one."""
        blocks = []
        for i, p in enumerate(self.packets):
            if i == 0 or p[0] & 0x7F == 6:
                continue
            if i == self._comment_at:
                body = _vorbis_bytes(self.vendor, self.comments or [])
                p = bytes([4]) + len(body).to_bytes(3, "big") + body
            blocks.append(bytes([p[0] & 0x7F]) + p[1:])
        for body in self._flac_pictures:
            blocks.append(bytes([6]) + len(body).to_bytes(3, "big") + body)
        blocks[-1] = bytes([blocks[-1][0] | 0x80]) + blocks[-1][1:]
        return blocks

    def save(self) -> None:
        name = self.path.name
        old = self.header_pages[1:]
        ident = None
        if self.codec == "flac":
            blocks = self._flac_header_packets()
            packets = blocks
            if len(blocks) != int.from_bytes(self.packets[0][7:9], "big") and int.from_bytes(self.packets[0][7:9], "big"):
                first = self.packets[0]  # the count of header packets after this one has changed
                ident = replace(self.ident_page, data=first[:7] + len(blocks).to_bytes(2, "big") + first[9:])
        else:
            magic = b"\x03vorbis" if self.codec == "vorbis" else b"OpusTags"
            trailer = self._trailer if self.codec == "opus" else b"\x01"
            packets = [magic + _vorbis_bytes(self.vendor, self.comments or []) + trailer] + self.packets[2:]
        pages = _paginate(packets, self.serial, old[0].seq)
        shift = len(pages) - len(old)
        # One open file for the check and the copy: a save by someone else moves the path to a new file, never this one
        with open(self.path, "rb") as src:
            size = os.fstat(src.fileno()).st_size
            lead = src.read(self.audio_offset)  # the ident page (and anything before it), the old header pages
            if (size, hashlib.sha1(lead).digest()) != self._seen:
                raise TagError(f"{name}: changed since it was opened")  # another save moved the audio
            lead = lead[: old[0].offset]
            if ident is not None:
                src.seek(ident.offset)
                _read_page(src, name, check=True)  # rewritten with a new checksum: it must have had a right one
                lead = lead[: ident.offset] + ident.bytes() + lead[ident.offset + ident.size :]
            new_head = lead + b"".join(p.bytes() for p in pages)
            fd, tmp = tempfile.mkstemp(prefix=".libmn-tags-", suffix=self.path.suffix, dir=self.path.parent)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(new_head)
                    src.seek(self.audio_offset)
                    if not shift:
                        shutil.copyfileobj(src, out, COPY_CHUNK)
                    else:
                        while True:
                            page = _read_page(src, name, check=True)  # renumbering must not make a bad page look good
                            if page is None:
                                break
                            if page.serial == self.serial:
                                page.seq = (page.seq + shift) & 0xFFFFFFFF
                                out.write(page.bytes())
                            else:
                                src.seek(page.offset)
                                out.write(src.read(page.size))
                    out.flush()
                    os.fsync(out.fileno())
                    if out.tell() - len(new_head) != size - self.audio_offset:
                        raise TagError(f"{name}: the audio did not all arrive in the new file")
                mine = os.fstat(src.fileno())
            except BaseException:
                _unlink(tmp)
                raise
        # the source is closed before the swap: Windows can't replace a file that is still open
        try:
            shutil.copymode(self.path, tmp)
            now = os.stat(self.path)
            if (now.st_ino, now.st_mtime_ns, now.st_size) != (mine.st_ino, mine.st_mtime_ns, mine.st_size):
                raise TagError(f"{name}: changed while it was being saved")
            os.replace(tmp, self.path)
        except BaseException:
            _unlink(tmp)
            raise
        self.__init__(self.path)


def _unlink(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


# ---- any format -----------------------------------------------------------------------------------------------------


@dataclass
class AudioInfo:
    length: float = 0.0
    sample_rate: int = 0
    bits: int = 0
    bitrate: int = 0
    channels: int = 0


def audio_info(path) -> AudioInfo:
    """Length, rate, bit depth and bitrate of any audio file flacmn reads (tinytag for the formats not handled here)."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".flac":
        f = FlacFile(path)
        si = f.streaminfo
        return AudioInfo(f.length, si.sample_rate, si.bits_per_sample, f.bitrate, si.channels)
    if suffix == ".mp3":
        m = mp3_info(path)
        return AudioInfo(m.length, m.sample_rate, 0, m.bitrate, m.channels)
    if suffix in (".m4a", ".mp4", ".m4b"):
        m = Mp4File(path)
        return AudioInfo(m.length, m.sample_rate, m.bits if m.codec == "alac" else 0, m.bitrate, m.channels)
    if suffix in (".ogg", ".opus"):
        o = OggFile(path)
        return AudioInfo(o.length, o.sample_rate, o.bits if o.codec == "flac" else 0, o.bitrate, o.channels)
    if suffix == ".wv":
        return wavpack_info(path)
    if suffix == ".ape":
        return ape_info(path)
    from tinytag import TinyTag

    try:
        t = TinyTag.get(str(path))
    except Exception as exc:
        raise TagError(f"{path.name}: {exc}") from exc
    return AudioInfo(
        float(t.duration or 0),
        int(t.samplerate or 0),
        int(t.bitdepth or 0),
        int((t.bitrate or 0) * 1000),
        int(t.channels or 0),
    )


# ---- WavPack, Monkey's Audio and APEv2 tags ----------------------------------------------------------------------

WV_RATES = (6000, 8000, 9600, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000, 192000)


def wavpack_info(path) -> AudioInfo:
    """A WavPack file's length, rate and bit depth from its first block header (the WavPack 4/5 block format)."""
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(32)
    if len(head) < 32 or head[:4] != b"wvpk":
        raise TagError(f"{path.name}: not a WavPack file")
    (version,) = struct.unpack_from("<H", head, 8)
    if not 0x402 <= version <= 0x410:
        raise TagError(f"{path.name}: WavPack version {version:#x} not known")
    total_u8 = head[11]
    (total,) = struct.unpack_from("<I", head, 12)
    (flags,) = struct.unpack_from("<I", head, 24)
    rate_i = (flags >> 23) & 0xF
    rate = WV_RATES[rate_i] if rate_i < len(WV_RATES) else 0
    if not rate:
        raise TagError(f"{path.name}: WavPack sample rate not given in the header")
    bits = ((flags & 3) + 1) * 8 - ((flags >> 13) & 0x1F)
    channels = 1 if flags & 4 else 2
    samples = 0 if total == 0xFFFFFFFF else total + (total_u8 << 32)
    length = samples / rate if samples else 0.0
    size = path.stat().st_size
    return AudioInfo(length, rate, bits, int(size * 8 / length) if length else 0, channels)


def ape_info(path) -> AudioInfo:
    """A Monkey's Audio file's length, rate and bit depth (its descriptor and header, version 3.98 and later)."""
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(128)
    if len(head) < 76 or head[:4] != b"MAC ":
        raise TagError(f"{path.name}: not a Monkey's Audio file")
    (version,) = struct.unpack_from("<H", head, 4)
    if version < 3980:
        raise TagError(f"{path.name}: Monkey's Audio version {version} is too old to read")
    (desc_bytes,) = struct.unpack_from("<I", head, 8)
    if desc_bytes + 24 > len(head):
        raise TagError(f"{path.name}: Monkey's Audio header cut short")
    _comp, _flags, per_frame, final, frames, bits, channels, rate = struct.unpack_from("<HHIIIHHI", head, desc_bytes)
    if not rate or not frames:
        raise TagError(f"{path.name}: Monkey's Audio header says no audio")
    length = ((frames - 1) * per_frame + final) / rate
    size = path.stat().st_size
    return AudioInfo(length, rate, bits, int(size * 8 / length) if length else 0, channels)


def apev2_tags(path) -> dict:
    """The APEv2 tag at a file's end (WavPack, Monkey's Audio), as {KEY in capitals: first text value}; {} when it
    has none. An ID3v1 tag after it is skipped."""
    path = Path(path)
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        for back in (0, 128):
            if end - back < 32:
                continue
            f.seek(end - back - 32)
            footer = f.read(32)
            if footer[:8] == b"APETAGEX":
                break
        else:
            return {}
        _ver, size, count, _flags = struct.unpack_from("<IIII", footer, 8)
        if size < 32 or size > end:
            return {}
        f.seek(end - back - size)
        body = f.read(size - 32)
    out, i = {}, 0
    for _ in range(count):
        if i + 8 > len(body):
            break
        vsize, iflags = struct.unpack_from("<II", body, i)
        k_end = body.find(b"\0", i + 8)
        if k_end < 0:
            break
        key = body[i + 8 : k_end].decode("ascii", "replace").upper()
        value = body[k_end + 1 : k_end + 1 + vsize]
        i = k_end + 1 + vsize
        if (iflags >> 1) & 3 == 0 and key not in out:  # text (not binary, not a link)
            out[key] = value.decode("utf-8", "replace").split("\0")[0]
    return out


def tinytag_tags(path) -> dict:
    """AIFF's ID3 chunk and WAV's INFO/id3 chunks, read by tinytag: {"title", "artist", "albumartist", "album",
    "track", "tracktotal", "disc", "disctotal", "date", "genre"}."""
    from tinytag import TinyTag

    try:
        t = TinyTag.get(str(path))
    except Exception as exc:
        raise TagError(f"{Path(path).name}: {exc}") from exc
    s = lambda v: str(v).strip() if v not in (None, "") else ""
    return {
        "title": s(t.title),
        "artist": s(t.artist),
        "albumartist": s(t.albumartist),
        "album": s(t.album),
        "track": int(t.track or 0),
        "tracktotal": int(t.track_total or 0),
        "disc": int(t.disc or 0),
        "disctotal": int(t.disc_total or 0),
        "date": s(t.year),
        "genre": s(t.genre),
    }


def front_cover(path) -> bytes | None:
    """The embedded front cover (else the first picture) of a FLAC, MP3 or M4A file; tinytag for other formats."""
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        if suffix == ".flac":
            pics = FlacFile(path).pictures
            return next((p.data for p in pics if p.type == 3), pics[0].data) if pics else None
        if suffix == ".mp3":
            frames = ID3(path).getall("APIC")
            return next((fr.data for fr in frames if fr.picture_type == 3), frames[0].data) if frames else None
        if suffix in (".m4a", ".mp4", ".m4b"):
            covers = Mp4File(path).covers
            return covers[0] if covers else None
        if suffix in (".ogg", ".opus"):
            pics = OggFile(path).pictures
            return next((p.data for p in pics if p.type == 3), pics[0].data) if pics else None
        from tinytag import TinyTag

        t = TinyTag.get(str(path), image=True)
        img = t.images.front_cover or t.images.any
        return img.data if img else None
    except (TagError, OSError, ValueError):
        return None
    except Exception:
        return None
