"""libmn.tagfile: tags read and written without GPL code, checked against files ffmpeg makes and against mutagen
(a test-only dependency) reading what we write and writing what we read. The audio must never change."""

import hashlib
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from libmn import tagfile
from libmn.tagfile import TagError
from tests.helpers import wav_input

FFMPEG = shutil.which("ffmpeg")
try:
    import mutagen  # noqa: F401  (tests only)

    HAVE_MUTAGEN = True
except ImportError:
    HAVE_MUTAGEN = False

ENCODE = {
    "flac": ["-c:a", "flac"],
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "cbr.mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    "aac.m4a": ["-c:a", "aac", "-b:a", "256k"],
    "alac.m4a": ["-c:a", "alac"],
    "fast.m4a": ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"],
}


def _encoders() -> str:
    if not FFMPEG:
        return ""
    return subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout


CAN = _encoders()
NEED = unittest.skipUnless(FFMPEG and "libmp3lame" in CAN and " alac " in CAN, "ffmpeg with flac, lame, aac and alac")


def audio_md5(path: Path) -> str:
    """MD5 of the decoded audio: what must never change when tags do (raw PCM hashed here: the bundled ffmpeg has no
    md5 muxer)."""
    pcm = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(path), "-map", "0:a", "-c:a", "pcm_s32le", "-f", "s32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return hashlib.md5(pcm).hexdigest()


COVER = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + bytes(200) + b"\xff\xd9"  # bytes only; never decoded here


class _Files(unittest.TestCase):
    """Short test files made by ffmpeg, copied fresh for each test."""

    @classmethod
    def setUpClass(cls):
        cls.src = Path(tempfile.mkdtemp(prefix="tagfile-src-"))
        for name, args in ENCODE.items():
            subprocess.run(
                [
                    FFMPEG,
                    "-v",
                    "error",
                    "-y",
                    *wav_input(Path(tempfile.mkdtemp(prefix="tagfile-in-")) / "in.wav", 4),
                    "-ac",
                    "2",
                    *args,
                    str(cls.src / f"t.{name}"),
                ],
                check=True,
            )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.src, ignore_errors=True)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tagfile-"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def copy(self, name: str) -> Path:
        out = self.dir / f"t.{name}"
        shutil.copy(self.src / f"t.{name}", out)
        return out


@NEED
class TagfileTest(_Files):
    # ---- FLAC
    def test_flac_tags_and_pictures(self):
        path = self.copy("flac")
        before = audio_md5(path)
        f = tagfile.FlacFile(path)
        f["TITLE"] = "Héllo wörld"
        f["ARTIST"] = ["One", "Two"]
        f.add_picture(tagfile.Picture(COVER, "image/jpeg", 3, "Front cover", 600, 600, 24))
        f.save()
        g = tagfile.FlacFile(path)
        self.assertEqual(g.tags["TITLE"], ["Héllo wörld"])
        self.assertEqual(g.tags["ARTIST"], ["One", "Two"])
        self.assertEqual((g.pictures[0].data, g.pictures[0].width, g.pictures[0].desc), (COVER, 600, "Front cover"))
        self.assertEqual(audio_md5(path), before)

    def test_flac_grows_shrinks_and_keeps_audio(self):
        path = self.copy("flac")
        before, size = audio_md5(path), path.stat().st_size
        f = tagfile.FlacFile(path)
        f["COMMENT"] = "x" * 100_000  # past any padding: the file is rewritten
        f.save()
        self.assertGreater(path.stat().st_size, size + 90_000)  # less any padding the comment took
        grown = path.stat().st_size
        f = tagfile.FlacFile(path)
        del f["COMMENT"]
        f["TITLE"] = "Short"
        f.save()  # fits now: written in place, the rest becomes padding
        self.assertEqual(path.stat().st_size, grown)
        self.assertEqual(tagfile.FlacFile(path).first("title"), "Short")
        self.assertEqual(audio_md5(path), before)
        self.assertEqual(subprocess.run([shutil.which("flac") or "true", "-t", "-s", str(path)]).returncode, 0)

    def test_flac_keys_are_checked(self):
        f = tagfile.FlacFile(self.copy("flac"))
        with self.assertRaises(TagError):
            f["A=B"] = "x"

    def test_not_flac(self):
        with self.assertRaises(TagError):
            tagfile.FlacFile(self.copy("mp3"))

    def test_flac_streaminfo(self):
        f = tagfile.FlacFile(self.copy("flac"))
        self.assertEqual(
            (f.streaminfo.sample_rate, f.streaminfo.bits_per_sample, f.streaminfo.channels), (44100, 16, 2)
        )
        self.assertAlmostEqual(f.length, 4.0, places=2)
        self.assertTrue(f.streaminfo.md5_set)

    # ---- ID3 / MP3
    def test_id3_round_trip(self):
        for name in ("mp3", "cbr.mp3"):
            path = self.copy(name)
            before = audio_md5(path)
            t = tagfile.ID3(path)
            t.add(tagfile.text_frame("TIT2", "Tïtle"))
            t.add(tagfile.text_frame("TPE1", ["A", "B"]))
            t.add(tagfile.txxx_frame("MusicBrainz Album Id", "abc-123"))
            t.add(tagfile.apic_frame(COVER, "image/jpeg"))
            t.save()
            u = tagfile.ID3(path)
            self.assertEqual(u.text("TIT2"), "Tïtle")
            self.assertEqual(u.get("TPE1").text, ["A", "B"])
            self.assertEqual(u.text("TXXX:MusicBrainz Album Id"), "abc-123")
            self.assertEqual(
                (u.get("APIC").data, u.get("APIC").mime, u.get("APIC").picture_type), (COVER, "image/jpeg", 3)
            )
            u.add(tagfile.text_frame("TIT2", "x" * 5000))  # past the padding: rewritten
            u.save()
            u = tagfile.ID3(path)
            u.delall("APIC")
            u.add(tagfile.text_frame("TIT2", "Back"))
            u.save()  # in place
            self.assertEqual(tagfile.ID3(path).text("TIT2"), "Back")
            self.assertEqual(tagfile.ID3(path).getall("APIC"), [])
            self.assertEqual(audio_md5(path), before, name)

    def test_mp3_info(self):
        cbr = tagfile.mp3_info(self.copy("cbr.mp3"))
        self.assertEqual((cbr.mode, round(cbr.bitrate / 1000), cbr.sample_rate, cbr.channels), ("CBR", 192, 44100, 2))
        self.assertAlmostEqual(cbr.length, 4.0, delta=0.06)
        vbr = tagfile.mp3_info(self.copy("mp3"))
        self.assertEqual(vbr.mode, "VBR")
        self.assertAlmostEqual(vbr.length, 4.0, delta=0.06)

    # ---- MP4
    def test_mp4_write_read(self):
        for name in ("aac.m4a", "alac.m4a", "fast.m4a"):
            path = self.copy(name)
            before = audio_md5(path)
            m = tagfile.Mp4File(path)
            m.set_text("\xa9nam", "Nom")
            m.set_text("----:com.apple.iTunes:MusicBrainz Album Id", "mbid-1")
            m.set_pair("trkn", 3, 9)
            m.set_pair("disk", 1, 2)
            m.set_cover(COVER, "image/jpeg")
            m.save()
            m = tagfile.Mp4File(path)
            self.assertEqual((m.text("\xa9nam"), m.pair("trkn"), m.pair("disk")), ("Nom", (3, 9), (1, 2)), name)
            self.assertEqual(m.text("----:com.apple.iTunes:MusicBrainz Album Id"), "mbid-1")
            self.assertEqual(m.covers, [COVER])
            m.set_text("\xa9alb", "A" * 60_000)  # grows past any free space; faststart moves the audio
            m.save()
            m = tagfile.Mp4File(path)
            m.remove("\xa9alb")
            m.save()  # shrinks: a free atom takes the space
            m = tagfile.Mp4File(path)
            self.assertEqual(m.text("\xa9nam"), "Nom")
            self.assertEqual(m.text("\xa9alb"), "")
            self.assertEqual(audio_md5(path), before, name)

    def test_mp4_info(self):
        aac, alac = tagfile.Mp4File(self.copy("aac.m4a")), tagfile.Mp4File(self.copy("alac.m4a"))
        self.assertEqual((aac.codec, alac.codec), ("mp4a", "alac"))
        self.assertEqual((alac.bits, alac.sample_rate, alac.channels), (16, 44100, 2))
        # Apple's AAC encoder (the bundled ffmpeg's only one) adds about 65 ms of priming and padding
        self.assertAlmostEqual(aac.length, 4.0, delta=0.1)
        self.assertGreater(aac.bitrate, 100_000)

    def test_audio_info_and_cover(self):
        path = self.copy("flac")
        f = tagfile.FlacFile(path)
        f.add_picture(tagfile.Picture(COVER, "image/jpeg", 3))
        f.save()
        self.assertEqual(tagfile.front_cover(path), COVER)
        self.assertIsNone(tagfile.front_cover(self.copy("mp3")))
        self.assertEqual(tagfile.audio_info(path).sample_rate, 44100)


@NEED
@unittest.skipUnless(HAVE_MUTAGEN, "mutagen (dev dependency) for cross-checks")
class CrossCheckTest(_Files):
    """The same files read by mutagen after we write them, and read by us after mutagen writes them."""

    def test_flac_against_mutagen(self):
        from mutagen.flac import FLAC

        path = self.copy("flac")
        f = tagfile.FlacFile(path)
        f["TITLE"] = "Ünïcode"
        f["ARTIST"] = ["A", "B"]
        f.add_picture(tagfile.Picture(COVER, "image/png", 3, "Front cover", 10, 20, 24))
        f.save()
        m = FLAC(str(path))
        self.assertEqual((m["title"], m["artist"]), (["Ünïcode"], ["A", "B"]))
        self.assertEqual((m.pictures[0].data, m.pictures[0].mime, m.pictures[0].height), (COVER, "image/png", 20))
        m["ALBUM"] = "From mutagen"
        m.save()
        self.assertEqual(tagfile.FlacFile(path).first("ALBUM"), "From mutagen")
        self.assertEqual(tagfile.FlacFile(path).streaminfo.md5, f"{m.info.md5_signature:032x}")

    def test_id3_against_mutagen(self):
        from mutagen.id3 import ID3, TPE1, TXXX, UFID

        path = self.copy("mp3")
        t = tagfile.ID3(path)
        t.add(tagfile.text_frame("TIT2", "Tïtle"))
        t.add(tagfile.txxx_frame("CATALOGNUMBER", "CAT-1"))
        t.add(tagfile.apic_frame(COVER))
        t.save()
        m = ID3(str(path))
        self.assertEqual((m.version, m["TIT2"].text, m["TXXX:CATALOGNUMBER"].text), ((2, 4, 0), ["Tïtle"], ["CAT-1"]))
        self.assertEqual(m.getall("APIC")[0].data, COVER)
        m.add(TPE1(encoding=1, text="UTF-16 ärtist"))  # v2.3, UTF-16 with a BOM
        m.add(TXXX(encoding=1, desc="MusicBrainz Release Group Id", text="rg"))
        m.add(UFID(owner="http://musicbrainz.org", data=b"rec-id"))
        m.save(v2_version=3)
        ours = tagfile.ID3(path)
        self.assertEqual(ours.text("TPE1"), "UTF-16 ärtist")
        self.assertEqual(ours.text("TXXX:MusicBrainz Release Group Id"), "rg")
        self.assertEqual(ours.get("UFID:http://musicbrainz.org").data, b"rec-id")
        self.assertEqual(ours.get("APIC").data, COVER)

    def test_mp3_info_against_mutagen(self):
        from mutagen.mp3 import MP3

        for name in ("mp3", "cbr.mp3"):
            path = self.copy(name)
            m, ours = MP3(str(path)).info, tagfile.mp3_info(path)
            self.assertAlmostEqual(ours.length, m.length, places=2)
            self.assertEqual(round(ours.bitrate / 1000), round(m.bitrate / 1000), name)
            self.assertEqual(ours.mode, str(m.bitrate_mode).rsplit(".", 1)[-1])

    def test_mp4_against_mutagen(self):
        from mutagen.mp4 import MP4, MP4FreeForm

        for name in ("aac.m4a", "alac.m4a", "fast.m4a"):
            path = self.copy(name)
            m = MP4(str(path))
            m["\xa9cmt"] = ["kept"]
            m["----:com.apple.iTunes:ISRC"] = [MP4FreeForm(b"USXX10000001")]
            m.save()
            ours = tagfile.Mp4File(path)
            ours.set_text("\xa9nam", "Ours")
            ours.set_pair("trkn", 2, 5)
            ours.set_cover(COVER, "image/png")
            ours.save()
            m = MP4(str(path))
            self.assertEqual((m["\xa9nam"], m["trkn"], m["\xa9cmt"]), (["Ours"], [(2, 5)], ["kept"]), name)
            self.assertEqual(bytes(m["----:com.apple.iTunes:ISRC"][0]), b"USXX10000001")
            self.assertEqual((bytes(m["covr"][0]), m["covr"][0].imageformat), (COVER, 14))
            self.assertEqual(ours.codec == "alac", m.info.codec == "alac")
            self.assertAlmostEqual(ours.length, m.info.length, places=2)
            self.assertEqual(ours.bitrate, m.info.bitrate, name)


class HelpersTest(unittest.TestCase):
    def test_id3v2_size(self):
        self.assertEqual(tagfile.id3v2_size(b"ID3\x04\x00\x00\x00\x00\x02\x01"), 10 + 257)
        self.assertEqual(tagfile.id3v2_size(b"ID3\x04\x00\x10\x00\x00\x00\x0a"), 30)  # with a footer
        self.assertEqual(tagfile.id3v2_size(b"fLaC\x00\x00\x00\x22\x00\x00"), 0)

    def test_esds_bitrate(self):
        dec = bytes([4, 13, 0x40, 0x15]) + bytes(3) + struct.pack(">II", 320000, 256000)
        es = bytes([3, len(dec) + 3]) + b"\x00\x01\x00" + dec
        self.assertEqual(tagfile._esds_bitrate(es), 256000)


if __name__ == "__main__":
    unittest.main()


OGG_NEED = unittest.skipUnless(
    FFMPEG and "libvorbis" in CAN and "libopus" in CAN and HAVE_MUTAGEN,
    "ffmpeg with libvorbis and libopus, and mutagen",
)


@OGG_NEED
class OggTest(unittest.TestCase):
    """Ogg Vorbis and Opus: the comment header written again, small (same pages) and with a cover big enough to take
    more pages (every later page renumbered); the audio decodes the same, mutagen and ffmpeg read it."""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="tagfile-ogg-"))
        for ext, codec in (("ogg", "libvorbis"), ("opus", "libopus")):
            subprocess.run(
                [
                    FFMPEG,
                    "-v",
                    "error",
                    "-y",
                    *wav_input(Path(tempfile.mkdtemp(prefix="tagfile-in-")) / "in.wav", 6),
                    "-ac",
                    "2",
                    "-c:a",
                    codec,
                    str(cls.dir / f"src.{ext}"),
                ],
                check=True,
            )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_round_trips(self):
        import mutagen

        big = bytes(range(256)) * 1200  # ~300 KB: the comment header spans many pages
        for ext, codec, rate in (("ogg", "vorbis", 44100), ("opus", "opus", 48000)):
            with self.subTest(ext):
                path = self.dir / f"t.{ext}"
                shutil.copy(self.dir / f"src.{ext}", path)
                before = audio_md5(path)
                o = tagfile.OggFile(path)
                self.assertEqual((o.codec, o.sample_rate, o.channels), (codec, rate, 2))
                self.assertAlmostEqual(o.length, 6.0, delta=0.05)
                o["TITLE"] = "Café"
                o["ARTIST"] = ["A", "B"]
                o.save()
                self.assertEqual(audio_md5(path), before)
                m = mutagen.File(str(path))
                self.assertEqual((m["title"], m["artist"]), (["Café"], ["A", "B"]))
                o = tagfile.OggFile(path)
                o.add_picture(tagfile.Picture(big, "image/jpeg", 3, "Front cover", 1, 1, 24))
                o.save()
                self.assertEqual(audio_md5(path), before)
                self.assertEqual(tagfile.front_cover(path), big)
                self.assertEqual(len(mutagen.File(str(path))["METADATA_BLOCK_PICTURE"]), 1)
                o = tagfile.OggFile(path)
                o.clear_pictures()
                o.save()
                self.assertEqual(audio_md5(path), before)
                self.assertAlmostEqual(tagfile.OggFile(path).length, 6.0, delta=0.05)
                m = mutagen.File(str(path))
                self.assertNotIn("METADATA_BLOCK_PICTURE", m)
                m["ALBUM"] = "From mutagen"
                m.save()
                self.assertEqual(tagfile.OggFile(path).first("ALBUM"), "From mutagen")
                ok = subprocess.run(
                    [FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True
                )
                self.assertEqual(ok.stderr.strip(), "", "ffmpeg reads every page without a checksum error")

    def test_ogg_flac_round_trips(self):
        import mutagen

        src = self.dir / "flacsrc.ogg"
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", *wav_input(self.dir / "in.wav", 6), "-ac", "2", "-c:a", "flac", str(src)],
            check=True,
        )
        big = bytes(range(256)) * 1200  # the picture block takes many pages
        path = self.dir / "t-flac.ogg"
        shutil.copy(src, path)
        before = audio_md5(path)
        o = tagfile.OggFile(path)
        self.assertEqual((o.codec, o.sample_rate, o.channels, o.bits), ("flac", 44100, 2, 16))
        self.assertAlmostEqual(o.length, 6.0, delta=0.05)
        o["TITLE"] = "Café"
        o["ARTIST"] = ["A", "B"]
        o.save()
        self.assertEqual(audio_md5(path), before)
        m = mutagen.File(str(path))
        self.assertEqual((type(m).__name__, m["title"], m["artist"]), ("OggFLAC", ["Café"], ["A", "B"]))
        o = tagfile.OggFile(path)
        o.add_picture(tagfile.Picture(big, "image/jpeg", 3, "Front cover", 1, 1, 24))
        o.save()
        self.assertEqual(audio_md5(path), before)
        self.assertEqual(tagfile.front_cover(path), big)
        self.assertEqual(mutagen.File(str(path))["title"], ["Café"])
        o = tagfile.OggFile(path)
        self.assertEqual(int.from_bytes(o.packets[0][7:9], "big"), len(o.packets) - 1, "the header count is kept right")
        o = tagfile.OggFile(path)
        o.clear_pictures()
        o.save()
        self.assertEqual(audio_md5(path), before)
        self.assertEqual(tagfile.OggFile(path).pictures, [])
        self.assertEqual(tagfile.OggFile(path).first("TITLE"), "Café")
        ok = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
        self.assertEqual(ok.stderr.strip(), "", "ffmpeg reads every page without a checksum error")

    # -- files that must be refused, not rewritten (a refused save leaves the file as it was, and playable)

    def decodes(self, path):
        ok = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
        self.assertEqual(ok.stderr.strip(), "", f"ffmpeg can't decode {path.name}")

    def make(self, name, codec, ext="ogg"):
        out = self.dir / f"{name}.{ext}"
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", *wav_input(self.dir / "in.wav", 3), "-ac", "2", "-c:a", codec, str(out)],
            check=True,
        )
        return out

    def test_more_than_one_stream_is_refused(self):
        for codec in ("libvorbis", "flac"):
            with self.subTest(codec):
                one = self.make(f"mux-in-{codec}", codec)
                path = self.dir / f"mux-{codec}.ogg"
                subprocess.run(
                    [FFMPEG, "-v", "error", "-y", "-i", str(one), "-i", str(one), "-map", "0", "-map", "1",
                     "-c:a", codec, str(path)],
                    check=True,
                )
                before = path.read_bytes()
                with self.assertRaisesRegex(TagError, "more than one stream"):
                    tagfile.OggFile(path)
                self.assertEqual(path.read_bytes(), before)
                self.decodes(path)

    def test_a_second_editor_opened_before_a_save_is_refused(self):
        jpg = self.dir / "noise.jpg"  # a real picture, big enough that the header takes more pages
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "nullsrc=s=640x640,geq=random(1)*255:128:128",
             "-frames:v", "1", str(jpg)],
            check=True,
        )
        big = jpg.read_bytes()
        self.assertGreater(len(big), 100_000)
        for name, codec, ext in (("vorbis", "libvorbis", "ogg"), ("opus", "libopus", "opus"), ("flac", "flac", "ogg")):
            with self.subTest(name):
                path = self.make(f"stale-{name}", codec, ext)
                first, second = tagfile.OggFile(path), tagfile.OggFile(path)
                first.add_picture(tagfile.Picture(big, "image/jpeg", 3, "Front cover", 1, 1, 24))
                first.save()  # the header now takes more pages, so the audio starts later
                self.decodes(path)
                after = path.read_bytes()
                second["TITLE"] = "Late"
                with self.assertRaisesRegex(TagError, "changed"):
                    second.save()
                self.assertEqual(path.read_bytes(), after)
                self.decodes(path)

    def test_audio_on_the_last_header_page_is_refused(self):
        src = self.make("shared-src", "flac")
        raw = src.read_bytes()
        pages, pos = [], 0
        with open(src, "rb") as f:
            while (pg := tagfile._read_page(f, src.name)) is not None:
                pages.append(pg)
        self.assertGreater(len(pages), 2)
        head, audio = pages[1], pages[2]
        self.assertLessEqual(len(head.lacing) + len(audio.lacing), 255)
        merged = tagfile.OggPage(0, audio.granule, head.serial, head.seq, head.lacing + audio.lacing, head.data + audio.data)
        out = pages[0].bytes() + merged.bytes()
        for pg in pages[3:]:
            pg.seq -= 1
            out += pg.bytes()
        path = self.dir / "shared.ogg"
        path.write_bytes(out)
        self.decodes(path)
        with self.assertRaisesRegex(TagError, "audio begins on a header page"):
            tagfile.OggFile(path)
        self.assertEqual(path.read_bytes(), out)

    KINDS = (("vorbis", "libvorbis", "ogg"), ("opus", "libopus", "opus"), ("flac", "flac", "ogg"))

    def big_picture(self):
        jpg = self.dir / "noise2.jpg"
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "nullsrc=s=640x640,geq=random(1)*255:128:128",
             "-frames:v", "1", str(jpg)],
            check=True,
        )
        return tagfile.Picture(jpg.read_bytes(), "image/jpeg", 3, "Front cover", 640, 640, 24)

    def pages_of(self, path):
        out = []
        with open(path, "rb") as f:
            while (pg := tagfile._read_page(f, path.name)) is not None:
                out.append(pg)
        return out

    def test_a_save_landing_between_the_check_and_the_rewrite_never_loses_audio(self):
        pic = self.big_picture()
        for name, codec, ext in self.KINDS:
            with self.subTest(name):
                path = self.make(f"race-{name}", codec, ext)
                before = audio_md5(path)
                mine, other = tagfile.OggFile(path), tagfile.OggFile(path)
                mine["TITLE"] = "Mine"
                real, fired = tagfile._paginate, []

                def paginate(*args, **kw):
                    if not fired:  # the other save lands after this one has checked the file
                        fired.append(1)
                        other.add_picture(pic)
                        other.save()
                    return real(*args, **kw)

                with mock.patch.object(tagfile, "_paginate", paginate):
                    try:
                        mine.save()
                    except TagError:
                        pass  # refusing is fine; losing audio isn't
                self.decodes(path)
                self.assertEqual(audio_md5(path), before)

    def test_a_flac_header_count_that_disagrees_with_the_last_block_flag_is_refused(self):
        for count in (1, 0):
            with self.subTest(count=count):
                src = self.make(f"flag-src-{count}", "flac")
                pages = self.pages_of(src)
                ident = pages[0]
                data = bytearray(ident.data)
                data[7:9] = count.to_bytes(2, "big")
                pages[0] = tagfile.replace(ident, data=bytes(data))
                comment = bytearray(pages[1].data)
                self.assertTrue(comment[0] & 0x80, "ffmpeg's comment block is the last one")
                comment[0] &= 0x7F  # the flag says more blocks follow; the first audio frame (0xff) is next
                pages[1] = tagfile.replace(pages[1], data=bytes(comment))
                # the first audio frame alone on its page, so it ends the scan the way a last block would
                audio = pages[2]
                n = next(i for i, seg in enumerate(audio.lacing) if seg < 255) + 1
                size = sum(audio.lacing[:n])
                one = tagfile.OggPage(0, 4096, audio.serial, audio.seq, audio.lacing[:n], audio.data[:size])
                rest = tagfile.replace(audio, seq=audio.seq + 1, lacing=audio.lacing[n:], data=audio.data[size:])
                pages[2:3] = [one, rest]
                for pg in pages[4:]:
                    pg.seq += 1
                path = self.dir / f"flag-{count}.ogg"
                path.write_bytes(b"".join(pg.bytes() for pg in pages))
                before = path.read_bytes()
                with self.assertRaisesRegex(TagError, "audio begins on a header page|disagree"):
                    tagfile.OggFile(path)
                self.assertEqual(path.read_bytes(), before)

    def test_a_damaged_page_is_not_made_valid_by_a_save(self):
        pic = self.big_picture()
        for name, codec, ext in self.KINDS:
            with self.subTest(name):
                path = self.make(f"crc-{name}", codec, ext)
                raw = bytearray(path.read_bytes())
                last = self.pages_of(path)[-1]
                raw[last.offset + 27 + len(last.lacing) + 1] ^= 0x55  # a byte of the last page's data
                path.write_bytes(bytes(raw))
                before = path.read_bytes()
                o = tagfile.OggFile(path)
                o.add_picture(pic)  # the header takes more pages, so every later page is renumbered
                with self.assertRaisesRegex(TagError, "damaged page"):
                    o.save()
                self.assertEqual(path.read_bytes(), before)

    def test_not_ogg(self):
        path = self.dir / "x.ogg"
        path.write_bytes(b"not an ogg file at all")
        with self.assertRaises(TagError):
            tagfile.OggFile(path)
