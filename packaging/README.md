# Building the desktop app

The app is the `libmn.gui` package (a local FastAPI server plus a pywebview window), frozen with PyInstaller.
External tools (`flac`, `ffmpeg`) ship inside the bundle in `bin/`, where `libmn/binaries.py` looks first.

## Run from source

```bash
python -m pip install -e ".[gui,dev]"
python -m libmn.gui              # window
python -m libmn.gui --browser    # in your browser instead (easier for UI work: dev tools, reload)
python -m libmn scan ~/Music     # the command line
```

`flac` and `ffmpeg` must be on PATH, or in `packaging/bin` (where the fetch/build scripts put them), or `$LIBMN_BIN`.
On a Mac, `bash packaging/macos/dev_setup.sh` makes the venv, installs flac and ffmpeg (Homebrew), runs the tests and
opens the app (`--app` also builds `dist/libmn.app`).

The UI is plain HTML/CSS/JS in `libmn/gui/static/` (no build step). A checkout keeps its settings in
`~/.config/libmn/config.json` (shared with the CLI) and its caches next to the code (`.library-index/`, `.cache/`;
both git-ignored).

## Set up a deck (the flacmn deck bundle)

Settings › flacmn deck writes a deck's SD card: Raspberry Pi OS Lite (downloaded from raspberrypi.com when it's
written) plus the deck itself, a bundle packed from the flacmn-pi repo. Before building an installer, pack it beside
the spec, which takes it into the app:

```bash
python ../flacmn-pi/tools/make_bundle.py -o packaging/deck/flacmn-deck.tar.gz
```

From source no step is needed: with a flacmn-pi checkout beside this one, the app packs a bundle itself
(`libmn/deck/flash.py`, `bundle_path`). To try the whole flow without a card or a download:
`LIBMN_DECK_CARD=/tmp/card.img LIBMN_DECK_IMAGE=some-raspios.img python -m libmn.gui --browser`.

## Build an installer locally

**Windows**

```powershell
powershell -ExecutionPolicy Bypass -File packaging\tools\fetch_windows.ps1   # flac + LGPL ffmpeg -> packaging\bin
pyinstaller packaging\libmn.spec --noconfirm                              # -> dist\libmn\libmn.exe
& "C:\Program Files (x86)\Inno Setup 6\iscc.exe" packaging\windows\libmn.iss  # -> dist\libmn-0.1.0-windows-x64-setup.exe
```

**macOS** (needs Xcode command line tools and cmake; build on each architecture you ship)

```bash
bash packaging/tools/build_macos.sh          # static flac + minimal LGPL ffmpeg (with LAME) + flacmn-syscapture -> packaging/bin
pyinstaller packaging/libmn.spec --noconfirm
bash packaging/macos/sign.sh                 # this Mac's developer certificate, so permissions survive rebuilds
bash packaging/macos/make_dmg.sh 0.1.0       # -> dist/libmn-0.1.0-macos-arm64.dmg
```

## Releases

`.github/workflows/release.yml` does all of the above on GitHub's runners when a `v*` tag is pushed and attaches a
Windows installer plus Apple Silicon and Intel disk images to a draft release. The builds are unsigned until the signing accounts exist (planned for the first paid launch):
Windows SmartScreen and macOS Gatekeeper ask once on first launch (the release notes say how). Signing needs an
Apple Developer ID (notarization) and a Windows code-signing certificate; both slot into the workflow later.

## Licences of the bundled tools

- flac: the `flac` program is GPL-2.0-or-later (`FLAC-LICENSE.txt`); libFLAC inside it is Xiph.Org's BSD-style
  licence (`LIBFLAC-LICENSE.txt`). It ships as a separate program, which is fine beside an Apache-2.0 app, and its
  source is attached to every release (release.yml). metaflac isn't shipped: the app doesn't use it.
- FFmpeg: built LGPL-only (no `--enable-gpl`; both build scripts refuse a GPL build). On Windows it is BtbN's static
  LGPL build; on macOS a minimal one built from the official source. `SOURCES.txt` records the exact downloads and
  their SHA-256 sums; the macOS build's FFmpeg and LAME sources are attached to every release. Send to phone uses Apple's AAC encoder from macOS (AudioToolbox), so no AAC encoder is shipped.
- LAME (MP3 for Send to phone): LGPL (`LAME-LICENSE.txt`), linked into the macOS ffmpeg.
- Font: TeX Gyre Heros (free Helvetica clone, unmodified), GUST Font License / LPPL 1.3c. It lives in
  `libmn/gui/static/fonts/` with its licence and is packaged with the rest of the UI. Helvetica Neue itself is not
  bundled: its licence does not allow redistribution in an app.

## Known follow-ups

- The Windows ffmpeg is BtbN's general-purpose build (~130 MB). A minimal build like the macOS one would cut the
  installer by ~100 MB.
- The Windows FFmpeg is BtbN's LGPL build; its exact source isn't attached to releases yet (the macOS one is). Build
  the Windows FFmpeg from the same tarball as macOS, or attach the source of the BtbN tag used.
