"""CDs without a drive: the TOC and disc ID, disc images standing in for discs (scratches included), test-and-copy
ripping into the library, the burn plan, the cdrdao TOC file, a test burner and the read-back check."""

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

import numpy as np

from libmn.cd import burn, rip
from libmn.cd.drive import DriveError, ImageDrive, NoDisc, ReadError, ReadErrors, parse_cue
from libmn.cd.image import ImageTrack, write_image
from libmn.cd.toc import (
    DATA,
    PRE_EMPHASIS,
    SECTOR_BYTES,
    SESSION_GAP,
    Toc,
    TocTrack,
    clean_isrc,
    clean_mcn,
    latin1,
    msf,
    parse_msf,
)
from libmn.events import Cancelled
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC, tone_wav

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")
DATA_DIR = Path(__file__).resolve().parent / "data"
APP = Path(__file__).resolve().parents[1]


def noise(sectors: int, seed: int) -> bytes:
    """Stereo 16-bit audio that is never silent, `sectors` whole sectors long."""
    rng = np.random.default_rng(seed)
    return rng.integers(-12000, 12000, sectors * 588 * 2, dtype=np.int16).astype("<i2").tobytes()


def disc(folder: Path, lengths=(300, 340, 280), *, gaps=(0, 0, 0), hidden=0, pre=(), isrc=None, mcn="", cdtext=True):
    """A disc image of noise tracks (lengths and gaps in sectors); returns (cue, [track audio], hidden audio)."""
    tracks, audio = [], []
    hidden_audio = noise(hidden, 99) if hidden else b""
    for i, n in enumerate(lengths, 1):
        a = noise(n, i)
        audio.append(a)
        pregap = [hidden_audio] if i == 1 and hidden else ([bytes(gaps[i - 1] * SECTOR_BYTES)] if gaps[i - 1] else [])
        tracks.append(
            ImageTrack(
                [a],
                pregap,
                PRE_EMPHASIS if i in pre else 0,
                (isrc or {}).get(i, ""),
                f"Song {i}" if cdtext else "",
                "Test Artist" if cdtext else "",
            )
        )
    cue = write_image(folder / "disc.cue", tracks, "Test Album" if cdtext else "", "Test Artist" if cdtext else "", mcn)
    return cue, audio, hidden_audio


def decode(flac: Path) -> bytes:
    return subprocess.run(
        ["flac", "-d", "-s", "-c", "--force-raw-format", "--endian=little", "--sign=signed", str(flac)],
        capture_output=True,
        check=True,
    ).stdout


def flac_tags(path: Path) -> dict:
    from mutagen.flac import FLAC

    return {k.upper(): v[0] for k, v in FLAC(str(path)).tags.items()}


def tone_file(path: Path, seconds: float, rate: int = 44100, seed: int = 1) -> Path:
    """A WAV of a tone and light noise (tests.helpers.tone_wav), for ffmpeg to read: the bundled ffmpeg has no lavfi."""
    path.write_bytes(tone_wav(int(seconds * rate), rate=rate, seed=seed))
    return path


class Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()  # macOS: /var is /private/var
        self.library = self.tmp / "Music"
        self.library.mkdir()
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CACHE": str(self.tmp / "cache"),
                "LIBMN_DATA": str(self.tmp / "data"),
                "LIBMN_CONFIG": str(self.tmp / "config.json"),
            },
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()


# ---- the TOC and the disc ID ---------------------------------------------------------------------------------------------


class DiscId(unittest.TestCase):
    def test_the_worked_example_from_musicbrainz(self):
        # https://musicbrainz.org/doc/Disc_ID_Calculation: 6 tracks, lead-out 95462 (offsets include the lead-in)
        toc = Toc.from_offsets(1, [150, 15363, 32314, 46592, 63414, 80489], 95462)
        self.assertEqual(toc.disc_id(), "49HHV7Eb8UKF3aQiNmu1GR8vKTY-")
        self.assertEqual(toc.toc_string(), "1 6 95462 150 15363 32314 46592 63414 80489")
        self.assertEqual(len(toc.disc_id()), 28)

    def test_the_live_answer_for_that_disc_lists_the_same_offsets(self):
        # saved from https://musicbrainz.org/ws/2/discid/49HHV7Eb8UKF3aQiNmu1GR8vKTY-?inc=recordings+artist-credits+...
        data = json.loads((DATA_DIR / "mb_discid_49HHV7Eb8UKF3aQiNmu1GR8vKTY-.json").read_text())
        toc = Toc.from_offsets(1, data["offsets"], data["sectors"])
        self.assertEqual(toc.disc_id(), data["id"])

    def test_an_enhanced_cd_counts_only_its_audio_session(self):
        audio = Toc.from_offsets(1, [150, 15363, 32314], 46592)
        enhanced = Toc([*audio.tracks, TocTrack(4, 46592 - 150 + SESSION_GAP, DATA)], leadout=90000)
        self.assertEqual(enhanced.audio_leadout, audio.leadout)
        self.assertEqual(enhanced.disc_id(), audio.disc_id())
        self.assertEqual(len(enhanced.audio_tracks), 3)
        self.assertFalse(enhanced.tracks[-1].audio)

    def test_lengths_flags_and_the_hidden_area(self):
        toc = Toc([TocTrack(1, 2250, PRE_EMPHASIS), TocTrack(2, 20000)], leadout=30000)
        self.assertEqual((toc.sectors(1), toc.sectors(2)), (17750, 10000))
        self.assertTrue(toc.track(1).pre_emphasis)
        self.assertEqual(toc.hidden_sectors, 2250)
        d = toc.to_dict()
        self.assertEqual(d["tracks"][0]["seconds"], round(17750 / 75, 2))
        self.assertEqual(Toc.from_dict(d).disc_id(), toc.disc_id())

    def test_times_isrcs_and_catalogue_numbers(self):
        self.assertEqual(msf(4 * 60 * 75 + 2 * 75 + 33), "04:02:33")
        self.assertEqual(parse_msf("04:02:33"), 4 * 60 * 75 + 2 * 75 + 33)
        with self.assertRaises(ValueError):
            parse_msf("01:60:00")
        self.assertEqual(clean_isrc("us-abc-26-00001"), "USABC2600001")
        self.assertEqual(clean_isrc("nope"), "")
        self.assertEqual(clean_mcn("0 602445 790124"), "0602445790124")
        self.assertEqual(clean_mcn("0000000000000"), "")

    def test_cd_text_is_latin1_with_the_nearest_letters(self):
        self.assertEqual(latin1("Björk – Jóga"), "Björk - Jóga")  # é, ö and ó are Latin-1 already
        self.assertEqual(latin1("Dvořák “Largo”"), 'Dvorák "Largo"')
        self.assertEqual(latin1("Łódź"), "Lódz")
        self.assertEqual(latin1("坂本龍一"), "????")


# ---- disc images ---------------------------------------------------------------------------------------------------------


class Images(Tmp):
    def test_a_written_image_reads_back_as_the_same_disc(self):
        cue, audio, hidden = disc(
            self.tmp, gaps=(0, 75, 40), hidden=450, pre=(2,), isrc={1: "USABC2600001"}, mcn="0602445790124"
        )
        drive = ImageDrive(cue)
        toc = drive.read_toc()
        self.assertEqual([t.start for t in toc.tracks], [450, 450 + 300 + 75, 450 + 300 + 75 + 340 + 40])
        self.assertEqual([t.pregap for t in toc.tracks], [450, 75, 40])
        self.assertEqual(toc.leadout, 450 + 300 + 75 + 340 + 40 + 280)
        self.assertEqual(toc.hidden_sectors, 450)
        self.assertEqual([t.pre_emphasis for t in toc.tracks], [False, True, False])
        self.assertEqual(
            (toc.tracks[0].isrc, toc.mcn, toc.title, toc.tracks[1].title),
            ("USABC2600001", "0602445790124", "Test Album", "Song 2"),
        )
        self.assertEqual(drive.read_sectors(450, 300), audio[0])
        self.assertEqual(drive.read_sectors(0, 450), hidden)
        self.assertEqual(drive.read_sectors(750, 75), bytes(75 * SECTOR_BYTES))  # the gap is silence
        with self.assertRaises(ReadError):
            drive.read_sectors(toc.leadout - 1, 2)

    def test_pregap_in_a_cue_sheet_is_silence_not_in_the_file(self):
        (self.tmp / "a.bin").write_bytes(noise(100, 1) + noise(120, 2))
        (self.tmp / "a.cue").write_text(
            'FILE "a.bin" BINARY\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'
            "  TRACK 02 AUDIO\n    FLAGS DCP PRE\n    PREGAP 00:02:00\n    INDEX 01 00:01:25\n"
        )
        drive = ImageDrive(self.tmp / "a.cue")
        toc = drive.read_toc()
        self.assertEqual([t.start for t in toc.tracks], [0, 250])
        self.assertEqual(toc.tracks[1].pregap, 150)
        self.assertTrue(toc.tracks[1].pre_emphasis and toc.tracks[1].copy_permitted)
        self.assertEqual(toc.leadout, 370)
        self.assertEqual(drive.read_sectors(100, 150), bytes(150 * SECTOR_BYTES))
        self.assertEqual(drive.read_sectors(250, 120), noise(120, 2))

    def test_only_raw_files_are_read(self):
        (self.tmp / "x.cue").write_text('FILE "x.wav" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n')
        with self.assertRaises(DriveError):
            parse_cue(self.tmp / "x.cue")

    def test_a_drive_that_reads_late_and_its_offset(self):
        cue, audio, _ = disc(self.tmp, lengths=(10,))
        late = ImageDrive(cue, offset=30)
        got = late.read_sectors(1, 2)
        flat = audio[0]
        self.assertEqual(got, flat[(588 - 30) * 4 : (588 - 30) * 4 + 2 * SECTOR_BYTES])

    def test_read_errors_spec(self):
        e = ReadErrors.parse("flaky=10x2,11;bad=20-22;unreadable=30;rate=0.01;cache=64;seed=3")
        self.assertEqual(e.flaky, {10: 2, 11: 1})
        self.assertEqual(e.bad, {20, 21, 22})
        self.assertEqual((e.unreadable, e.rate, e.cache, e.seed), ({30}, 0.01, 64, 3))
        with self.assertRaises(ValueError):
            ReadErrors.parse("scratch=1")

    def test_a_flaky_sector_reads_wrong_then_right(self):
        cue, audio, _ = disc(self.tmp, lengths=(10,))
        drive = ImageDrive(cue, ReadErrors(flaky={3: 2}, unreadable={5}))
        right = audio[0][3 * SECTOR_BYTES : 4 * SECTOR_BYTES]
        self.assertNotEqual(drive.read_sectors(3, 1), right)
        self.assertNotEqual(drive.read_sectors(3, 1), right)
        self.assertEqual(drive.read_sectors(3, 1), right)
        with self.assertRaises(ReadError):
            drive.read_sectors(4, 2)

    def test_eject(self):
        cue, _, _ = disc(self.tmp, lengths=(10,))
        drive = ImageDrive(cue)
        self.assertTrue(drive.has_disc())
        drive.eject()
        self.assertFalse(drive.has_disc())
        with self.assertRaises(NoDisc):
            drive.read_sectors(0, 1)

    def mounted_cd(self, lengths=(3, 5), sowt=False, gap=0):
        """A folder laid out like the audio CD macOS mounts: an AIFF file per track and the .TOC.plist."""
        import plistlib
        import struct

        root = self.tmp / "Audio CD"
        root.mkdir()
        rng = random.Random(7)
        disc, starts, at = b"", [], 0
        for n, secs in enumerate(lengths, 1):
            starts.append(at)
            data = bytes(rng.randrange(256) for _ in range(secs * SECTOR_BYTES))
            disc += data
            at += secs
            body = data
            if not sowt:  # AIFF is big-endian: swap each 16-bit sample
                import array

                a = array.array("h", data)
                a.byteswap()
                body = a.tobytes()
            comm = struct.pack(">hIh", 2, len(data) // 4, 16) + b"\x40\x0e\xac\x44" + bytes(6)
            if sowt:
                comm += b"sowt" + b"\x00"
            ssnd = struct.pack(">II", 0, 0) + body
            chunks = (
                b"COMM"
                + struct.pack(">I", len(comm))
                + comm
                + (b"\x00" if len(comm) & 1 else b"")
                + b"SSND"
                + struct.pack(">I", len(ssnd))
                + ssnd
            )
            form = b"AIFC" if sowt else b"AIFF"
            (root / f"{n} Audio Track.aiff").write_bytes(b"FORM" + struct.pack(">I", 4 + len(chunks)) + form + chunks)
        raw = bytearray(4)

        def desc(point, lba, ctl=0):
            m, rest = divmod(lba + 150, 75 * 60)
            s_, f = divmod(rest, 75)
            raw.extend(bytes([1, 0x10 | ctl, 0, point, 0, 0, 0, 0, m, s_, f]))

        for n, st in enumerate(starts, 1):
            desc(n, st, 0x1 if n == 2 else 0)
        desc(0xA2, at)
        (root / ".TOC.plist").write_bytes(plistlib.dumps({"Format 0x02 TOC Data": bytes(raw)}))
        return root, disc, starts

    def test_a_mac_audio_cd_reads_as_the_disc(self):
        from libmn.cd import drive as cddrive

        for sowt in (False, True):
            with self.subTest(sowt=sowt):
                root, disc, starts = self.mounted_cd(sowt=sowt)
                d = cddrive.MacDrive("A drive", "/dev/disk9", str(root))
                toc = d.read_toc()
                self.assertEqual([(t.number, t.start) for t in toc.tracks], [(1, 0), (2, 3)])
                self.assertEqual(toc.leadout, 8)
                self.assertTrue(toc.tracks[1].pre_emphasis)
                self.assertEqual(d.disc_kind(), "audio")
                self.assertEqual(d.read_sectors(0, 8), disc)  # across the join, little-endian
                self.assertEqual(d.read_sectors(2, 3), disc[2 * SECTOR_BYTES : 5 * SECTOR_BYTES])
                with self.assertRaises(ReadError):
                    d.read_sectors(7, 2)
                for f in root.iterdir():
                    f.unlink()
                root.rmdir()

    @NEED
    def test_a_mac_rip_is_exact(self):
        from libmn.cd import drive as cddrive, rip as cdrip

        root, disc, _ = self.mounted_cd(lengths=(80, 120))  # whole seconds of sectors: 80 and 120 sectors
        d = cddrive.MacDrive("A drive", "/dev/disk9", str(root))
        out = self.tmp / "lib"
        out.mkdir()
        meta = cdrip.blank_meta(d.read_toc())
        meta.albumartist, meta.album = "Band", "Album"
        result = cdrip.rip(d, out, meta)
        self.assertEqual(result.verdict, "ok")
        from libmn import binaries

        got = b"".join(
            subprocess.run(
                [
                    binaries.find("flac"),
                    "-d",
                    "-s",
                    "-c",
                    "--force-raw-format",
                    "--endian=little",
                    "--sign=signed",
                    str(f),
                ],
                capture_output=True,
                check=True,
            ).stdout
            for f in sorted(Path(result.folder).glob("*.flac"))
        )
        self.assertEqual(got, disc, "the rip is bit-identical to the disc")

    def test_the_toc_plist_session_list(self):
        from libmn.cd.drive import parse_toc_plist

        # as a real disc's .TOC.plist has it (OutKast, Aquemini): its blocks count the 150-sector lead-in
        toc = parse_toc_plist(
            {
                "Sessions": [
                    {
                        "Leadout Block": 336810,
                        "Track Array": [
                            {"Point": 1, "Start Block": 150, "Data": False},
                            {"Point": 2, "Start Block": 5540, "Data": False},
                        ],
                    }
                ]
            }
        )
        self.assertEqual([(t.number, t.start) for t in toc.tracks], [(1, 0), (2, 5390)])
        self.assertEqual(toc.leadout, 336660)

    def test_the_drutil_status(self):
        from libmn.cd.drive import parse_drutil_status

        self.assertEqual(parse_drutil_status(" Vendor   Product\n No Media Inserted\n"), {})
        blank = """ Vendor   Product           Rev
 HL-DT-ST DVDRAM GP65NB60   RF01

           Type: CD-R                 Name: /dev/disk4
       Sessions: 0                  Tracks: 0
   Overwritable:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
     Space Free:   79:57:72         blocks:   359847 / 736.97MB / 702.83MiB
     Space Used:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
    Writability: appendable, blank
"""
        self.assertEqual(parse_drutil_status(blank), {"type": "CD-R", "blank": True, "device": "/dev/disk4"})
        pressed = (
            blank.replace("CD-R  ", "CD-ROM")
            .replace("appendable, blank", "")
            .replace("Space Used:   00:00:00", "Space Used:   59:23:17")
        )
        self.assertFalse(parse_drutil_status(pressed)["blank"])

    def test_the_cd_tab_needs_a_disc(self):
        from libmn.cd import drive as cddrive

        root, _, _ = self.mounted_cd()
        with mock.patch.dict(os.environ, {"LIBMN_CD_IMAGE": ""}):
            with (
                mock.patch.object(cddrive, "audio_cds", return_value=[]),
                mock.patch.object(cddrive, "mac_drives", return_value=[cddrive.MacDrive("A drive")]),
                mock.patch.object(cddrive, "_run", return_value=" No Media Inserted\n"),
            ):
                self.assertIsNone(cddrive.find_drive(), "an empty drive: no CD tab")
            with (
                mock.patch.object(cddrive, "audio_cds", return_value=[("/dev/disk9", str(root))]),
                mock.patch.object(cddrive, "mac_drives", return_value=[cddrive.MacDrive("A drive")]),
            ):
                found = cddrive.find_drive()
                self.assertEqual((found.bsd, found.disc_kind()), ("/dev/disk9", "audio"))
            with (
                mock.patch.object(cddrive, "audio_cds", return_value=[]),
                mock.patch.object(cddrive, "mac_drives", return_value=[cddrive.MacDrive("A drive")]),
                mock.patch.object(
                    cddrive, "_run", return_value="Type: CD-R  Name: /dev/disk4\nWritability: appendable, blank\n"
                ),
            ):
                found = cddrive.find_drive()
                self.assertEqual((found.bsd, found.disc_kind()), ("/dev/disk4", "blank"))

    def test_the_mount_table(self):
        from libmn.cd import drive as cddrive

        table = "/dev/disk3s1 on / (apfs, sealed)\n/dev/disk4 on /Volumes/Kind of Blue (cddafs, local, nodev, nosuid, read-only, noowners)\n"
        with (
            mock.patch.object(cddrive, "_run", return_value=table),
            mock.patch.object(cddrive.sys, "platform", "darwin"),
        ):
            self.assertEqual(cddrive.audio_cds(), [("/dev/disk4", "/Volumes/Kind of Blue")])

    @NEED
    def test_the_image_tool(self):
        src = self.tmp / "src"
        src.mkdir()
        for i in (1, 2):
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(tone_file(self.tmp / f"t{i}.wav", 2, seed=i)),
                    "-ac",
                    "2",
                    "-ar",
                    "44100",
                    "-metadata",
                    f"title=Tone {i}",
                    str(src / f"{i}.flac"),
                ],
                check=True,
            )
        out = self.tmp / "img" / "disc.cue"
        proc = subprocess.run(
            [
                sys.executable,
                str(APP / "tools" / "make_cd_image.py"),
                "-o",
                str(out),
                "--pre-emphasis",
                "2",
                "--gap",
                "1",
                "--isrc",
                "1=USABC2600001",
                "--mcn",
                "0602445790124",
                "--title",
                "Tones",
                str(src / "1.flac"),
                str(src / "2.flac"),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        toc = ImageDrive(out).read_toc()
        self.assertEqual([t.start for t in toc.tracks], [0, 150 + 75])
        self.assertEqual(
            (toc.tracks[0].isrc, toc.tracks[1].pre_emphasis, toc.title, toc.tracks[1].title),
            ("USABC2600001", True, "Tones", "Tone 2"),
        )


# ---- MusicBrainz -----------------------------------------------------------------------------------------------------------


class FakeMB:
    """MusicBrainz's /discid answer, from the saved real one (or nothing)."""

    def __init__(self, answer=None):
        self.answer, self.asked = answer, []

    def discid(self, disc_id, toc=""):
        self.asked.append((disc_id, toc))
        return self.answer if self.answer is not None else {"releases": []}


def two_disc_release(disc_id):
    def medium(pos, n, ids):
        return {
            "position": pos,
            "format": "CD",
            "discs": [{"id": i} for i in ids],
            "tracks": [
                {
                    "id": f"t{pos}{k}",
                    "title": f"Disc {pos} song {k}",
                    "length": 60000,
                    "recording": {"id": f"r{pos}{k}", "title": f"Disc {pos} song {k}"},
                }
                for k in range(1, n + 1)
            ],
        }

    return {
        "id": "rel-2cd",
        "title": "Two Discs",
        "date": "1999-05-01",
        "country": "GB",
        "status": "Official",
        "artist-credit": [{"name": "Test Artist", "artist": {"id": "art-1"}}],
        "release-group": {"id": "rg-1", "first-release-date": "1998"},
        "label-info": [{"label": {"name": "A Label"}, "catalog-number": "AL 2"}],
        "media": [medium(1, 4, ["other-disc"]), medium(2, 3, [disc_id])],
    }


class Lookup(Tmp):
    def test_the_saved_answer_gives_the_release_and_its_tags(self):
        data = json.loads((DATA_DIR / "mb_discid_49HHV7Eb8UKF3aQiNmu1GR8vKTY-.json").read_text())
        toc = Toc.from_offsets(1, data["offsets"], data["sectors"])
        mb = FakeMB(data)
        found = rip.lookup(mb, toc)
        self.assertEqual(mb.asked, [("49HHV7Eb8UKF3aQiNmu1GR8vKTY-", "1 6 95462 150 15363 32314 46592 63414 80489")])
        m = found["matches"][0]
        self.assertEqual(
            (m["artist"], m["title"], m["exact"], m["barcode"], m["catalog"]),
            ("Ettella Diamant", "Ettella Diamant", True, "8586010200415", "DR E006"),
        )
        meta = rip.RipMeta.from_dict(m["meta"])
        self.assertEqual(meta.tracks[0].title, "Rysperdal Gstp")
        self.assertEqual(meta.tracks[0].source, "track01")
        self.assertEqual(meta.mb_release_id, "d3dc4be9-9749-4959-99e5-133d0cb467fe", "a rip keeps its pressing")
        self.assertEqual(meta.date, "2004")
        self.assertIn("cdtoc/attach?id=49HHV7Eb8UKF3aQiNmu1GR8vKTY-", found["submit_url"])

    def test_the_second_disc_of_two_is_named_and_tagged_so(self):
        toc = Toc.from_offsets(1, [150, 4650, 9150], 13650)
        found = rip.lookup(FakeMB({"releases": [two_disc_release(toc.disc_id())]}), toc)
        m = found["matches"][0]
        self.assertEqual((m["disc"], m["discs"], m["exact"], m["warnings"]), (2, 2, True, []))
        meta = rip.RipMeta.from_dict(m["meta"])
        self.assertEqual([t.title for t in meta.tracks], ["Disc 2 song 1", "Disc 2 song 2", "Disc 2 song 3"])
        self.assertEqual(meta.disctotal, 2)
        self.assertEqual(rip.tagging.track_filename(meta, meta.tracks[0], ".flac"), "2-01 - Disc 2 song 1.flac")
        self.assertEqual(meta.date, "1998")  # the album's own year

    def test_no_match_means_typing_it_in(self):
        toc = Toc.from_offsets(1, [150, 4650], 9150)
        found = rip.lookup(FakeMB(), toc)
        self.assertEqual(found["matches"], [])
        draft = rip.blank_meta(toc)
        self.assertEqual([t.title for t in draft.tracks], ["Track 1", "Track 2"])

    def test_a_disc_id_lookup_goes_through_the_client(self):
        from libmn.musicbrainz import MBClient, MBError

        class Resp:
            def __init__(self, code, body=None):
                self.status_code, self._body = code, body or {}

            def json(self):
                return self._body

        class Session:
            headers = {}

            def __init__(self, code):
                self.code, self.calls = code, []

            def get(self, url, params=None, timeout=None):
                self.calls.append((url, params))
                return Resp(self.code, {"releases": [{"id": "x"}]})

        s = Session(200)
        client = MBClient(cache_dir=self.tmp / "mb", session=s, min_interval=0)
        self.assertEqual(client.discid("abc-", "1 1 500 150")["releases"][0]["id"], "x")
        url, params = s.calls[0]
        self.assertTrue(url.endswith("/discid/abc-"))
        self.assertEqual((params["toc"], params["cdstubs"]), ("1 1 500 150", "no"))
        self.assertIn("recordings", params["inc"])
        missing = MBClient(cache_dir=self.tmp / "mb2", session=Session(404), min_interval=0)
        self.assertEqual(missing.discid("zzz-"), {"releases": []})
        with mock.patch("time.sleep"):
            with self.assertRaises(MBError):
                MBClient(cache_dir=self.tmp / "mb3", session=Session(503), min_interval=0).discid("yyy-")


# ---- ripping ---------------------------------------------------------------------------------------------------------------


def meta_for(toc, artist="Test Artist", album="Test Album", date="2001"):
    meta = rip.blank_meta(toc)
    meta.albumartist, meta.album, meta.date = artist, album, date
    return meta


@NEED
class Ripping(Tmp):
    def rip(self, drive, **kw):
        return rip.rip(drive, self.library, meta_for(drive.read_toc()), **kw)

    def test_a_clean_rip_is_bit_exact_with_its_offset_corrected(self):
        cue, audio, hidden = disc(
            self.tmp, gaps=(0, 75, 0), hidden=450, pre=(2,), isrc={1: "USABC2600001"}, mcn="0602445790124"
        )
        drive = ImageDrive(cue, offset=-37)  # it reads 37 samples late
        result = self.rip(drive, offset=-37, flush=0)
        folder = Path(result.folder)
        self.assertEqual(folder, self.library / "Test Artist" / "Test Album (2001)")
        self.assertEqual(result.verdict, "ok")
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(
            names,
            [
                "00 - Hidden track.flac",
                "01 - Song 1.flac",
                "02 - Song 2.flac",
                "03 - Song 3.flac",
                "rip.json",
                "rip.log",
            ],
        )
        # tracks run INDEX 01 to INDEX 01: track 1 holds track 2's gap. A drive reading late can't give the disc's
        # first 37 samples (they would be in the lead-in), so the hidden track starts with 37 samples of silence.
        expect = [bytes(37 * 4) + hidden[37 * 4 :], audio[0] + bytes(75 * SECTOR_BYTES), audio[1], audio[2]]
        for name, want in zip(names, expect):
            self.assertEqual(decode(folder / name), want, name)
        for r, want in zip(result.tracks, expect):
            self.assertEqual((r.test_crc, r.copy_crc), (f"{zlib.crc32(want):08X}",) * 2)
        tags = flac_tags(folder / "01 - Song 1.flac")
        self.assertEqual(
            (tags["ISRC"], tags["BARCODE"], tags["TRACKNUMBER"], tags["TRACKTOTAL"], tags["ALBUM"]),
            ("USABC2600001", "0602445790124", "1", "3", "Test Album"),
        )
        self.assertEqual(tags["MUSICBRAINZ_DISCID"], drive.read_toc().disc_id())
        self.assertNotIn("PRE_EMPHASIS", tags)
        self.assertEqual(flac_tags(folder / "02 - Song 2.flac")["PRE_EMPHASIS"], "1")
        self.assertEqual(flac_tags(folder / "00 - Hidden track.flac")["TRACKNUMBER"], "0")
        record = json.loads((folder / "rip.json").read_text())
        self.assertEqual(record["read_offset"], -37)
        self.assertEqual([t["pregap"] for t in record["tracks"]], [0, 450, 75, 0])
        log = (folder / "rip.log").read_text()
        self.assertIn("Read offset:  -37 samples", log)
        self.assertIn("All 4 tracks read the same twice.", log)
        self.assertIn("Pre-emphasis  yes (tagged PRE_EMPHASIS=1)", log)

    def test_without_the_offset_the_rip_is_off(self):
        cue, audio, _ = disc(self.tmp, lengths=(100, 100))
        result = self.rip(ImageDrive(cue, offset=6), offset=0, flush=0)
        self.assertNotEqual(result.tracks[0].copy_crc, f"{zlib.crc32(audio[0]):08X}")

    def test_sectors_that_read_wrong_are_read_again_until_they_agree(self):
        cue, audio, _ = disc(self.tmp, lengths=(200, 200))
        drive = ImageDrive(cue, ReadErrors(flaky={50: 1, 51: 3, 260: 2}, rate=0.002, seed=4))
        events = []
        result = self.rip(drive, flush=0, progress=events.append)
        self.assertEqual(result.verdict, "fixed")
        one, two = result.tracks
        self.assertGreaterEqual(one.reread_sectors, 2)
        self.assertGreater(one.rereads, 0)
        self.assertEqual(one.uncertain, [])
        for r, want in zip(result.tracks, audio):
            self.assertEqual(r.copy_crc, f"{zlib.crc32(want):08X}")
        self.assertTrue(any(e.get("step") == "reread" for e in events))
        self.assertEqual([e["track"] for e in events if e.get("step") == "track"], [1, 2])
        self.assertIn("needed re-reads; every sector agreed", result.log)

    def test_a_sector_that_never_settles_is_uncertain(self):
        cue, _, _ = disc(self.tmp, lengths=(120, 120))
        result = self.rip(ImageDrive(cue, ReadErrors(bad={30}, unreadable={150})), flush=0, rereads=5)
        self.assertEqual(result.verdict, "uncertain")
        self.assertEqual(result.tracks[0].uncertain, [30])
        self.assertEqual(result.tracks[1].uncertain, [150])
        self.assertEqual(result.tracks[1].unreadable, [150])
        self.assertLessEqual(result.tracks[0].rereads, 5)
        self.assertIn("never read the same twice", result.log)

    def test_the_drive_cache_has_to_be_flushed_between_reads(self):
        cue, audio, _ = disc(self.tmp, lengths=(400, 400))
        want = f"{zlib.crc32(audio[0]):08X}"
        # the cache returns the copy pass's wrong read again: without a flush the wrong version "agrees"
        fooled = self.rip(ImageDrive(cue, ReadErrors(flaky={100: 3}, cache=64)), flush=0)
        self.assertNotEqual(fooled.tracks[0].copy_crc, want)
        shutil.rmtree(self.library / "Test Artist")
        good = self.rip(ImageDrive(cue, ReadErrors(flaky={100: 3}, cache=64)), flush=128)
        self.assertEqual(good.tracks[0].copy_crc, want)
        self.assertEqual(good.verdict, "fixed")

    def test_a_silent_pregap_is_not_a_hidden_track(self):
        tracks = [ImageTrack([noise(100, 1)], [bytes(400 * SECTOR_BYTES)])]
        cue = write_image(self.tmp / "d.cue", tracks)
        result = self.rip(ImageDrive(cue), flush=0)
        self.assertEqual([r.number for r in result.tracks], [1])

    def test_the_other_disc_of_an_album_goes_into_its_folder(self):
        cue, _, _ = disc(self.tmp, lengths=(80, 80))
        drive = ImageDrive(cue)
        toc = drive.read_toc()
        first = meta_for(toc)
        first.discs = 2
        rip.rip(drive, self.library, first, flush=0)
        second = meta_for(toc)
        second.discs = 2
        for t in second.tracks:
            t.disc = 2
        out = rip.rip(drive, self.library, second, flush=0)
        folder = self.library / "Test Artist" / "Test Album (2001)"
        self.assertEqual(Path(out.folder), folder)
        self.assertEqual(
            sorted(p.name for p in folder.glob("*.flac")),
            ["1-01 - Song 1.flac", "1-02 - Song 2.flac", "2-01 - Song 1.flac", "2-02 - Song 2.flac"],
        )
        again = rip.rip(drive, self.library, second, flush=0)  # the same disc again: a folder of its own
        self.assertEqual(Path(again.folder).name, "Test Album (2001) (2)")

    def test_cancelling_leaves_nothing_behind(self):
        cue, _, _ = disc(self.tmp, lengths=(300, 300))
        calls = []

        def cancel():
            calls.append(1)
            return len(calls) > 3

        with self.assertRaises(Cancelled):
            self.rip(ImageDrive(cue), flush=0, cancel=cancel)
        self.assertEqual(list(self.library.iterdir()), [])


# ---- burning ---------------------------------------------------------------------------------------------------------------


def plan_of(*seconds, kind="playlist", gaps=None):
    tracks = [
        burn.BurnTrack(
            f"/x/{i}.flac",
            f"A/B/{i}.flac",
            f"Song {i}",
            "Someone",
            seconds=s,
            gap=(burn.PLAYLIST_GAP if i > 1 and kind != "album" else 0.0),
        )
        for i, s in enumerate(seconds, 1)
    ]
    return burn.BurnPlan(kind, "A list", "A list", "Someone", tracks=tracks)


class Plans(unittest.TestCase):
    def test_a_playlist_has_two_second_gaps_and_fits_or_not(self):
        plan = plan_of(60, 60, 60)
        s = plan.summary()
        self.assertEqual([t["gap"] for t in s["tracks"]], [0, 2, 2])
        self.assertEqual(s["sectors"], 3 * 60 * 75 + 2 * 150)
        self.assertTrue(s["fit"])
        long = plan_of(*([1500] * 3))  # 75 minutes
        s = long.summary()
        self.assertEqual((s["fits"]["74"], s["fits"]["80"]), (False, True))
        long.minutes = 74
        self.assertFalse(long.summary()["fit"])

    def test_songs_that_join_are_cut_on_the_nearest_sector_without_padding(self):
        plan = plan_of(10.004, 7.3333, 5.01, kind="album")
        n = [round(s * 44100) for s in (10.004, 7.3333, 5.01)]
        lay = plan.layout(n)
        self.assertEqual([p["silence"] for p in lay], [0, 0, 0])
        for a, b in zip(lay, lay[1:]):  # each track starts where the one before ends
            self.assertEqual(a["first"] + a["sectors"] * 588, b["first"])
            self.assertEqual(b["index1"], a["index1"] + a["sectors"])
        self.assertEqual(lay[1]["first"], round(n[0] / 588) * 588)
        self.assertEqual(lay[-1]["first"] + lay[-1]["sectors"] * 588, -(-sum(n) // 588) * 588)  # only the end is padded

    def test_a_song_before_a_pause_is_padded_to_a_whole_sector(self):
        plan = plan_of(10.004, 7.3333)
        n = [round(10.004 * 44100), round(7.3333 * 44100)]
        lay = plan.layout(n)
        self.assertEqual(lay[0]["sectors"], -(-n[0] // 588))
        self.assertEqual(lay[1]["first"], lay[0]["sectors"] * 588)
        self.assertEqual(lay[1]["index1"], lay[0]["sectors"] + 150)

    def test_gaps_can_be_changed(self):
        plan = burn.apply_changes(plan_of(30, 30, 30), {"2": 0, "3": 4, "1": 9}, minutes=74)
        self.assertEqual([t["gap"] for t in plan.summary()["tracks"]], [0, 0, 4])
        self.assertEqual(plan.minutes, 74)
        one = burn.apply_changes(plan_of(30, 30, 30), gap=3)  # one gap for the whole disc (the burn screen's box)
        self.assertEqual([t["gap"] for t in one.summary()["tracks"]], [0, 3, 3])
        with self.assertRaises(burn.BurnError):
            burn.apply_changes(plan_of(30, 30), {"2": -1})
        with self.assertRaises(burn.BurnError):
            burn.apply_changes(plan_of(30, 30), gap=61)
        with self.assertRaises(burn.BurnError):
            burn.apply_changes(plan_of(30), minutes=90)

    def test_warnings_lossy_short_tracks_and_too_much_cd_text(self):
        plan = plan_of(60, 3)
        plan.tracks[0].format = "MP3"
        plan.tracks[1].title = "x" * 4000
        w = " ".join(plan.summary()["warnings"])
        self.assertIn("this CD will sound like them", w)
        self.assertIn("under 4 seconds", w)
        self.assertIn("too long for CD-Text", w)

    def test_the_cd_text_preview_shows_what_a_player_shows(self):
        plan = plan_of(30)
        plan.tracks[0].title, plan.tracks[0].artist = "Ǆemal’s “Song”", "Sigur Rós"
        text = plan.cdtext_preview()
        self.assertEqual(text["tracks"][0], {"title": 'DZemal\'s "Song"', "performer": "Sigur Rós"})
        self.assertTrue(text["changed"])
        self.assertEqual(burn.toc_string('Rós "x" \\'), '"R\\363s \\042x\\042 \\134"')

    def test_the_cdrdao_command_lines(self):
        cmd = burn.CdrdaoBurner(device="IODVDServices/0", speed=4).command("disc.toc")
        self.assertEqual(
            cmd[1:],
            ["write", "--device", "IODVDServices/0", "--speed", "4", "--buffers", "128", "-n", "--eject", "disc.toc"],
        )
        self.assertEqual(
            burn.drutil_command(Path("/w")), ["drutil", "burn", "-audio", "-noverify", "-eject", str(Path("/w"))]
        )

    def test_cdrdao_is_needed_for_a_real_burn(self):
        with mock.patch("libmn.binaries.find", return_value=None):
            b = burn.CdrdaoBurner()
            self.assertFalse(b.available())
            with self.assertRaises(burn.BurnError):
                b.burn(None)


@NEED
class Burning(Tmp):
    def ripped_album(self, **kw):
        cue, audio, hidden = disc(self.tmp, **kw)
        source = ImageDrive(cue)
        result = rip.rip(source, self.library, meta_for(source.read_toc()), flush=0)
        return source, Path(result.folder).relative_to(self.library).as_posix()

    def test_a_ripped_album_burns_back_to_the_same_disc(self):
        source, folder = self.ripped_album(
            gaps=(0, 75, 33), hidden=300, pre=(3,), isrc={2: "GBAAA9900002"}, mcn="0602445790124"
        )
        plan = burn.plan_album(self.library, folder)
        s = plan.summary()
        self.assertEqual(s["kind"], "album")
        self.assertEqual(
            [t["pregap"] for t in s["tracks"]], [4.0, 1.0, 0.44]
        )  # the hidden track and the gaps as ripped
        self.assertEqual([t["gap"] for t in s["tracks"]], [0, 0, 0])
        self.assertEqual(
            (s["mcn"], s["tracks"][1]["isrc"], s["tracks"][2]["pre_emphasis"]), ("0602445790124", "GBAAA9900002", True)
        )
        prepared = burn.prepare(plan, self.tmp / "work")
        toc_text = Path(prepared.toc_file).read_text()
        parsed = burn.parse_cdrdao_toc(toc_text)
        self.assertEqual(parsed["mcn"], "0602445790124")
        self.assertEqual((parsed["title"], parsed["performer"]), ("Test Album", "Test Artist"))
        self.assertEqual([t["title"] for t in parsed["tracks"]], ["Song 1", "Song 2", "Song 3"])
        self.assertEqual([t["start"] for t in parsed["tracks"]], [300, 75, 33])
        self.assertEqual([t["pre_emphasis"] for t in parsed["tracks"]], [False, False, True])
        self.assertEqual(parsed["tracks"][1]["isrc"], "GBAAA9900002")
        self.assertIn("LANGUAGE_MAP {", toc_text)
        self.assertIn('FILE "01.wav" 0\nSTART 00:04:00', toc_text)
        burner = burn.FakeBurner(self.tmp / "burned")
        burner.burn(prepared)
        back = burner.readback()
        self.assertEqual(back.read_toc().disc_id(), source.read_toc().disc_id())
        self.assertEqual(
            back.read_sectors(0, back.read_toc().leadout), source.read_sectors(0, source.read_toc().leadout)
        )
        checked = burn.verify(back, prepared)
        self.assertEqual(checked["verdict"], "ok")
        self.assertTrue(all(t["ok"] and t["start_ok"] for t in checked["tracks"]))

    def test_a_playlist_with_pauses_and_a_hi_res_song(self):
        album = self.library / "B" / "Hi"
        album.mkdir(parents=True)
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(tone_file(self.tmp / "hi.wav", 3, 96000)),
                "-ac",
                "2",
                "-ar",
                "96000",
                "-sample_fmt",
                "s32",
                "-c:a",
                "flac",
                "-metadata",
                "title=Hi-res",
                str(album / "01.flac"),
            ],
            check=True,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(tone_file(self.tmp / "cd.wav", 4.2, seed=2)),
                "-ac",
                "2",
                "-ar",
                "44100",
                "-c:a",
                "flac",
                "-metadata",
                "title=CD",
                str(album / "02.flac"),
            ],
            check=True,
        )
        plan = burn.plan_songs(self.library, ["B/Hi/01.flac", "B/Hi/02.flac", "B/Hi/gone.flac"], "Mix")
        s = plan.summary()
        self.assertEqual(len(s["tracks"]), 2)
        self.assertTrue(s["tracks"][0]["resample"] and not s["tracks"][1]["resample"])
        self.assertTrue(any("missing" in w for w in s["warnings"]))
        self.assertTrue(any("Hi-res" in w for w in s["warnings"]))
        prepared = burn.prepare(plan, self.tmp / "work")
        self.assertEqual([t["silence"] for t in prepared.tracks], [0, 150])
        self.assertEqual(prepared.tracks[0]["sectors"], 225)  # 3 s, at CD rate
        self.assertIn("PREGAP 00:02:00", Path(prepared.toc_file).read_text())
        burner = burn.FakeBurner(self.tmp / "burned")
        burner.burn(prepared)
        toc = burner.readback().read_toc()
        self.assertEqual([t.start for t in toc.tracks], [0, 225 + 150])
        self.assertEqual(burn.verify(burner.readback(), prepared)["verdict"], "ok")

    def test_a_writer_offset_shows_as_a_shift_not_damage(self):
        _, folder = self.ripped_album(lengths=(200, 200))
        prepared = burn.prepare(burn.plan_album(self.library, folder), self.tmp / "work")
        burner = burn.FakeBurner(self.tmp / "burned", write_offset=12)
        burner.burn(prepared)
        checked = burn.verify(burner.readback(), prepared)
        self.assertEqual((checked["verdict"], checked["shift"]), ("shifted", 12))
        self.assertEqual(checked["tracks"][-1]["lost"], 12)  # pushed into the lead-out
        self.assertEqual(burn.verify(burner.readback(), prepared, offset=12)["verdict"], "ok")

    def test_damage_is_not_a_shift(self):
        _, folder = self.ripped_album(lengths=(200, 200))
        prepared = burn.prepare(burn.plan_album(self.library, folder), self.tmp / "work")
        burner = burn.FakeBurner(self.tmp / "burned")
        burner.burn(prepared)
        back = ImageDrive(burner.cue, ReadErrors(bad={250}))
        checked = burn.verify(back, prepared)
        self.assertEqual(checked["verdict"], "different")
        self.assertEqual([t["ok"] for t in checked["tracks"]], [True, False])


class Screen(unittest.TestCase):
    def test_cds_are_a_source_in_add_music(self):
        static = APP / "libmn" / "gui" / "static"
        page = (static / "index.html").read_text()
        self.assertIn('data-view="add"', page)  # always there, with or without a drive
        self.assertNotIn('data-view="cd"', page)
        main = (static / "js" / "main.js").read_text()
        self.assertIn('api("/cd")', main)  # the drive is still watched, for the CD source
        self.assertIn('from "./cd.js"', (static / "js" / "addmusic.js").read_text())


# ---- the API -----------------------------------------------------------------------------------------------------------------

TOKEN = "test-token"


@NEED
class CdApi(Tmp):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.cue, self.audio, _ = disc(self.tmp / "img", gaps=(0, 40, 0), pre=(2,), isrc={1: "USABC2600001"})
        self.image = mock.patch.dict(os.environ, {"LIBMN_CD_IMAGE": str(self.cue), "LIBMN_CD_ERRORS": "flaky=500x5"})
        self.image.start()
        toc = parse_cue(self.cue).toc
        self.mb = FakeMB(
            {
                "releases": [
                    {
                        "id": "rel-1",
                        "title": "Found Album",
                        "date": "2003",
                        "status": "Official",
                        "artist-credit": [{"name": "Found Artist", "artist": {"id": "a1"}}],
                        "media": [
                            {
                                "position": 1,
                                "format": "CD",
                                "discs": [{"id": toc.disc_id()}],
                                "tracks": [
                                    {"id": f"t{i}", "title": f"Found {i}", "recording": {"id": f"r{i}"}}
                                    for i in (1, 2, 3)
                                ],
                            }
                        ],
                    }
                ]
            }
        )
        self.core = App(settings=Settings(library=str(self.library)), mb_client=self.mb)
        self.http = TestClient(create_app(self.core, token=TOKEN))
        self.http.get(f"/?token={TOKEN}")

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.image.stop()
        super().tearDown()

    def wait(self, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail(f"job {job_id} did not finish")

    def test_no_drive_no_cd_tab(self):
        with (
            mock.patch.dict(os.environ, {"LIBMN_CD_IMAGE": ""}),
            mock.patch("libmn.cd.drive.mac_disc", return_value=None),
        ):
            self.core._drive = None
            self.core._drive_looked = float("-inf")
            self.assertEqual(self.http.get("/api/cd").json(), {"present": False})
            self.assertEqual(self.http.get("/api/cd/disc").status_code, 404)

    def test_rip_from_the_disc_image_then_burn_it_back(self):
        status = self.http.get("/api/cd").json()
        self.assertEqual(
            (status["present"], status["disc"], status["drive"]["kind"], status["burner"]["kind"]),
            (True, True, "image", "image"),
        )
        d = self.http.get("/api/cd/disc").json()
        self.assertEqual([t["pre_emphasis"] for t in d["toc"]["tracks"]], [False, True, False])
        self.assertEqual(d["toc"]["tracks"][0]["isrc"], "USABC2600001")
        self.assertEqual(d["draft"]["album"], "Test Album")  # from CD-Text
        found = self.wait(self.http.post("/api/cd/lookup").json()["job_id"])
        match = found["matches"][0]
        self.assertEqual((match["title"], match["exact"]), ("Found Album", True))
        dest = self.http.post("/api/cd/destination", json={"meta": match["meta"]}).json()
        self.assertEqual(dest["folder"], "Found Artist/Found Album (2003)")
        with self.http.websocket_connect("/api/events") as ws:
            self.assertEqual(ws.receive_json()["type"], "hello")
            job = self.http.post(
                "/api/cd/rip", json={"meta": match["meta"], "release": {"release_id": "rel-1"}, "offset": 0}
            ).json()["job_id"]
            self.assertEqual(self.http.post("/api/cd/rip", json={"meta": match["meta"]}).status_code, 400)  # busy
            result = self.wait(job)
            tracks = []
            for _ in range(400):
                e = ws.receive_json()
                if e["type"] == "cd" and e["event"] == "track":
                    tracks.append(e["track"]["number"])
                if e["type"] == "cd" and e["event"] == "idle":
                    break
        self.assertEqual(tracks, [1, 2, 3])
        self.assertEqual(result["folder"], "Found Artist/Found Album (2003)")
        self.assertEqual(result["verdict"], "fixed")  # the flaky sector, re-read
        self.assertEqual(
            sorted(p.name for p in (self.library / result["folder"]).glob("*.flac")),
            ["01 - Found 1.flac", "02 - Found 2.flac", "03 - Found 3.flac"],
        )
        self.assertEqual(
            self.http.post("/api/cd/rip", json={"meta": {"albumartist": "", "album": ""}}).status_code, 400
        )

        plan = self.http.post("/api/cd/burn/plan", json={"source": {"album": result["folder"]}}).json()
        self.assertEqual([t["title"] for t in plan["tracks"]], ["Found 1", "Found 2", "Found 3"])
        self.assertEqual(plan["tracks"][1]["pregap"], round(40 / 75, 2))  # the gap as ripped
        self.assertTrue(plan["fit"])
        self.assertEqual(plan["command"][1], "write")
        plan2 = self.http.post(
            "/api/cd/burn/plan", json={"source": {"album": result["folder"]}, "gaps": {"2": 2}, "minutes": 74}
        ).json()
        self.assertEqual((plan2["tracks"][1]["gap"], plan2["minutes"]), (2.0, 74))
        plan3 = self.http.post("/api/cd/burn/plan", json={"source": {"album": result["folder"]}, "gap": 3}).json()
        self.assertEqual([t["gap"] for t in plan3["tracks"]], [0, 3, 3])
        burned = self.wait(
            self.http.post("/api/cd/burn", json={"source": {"album": result["folder"]}}).json()["job_id"]
        )
        self.assertEqual(burned["verify"]["verdict"], "ok")
        again = self.wait(self.http.post("/api/cd/verify").json()["job_id"])
        self.assertEqual(again["verdict"], "ok")

    def test_a_playlist_plan_and_bad_requests(self):
        self.assertEqual(self.http.post("/api/cd/burn/plan", json={"source": {}}).status_code, 400)
        self.assertEqual(self.http.post("/api/cd/burn/plan", json={"source": {"playlist": "nope"}}).status_code, 404)
        self.assertEqual(self.http.post("/api/cd/verify").status_code, 400)
        self.assertEqual(self.http.post("/api/cd/eject").json(), {"ejected": True})
        self.assertFalse(self.http.get("/api/cd").json()["disc"])
        self.assertEqual(self.http.get("/api/cd/disc").status_code, 404)


if __name__ == "__main__":
    unittest.main()
