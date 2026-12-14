"""The GUI's settings, kept in the same config file as the CLI's (under a "gui" key; the library folder is shared)."""

from __future__ import annotations

import json
import os
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path

from .. import paths


NOT_SET = (
    "opened",
    "library_volume",
    "library_volume_path",
    "past_libraries",
    "also_read",
)  # kept by the app itself, not by the settings form
# Send Music, Playlists and the deck are always shown: their switches are gone and these keys stay true, whatever a
# settings file saved before says (it saved every key, so a choice made can't be told from the old default)
ALWAYS_ON = ("send_to_phone", "show_playlists", "show_deck")


@dataclass
class Settings:
    library: str = ""  # the music folder (a local folder, a USB drive or a mounted Volumio share)
    cd_offset: int = 0  # the CD drive's read offset in samples (from the published drive list)
    send_to_phone: bool = True  # Send Music in the top bar: always
    show_playlists: bool = True  # Playlists in the top bar: always
    show_deck: bool = True  # the deck in Settings and Send Music: always
    quality_check: bool = (
        False  # Scan audio also checks quality: upscaled from 16-bit, made from an MP3, AAC or Vorbis file
    )
    appearance: str = "system"  # light or dark mode: "system" (as the Mac is), "light" or "dark"
    import_source: str = ""  # the folder or zip last looked at in Add music › Files: there again next time
    inbox_watch: str = ""  # was the Inbox's watched folder; kept as a music folder seen
    sort_names: bool = True  # Organize files names the songs it moves "01 - Title.flac" from their tags
    folder_layout: str = "album-year"  # how album folders are named (naming.FOLDERS): Artist/Album (Year), the default
    song_layout: str = "nn-title"  # how songs are named (naming.SONGS): "01 - Title", the default
    mark_singles: bool = False  # Organize files and Merge add " [Single]"/" [EP]" by RELEASETYPE (filing always does)
    custom_tags: list = field(default_factory=list)  # Settings › Custom tags: [{"name", "key", "options"}]
    # (customtags.py; owner, 2026-12-09)
    opened: list = field(default_factory=list)  # album folders opened on their own, newest first (not set via update)
    library_volume: str = ""  # the music folder's drive (volumes.volume_of), so it is found again at a
    library_volume_path: str = ""  #   new mount point; and where on that drive it is (neither set via update)
    past_libraries: list = field(default_factory=list)  # music folders chosen before, newest first: Set up a deck
    # never erases a disk holding one (not set via update)
    also_read: list = field(default_factory=list)  # Settings › Music folders' "Also read" folders (folders.py):
    # [{"id", "path", "volume", "volume_path"}] (not set via update)

    @classmethod
    def load(cls) -> Settings:
        data = _read()
        gui = data.get("gui", {}) if isinstance(data.get("gui"), dict) else {}
        defaults = {f.name: (f.default if f.default_factory is MISSING else f.default_factory()) for f in fields(cls)}
        ok = lambda k, v: type(v) is type(defaults[k]) or (isinstance(defaults[k], float) and type(v) is int)
        s = cls(**{k: v for k, v in gui.items() if k in defaults and ok(k, v)})  # a value of the wrong type
        # (null, "30") keeps the default
        for k in ALWAYS_ON:
            setattr(s, k, True)
        from .. import customtags

        s.custom_tags = customtags.clean(s.custom_tags) or []
        if not s.library:
            s.library = os.environ.get("LIBMN_LIBRARY") or data.get("library") or ""
        return s

    def save(self) -> None:
        data = _read()
        data["gui"] = asdict(self)
        if self.library:
            data["library"] = self.library  # the CLI picks the same library up
        path = paths.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def update(self, values: dict) -> list:
        """Apply the known keys of `values` (type-checked against the defaults); returns the rejected keys."""
        rejected = []
        types = {f.name: type(f.default) for f in fields(self) if f.name not in NOT_SET}
        for k, v in values.items():
            if k in ALWAYS_ON:
                continue  # accepted and left on: no switch sends it any more
            if k == "custom_tags":  # a list: checked, named and cleaned by customtags
                from .. import customtags

                cleaned = customtags.clean(v)
                if cleaned is None:
                    rejected.append(k)
                else:
                    self.custom_tags = cleaned
                continue
            t = types.get(k)
            if t is float and isinstance(v, int) and not isinstance(v, bool):
                v = float(v)
            if t is None or (t is int and isinstance(v, bool)) or not isinstance(v, t):
                rejected.append(k)
                continue
            setattr(self, k, v)
        return rejected

    def music_folders(self) -> list:
        """The music folder now (or "" when none), then every one chosen before and the folders music came in from."""
        rest = (
            [a.get("path", "") for a in self.added_folders()]
            + self.past_libraries
            + [self.inbox_watch, self.import_source]
        )
        return [self.library] + [p for p in dict.fromkeys(rest) if p and p != self.library]

    def added_folders(self) -> list:
        """The "Also read" folders, each {"id", "path", "volume", "volume_path"}; a damaged entry is left out."""
        return [
            a
            for a in self.also_read
            if isinstance(a, dict) and isinstance(a.get("id"), str) and isinstance(a.get("path"), str) and a["path"]
        ]

    @property
    def library_path(self):
        return Path(self.library).expanduser() if self.library else None

    def to_dict(self) -> dict:
        return asdict(self)


def _read() -> dict:
    try:
        data = json.loads(paths.config_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
