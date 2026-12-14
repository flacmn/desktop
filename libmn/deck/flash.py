"""Set up a deck: the steps behind Settings › flacmn deck, as one job.

    1. the deck bundle (flacmn-pi, packed by its tools/make_bundle.py), found by bundle()
    2. Raspberry Pi OS Lite, downloaded and checked once (images.ensure)
    3. the deck's first start added to its boot partition (card.customise, in memory)
    4. the card written and read back (writer.write), after the guard has passed it again (cards.find)

What the deck does with it on its first start is flacmn-pi's docs/sd-card.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from collections.abc import Callable

from .. import binaries, paths
from . import cards, images, writer
from .card import DeckOptions, MODELS, Overlay, customise

SOURCE = Path(__file__).resolve().parents[2]  # a source checkout's root
NAME = "flacmn-deck.tar.gz"


def bundle_path() -> Path | None:
    """Where the deck bundle is: $LIBMN_DECK_BUNDLE, the packaged app's copy, packaging/deck/ in a source checkout,
    or one built from a flacmn-pi checkout beside this one."""
    if os.environ.get("LIBMN_DECK_BUNDLE"):
        return Path(os.environ["LIBMN_DECK_BUNDLE"]).expanduser()
    base = getattr(sys, "_MEIPASS", None)
    for p in ([Path(base) / "deck" / NAME] if base else []) + [SOURCE / "packaging" / "deck" / NAME]:
        if p.is_file():
            return p
    pi = SOURCE.parent / "flacmn-pi"
    if (pi / "tools" / "make_bundle.py").is_file():
        out = paths.cache_dir() / "deck" / NAME
        r = subprocess.run(
            [sys.executable, str(pi / "tools" / "make_bundle.py"), "-o", str(out)],
            capture_output=True,
            **binaries.NO_WINDOW,
        )
        if r.returncode == 0 and out.is_file():
            return out
    return None


def bundle_info(path: Path | None) -> dict | None:
    if not path or not path.is_file():
        return None
    try:
        with tarfile.open(path, "r:gz") as tar:
            f = tar.extractfile("BUNDLE.json")
            return json.loads(f.read()) if f else {}
    except (OSError, tarfile.TarError, ValueError, KeyError):
        return None


def ssh_key() -> str:
    """This computer's SSH public key, for "Sign in from this computer (SSH)", or ""."""
    for name in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub"):
        p = Path.home() / ".ssh" / name
        try:
            key = p.read_text(encoding="utf-8").strip().splitlines()[0]
            if key:
                return key
        except (OSError, IndexError):
            continue
    return ""


def country() -> str:
    """The country this computer is set to, as a guess for the Wi-Fi's."""
    import locale

    for value in (os.environ.get("LC_ALL"), os.environ.get("LANG"), locale.getlocale()[0]):
        if value and "_" in value:
            cc = value.split("_", 1)[1][:2].upper()
            if cc.isalpha() and len(cc) == 2:
                return cc
    if sys.platform == "darwin":
        try:
            r = subprocess.run(
                ["defaults", "read", "-g", "AppleLocale"],
                capture_output=True,
                text=True,
                timeout=5,
                **binaries.NO_WINDOW,
            )
            if "_" in r.stdout:
                return r.stdout.strip().split("_", 1)[1][:2].upper()
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def timezone() -> str:
    try:
        link = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return ""


def info(library=None) -> dict:
    """What Set up a deck shows before anything is chosen."""
    b = bundle_path()
    return {
        "supported": cards.supported(),
        "cards": [c.to_dict() for c in cards.cards(library)] if cards.supported() else [],
        "bundle": bundle_info(b),
        "image": images.kept(),
        "models": [{"id": k, "label": v} for k, v in MODELS.items()],
        "defaults": {
            "hostname": "flacmn",
            "model": "deck",
            "wifi_country": country(),
            "ssh_available": bool(ssh_key()),
        },
    }


def flash(
    card_id: str,
    values: dict,
    library=None,
    progress: Callable[[dict], None] = lambda e: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> dict:
    opts = DeckOptions.from_dict({**values, "ssh_key": ssh_key() if values.get("ssh") else "", "timezone": timezone()})
    card = cards.find(card_id, library)
    if card.why_not:
        raise ValueError(f"{card.title} can't be written: {card.why_not}")
    b = bundle_path()
    if not b:
        raise RuntimeError("this copy of flacmn has no Deck to put on the card")
    bundle = b.read_bytes()
    progress({"stage": "download", "done": 0, "total": 0})
    img = images.ensure(progress, cancelled)
    if img["size"] > card.size:
        raise ValueError(f"{card.title} is too small for Raspberry Pi OS ({img['size'] / 1e9:.1f} GB)")
    progress({"stage": "prepare"})
    image = Overlay(img["path"])
    try:
        made = customise(image, opts, bundle)
        card = cards.find(card_id, library)  # the guard once more, against the card as it is now
        if card.why_not:
            raise ValueError(f"{card.title} can't be written: {card.why_not}")
        result = writer.write(card, image, progress, cancelled)
    finally:
        image.close()
    return {
        **result,
        "card": card.title,
        "hostname": opts.hostname,
        "model": opts.model,
        "os": {k: img.get(k) for k in ("name", "release")},
        "deck": bundle_info(b),
        "cmdline": made["cmdline"],
    }
