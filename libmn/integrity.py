"""The damage check: every FLAC in the library against the checksum in its own header.

A FLAC file carries an MD5 of its decoded audio in its STREAMINFO block, written when it was encoded. Decoding the
file again and comparing says whether it still holds exactly that audio: a flipped bit on an old drive, a cut-off
copy or a bad sector shows up here, where a player would just skip or click. Nothing is changed; damaged files are
listed, so they can be copied again from a backup or bought again.

Each file is one of:
  ok            decodes to the audio its checksum describes
  damaged       doesn't decode, or decodes to different audio
  no_checksum   its encoder left the checksum empty, so there's nothing to compare with (said, not a fault)
  unchecked     neither flac nor ffmpeg could test it here

Every check decodes every file, so it never trusts an earlier result: damage doesn't change a file's size or date.
The last report is kept on the computer (by the drive's volume ID, like the health check), never on the drive.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from collections.abc import Callable

from . import binaries, paths, volumes
from .events import CancelCheck
from .library_index import album_folders

OK, DAMAGED, NO_CHECKSUM, UNCHECKED = "ok", "damaged", "no_checksum", "unchecked"
MISNAMED = "misnamed"  # another format under a .flac name (an MP3 named .flac): not damaged, just misnamed
MOVED = "moved"  # gone from where it was listed (renamed or moved during the check): not tested, not damage


def stored_md5(path: Path) -> str | None:
    """The MD5 in the file's STREAMINFO as hex, "" when the encoder left it empty, None when it isn't a FLAC."""
    from .tagfile import FlacFile, TagError

    try:
        si = FlacFile(path).streaminfo
    except (TagError, OSError, ValueError):
        return None
    return si.md5 if si.md5_set else ""


def _ffmpeg_md5(path: Path, bits: int) -> str | None:
    """MD5 of the decoded samples as FLAC computes it (signed little-endian, interleaved, whole bytes per sample).
    Decoded through any error, not stopped by it (-xerror): the checksum covers every sample, so a match proves the
    audio whole whatever else is in the file, and a frame that's damaged or missing can't match. An ID3v1 tag after the
    last frame stops flac (and ffmpeg with -xerror) once every sample is decoded, so a whole album could read "cut short"
    with all its audio there."""
    fmt = {16: "s16le", 24: "s24le"}.get(bits)
    exe = binaries.ffmpeg()
    if not fmt or not exe:
        return None
    proc = subprocess.Popen(
        [exe, "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", fmt, "-acodec", f"pcm_{fmt}", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **binaries.NO_WINDOW,
    )
    h = hashlib.md5()
    assert proc.stdout is not None
    with proc.stdout:
        while chunk := proc.stdout.read(1 << 20):
            h.update(chunk)
    return h.hexdigest() if proc.wait() == 0 else "decode failed"


def reason(text: str, rate: int | None = None) -> str:
    """Why a file is damaged, tersely, with where: flac's
    own messages ("*** Got error code 2:FLAC__STREAM_DECODER_ERROR_STATUS_FRAME_CRC_MISMATCH after processing 761856
    samples") become "corrupt audio at 0:17"; a reason already said this way (or an older report's raw words) passes
    through without the file's name in front."""
    import re

    said = text.strip()
    if re.fullmatch(r"(corrupt audio|file cut short)( at \d+:\d\d)?( \([^)]*\))?", said):
        return said  # said once, it stays (not FFmpeg's "corrupt" below)
    at = ""
    m = re.search(r"after processing (\d+) samples", text)
    if m and rate:
        sec = int(m.group(1)) // rate
        at = f" at {sec // 60}:{sec % 60:02d}"
    if "END_OF_STREAM" in text or "unexpected end" in text.lower():
        return "file cut short" + at
    if re.search(r"CRC_MISMATCH|LOST_SYNC|BAD_HEADER|UNPARSEABLE_STREAM", text):
        return "corrupt audio" + at
    if "MD5" in text:
        return "audio doesn't match its checksum"
    # FFmpeg's decoder (an MP3's or AAC's bad frames): "[aist#0:0/mp3 @ 0000…] Error submitting packet to decoder:
    # Invalid data found when processing input" is corrupt audio, never shown as it is
    if re.search(
        r"invalid data|error submitting packet|error while decoding|header missing|corrupt|overread",
        text,
        re.IGNORECASE,
    ):
        return "corrupt audio" + at
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = re.sub(r"\[[^\]]*@ ?[0-9a-fA-Fx]+\]\s*", "", re.sub(r"^.*?\.flac: ", "", line)).strip()
    return line or "doesn't decode"


def clock(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def measure(path: Path) -> dict:
    """Where a damaged file is damaged and how much of it is lost, for Health check's details: {"at": [seconds], "affected": seconds, "lost": seconds,
    "length": seconds}. "at" is where each damaged stretch starts (flac decoding through its errors, -F; stretches under
    a second apart are one, at most 8); "lost" the audio missing when decoded (the samples the file should hold less
    those FFmpeg decodes: a player skips frames it can't find); "affected" the audio in damaged frames, missing or
    played garbled (each frame flac reports damaged, at most a block long, or "lost" if more). A file whose audio
    decodes cleanly yet differs from its checksum has no "at" and nothing affected: its damage can't be placed. {} when
    the file can't be read at all."""
    import re
    from .tagfile import FlacFile

    try:
        si = FlacFile(path).streaminfo
    except Exception:
        return {}
    rate, total, ch = si.sample_rate, si.total_samples, si.channels
    if not rate:
        return {}
    out: dict = {"length": round(total / rate, 2) if total else None}
    spots: list = []
    flac = binaries.flac()
    if flac:
        proc = subprocess.run([flac, "-t", "-F", "-s", str(path)], capture_output=True, **binaries.NO_WINDOW)
        spots = sorted(
            {int(n) for n in re.findall(r"after processing (\d+) samples", proc.stderr.decode("utf-8", "replace"))}
        )
        starts: list = []
        for n in spots:
            if not starts or n - starts[-1][1] > rate:
                starts.append([n, n])
            else:
                starts[-1][1] = n
        out["at"] = [round(a / rate, 2) for a, _ in starts[:8]]
        if len(starts) > 8:
            out["more"] = len(starts) - 8
    exe = binaries.ffmpeg()
    if exe and total:
        proc = subprocess.Popen(
            [exe, "-v", "quiet", "-i", str(path), "-map", "0:a:0", "-f", "s32le", "-acodec", "pcm_s32le", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **binaries.NO_WINDOW,
        )
        got = 0
        assert proc.stdout is not None
        with proc.stdout:
            while chunk := proc.stdout.read(1 << 20):
                got += len(chunk)
        proc.wait()
        out["lost"] = round(max(0, total - got // (4 * max(1, ch))) / rate, 2)
    if "at" in out:
        out["affected"] = round(max(len(spots) * (si.max_blocksize or 4096) / rate, out.get("lost") or 0), 2)
    return out


def _ffmpeg_samples(path: Path, channels: int) -> int | None:
    """How many samples (per channel) ffmpeg decodes from the file. Decoded through errors: a frame that fails its
    CRC is dropped, and a file cut off ends early, so either decodes to fewer samples than its STREAMINFO says."""
    exe = binaries.ffmpeg()
    if not exe or channels < 1:
        return None
    proc = subprocess.Popen(
        [exe, "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "s32le", "-acodec", "pcm_s32le", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **binaries.NO_WINDOW,
    )
    n = 0
    assert proc.stdout is not None
    with proc.stdout:
        while chunk := proc.stdout.read(1 << 20):
            n += len(chunk)
    proc.wait()
    return n // (4 * channels)


def test_unsigned(path: Path) -> tuple:
    """(status, detail) for a FLAC whose encoder left the checksum empty. There's no checksum to compare with, but
    every frame carries its own CRC and STREAMINFO its length: a file that decodes to fewer samples than it says it
    holds is damaged (corrupt frames dropped, or cut short), one that decodes whole is NO_CHECKSUM, as before.
    """
    from .tagfile import FlacFile

    try:
        si = FlacFile(path).streaminfo
    except Exception:
        return DAMAGED, "not a readable FLAC file"
    total = si.total_samples
    got = _ffmpeg_samples(path, si.channels) if total else None
    if got is None or got >= total:
        return NO_CHECKSUM, "no checksum in the file"
    msg = ""
    flac = binaries.flac()
    if flac:
        proc = subprocess.run([flac, "-t", "-s", str(path)], capture_output=True, **binaries.NO_WINDOW)
        msg = proc.stderr.decode("utf-8", "replace")
    said = reason(msg, si.sample_rate) if "ERROR" in msg or "error code" in msg else ""
    missing = (total - got) / si.sample_rate if si.sample_rate else 0
    if said.startswith(("corrupt audio", "file cut short")):
        return DAMAGED, said
    return DAMAGED, "corrupt audio" if missing < 1 else f"file cut short ({clock(missing)} missing)"


def _id3_first(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(3) == b"ID3"
    except OSError:
        return False


def test_file(path: Path) -> tuple:
    """(status, detail) for one FLAC file."""
    md5 = stored_md5(path)
    if md5 is None:
        from .tagging import sniff

        try:
            with open(path, "rb") as fh:
                real = sniff(fh.read(16))
        except OSError:
            real = ""
        if real and real != "FLAC":  # a tester, 2026-11-30: an MP3 named .flac was called damaged
            return MISNAMED, f"a{'n' if real[0] in 'AMO' else ''} {real} named .flac"
        return DAMAGED, "not a readable FLAC file"
    if not md5:
        return test_unsigned(path)
    flac = binaries.flac()
    if flac:
        # -w makes flac's warnings errors (a damaged frame is only a warning), but flac also warns about an ID3 tag in
        # front of the FLAC, which is non-standard yet leaves the audio intact: without -w for those (a wrong
        # checksum or a frame that doesn't decode is still an error)
        strict = ["-w"] if not _id3_first(path) else []
        msg = ""
        # A failure is confirmed before the file is called damaged: flac once more, as a read that went wrong on a busy
        # or ageing USB drive passes the next time; then ffmpeg's decode against the file's own checksum, as a file
        # whose audio decodes to exactly what its checksum says is intact, whatever flac objected to.
        for _attempt in range(2):
            proc = subprocess.run([flac, "-t", "-s", *strict, str(path)], capture_output=True, **binaries.NO_WINDOW)
            if proc.returncode == 0:
                return OK, ""
            msg = proc.stderr.decode("utf-8", "replace")
        from .tagfile import FlacFile

        rate = None
        try:
            si = FlacFile(path).streaminfo
            rate = si.sample_rate
            if _ffmpeg_md5(path, si.bits_per_sample) == md5:
                return OK, ""
        except Exception:  # no second opinion to be had (no ffmpeg, an unreadable header): flac's word stands
            pass
        return DAMAGED, reason(msg, rate) if msg.strip() else "audio doesn't match its checksum"
    from .tagfile import FlacFile

    got = _ffmpeg_md5(path, FlacFile(path).streaminfo.bits_per_sample)
    if got is None:
        return UNCHECKED, "flac or ffmpeg is needed to check it"
    if got == md5:
        return OK, ""
    return DAMAGED, "doesn't decode" if got == "decode failed" else "audio doesn't match its checksum"


def scan(
    root: Path,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
    workers: int = 0,
    previous: dict | None = None,
    test: Callable[[Path], tuple] | None = None,
) -> dict:
    """Test every FLAC under `root`. Returns the report: {"root", "checked_at", "files", "checked", "ok", "damaged":
    [{"folder", "file", "detail"}], "no_checksum": [{"folder", "files"}], "unchecked", "misnamed": [{"folder", "file",
    "detail"}] (another format under a .flac name, "an MP3 named .flac"), "stopped"}. Cancelled, it stops after the
    files being tested and returns what it found so far, with "stopped" true and "checked" under "files". With `previous` (the last check), a stopped check also keeps
    what that one found for the files it didn't reach this time and that are still there, so stopping a second check
    never hides damage found before (`kept_from_before` says how many). `test` tests one file in place of test_file
    (from_findings: what Scan audio's album pass already tested); a third item in its answer is the report entry to keep
    as it is (the last check's, carried over: no measure)."""
    root = Path(root)
    say = progress or (lambda _e: None)
    todo = [
        (folder, f)
        for folder, files in album_folders(root, cancel=cancel)
        for f in files
        if f.suffix.lower() == ".flac"
    ]
    report = {
        "root": str(root),
        "checked_at": 0.0,
        "files": len(todo),
        "checked": 0,
        "ok": 0,
        "damaged": [],
        "no_checksum": [],
        "unchecked": 0,
        "misnamed": [],
        "stopped": False,
    }
    no_sum: dict = {}
    workers = workers or max(1, min(8, (os.cpu_count() or 2) - 1))

    reached: set = set()

    def one(item):
        if cancel is not None and cancel():
            return item, None  # not tested: the check was stopped
        if not item[1].is_file():  # renamed or moved since the list was made: not damage
            return item, (MOVED, "")
        return item, (test or test_file)(item[1])

    with ThreadPoolExecutor(workers) as pool:
        for i, ((folder, f), result) in enumerate(pool.map(one, todo), 1):
            if result is None:
                report["stopped"] = True
                continue
            status, detail = result[:2]
            kept = result[2] if len(result) > 2 else None  # the last check's entry, carried over as it was
            report["checked"] += 1
            rel = folder.relative_to(root).as_posix()
            reached.add((rel, f.relative_to(folder).as_posix()))
            if status == OK:
                report["ok"] += 1
            elif status == DAMAGED:
                report["damaged"].append(kept or damaged_entry(rel, f.relative_to(folder).as_posix(), detail, f))
            elif status == MISNAMED:
                report["misnamed"].append(
                    kept or {"folder": rel, "file": f.relative_to(folder).as_posix(), "detail": detail}
                )
            elif status == NO_CHECKSUM:
                no_sum[rel] = no_sum.get(rel, 0) + 1
            elif status == MOVED:
                report["checked"] -= 1
                report["moved"] = report.get("moved", 0) + 1
            else:
                report["unchecked"] += 1
            if i == len(todo) or i % 10 == 0:
                say({"stage": "integrity", "index": i, "total": len(todo), "folder": rel})
    report["no_checksum"] = [{"folder": k, "files": v} for k, v in sorted(no_sum.items())]
    report["checked_at"] = time.time()
    if report["stopped"] and previous:
        kept = 0
        for key in ("damaged", "misnamed"):
            for x in previous.get(key) or []:
                where = (x.get("folder", ""), x.get("file", ""))
                if where not in reached and (root / where[0] / where[1]).is_file():
                    report[key].append(x)
                    kept += 1
        report["kept_from_before"] = kept
    return report


def from_findings(
    root: Path,
    known: dict,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
    workers: int = 0,
    previous: dict | None = None,
) -> dict:
    """scan()'s report, from what Scan audio's album pass already tested: `known` maps a FLAC's resolved path to
    test_file()'s answer for it (tested this scan), or to carried()'s (an album a rescan skipped as unchanged). Those
    files aren't decoded again; every other FLAC under `root` is tested as scan() tests it (one the album pass didn't
    reach: loose files, folders to sort)."""

    def tested(path: Path) -> tuple:
        try:
            said = known.get(str(path.resolve()))
        except OSError:
            said = None
        return said if said is not None else test_file(path)

    return scan(root, progress=progress, cancel=cancel, workers=workers, previous=previous, test=tested)


def carried(root: Path, previous: dict | None, files: list, since: float) -> dict:
    """What the last check found for `files` (FLACs of an album a rescan skips as unchanged since `since`), as
    from_findings' `known`: {resolved path: (status, detail[, its entry])}. Only from a check that finished on this
    folder after `since` with every file tested (not stopped, nothing unchecked), so it heard these very files; a file
    in a folder it counted without a checksum is left out (the report counts those by folder, not by file), and so is
    every file when the check can't vouch for them: those are tested again."""
    if (
        not previous
        or previous.get("stopped")
        or previous.get("unchecked")
        or (previous.get("checked_at") or 0) < since
        or Path(previous.get("root") or "") != Path(root)
    ):
        return {}
    root = Path(root)
    listed = {}
    for status, key in ((DAMAGED, "damaged"), (MISNAMED, "misnamed")):
        for x in previous.get(key) or []:
            listed[str((root / x.get("folder", "") / x.get("file", "")).resolve())] = (status, x.get("detail", ""), x)
    unsigned = {(root / x.get("folder", "")).resolve() for x in previous.get("no_checksum") or []}
    out = {}
    for p in files:
        if p.suffix.lower() != ".flac":
            continue
        try:
            path = Path(p).resolve()
        except OSError:
            continue
        if any(d in unsigned for d in path.parents):
            continue
        out[str(path)] = listed.get(str(path), (OK, ""))
    return out


def damaged_entry(folder: str, file: str, detail: str, path: Path) -> dict:
    """A damaged file as the report keeps it: where it is, why, when it was tested, and measure()'s where and how
    much."""
    entry = {"folder": folder, "file": file, "detail": detail, "tested_at": time.time()}
    try:
        entry.update(measure(path))
    except Exception:  # the measure is extra: the file is damaged whatever it says
        pass
    return entry


def recheck(
    root: Path, report: dict, *, progress: Callable[[dict], None] | None = None, cancel: CancelCheck | None = None
) -> dict:
    """Test the report's damaged and misnamed files again, and only those (Health check's "Check these files again"):
    one that now passes leaves the list (an earlier read can have gone wrong on a busy or ageing drive, or the file was
    replaced since), one gone from the drive too, and one still damaged is measured again. Returns the report, with
    "rechecked_at" and "passed" (how many left the list)."""
    root = Path(root)
    say = progress or (lambda _e: None)
    items = [("damaged", x) for x in report.get("damaged") or []] + [
        ("misnamed", x) for x in report.get("misnamed") or []
    ]
    kept: dict = {"damaged": [], "misnamed": []}
    passed = 0
    for i, (key, x) in enumerate(items, 1):
        path = root / x.get("folder", "") / x.get("file", "")
        if cancel is not None and cancel():
            kept[key].append(x)  # not reached: kept as it was
            continue
        say({"stage": "integrity", "index": i, "total": len(items), "folder": x.get("folder", "")})
        if not path.is_file():
            passed += 1
            continue
        status, detail = test_file(path)
        if status == DAMAGED:
            kept["damaged"].append(damaged_entry(x.get("folder", ""), x.get("file", ""), detail, path))
        elif status == MISNAMED:
            kept["misnamed"].append({**x, "detail": detail, "tested_at": time.time()})
        else:
            passed += 1
            if status == OK:
                report["ok"] = report.get("ok", 0) + 1
    return {**report, **kept, "rechecked_at": time.time(), "passed": passed}


def cache_path(root: Path) -> Path:
    return paths.data_dir() / "integrity" / f"{volumes.cache_key(root)}.json"


def save(report: dict, root: Path) -> None:
    path = cache_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load(root: Path) -> dict | None:
    try:
        return json.loads(cache_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
