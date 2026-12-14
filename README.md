# flacmn™ desktop

See, check and fix a music library. Every album with its format and quality, what a player such as Volumio, Plex or
Jellyfin would trip over, and the tools to put it right: tags, covers, names, folders. Send albums to your phone,
a flacmn deck, a CD or a folder.

- **Library:** albums, artists and playlists, with playback, a search that reads every tag, and Edit tags (by hand or
  from a MusicBrainz release, reviewed before anything is written).
- **Health check:** find damaged files, wrong formats, missing songs and duplicates.
- **Audio quality:** optional and off by default. When enabled, it flags padded audio and lossless files made from a compressed source.
- **Add music:** import albums from a folder or ZIP, and rip and check CDs.
- **Send:** to flacmn on the phone, to a flacmn deck's SD card, to a CD, or to a folder, each file checked after it
  arrives.
- **Connections:** your albums as a map, linked by the people who made them.

Run Connections on its own with `.venv/bin/libmn-connections`.

How each part works is in the app, under Settings › Documentation.

## Install

Installers for macOS and Windows bundle `flac` and `ffmpeg`. To run from a checkout (Python 3.10 or later):

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[gui,dev]"
.venv/bin/python -m libmn.gui          # the app (--browser for a browser tab)
.venv/bin/python -m libmn scan ~/Music # every album and its problems, without the app
```

Playback and the spectrum need `flac` and `ffmpeg` on the PATH.

## Build and test

```bash
.venv/bin/python -m unittest discover -s tests -t .
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The installers are built with PyInstaller: see [packaging/README.md](packaging/README.md). The UI is plain HTML,
CSS and JS in `libmn/gui/static/`, with no build step.

## Licence

Apache License 2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)): use, change, build and sell it. The names flacmn™, flacmn
deck™ and the mn mark are specmn studio's trademarks, which the licence doesn't grant: a fork that is shared or sold
takes its own name and icon ([TRADEMARKS.md](TRADEMARKS.md)). Third-party parts and their licences are in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
