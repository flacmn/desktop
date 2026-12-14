"""Raspberry Pi OS Lite (64-bit) for a deck's card: found in Raspberry Pi's own list (the one Raspberry Pi Imager
reads), downloaded once, checked against its SHA-256, unpacked and checked again, and kept in the app's cache for the
next card. A newer release replaces it. Offline, the one already kept is used.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
from pathlib import Path
from collections.abc import Callable

from .. import paths
from ..events import check

OS_LIST = "https://downloads.raspberrypi.com/os_list_imagingutility_v4.json"
LATEST = "https://downloads.raspberrypi.com/raspios_lite_arm64_latest"
WANT = "raspios_lite_arm64"
CHUNK = 1 << 20


def folder() -> Path:
    d = paths.cache_dir() / "deck"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _walk(items):
    for it in items or []:
        if isinstance(it, dict):
            yield it
            yield from _walk(it.get("subitems"))


def pick(os_list: dict) -> dict | None:
    """The newest Raspberry Pi OS Lite (64-bit) in Raspberry Pi's list."""
    found = [
        it
        for it in _walk(os_list.get("os_list"))
        if WANT in str(it.get("url", "")) and it.get("url", "").endswith(".xz")
    ]
    if not found:
        return None
    it = max(found, key=lambda x: str(x.get("release_date", "")))
    return {
        "url": it["url"],
        "name": it.get("name", "Raspberry Pi OS Lite (64-bit)"),
        "release": str(it.get("release_date", "")),
        "download_sha256": str(it.get("image_download_sha256", "")),
        "download_size": int(it.get("image_download_size") or 0),
        "extract_sha256": str(it.get("extract_sha256", "")),
        "extract_size": int(it.get("extract_size") or 0),
        "init_format": str(it.get("init_format", "")),
    }


def latest(session=None) -> dict:
    """What to download, from Raspberry Pi's list (or the stable "latest" link and its .sha256 if the list can't be read)."""
    import requests

    s = session or requests.Session()
    try:
        r = s.get(OS_LIST, timeout=20)
        r.raise_for_status()
        info = pick(r.json())
        if info:
            return info
    except (requests.RequestException, ValueError):
        pass
    r = s.head(LATEST, allow_redirects=True, timeout=20)
    r.raise_for_status()
    url = r.url
    sha = s.get(url + ".sha256", timeout=20)
    sha.raise_for_status()
    m = re.search(r"\b[0-9a-f]{64}\b", sha.text)
    date = re.search(r"(\d{4}-\d{2}-\d{2})", url)
    return {
        "url": url,
        "name": "Raspberry Pi OS Lite (64-bit)",
        "release": date.group(1) if date else "",
        "download_sha256": m.group(0) if m else "",
        "download_size": int(r.headers.get("content-length") or 0),
        "extract_sha256": "",
        "extract_size": 0,
        "init_format": "",
    }


def _stem(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"\.img\.xz$|\.xz$", "", name)


def kept() -> dict | None:
    """The image already downloaded and checked, if any."""
    for marker in sorted(folder().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        img = marker.with_suffix(".img")
        if img.is_file() and img.stat().st_size == info.get("size"):
            return {**info, "path": str(img)}
    return None


def ensure(
    progress: Callable[[dict], None] = lambda e: None,
    cancelled: Callable[[], bool] = lambda: False,
    session=None,
    source: dict | None = None,
) -> dict:
    """The newest image, downloaded and checked if it isn't kept already. Returns its info with "path"."""
    if os.environ.get("LIBMN_DECK_IMAGE"):  # a local .img, to try the rest without downloading
        p = Path(os.environ["LIBMN_DECK_IMAGE"]).expanduser()
        return {"path": str(p), "name": p.name, "release": "", "size": p.stat().st_size}
    import requests

    s = session or requests.Session()
    have = kept()
    try:
        info = source or latest(s)
    except requests.RequestException:
        if have:
            return have
        raise RuntimeError("couldn't reach raspberrypi.com to download Raspberry Pi OS: check the internet") from None
    stem = _stem(info["url"])
    if have and Path(have["path"]).stem == stem:
        return have
    d = folder()
    xz, img, marker = d / (stem + ".img.xz"), d / (stem + ".img"), d / (stem + ".json")

    # download, resuming a part left by an earlier try; the hash covers what's there already
    part = xz.with_name(xz.name + ".part")
    h = hashlib.sha256()
    done = part.stat().st_size if part.exists() else 0
    if done:
        with open(part, "rb") as f:
            while block := f.read(CHUNK):
                h.update(block)
    headers = {"Range": f"bytes={done}-"} if done else {}
    with s.get(info["url"], stream=True, timeout=30, headers=headers) as r:
        if r.status_code == 416:  # the part is already whole
            pass
        else:
            r.raise_for_status()
            if done and r.status_code != 206:  # the server started over
                done, h = 0, hashlib.sha256()
            total = done + int(r.headers.get("content-length") or 0) or info.get("download_size") or 0
            with open(part, "ab" if done else "wb") as f:
                for block in r.iter_content(CHUNK):
                    check(cancelled)
                    f.write(block)
                    h.update(block)
                    done += len(block)
                    progress({"stage": "download", "done": done, "total": total})
    if info.get("download_sha256") and h.hexdigest() != info["download_sha256"]:
        part.unlink(missing_ok=True)
        raise RuntimeError("the download of Raspberry Pi OS was damaged (its checksum didn't match): try again")
    os.replace(part, xz)

    # unpack, checking the result too
    h, out, size = hashlib.sha256(), img.with_name(img.name + ".part"), info.get("extract_size") or 0
    dec, n = lzma.LZMADecompressor(), 0
    with open(xz, "rb") as src, open(out, "wb") as dst:
        while block := src.read(CHUNK):
            check(cancelled)
            data = dec.decompress(block, CHUNK * 16)
            while True:
                dst.write(data)
                h.update(data)
                n += len(data)
                if dec.eof or dec.needs_input:
                    break
                data = dec.decompress(b"", CHUNK * 16)
            progress({"stage": "unpack", "done": n, "total": size})
    if info.get("extract_sha256") and h.hexdigest() != info["extract_sha256"]:
        out.unlink(missing_ok=True)
        raise RuntimeError("Raspberry Pi OS didn't unpack as it should (its checksum didn't match): try again")
    os.replace(out, img)
    xz.unlink(missing_ok=True)
    marker.write_text(json.dumps({**info, "size": n, "sha256": h.hexdigest()}, indent=2), encoding="utf-8")
    for old in d.iterdir():  # one image kept: the older ones go
        if old.stem.split(".")[0] != stem.split(".")[0] and old.suffix in (".img", ".json", ".xz", ".part"):
            old.unlink(missing_ok=True)
    return {**info, "size": n, "path": str(img)}
