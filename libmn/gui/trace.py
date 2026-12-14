"""A trace of everything the window does, for testing: every click, every API call and its answer, every event the
server sends (jobs, their progress and results), every toast and every error in the page, one JSON object a line.

Off unless LIBMN_TRACE names a file (`LIBMN_TRACE=trace.jsonl python -m libmn.gui`); then `tools/trace_tail.py` reads it
as it grows. Each line: {"t": seconds since the epoch, "kind": "click" | "api" | "event" | "toast" | "page-error" |
"console" | "dialog" | ..., ...}. Long values are cut (`MAX_TEXT`), so a trace stays readable; binary answers (audio,
covers) are logged by their type and size only.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

MAX_TEXT = 4000  # characters of one request or answer body kept in the trace
MAX_ITEMS = 40  # items of one list kept (the rest counted)
QUIET_PATHS = ("/api/trace", "/api/events")  # the trace's own calls, and the event socket (logged as events)

_lock = threading.Lock()


def path() -> Path | None:
    p = os.environ.get("LIBMN_TRACE", "").strip()
    return Path(p).expanduser() if p else None


def enabled() -> bool:
    return path() is not None


def shrink(value: Any, depth: int = 0) -> Any:
    """`value` cut down for the trace: long strings and lists shortened, deep nesting summarised."""
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + f"… (+{len(value) - MAX_TEXT} chars)"
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        return {str(k): shrink(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        out = [shrink(v, depth + 1) for v in items[:MAX_ITEMS]]
        if len(items) > MAX_ITEMS:
            out.append(f"… (+{len(items) - MAX_ITEMS} more)")
        return out
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def write(kind: str, **fields) -> None:
    """Append one line to the trace (nothing when tracing is off). Never raises: a trace mustn't break the app."""
    p = path()
    if p is None:
        return
    try:
        line = json.dumps({"t": round(time.time(), 3), "kind": kind, **shrink(fields)}, ensure_ascii=False, default=str)
        with _lock:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:  # a trace never breaks what it traces
        pass


def body_text(raw: bytes, content_type: str) -> Any:
    """A request's or answer's body as the trace keeps it: JSON parsed, text as text, anything else by its size."""
    if not raw:
        return None
    if "json" in content_type:
        try:
            return json.loads(raw)
        except ValueError:
            pass
    if content_type.startswith("text/") or "json" in content_type:
        return raw.decode("utf-8", "replace")
    return f"<{content_type or 'binary'}: {len(raw)} bytes>"
