"""A transfer: one record, tape or disc being recorded, in its own folder until the album is filed.

The folder (under the app's data folder, `transfers/`) holds each side as it was recorded (`Side A.flac`, `Side
B.flac`...), never changed afterwards, and:

  transfer.json  for the app: the source, the equipment as the user named it, the input and its format, and each
                 side with its length, how it stopped, its levels and its marks. Written before a side starts (as
                 recording) and after it ends, always by writing a new file and renaming it over the old one.
  transfer.log   the same for people, rewritten with it.

A side still marked as recording when a transfer is opened was cut off (the app or the computer stopped): its FLAC
file is decoded as far as it goes, written again as a whole file, and the side kept as interrupted. Recording a side
again keeps the earlier take in `Earlier takes/`.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import __version__, binaries, paths
from .record import RAW, RecordError, Side, _flac, raw_args

SOURCES = {"vinyl": "Vinyl", "tape": "Tape", "minidisc": "MiniDisc", "digital": "Digital input"}
TAKES = "Earlier takes"
RECOVER_TRIES = 6


def root() -> Path:
    return paths.data_dir() / "transfers"


def side_names():
    """A, B, ... Z, then AA, AB... (a box set has many sides)."""
    n = 0
    while True:
        s, i = "", n
        while True:
            s = chr(65 + i % 26) + s
            i = i // 26 - 1
            if i < 0:
                break
        yield s
        n += 1


@dataclass
class Transfer:
    id: str
    source: str  # a key of SOURCES
    created: str
    input: dict  # InputInfo.to_dict() of the input chosen
    equipment: str = ""  # as the user typed it: "Rega Planar 3, Elys 2, Focusrite 2i2"
    speed: str = ""  # 33, 45, 78 or a tape speed, as chosen
    sides: list = field(default_factory=list)  # Side
    levels: dict = field(default_factory=dict)  # the album meter: the loudest heard since the gain was last set
    plan: dict = field(default_factory=dict)  # the tags, release and split points chosen so far (the app's own)
    filed: dict = field(default_factory=dict)  # once added to the library: its folder and each track's cut
    app: str = __version__
    folder: Path = field(default=Path("."), repr=False, compare=False)

    # ---- making, opening and listing ----------------------------------------------------------------------------
    @classmethod
    def create(cls, base: Path, source: str, input_info: dict, *, equipment: str = "", speed: str = "") -> Transfer:
        if source not in SOURCES:
            raise ValueError(f"unknown source: {source}")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base.mkdir(parents=True, exist_ok=True)
        tid, n = f"{stamp}-{source}", 2
        while (base / tid).exists():
            tid, n = f"{stamp}-{source}-{n}", n + 1
        (base / tid).mkdir()
        t = cls(
            id=tid,
            source=source,
            created=time.strftime("%Y-%m-%dT%H:%M:%S"),
            input=dict(input_info),
            equipment=equipment.strip(),
            speed=str(speed).strip(),
            folder=base / tid,
        )
        t.save()
        return t

    @classmethod
    def load(cls, folder: Path, *, recover_cut: bool = True) -> Transfer:
        """Open a transfer; with `recover_cut`, a side left as recording is recovered (never for the transfer that is
        recording now)."""
        d = json.loads((folder / "transfer.json").read_text(encoding="utf-8"))
        t = cls(
            id=d["id"],
            source=d["source"],
            created=d["created"],
            input=d.get("input") or {},
            equipment=d.get("equipment", ""),
            speed=d.get("speed", ""),
            app=d.get("app", ""),
            levels=d.get("levels") or {},
            plan=d.get("plan") or {},
            filed=d.get("filed") or {},
            sides=[Side.from_dict(s) for s in d.get("sides", [])],
            folder=folder,
        )
        cut = [s for s in t.sides if not s.stopped] if recover_cut else []
        for s in cut:
            recover(folder / s.file, s)
            if not s.frames:  # cut off before any audio: there's nothing to keep
                t.sides.remove(s)
                (folder / s.file).unlink(missing_ok=True)
        if cut:
            t.save()
        return t

    # ---- sides ---------------------------------------------------------------------------------------------------
    def side(self, name: str) -> Side | None:
        return next((s for s in self.sides if s.name == name), None)

    def next_side(self) -> str:
        used = {s.name for s in self.sides}
        return next(n for n in side_names() if n not in used)

    def new_side(self, name: str | None = None) -> Side:
        """A side to record into, in the input's format. Recording a side again moves the earlier take aside."""
        name = name or self.next_side()
        old = self.side(name)
        if old is not None:
            takes = self.folder / TAKES
            takes.mkdir(exist_ok=True)
            src = self.folder / old.file
            moved = None
            if src.exists():
                n = 1
                while (takes / f"Side {name} take {n}.flac").exists():
                    n += 1
                moved = takes / f"Side {name} take {n}.flac"
                src.rename(moved)
            self.sides.remove(old)
            self._replaced = getattr(self, "_replaced", {})
            self._replaced[name] = (old, moved)
        i = self.input
        side = Side(
            name=name, file=f"Side {name}.flac", rate=int(i["rate"]), channels=int(i["channels"]), bits=int(i["bits"])
        )
        self.sides.append(side)
        self.sides.sort(key=lambda s: (len(s.name), s.name))
        return side

    def drop_side(self, side: Side) -> None:
        """A side whose recording never started (the input wouldn't open): it goes, and the take it replaced comes
        back."""
        if side in self.sides:
            self.sides.remove(side)
        (self.folder / side.file).unlink(missing_ok=True)
        old, moved = getattr(self, "_replaced", {}).pop(side.name, (None, None))
        if old is not None:
            if moved is not None and moved.exists():
                moved.rename(self.folder / old.file)
            self.sides.append(old)
            self.sides.sort(key=lambda s: (len(s.name), s.name))

    # ---- the album meter ------------------------------------------------------------------------------------------
    def add_levels(self, totals: dict, seconds: float = 0.0) -> dict:
        """Fold a level check's or a side's loudest levels into the album's, and say what to set the gain to.
        Everything heard counts until reset_levels() (after the gain is changed)."""
        old = self.levels or {}
        merged = {}
        for key in ("peak_db", "true_peak_db"):
            a, b = old.get(key) or [], totals.get(key) or []
            merged[key] = [max(x, y) for x, y in zip(a, b)] if a and b else list(a or b)
        merged["seconds"] = round(float(old.get("seconds") or 0) + seconds, 1)
        merged["since"] = old.get("since") or time.strftime("%Y-%m-%dT%H:%M:%S")
        if merged["true_peak_db"]:
            from .levels import suggest_gain

            merged["suggest_db"] = suggest_gain(max(merged["true_peak_db"]))
        self.levels = merged
        return merged

    def reset_levels(self) -> None:
        self.levels = {}

    # ---- saving ----------------------------------------------------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "created": self.created,
            "input": self.input,
            "equipment": self.equipment,
            "speed": self.speed,
            "app": self.app,
            "sides": [s.to_dict() for s in self.sides],
            "levels": self.levels,
            "plan": self.plan,
            "filed": self.filed,
        }

    def summary(self) -> dict:
        d = self.to_dict()
        d["label"] = SOURCES.get(self.source, self.source)
        d["seconds"] = round(sum(s.seconds for s in self.sides), 1)
        return d

    def save(self) -> None:
        _write(self.folder / "transfer.json", json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")
        _write(self.folder / "transfer.log", self.log())

    def log(self) -> str:
        i = self.input
        lines = [
            f"flacmn {self.app}: transfer {self.id}",
            "",
            f"Source:     {SOURCES.get(self.source, self.source)}" + (f", {self.speed}" if self.speed else ""),
            f"Equipment:  {self.equipment or '(not given)'}",
            f"Input:      {i.get('name', '?')}, {i.get('bits', '?')}-bit/{_khz(i.get('rate'))} kHz, "
            f"{i.get('channels', '?')} channels",
            f"Started:    {self.created}",
            "",
        ]
        for s in self.sides:
            lines += [
                f"Side {s.name}  ({s.file})",
                f"  Started:    {s.started or '-'}",
                f"  Length:     {_clock(s.seconds)}",
                f"  Stopped:    {STOPPED.get(s.stopped, 'still recording')}" + (f": {s.error}" if s.error else ""),
                f"  Peak:       {_levels(s.peak_db)} dBFS (true peak {_levels(s.true_peak_db)})",
            ]
            if s.xruns:
                lines.append(f"  Dropped:    {len(s.xruns)} time(s), at " + ", ".join(_clock(x) for x in s.xruns))
            if s.clips:
                lines.append(f"  Clipped:    {len(s.clips)} time(s), at " + ", ".join(_clock(a) for a, _ in s.clips))
            lines += [f"  Verdict:    {VERDICTS[s.verdict()]}", ""]
        if self.levels.get("true_peak_db"):
            lines += [
                f"Album meter: loudest {_levels(self.levels['true_peak_db'])} dBFS true peak, over "
                f"{_clock(self.levels.get('seconds') or 0)} heard",
                "",
            ]
        f = self.filed
        if f:
            lines += [
                f"Added to the library: {f['folder']}" + (f" ({f['media']})" if f.get("media") else ""),
                f"  Release:    {_release(f.get('release') or {})}",
                f"  Fades:      {'at the start and end of each side' if f.get('fades') else 'none'}",
            ]
            lines += [
                f"  {x['file']}: side {x['side']} {_clock(x['start'])} to {_clock(x['end'])}"
                for x in f.get("tracks", [])
            ]
            lines.append("")
        return "\n".join(lines)


STOPPED = {
    "silence": "after the silence at the end",
    "user": "by hand",
    "limit": "at the time limit",
    "ended": "at the end of the input",
    "space": "the disk was nearly full",
    "error": "the input failed",
    "interrupted": "cut off (recovered up to the last whole frame)",
}
VERDICTS = {
    "ok": "OK",
    "gaps": "the computer dropped audio: record this side again",
    "clipped": "clipped: lower the input level and record this side again",
    "interrupted": "cut off: record this side again for a whole copy",
}


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _khz(rate) -> str:
    return f"{rate / 1000:g}" if rate else "?"


def _clock(seconds: float) -> str:
    m, s = divmod(seconds, 60)
    return f"{int(m)}:{s:06.3f}"


def _release(r: dict) -> str:
    if not r:
        return "(typed in)"
    bits = [
        r.get("title"),
        r.get("artist"),
        r.get("date"),
        r.get("country"),
        r.get("label"),
        r.get("catalog"),
        r.get("formats"),
    ]
    return " · ".join(b for b in bits if b) + (f" (MusicBrainz {r['release_id']})" if r.get("release_id") else "")


def _levels(values: list) -> str:
    return " / ".join(f"{v:.1f}" for v in values) if values else "-"


def has_audio(path: Path) -> bool:
    """Whether a FLAC file got past its header: anything after the last metadata block is audio."""
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
            if not magic:
                return False  # empty: flac's header never reached the disk (a pipe's buffer)
            if magic != b"fLaC":
                return True  # not ours to judge: let flac try
            while True:
                head = f.read(4)
                if len(head) < 4:
                    return False
                f.seek(int.from_bytes(head[1:], "big"), os.SEEK_CUR)
                if head[0] & 0x80:  # the last metadata block
                    return bool(f.read(1))
    except OSError:
        return True


def recover(path: Path, side: Side) -> None:
    """A side cut off mid-recording: decode its FLAC as far as it goes and write it again as a whole file. A file that
    never got its first frame is left out (0 frames)."""
    side.stopped = "interrupted"
    if not path.exists() or not has_audio(path):
        side.frames = 0
        return
    fmt = raw_args(side.rate, side.channels, side.bits)
    frame_bytes = side.channels * side.bits // 8
    for _attempt in range(RECOVER_TRIES):  # Windows may hold a file a moment after its writer was killed
        dec = subprocess.run(
            [_flac(), "-d", "-F", "-s", "-c", *RAW, str(path)], capture_output=True, **binaries.NO_WINDOW
        )
        raw = dec.stdout[: len(dec.stdout) // frame_bytes * frame_bytes]
        if raw or path.stat().st_size < 8192:  # under 8 KB: no whole frame was ever written
            break
        time.sleep(0.5)
    else:
        raise RecordError(
            f"couldn't read {path.name} to recover it: {dec.stderr.decode('utf-8', 'replace').strip()[-200:]}"
        )
    side.frames = len(raw) // frame_bytes
    if not raw:
        return
    tmp = path.with_name(path.stem + ".recovered.flac")
    enc = subprocess.run(
        [_flac(), "-5", "-s", "-f", *fmt, "-o", str(tmp), "-"], input=raw, capture_output=True, **binaries.NO_WINDOW
    )
    if enc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RecordError(f"couldn't recover {path.name}: {enc.stderr.decode('utf-8', 'replace').strip()[-200:]}")
    os.replace(tmp, path)


def list_transfers(base: Path, busy: tuple = ()) -> list:
    """Every transfer under `base`, newest first; a folder that can't be read is skipped. `busy`: the ids of transfers
    recording now, whose open side isn't cut off."""
    out = []
    for d in sorted(base.iterdir(), reverse=True) if base.is_dir() else []:
        if (d / "transfer.json").is_file():
            try:
                out.append(Transfer.load(d, recover_cut=d.name not in busy))
            except (OSError, ValueError, KeyError, RecordError) as exc:
                print(f"flacmn: skipped the transfer in {d.name}: {exc}", flush=True)
    return out
