"""Filing a transfer into the library: each track cut from its side, tagged, and saved like a ripped CD.

The sides themselves are never changed: a track is decoded from its side between two split points and encoded again
as FLAC (level 8, the side's own rate and bits), streamed through the two flac processes so an hour-long side never
has to fit in memory. Between tracks of a side nothing is added or taken away, so the side plays on gaplessly. Only
the first track's start and the last track's end on each side get a short fade (the needle landing, the run-out),
unless that's turned off.

What it writes, in the library's usual Artist/Album (Year)/NN - Title.flac (a single in "Title (Year) [Single]", an EP
in "... [EP]"): the tags tagging.apply writes (with the MusicBrainz IDs and the pressing when a release was chosen)
plus MEDIA ("12\\" Vinyl", "Cassette") and RELEASETYPE (album, single or ep), and
transfer.json and transfer.log beside the tracks, now with the tracks and where each was cut.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import binaries, tagging
from ..cd.rip import _extra_tags, target_folder
from ..events import CancelCheck, Progress, check, noop
from ..tagging import AlbumMeta
from .record import RAW, RecordError, Side, _flac, pack, raw_args
from .split import unpack
from .transfer import Transfer

FADE_IN = 0.05  # seconds: the needle landing
FADE_OUT = 1.0  # seconds: into the run-out groove


@dataclass
class Cut:
    source: str  # the TrackMeta it becomes
    side: str
    start: float  # seconds into the side
    end: float

    @classmethod
    def from_dict(cls, d: dict) -> Cut:
        return cls(str(d["source"]), str(d["side"]), float(d["start"]), float(d["end"]))


def cut(
    path: Path, side: Side, start: float, end: float, out: Path, *, fade_in: float = 0.0, fade_out: float = 0.0
) -> int:
    """Encode side samples [start, end) into `out` as FLAC, fading in and out over the given seconds. Returns frames."""
    a = max(0, int(round(start * side.rate)))
    b = min(side.frames or 1 << 62, int(round(end * side.rate)))
    if b <= a:
        raise ValueError(f"a track from {start:.2f} s to {end:.2f} s has nothing in it")
    frame_bytes = side.channels * side.bits // 8
    fi, fo = int(fade_in * side.rate), int(fade_out * side.rate)
    dec = subprocess.Popen(
        [_flac(), "-d", "-s", "-c", *RAW, f"--skip={a}", f"--until={b}", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **binaries.NO_WINDOW,
    )
    enc = subprocess.Popen(
        [_flac(), "-8", "-s", "-f", *raw_args(side.rate, side.channels, side.bits), "-o", str(out), "-"],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **binaries.NO_WINDOW,
    )
    done, held = 0, b""
    keep = fo * frame_bytes  # the last bytes are held back until the end, for the fade out
    try:
        while data := dec.stdout.read(1 << 20):
            data = held + data
            n = max(0, (len(data) - keep) // frame_bytes * frame_bytes)
            out_now, held = data[:n], data[n:]
            if out_now:
                if done < fi:
                    x = unpack(out_now, side.channels, side.bits)
                    k = np.arange(done, done + len(x))
                    g = np.clip(k / max(fi, 1), 0, 1)[:, None]
                    out_now = pack(np.round(x * g).astype(np.int32), side.bits)
                enc.stdin.write(out_now)
                done += len(out_now) // frame_bytes
        if held:
            x = unpack(held[: len(held) // frame_bytes * frame_bytes], side.channels, side.bits)
            if fo and len(x):
                g = np.clip(np.arange(len(x), 0, -1) / fo, 0, 1)[:, None] if len(x) <= fo else 1
                x = np.round(x * g).astype(np.int32)
            if done < fi and len(x):
                g = np.clip(np.arange(done, done + len(x)) / max(fi, 1), 0, 1)[:, None]
                x = np.round(x * g).astype(np.int32)
            enc.stdin.write(pack(x, side.bits))
            done += len(x)
    finally:
        dec.stdout.close()
        enc.stdin.close()
        dec_err = dec.stderr.read().decode("utf-8", "replace").strip()
        enc_err = enc.stderr.read().decode("utf-8", "replace").strip()
        dec.stderr.close()
        enc.stderr.close()
        dec.wait()
        enc.wait()
    if dec.returncode != 0:
        raise RecordError(f"couldn't read {path.name}: {dec_err[-200:]}")
    if enc.returncode != 0 or not out.is_file():
        raise RecordError(f"couldn't save {out.name}: {enc_err[-200:]}")
    return done


VARIOUS = "Various Artists"


def is_collection(meta: AlbumMeta) -> bool:
    return (meta.releasetype or "").lower() == "compilation"


def destination(library: Path, meta: AlbumMeta) -> Path:
    """Where the tracks go: a new album folder, or a Various Artists collection's own folder (added to)."""
    return tagging.album_folder(library, meta) if is_collection(meta) else target_folder(library, meta)


def collection_tracks(folder: Path) -> list:
    """The FLAC files of a collection folder, with their track numbers: [(path, number)]."""
    from .. import tagfile

    out = []
    for p in sorted(folder.glob("*.flac")) if folder.is_dir() else []:
        try:
            n = int(tagfile.FlacFile(p).first("TRACKNUMBER", "0").split("/")[0])
        except (ValueError, OSError, Exception):
            n = 0
        out.append((p, n))
    return out


def collections(library: Path) -> list:
    """The Various Artists collections already in the library, the most recently added to first:
    [{"name", "tracks"}]."""
    base = Path(library) / VARIOUS
    found = [d for d in base.iterdir() if d.is_dir() and any(d.glob("*.flac"))] if base.is_dir() else []
    found.sort(key=lambda d: max(p.stat().st_mtime for p in d.glob("*.flac")), reverse=True)
    return [{"name": d.name, "tracks": len(list(d.glob("*.flac")))} for d in found]


def collection_next(folder: Path) -> int:
    """The number the next song added to a collection gets."""
    have = collection_tracks(folder)
    return max([n for _, n in have] + [len(have)]) + 1


def file_album(
    t: Transfer,
    library: Path,
    meta: AlbumMeta,
    cuts: list,
    *,
    media: str = "",
    release: dict | None = None,
    fades: bool = True,
    progress: Progress = noop,
    cancel: CancelCheck | None = None,
) -> dict:
    """Cut, encode and tag every track into the library; returns {"folder", "tracks": [file names], "problems"}."""
    library = Path(library).resolve()
    cuts = [c if isinstance(c, Cut) else Cut.from_dict(c) for c in cuts]
    by_source = {tm.source: tm for tm in meta.tracks}
    missing = [c.source for c in cuts if c.source not in by_source]
    if missing or not cuts:
        raise ValueError("every track needs its tags" if cuts else "there are no tracks to save")
    collection = is_collection(meta)
    if collection:
        meta.albumartist = VARIOUS
        if not meta.album.strip():
            raise ValueError("name the collection first")
        if any(not (by_source[c.source].artist or "").strip() for c in cuts):
            raise ValueError("type the song's artist first")
    if not meta.albumartist.strip() or not meta.album.strip():
        raise ValueError("type the artist and the title first")
    sides = {s.name: s for s in t.sides}
    for c in cuts:
        if c.side not in sides:
            raise ValueError(f"there is no side {c.side}")
    first = {c.side: min(x.start for x in cuts if x.side == c.side) for c in cuts}
    last = {c.side: max(x.end for x in cuts if x.side == c.side) for c in cuts}
    meta = AlbumMeta.from_dict({**meta.to_dict(), "tracks": [vars(by_source[c.source]) for c in cuts]})
    folder = destination(library, meta)
    if collection:  # the songs go on after what the collection holds
        first_number = collection_next(folder)
        for i, tm in enumerate(meta.tracks):
            tm.track, tm.disc = first_number + i, 1
    used = sorted({c.side for c in cuts}, key=lambda n: (len(n), n))
    sources = {n: (t.folder / sides[n].file, sides[n]) for n in used}
    created = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    staged = {}
    try:
        for i, c in enumerate(cuts, 1):
            check(cancel)
            progress({"stage": "file", "index": i, "total": len(cuts), "title": by_source[c.source].title})
            path, s = sources[c.side]
            out = folder / f".libmn-rec-{i:02d}.flac"
            cut(
                path,
                s,
                c.start,
                c.end,
                out,
                fade_in=FADE_IN if fades and c.start == first[c.side] else 0.0,
                fade_out=FADE_OUT if fades and c.end == last[c.side] else 0.0,
            )
            staged[c.source] = out
        progress({"stage": "file", "step": "tags", "index": len(cuts), "total": len(cuts)})
        applied = tagging.apply(folder, meta, staged, verify=tagging.flac_test)
        for f in applied.files:
            _extra_tags(
                f,
                {
                    "MEDIA": media,
                    "RELEASETYPE": (meta.releasetype or "").lower(),
                    "COMPILATION": "1" if collection else "",
                },
            )
        if collection:  # every song of the collection gets its new length
            have = collection_tracks(folder)
            for p, _ in have:
                _extra_tags(p, {"TRACKTOTAL": str(len(have))})
    except BaseException:
        for p in staged.values():
            p.unlink(missing_ok=True)
        if created:
            try:
                folder.rmdir()
                folder.parent.rmdir()  # the artist folder, when filing made it
            except OSError:
                pass
        raise
    rel = folder.relative_to(library).as_posix()
    t.filed = {
        "folder": rel,
        "media": media,
        "release": release or {},
        "fades": fades,
        "tracks": [
            {
                "file": f.name,
                "source": c.source,
                "title": by_source[c.source].title,
                "side": c.side,
                "start": c.start,
                "end": c.end,
            }
            for f, c in zip(applied.files, cuts)
        ],
    }
    t.save()
    if collection:  # one log per song recorded, beside the others
        logs = folder / "Transfers"
        logs.mkdir(exist_ok=True)
        for name in ("transfer.json", "transfer.log"):
            shutil.copyfile(t.folder / name, logs / f"{t.id}.{name.split('.')[1]}")
    else:
        for name in ("transfer.json", "transfer.log"):
            shutil.copyfile(t.folder / name, folder / name)
    progress({"stage": "filed", "folder": rel})
    return {"folder": rel, "tracks": [f.name for f in applied.files], "problems": applied.problems}
