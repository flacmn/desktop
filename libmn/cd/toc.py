"""An audio CD's table of contents, and the MusicBrainz disc ID computed from it.

A disc is addressed in sectors (frames) of 2352 bytes: 588 stereo 16-bit samples, 1/75 of a second. Sector numbers
here are LBAs: 0 is the first sector after the 2-second lead-in (absolute time 00:02:00), which is why MusicBrainz adds
150 to every offset.

What the TOC holds for each track: where it starts (its INDEX 01), and its control bits: pre-emphasis, digital copy
permitted, data track, four-channel. What it does not hold comes from the Q sub-channel and is kept here too: the
disc's catalogue number (MCN), each track's ISRC and pregap (INDEX 00), and CD-Text (titles and performers).

Track 1 normally starts at LBA 0. When it starts later, the sectors before it are its pregap: some discs hide a whole
track there ("hidden track one audio"), which a rip saves as track 0.

The disc ID (https://musicbrainz.org/doc/Disc_ID_Calculation): SHA-1 over the first and last track numbers ("%02X")
and 100 offsets ("%08X": the lead-out, then tracks 1 to 99, 0 for the ones a disc doesn't have), each plus 150, in
base64 with "." "_" "-" in place of "+" "/" "=". An enhanced CD (audio, then a data session) counts only its audio
tracks, with the lead-out where the audio session ends: 11400 sectors before the data track.
"""

from __future__ import annotations

import base64
import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field

SECTOR_BYTES = 2352
SAMPLES_PER_SECTOR = 588  # stereo samples (4 bytes each)
SECTORS_PER_SECOND = 75
LEAD_IN = 150  # sectors before LBA 0: 2 seconds
SESSION_GAP = 11400  # lead-out, lead-in and pregap between an enhanced CD's audio and data sessions
CD_RATE = 44100

# control bits of a track (the low nibble of its TOC entry)
PRE_EMPHASIS, COPY_PERMITTED, DATA, FOUR_CHANNEL = 0x1, 0x2, 0x4, 0x8

ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
MCN = re.compile(r"^\d{13}$")


@dataclass
class TocTrack:
    number: int
    start: int  # LBA of INDEX 01
    control: int = 0  # PRE_EMPHASIS | COPY_PERMITTED | DATA | FOUR_CHANNEL
    pregap: int = 0  # sectors of INDEX 00 before `start` (from the sub-channel), 0 when not known
    isrc: str = ""
    title: str = ""  # CD-Text
    performer: str = ""

    @property
    def audio(self) -> bool:
        return not self.control & DATA

    @property
    def pre_emphasis(self) -> bool:
        return bool(self.control & PRE_EMPHASIS)

    @property
    def copy_permitted(self) -> bool:
        return bool(self.control & COPY_PERMITTED)

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "audio": self.audio,
            "pre_emphasis": self.pre_emphasis,
            "copy_permitted": self.copy_permitted,
        }


@dataclass
class Toc:
    tracks: list = field(default_factory=list)  # [TocTrack], in order
    leadout: int = 0  # LBA of the lead-out: the disc's length in sectors
    mcn: str = ""  # the catalogue number (usually the barcode), when the disc has one
    title: str = ""  # CD-Text
    performer: str = ""

    @property
    def first(self) -> int:
        return self.tracks[0].number if self.tracks else 0

    @property
    def last(self) -> int:
        return self.tracks[-1].number if self.tracks else 0

    @property
    def audio_tracks(self) -> list:
        return [t for t in self.tracks if t.audio]

    def track(self, number: int) -> TocTrack:
        for t in self.tracks:
            if t.number == number:
                return t
        raise KeyError(f"no track {number} on this disc")

    def end(self, number: int) -> int:
        """The LBA just after a track: where the next track starts (its pregap belongs to this track, as rippers
        do by default), or the end of the audio session for the last audio track of an enhanced CD."""
        i = next(i for i, t in enumerate(self.tracks) if t.number == number)
        if i + 1 < len(self.tracks):
            nxt = self.tracks[i + 1]
            return nxt.start - SESSION_GAP if self.tracks[i].audio and not nxt.audio else nxt.start
        return self.leadout

    def sectors(self, number: int) -> int:
        return self.end(number) - self.track(number).start

    @property
    def audio_leadout(self) -> int:
        """Where the audio ends: the lead-out, or for an enhanced CD the end of its audio session."""
        audio = self.audio_tracks
        return self.end(audio[-1].number) if audio else 0

    @property
    def hidden_sectors(self) -> int:
        """Sectors before track 1 (its pregap): where a hidden track would be."""
        return self.tracks[0].start if self.tracks and self.tracks[0].number == 1 and self.tracks[0].audio else 0

    @property
    def seconds(self) -> float:
        return self.audio_leadout / SECTORS_PER_SECOND

    # ---- MusicBrainz ---------------------------------------------------------------------------------------------
    def disc_id(self) -> str:
        audio = self.audio_tracks
        if not audio:
            raise ValueError("a disc with no audio tracks has no MusicBrainz disc ID")
        offsets = [0] * 100
        offsets[0] = self.audio_leadout + LEAD_IN
        for t in audio:
            offsets[t.number] = t.start + LEAD_IN
        text = f"{audio[0].number:02X}{audio[-1].number:02X}" + "".join(f"{o:08X}" for o in offsets)
        digest = base64.b64encode(hashlib.sha1(text.encode("ascii")).digest()).decode("ascii")
        return digest.translate(str.maketrans("+/=", "._-"))

    def toc_string(self) -> str:
        """The TOC as MusicBrainz's ?toc= parameter takes it: first, last, lead-out, then each track's offset."""
        audio = self.audio_tracks
        return " ".join(
            str(n)
            for n in [
                audio[0].number,
                audio[-1].number,
                self.audio_leadout + LEAD_IN,
                *(t.start + LEAD_IN for t in audio),
            ]
        )

    def submit_url(self) -> str:
        """Where to add this disc on MusicBrainz (opened in the browser, only when you choose to)."""
        return (
            f"https://musicbrainz.org/cdtoc/attach?id={self.disc_id()}&tracks={len(self.audio_tracks)}"
            f"&toc={self.toc_string().replace(' ', '+')}"
        )

    def to_dict(self) -> dict:
        audio = self.audio_tracks
        return {
            "tracks": [
                {
                    **t.to_dict(),
                    "end": self.end(t.number),
                    "sectors": self.sectors(t.number),
                    "seconds": round(self.sectors(t.number) / SECTORS_PER_SECOND, 2),
                }
                for t in self.tracks
            ],
            "leadout": self.leadout,
            "mcn": self.mcn,
            "title": self.title,
            "performer": self.performer,
            "first": self.first,
            "last": self.last,
            "audio_tracks": len(audio),
            "seconds": round(self.seconds, 2),
            "hidden_sectors": self.hidden_sectors,
            "disc_id": self.disc_id() if audio else "",
            "toc": self.toc_string() if audio else "",
        }

    @classmethod
    def from_dict(cls, data: dict) -> Toc:
        keys = TocTrack.__dataclass_fields__
        tracks = [TocTrack(**{k: v for k, v in t.items() if k in keys}) for t in data.get("tracks", [])]
        return cls(
            tracks=tracks,
            leadout=int(data.get("leadout", 0)),
            mcn=data.get("mcn", ""),
            title=data.get("title", ""),
            performer=data.get("performer", ""),
        )

    @classmethod
    def from_offsets(cls, first: int, offsets: list, leadout: int) -> Toc:
        """A TOC from MusicBrainz-style numbers (each offset and the lead-out include the 150-sector lead-in)."""
        return cls([TocTrack(first + i, o - LEAD_IN) for i, o in enumerate(offsets)], leadout - LEAD_IN)


# ---- time ------------------------------------------------------------------------------------------------------------


def msf(sectors: int) -> str:
    """Sectors as mm:ss:ff (75 frames a second), as cue sheets and cdrdao write them."""
    m, rest = divmod(int(sectors), 60 * SECTORS_PER_SECOND)
    s, f = divmod(rest, SECTORS_PER_SECOND)
    return f"{m:02d}:{s:02d}:{f:02d}"


def parse_msf(text: str) -> int:
    m = re.fullmatch(r"\s*(\d+):(\d{1,2}):(\d{1,2})\s*", text or "")
    if not m:
        raise ValueError(f"not a mm:ss:ff time: {text!r}")
    mm, ss, ff = (int(x) for x in m.groups())
    if ss >= 60 or ff >= SECTORS_PER_SECOND:
        raise ValueError(f"not a mm:ss:ff time: {text!r}")
    return (mm * 60 + ss) * SECTORS_PER_SECOND + ff


def clean_isrc(value: str) -> str:
    """An ISRC as the disc stores it (12 characters, no dashes), or "" when it isn't one."""
    v = re.sub(r"[\s-]", "", value or "").upper()
    return v if ISRC.match(v) else ""


def clean_mcn(value: str) -> str:
    v = re.sub(r"\D", "", value or "")
    return v if MCN.match(v) and v != "0" * 13 else ""


# ---- CD-Text ---------------------------------------------------------------------------------------------------------
# CD-Text is ISO 8859-1 (Latin-1) here: anything outside it is spelled with the nearest Latin-1 letters, and what a
# player will show is previewed before burning.
CDTEXT_MAP = {
    "‘": "'",
    "’": "'",
    "‚": ",",
    "“": '"',
    "”": '"',
    "„": '"',
    "–": "-",
    "—": "-",
    "‐": "-",
    "−": "-",
    "…": "...",
    "•": "*",
    "€": "EUR",
    "Œ": "OE",
    "œ": "oe",
    "Ł": "L",
    "ł": "l",
    "Đ": "D",
    "đ": "d",
    "ı": "i",
    "ſ": "s",
    "ẞ": "SS",
    "™": "(TM)",
    " ": " ",
}
CDTEXT_PACK_CHARS = 12  # characters per CD-Text pack
CDTEXT_MAX_PACKS = 253  # packs in one language block, after its 3 size-information packs


def latin1(text: str) -> str:
    """`text` with every character in Latin-1: kept when it is, else mapped or stripped of its accents, else "?"."""
    out = []
    for ch in text or "":
        if ord(ch) < 256 and (ch.isprintable() or ch == " "):
            out.append(ch)
        elif ch in CDTEXT_MAP:
            out.append(CDTEXT_MAP[ch])
        else:
            base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
            out.append(base if base and all(ord(c) < 256 for c in base) else "?")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def cdtext_packs(strings: list) -> int:
    """How many packs a list of CD-Text fields takes (each string ends with a 0 byte; 12 bytes a pack)."""
    total = sum(len(s.encode("latin-1")) + 1 for s in strings)
    return -(-total // CDTEXT_PACK_CHARS)
