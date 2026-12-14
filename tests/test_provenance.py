import json
import tempfile
import unittest
import zlib
from pathlib import Path

from libmn import provenance

EAC = """Exact Audio Copy V1.6 from 23. October 2020

EAC extraction logfile from 30. October 2026, 10:00

Track  1
     Copy CRC 0000000A
     Copy OK

Track  2
     Test CRC 0000000B
     Copy CRC 0000000B
     Copy OK
"""

XLD = """X Lossless Decoder version 20240511 (156.2)

Track 01
    CRC32 hash (test run)  : 0000000A
    CRC32 hash             : 0000000A
    CRC32 hash (skip zero) : 12345678
Track 02
    CRC32 hash             : 0000000B
"""


class Source(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.files = [self.d / "01.flac", self.d / "02.flac"]
        for f in self.files:
            f.write_bytes(b"")
        self.crcs = {self.files[0]: 0xA, self.files[1]: 0xB}
        self.crc = lambda f, start=0: self.crcs[f]
        self.cd = [{"rate": 44100, "bits": 16}] * 2

    def test_nothing_known(self):
        self.assertEqual(provenance.quick(self.d, self.cd), {})

    def test_flacmns_own_rip(self):
        (self.d / "rip.json").write_text(json.dumps({"date": "2026-10-30T10:00:00", "verdict": "ok"}))
        s = provenance.quick(self.d, self.cd)
        self.assertEqual((s["source"], s["label"], s["date"]), ("cd", "CD", "2026-10-30"))

    def test_a_cd_above_cd_resolution_is_not_a_cd(self):
        (self.d / "rip.json").write_text("{}")
        self.assertEqual(provenance.quick(self.d, [{"rate": 96000, "bits": 24}]), {})

    def test_records_and_tapes_from_transfer_json(self):
        (self.d / "transfer.json").write_text(
            json.dumps({"source": "vinyl", "created": "2026-10-29T20:00:00", "clean": {"x": 1}})
        )
        s = provenance.quick(self.d, [{"rate": 96000, "bits": 24}])
        self.assertEqual((s["label"], s["cleaned"]), ("Vinyl", True))
        (self.d / "transfer.json").write_text(json.dumps({"source": "digital"}))
        self.assertEqual(provenance.quick(self.d), {})  # Digital in isn't a physical source

    def test_eac_and_xld_logs_whose_crcs_match(self):
        for text in (EAC, XLD):
            (self.d / "rip a.log").write_text(text)
            self.assertEqual(provenance.quick(self.d, self.cd), {"pending": "EAC" if text is EAC else "XLD"})
            s = provenance.verify(self.d, self.files, self.cd, crc=self.crc)
            self.assertEqual(s["label"], "CD", s)
            self.assertIn("checksums match", s["how"])

    def test_an_eac_log_in_utf16(self):
        (self.d / "eac.log").write_bytes(b"\xff\xfe" + EAC.encode("utf-16-le"))
        self.assertEqual(provenance.verify(self.d, self.files, self.cd, crc=self.crc)["label"], "CD")

    def test_a_changed_file_loses_the_label(self):
        (self.d / "eac.log").write_text(EAC)
        self.crcs[self.files[1]] = 0xC
        s = provenance.verify(self.d, self.files, self.cd, crc=self.crc)
        self.assertNotIn("label", s)
        self.assertEqual(s["tracks"], [2])
        self.assertIn("don't match", s["mismatch"])

    def test_a_whole_disc_log(self):
        (self.d / "eac.log").write_text("Exact Audio Copy V1.6\n\nRange status and errors\n     Copy CRC 0000ABCD\n")
        self.crcs = {self.files[0]: 0xAB, self.files[1]: 0xCD}
        crc = lambda f, start=0: (start << 8) | self.crcs[f]
        self.assertEqual(provenance.verify(self.d, self.files, self.cd, crc=crc)["label"], "CD")

    def test_a_log_without_crcs_needs_a_cue_sheet_that_agrees(self):
        (self.d / "eac.log").write_text("Exact Audio Copy V0.95\n\nTrack 1\n  Copy OK\n")
        self.assertEqual(provenance.verify(self.d, self.files, self.cd, crc=self.crc), {})
        (self.d / "disc.cue").write_text(
            'FILE "01.flac" WAVE\n  TRACK 01 AUDIO\nFILE "02.flac" WAVE\n  TRACK 02 AUDIO\n'
        )
        s = provenance.verify(self.d, self.files, self.cd, crc=self.crc)
        self.assertEqual((s["label"], s["unchecked"]), ("CD", True))

    def test_flacs_own_rip_log_is_not_another_rippers(self):
        (self.d / "rip.log").write_text(EAC)
        self.assertEqual(provenance.quick(self.d, self.cd), {})


class Decoding(unittest.TestCase):
    @unittest.skipUnless(provenance.binaries.ffmpeg(), "ffmpeg not installed")
    def test_pcm_crc_is_the_crc_of_the_16_bit_pcm(self):
        import subprocess

        d = Path(tempfile.mkdtemp())
        pcm = bytes(range(256)) * 4 * 441
        (d / "a.raw").write_bytes(pcm)
        subprocess.run(
            [
                provenance.binaries.ffmpeg(),
                "-v",
                "error",
                "-f",
                "s16le",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-i",
                str(d / "a.raw"),
                str(d / "a.flac"),
            ],
            check=True,
        )
        self.assertEqual(provenance.pcm_crc(d / "a.flac"), zlib.crc32(pcm))
        self.assertEqual(provenance.pcm_crc(d / "a.flac", zlib.crc32(b"x")), zlib.crc32(pcm, zlib.crc32(b"x")))
