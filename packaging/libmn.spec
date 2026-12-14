# PyInstaller spec for the libmn desktop app (macOS .app and Windows folder build).
#   pyinstaller packaging/libmn.spec --noconfirm
# Expects the external tools in packaging/bin/ (flac, ffmpeg; .exe on Windows; on a Mac also
# flacmn-syscapture, from packaging/macos/syscapture/build.sh): see packaging/README.md.
# They end up in <bundle>/bin, where libmn.binaries looks first.

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
BIN = ROOT / "packaging" / "bin"
VERSION = "0.1.0"

tools = [(str(p), "bin") for p in sorted(BIN.glob("*")) if p.is_file() and p.name != ".gitkeep"] if BIN.is_dir() else []
if not tools:
    print("WARNING: packaging/bin is empty; the app will look for flac/ffmpeg on PATH", file=sys.stderr)

datas = [
    (str(ROOT / "libmn" / "gui" / "static"), "libmn/gui/static"),
    (str(ROOT / "libmn" / "connectionslab" / "static"), "libmn/connectionslab/static"),
]
# Settings › About shows these in full (libmn/gui/licences.py looks in the bundle's root)
datas += [(str(ROOT / n), ".") for n in ("LICENSE", "NOTICE", "THIRD-PARTY-NOTICES.md")]
# Set up a deck's flacmn deck bundle (flacmn-pi's tools/make_bundle.py -> packaging/deck/; packaging/README.md)
DECK = ROOT / "packaging" / "deck" / "flacmn-deck.tar.gz"
if DECK.is_file():
    datas.append((str(DECK), "deck"))
else:
    print("WARNING: packaging/deck/flacmn-deck.tar.gz is missing; Set up a deck will say it has no deck to write",
          file=sys.stderr)
hidden = (collect_submodules("uvicorn") + collect_submodules("libmn", filter=lambda m: not m.startswith("libmn.cli")) + collect_submodules("zeroconf") + ["ifaddr", "sounddevice"] +
          collect_submodules("tinytag") +
          ["webview.platforms.edgechromium" if sys.platform == "win32" else "webview.platforms.cocoa"])

a = Analysis(
    [str(ROOT / "packaging" / "launch.py")],
    pathex=[str(ROOT)],
    binaries=tools,
    datas=datas,
    hiddenimports=hidden,
    optimize=2,   # no docstrings or asserts in the bytecode: about -2.5 MB
    excludes=["tkinter", "pytest", "IPython", "numpy.tests", "scipy.tests", "PyQt5", "PyQt6", "PySide6",
              # only reached by code the app never runs: matplotlib by the CLI's spectrogram pictures and scipy's plot
              # helpers; watchfiles by uvicorn's --reload; yaml by YAML log configs and numpy's show_config; setuptools
              # by cffi when it compiles. About 30 MB.
              "matplotlib", "mpl_toolkits", "watchfiles", "yaml", "setuptools",
              # the command line and Album search are never reached from the window (packaging/launch.py)
              "pydoc_data",
              # Pillow's AVIF codec and Tk bridge: covers are JPEG and PNG, and there is no Tk (-3.1 MB)
              "PIL._avif", "PIL.AvifImagePlugin", "PIL._imagingtk", "PIL.ImageTk"],
    noarchive=False,
)
pyz = PYZ(a.pure)
icon_win = ROOT / "packaging" / "icons" / "libmn.ico"
icon_mac = ROOT / "packaging" / "icons" / "libmn.icns"

# strip symbols from the bundled binaries on macOS only (about -39 MB, mostly libpython's; PyInstaller advises against
# it on Windows). PyInstaller re-signs (ad hoc) after stripping; release.yml checks the signature with codesign.
STRIP = sys.platform == "darwin"

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="libmn",
    console=False,
    icon=str(icon_win) if sys.platform == "win32" and icon_win.exists() else None,
    target_arch=None,
    strip=STRIP,
)
if sys.platform == "darwin":                     # sounddevice ships Windows' PortAudio DLLs too (1.8 MB)
    a.datas = [d for d in a.datas if "portaudio-binaries" not in d[0]]
coll = COLLECT(exe, a.binaries, a.datas, strip=STRIP, name="libmn")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="flacmn library.app",
        icon=str(icon_mac) if icon_mac.exists() else None,
        bundle_identifier="com.spcmn.libmn",
        version=VERSION,
        info_plist={
            "CFBundleName": "flacmn library",
            "CFBundleDisplayName": "flacmn library",
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            # Send to phone: the phone finds this Mac over Bonjour, which macOS asks the user to allow once
            "NSLocalNetworkUsageDescription": "flacmn uses your local network so the flacmn app on your phone can find "
                                              "this Mac and copy the albums you send to it.",
            "NSBonjourServices": ["_flacmn._tcp"],
            # Add music records from audio inputs, and from this Mac's own sound (Screen & System Audio Recording)
            "NSMicrophoneUsageDescription": "flacmn listens to flacmn deck's test tones to tune it to your room, and records records and tapes from your audio inputs. Room recordings go to your deck only.",
            "NSAudioCaptureUsageDescription": "flacmn records the sound this Mac plays, when you choose This Mac's sound.",
        },
    )
