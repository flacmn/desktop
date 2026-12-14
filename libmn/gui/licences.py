"""What ships in the app and under which licence, for Settings › About › Licences. The list follows THIRD-PARTY-NOTICES.md; a licence's full text is offered only when its file is here:
the app's own (LICENSE, NOTICE, THIRD-PARTY-NOTICES.md) in a source checkout or the bundle's root, the tools' in
`bin/` (packaging/tools/build_macos.sh, fetch_windows.ps1 put them there), the fonts' beside them in static/fonts."""

from __future__ import annotations

import sys
from pathlib import Path

from .. import binaries

STATIC = Path(__file__).resolve().parent / "static"
ROOT = Path(__file__).resolve().parents[2]  # a source checkout's root

# (id of its text, where it's looked for, file name)
TEXTS = {
    "apache": ("root", "LICENSE"),
    "notice": ("root", "NOTICE"),
    "third-party": ("root", "THIRD-PARTY-NOTICES.md"),
    "flac": ("bin", "FLAC-LICENSE.txt"),
    "libflac": ("bin", "LIBFLAC-LICENSE.txt"),
    "ffmpeg": ("bin", "FFMPEG-LICENSE.txt"),
    "lame": ("bin", "LAME-LICENSE.txt"),
    "heros": ("fonts", "GUST-FONT-LICENSE.txt"),
    "plex": ("fonts", "IBM-PLEX-OFL.txt"),
}

# what ships, its licence, and the ids of its texts (THIRD-PARTY-NOTICES.md: change the two together)
PARTS = [
    ("flacmn desktop", "Apache-2.0", ["apache", "notice", "third-party"]),
    ("flac", "GPL-2.0-or-later; libFLAC BSD-3-Clause", ["flac", "libflac"]),
    ("FFmpeg (built LGPL-only)", "LGPL-2.1-or-later", ["ffmpeg"]),
    ("LAME (in FFmpeg on macOS)", "LGPL-2.0-or-later", ["lame"]),
    ("TeX Gyre Heros", "GUST Font License", ["heros"]),
    ("IBM Plex Mono", "SIL Open Font License 1.1", ["plex"]),
    ("Python", "PSF-2.0", []),
    ("PyInstaller bootloader", "GPL-2.0-or-later with the bootloader exception", []),
    ("numpy, scipy", "BSD-3-Clause", []),
    ("FastAPI, Starlette, pydantic, uvicorn", "MIT, BSD-3-Clause", []),
    (
        "uvloop, httptools, websockets, watchfiles, python-dotenv, PyYAML, opentelemetry-api",
        "MIT, BSD-3-Clause, Apache-2.0",
        [],
    ),
    ("pywebview, bottle, proxy-tools", "BSD-3-Clause, MIT", []),
    ("requests, urllib3, idna, charset-normalizer", "Apache-2.0, MIT, BSD-3-Clause", []),
    ("certifi", "MPL-2.0", []),
    ("Pillow", "MIT-CMU", []),
    ("platformdirs, tinytag", "MIT", []),
    ("zeroconf", "LGPL-2.1-or-later (a separate, replaceable package)", []),
    ("sounddevice, cffi, PortAudio", "MIT", []),
]


def _dirs(where: str) -> list:
    if where == "bin":
        return binaries.bundled_dirs()
    if where == "fonts":
        return [STATIC / "fonts"]
    dirs = [ROOT]
    if getattr(sys, "_MEIPASS", None):
        dirs.insert(0, Path(sys._MEIPASS))
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
    return dirs


def path(text_id: str) -> Path | None:
    """The file holding a licence's full text, or None when it isn't here (only the ids in TEXTS: no paths asked)."""
    if text_id not in TEXTS:
        return None
    where, name = TEXTS[text_id]
    for d in _dirs(where):
        p = Path(d) / name
        if p.is_file():
            return p
    return None


def listing() -> list:
    """Every part that ships, with the texts that are here to read ({id, name}: the file's name)."""
    out = []
    for name, licence, ids in PARTS:
        texts = [{"id": i, "name": TEXTS[i][1]} for i in ids if path(i)]
        out.append({"name": name, "licence": licence, "texts": texts})
    return out
