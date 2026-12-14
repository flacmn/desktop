# Third-party notices

flacmn™ desktop is specmn studio's open code under the Apache License 2.0 (see [LICENSE](LICENSE) and
[TRADEMARKS.md](TRADEMARKS.md)). It ships with the components below, each under its own licence. Nothing in flacmn
desktop's licence limits what these licences allow. Re-check this list
against `tests/test_licences.py` (which walks what is actually installed) before each release. Planning notes, not
legal advice.

## Separate programs in the app's `bin/` folder

| Program | Licence | Notes |
|---|---|---|
| flac | GPL-2.0-or-later (the program); libFLAC: BSD-3-Clause (Xiph.Org) | licences in `bin/`; source attached to each release |
| FFmpeg (built LGPL-only) | LGPL-2.1-or-later | licence in `bin/`; source attached to each release (macOS) |
| LAME (inside FFmpeg on macOS) | LGPL-2.0-or-later | licence in `bin/`; source attached to each release |

## Python packages bundled by PyInstaller

| Package | Licence |
|---|---|
| Python | PSF-2.0 |
| PyInstaller bootloader | GPL-2.0-or-later with the bootloader exception (any licence allowed for the app) |
| numpy | BSD-3-Clause (and bundled 0BSD, MIT, Zlib, CC0 parts) |
| scipy | BSD-3-Clause |
| requests, urllib3, idna, charset-normalizer | Apache-2.0, MIT, BSD-3-Clause, MIT |
| certifi | MPL-2.0 (unmodified) |
| platformdirs | MIT |
| Pillow | MIT-CMU |
| tinytag | MIT |
| FastAPI, Starlette, pydantic, pydantic-core, anyio, annotated-types, typing-extensions, typing-inspection, annotated-doc | MIT, BSD-3-Clause, MIT, MIT, MIT, MIT, PSF-2.0, MIT, MIT |
| uvicorn, h11, click | BSD-3-Clause, MIT, BSD-3-Clause |
| uvicorn[standard]'s extras: uvloop, httptools, websockets, watchfiles, python-dotenv, PyYAML | MIT or Apache-2.0, MIT, BSD-3-Clause, MIT, BSD-3-Clause, MIT |
| opentelemetry-api | Apache-2.0 |
| pywebview, bottle, proxy-tools (and pyobjc on macOS, pythonnet on Windows) | BSD-3-Clause, MIT, MIT (MIT, MIT) |
| zeroconf, ifaddr | LGPL-2.1-or-later (kept a separate, replaceable package), MIT |
| sounddevice, cffi, pycparser, PortAudio | MIT, MIT-0, BSD-3-Clause, MIT |

## Used but not bundled

| Item | Licence | Notes |
|---|---|---|
| Microsoft Edge WebView2 (Windows) | Microsoft's runtime terms | the window's web view, installed on the computer; pywebview uses it |
| Raspberry Pi OS Lite | the licences of its packages (mostly GPL and other open source) | downloaded by Set up a Deck and written to the card; not part of this app |

## Online services the app asks

| Service | Used for | Data licence |
|---|---|---|
| MusicBrainz | matching albums, credits | CC0 (core data) |
| Cover Art Archive | album covers | each image belongs to its owner |
| CUETools DB | checking CD rips | the database's own terms |
| ListenBrainz | ranking albums in Connections | CC0 |
| Wikipedia search | a name opened in the browser from Connections; nothing is fetched | text under CC BY-SA |

## Fonts and data

| Item | Licence |
|---|---|
| TeX Gyre Heros (`libmn/gui/static/fonts/`) | GUST Font License (LPPL 1.3c), with its licence file |
| IBM Plex Mono (`libmn/gui/static/fonts/`) | SIL Open Font License 1.1, with its licence file |
| MusicBrainz core data (looked up, not shipped) | CC0 |
| minimp3 by lieff, its MP3 filterbank and tables ported into `libmn/mp3_grid.py` (github.com/lieff/minimp3) | CC0 1.0 |

mutagen (GPL-2.0-or-later) is a development dependency only, used by the tests to cross-check `libmn/tagfile.py`. It
is excluded from the build (`packaging/libmn.spec`) and nothing in the app imports it.
