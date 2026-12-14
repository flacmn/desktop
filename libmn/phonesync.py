"""Keeping the phone in step (the flacmn-mobile repo's docs/receive-from-desktop.md, "Keeping the phone in step").

- OnPhone: the albums this computer has put on the phone ("On my phone"), each with its format and its folder on the
  phone; the phone folders to take off it; and what each phone last said it has. on-phone.json in the data folder.
- Plays: the songs played on the phone, against this library's own files. plays.json in the data folder.
- merge_tracks: a playlist edited on the phone, put back together with the songs only this computer has.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from . import paths

_lock = threading.Lock()


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


class OnPhone:
    """{"albums": {folder: {"format", "dir"}}, "remove": [phone dir], "have": {device: [{"dir", "size"}]},
    "removed_seen": {device: [phone dir]}}"""

    def __init__(self, path: Path | None = None):
        self.path = path or (paths.data_dir() / "on-phone.json")

    def _change(self, fn):
        with _lock:
            data = _read(self.path)
            data.setdefault("albums", {})
            data.setdefault("remove", [])
            data.setdefault("have", {})
            out = fn(data)
            _write(self.path, data)
            return out

    def albums(self) -> dict:
        """folder -> {"format", "dir"} ("dir" is empty until the album has been made)."""
        return dict(_read(self.path).get("albums", {}))

    def removals(self) -> list:
        return list(_read(self.path).get("remove", []))

    def have(self) -> dict:
        """device -> {dir: size}, as each phone last reported."""
        return {
            d: {a["dir"]: int(a.get("size", 0)) for a in albums if isinstance(a, dict) and "dir" in a}
            for d, albums in _read(self.path).get("have", {}).items()
        }

    def add(self, formats: dict) -> None:
        """Put albums on the phone (folder -> format), or change the format of ones already on it."""

        def go(data):
            for folder, fmt in formats.items():
                was = data["albums"].get(folder, {})
                data["albums"][folder] = {"format": fmt, "dir": was.get("dir", "") if was.get("format") == fmt else ""}
                if was.get("dir") and was.get("format") != fmt:
                    data["remove"].append(was["dir"])  # the old format's folder comes off the phone
            data["remove"] = list(dict.fromkeys(data["remove"]))

        self._change(go)

    def made(self, folder: str, phone_dir: str) -> None:
        """The album has been made: its folder on the phone, which is then not one to remove. An album whose folder on
        the phone changed (its title fixed in Edit tags, or a second copy in the library giving it a year) has its old
        folder taken off, so it never shows twice; one taken off the phone meanwhile stays off."""

        def go(data):
            album = data["albums"].get(folder)
            if album is None:
                return
            old = album.get("dir") or ""
            if old and old.casefold() != phone_dir.casefold():  # the phone's folders ignore case
                data["remove"].append(old)
            album["dir"] = phone_dir
            data["remove"] = list(dict.fromkeys(d for d in data["remove"] if d.casefold() != phone_dir.casefold()))

        self._change(go)

    def taken_off(self, device: str, removed: list, held: list) -> list:
        """The albums (library folders) a phone says were taken off on it, to drop from On my phone. The phone repeats
        each for 30 days, so each is heard once per phone, and never while the phone holds that folder again: an album
        sent again after it was removed on the phone isn't dropped again by the same old report."""
        removed = {str(d) for d in removed}
        held = {str(d) for d in held}

        def go(data):
            seen = data.setdefault("removed_seen", {})
            new = removed - set(seen.get(device, [])) - held
            seen[device] = sorted(removed - held)
            return [f for f, v in data["albums"].items() if v.get("dir") in new]

        return self._change(go)

    def drop(self, folders: list) -> list:
        """Take albums off the phone; returns their phone folders, now listed for the phone to remove."""

        def go(data):
            gone = [data["albums"].pop(f)["dir"] for f in folders if f in data["albums"]]
            data["remove"] = list(dict.fromkeys(data["remove"] + [d for d in gone if d]))
            return gone

        return self._change(go)

    def set_have(self, device: str, albums: list) -> None:
        """What a phone has. A folder to remove that no phone has any more is done with."""
        clean = [
            {"dir": str(a["dir"]), "size": int(a.get("size", 0))}
            for a in albums
            if isinstance(a, dict) and isinstance(a.get("dir"), str)
        ]

        def go(data):
            data["have"][device] = clean
            held = {a["dir"] for albums in data["have"].values() for a in albums}
            data["remove"] = [d for d in data["remove"] if d in held]

        self._change(go)


class Plays:
    """{"plays": [[track, at, device]]}: track relative to the music folder, at in seconds since 1970."""

    KEEP = 20000

    def __init__(self, path: Path | None = None):
        self.path = path or (paths.data_dir() / "plays.json")

    def all(self) -> list:
        return [tuple(p) for p in _read(self.path).get("plays", []) if isinstance(p, list) and len(p) == 3]

    def add(self, device: str, plays: list) -> int:
        """Keep these (track, at) plays; those already kept are ignored. Returns how many were new."""
        with _lock:
            data = _read(self.path)
            have = [tuple(p) for p in data.get("plays", []) if isinstance(p, list) and len(p) == 3]
            seen = {(t, at) for t, at, _ in have}
            new = [(t, int(at), device) for t, at in plays if (t, int(at)) not in seen]
            new = list(dict.fromkeys(new))
            if new:
                kept = sorted(have + new, key=lambda p: p[1])[-self.KEEP :]
                _write(self.path, {"version": 1, "plays": [list(p) for p in kept]})
            return len(new)

    def by_album(self) -> dict:
        """album folder -> plays, for Most listened."""
        out: dict = {}
        for track, _, _ in self.all():
            folder = track.rsplit("/", 1)[0] if "/" in track else ""
            out[folder] = out.get(folder, 0) + 1
        return out


def merge_tracks(desktop: list, from_phone: list, on_phone: set) -> list:
    """A playlist as the phone has it now (`from_phone`, only songs that are on the phone), with the songs only this
    computer has (`desktop` songs not in `on_phone`) kept, each after the song it followed here."""
    out = list(from_phone)
    pos = 0  # where the next computer-only song goes: after the last one placed
    for t in desktop:
        if t in on_phone:
            if t in out:
                pos = out.index(t) + 1
        else:
            out.insert(pos, t)
            pos += 1
    return out
