"""Read the test trace (libmn/gui/trace.py) as one readable line per event.

    python tools/trace_tail.py trace.jsonl            the whole trace
    python tools/trace_tail.py trace.jsonl -f         and follow it as the app writes (Ctrl+C to stop)
    python tools/trace_tail.py trace.jsonl --kinds click,toast,page-error,api
    python tools/trace_tail.py trace.jsonl --errors   only failures: API answers 4xx/5xx, failed jobs, page errors

Progress events are left out unless --progress is given (there are many).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path


def short(value, n: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= n else text[:n] + "…"


def is_error(e: dict) -> bool:
    kind = e.get("kind")
    if kind in ("page-error",):
        return True
    if kind == "console" and e.get("level") == "error":
        return True
    if kind == "api" and int(e.get("status") or 0) >= 400:
        return True
    if kind == "event":
        ev = e.get("event") or {}
        return ev.get("type") == "job" and (ev.get("job") or {}).get("state") == "failed"
    return False


def line(e: dict, width: int) -> str | None:
    t = datetime.fromtimestamp(e.get("t", 0)).strftime("%H:%M:%S")
    kind = e.get("kind", "?")
    if kind == "click":
        where = " · ".join(x for x in (e.get("view", ""), e.get("context", "")) if x)
        return f"{t} CLICK   {e.get('text') or e.get('label') or e.get('tag')!r}  [{where}]" + (
            " (disabled)" if e.get("disabled") else ""
        )
    if kind == "change":
        return f"{t} CHANGE  {e.get('text') or e.get('label') or e.get('tag')!r} = {e.get('value')!r}"
    if kind == "key":
        return f"{t} KEY     {e.get('key')} on {e.get('text') or e.get('tag')!r}"
    if kind == "screen":
        return f"{t} SCREEN  after {e.get('after')!r}: {short(e.get('text', ''), width)}"
    if kind == "toast":
        return f"{t} TOAST   {e.get('text')}"
    if kind == "dialog":
        box = f" {e['box']} → {e.get('answer')!r}" if e.get("box") else ""
        return f"{t} DIALOG{box}  {short(e.get('text', ''), width)}"
    if kind in ("page-error", "console"):
        return f"{t} {'ERROR ' if kind == 'page-error' else e.get('level', '').upper():7} {short(e.get('message') or e.get('text', ''), width)}"
    if kind == "api":
        q = "?" + "&".join(f"{k}={v}" for k, v in (e.get("query") or {}).items()) if e.get("query") else ""
        body = f" {short(e.get('body'), 160)}" if e.get("body") not in (None, {}) else ""
        return f"{t} API     {e.get('method')} {e.get('path')}{q}{body} → {e.get('status')} ({e.get('ms')} ms) {short(e.get('answer'), width)}"
    if kind == "event":
        ev = e.get("event") or {}
        if ev.get("type") == "progress":
            return None
        if ev.get("type") == "job":
            j = ev.get("job") or {}
            extra = f" error={short(j.get('error'), width)}" if j.get("error") else ""
            extra += f" result={short(j.get('result'), width)}" if j.get("result") is not None else ""
            return f"{t} JOB     {j.get('kind')} '{j.get('label')}' {j.get('state')}{extra}"
        return f"{t} EVENT   {short(ev, width)}"
    return f"{t} {kind.upper():7} {short({k: v for k, v in e.items() if k not in ('t', 'kind')}, width)}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", type=Path)
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument(
        "--kinds", default="", help="comma-separated kinds to show (click, screen, toast, dialog, api, event, ...)"
    )
    p.add_argument("--errors", action="store_true", help="only failures")
    p.add_argument("--progress", action="store_true", help="show job progress events too")
    p.add_argument("--width", type=int, default=400, help="characters of each value shown")
    a = p.parse_args(argv)
    kinds = {k.strip() for k in a.kinds.split(",") if k.strip()}
    out = sys.stdout

    def show(raw: str) -> None:
        try:
            e = json.loads(raw)
        except ValueError:
            return
        if kinds and e.get("kind") not in kinds:
            return
        if a.errors and not is_error(e):
            return
        if a.progress and e.get("kind") == "event" and (e.get("event") or {}).get("type") == "progress":
            ev = e["event"]
            out.write(f"{datetime.fromtimestamp(e['t']):%H:%M:%S} PROGRESS {short(ev, a.width)}\n")
            out.flush()
            return
        text = line(e, a.width)
        if text:
            out.write(text + "\n")
            out.flush()

    while not a.file.exists():
        if not a.follow:
            print(f"{a.file}: no trace yet", file=sys.stderr)
            return 1
        time.sleep(0.5)
    with open(a.file, "rb") as f:
        while True:
            raw = f.readline()
            if raw:
                if raw.endswith(b"\n"):
                    show(raw.decode("utf-8", "replace"))
                else:  # a line still being written
                    f.seek(-len(raw), 1)
                    time.sleep(0.2)
                continue
            if not a.follow:
                return 0
            time.sleep(0.3)


if __name__ == "__main__":
    sys.exit(main())
