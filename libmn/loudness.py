"""Even loudness (Health check › Clean up): ReplayGain 2.0 for every album, measured once here and written as tags.

Each song is measured with ffmpeg's EBU R128 meter (its integrated loudness and true peak; ffmpeg is bundled
already). The album's loudness is the songs' loudness averaged by their energy and length, which is within a few
hundredths of a dB of measuring the album as one piece (the gating differs a little at the quietest moments). Gains are
to ReplayGain 2.0's reference, -18 LUFS, written as players read them:

  REPLAYGAIN_TRACK_GAIN  "-6.52 dB"        REPLAYGAIN_ALBUM_GAIN  "-7.10 dB"
  REPLAYGAIN_TRACK_PEAK  "0.988553"        REPLAYGAIN_ALBUM_PEAK  "0.998012"     (true peak, linear)

FLAC, Ogg and Opus as Vorbis comments, MP3 as TXXX frames, M4A as iTunes freeform items (rawtags.py). Opus files get
R128_TRACK_GAIN and R128_ALBUM_GAIN as well (Opus's own: Q7.8 relative to -23 LUFS). The audio is never changed: a
player that reads the tags (flacmn deck's MPD, foobar2000, most phones' players) turns each album to the same level.
"""

from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path
from collections.abc import Callable

from . import binaries, rawtags
from .events import CancelCheck, check

REFERENCE = -18.0  # LUFS, ReplayGain 2.0
OPUS_REFERENCE = -23.0  # LUFS, R128_*_GAIN in Opus files
KEYS = ("REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_TRACK_PEAK", "REPLAYGAIN_ALBUM_GAIN", "REPLAYGAIN_ALBUM_PEAK")
SILENT = -70.0  # the meter's floor: a song of silence measures here
INTEGRATED = re.compile(r"I:\s+(-?[\d.]+|-inf)\s+LUFS")
PEAK = re.compile(r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS")


class LoudnessError(RuntimeError):
    pass


def measure(path: Path, cancel: CancelCheck | None = None) -> dict:
    """{"lufs", "peak" (true peak, linear), "seconds"} of one song."""
    ffmpeg = binaries.ffmpeg()
    if not ffmpeg:
        raise LoudnessError("ffmpeg is needed to measure loudness")
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-af",
        "ebur128=peak=true:framelog=quiet",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **binaries.NO_WINDOW)
    except OSError as exc:
        raise LoudnessError(f"ffmpeg couldn't be started ({exc})") from exc
    try:
        _out, err = proc.communicate(timeout=1800)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise LoudnessError(f"{path.name} took too long to measure") from None
    check(cancel)
    text = err.decode("utf-8", "replace")
    summary = text[text.rfind("Summary:") :] if "Summary:" in text else ""
    m, p = INTEGRATED.search(summary), PEAK.search(summary)
    if proc.returncode != 0 or not m:
        raise LoudnessError(f"{path.name} couldn't be measured")
    lufs = SILENT if m.group(1) == "-inf" else max(SILENT, float(m.group(1)))
    peak_db = -math.inf if not p or p.group(1) == "-inf" else float(p.group(1))
    seconds = 0.0
    d = re.search(r"Duration:\s+(\d+):(\d+):([\d.]+)", text)
    if d:
        seconds = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))
    return {"lufs": lufs, "peak": 0.0 if peak_db == -math.inf else 10 ** (peak_db / 20), "seconds": seconds}


def album_lufs(songs: list) -> float:
    """The album's loudness from its songs': their energy averaged by length (equal weights when no length is
    known)."""
    weights = [max(s.get("seconds") or 0, 0) for s in songs]
    if not any(weights):
        weights = [1.0] * len(songs)
    total = sum(weights)
    energy = sum(w * 10 ** (s["lufs"] / 10) for w, s in zip(weights, songs)) / total
    return max(SILENT, 10 * math.log10(energy)) if energy > 0 else SILENT


def gain_text(db: float) -> str:
    return f"{db:.2f} dB"


def tags_for(song: dict, album: dict, opus: bool = False) -> dict:
    """The tags to write for one song, from its own measure and its album's."""
    out = {
        "REPLAYGAIN_TRACK_GAIN": gain_text(REFERENCE - song["lufs"]),
        "REPLAYGAIN_TRACK_PEAK": f"{song['peak']:.6f}",
        "REPLAYGAIN_ALBUM_GAIN": gain_text(REFERENCE - album["lufs"]),
        "REPLAYGAIN_ALBUM_PEAK": f"{album['peak']:.6f}",
    }
    if opus:
        q78 = lambda lufs: str(max(-32768, min(32767, round((OPUS_REFERENCE - lufs) * 256))))
        out["R128_TRACK_GAIN"] = q78(song["lufs"])
        out["R128_ALBUM_GAIN"] = q78(album["lufs"])
    return out


def has_gain(files: list) -> bool:
    """Every song of the album carries an album gain already."""
    songs = [p for p in files if Path(p).suffix.lower() in rawtags.TAGGED]
    return bool(songs) and all(rawtags.first(rawtags.read(p), "REPLAYGAIN_ALBUM_GAIN") for p in songs)


def measure_album(
    files: list, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None
) -> dict:
    """{"songs": {path: {"lufs", "peak", "seconds"}}, "lufs", "peak", "gain"} for the songs flacmn can tag."""
    songs = {}
    tagged = [Path(p) for p in files if Path(p).suffix.lower() in rawtags.TAGGED]
    for i, p in enumerate(tagged, 1):
        check(cancel)
        if progress is not None:
            progress({"stage": "loudness", "step": "song", "index": i, "total": len(tagged), "file": p.name})
        songs[str(p)] = measure(p, cancel)
    if not songs:
        raise LoudnessError("no songs here that can be tagged")
    lufs = album_lufs(list(songs.values()))
    peak = max(s["peak"] for s in songs.values())
    return {"songs": songs, "lufs": round(lufs, 2), "peak": peak, "gain": round(REFERENCE - lufs, 2)}


def write_album(measured: dict) -> int:
    """Write each song's ReplayGain tags. Returns how many songs were written."""
    album = {"lufs": measured["lufs"], "peak": measured["peak"]}
    n = 0
    for path, song in measured["songs"].items():
        rawtags.write(path, tags_for(song, album, opus=path.lower().endswith(".opus")))
        n += 1
    return n


def album(files: list, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None) -> dict:
    """Measure an album and write its tags. {"lufs", "gain", "peak", "songs": how many written}."""
    m = measure_album(files, progress=progress, cancel=cancel)
    return {"lufs": m["lufs"], "gain": m["gain"], "peak": round(m["peak"], 6), "songs": write_album(m)}
