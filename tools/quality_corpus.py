"""A test set with known answers for Check quality, and its score.

    .venv/Scripts/python tools/quality_corpus.py build [--library D:/ALBUMS] [--out DIR] [--seconds 60]
    .venv/Scripts/python tools/quality_corpus.py score [--out DIR] [--report docs/audit/quality-check-accuracy.md]

`build` takes a 60-second clip from the middle of each source song (CD rips by default, two with rip logs) and makes
every kind of copy from it, each with the answer Check quality should give:

  lossless      the clip itself; 44.1 -> 48 kHz (SoX and ffmpeg's own resampler); a dark master (gentle lowpass);
                a mastering brickwall at 19.6 kHz (the hard case: a cliff with no encoder behind it)
  lossy_source  MP3 CBR 128/192/256/320, MP3 V0 and V2, AAC 256 (ffmpeg's and Windows' Media Foundation), Vorbis
                q6 and q9, Opus 160, each decoded back to FLAC; MP3 320 and AAC 256 decoded then resampled to 24/48
                (a stream recorded from the computer's sound, as Qendresa's Londra)
  upsampled     CD upscaled to 24/96 and 24/192
  padded        CD as "24-bit" with the low 8 bits zero

`score` runs the app's own check on every copy (gui/audio.analyze, decide.track_verdict, audio.bits_used: exactly
what Check quality does for a song) and writes a table of right and wrong calls by kind, with every miss's
measurements, so a change to the rules can be judged by it. The audio is a private collection: the set stays in the
cache (`.cache/quality-corpus`, git-ignored), never in the repo; only the report (numbers and song names) is kept.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from libmn import binaries, decide, paths  # noqa: E402
from libmn.gui import audio  # noqa: E402

# Sources: CD rips, 16-bit 44.1 kHz, across eras and genres. (album folder, which songs: indexes into its FLACs)
SOURCES = [
    ("OutKast/Aquemini", (1, 8)),  # rip.log
    ("YHWH Nailgun/45 Pounds (2025)", (0, 5)),  # rip.log
    ("Michael Jackson/Thriller (1982)", (1, 4)),
    ("Gil Scott-Heron/Bridges", (0, 5)),
    ("Deftones/White Pony (9362-47667-2)", (0, 6)),
    ("Daft Punk/Discovery", (0, 9)),
    ("Boards of Canada/Music Has The Right to Children", (2, 12)),
    ("Evinha/Eva", (0, 6)),
    ("Erykah Badu/Mama's Gun (2000)", (1, 8)),
    ("Duster/Stratosphere", (0, 4)),
]

BRIGHT_HZ = 19_500  # an original reaching this far has something above an MP3's lowpass for it to cut
S24_48 = ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
SOXR = "aresample={rate}:resampler=soxr:precision=28"

# kind -> (expected verdict, steps). A step is ("enc", ext, ffmpeg args) for an intermediate lossy file, or
# ("flac", ffmpeg args) for the final FLAC made from the clip or the intermediate.
VARIANTS = {
    "original": ("lossless", [("flac", [])]),
    "resample_48_soxr": ("lossless", [("flac", ["-af", SOXR.format(rate=48000), *S24_48])]),
    "resample_48_swr": ("lossless", [("flac", ["-ar", "48000", *S24_48])]),
    "dark_master": ("lossless", [("flac", ["-af", "lowpass=f=9000:poles=2"])]),
    "brickwall_19k6": (
        "lossless",
        [
            (
                "flac",
                [
                    "-af",
                    "firequalizer=gain_entry='entry(0,0);entry(19300,0);"
                    "entry(19600,-120);entry(22050,-120)':delay=0.05",
                ],
            )
        ],
    ),
    # Real sources that look like fakes: a checker must not call these lossy. A steep anti-alias filter at 20.5 kHz, as
    # early CD-era converters had (and an MP3 320's place)
    "brickwall_20k5": (
        "lossless",
        [
            (
                "flac",
                [
                    "-af",
                    "firequalizer=gain_entry='entry(0,0);entry(20300,0);"
                    "entry(20600,-120);entry(22050,-120)':delay=0.05",
                ],
            )
        ],
    ),
    # FM radio: audio cut at 15 kHz to protect the 19 kHz stereo pilot, with the pilot's residue at -50 dB
    "fm_broadcast": (
        "lossless",
        [
            (
                "flac",
                [
                    "-af",
                    "firequalizer=gain_entry='entry(0,0);entry(14800,0);"
                    "entry(15300,-90);entry(22050,-90)':delay=0.05,"
                    "aeval='val(ch)+0.003*sin(2*PI*19000*t)':c=same",
                ],
            )
        ],
    ),
    # cassette: hiss under a gentle treble roll-off (no cliff)
    "tape": (
        "lossless",
        [
            (
                "flac",
                ["-af", "aeval='val(ch)+0.004*(random(0)-0.5)':c=same,lowpass=f=11000:poles=2,lowpass=f=14000:poles=2"],
            )
        ],
    ),
    # an old master filtered at 16 kHz with an analogue slope (2 kHz to -40 dB), where MP3 128 also cuts
    "old_master_16k": (
        "lossless",
        [
            (
                "flac",
                [
                    "-af",
                    "firequalizer=gain_entry='entry(0,0);entry(15000,0);"
                    "entry(17000,-40);entry(19000,-80);entry(22050,-90)'",
                ],
            )
        ],
    ),
    # 44.1 -> 48 kHz with SoX's default quality (passband to ~20 kHz), as a computer's sound output or a capture
    "resample_48_soxr_default": ("lossless", [("flac", ["-af", "aresample=48000:resampler=soxr", *S24_48])]),
    "mp3_128": ("lossy_source", [("enc", "mp3", ["-c:a", "libmp3lame", "-b:a", "128k"]), ("flac", [])]),
    "mp3_192": ("lossy_source", [("enc", "mp3", ["-c:a", "libmp3lame", "-b:a", "192k"]), ("flac", [])]),
    "mp3_256": ("lossy_source", [("enc", "mp3", ["-c:a", "libmp3lame", "-b:a", "256k"]), ("flac", [])]),
    "mp3_320": ("lossy_source", [("enc", "mp3", ["-c:a", "libmp3lame", "-b:a", "320k"]), ("flac", [])]),
    "mp3_v0": ("lossy_source", [("enc", "mp3", ["-c:a", "libmp3lame", "-q:a", "0"]), ("flac", [])]),
    "mp3_v2": ("lossy_source", [("enc", "mp3", ["-c:a", "libmp3lame", "-q:a", "2"]), ("flac", [])]),
    "aac_256": ("lossy_source", [("enc", "m4a", ["-c:a", "aac", "-b:a", "256k"]), ("flac", [])]),
    "aac_mf_256": ("lossy_source", [("enc", "m4a", ["-c:a", "aac_mf", "-b:a", "256k"]), ("flac", [])]),
    "vorbis_q6": ("lossy_source", [("enc", "ogg", ["-c:a", "libvorbis", "-q:a", "6"]), ("flac", [])]),
    "vorbis_q3": ("lossy_source", [("enc", "ogg", ["-c:a", "libvorbis", "-q:a", "3"]), ("flac", [])]),
    "aac_128": ("lossy_source", [("enc", "m4a", ["-c:a", "aac", "-b:a", "128k"]), ("flac", [])]),
    "opus_96": ("lossy_source", [("enc", "opus", ["-c:a", "libopus", "-b:a", "96k"]), ("flac", [])]),
    "vorbis_q9": ("lossy_source", [("enc", "ogg", ["-c:a", "libvorbis", "-q:a", "9"]), ("flac", [])]),
    "opus_160": ("lossy_source", [("enc", "opus", ["-c:a", "libopus", "-b:a", "160k"]), ("flac", [])]),
    "mp3_320_to_48": (
        "lossy_source",
        [("enc", "mp3", ["-c:a", "libmp3lame", "-b:a", "320k"]), ("flac", ["-af", SOXR.format(rate=48000), *S24_48])],
    ),
    "aac_256_to_48": (
        "lossy_source",
        [("enc", "m4a", ["-c:a", "aac", "-b:a", "256k"]), ("flac", ["-af", SOXR.format(rate=48000), *S24_48])],
    ),
    "upsampled_96": ("upsampled", [("flac", ["-af", SOXR.format(rate=96000), *S24_48])]),
    "upsampled_192": ("upsampled", [("flac", ["-af", SOXR.format(rate=192000), *S24_48])]),
    "padded_24": ("padded", [("flac", S24_48)]),
}


def tools() -> dict:
    """The ffmpeg for each job: one with SoX's resampler for the resampling, the app's own for the rest (its Media
    Foundation AAC is Windows' encoder)."""
    own = binaries.ffmpeg()

    def has(exe, what, flag):
        try:
            return (
                what in subprocess.run([exe, "-hide_banner", flag], capture_output=True, text=True, timeout=30).stdout
            )
        except Exception:
            return False

    candidates = [p for p in (own, shutil.which("ffmpeg")) if p]
    soxr = next((p for p in candidates if has(p, "soxr", "-h") or has(p, "--enable-libsoxr", "-version")), None)
    if not own:
        sys.exit("ffmpeg not found")
    return {"own": own, "soxr": soxr}


def run(cmd: list) -> None:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd[:6]))}…: {p.stderr.strip()[-300:]}")


def build(library: Path, out: Path, seconds: float) -> None:
    exe = tools()
    out.mkdir(parents=True, exist_ok=True)
    jobs, manifest = [], []
    for folder, picks in SOURCES:
        album = library / folder
        flacs = sorted(album.rglob("*.flac"))
        if not flacs:
            print(f"skip (not found): {folder}")
            continue
        for i in picks:
            if i >= len(flacs):
                continue
            src = flacs[i]
            slug = f"{album.name[:24]}-{i + 1:02d}".replace(" ", "_")
            jobs.append((src, out / slug, folder))
    print(f"{len(jobs)} source songs × {len(VARIANTS)} kinds into {out}")

    def one(job):
        src, d, folder = job
        d.mkdir(parents=True, exist_ok=True)
        clip = d / "clip.wav"
        if not clip.exists():
            length = audio.duration_of(src)
            start = max(0.0, length / 2 - seconds / 2)
            run(
                [
                    exe["own"],
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    "-ss",
                    f"{start:.2f}",
                    "-t",
                    f"{seconds}",
                    "-i",
                    str(src),
                    "-map",
                    "0:a:0",
                    "-c:a",
                    "pcm_s16le",
                    str(clip),
                ]
            )
        made = []
        for kind, (expect, steps) in VARIANTS.items():
            final = d / f"{kind}.flac"
            if final.exists():
                made.append({"song": f"{folder} · {src.stem}", "kind": kind, "expect": expect, "path": str(final)})
                continue
            cur = clip
            try:
                for step in steps:
                    args = step[-1]
                    needs_soxr = any("soxr" in a for a in args)
                    ff = exe["soxr"] if needs_soxr else exe["own"]
                    if needs_soxr and not ff:
                        raise RuntimeError("no ffmpeg with SoX's resampler")
                    if step[0] == "enc":
                        nxt = d / f"{kind}.{step[1]}"
                        run([ff, "-nostdin", "-v", "error", "-y", "-i", str(cur), "-vn", *args, str(nxt)])
                    else:
                        nxt = final
                        extra = [] if "-sample_fmt" in args else ["-sample_fmt", "s16"]
                        run(
                            [
                                ff,
                                "-nostdin",
                                "-v",
                                "error",
                                "-y",
                                "-i",
                                str(cur),
                                "-vn",
                                *args,
                                *extra,
                                "-c:a",
                                "flac",
                                "-compression_level",
                                "5",
                                str(nxt),
                            ]
                        )
                    if cur != clip:
                        cur.unlink(missing_ok=True)
                    cur = nxt
                made.append({"song": f"{folder} · {src.stem}", "kind": kind, "expect": expect, "path": str(final)})
            except RuntimeError as e:
                print(f"  {d.name} {kind}: not made ({e})")
        clip.unlink(missing_ok=True)
        print(f"  {d.name}: {len(made)} files")
        return made

    with ThreadPoolExecutor(max_workers=4) as pool:
        for made in pool.map(one, jobs):
            manifest += made
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(manifest)} files; manifest.json written")


def call_of(path: Path) -> dict:
    """What Check quality says of one song: its call (decide.track_verdict), "padded" when a 24-bit file only uses
    16 (the album rule, decide.album_quality, applied to the one song), and the measurements behind it."""
    a = audio.analyze(path)
    call = decide.track_verdict(a)["verdict"]
    info = audio.sample_rate_of(path)
    from libmn.tagfile import audio_info

    bits = int(audio_info(path).bits or 0)
    if (
        call in ("lossless", "unknown") and bits == 24 and audio.bits_used(path, 24) == 16
    ):  # as album_quality: before lossless or couldn't tell
        call = "padded"
    return {
        "got": call,
        "rate": info,
        "bits": bits,
        "top_hz": a.get("top_hz"),
        "spectral": a.get("verdict"),
        "windows": [(w["flag"], w["cutoff_hz"], w["step_db"]) for w in a.get("windows") or []],
    }


# Answers that count as right for each truth: a real source may also be called band-limited or a verified CD rip
RIGHT = {
    "lossless": {"lossless", "band_limited", "verified"},
    "lossy_source": {"lossy_source"},
    "upsampled": {"upsampled"},
    "padded": {"padded"},
}
UNSURE = {"unknown", "inconclusive"}


def grade(r: dict) -> str:
    """ "right", "unsure" (couldn't tell) or "wrong"."""
    if r["got"] in RIGHT[r["expect"]]:
        return "right"
    return "unsure" if r["got"] in UNSURE else "wrong"


def score(out: Path, report: Path) -> None:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda m: {**m, **call_of(Path(m["path"]))}, manifest))
    (out / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")

    by_kind = {}
    for r in results:
        by_kind.setdefault(r["kind"], []).append(r)
    # a song whose sound stops well under an encoder's lowpass leaves an encoder nothing to cut: no check of the
    # spectrum's top can tell its copies apart. Scored apart, so "can't be measured" isn't mixed with "measured wrong"
    top = {r["song"]: r["top_hz"] or 0 for r in results if r["kind"] == "original"}
    bright = {s for s, t in top.items() if t >= BRIGHT_HZ}
    lines = [
        "# Check quality: accuracy on a test set with known answers",
        "",
        f"Made by `tools/quality_corpus.py` on {time.strftime('%Y-%m-%d')}: {len(top)} songs from CD rips (60 s "
        f"from each song's middle), {len(VARIANTS)} kinds of copy, {len(results)} files, each checked exactly as "
        f"Check quality checks a song (decide.track_verdict; padded by audio.bits_used). Rules: spectral.py and "
        f"decide.py as of this run. Scored in {time.time() - t0:.0f} s.",
        "",
        f"**Bright songs** are the {len(bright)} whose original's sound reaches {BRIGHT_HZ / 1000:g} kHz or more "
        f"(top_hz): only there does an encoder's lowpass have anything to cut. The other {len(top) - len(bright)} "
        f"stop at {', '.join(f'{top[s] / 1000:.1f}' for s in sorted(set(top) - bright, key=top.get))} kHz.",
        "",
        "Each answer is **right**, **couldn't tell** (an honest miss: `unknown`) or **wrong**. For a real source "
        "(should be lossless) a wrong answer is a **false alarm**, the costliest mistake; for a copy it is a "
        "confident miss.",
        "",
        "## By kind",
        "",
        "| Kind | Should be | Right | Couldn't tell | Wrong | Right, bright songs | Wrong as |",
        "|---|---|---|---|---|---|---|",
    ]
    totals = {}
    for kind in VARIANTS:
        rs = by_kind.get(kind, [])
        if not rs:
            continue
        expect = rs[0]["expect"]
        right = sum(grade(r) == "right" for r in rs)
        unsure = sum(grade(r) == "unsure" for r in rs)
        rb = [r for r in rs if r["song"] in bright]
        right_b = sum(grade(r) == "right" for r in rb)
        wrong = {}
        for r in rs:
            if grade(r) == "wrong":
                wrong[r["got"]] = wrong.get(r["got"], 0) + 1
        t = totals.setdefault(expect, [0, 0, 0, 0, 0])
        t[0] += right
        t[1] += unsure
        t[2] += len(rs)
        t[3] += right_b
        t[4] += len(rb)
        lines.append(
            f"| {kind} | {expect} | {right} | {unsure} | {len(rs) - right - unsure} | {right_b} of {len(rb)} | "
            f"{', '.join(f'{k} ×{v}' for k, v in sorted(wrong.items())) or '–'} |"
        )
    pct = lambda a, n: f"{a} of {n} ({100 * a / n:.0f} %)" if n else "–"
    lines += [
        "",
        "## By answer",
        "",
        "| Should be | Right | Couldn't tell | Wrong | Right, bright songs |",
        "|---|---|---|---|---|",
    ]
    for expect, (right, unsure, n, right_b, n_b) in totals.items():
        lines.append(
            f"| {expect} | {pct(right, n)} | {pct(unsure, n)} | {pct(n - right - unsure, n)} | {pct(right_b, n_b)} |"
        )
    real = [r for r in results if r["expect"] == "lossless"]
    alarms = [r for r in real if grade(r) == "wrong"]
    lines += [
        "",
        f"**False alarms on real sources: {len(alarms)} of {len(real)}** "
        f"({', '.join(sorted({r['kind'] for r in alarms})) or 'none'}).",
    ]
    lines += [
        "",
        "## Every miss",
        "",
        "Each excerpt as (label, step's frequency in Hz, step in dB); `top` is how high the sound reaches.",
        "",
    ]
    for r in results:
        if grade(r) != "right":
            lines.append(
                f"- **{r['kind']}** ({r['song']}): {r['got']}, should be {r['expect']} · "
                f"{r['rate']} Hz/{r['bits']}-bit · top {r['top_hz']} · {r['windows']}"
            )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[: lines.index("## Every miss")]))
    print(f"report: {report}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["build", "score", "all"])
    ap.add_argument("--library", type=Path, default=Path("D:/ALBUMS"))
    ap.add_argument("--out", type=Path, default=paths.cache_dir() / "quality-corpus")
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--report", type=Path, default=ROOT / "docs" / "audit" / "quality-check-accuracy.md")
    a = ap.parse_args()
    if a.what in ("build", "all"):
        build(a.library, a.out, a.seconds)
    if a.what in ("score", "all"):
        score(a.out, a.report)


if __name__ == "__main__":
    main()
