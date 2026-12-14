import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from libmn import binaries, integrity


def make_flac(path: Path, bits: int = 16, seconds: float = 2.0):
    rate = 44100
    t = np.arange(int(rate * seconds)) / rate
    x = (np.sin(2 * np.pi * 440 * t) * 0.5 * (2 ** (bits - 1) - 1)).astype(np.int32)
    pcm = np.repeat(x, 2)
    raw = path.with_suffix(".raw")
    path.parent.mkdir(parents=True, exist_ok=True)
    if bits == 16:
        raw.write_bytes(pcm.astype("<i2").tobytes())
    else:
        b = pcm.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3]
        raw.write_bytes(b.tobytes())
    subprocess.run(
        [
            binaries.ffmpeg(),
            "-v",
            "error",
            "-y",
            "-f",
            f"s{bits}le",
            "-acodec",
            f"pcm_s{bits}le",
            "-ar",
            str(rate),
            "-ac",
            "2",
            "-i",
            str(raw),
            "-sample_fmt",
            "s16" if bits == 16 else "s32",
            str(path),
        ],
        check=True,
    )
    raw.unlink()


@unittest.skipUnless(binaries.ffmpeg() or binaries.flac(), "neither flac nor ffmpeg is installed")
class Damage(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_a_good_file_and_a_damaged_one(self):
        good = self.root / "A" / "One" / "01.flac"
        bad = self.root / "A" / "One" / "02.flac"
        make_flac(good)
        make_flac(bad)
        self.assertEqual(integrity.test_file(good)[0], integrity.OK)
        data = bytearray(bad.read_bytes())
        data[len(data) // 2] ^= 0xFF  # one flipped byte in the audio
        bad.write_bytes(bytes(data))
        self.assertEqual(integrity.test_file(bad)[0], integrity.DAMAGED)
        report = integrity.scan(self.root, workers=2)
        self.assertEqual((report["files"], report["ok"]), (2, 1))
        self.assertEqual(report["damaged"][0]["folder"], "A/One")
        self.assertEqual(report["damaged"][0]["file"], "02.flac")

    def test_a_damaged_file_says_where_and_how_much(self):
        # owner, 2026-12-01: "add the details to the corrupt files to the health check"
        bad = self.root / "A" / "One" / "02.flac"
        make_flac(bad, seconds=6.0)
        data = bytearray(bad.read_bytes())
        data[len(data) // 2] ^= 0xFF
        bad.write_bytes(bytes(data))
        m = integrity.measure(bad)
        self.assertEqual(m["length"], 6.0)
        # what the tools report differs by build: one FFmpeg plays the frame garbled, another drops it; a flac build may
        # give no position. Whatever they say, it's one place, mid-file, under half a second
        self.assertLessEqual(len(m["at"]), 1, m)
        if m["at"]:
            self.assertTrue(2.0 < m["at"][0] < 4.0, m)
        self.assertTrue(0 <= m["lost"] < 0.5, m)
        self.assertTrue(0 <= m["affected"] < 0.5, m)
        entry = integrity.scan(self.root, workers=1)["damaged"][0]
        self.assertEqual((entry["at"], entry["affected"], entry["length"]), (m["at"], m["affected"], m["length"]))
        self.assertIn("tested_at", entry)

    def test_checking_the_listed_files_again(self):
        bad, gone, fine = (self.root / "A" / "One" / n for n in ("02.flac", "03.flac", "04.flac"))
        for f in (bad, fine):
            make_flac(f)
        data = bytearray(bad.read_bytes())
        data[len(data) // 2] ^= 0xFF
        bad.write_bytes(bytes(data))
        old = {"folder": "A/One", "detail": "corrupt audio"}
        report = {
            "files": 3,
            "ok": 0,
            "damaged": [{**old, "file": "02.flac"}, {**old, "file": "03.flac"}, {**old, "file": "04.flac"}],
            "misnamed": [],
        }
        done = integrity.recheck(self.root, report)
        self.assertEqual(
            [x["file"] for x in done["damaged"]], ["02.flac"], "a file that passes now, or is gone, leaves"
        )
        self.assertEqual((done["passed"], done["ok"]), (2, 1))
        self.assertIn("at", done["damaged"][0], "measured again")
        self.assertIn("rechecked_at", done)

    def test_an_id3v1_tag_after_the_audio_is_not_damage(self):
        # owner, 2026-12-01: an Elliott Smith album called "file cut short" in every song had all its audio; flac stops
        # on the ID3v1 tag after the last frame
        f = self.root / "E" / "S" / "03.flac"
        make_flac(f)
        tag = (
            b"TAG"
            + b"Clementine".ljust(30, b"\0")
            + b"Elliott Smith".ljust(30, b"\0")
            + b"\0" * 30
            + b"1995"
            + b"\0" * 30
            + b"\x03\xff"
        )
        f.write_bytes(f.read_bytes() + tag)
        self.assertEqual(integrity.test_file(f)[0], integrity.OK)
        data = bytearray(f.read_bytes())
        data[len(data) // 2] ^= 0xFF  # and damage before it still shows
        f.write_bytes(bytes(data))
        self.assertEqual(integrity.test_file(f)[0], integrity.DAMAGED)

    def test_without_a_checksum_a_damaged_or_cut_off_file_is_still_found(self):
        # 2026-12-03: an album whose encoder left the MD5 empty passed as "no checksum" with a file cut to half its
        # length and another with corrupt frames; each frame's CRC and STREAMINFO's length still say so
        def unsigned(name):
            f = self.root / "F" / "U" / name
            make_flac(f, seconds=4)
            data = bytearray(f.read_bytes())
            data[26:42] = bytes(16)
            f.write_bytes(bytes(data))
            return f

        ok, corrupt, cut = unsigned("01.flac"), unsigned("02.flac"), unsigned("03.flac")
        data = bytearray(corrupt.read_bytes())
        for i in range(len(data) // 2, len(data) // 2 + 3000, 7):
            data[i] ^= 0x5A
        corrupt.write_bytes(bytes(data))
        cut.write_bytes(cut.read_bytes()[: cut.stat().st_size // 2])
        self.assertEqual(integrity.test_file(ok), (integrity.NO_CHECKSUM, "no checksum in the file"))
        status, detail = integrity.test_file(corrupt)
        self.assertEqual(status, integrity.DAMAGED)
        self.assertTrue(detail.startswith("corrupt audio"), detail)
        status, detail = integrity.test_file(cut)
        self.assertEqual(status, integrity.DAMAGED)
        self.assertTrue(detail.startswith(("file cut short", "corrupt audio")), detail)
        report = integrity.scan(self.root)
        self.assertEqual(sorted(d["file"] for d in report["damaged"]), ["02.flac", "03.flac"])
        self.assertEqual(report["no_checksum"], [{"folder": "F/U", "files": 1}])

    def test_24_bit(self):
        f = self.root / "B" / "Hi" / "01.flac"
        make_flac(f, bits=24)
        self.assertEqual(integrity.test_file(f)[0], integrity.OK)

    def test_not_a_flac(self):
        f = self.root / "x.flac"
        f.write_bytes(b"nope")
        self.assertEqual(integrity.test_file(f)[0], integrity.DAMAGED)


@unittest.skipUnless(binaries.ffmpeg() and binaries.flac(), "flac and ffmpeg required")
class FromFindings(unittest.TestCase):
    """Scan audio's damage report from what its album pass already tested: the same report as scan, with
    only the files the album pass didn't reach tested again."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def flip(self, f: Path, spread: int = 1):
        data = bytearray(f.read_bytes())
        for i in range(len(data) // 2, len(data) // 2 + spread * 7, 7):
            data[i] ^= 0x5A
        f.write_bytes(bytes(data))

    def test_the_same_report_with_fewer_decodes(self):
        from unittest import mock

        a = self.root / "A" / "One"
        good, corrupt, cut, id3 = (a / f"0{n}.flac" for n in range(1, 5))
        for f in (good, corrupt, cut, id3):
            make_flac(f, seconds=4)
        self.flip(corrupt, 400)
        cut.write_bytes(cut.read_bytes()[: cut.stat().st_size // 2])
        id3.write_bytes(id3.read_bytes() + b"TAG" + bytes(125))  # an ID3v1 tag after the audio: whole
        unsigned = self.root / "B" / "Two" / "01.flac"
        make_flac(unsigned, seconds=4)
        data = bytearray(unsigned.read_bytes())
        data[26:42] = bytes(16)
        unsigned.write_bytes(bytes(data))
        misnamed = self.root / "B" / "Two" / "02.flac"
        misnamed.write_bytes(b"ID3\x04\0\0\0\0\0\0" + b"\xff\xfb\x90\x64" + bytes(4000))
        loose = self.root / "loose.flac"  # in no album the album pass reads: tested here
        make_flac(loose, seconds=2)

        # what the album pass answered for each song of its albums (service._finish_album)
        known = {str(f.resolve()): integrity.test_file(f)[:2] for f in (good, corrupt, cut, id3, unsigned, misnamed)}

        def same(report):
            keep = lambda x: {k: v for k, v in x.items() if k != "tested_at"}  # noqa: E731
            return {
                **{k: v for k, v in report.items() if k != "checked_at"},
                "damaged": sorted((keep(d) for d in report["damaged"]), key=lambda d: d["file"]),
            }

        tested = []
        real = integrity.test_file
        with mock.patch.object(integrity, "test_file", side_effect=lambda p: tested.append(p.name) or real(p)):
            new = integrity.from_findings(self.root, known, workers=1)
        old = integrity.scan(self.root, workers=1)
        self.assertEqual(same(new), same(old))
        self.assertEqual(sorted(d["file"] for d in new["damaged"]), ["02.flac", "03.flac"])
        self.assertEqual(new["misnamed"][0]["file"], "02.flac")
        self.assertEqual((new["ok"], new["no_checksum"]), (3, [{"folder": "B/Two", "files": 1}]))
        self.assertEqual(tested, ["loose.flac"], "only the file the album pass didn't reach is tested again")


class Reasons(unittest.TestCase):
    """Why a file is damaged, tersely, with where."""

    def test_flac_messages(self):
        crc = "x/02.flac: *** Got error code 2:FLAC__STREAM_DECODER_ERROR_STATUS_FRAME_CRC_MISMATCH after processing 761856 samples"
        self.assertEqual(integrity.reason(crc, 44100), "corrupt audio at 0:17")
        cut = (
            "x/a.flac: *** Got error code 0:FLAC__STREAM_DECODER_ERROR_STATUS_LOST_SYNC after processing 1605632 samples\n"
            "x/a.flac: ERROR during decoding\n          state = FLAC__STREAM_DECODER_END_OF_STREAM"
        )
        self.assertEqual(integrity.reason(cut, 44100), "file cut short at 0:36")
        self.assertEqual(
            integrity.reason("x/a.flac: ERROR, MD5 signature mismatch"), "audio doesn't match its checksum"
        )
        self.assertEqual(integrity.reason("corrupt audio at 0:17"), "corrupt audio at 0:17", "said once, it stays")
