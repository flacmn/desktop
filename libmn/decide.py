"""Measure, then decide: the format each album should go to the phone in.

Two measurements decide it: what the files are (format, rate, bits), what the audio inside them really is (the
per-track check of gui/audio.analyze: a lossy codec's cut-off, content that stops far below the sample rate, 24-bit
files that only use 16). Each album gets a format for each of three sizes (Small, Medium, Large) with its reason. Nothing here touches a
file.

Album verdicts (the quality check, a Settings switch, off by default; only calls it is sure of):
  lossy_source  lossless files made from an MP3, AAC or Vorbis file (the codec's frame grid, in any song measured)
  padded        "24-bit" files whose low 8 bits are always zero
  lossy         the files themselves are MP3, AAC, Ogg...
  none          checked, nothing certain to say
  unchecked     not checked yet, or the quality check is off
"""

from __future__ import annotations


# the phone formats (phone.FORMATS) by how much of the audio they keep, least first
ORDER = ("aac128", "mp3192", "aac256", "mp3320", "flac16", "alac16", "flac24", "original")
LOSSY = ("aac128", "mp3192", "aac256", "mp3320")
LOSSY_SOURCE_FLOOR = "aac256"  # re-encoding lossy audio adds a generation: never lower than this
TRACKS_CHECKED = 3  # tracks checked per album: the first, the middle and the last lossless ones

LABELS = {
    "aac128": "AAC 128",
    "mp3192": "MP3 192",
    "aac256": "AAC 256",
    "mp3320": "MP3 320",
    "flac16": "FLAC 16/44.1",
    "alac16": "ALAC 16/44.1",
    "flac24": "FLAC 24/48",
    "original": "Original",
}


def rank(fmt: str) -> int:
    return ORDER.index(fmt) if fmt in ORDER else len(ORDER)


def picks(n: int, k: int = TRACKS_CHECKED) -> list:
    """Which of n tracks to check: spread over the album, the first and last included."""
    if n <= k:
        return list(range(n))
    return sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


# ---- the album's verdict ----------------------------------------------------------------------------------------------
# The quality check makes only calls it is sure of: "Made from an MP3, AAC or Vorbis file" (the codec's frame grid, which
# a filter can't leave) and "Upscaled from 16-bit" (the low 8 bits always zero). A cliff in the spectrum alone proves
# nothing (FM radio, a master's filter and a resampler stop the sound as sharply as an encoder), and dropouts are not a
# trace either, so neither makes a call. The album takes a lossy source before padded; the album's card and page
# (qualityOf in ui.js) and Health check say the same thing.

CLIFF_DB = 30.0  # a cliff of this depth where a high-bitrate encoder cuts: the cut-off said beside a grid call
HIGH_LOWPASS_HZ = 21_000.0  # MP3 256-320k cut between 19.5 and 20.5 kHz; spectral.py calls those SUSPECT
AGREE_HZ = 700.0  # the same encoder cuts at the same place in every window of a song
STEADY_MIN_DB = 15.0  # a steady cliff: the same frequency (within STEADY_HZ) in every usable excerpt
STEADY_HZ = 250.0
STEADY_MIN_WINDOWS = 3
STEADY_MIN_HZ = 16_000.0
STEADY_MAX_HZ = 20_200.0
NYQUIST_EDGE_HZ = 1_500.0  # a step this close to the file's limit is its ordinary anti-alias slope (spectral.py)


def steady_cliff(a: dict) -> dict | None:
    """Where an encoder's lowpass sits ({"verdict": "lossy_source", "cutoff_hz"}), else None: every usable excerpt (at
    least STEADY_MIN_WINDOWS) has a step of STEADY_MIN_DB or more, all within STEADY_HZ of each other, between
    STEADY_MIN_HZ and STEADY_MAX_HZ and clear of the file's limit. Said beside a codec's trace, never alone."""
    ws = [w for w in a.get("windows") or [] if w.get("flag") != "unusable"]
    rate = a.get("sample_rate") or 0
    if len(ws) < STEADY_MIN_WINDOWS or not rate:
        return None
    cuts = [w.get("cutoff_hz") or 0 for w in ws]
    if min(w.get("step_db") or 0 for w in ws) < STEADY_MIN_DB or max(cuts) - min(cuts) > STEADY_HZ or min(cuts) <= 0:
        return None
    fc = round(sum(cuts) / len(cuts))
    if STEADY_MIN_HZ <= fc <= STEADY_MAX_HZ and fc < rate / 2 - NYQUIST_EDGE_HZ:
        return {"verdict": "lossy_source", "cutoff_hz": fc}
    return None


def cliff_call(a: dict) -> dict | None:
    """Where the spectrum's cliff sits ({"verdict": "lossy_source", "cutoff_hz"}, or None for no cliff): spectral.py's
    LIKELY_LOSSY, a steady cliff (steady_cliff), and SUSPECT decided by a cliff of CLIFF_DB or more where a
    high-bitrate encoder cuts, in at least two windows agreeing within AGREE_HZ. Said beside a codec's trace only."""
    v, fc = a.get("verdict"), a.get("cutoff_hz")
    if v == "LIKELY_LOSSY":
        return {"verdict": "lossy_source", "cutoff_hz": fc}
    steady = steady_cliff(a)
    if steady:
        return steady
    if v == "SUSPECT":
        cliffs = [
            w["cutoff_hz"]
            for w in a.get("windows") or []
            if w.get("flag") in ("suspect", "lossy")
            and (w.get("step_db") or 0) >= CLIFF_DB
            and 0 < (w.get("cutoff_hz") or 0) <= HIGH_LOWPASS_HZ
        ]
        if len(cliffs) >= 2 and max(cliffs) - min(cliffs) <= AGREE_HZ:
            return {"verdict": "lossy_source", "cutoff_hz": round(sum(cliffs) / len(cliffs))}
    return None


# ---- codec traces: what only a codec leaves ------------
GRID_FIRM = 4.0  # one excerpt's frame-grid contrast (real sources measured at most 1.04)
GRID_TWO = 2.5  # or two excerpts agreeing on the codec at this
MP3_GRID_FIRM = 5.0  # MP3's grid contrast (mp3_grid.py). Test set: real sources and other codecs 1.41 at most,
# MP3 at its own rate 15-210 (108 of 120); a 427-song library, real songs 1.97 at most
MP3_GRID_SETTLED = 3.0  # a middle excerpt under this needs no more excerpts


def codec_evidence(a: dict) -> dict | None:
    """{"codec": "aac"|"vorbis"|"mp3", "by": "grid"} when the song carries a codec's frame grid, else None."""
    grids = a.get("grid") or []
    for codec in ("aac", "vorbis"):
        cs = [g.get("contrast") or 0 for g in grids if g.get("codec") == codec]
        if any(c >= GRID_FIRM for c in cs) or sum(c >= GRID_TWO for c in cs) >= 2:
            return {"codec": codec, "by": "grid"}
    if any((g.get("contrast") or 0) >= MP3_GRID_FIRM for g in a.get("mp3_grid") or []):
        return {"codec": "mp3", "by": "grid"}
    return None


def track_verdict(a: dict | None, lossy_file: bool = False) -> dict:
    """One song's call from its check (gui/audio.analyze; None: not checked): {"verdict", "cutoff_hz", ...}, verdict
    one of "lossy_source" (the codec's frame grid: `codec` "mp3", "aac" or "vorbis", `by` "grid"), "lossy" (the file is
    MP3, AAC...), "unknown" (no call: `why` "quiet" for a song too short, quiet or unreadable to measure) or
    "unchecked". A check made before codec grids were measured (no "grid") makes no call."""
    if lossy_file:
        return {"verdict": "lossy", "cutoff_hz": None}
    if not a:
        return {"verdict": "unchecked", "cutoff_hz": None}
    if a.get("verdict") not in ("PASS", "SUSPECT", "LIKELY_LOSSY", "UPSAMPLED"):
        return {"verdict": "unknown", "cutoff_hz": None, "why": "quiet"}
    ev = codec_evidence(a)
    if ev:
        cliff = cliff_call(a)
        return {"verdict": "lossy_source", "cutoff_hz": cliff["cutoff_hz"] if cliff else None, **ev}
    return {"verdict": "unknown", "cutoff_hz": None}


def note(q: dict) -> str:
    """What the quality check found, in the words every screen uses: "Made from an MP3 file: sound stops at 16.7 kHz",
    "Upscaled from 16-bit", "Compressed" (the file's own format). The same as qualityNote in ui.js; "" for a verdict
    with no words."""
    v, fc = q.get("verdict"), q.get("cutoff_hz")
    if v == "lossy":
        return "Compressed"
    if v == "lossy_source":
        return CODEC_WORDS.get(q.get("codec"), "Made from a compressed file") + (
            f": sound stops at {fc / 1000:.1f} kHz" if fc else ""
        )
    if v == "padded":
        return "Upscaled from 16-bit"
    return ""


CODEC_WORDS = {"aac": "Made from an AAC file", "vorbis": "Made from an Ogg Vorbis file", "mp3": "Made from an MP3 file"}

KEPT_VERDICTS = ("lossy_source", "padded")  # the calls the quality check makes


def stated(q: dict | None) -> bool:
    """Whether a verdict (an album's, kept in quality.json or an Audio report by an earlier scan too) is a call the
    quality check makes now: padded, or a lossy source whose codec grid was found. A kept one of a dropped kind
    (dropouts, a cliff, "lossless", "couldn't tell") is not."""
    q = q or {}
    v = q.get("verdict")
    return v == "padded" or (v == "lossy_source" and (q.get("by") == "grid" or bool(q.get("codec"))))


def shown(q: dict | None, on: bool) -> dict:
    """The album verdict `q` as a screen shows it: with the quality check off or a call not made now, only the file's own
    format ("lossy") or nothing ("unchecked", and "none" once checked)."""
    q = q or {}
    if q.get("verdict") == "lossy" or (on and (stated(q) or q.get("verdict") == "none")):
        return q
    return {**q, "verdict": "unchecked", "detail": "", "cutoff_hz": None, "codec": None, "songs": 0}


def album_quality(lossy_files: bool, hires: bool, checks: list, bits: list = ()) -> dict:
    """The album's verdict from its checked tracks. `checks` are gui/audio.analyze results (None: not checked yet),
    `bits` (declared, used) pairs from gui/audio.bits_used (used None: not known). Returns {"verdict", "detail",
    "checked", "cutoff_hz", "hires", "songs", "of"}: `songs` of the `of` songs measured carry the verdict. Any song
    made from a compressed file (its codec's grid) makes the album one; else 24-bit files that only use 16 are padded;
    else "none". `detail` is `note`'s words."""
    out = {
        "verdict": "unchecked",
        "detail": "",
        "checked": 0,
        "cutoff_hz": None,
        "hires": hires,
        "songs": 0,
        "of": 0,
    }
    done = lambda r: {**r, "detail": note(r)}
    if lossy_files:
        return done({**out, "verdict": "lossy"})
    calls = [track_verdict(c) for c in checks if c]
    out["checked"] = len(calls)
    if not calls:
        return out
    measured = [c for c in calls if c.get("why") != "quiet"]
    out["of"] = len(measured)
    lossy = [c for c in measured if c["verdict"] == "lossy_source"]
    if lossy:
        codecs = {c.get("codec") for c in lossy}
        cutoffs = [c["cutoff_hz"] for c in lossy if c["cutoff_hz"]]
        return done(
            {
                **out,
                "verdict": "lossy_source",
                "by": "grid",
                "cutoff_hz": _median(cutoffs),
                "songs": len(lossy),
                "codec": codecs.pop() if len(codecs) == 1 else None,
            }
        )
    known = [(d, u) for d, u in bits if u is not None and d == 24]
    if measured and known and all(u == 16 for _, u in known):
        return done({**out, "verdict": "padded", "songs": len(measured)})
    return {**out, "verdict": "none"}


# ---- what else a listener is told -------------------------------------------------------------------------------------
# The thorough checks (checkmn) measure a dozen things; only a few change what a listener would do, and only those are
# said, in plain words, under the verdict. A damaged file (get it again), missing songs, a mono recording, heavy clipping,
# a wrong speed, uncorrected pre-emphasis, a channel upside down, gaps where songs should run on. Left out: dropouts
# (they fire on clean hi-res too), DC offset (harmless, and can be the master's own: never offered as a fix), and what
# the verdict already says (lossy, upsampled, bit depth). Loudness and the rest are for Details.

FACT_ORDER = ("damaged", "missing", "speed", "emphasis", "inverted", "clipped", "gaps", "mono")
QUIET_KINDS = ("dc", "dropouts", "lossy", "upsampled", "bitdepth")  # never said to a listener
SEVERE_CLIPPING = 0.75  # checkmn's clipping confidence (0.5 + runs / 400 + longest / 200): hundreds of runs
SURE_EMPHASIS = 0.75  # pre-emphasis is only ever "suspect": said when its fit is this sure


CLIP_SUSPECT_RUNS = 20  # checkmn's: this many clipped runs in a song, or ...
CLIP_SUSPECT_LONGEST = 16  # ... one run this long, is worth a look


def clipping_finding(c: dict | None) -> dict | None:
    """Scan audio's clipping measure of one song (audio.clipping: runs on the excerpts, scaled to the song) as the
    finding checkmn's clipping check would make, so _fact_of reads it as before: None when nothing was measured or the song isn't clipped."""
    if not c:
        return None
    runs, longest = c.get("song_runs") or 0, c.get("longest") or 0
    if not runs:
        return None
    suspect = runs >= CLIP_SUSPECT_RUNS or longest >= CLIP_SUSPECT_LONGEST
    return {
        "kind": "clipping",
        "verdict": "suspect" if suspect else "info",
        "confidence": min(0.95, 0.5 + runs / 400 + longest / 200) if suspect else 0.5,
        "summary": f"{runs} runs at the peak level, the longest {longest} samples",
    }


def clipped(c: dict | None) -> bool:
    """Heavily clipped, as the Audio report and Health check say it (SEVERE_CLIPPING)."""
    f = clipping_finding(c)
    return bool(f) and _fact_of(f) == "clipped"


def _fact_of(f: dict) -> str:
    """The listener's fact a checkmn finding is ("" when it says nothing a listener would act on)."""
    kind, v, conf = f.get("kind"), f.get("verdict"), f.get("confidence") or 0
    text = (f.get("summary") or "").lower()
    if kind == "integrity" and v in ("likely", "suspect"):
        return "damaged"
    if kind == "channels" and v == "likely":
        return "mono" if "mono" in text else "inverted" if "inverted" in text else ""
    if kind == "clipping" and v in ("likely", "suspect") and conf >= SEVERE_CLIPPING:
        return "clipped"
    if kind == "speed" and v == "likely":
        return "speed"
    if kind == "emphasis" and v in ("likely", "suspect") and conf >= SURE_EMPHASIS:
        return "emphasis"
    if kind == "gapless" and v in ("likely", "suspect"):
        return "gaps"
    return ""


def listener_facts(tracks: dict, album: list = (), missing: str = "", damage: dict | None = None) -> dict:
    """What the thorough checks found that a listener would act on. `tracks` are {path: checkmn report} (findings with
    kind, verdict, confidence, summary, fix), `album` the album's own findings, `missing` Health check's missing songs
    sentence, `damage` the songs Health check's damage check found damaged ({path: where}), which are damaged here too
    before or without this album's own checks. Returns {"facts": [{"kind", "songs": [path], "fixes": {path: fix}}] in
    FACT_ORDER, "tracks": {path: [kind]}}; the words are the page's (quality.js)."""
    by_kind, per_track, fixes, where = {}, {}, {}, {}
    for path, rep in tracks.items():
        for f in (rep or {}).get("findings") or []:
            k = _fact_of(f)
            if not k:
                continue
            if k == "damaged" and f.get("where"):
                where[path] = f["where"]  # "corrupt audio at 7:58 · 0.19 s lost" (gui/service._damage_where)
            by_kind.setdefault(k, []).append(path)
            per_track.setdefault(path, []).append(k)
            if f.get("fix") and k in ("emphasis", "inverted", "speed"):
                fixes.setdefault(k, {})[path] = f["fix"]
    for path, said in (damage or {}).items():
        if "damaged" not in per_track.get(path, []):
            by_kind.setdefault("damaged", []).append(path)
            per_track.setdefault(path, []).append("damaged")
        if said and path not in where:
            where[path] = said
    for f in album or []:
        k = _fact_of(f)
        if k:
            by_kind.setdefault(k, [])
    if missing:
        by_kind["missing"] = []
    facts = [
        {
            "kind": k,
            "songs": sorted(set(by_kind[k]), key=lambda p: list(tracks).index(p) if p in tracks else 0),
            "fixes": fixes.get(k, {}),
            **({"text": missing} if k == "missing" else {}),
            **({"where": {p: where[p] for p in by_kind[k] if p in where}} if k == "damaged" else {}),
        }
        for k in FACT_ORDER
        if k in by_kind
    ]
    return {"facts": facts, "tracks": per_track}


SOURCE_LABELS = {
    "lossy_source": "Made from a compressed file",
    "padded": "Upscaled from 16-bit",
}


def source_note(q: dict) -> dict:
    """For the phone: what an album's audio really is, when that's less than its files say ({} otherwise), e.g.
    {"verdict": "lossy_source", "label": "lossy source", "detail": "the audio came from a lossy file (...)"}."""
    v = q.get("verdict")
    return {"verdict": v, "label": SOURCE_LABELS[v], "detail": q.get("detail", "")} if v in SOURCE_LABELS else {}


PHONE_VERDICTS = KEPT_VERDICTS


def phone_verdict(q: dict) -> dict:
    """For the phone and the player: what the quality check found, when it made a call ({} when it is off, found nothing
    sure or isn't checked), e.g. {"verdict": "padded", "hires": true, "detail": "Upscaled from 16-bit"}."""
    if not stated(q):
        return {}
    return {"verdict": q["verdict"], "hires": bool(q.get("hires")), "detail": q.get("detail", "")}


def _median(xs: list) -> float | None:
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else None


# ---- Small, Medium, Large ------------------------------------------------------------------------------------------------
# Three sizes instead of seven formats. Each is a rule per album, from what its audio really is (album_quality), so no
# size ever spends space on what isn't there: a lossy source is AAC 256 in all three, 16-bit audio in 24-bit files is CD resolution.

TIERS = {
    "small": {"label": "Small", "detail": "AAC 256 kbps"},
    "medium": {"label": "Medium", "detail": "FLAC 16 bit 44.1 kHz"},
    "large": {"label": "Large", "detail": "FLAC up to 24 bit 48 kHz"},
}
TIER_ORDER = ("small", "medium", "large")


def tier_pick(q: dict, tier: str, *, lossless: str = "flac16", hires_as: str = "flac24") -> dict:
    """{"format", "reason", "why"} for an album with verdict `q` (album_quality) at a size ("small", "medium" or
    "large"). `lossless` is the lossless format to use ("flac16" or "alac16"); `hires_as` what Large sends genuine
    hi-res as ("flac24", or "original"). `why` groups the reasons."""
    v, detail = q.get("verdict"), q.get("detail") or ""
    if v == "lossy":
        return {"format": "original", "why": "lossy_files", "reason": "Compressed: sent unchanged"}
    if v == "lossy_source":
        return {"format": LOSSY_SOURCE_FLOOR, "why": "lossy_source", "reason": detail or "Made from a compressed file"}
    if tier == "small":
        return {"format": LOSSY_SOURCE_FLOOR, "why": "tier", "reason": "Small: AAC 256 kbps"}
    if v == "padded":
        return {"format": lossless, "why": "resolution", "reason": detail or note(q)}
    if tier == "large" and q.get("hires"):
        return {
            "format": hires_as,
            "why": "tier",
            "reason": "Hi-res: " + ("unchanged" if hires_as == "original" else "24 bit 48 kHz"),
        }
    if tier == "medium" and q.get("hires"):
        return {"format": lossless, "why": "tier", "reason": "Medium: 16 bit 44.1 kHz"}
    return {"format": lossless, "why": "tier", "reason": "Lossless: 16 bit 44.1 kHz"}


# No size is recommended, and nothing the phone reports about its listening (what it plays through, a listening test)
# changes the sizes. The phone's free space still marks a size that won't fit.
KEEP_FREE = 2 * 10**9  # leave the phone a tenth of it free after sending, at most this (a flat 5 GB would
# refuse a small album on a phone with 2.7 GB free)


def keep_free(storage: dict | None) -> int:
    """Bytes left free on the phone after a send: a tenth of it, at most KEEP_FREE (KEEP_FREE when its size is unknown)."""
    total = int((storage or {}).get("total") or 0)
    return min(KEEP_FREE, total // 10) if total else KEEP_FREE


def room_for(storage: dict | None) -> int | None:
    """Bytes the albums may take on the phone, from its reported {"free", "total"} ({} or None: not known)."""
    if not storage or not storage.get("free"):
        return None
    return max(0, int(storage["free"]) - keep_free(storage))
