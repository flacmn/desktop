"""Write a synthetic, messy music folder to try Organize files (Health check › Organize files) and Health check on.

    .venv/bin/python tools/make_test_library.py [folder]      (default ~/Desktop/1Music/flacmn-test-library)

Every artist and album is invented. The audio is real (an 8-second chord with a little noise, made by ffmpeg), in
every format the app reads and some it doesn't, so quality checks see what they would on real files: CD quality,
real hi-res (content above 22 kHz), fake hi-res (a CD upsampled), fake lossless (an MP3 saved as FLAC), lossy.

The mess is the kind a real music folder collects: songs loose in the music folder, a Downloads folder of mixed
albums, "Artist - Album [FLAC]" folders, Artist/Year/Album and Genre/.../Album nesting, an album split between the
library and Incoming, two copies of one album (FLAC and MP3), disc folders, compilations, placeholder folder names
with good tags, untagged songs in folders that say nothing, zips and unfinished downloads, WMA/DSD/DRM/MIDI, a wrong
extension, a truncated file, and the Finder's and Windows' junk.

The folder gets a MANIFEST.md (each case, and what Organize should do with it) and a manifest.json. It refuses to
write over a folder it didn't make (no `.flacmn-test-library` marker in it). Needs ffmpeg and Pillow.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

MARKER = ".flacmn-test-library"
SECONDS = 8

# format -> (extension, ffmpeg output args, sample rate, label)
FORMATS = {
    "flac16": (".flac", ["-c:a", "flac", "-sample_fmt", "s16"], 44100, "FLAC 16/44.1"),
    "flac24": (".flac", ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"], 96000, "FLAC 24/96"),
    "flac24_fake": (
        ".flac",
        ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
        96000,
        "FLAC 24/96 upsampled from 44.1 (fake hi-res)",
    ),
    "flac_from_mp3": (
        ".flac",
        ["-c:a", "flac", "-sample_fmt", "s16"],
        44100,
        "FLAC made from a 128k MP3 (fake lossless)",
    ),
    "alac": (".m4a", ["-c:a", "alac", "-sample_fmt", "s16p"], 44100, "ALAC 16/44.1"),
    "aac": (".m4a", ["-c:a", "aac", "-b:a", "256k"], 44100, "AAC 256k"),
    "mp3_320": (".mp3", ["-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3"], 44100, "MP3 320k"),
    "mp3_v0": (".mp3", ["-c:a", "libmp3lame", "-q:a", "0", "-id3v2_version", "3"], 44100, "MP3 V0"),
    "mp3_128": (".mp3", ["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3"], 44100, "MP3 128k"),
    "ogg": (".ogg", ["-c:a", "libvorbis", "-q:a", "6"], 44100, "Ogg Vorbis q6"),
    "opus": (".opus", ["-c:a", "libopus", "-b:a", "160k"], 48000, "Opus 160k"),
    "wv": (".wv", ["-c:a", "wavpack"], 44100, "WavPack 16/44.1"),
    "aiff": (".aiff", ["-c:a", "pcm_s16be", "-write_id3v2", "1"], 44100, "AIFF 16/44.1"),
    "wav": (".wav", ["-c:a", "pcm_s16le"], 44100, "WAV 16/44.1"),
    "wma": (".wma", ["-c:a", "wmav2", "-b:a", "192k"], 44100, "WMA 192k"),
}

NOTES = [261.63, 293.66, 329.63, 349.23, 392.00, 440.00, 493.88, 523.25]


def run(args: list) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True)


class Maker:
    def __init__(self, root: Path, tmp: Path):
        self.root, self.tmp = root, tmp
        self.cases: list = []
        self._n = 0

    # ---- audio --------------------------------------------------------------------------------------------------------

    def _source(self, fmt: str) -> Path:
        """A WAV of a chord for the next song (each song its own chord), at the rate the format needs."""
        self._n += 1
        f = NOTES[self._n % len(NOTES)] * (1 + (self._n // len(NOTES)) % 2)
        rate = FORMATS[fmt][2]
        hires = fmt == "flac24"
        gen_rate = 44100 if fmt in ("flac24_fake",) else rate
        expr = f"0.22*sin(2*PI*{f}*t)+0.16*sin(2*PI*{f * 1.26}*t)+0.12*sin(2*PI*{f * 1.5}*t)" + (
            "+0.02*sin(2*PI*31000*t)" if hires else ""
        )
        out = self.tmp / f"src{self._n}.wav"
        filt = (
            f"aevalsrc='{expr}':s={gen_rate}:d={SECONDS}[a];anoisesrc=c=white:a=0.015:r={gen_rate}:d={SECONDS}[n];"
            f"[a][n]amix=inputs=2:normalize=0,afade=t=in:d=0.3,afade=t=out:st={SECONDS - 0.6}:d=0.6"
            + (f",aresample={rate}" if gen_rate != rate else "")
            + ",aformat=channel_layouts=stereo[o]"
        )
        run(
            [
                "-filter_complex",
                filt,
                "-map",
                "[o]",
                "-c:a",
                "pcm_s24le" if hires or fmt == "flac24_fake" else "pcm_s16le",
                str(out),
            ]
        )
        if fmt == "flac_from_mp3":
            mp3 = self.tmp / f"src{self._n}.mp3"
            run(["-i", str(out), "-c:a", "libmp3lame", "-b:a", "128k", str(mp3)])
            run(["-i", str(mp3), "-c:a", "pcm_s16le", str(out)])
        return out

    def song(self, rel: str, fmt: str, tags: dict | None = None, cover: Path | None = None) -> Path:
        dst = self.root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        src = self._source(fmt)
        meta = []
        for k, v in (tags or {}).items():
            meta += ["-metadata", f"{k}={v}"]
        args = ["-i", str(src)]
        if cover is not None and dst.suffix in (".flac", ".mp3", ".m4a"):
            args += ["-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic"]
        else:
            args += ["-map", "0:a"]
        out = dst if dst.suffix == FORMATS[fmt][0] else self.tmp / f"out{self._n}{FORMATS[fmt][0]}"
        run(args + FORMATS[fmt][1] + meta + [str(out)])
        if out != dst:  # written under its real extension, then given the wrong one
            shutil.move(out, dst)
        return dst

    def album(
        self,
        folder: str,
        fmt: str,
        titles: list,
        *,
        artist: str = "",
        album: str = "",
        year: str = "",
        albumartist: str = "",
        first: int = 1,
        disc: int = 0,
        discs: int = 0,
        name: str = "{n:02d} {t}",
        tagged: bool = True,
        cover: Path | None = None,
        artists: list | None = None,
        extra: dict | None = None,
    ):
        out = []
        for i, t in enumerate(titles):
            n = first + i
            tags = {}
            if tagged:
                tags = {"title": t, "artist": (artists[i] if artists else artist), "album": album, "track": str(n)}
                if albumartist:
                    tags["album_artist"] = albumartist
                if year:
                    tags["date"] = year
                if disc:
                    tags["disc"] = f"{disc}/{discs}" if discs else str(disc)
                tags.update(extra or {})
                tags = {k: v for k, v in tags.items() if v}
            ext = FORMATS[fmt][0]
            out.append(self.song(f"{folder}/{name.format(n=n, t=t)}{ext}", fmt, tags, cover))
        return out

    # ---- other files --------------------------------------------------------------------------------------------------

    def cover(self, rel: str, hue: int, size: int = 600, fmt: str = "JPEG") -> Path:
        from PIL import Image, ImageDraw

        dst = self.root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (size, size))
        d = ImageDraw.Draw(img)
        import colorsys

        for y in range(size):
            r, g, b = colorsys.hsv_to_rgb(hue / 360, 0.55, 0.35 + 0.55 * y / size)
            d.line([(0, y), (size, y)], fill=(int(r * 255), int(g * 255), int(b * 255)))
        d.ellipse([size * 0.3, size * 0.3, size * 0.7, size * 0.7], outline=(245, 240, 230), width=max(2, size // 100))
        img.save(dst, fmt, quality=88)
        return dst

    def file(self, rel: str, data: bytes | str) -> Path:
        dst = self.root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        (dst.write_text if isinstance(data, str) else dst.write_bytes)(data)
        return dst

    def case(self, cid: str, title: str, where: list, expect: str, area: str = "Organize") -> None:
        self.cases.append({"id": cid, "area": area, "title": title, "where": where, "expect": expect})


def build(m: Maker) -> None:
    junk = lambda rel: m.file(rel, b"\x00\x00\x00\x01Bud1" + os.urandom(48))

    # ---- A: already in the layout (<Artist>/<Album>): the Albums tab lists these ----------------------------------------
    c = m.cover("Marlow Fen/Glass Harbour (2014)/cover.jpg", 200)
    m.album(
        "Marlow Fen/Glass Harbour (2014)",
        "flac16",
        ["Breakwater", "Salt Lines", "Glass Harbour", "Pilot Light"],
        artist="Marlow Fen",
        albumartist="Marlow Fen",
        album="Glass Harbour",
        year="2014",
        name="{n:02d} - {t}",
    )
    m.case(
        "A1",
        "Tidy album, CD-quality FLAC, cover.jpg (tracks 5-7 are loose elsewhere)",
        ["Marlow Fen/Glass Harbour (2014)"],
        "Listed in Albums. Organize leaves it alone; tracks 5-7 (B1) join it.",
    )

    c = m.cover("Opaline Drift/Night Ferries (2019)/folder.jpg", 260, 1400)
    m.album(
        "Opaline Drift/Night Ferries (2019)",
        "flac24",
        ["Embarkation", "Lamps on the Water", "Crossing", "Dawn Quay"],
        artist="Opaline Drift",
        albumartist="Opaline Drift",
        album="Night Ferries",
        year="2019",
        cover=c,
    )
    m.case(
        "A2",
        "Tidy real hi-res album (24/96 with content above 22 kHz), folder.jpg + embedded cover",
        ["Opaline Drift/Night Ferries (2019)"],
        "Listed; Hi-res, not flagged as fake. Its MP3 copy (B17) is a double.",
        "Albums / Health check",
    )

    m.cover("The Lantern Choir/Paper Moons/Front.png", 40, 800, "PNG")
    m.album(
        "The Lantern Choir/Paper Moons",
        "alac",
        ["Paper Moons", "Ember Hymn", "Low Tide Psalm"],
        artist="The Lantern Choir",
        albumartist="The Lantern Choir",
        album="Paper Moons",
        name="{n} {t}",
    )
    m.case(
        "A3",
        "Tidy ALAC album, no year in folder or tags, cover named Front.png",
        ["The Lantern Choir/Paper Moons"],
        "Listed (the year isn't needed); Lossless; cover found.",
        "Albums",
    )

    m.cover("Kestrel & Vine/Low Country (2008)/AlbumArt_{9A1C2B3D-0000-1111-2222-333344445555}_Large.jpg", 100)
    m.cover("Kestrel & Vine/Low Country (2008)/AlbumArtSmall.jpg", 100, 200)
    m.album(
        "Kestrel & Vine/Low Country (2008)",
        "mp3_320",
        ["Dry Creek", "Low Country", "Porch Light"],
        artist="Kestrel & Vine",
        albumartist="Kestrel & Vine",
        album="Low Country",
        year="2008",
    )
    m.file("Kestrel & Vine/Low Country (2008)/desktop.ini", "[.ShellClassInfo]\r\nIconResource=folder.ico\r\n")
    m.file("Kestrel & Vine/Low Country (2008)/Thumbs.db", os.urandom(512))
    m.case(
        "A4",
        "Tidy MP3 320 album with Windows Media Player art names, desktop.ini, Thumbs.db",
        ["Kestrel & Vine/Low Country (2008)"],
        "Listed; Lossy; an ampersand in the artist folder is fine.",
        "Albums",
    )

    m.cover("Harbour Static/Signals (2011)/cover.jpg", 330)
    m.album(
        "Harbour Static/Signals (2011)/CD1",
        "flac16",
        ["Carrier", "Shortwave"],
        artist="Harbour Static",
        albumartist="Harbour Static",
        album="Signals",
        year="2011",
        disc=1,
        discs=2,
    )
    m.album(
        "Harbour Static/Signals (2011)/CD2",
        "flac16",
        ["Longwave", "Sign Off"],
        artist="Harbour Static",
        albumartist="Harbour Static",
        album="Signals",
        year="2011",
        disc=2,
        discs=2,
    )
    m.file("Harbour Static/Signals (2011)/CD1/Signals CD1.cue", 'PERFORMER "Harbour Static"\nTITLE "Signals"\n')
    m.file("Harbour Static/Signals (2011)/CD1/Signals CD1.log", "Exact Audio Copy V1.6\n\nUsed drive  : TEST\n")
    m.case(
        "A5",
        "Tidy two-disc album in CD1/CD2 folders, cue and rip log",
        ["Harbour Static/Signals (2011)"],
        "Listed as one album of 4 songs; disc folders allowed.",
        "Albums",
    )

    m.album(
        "Fennimore Grey/Blue Hours (2010)",
        "flac16",
        ["First Light", "Blue Hour", "Slow Weather"],
        artist="Fennimore Grey",
        albumartist="Fennimore Grey",
        album="Blue Hours",
        year="2010",
        name="{n:02d}. {t}",
    )
    m.case(
        "A6",
        "First half of an album (tracks 1-3); the rest is in Incoming (B9)",
        ["Fennimore Grey/Blue Hours (2010)"],
        "Listed; Health check may say tracks are missing. B9's tracks 4-6 join it.",
    )

    m.album(
        "Ottoline Park/Songs for Rain (2005)",
        "flac16",
        ["Gutter Song", "Umbrella"],
        artist="Ottoline Park",
        albumartist="Ottoline Park",
        album="Songs for Rain",
        year="2005",
    )
    m.album(
        "Ottoline Park/Songs for Rain (2005)",
        "mp3_v0",
        ["Puddles", "After the Storm"],
        first=3,
        artist="Ottoline Park",
        albumartist="Ottoline Park",
        album="Songs for Rain",
        year="2005",
    )
    m.case(
        "A7",
        "One album, half FLAC and half MP3",
        ["Ottoline Park/Songs for Rain (2005)"],
        "Listed; quality should say mixed (not Lossless).",
        "Health check",
    )

    nfd = lambda s: unicodedata.normalize("NFD", s)
    m.album(
        nfd("Søren Vale/Østerbro Nætter (2020)"),
        "opus",
        ["Søndag", "Kærlighed på Broen", "Nattog"],
        artist="Søren Vale",
        albumartist="Søren Vale",
        album="Østerbro Nætter",
        year="2020",
        name=nfd("{n:02d} {t}"),
    )
    m.case(
        "A8",
        "Opus album with accented names, written decomposed (NFD) as macOS does",
        ["Søren Vale/Østerbro Nætter (2020)"],
        "Listed once (not twice); names shown correctly.",
        "Albums",
    )

    m.album(
        "Wren Atlas/Hollow Sun (2015)",
        "flac_from_mp3",
        ["Hollow Sun", "Kiln", "Dust Choir"],
        artist="Wren Atlas",
        albumartist="Wren Atlas",
        album="Hollow Sun",
        year="2015",
    )
    p = m.root / "Wren Atlas/Hollow Sun (2015)/03 Dust Choir.flac"
    p.write_bytes(p.read_bytes()[: p.stat().st_size // 3])
    m.case(
        "A9",
        "FLAC made from a 128k MP3 (fake lossless); track 3 cut off a third of the way",
        ["Wren Atlas/Hollow Sun (2015)"],
        "Health check flags the lossy source and the damaged file.",
        "Health check",
    )

    m.album(
        "Vesper Lane/Static Bloom (2013)",
        "wv",
        ["Static Bloom", "Antenna", "Snowfield"],
        artist="Vesper Lane",
        albumartist="Vesper Lane",
        album="Static Bloom",
        year="2013",
    )
    m.case(
        "A10",
        "WavPack album (APEv2 tags)",
        ["Vesper Lane/Static Bloom (2013)"],
        "Listed; Lossless; tags read.",
        "Albums",
    )

    # ---- B: for Organize files ------------------------------------------------------------------------------------------
    m.album(
        ".",
        "flac16",
        ["Lighthouse", "Undertow"],
        first=5,
        artist="Marlow Fen",
        albumartist="Marlow Fen",
        album="Glass Harbour",
        year="2014",
        name="{n:02d} {t}",
    )
    m.album(
        ".",
        "flac16",
        ["Undertow (Demo)"],
        first=7,
        artist="MARLOW FEN",
        album="Glass Harbour (Deluxe Edition)",
        year="2014",
        name="{n:02d} {t}",
    )
    junk("._05 Lighthouse.flac")
    m.case(
        "B1",
        "Songs straight in the music folder, tagged for A1 (one as 'Glass Harbour (Deluxe Edition)' in capitals)",
        ["05 Lighthouse.flac", "06 Undertow.flac", "07 Undertow (Demo).flac"],
        "Sort automatically puts all three into Marlow Fen/Glass Harbour (2014), not a new Deluxe folder.",
    )

    m.song("track03.mp3", "mp3_128")
    m.song("New Recording 4.m4a", "aac")
    m.song("audio_2019-07-14.wav", "wav")
    m.case(
        "B2",
        "Untagged loose songs with meaningless names",
        ["track03.mp3", "New Recording 4.m4a", "audio_2019-07-14.wav"],
        "Not placed automatically: left for the owner to drag onto an album.",
    )

    f = "Ada Quill - Silver Thread (2017) [FLAC]"
    m.cover(f"{f}/cover.jpg", 300)
    m.album(f, "flac16", ["Needle", "Silver Thread", "Loom", "Unravel"], tagged=False, name="{n:02d} - {t}")
    m.file(f"{f}/Scans/booklet.pdf", b"%PDF-1.4\n% test booklet\n%%EOF\n")
    m.case(
        "B3",
        "Untagged FLAC album in an 'Artist - Album (Year) [FLAC]' folder, with cover and Scans/booklet.pdf",
        [f],
        "Placed by folder name as Ada Quill/Silver Thread (2017), without '[FLAC]' in the name; cover moves with it "
        "(check what happens to Scans/).",
    )

    d = "Downloads/Ada Quill - Silver Thread (2017) [MP3 V0]"
    m.album(
        d,
        "mp3_v0",
        ["Needle", "Silver Thread", "Loom", "Unravel"],
        artist="Ada Quill",
        albumartist="Ada Quill",
        album="Silver Thread",
        year="2017",
        name="{n:02d} {t}",
    )
    m.case(
        "B4",
        "An MP3 copy of B3 in Downloads, tagged",
        [d],
        "Kept apart as a double of B3 (the FLAC is the better copy); not merged into the same folder.",
    )

    m.album(
        "Downloads",
        "mp3_320",
        ["Orchard Lights", "Cider Press", "Windfall"],
        artist="Juniper Hale",
        albumartist="Juniper Hale",
        album="Orchard Lights",
        year="2022",
        name="Juniper Hale - {t}",
    )
    m.song(
        "Downloads/Kite Song.flac",
        "mp3_320",
        {"title": "Kite Song", "artist": "Juniper Hale", "album": "Paper Kite", "date": "2023", "track": "1"},
    )
    m.file("Downloads/Bramble_Coast-Tidewater-WEB-2021.zip", b"PK\x03\x04" + os.urandom(2048))
    m.file("Downloads/05 - Undertow.flac.part", os.urandom(4096))
    m.file("Downloads/Nightjar.mp3.crdownload", os.urandom(4096))
    m.case(
        "B5",
        "Downloads with loose tagged MP3s, an MP3 named .flac, a zip, two unfinished downloads",
        ["Downloads"],
        "MP3s go to Juniper Hale/Orchard Lights (2022) (joining B7's FLACs? see B7). Kite Song.flac is really an MP3: "
        "said so. Zip/.part/.crdownload under Can't be sorted. 'Downloads' never becomes an artist.",
    )

    m.album(
        "Northwind Saints/2003/Iron Lanterns",
        "flac16",
        ["Forge", "Iron Lanterns", "Ashfall"],
        artist="Northwind Saints",
        albumartist="Northwind Saints",
        album="Iron Lanterns",
        year="2003",
    )
    m.case(
        "B6",
        "Artist/Year/Album nesting",
        ["Northwind Saints/2003/Iron Lanterns"],
        "Moves to Northwind Saints/Iron Lanterns (2003); the empty 2003 folder is taken away.",
    )

    m.album(
        "Electronic/Ambient/Sela Moraine/Tidal Rooms (2018)",
        "ogg",
        ["Tidal Rooms", "Brine", "Moonpull"],
        artist="Sela Moraine",
        albumartist="Sela Moraine",
        album="Tidal Rooms",
        year="2018",
    )
    m.case(
        "B7",
        "Genre/Subgenre/Artist/Album nesting, Ogg Vorbis",
        ["Electronic"],
        "Moves to Sela Moraine/Tidal Rooms (2018); 'Electronic' is not an artist.",
    )

    m.album(
        "Juniper Hale",
        "flac16",
        ["Orchard Lights", "Cider Press", "Windfall"],
        artist="Juniper Hale",
        albumartist="Juniper Hale",
        album="Orchard Lights",
        year="2022",
        name="{n:02d} {t}",
    )
    m.case(
        "B8",
        "Artist folder with the songs loose in it (FLAC of the same album as B5's MP3s)",
        ["Juniper Hale"],
        "The FLACs go to Juniper Hale/Orchard Lights (2022); B5's MP3s are kept apart as a double.",
    )

    m.album(
        "Compilations/Late Night Radio, Vol. 2",
        "aac",
        ["Static Lullaby", "Two A.M.", "Callers", "Sign Off Song"],
        artists=["Harbour Static", "Opaline Drift", "Marlow Fen", "Ada Quill"],
        albumartist="Various Artists",
        album="Late Night Radio, Vol. 2",
        year="2016",
        extra={"compilation": "1"},
    )
    m.case(
        "B9",
        "Compilation, ALBUMARTIST=Various Artists, COMPILATION=1, AAC",
        ["Compilations/Late Night Radio, Vol. 2"],
        "One album: Various Artists/Late Night Radio, Vol. 2 (2016), not split by track artist.",
    )

    m.album(
        "Summer Mix 2016",
        "mp3_320",
        ["Heatwave", "Sunburn", "Lido"],
        artists=["Kestrel & Vine", "Juniper Hale", "Wren Atlas"],
        album="Summer Mix 2016",
        name="{n:02d} {t}",
    )
    m.case(
        "B10",
        "Compilation with no album artist (each song has its own artist)",
        ["Summer Mix 2016"],
        "Ideally one album; likely split into three one-song albums under each artist (a finding if so).",
    )

    m.album(
        "Incoming/Fennimore Grey - Blue Hours",
        "flac16",
        ["Slow Weather", "Late Bus", "Streetlamp", "Blue Again"],
        first=3,
        artist="Fennimore Grey",
        albumartist="Fennimore Grey",
        album="Blue Hours",
        year="2010",
        name="{n:02d}. {t}",
    )
    m.case(
        "B11",
        "The rest of A6 in Incoming (tracks 3-6; track 3 is a copy of one already there, same file name)",
        ["Incoming/Fennimore Grey - Blue Hours"],
        "Tracks 4-6 join Fennimore Grey/Blue Hours (2010); track 3 is a problem ('already has a file named'), "
        "never overwritten.",
    )

    m.album(
        "Unknown Artist/Unknown Album",
        "mp3_v0",
        ["What Now?", "Live / Unplugged: Encore"],
        artist="Rook & Sparrow",
        albumartist="Rook & Sparrow",
        album="What Now?: Live / Unplugged",
        year="2019",
        name="Track {n:02d}",
    )
    m.case(
        "B12",
        "Placeholder folders, good tags with characters folders can't hold (? : /)",
        ["Unknown Artist/Unknown Album"],
        "Tags win: Rook & Sparrow/What Now - Live - Unplugged (2019) or similar; 'Unknown Artist' isn't an artist.",
    )

    m.album("Misc/Tape 3", "wav", ["a", "b"], tagged=False, name="Tape 3 side {t}")
    m.case(
        "B13",
        "Untagged WAVs in a folder whose name says nothing",
        ["Misc/Tape 3"],
        "Not placed automatically ('Misc' isn't an artist).",
    )

    m.album(
        "iTunes Media/Music/Clara Beck/Westward",
        "alac",
        ["Westward", "Prairie Glass", "Homestead"],
        artist="Clara Beck",
        albumartist="Clara Beck",
        album="Westward",
        year="2012",
        name="{n:02d} {t}",
    )
    m.case(
        "B14",
        "Old iTunes Media/Music/Artist/Album layout, ALAC",
        ["iTunes Media"],
        "Moves to Clara Beck/Westward (2012). (Also check: does choosing iTunes Media/Music as the folder get offered?)",
    )

    live = "Harbour Static - Live at the Pier (2012)"
    m.cover(f"{live}/cover.jpg", 15)
    m.album(
        f"{live}/Disc 1",
        "flac16",
        ["Carrier (Live)", "Shortwave (Live)"],
        artist="Harbour Static",
        albumartist="Harbour Static",
        album="Live at the Pier",
        year="2012",
        disc=1,
        discs=2,
    )
    m.album(
        f"{live}/Disc 2",
        "flac16",
        ["Longwave (Live)", "Encore"],
        artist="Harbour Static",
        albumartist="Harbour Static",
        album="Live at the Pier",
        year="2012",
        disc=2,
        discs=2,
    )
    m.case(
        "B15",
        "Two-disc live album at the top, in Disc 1/Disc 2 folders",
        [live],
        "Moves to Harbour Static/Live at the Pier (2012) keeping Disc 1/Disc 2, cover with it; joins the existing "
        "Harbour Static artist.",
    )

    for d in (1, 2):
        m.album(
            f"Pale Meridian - Lowlands CD{d}",
            "flac16",
            ["Fen", "Dyke Road"] if d == 1 else ["Polder", "Sluice"],
            tagged=False,
            name="Track {n:02d}",
        )
    m.case(
        "B16",
        "One untagged album split into two top-level folders 'Artist - Album CD1' / 'CD2', same file names",
        ["Pale Meridian - Lowlands CD1", "Pale Meridian - Lowlands CD2"],
        "Ideally one album with CD1/CD2 kept; watch for the 'Track 01' name clash.",
    )

    m.album(
        "Opaline Drift - Night Ferries (MP3)",
        "mp3_v0",
        ["Embarkation", "Lamps on the Water", "Crossing", "Dawn Quay"],
        artist="Opaline Drift",
        albumartist="Opaline Drift",
        album="Night Ferries",
        year="2019",
        name="{n:02d} {t}",
    )
    m.case(
        "B17",
        "An MP3 copy of A2, already in the library in hi-res",
        ["Opaline Drift - Night Ferries (MP3)"],
        "Kept apart: noted as a double of Opaline Drift/Night Ferries (2019), not moved into it.",
    )

    m.album(
        "Halcyon Mills - Copper Sky [24-96 HD]",
        "flac24_fake",
        ["Copper Sky", "Verdigris", "Patina"],
        artist="Halcyon Mills",
        albumartist="Halcyon Mills",
        album="Copper Sky",
        year="2016",
        name="{n:02d} {t}",
    )
    m.case(
        "B18",
        "'24-96 HD' album that is really a CD upsampled (nothing above 22 kHz)",
        ["Halcyon Mills - Copper Sky [24-96 HD]"],
        "Moves to Halcyon Mills/Copper Sky (2016) without '[24-96 HD]'; Health check flags it as not real hi-res.",
    )

    m.album(
        "Dunmore Ash - Field Recordings",
        "aiff",
        ["Heron", "Peat Bog", "Curlew"],
        artist="Dunmore Ash",
        albumartist="Dunmore Ash",
        album="Field Recordings",
        year="2009",
        name="{n:02d} {t}",
    )
    m.case(
        "B19",
        "AIFF album with ID3 tags in an 'Artist - Album' folder",
        ["Dunmore Ash - Field Recordings"],
        "Moves to Dunmore Ash/Field Recordings (2009); Lossless.",
    )

    m.album(
        "Old PC/My Music/Teodor Blum/Greatest",
        "wma",
        ["Ironwork", "Bellows"],
        artist="Teodor Blum",
        album="Greatest",
        name="{n:02d} {t}",
    )
    m.file(
        "Old PC/My Music/Teodor Blum/Greatest/Folder.jpg",
        (m.root / "Marlow Fen/Glass Harbour (2014)/cover.jpg").read_bytes(),
    )
    m.file("DSD/Opaline Drift - Night Ferries (DSD64)/01 Embarkation.dsf", b"DSD \x1c\x00\x00\x00" + os.urandom(4096))
    m.file("Purchased/Clara Beck - Westward/01 Westward.m4p", b"\x00\x00\x00\x20ftypM4P " + os.urandom(4096))
    m.file("ringtones/theme.mid", b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60MTrk\x00\x00\x00\x04\x00\xff\x2f\x00")
    m.file("Ape Rip/Teodor Blum - Ironwork/01 Ironwork.ape", b"MAC \x96\x0f" + os.urandom(4096))
    m.case(
        "B20",
        "Formats the app doesn't play: WMA, DSD (.dsf), DRM (.m4p), MIDI; and a damaged APE",
        ["Old PC", "DSD", "Purchased", "ringtones", "Ape Rip"],
        "WMA/DSF/M4P/MID listed under Can't be sorted with a reason each; the APE shows as unreadable, not a crash.",
    )

    junk(".DS_Store")
    m.file("Thumbs.db", os.urandom(256))
    (m.root / "Empty Folder").mkdir(exist_ok=True)
    junk("Old Stuff/.DS_Store")
    junk("Old Stuff/._.DS_Store")
    m.file("Incoming/Fennimore Grey - Blue Hours/.DS_Store", os.urandom(64))
    m.case(
        "B21",
        "Junk: .DS_Store, ._ files, Thumbs.db, an empty folder, a folder of only junk",
        [".DS_Store", "Thumbs.db", "Empty Folder", "Old Stuff"],
        "Never listed as music. Folders emptied by moves are taken away with their junk; others are left alone.",
    )

    m.file("notes.txt", "my music, sorted one day\n")
    m.file("Juniper Hale/lyrics.txt", "Orchard Lights\n...\n")
    m.case(
        "B22",
        "Text files beside the music (notes.txt at the top, lyrics.txt in B8's loose artist folder)",
        ["notes.txt", "Juniper Hale/lyrics.txt"],
        "Left where they are; Juniper Hale's folder is kept (not emptied) because lyrics.txt stays, and said so.",
    )


def write_manifest(m: Maker) -> None:
    files = sorted(p for p in m.root.rglob("*") if p.is_file() and p.name != MARKER)
    fmt_count: dict = {}
    for p in files:
        fmt_count[p.suffix.lower() or "(none)"] = fmt_count.get(p.suffix.lower() or "(none)", 0) + 1
    data = {
        "root": str(m.root),
        "seconds_per_song": SECONDS,
        "cases": m.cases,
        "extensions": fmt_count,
        "files": [p.relative_to(m.root).as_posix() for p in files],
    }
    (m.root / "manifest.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    lines = [
        "# flacmn test library",
        "",
        "Synthetic: every artist and album is invented; each song is an 8-second chord. Made by "
        "`tools/make_test_library.py` in flacmn-desktop. A is already tidy; B is for Organize files.",
        "",
        "| Case | Area | What it is | Where | What should happen |",
        "|---|---|---|---|---|",
    ]
    for c in m.cases:
        lines.append(
            f"| {c['id']} | {c['area']} | {c['title']} | {'<br>'.join('`' + w + '`' for w in c['where'])} | {c['expect']} |"
        )
    lines += ["", "Files by extension: " + ", ".join(f"{k} {v}" for k, v in sorted(fmt_count.items())), ""]
    (m.root / "MANIFEST.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder", nargs="?", default=str(Path.home() / "Desktop/1Music/flacmn-test-library"))
    ap.add_argument("--force", action="store_true", help="replace a test library made by this tool before")
    a = ap.parse_args()
    root = Path(a.folder).expanduser().resolve()
    if root.exists() and any(root.iterdir()):
        if not (root / MARKER).exists():
            sys.exit(f"{root} has files in it that this tool didn't make: choose another folder")
        if not a.force:
            sys.exit(f"{root} is a test library already: --force to make it again")
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / MARKER).write_text("made by flacmn-desktop tools/make_test_library.py\n")
    with tempfile.TemporaryDirectory() as tmp:
        m = Maker(root, Path(tmp))
        build(m)
        write_manifest(m)
    n = sum(1 for p in root.rglob("*") if p.is_file())
    size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    print(f"{root}: {len(m.cases)} cases, {n} files, {size / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
