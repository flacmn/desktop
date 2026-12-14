"""A music folder with every kind of mess a real one collects, for the robustness tests (tests/test_messy_library.py).

`build(root)` writes it and returns the album folders it made, by case. The audio is real (a short tone through flac
and ffmpeg), so the cases that should read cleanly do.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2, TRCK

from tests.helpers import can_symlink, encode_flac, ffmpeg_convert, long_paths_ok, tone_wav

_AUDIO: dict = {}


def audio(kind: str) -> bytes:
    """A second of tone as "flac", "mp3", "m4a" (AAC) or "wav" bytes."""
    if not _AUDIO:
        wav = tone_wav(44100)
        _AUDIO["wav"] = wav
        _AUDIO["flac"] = encode_flac(wav)
        _AUDIO["mp3"] = ffmpeg_convert(wav, "wav", ["-c:a", "libmp3lame", "-b:a", "128k"], "mp3")
        with tempfile.TemporaryDirectory() as tmp:  # MP4 can't be written to a pipe: it seeks back
            src, dst = Path(tmp) / "in.wav", Path(tmp) / "out.m4a"
            src.write_bytes(wav)
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "quiet", "-i", str(src), "-c:a", "aac", "-b:a", "128k", str(dst)],
                check=True,
            )
            _AUDIO["m4a"] = dst.read_bytes()
    return _AUDIO[kind]


def flac(path: Path, **tags) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio("flac"))
    if tags:
        f = FLAC(path)
        for k, v in tags.items():
            f[k] = v
        f.save()
    return path


def mp3(path: Path, frames=()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio("mp3"))
    if frames:
        tags = ID3()
        for frame in frames:
            tags.add(frame)
        tags.save(path, v2_version=3)
    return path


def image(size: tuple, fmt: str = "JPEG") -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, (200, 80, 40)).save(buf, fmt)
    return buf.getvalue()


def huge_png(px: int = 20000) -> bytes:
    """A PNG header claiming px x px (more pixels than Pillow opens without a DecompressionBombError), in a few KB."""
    import struct
    import zlib

    raw = zlib.compress(b"\x00" * (px * 3 + 1) * 4)  # four real rows; a reader that only wants the size stops early
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", px, px, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", raw)
        + chunk(b"IEND", b"")
    )


def build(root: Path) -> dict:
    root = Path(root)
    made: dict = {}

    def album(case: str, rel: str) -> Path:
        made[case] = rel
        return root / rel

    # a clean album, to be sure the mess around it doesn't spoil it
    a = album("clean", "Clean Artist/Clean Album (2001)")
    for i in (1, 2):
        flac(
            a / f"{i:02d} Song {i}.flac",
            TITLE=f"Song {i}",
            ARTIST="Clean Artist",
            ALBUMARTIST="Clean Artist",
            ALBUM="Clean Album",
            TRACKNUMBER=str(i),
            DATE="2001",
        )
    (a / "cover.jpg").write_bytes(image((600, 600)))

    # tags: none at all, empty, garbled numbers, mixed encodings
    a = album("no_tags", "No Tags/Bare Album")
    for i in (1, 2):
        flac(a / f"{i:02d}.flac")
    a = album("empty_tags", "Empty Tags/Blank Album")
    for i in (1, 2):
        flac(a / f"{i:02d}.flac", TITLE="", ARTIST="", ALBUM="", TRACKNUMBER="", DATE="")
    a = album("garbled_tags", "Garbled/Garbled Album")
    flac(
        a / "01.flac",
        TITLE="One",
        ALBUM="Garbled Album",
        TRACKNUMBER="one",
        TRACKTOTAL="ten",
        DISCNUMBER="A/B",
        DISCTOTAL="two",
        DATE="sometime",
    )
    flac(
        a / "02.flac", TITLE="Two\x00\x01", ALBUM="Garbled Album", TRACKNUMBER="2/x", TOTALTRACKS="?", DATE="2001-99-99"
    )
    a = album("mixed_encodings", "Mixed Encodings/Café")
    flac(a / "01.flac", TITLE="Déjà vu", ARTIST="Beyoncé", ALBUMARTIST="Beyoncé", ALBUM="Café", TRACKNUMBER="1")
    # an ID3v2.3 frame marked Latin-1 whose bytes are really UTF-8 (what many old taggers wrote): "DÃ©jÃ  vu"
    mp3(
        a / "02.mp3",
        [
            TIT2(encoding=0, text="Déjà vu 2".encode().decode("latin-1")),
            TPE1(encoding=0, text="Beyoncé".encode().decode("latin-1")),
            TPE2(encoding=0, text="Beyoncé".encode().decode("latin-1")),
            TALB(encoding=0, text="Café".encode().decode("latin-1")),
            TRCK(encoding=0, text="2"),
        ],
    )

    # file names: emoji, very long, decomposed accents (NFD, as macOS writes them)
    a = album("emoji_names", "🎸 Emoji/Album 💿")
    flac(a / "01 🎵 Song.flac", TITLE="🎵 Song", ALBUM="Album 💿", TRACKNUMBER="1")
    if long_paths_ok():  # about 470 characters: Windows needs LongPathsEnabled for it
        a = album("long_names", "Long/" + "L" * 200)
        flac(a / ("01 " + "x" * 240 + ".flac"), TITLE="Long", ALBUM="Long", TRACKNUMBER="1")
    a = album("nfd_names", "Nfd/Café")
    flac(a / "01 Café.flac", TITLE="Café", ALBUM="Café", TRACKNUMBER="1")

    # broken audio: zero bytes, truncated, random bytes, in every format
    a = album("broken_audio", "Broken/Broken Album")
    flac(a / "01 good.flac", TITLE="Good", ALBUM="Broken Album", TRACKNUMBER="1")
    for ext in ("flac", "mp3", "wav", "m4a"):
        (a / f"02 zero.{ext}").write_bytes(b"")
        (a / f"03 truncated.{ext}").write_bytes(audio(ext)[:200])
        (a / f"04 corrupt.{ext}").write_bytes(os.urandom(4096))

    # the wrong extension: MP3 named .flac, FLAC named .mp3, text named .flac
    a = album("wrong_extension", "Wrong/Wrong Ext")
    (a / "01 really mp3.flac").parent.mkdir(parents=True, exist_ok=True)
    (a / "01 really mp3.flac").write_bytes(audio("mp3"))
    (a / "02 really flac.mp3").write_bytes(audio("flac"))
    (a / "03 notes.flac").write_text("this is not music\n")

    # junk beside the songs
    a = album("junk", "Junk/Junk Album")
    flac(a / "01 song.flac", TITLE="Song", ALBUM="Junk Album", TRACKNUMBER="1")
    (a / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1" + os.urandom(64))
    (a / "._01 song.flac").write_bytes(b"\x00\x05\x16\x07" + os.urandom(60))
    (a / "Thumbs.db").write_bytes(os.urandom(64))
    (a / "desktop.ini").write_text("[.ShellClassInfo]\n")
    (a / "01 song.flac.part").write_bytes(os.urandom(64))
    (root / ".DS_Store").write_bytes(os.urandom(32))
    (root / "._Junk").write_bytes(os.urandom(32))
    (root / ".Spotlight-V100").mkdir(exist_ok=True)
    flac(root / ".Trashes" / "501" / "old.flac", TITLE="Deleted")

    # deeply nested, loose files, discs
    deep = "Deep/" + "/".join(f"level{i}" for i in range(15))
    a = album("deep", deep)
    flac(a / "01.flac", TITLE="Deep", ALBUM="Deep Album", TRACKNUMBER="1")
    made["loose"] = "."
    flac(root / "Loose Song.flac", TITLE="Loose", ARTIST="Loose Artist", ALBUM="Loose Album")
    mp3(root / "another loose.mp3")
    a = album("discs", "Disc Artist/Two Discs")
    for d, folder in ((1, "CD1"), (2, "Disc 2")):
        for i in (1, 2):
            flac(
                a / folder / f"{i:02d}.flac",
                TITLE=f"D{d}T{i}",
                ALBUM="Two Discs",
                ALBUMARTIST="Disc Artist",
                TRACKNUMBER=str(i),
                DISCNUMBER=str(d),
                DISCTOTAL="2",
            )

    # symlinks: to an album outside, a loop, a dangling link, a song that links to itself
    # (Windows: only with Developer Mode or as an administrator)
    if can_symlink():
        outside = root.parent / (root.name + "-outside") / "Linked Album"
        flac(outside / "01.flac", TITLE="Linked", ALBUM="Linked Album", TRACKNUMBER="1")
        a = album("symlinks", "Links/Links Album")
        flac(a / "01.flac", TITLE="Real", ALBUM="Links Album", TRACKNUMBER="1")
        os.symlink(outside, root / "Links" / "Linked Album")
        os.symlink("..", a / "loop")
        os.symlink(a / "missing.flac", a / "02 dangling.flac")
        os.symlink("03 self.flac", a / "03 self.flac")
        os.symlink(a / "01.flac", a / "04 alias.flac")

    # covers: huge (more pixels than Pillow allows), broken bytes, zero bytes, embedded garbage
    a = album("huge_cover", "Covers/Huge Cover")
    flac(a / "01.flac", TITLE="Huge", ALBUM="Huge Cover", TRACKNUMBER="1")
    (a / "cover.png").write_bytes(huge_png())
    a = album("broken_cover", "Covers/Broken Cover")
    flac(a / "01.flac", TITLE="Broken", ALBUM="Broken Cover", TRACKNUMBER="1")
    (a / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + os.urandom(500))
    a = album("empty_cover", "Covers/Empty Cover")
    flac(a / "01.flac", TITLE="Empty", ALBUM="Empty Cover", TRACKNUMBER="1")
    (a / "folder.jpg").write_bytes(b"")
    a = album("embedded_garbage", "Covers/Embedded Garbage")
    p = flac(a / "01.flac", TITLE="Garbage", ALBUM="Embedded Garbage", TRACKNUMBER="1")
    from mutagen.flac import Picture

    f = FLAC(p)
    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", os.urandom(300)
    f.add_picture(pic)
    f.save()

    # permissions: an unreadable song, an unreadable album folder, an unreadable cover
    a = album("unreadable_file", "Perms/Locked Song")
    flac(a / "01.flac", TITLE="Open", ALBUM="Locked Song", TRACKNUMBER="1")
    locked = flac(a / "02.flac", TITLE="Locked", ALBUM="Locked Song", TRACKNUMBER="2")
    (a / "cover.jpg").write_bytes(image((600, 600)))
    os.chmod(locked, 0)
    os.chmod(a / "cover.jpg", 0)
    a = album("unreadable_folder", "Perms/Locked Folder")
    flac(a / "01.flac", TITLE="Hidden", ALBUM="Locked Folder", TRACKNUMBER="1")
    os.chmod(a, 0)

    # one album spread across two folders, and several albums in one folder
    for rel, n in (("Spread/Spread Album", 1), ("Spread/Spread Album (bonus)", 2)):
        album(f"spread_{n}", rel)
        flac(
            root / rel / f"{n:02d}.flac",
            TITLE=f"S{n}",
            ARTIST="Spread",
            ALBUMARTIST="Spread",
            ALBUM="Spread Album",
            TRACKNUMBER=str(n),
        )
    a = album("many_in_one", "Downloads")
    for i, (artist, name) in enumerate((("A", "First"), ("A", "First"), ("B", "Second"), ("C", "Third")), 1):
        flac(a / f"{i:02d}.flac", TITLE=f"T{i}", ARTIST=artist, ALBUMARTIST=artist, ALBUM=name, TRACKNUMBER="1")
    return made


def unlock(root: Path) -> None:
    """Give back the permissions build() took away, so the folder can be deleted."""
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            try:
                os.chmod(os.path.join(dirpath, n), 0o755, follow_symlinks=False)
            except (OSError, NotImplementedError):
                pass
    locked = Path(root) / "Perms" / "Locked Folder"
    if locked.exists():
        os.chmod(locked, 0o755)
