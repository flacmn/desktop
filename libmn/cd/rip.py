"""Ripping an audio CD into the library: read carefully, check, tag from MusicBrainz, file it like any other album.

Test and copy: every track is read twice (a test pass, then the copy pass) and the two compared sector by sector.
Sectors that differ are read again, with the drive's cache flushed first (by reading far away on the disc), until one
version of each has come back the same way twice, up to a limit of re-reads. A sector that never settles is kept as
read most often and reported as uncertain. Sectors the drive can't read at all are silence, and uncertain too.

Read offset: every drive reads a few samples early or late. The offset (in samples, as the published drive lists give
it; it can be negative) shifts what is read so the files hold exactly what was pressed; samples before the start of the
disc or past its end are silence.

CRCs, as EAC prints them: CRC-32 of each track's audio data. The test CRC is the test pass's; the copy CRC is the
file's, after any re-reads. They agree when a track read the same twice.

Tracks span INDEX 01 to the next track's INDEX 01: a gap (INDEX 00) belongs to the track before it, as most rippers
do by default; rip.json keeps each gap's length so a burn can put the gaps back. A hidden track before track 1 (at
least 4 seconds that aren't silence) is saved as track 0.

What it writes, in the library's usual Artist/Album (Year)/NN - Title.flac: FLAC level 8 (checked with flac -t), the
tags tagging.py writes (with the MusicBrainz IDs) plus ISRC, BARCODE (the disc's MCN), MUSICBRAINZ_DISCID and
PRE_EMPHASIS=1 for a track whose TOC flag says so; and rip.log (for people) and rip.json (for the app) beside them.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from collections.abc import Callable

from .. import __version__, binaries, tagging
from ..events import CancelCheck, check
from ..musicbrainz import MBError, credit_name, format_summary
from ..tagging import AlbumMeta, TrackMeta
from .drive import Drive, ReadError
from .toc import SAMPLES_PER_SECTOR, SECTOR_BYTES, SECTORS_PER_SECOND, Toc, clean_isrc, clean_mcn, msf

REREADS = 16  # re-reads of a stretch before its sectors that still disagree are called uncertain
AGREE = 2  # identical reads that settle a sector
CACHE_FLUSH = 1200  # sectors read far away to empty the drive's cache (about 2.8 MB; drive caches are 0.5-8 MB)
CHUNK = 27  # sectors per read call (about 64 KB), as rippers use
HIDDEN_MIN = 4 * SECTORS_PER_SECOND  # a pregap before track 1 shorter than a CD track can be isn't a hidden track
PROGRESS_SECTORS = 150


class RipError(RuntimeError):
    pass


# ---- the album's tags --------------------------------------------------------------------------------------------------


@dataclass
class RipMeta(AlbumMeta):
    """An album's tags for a rip: the release's number of discs, so disc 1 of 2 is tagged and named as such."""

    discs: int = 1

    @property
    def disctotal(self) -> int:
        return max(self.discs, max((t.disc for t in self.tracks), default=1))

    def tracktotal(self, disc: int) -> int:
        return sum(1 for t in self.tracks if t.disc == disc and t.track > 0)  # a hidden track 0 isn't counted


def source(number: int) -> str:
    """The key a TOC track's TrackMeta goes by (tagging.apply pairs files with tracks by it)."""
    return f"track{number:02d}"


def blank_meta(toc: Toc) -> RipMeta:
    """Tags to type in when MusicBrainz doesn't know the disc: CD-Text if the disc has it, else just numbers."""
    meta = RipMeta(albumartist=toc.performer, album=toc.title)
    for t in toc.audio_tracks:
        meta.tracks.append(
            TrackMeta(
                source(t.number),
                t.title or f"Track {t.number}",
                t.number,
                artist="" if t.performer == toc.performer else t.performer,
                length=round(toc.sectors(t.number) / SECTORS_PER_SECOND, 2),
            )
        )
    meta.sources = {"albumartist": "cd-text" if toc.performer else "", "album": "cd-text" if toc.title else ""}
    return meta


def _medium_for(release: dict, disc_id: str, count: int) -> tuple:
    """(the medium this disc is, exact): the one MusicBrainz lists the disc ID on, else the first with as many tracks."""
    media = [m for m in release.get("media", []) if (m.get("format") or "CD").lower() not in ("dvd-video", "blu-ray")]
    for m in media:
        if any(d.get("id") == disc_id for d in m.get("discs", [])):
            return m, True
    for m in media:
        if len(m.get("tracks", [])) == count or m.get("track-count") == count:
            return m, False
    return (media[0] if media else {}), False


def meta_from_release(release: dict, toc: Toc, disc_id: str = "") -> tuple:
    """(RipMeta, medium position, exact match, warnings) from a release as /ws/2/discid returns it."""
    audio = toc.audio_tracks
    medium, exact = _medium_for(release, disc_id, len(audio))
    label_info = (release.get("label-info") or [{}])[0] or {}
    credits = release.get("artist-credit") or []
    group = release.get("release-group") or {}
    position = int(medium.get("position") or 1)
    meta = RipMeta(
        albumartist=credit_name(credits),
        album=release.get("title", ""),
        date=group.get("first-release-date") or release.get("date", ""),
        label=(label_info.get("label") or {}).get("name", ""),
        catalog=label_info.get("catalog-number") or "",
        mb_release_id=release.get("id", ""),
        mb_releasegroup_id=group.get("id", ""),
        mb_albumartist_id=(credits[0].get("artist") or {}).get("id", "") if credits else "",
        discs=max(1, len(release.get("media", [])) or 1),
    )
    meta.sources = {f: "musicbrainz" for f in ("albumartist", "album", "date", "label", "catalog", "tracks")}
    theirs = medium.get("tracks", [])
    warnings = []
    if len(theirs) != len(audio):
        warnings.append(
            f"MusicBrainz lists {len(theirs)} tracks on this disc and the disc has {len(audio)}: check the titles"
        )
    for i, t in enumerate(audio):
        mt = theirs[i] if i < len(theirs) else {}
        rec = mt.get("recording") or {}
        artist = credit_name(mt.get("artist-credit") or rec.get("artist-credit") or [])
        meta.tracks.append(
            TrackMeta(
                source(t.number),
                mt.get("title") or rec.get("title") or f"Track {t.number}",
                i + 1,
                position,
                "" if not artist or artist == meta.albumartist else artist,
                round(toc.sectors(t.number) / SECTORS_PER_SECOND, 2),
                mt.get("id", ""),
                rec.get("id", ""),
            )
        )
    # a rip keeps its pressing: the disc's own ID says which release it is (Edit tags and Health check take the album only)
    return meta, position, exact, warnings


def lookup(client, toc: Toc) -> dict:
    """MusicBrainz's releases for the disc, best first: {"disc_id", "matches": [...], "error"}. Each match carries the
    tags it would give ("meta"). Releases MusicBrainz knows by this disc ID come first ("exact"), then releases it only
    finds by the track lengths; none at all means typing the tags in (or adding the disc on MusicBrainz)."""
    disc_id = toc.disc_id()
    out = {"disc_id": disc_id, "matches": [], "error": "", "submit_url": toc.submit_url()}
    try:
        data = client.discid(disc_id, toc.toc_string())
    except MBError as exc:
        out["error"] = str(exc)
        return out
    for r in data.get("releases", []):
        meta, position, exact, warnings = meta_from_release(r, toc, disc_id)
        label_info = (r.get("label-info") or [{}])[0] or {}
        out["matches"].append(
            {
                "release_id": r.get("id", ""),
                "title": r.get("title", ""),
                "artist": meta.albumartist,
                "date": r.get("date", ""),
                "country": r.get("country", ""),
                "barcode": r.get("barcode") or "",
                "label": (label_info.get("label") or {}).get("name", ""),
                "catalog": label_info.get("catalog-number") or "",
                "formats": format_summary(r),
                "disc": position,
                "discs": meta.discs,
                "exact": exact,
                "status": r.get("status", ""),
                "warnings": warnings,
                "meta": meta.to_dict(),
            }
        )
    out["matches"].sort(
        key=lambda m: (
            not m["exact"],
            bool(m["warnings"]),
            (m["status"] or "Official") != "Official",
            m["date"] or "9999",
        )
    )
    return out


# ---- reading -------------------------------------------------------------------------------------------------------------


class Reader:
    """Reads the disc in corrected sectors: 588-sample blocks of what was pressed, the read offset applied. Block b is
    the disc's samples from b*588; it comes from drive sectors that straddle it when the offset isn't a whole sector."""

    def __init__(self, drive: Drive, toc: Toc, offset: int = 0, flush: int = CACHE_FLUSH):
        self.drive, self.toc, self.offset, self.flush = drive, toc, int(offset), flush
        self.reads = 0  # sectors asked of the drive

    def _span(self, lba0: int, lba1: int) -> tuple:
        """Drive sectors [lba0, lba1) as bytes, silence outside the disc; (bytes, {sectors that could not be read})."""
        out, failed = bytearray((lba1 - lba0) * SECTOR_BYTES), set()
        lo, hi = max(lba0, 0), min(lba1, self.toc.leadout)
        x = lo
        while x < hi:
            n = min(CHUNK, hi - x)
            try:
                data = self.drive.read_sectors(x, n)
                self.reads += n
            except ReadError:
                data = bytearray()
                for y in range(x, x + n):  # one at a time, to find the sector that fails
                    try:
                        data += self.drive.read_sectors(y, 1)
                    except ReadError:
                        failed.add(y)
                        data += bytes(SECTOR_BYTES)
                    self.reads += 1
            out[(x - lba0) * SECTOR_BYTES : (x - lba0 + n) * SECTOR_BYTES] = data
            x += n
        return bytes(out), failed

    def blocks(self, first: int, count: int) -> tuple:
        """Corrected blocks [first, first + count): (bytes, {blocks touched by a sector that could not be read})."""
        s0 = first * SAMPLES_PER_SECTOR + self.offset
        lba0 = s0 // SAMPLES_PER_SECTOR
        lba1 = -(-(s0 + count * SAMPLES_PER_SECTOR) // SAMPLES_PER_SECTOR)
        data, failed = self._span(lba0, lba1)
        cut = (s0 - lba0 * SAMPLES_PER_SECTOR) * 4
        bad = set()
        for lba in failed:  # which corrected blocks that sector fed
            lo = lba * SAMPLES_PER_SECTOR - self.offset
            bad.update(
                b
                for b in range(lo // SAMPLES_PER_SECTOR, (lo + SAMPLES_PER_SECTOR - 1) // SAMPLES_PER_SECTOR + 1)
                if first <= b < first + count
            )
        return data[cut : cut + count * SECTOR_BYTES], bad

    def flush_cache(self, near: int) -> None:
        """Read far from `near` so the drive's cache holds nothing of it any more."""
        if self.flush <= 0:
            return
        far = 0 if near > self.toc.leadout // 2 else max(0, self.toc.leadout - self.flush)
        n = min(self.flush, self.toc.leadout)
        x = far
        while x < far + n:
            try:
                self.drive.read_sectors(x, min(CHUNK, far + n - x))
            except ReadError:
                pass
            x += CHUNK


@dataclass
class TrackRip:
    number: int  # on the disc; 0 for a hidden track
    start: int  # first block (LBA)
    sectors: int
    pregap: int = 0  # sectors of INDEX 00 before `start` (in the track before, or the hidden track)
    test_crc: str = ""
    copy_crc: str = ""
    reread_sectors: int = 0  # sectors that read differently and were read again
    rereads: int = 0  # sector re-reads in all
    uncertain: list = field(default_factory=list)  # LBAs that never read the same twice (or not at all)
    unreadable: list = field(default_factory=list)
    peak: float = 0.0  # 0..1
    silent: bool = False
    pre_emphasis: bool = False
    isrc: str = ""
    file: str = ""

    @property
    def verdict(self) -> str:
        if self.uncertain:
            return "uncertain"
        return "fixed" if self.reread_sectors else "ok"

    def to_dict(self) -> dict:
        return {**asdict(self), "verdict": self.verdict, "seconds": round(self.sectors / SECTORS_PER_SECOND, 2)}


def _crcs(data: bytes) -> list:
    return [zlib.crc32(data[i : i + SECTOR_BYTES]) for i in range(0, len(data), SECTOR_BYTES)]


def _runs(blocks: list, join: int = 4) -> list:
    """Sorted block numbers as (first, count) runs, joining runs less than `join` apart (fewer, longer reads)."""
    out = []
    for b in blocks:
        if out and b - (out[-1][0] + out[-1][1]) < join:
            out[-1][1] = b - out[-1][0] + 1
        else:
            out.append([b, 1])
    return [tuple(r) for r in out]


def read_track(
    reader: Reader,
    rip: TrackRip,
    raw: Path,
    *,
    rereads: int = REREADS,
    progress=None,
    cancel: CancelCheck | None = None,
) -> TrackRip:
    """Test and copy one track into `raw` (headerless 16-bit little-endian stereo)."""
    first, count = rip.start, rip.sectors
    emit = progress or (lambda e: None)
    test, test_crc = [], 0
    reader.flush_cache(first)
    for i in range(0, count, PROGRESS_SECTORS):  # the test pass: CRCs only
        check(cancel)
        n = min(PROGRESS_SECTORS, count - i)
        data, bad = reader.blocks(first + i, n)
        crcs = _crcs(data)
        for b in bad:  # an unreadable sector never "agrees"
            crcs[b - first - i] = -1
        test.extend(crcs)
        test_crc = zlib.crc32(data, test_crc)
        emit({"step": "test", "fraction": (i + n) / count / 2})
    reader.flush_cache(first)
    votes: dict = {}  # block -> {crc: [times, data]}
    unreadable: set = set()
    differ = []
    with open(raw, "wb") as out:  # the copy pass: the data, compared as it comes
        for i in range(0, count, PROGRESS_SECTORS):
            check(cancel)
            n = min(PROGRESS_SECTORS, count - i)
            data, bad = reader.blocks(first + i, n)
            out.write(data)
            for j, c in enumerate(_crcs(data)):
                b = first + i + j
                if b in bad:
                    unreadable.add(b)
                    differ.append(b)
                elif c != test[i + j]:
                    differ.append(b)
                    sector = data[j * SECTOR_BYTES : (j + 1) * SECTOR_BYTES]
                    votes[b] = {c: [1, sector]}
                    if test[i + j] != -1:
                        votes[b][test[i + j]] = [1, None]  # the test pass's version, its data not kept
            emit({"step": "copy", "fraction": 0.5 + (i + n) / count / 2})
    for b in unreadable:
        votes.setdefault(b, {})
    settled: dict = {}  # block -> data agreed on
    rip.reread_sectors = len(differ)
    for run_first, run_count in _runs(sorted(differ)):
        for attempt in range(rereads):
            todo = [b for b in range(run_first, run_first + run_count) if b in votes and b not in settled]
            if not todo:
                break
            check(cancel)
            emit({"step": "reread", "fraction": 1.0, "attempt": attempt + 1, "sectors": len(todo)})
            reader.flush_cache(todo[0])
            lo, hi = todo[0], todo[-1] + 1
            data, bad = reader.blocks(lo, hi - lo)
            rip.rereads += len(todo)
            for b in todo:
                if b in bad:
                    continue
                sector = data[(b - lo) * SECTOR_BYTES : (b - lo + 1) * SECTOR_BYTES]
                entry = votes[b].setdefault(zlib.crc32(sector), [0, None])
                entry[0] += 1
                entry[1] = sector
                if entry[0] >= AGREE:
                    settled[b] = sector
                    unreadable.discard(b)
    with open(raw, "r+b") as out:
        for b, versions in votes.items():
            data = settled.get(b)
            if data is None:  # never agreed: the version read most often
                rip.uncertain.append(b)
                known = [(times, data) for times, data in versions.values() if data is not None]
                data = max(known, key=lambda v: v[0])[1] if known else None
                if data is None:
                    continue  # never read at all: it stays silence
            out.seek((b - first) * SECTOR_BYTES)
            out.write(data)
    rip.uncertain.sort()
    rip.unreadable = sorted(unreadable)
    rip.test_crc = f"{test_crc:08X}"
    rip.copy_crc, rip.peak = _crc_and_peak(raw)
    rip.silent = rip.peak == 0
    return rip


def _crc_and_peak(raw: Path) -> tuple:
    import numpy as np

    crc, peak = 0, 0
    with open(raw, "rb") as fh:
        while chunk := fh.read(1 << 20):
            crc = zlib.crc32(chunk, crc)
            a = np.frombuffer(chunk[: len(chunk) // 2 * 2], dtype="<i2")
            if a.size:
                peak = max(peak, int(np.abs(a.astype(np.int32)).max()))
    return f"{crc:08X}", round(min(peak, 32767) / 32767, 4)


# ---- writing -------------------------------------------------------------------------------------------------------------


def encode_flac(raw: Path, out: Path) -> None:
    exe = binaries.flac()
    if not exe:
        raise RipError("flac was not found, so the rip can't be saved")
    proc = subprocess.run(
        [
            exe,
            "-8",
            "-s",
            "-f",
            "--force-raw-format",
            "--endian=little",
            "--sign=signed",
            "--channels=2",
            "--bps=16",
            "--sample-rate=44100",
            "-o",
            str(out),
            str(raw),
        ],
        capture_output=True,
        **binaries.NO_WINDOW,
    )
    if proc.returncode != 0 or not out.is_file():
        out.unlink(missing_ok=True)  # never a half-written track left in the library
        raise RipError(f"flac could not encode {out.name}: {proc.stderr.decode('utf-8', 'replace').strip()[-200:]}")


def target_folder(library: Path, meta: AlbumMeta) -> Path:
    """Artist/Album (Year) in the library. A folder that is already there is used when none of the new files' names
    are taken (the other disc of the album); otherwise "Album (Year) (2)" and so on."""
    folder = tagging.album_folder(library, meta)
    names = {n.casefold() for n in tagging.planned_names(meta, {t.source: ".flac" for t in meta.tracks}).values()}
    n = 2
    base = folder
    while folder.exists() and (not folder.is_dir() or any(p.name.casefold() in names for p in folder.iterdir())):
        folder = base.with_name(f"{base.name} ({n})")
        n += 1
    return folder


def _extra_tags(path: Path, tags: dict) -> None:
    from ..tagfile import FlacFile

    audio = FlacFile(path)
    for k, v in tags.items():
        if v:
            audio[k] = v
    audio.save()


@dataclass
class RipResult:
    folder: str
    tracks: list
    verdict: str  # "ok": every track read the same twice; "fixed": re-reads settled every
    # difference; "uncertain": some sectors never did
    log: str
    problems: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "folder": self.folder,
            "tracks": [t.to_dict() for t in self.tracks],
            "verdict": self.verdict,
            "log": self.log,
            "problems": self.problems,
        }


def rip(
    drive: Drive,
    library: Path,
    meta: RipMeta,
    *,
    offset: int = 0,
    rereads: int = REREADS,
    flush: int = CACHE_FLUSH,
    release: dict | None = None,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> RipResult:
    """Rip the disc in `drive` into `library` with `meta`'s tags (one TrackMeta per audio track, by source()).
    `release` is the chosen MusicBrainz match, for the log. Progress: {"stage": "rip", "step": "test" | "copy" |
    "reread" | "encode" | "track", "track", "index", "total", "fraction"}; "track" carries the finished track."""
    library = Path(library).resolve()
    toc = drive.read_toc()
    emit = progress or (lambda e: None)
    started = time.time()
    by_source = {t.source: t for t in meta.tracks}
    plan = []
    if toc.hidden_sectors >= HIDDEN_MIN:
        plan.append(TrackRip(0, 0, toc.hidden_sectors))
    for t in toc.audio_tracks:
        if source(t.number) in by_source:
            plan.append(
                TrackRip(
                    t.number,
                    t.start,
                    toc.sectors(t.number),
                    pregap=t.pregap,
                    pre_emphasis=t.pre_emphasis,
                    isrc=clean_isrc(t.isrc),
                )
            )
    if not any(r.number for r in plan):
        raise RipError("no tracks to rip")
    reader = Reader(drive, toc, offset, flush)
    folder = target_folder(library, meta)
    created = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    staged, done, applied = {}, [], None
    try:
        with tempfile.TemporaryDirectory(prefix="libmn-rip-") as tmp:
            for index, r in enumerate(plan, 1):

                def track_progress(e, r=r, index=index):
                    emit({"stage": "rip", "track": r.number, "index": index, "total": len(plan), **e})

                raw = Path(tmp) / f"{r.number:02d}.raw"
                read_track(reader, r, raw, rereads=rereads, progress=track_progress, cancel=cancel)
                if r.number == 0 and r.silent:  # a silent pregap: nothing hidden after all
                    raw.unlink(missing_ok=True)
                    continue
                track_progress({"step": "encode", "fraction": 1.0})
                out = folder / f".libmn-rip-{r.number:02d}.flac"
                encode_flac(raw, out)
                raw.unlink(missing_ok=True)
                staged[source(r.number)] = out
                done.append(r)
                track_progress({"step": "track", "fraction": 1.0, "result": r.to_dict()})
        tracks_meta = list(meta.tracks)
        if any(r.number == 0 for r in done):  # the hidden track: track 0, before track 1
            disc = tracks_meta[0].disc if tracks_meta else 1
            tracks_meta.insert(
                0,
                TrackMeta(source(0), "Hidden track", 0, disc, length=round(toc.hidden_sectors / SECTORS_PER_SECOND, 2)),
            )
        meta = RipMeta.from_dict({**meta.to_dict(), "tracks": [asdict(t) for t in tracks_meta if t.source in staged]})
        applied = tagging.apply(folder, meta, staged, verify=tagging.flac_test)
        files = {t.source: f for t, f in zip([t for t in meta.tracks if t.source in staged], applied.files)}
        disc_id = toc.disc_id()
        for r in done:
            f = files.get(source(r.number))
            if f is None:
                continue
            r.file = f.name
            _extra_tags(
                f,
                {
                    "ISRC": r.isrc,
                    "BARCODE": clean_mcn(toc.mcn),
                    "MUSICBRAINZ_DISCID": disc_id,
                    "PRE_EMPHASIS": "1" if r.pre_emphasis else "",
                },
            )
    except BaseException:
        for p in list(staged.values()) + (applied.files if applied is not None else []):  # tagged and renamed too
            p.unlink(missing_ok=True)
        if created:
            try:
                folder.rmdir()
                folder.parent.rmdir()  # the artist folder, when the rip made it
            except OSError:
                pass
        raise
    verdict = (
        "uncertain"
        if any(r.verdict == "uncertain" for r in done)
        else "fixed"
        if any(r.verdict == "fixed" for r in done)
        else "ok"
    )
    record = {
        "version": 1,
        "app": f"flacmn library {__version__}",
        "date": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "seconds": round(time.time() - started, 1),
        "drive": drive.info(),
        "read_offset": int(offset),
        "read_mode": {"mode": "test and copy", "rereads": rereads, "agree": AGREE, "cache_flush": flush},
        "disc_id": disc_id,
        "toc": toc.to_dict(),
        "release": release or {},
        "meta": meta.to_dict(),
        "tracks": [r.to_dict() for r in done],
        "verdict": verdict,
        "problems": applied.problems,
    }
    log = rip_log(record)
    (folder / "rip.log").write_text(log, encoding="utf-8")
    (folder / "rip.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return RipResult(str(folder), done, verdict, log, applied.problems)


VERDICT_TEXT = {"ok": "Read the same twice", "fixed": "Re-read until it agreed", "uncertain": "Some sectors uncertain"}


def rip_log(record: dict) -> str:
    """rip.log: what was read, how, and how well, for people (rip.json holds the same for the app)."""
    toc = Toc.from_dict(record["toc"])
    rel = record.get("release") or {}
    offset = record["read_offset"]
    mode = record["read_mode"]
    lines = [
        f"{record['app']} rip log, {record['date'].replace('T', ' ')}",
        "",
        f"Drive:        {record['drive'].get('name', '')}",
        f"Read offset:  {offset:+d} samples" if offset else "Read offset:  0 samples",
        f"Read mode:    test and copy: every track read twice; sectors that differ re-read (up to "
        f"{mode['rereads']} times, the drive's cache flushed first) until {mode['agree']} reads agree",
        f"Disc ID:      {record['disc_id']}  (MusicBrainz)",
    ]
    if rel.get("release_id"):
        lines.append(
            f"MusicBrainz:  {rel.get('artist', '')} / {rel.get('title', '')} ({rel.get('date', '')}"
            f"{', ' + rel['country'] if rel.get('country') else ''}), release {rel['release_id']}"
        )
    else:
        lines.append("MusicBrainz:  not matched; tags typed in")
    if toc.mcn:
        lines.append(f"Catalogue:    {toc.mcn}  (MCN)")
    lines += ["", "Table of contents", "  Track  Start     Length    Start sector  End sector  Flags"]
    for t in toc.tracks:
        flags = ", ".join(
            f
            for f, on in (("data", not t.audio), ("pre-emphasis", t.pre_emphasis), ("copy permitted", t.copy_permitted))
            if on
        )
        lines.append(
            f"  {t.number:>5}  {msf(t.start)}  {msf(toc.sectors(t.number))}  {t.start:>12}  "
            f"{toc.end(t.number) - 1:>10}  {flags}"
        )
    lines.append(f"  Lead-out {toc.leadout}")
    if toc.hidden_sectors:
        lines.append(f"  Before track 1: {msf(toc.hidden_sectors)} (its pregap)")
    for t in record["tracks"]:
        lines += ["", f"Track {t['number']:>2}  {t['file']}" if t["number"] else f"Hidden track  {t['file']}"]
        if t.get("pregap") and t["number"] > 1:
            lines.append(f"  Gap before it {msf(t['pregap'])} (kept at the end of the track before)")
        lines.append(f"  Pre-emphasis  {'yes (tagged PRE_EMPHASIS=1)' if t['pre_emphasis'] else 'no'}")
        if t.get("isrc"):
            lines.append(f"  ISRC          {t['isrc']}")
        lines += [
            f"  Peak level    {t['peak'] * 100:.1f} %",
            f"  Test CRC      {t['test_crc']}",
            f"  Copy CRC      {t['copy_crc']}",
        ]
        if t["reread_sectors"]:
            lines.append(f"  Re-reads      {t['reread_sectors']} sector(s) read differently; {t['rereads']} re-read(s)")
        else:
            lines.append("  Re-reads      none")
        if t["uncertain"]:
            where = ", ".join(msf(x) for x in t["uncertain"][:12]) + (" ..." if len(t["uncertain"]) > 12 else "")
            lines.append(f"  Uncertain     {len(t['uncertain'])} sector(s) never read the same twice, at {where}")
        if t.get("unreadable"):
            lines.append(f"  Unreadable    {len(t['unreadable'])} sector(s): saved as silence")
        lines.append(f"  {VERDICT_TEXT[t['verdict']]}")
    n = len(record["tracks"])
    counts = {v: sum(1 for t in record["tracks"] if t["verdict"] == v) for v in VERDICT_TEXT}
    lines.append("")
    if record["verdict"] == "ok":
        lines.append(f"All {n} tracks read the same twice.")
    elif record["verdict"] == "fixed":
        lines.append(f"{counts['fixed']} of {n} tracks needed re-reads; every sector agreed in the end.")
    else:
        lines.append(
            f"{counts['uncertain']} of {n} tracks have sectors that never read the same twice: "
            "clean the disc and rip those tracks again."
        )
    for p in record.get("problems") or []:
        lines.append(f"Problem: {p}")
    return "\n".join(lines) + "\n"
