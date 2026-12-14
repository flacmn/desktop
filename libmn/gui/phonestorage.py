"""How much space each paired phone says it has (POST /phone/routes "storage"), so Send to phone can mark a size
that won't fit. Kept per phone in the data folder."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .. import paths

_lock = threading.Lock()


def _file() -> Path:
    return paths.data_dir() / "phone_storage.json"


def _load() -> dict:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def report_storage(device: str, storage: dict) -> dict:
    """Keep a phone's {"free", "total"} bytes; returns them, or {} when the report is unusable."""
    try:
        st = {"free": max(0, int(storage.get("free") or 0)), "total": max(0, int(storage.get("total") or 0))}
    except (TypeError, ValueError, AttributeError):
        return {}
    if not st["free"]:
        return {}
    with _lock:
        data = _load()
        data[str(device)[:40]] = {**st, "reported_at": time.time()}
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, f)
    return st


def storage_of(device: str = "") -> dict:
    """The space a phone reported ({"free", "total", "reported_at"}, or {}); with no device, the phone that reported
    last."""
    data = _load()
    if not device and data:
        device = max(data, key=lambda name: data[name].get("reported_at", 0))
    return data.get(str(device)[:40], {}) if device else {}
