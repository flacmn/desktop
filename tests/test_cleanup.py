"""Library cleaning (Health check's Clean up and Inbox): any tag read and written (rawtags), the tidy rules, ReplayGain,
songs named from their tags with Undo, the CD found from track lengths and checked in the CUETools database, and the
Inbox from arrival to filing."""

import os
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import numpy as np

from libmn import cdcheck, inbox, loudness, organize, provenance, rawtags, tidy
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC, pcm_wav

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")


def tone_flac(path: Path, samples: int, *, freq: float = 440.0, level: float = 0.3, rate: int = 44100, **tags) -> Path:
    """A stereo 16-bit FLAC of exactly `samples` samples, tagged."""
    t = np.arange(samples) / rate
    x = (level * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    wav = path.with_suffix(".wav")
    wav.write_bytes(pcm_wav(np.stack([x, x * 0.9], axis=1), rate))
    subprocess.run(["flac", "-s", "-f", "-o", str(path), str(wav)], check=True)
    wav.unlink()
    if tags:
        from mutagen.flac import FLAC

        f = FLAC(path)
        for k, v in tags.items():
            f[k] = v
        f.save()
    return path


def pcm_bytes(path: Path) -> bytes:
    return subprocess.run(
        ["flac", "-d", "-s", "-c", "--force-raw-format", "--endian=little", "--sign=signed", str(path)],
        check=True,
        capture_output=True,
    ).stdout


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
                "LIBMN_TRASH": str(base / "Trash"),
            },
        )
        self.env.start()
        self.root = base / "Music"
        self.root.mkdir()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


@NEED
class RawTags(Env):
    def test_any_tag_round_trips_in_every_format_and_keeps_the_rest(self):
        from tests import messy

        f = messy.flac(self.root / "a.flac", TITLE="Song", ARTIST="Someone")
        m = self.root / "a.mp3"
        m.write_bytes(messy.audio("mp3"))
        a = self.root / "a.m4a"
        a.write_bytes(messy.audio("m4a"))
        for p in (f, m, a):
            rawtags.write(
                p,
                {
                    "TITLE": "Song",
                    "REPLAYGAIN_ALBUM_GAIN": "-6.50 dB",
                    "ARTISTSORT": "Someone",
                    "COMMENT": "Ripped by me",
                },
            )
            tags = rawtags.read(p)
            self.assertEqual(tags["REPLAYGAIN_ALBUM_GAIN"], ["-6.50 dB"], p.suffix)
            self.assertEqual(tags["ARTISTSORT"], ["Someone"], p.suffix)
            self.assertEqual(tags["COMMENT"], ["Ripped by me"], p.suffix)
            rawtags.write(p, {"COMMENT": None})
            tags = rawtags.read(p)
            self.assertNotIn("COMMENT", tags, p.suffix)
            self.assertEqual(tags["TITLE"], ["Song"], p.suffix)
        # read back by mutagen as players would: the MP3's ReplayGain as a TXXX frame
        from mutagen.id3 import ID3

        self.assertEqual(str(ID3(m).getall("TXXX:REPLAYGAIN_ALBUM_GAIN")[0]), "-6.50 dB")

    def test_the_numbers_are_left_to_the_tag_editor(self):
        from tests import messy

        f = messy.flac(self.root / "a.flac", TITLE="Song")
        with self.assertRaises(rawtags.RawTagError):
            rawtags.write(f, {"TRACKNUMBER": "3"})


@NEED
class Tidy(Env):
    def setUp(self):
        super().setUp()
        from tests import messy

        flac = messy.flac
        k = self.root / "Kendrick Lamar" / "good kid"
        flac(
            k / "01.flac",
            TITLE="Poetic Justice (feat. Drake)",
            ARTIST="Kendrick Lamar",
            ALBUMARTIST="Kendrick Lamar",
            ALBUM="good kid",
            TRACKNUMBER="1",
            COMMENT="Ripped by XYZ, www.example.com",
        )
        flac(
            k / "02.flac",
            TITLE="Money  Trees ",
            ARTIST="Kendrick Lamar",
            ALBUMARTIST="Kendrick Lamar",
            ALBUM="good kid",
            TRACKNUMBER="2",
            ENCODEDBY="someone",
            COMMENT="Recorded live at home",
        )
        b = self.root / "Bjork" / "Homogenic"
        flac(b / "01.flac", TITLE="HUNTER", ARTIST="Bjork", ALBUMARTIST="Bjork", ALBUM="HOMOGENIC", TRACKNUMBER="1")
        flac(
            b / "02.flac",
            TITLE="ALL IS FULL OF LOVE",
            ARTIST="Bjork",
            ALBUMARTIST="Bjork",
            ALBUM="HOMOGENIC",
            TRACKNUMBER="2",
        )
        p = self.root / "Björk" / "Post"
        for i in (1, 2, 3):
            flac(
                p / f"0{i}.flac",
                TITLE=f"Song {i}",
                ARTIST="Björk",
                ALBUMARTIST="Björk",
                ALBUM="Post",
                TRACKNUMBER=str(i),
            )
        flac(
            self.root / "Kendrick Lamar" / "DAMN" / "01.flac",
            TITLE="DNA.",
            ARTIST="Kendrick Lamar",
            ALBUMARTIST="Kendrick Lamar",
            ALBUM="DAMN.",
            TRACKNUMBER="1",
            MUSICBRAINZ_ALBUMID="x",
        )
        flac(
            self.root / "Kendrick Lamar" / "DAMN" / "02.flac",
            TITLE="HUMBLE.",
            ARTIST="Kendrick Lamar",
            ALBUMARTIST="Kendrick Lamar",
            ALBUM="DAMN.",
            TRACKNUMBER="2",
            MUSICBRAINZ_ALBUMID="x",
        )
        flac(
            self.root / "The Beatles" / "Abbey Road" / "01.flac",
            TITLE="Come Together",
            ARTIST="The Beatles",
            ALBUMARTIST="The Beatles",
            ALBUM="Abbey Road",
            TRACKNUMBER="1",
            MUSICBRAINZ_ALBUMARTISTID="b10bbbfc",
        )

    def found(self, scan):
        return {(c["rule"], c["path"], c["key"]): c["new"] for c in scan["changes"]}

    def test_each_rule_finds_what_it_should_and_nothing_more(self):
        class MB:
            def artist(self, artist_id):
                return {"sort-name": "Beatles, The"} if artist_id == "b10bbbfc" else {}

        s = tidy.scan(self.root, mb_client=MB())
        f = self.found(s)
        self.assertEqual(f[("feat", "Kendrick Lamar/good kid/01.flac", "TITLE")], ["Poetic Justice"])
        self.assertEqual(f[("feat", "Kendrick Lamar/good kid/01.flac", "ARTIST")], ["Kendrick Lamar feat. Drake"])
        self.assertEqual(f[("spaces", "Kendrick Lamar/good kid/02.flac", "TITLE")], ["Money Trees"])
        self.assertIsNone(f[("junk", "Kendrick Lamar/good kid/01.flac", "COMMENT")])
        self.assertIsNone(f[("junk", "Kendrick Lamar/good kid/02.flac", "ENCODEDBY")])
        self.assertNotIn(("junk", "Kendrick Lamar/good kid/02.flac", "COMMENT"), f)  # a real comment stays
        self.assertEqual(f[("caps", "Bjork/Homogenic/02.flac", "TITLE")], ["All Is Full of Love"])
        self.assertEqual(f[("caps", "Bjork/Homogenic/01.flac", "ALBUM")], ["Homogenic"])
        self.assertFalse(any(k[0] == "caps" and "DAMN" in k[1] for k in f))  # matched to MusicBrainz: its own capitals
        self.assertEqual(f[("spelling", "Bjork/Homogenic/01.flac", "ARTIST")], ["Björk"])
        self.assertFalse(any(k[0] == "spelling" and k[1].startswith("Björk/") for k in f))
        self.assertEqual(f[("sort", "The Beatles/Abbey Road/01.flac", "ALBUMARTISTSORT")], ["Beatles, The"])
        self.assertEqual({r["rule"]: r["count"] for r in s["rules"]}["feat"], 2)

    def test_only_the_ticked_rules_are_written_and_undo_puts_back_every_tag(self):
        before = {p: rawtags.read(p) for p in self.root.rglob("*.flac")}
        s = tidy.scan(self.root)
        chosen = [c for c in s["changes"] if c["rule"] in ("spaces", "junk", "spelling")]
        r = tidy.apply(self.root, chosen)
        self.assertFalse(r["problems"])
        t2 = rawtags.read(self.root / "Kendrick Lamar" / "good kid" / "02.flac")
        self.assertEqual(t2["TITLE"], ["Money Trees"])
        self.assertNotIn("ENCODEDBY", t2)
        t1 = rawtags.read(self.root / "Kendrick Lamar" / "good kid" / "01.flac")
        self.assertEqual(t1["TITLE"], ["Poetic Justice (feat. Drake)"])  # feat wasn't ticked
        self.assertEqual(rawtags.read(self.root / "Bjork" / "Homogenic" / "01.flac")["ALBUMARTIST"], ["Björk"])
        undone = tidy.undo(self.root, tidy.history(self.root)[0]["journal"])
        self.assertFalse(undone["problems"])
        self.assertEqual({p: rawtags.read(p) for p in self.root.rglob("*.flac")}, before)

    def test_two_rules_on_one_tag_add_up_and_a_tag_changed_meanwhile_is_left(self):
        p = self.root / "Kendrick Lamar" / "good kid" / "01.flac"
        rawtags.write(p, {"TITLE": "Poetic  Justice (feat. Drake)"})
        s = tidy.scan(self.root)
        r = tidy.apply(self.root, [c for c in s["changes"] if c["path"].endswith("good kid/01.flac")])
        self.assertEqual(rawtags.read(p)["TITLE"], ["Poetic Justice"])
        self.assertFalse(r["problems"])
        q = self.root / "Kendrick Lamar" / "good kid" / "02.flac"
        s = tidy.scan(self.root)
        rawtags.write(q, {"TITLE": "Changed by hand"})
        r = tidy.apply(self.root, [c for c in s["changes"] if c["path"].endswith("good kid/02.flac")])
        self.assertEqual(rawtags.read(q)["TITLE"], ["Changed by hand"])
        self.assertTrue(any("title changed" in x["reason"] for x in r["problems"]))

    def test_a_song_renamed_after_the_look_is_skipped_saying_so(self):
        p = self.root / "Kendrick Lamar" / "good kid" / "01.flac"
        rawtags.write(p, {"TITLE": "Poetic  Justice"})
        s = tidy.scan(self.root)
        p.rename(p.with_name("01 - Poetic Justice.flac"))  # Name songs, between the look and the write
        r = tidy.apply(self.root, [c for c in s["changes"] if c["path"].endswith("good kid/01.flac")])
        self.assertEqual(r["changes"], 0)
        self.assertEqual([x["reason"] for x in r["problems"]], ["moved or renamed since the look"])

    def test_garbled_accents_and_track_numbers_in_titles(self):
        from tests import messy

        a = self.root / "Luiz Bonfa" / "Introspection"
        bad = lambda t: t.encode("utf-8").decode("latin-1")  # noqa: E731  UTF-8 read as Latin-1
        messy.flac(
            a / "01.flac",
            TITLE=bad("Manhã de Carnaval"),
            ARTIST=bad("Luiz Bonfá"),
            ALBUM="Introspection",
            ALBUMARTIST=bad("Luiz Bonfá"),
            TRACKNUMBER="1",
        )
        messy.flac(
            a / "02.flac",
            TITLE="02 - Saudade",
            ARTIST=bad("Luiz Bonfá"),
            ALBUM="Introspection",
            ALBUMARTIST=bad("Luiz Bonfá"),
            TRACKNUMBER="2/8",
        )
        messy.flac(a / "03.flac", TITLE="1979 - Live", ARTIST="Luiz Bonfá", ALBUM="Introspection", TRACKNUMBER="3")
        s = tidy.scan(self.root)
        f = self.found(s)
        self.assertEqual(f[("encoding", "Luiz Bonfa/Introspection/01.flac", "TITLE")], ["Manhã de Carnaval"])
        self.assertEqual(f[("encoding", "Luiz Bonfa/Introspection/01.flac", "ARTIST")], ["Luiz Bonfá"])
        self.assertEqual(f[("numbers", "Luiz Bonfa/Introspection/02.flac", "TITLE")], ["Saudade"])
        self.assertNotIn(("numbers", "Luiz Bonfa/Introspection/03.flac", "TITLE"), f)  # not its own number
        self.assertFalse(any(k[0] == "encoding" and k[1].endswith("03.flac") for k in f))  # already right
        tidy.apply(self.root, [c for c in s["changes"] if c["rule"] in ("encoding", "numbers")])
        self.assertEqual(rawtags.read(a / "01.flac")["ARTIST"], ["Luiz Bonfá"])
        self.assertEqual(rawtags.read(a / "02.flac")["TITLE"], ["Saudade"])
        self.assertEqual(tidy.unmangle("Donâ€™t Stop"), "Don’t Stop")
        self.assertEqual(tidy.unmangle("Café"), "")
        self.assertEqual(tidy.unmangle("Björk"), "")

    def test_the_look_says_where_it_is_while_it_asks_for_sort_names(self):
        seen = []
        tidy.scan(self.root, progress=seen.append)
        rules = [e for e in seen if e.get("step") == "rules"]
        self.assertEqual(len(rules), len({e["folder"] for e in seen if e.get("step") != "rules"}))
        self.assertEqual(rules[-1]["index"], rules[-1]["total"])

    def test_title_case_keeps_small_words_numbers_and_roman_numerals(self):
        self.assertEqual(tidy.title_case("THE END OF THE WORLD"), "The End of the World")
        self.assertEqual(tidy.title_case("PART II: THE RETURN"), "Part II: The Return")
        self.assertEqual(tidy.title_case("DON'T STOP ME NOW (LIVE)"), "Don't Stop Me Now (Live)")
        self.assertEqual(tidy.title_case("1ST OF THE MONTH"), "1st of the Month")
        self.assertEqual(tidy.strip_feat("Song [ft. A & B]"), ("Song", "A & B"))
        self.assertEqual(tidy.strip_feat("With or Without You"), ("With or Without You", ""))
        self.assertEqual(tidy.sort_name("The Beatles"), "Beatles, The")
        self.assertEqual(tidy.sort_name("A Tribe Called Quest"), "")


@NEED
class Renames(Env):
    def setUp(self):
        super().setUp()
        from tests import messy

        self.messy = messy
        a = self.root / "Björk" / "Post"
        for i in (1, 2):
            messy.flac(a / f"track{i}.flac", TITLE=f"Song: {i}", ARTIST="Björk", ALBUM="Post", TRACKNUMBER=str(i))
        messy.flac(a / "untagged.flac")
        (a / "folder.jpg").write_bytes(messy.image((600, 600)))
        b = self.root / "Someone" / "Double"
        for d in (1, 2):
            messy.flac(b / f"d{d}.flac", TITLE=f"Disc {d}", ALBUM="Double", TRACKNUMBER="1", DISCNUMBER=str(d))

    def test_songs_are_named_from_their_tags_and_undo_puts_the_names_back(self):
        before = {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}
        plan = organize.rename_plan(self.root)
        moves = {m["from"]: m["to"] for m in plan["moves"]}
        self.assertEqual(moves["Björk/Post/track1.flac"], "Björk/Post/01 - Song - 1.flac")
        self.assertEqual(moves["Björk/Post/folder.jpg"], "Björk/Post/cover.jpg")
        self.assertEqual(moves["Someone/Double/d2.flac"], "Someone/Double/2-01 - Disc 2.flac")
        self.assertNotIn("Björk/Post/untagged.flac", moves)  # no tags: keeps its name
        done = organize.apply_renames(self.root, None, plan["token"])
        self.assertEqual(len(done["moved"]), len(moves))
        self.assertTrue((self.root / "Björk" / "Post" / "cover.jpg").is_file())
        hist = organize.history()[0]
        self.assertEqual(hist["kind"], "rename")
        organize.undo(self.root, hist["journal"])
        self.assertEqual({p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_a_rename_waits_for_a_new_look_when_the_folder_changed(self):
        plan = organize.rename_plan(self.root)
        self.messy.flac(self.root / "Björk" / "Post" / "track1.flac", TITLE="Other", TRACKNUMBER="1")
        with self.assertRaises(organize.OrganizeError):
            organize.apply_renames(self.root, None, plan["token"])

    def test_a_name_taken_by_another_file_is_never_written_over(self):
        self.messy.flac(self.root / "Björk" / "Post" / "01 - Song - 1.flac", TITLE="Song: 9", TRACKNUMBER="9")
        plan = organize.rename_plan(self.root)
        self.assertTrue(any(p["path"] == "Björk/Post/track1.flac" for p in plan["problems"]))

    def test_sorting_can_name_the_songs_it_moves(self):
        self.messy.flac(
            self.root / "Downloads" / "x.flac",
            TITLE="Hunter",
            ARTIST="Björk",
            ALBUM="Homogenic",
            TRACKNUMBER="1",
            DATE="1997",
        )
        p = organize.plan(
            self.root,
            [{"paths": ["Downloads/x.flac"], "artist": "Björk", "album": "Homogenic", "year": "1997"}],
            rename=True,
        )
        self.assertEqual(p["moves"][0]["to"], "Björk/Homogenic (1997)/01 - Hunter.flac")


@NEED
class Loudness(Env):
    def test_album_gain_and_track_gains_are_written_to_reference(self):
        a = self.root / "A" / "B"
        loud = tone_flac(a / "1.flac", 44100 * 3, level=0.5, TITLE="Loud")
        quiet = tone_flac(a / "2.flac", 44100 * 3, level=0.05, TITLE="Quiet")
        r = loudness.album([loud, quiet])
        self.assertEqual(r["songs"], 2)
        t1, t2 = rawtags.read(loud), rawtags.read(quiet)
        g1 = float(t1["REPLAYGAIN_TRACK_GAIN"][0].split()[0])
        g2 = float(t2["REPLAYGAIN_TRACK_GAIN"][0].split()[0])
        self.assertAlmostEqual(g2 - g1, 20.0, delta=0.3)  # a tenth of the level is 20 dB quieter
        self.assertEqual(t1["REPLAYGAIN_ALBUM_GAIN"], t2["REPLAYGAIN_ALBUM_GAIN"])
        album = float(t1["REPLAYGAIN_ALBUM_GAIN"][0].split()[0])
        self.assertTrue(g1 < album < g2)
        self.assertAlmostEqual(album, r["gain"], places=2)
        self.assertAlmostEqual(float(t1["REPLAYGAIN_TRACK_PEAK"][0]), 0.5, delta=0.02)
        self.assertEqual(t1["TITLE"], ["Loud"])
        self.assertTrue(loudness.has_gain([loud, quiet]))

    def test_the_album_average_weighs_by_energy_and_length(self):
        same = loudness.album_lufs([{"lufs": -10, "seconds": 100}, {"lufs": -10, "seconds": 5}])
        self.assertAlmostEqual(same, -10, places=6)
        mixed = loudness.album_lufs([{"lufs": -10, "seconds": 100}, {"lufs": -30, "seconds": 100}])
        self.assertAlmostEqual(mixed, -10 + 10 * np.log10(0.505), places=3)


class FakeCTDB:
    """db.cuetools.net's lookup2.php: answers with the rips it was given."""

    def __init__(self, entries):
        self.entries, self.asked = entries, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.asked.append(params)
        body = (
            '<?xml version="1.0"?><ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#">'
            + "".join(
                f'<entry confidence="{c}" crc32="{crc}" id="1" npar="8" stride="5880" toc="{params["toc"]}"/>'
                for crc, c in self.entries
            )
            + "</ctdb>"
        )
        return mock.Mock(status_code=200 if self.entries else 404, content=body.encode())


@NEED
class CdCheck(Env):
    def setUp(self):
        super().setUp()
        self.album = self.root / "A" / "B"
        # three songs of whole sectors, as a CD rip's are
        self.files = [
            tone_flac(self.album / f"0{i}.flac", 588 * n, freq=220 * i, TITLE=f"S{i}", TRACKNUMBER=str(i))
            for i, n in ((1, 120), (2, 75), (3, 333))
        ]

    def expected_crc(self):
        pcm = b"".join(pcm_bytes(f) for f in self.files)
        total = len(pcm) // 4
        skip = 10 * 588
        return f"{zlib.crc32(pcm[skip * 4 : (total - (skip + total % skip)) * 4]) & 0xFFFFFFFF:08x}"

    def test_the_toc_comes_from_the_track_lengths(self):
        toc = cdcheck.toc_from_files(self.files)
        self.assertEqual([t.start for t in toc.tracks], [0, 120, 195])
        self.assertEqual(toc.leadout, 528)
        self.assertEqual(cdcheck.ctdb_toc(toc), "0:120:195:528")
        self.assertEqual(toc.toc_string(), "1 3 678 150 270 345")

    def test_not_a_cd_says_why(self):
        odd = tone_flac(self.root / "x.flac", 1000)
        with self.assertRaises(cdcheck.NotACd):
            cdcheck.toc_from_files([odd])
        hires = tone_flac(self.root / "y.flac", 588 * 10, rate=96000)
        with self.assertRaises(cdcheck.NotACd):
            cdcheck.toc_from_files([hires])

    def test_a_match_in_the_cuetools_database_earns_the_cd_label(self):
        crc = self.expected_crc()
        db = FakeCTDB([("deadbeef", 3), (crc, 12)])
        r = cdcheck.check_album(self.album, session=db)
        self.assertEqual(r["verdict"], "match")
        self.assertEqual((r["crc"], r["confidence"], r["others"]), (crc, 12, 15))
        self.assertEqual(db.asked[0]["toc"], "0:120:195:528")
        src = provenance.quick(self.album, [])
        self.assertEqual((src["label"], src["ctdb"]), ("CD", 12))
        # retagging doesn't lose it; different audio does
        rawtags.write(self.files[0], {"TITLE": "Renamed", "REPLAYGAIN_TRACK_GAIN": "-3.00 dB"})
        self.assertEqual(provenance.quick(self.album, []).get("label"), "CD")
        tone_flac(self.files[1], 588 * 75, freq=999)
        self.assertEqual(provenance.quick(self.album, []), {})

    def test_no_match_and_unknown_discs_say_so(self):
        self.assertEqual(cdcheck.check_album(self.album, session=FakeCTDB([("deadbeef", 4)]))["verdict"], "no-match")
        self.assertEqual(cdcheck.check_album(self.album, session=FakeCTDB([]))["verdict"], "unknown")
        self.assertFalse((self.album / cdcheck.SIDECAR).exists())

    def test_musicbrainz_is_asked_by_the_disc_and_its_track_lengths(self):
        toc = cdcheck.toc_from_files(self.files)

        class MB:
            asked = []

            def discid(self, disc_id, toc_text=""):
                self.asked.append((disc_id, toc_text))
                return {
                    "releases": [
                        {"id": "fuzzy", "media": [{"discs": []}]},
                        {"id": "exact", "media": [{"discs": [{"id": disc_id}]}]},
                    ]
                }

        mb = MB()
        self.assertEqual(cdcheck.musicbrainz_releases(mb, toc), [("exact", True), ("fuzzy", False)])
        self.assertEqual(mb.asked[0], (toc.disc_id(), "1 3 678 150 270 345"))
        near = cdcheck.toc_from_lengths(
            [
                {"format": "FLAC", "rate": 44100, "bits": 16, "length": 120 / 75, "track": 1},
                {"format": "FLAC", "rate": 44100, "bits": 16, "length": 75 / 75, "track": 2},
                {"format": "FLAC", "rate": 44100, "bits": 16, "length": 333 / 75, "track": 3},
            ]
        )
        self.assertEqual(near.toc_string(), toc.toc_string())
        self.assertIsNone(cdcheck.toc_from_lengths([{"format": "MP3", "rate": 44100, "length": 3, "track": 1}]))


KOB = [("So What", 3.0), ("Freddie Freeloader", 2.0)]


def kob_release(rid="rel-1"):
    return {
        "id": rid,
        "title": "Kind of Blue",
        "date": "1997",
        "country": "US",
        "status": "Official",
        "artist-credit": [{"name": "Miles Davis", "artist": {"id": "art-1", "name": "Miles Davis"}, "joinphrase": ""}],
        "release-group": {"id": "rg-1", "first-release-date": "1959-08-17", "title": "Kind of Blue"},
        "label-info": [{"label": {"name": "Columbia"}, "catalog-number": "CK 64935"}],
        "media": [
            {
                "format": "CD",
                "track-count": 2,
                "discs": [],
                "tracks": [
                    {"id": f"t{i}", "title": t, "length": int(s * 1000), "recording": {"id": f"r{i}", "title": t}}
                    for i, (t, s) in enumerate(KOB, 1)
                ],
            }
        ],
    }


class FakeMB:
    def __init__(self):
        self.covers = []

    def discid(self, disc_id, toc=""):
        return {"releases": []}

    def search_releases(self, artist, album, limit=15):
        return [{"id": "rel-1", "title": "Kind of Blue", "track-count": 2, "score": 100}]

    def search_recordings(self, artist, title, limit=15):
        return []

    def release(self, rid):
        return kob_release(rid)

    def cover(self, release_id, release_group_id="", size="1200"):
        from tests import messy

        self.covers.append(release_id)
        return messy.image((800, 800))


@NEED
class Inbox(Env):
    def setUp(self):
        super().setUp()
        self.downloads = Path(self.tmp.name) / "Downloads"
        src = self.downloads / "miles davis - kind of blue [FLAC]"
        tone_flac(
            src / "track 1.flac",
            44100 * 3,
            TITLE="so what",
            ARTIST="Miles Davis",
            ALBUM="kind of blue",
            TRACKNUMBER="1",
            COMMENT="www.example.com",
        )
        tone_flac(
            src / "track 2.flac",
            44100 * 2,
            freq=330,
            TITLE="freddie freeloader",
            ARTIST="Miles Davis",
            ALBUM="kind of blue",
            TRACKNUMBER="2",
        )
        (self.downloads / "notes.txt").write_text("not music")
        self.src = src

    def test_an_album_is_matched_looked_over_and_filed_only_when_asked(self):
        item = inbox.add_folder(self.root, self.src, source="test")
        self.assertTrue(self.src.is_dir())  # copied, never moved
        self.assertEqual([x["id"] for x in inbox.listing(self.root)], [item["id"]])
        mb = FakeMB()
        ready = inbox.prepare(self.root, item["id"], mb, ctdb_session=FakeCTDB([]))
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["proposal"]["release_id"], "rel-1")
        self.assertEqual(ready["target"], "Miles Davis/Kind of Blue (1959)")
        self.assertTrue(ready["cover"]["found"])
        self.assertEqual(ready["cd"]["verdict"], "unknown")  # a CD shape the database has no rips of
        self.assertIn("gain", ready["loudness"])
        self.assertTrue(any(c["rule"] == "junk" for c in ready["tidy"]))
        self.assertEqual(list(self.root.iterdir()), [self.root / inbox.FOLDER])  # nothing in the library yet
        done = inbox.file_album(self.root, item["id"])
        self.assertEqual(done["folder"], "Miles Davis/Kind of Blue (1959)")
        dest = self.root / done["folder"]
        self.assertEqual(
            sorted(p.name for p in dest.iterdir()), ["01 - So What.flac", "02 - Freddie Freeloader.flac", "cover.jpg"]
        )
        tags = rawtags.read(dest / "01 - So What.flac")
        self.assertEqual(tags["ALBUM"], ["Kind of Blue"])
        self.assertIn("REPLAYGAIN_ALBUM_GAIN", tags)
        self.assertNotIn("COMMENT", tags)
        self.assertEqual(inbox.listing(self.root), [])

    def test_a_cover_chosen_from_a_file_is_filed_in_place_of_its_own(self):
        # open item: the Inbox couldn't take a cover from an image file
        (self.src / "folder.jpg").write_bytes(b"\xff\xd8\xff old")
        item = inbox.add_folder(self.root, self.src)
        inbox.prepare(self.root, item["id"], FakeMB(), ctdb_session=FakeCTDB([]))
        with self.assertRaises(inbox.InboxError):
            inbox.set_cover(item["id"], b"GIF89a")
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 32
        self.assertTrue(inbox.set_cover(item["id"], png)["cover"]["chosen"])
        trash = Path(self.tmp.name) / "Trash"
        trash.mkdir(exist_ok=True)
        done = inbox.file_album(self.root, item["id"], trash=trash)
        dest = self.root / done["folder"]
        self.assertEqual((dest / "cover.png").read_bytes(), png)
        self.assertFalse(
            (dest / "folder.jpg").exists() or (dest / "cover.jpg").exists(), "its own cover went to the Trash"
        )
        self.assertEqual([p.name for p in trash.rglob("folder.jpg")], ["folder.jpg"])

    def test_file_as_it_is_only_moves_it(self):
        item = inbox.add_folder(self.root, self.src)
        inbox.prepare(self.root, item["id"], FakeMB(), ctdb_session=FakeCTDB([]))
        done = inbox.file_album(self.root, item["id"], as_it_is=True)
        dest = self.root / done["folder"]
        self.assertEqual(done["folder"], "Miles Davis/kind of blue")
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["track 1.flac", "track 2.flac"])
        self.assertEqual(rawtags.read(dest / "track 1.flac")["COMMENT"], ["www.example.com"])

    def test_a_second_copy_is_never_filed_and_remove_goes_to_the_trash(self):
        # owner, 2026-11-30: "I was just able to add identical albums by putting them into the inbox folder after
        # already adding them"
        first = inbox.add_folder(self.root, self.src)
        with self.assertRaises(inbox.InboxError):  # the very same files: not taken twice
            inbox.add_folder(self.root, self.src)
        inbox.prepare(self.root, first["id"], FakeMB(), ctdb_session=FakeCTDB([]))
        self.assertIsNone(inbox.load(first["id"])["duplicate"])
        a = inbox.file_album(self.root, first["id"])["folder"]
        again = inbox.add_folder(self.root, self.src)
        ready = inbox.prepare(self.root, again["id"], FakeMB(), ctdb_session=FakeCTDB([]))
        self.assertEqual(ready["duplicate"]["folder"], a)
        self.assertFalse(ready["duplicate"]["better"])
        self.assertEqual((ready["proposal"], ready["loudness"]), (None, {}))  # no MusicBrainz, no measuring
        with self.assertRaises(inbox.InboxError):
            inbox.file_album(self.root, again["id"])
        with self.assertRaises(inbox.InboxError):
            inbox.file_album(self.root, again["id"], as_it_is=True)
        self.assertEqual([p.name for p in (self.root / "Miles Davis").iterdir()], ["Kind of Blue (1959)"])
        where = inbox.remove(self.root, again["id"])
        self.assertTrue(Path(where).is_dir())
        self.assertEqual(inbox.listing(self.root), [])

    def test_the_same_songs_renamed_and_retagged_are_still_the_library_album(self):
        filed = inbox.file_album(
            self.root,
            inbox.prepare(self.root, inbox.add_folder(self.root, self.src)["id"], FakeMB(), ctdb_session=FakeCTDB([]))[
                "id"
            ],
        )["folder"]
        # another rip of it: other file names, other bytes, the titles written differently, lengths within a second
        other = Path(self.tmp.name) / "elsewhere" / "Kind Of Blue"
        tone_flac(other / "a.flac", 44100 * 3 + 20000, TITLE="So What!", ARTIST="Miles Davis", ALBUM="Kind of Blue")
        tone_flac(
            other / "b.flac",
            44100 * 2,
            freq=331,
            TITLE="Freddie  Freeloader",
            ARTIST="Miles Davis",
            ALBUM="Kind of Blue",
        )
        item = inbox.prepare(self.root, inbox.add_folder(self.root, other)["id"], None, ctdb_session=FakeCTDB([]))
        self.assertEqual(item["duplicate"]["folder"], filed)
        # a different album of the same shape is not
        third = Path(self.tmp.name) / "elsewhere" / "Sketches"
        tone_flac(third / "a.flac", 44100 * 3, TITLE="Concierto", ARTIST="Miles Davis", ALBUM="Sketches")
        tone_flac(
            third / "b.flac", 44100 * 2, freq=331, TITLE="Will o' the Wisp", ARTIST="Miles Davis", ALBUM="Sketches"
        )
        self.assertIsNone(
            inbox.prepare(self.root, inbox.add_folder(self.root, third)["id"], None, ctdb_session=FakeCTDB([]))[
                "duplicate"
            ]
        )

    def test_of_two_library_albums_with_the_same_songs_the_one_named_alike_is_it(self):
        import shutil

        filed = inbox.file_album(
            self.root,
            inbox.prepare(self.root, inbox.add_folder(self.root, self.src)["id"], FakeMB(), ctdb_session=FakeCTDB([]))[
                "id"
            ],
        )["folder"]
        twin = self.root / "Aardvark" / "Another Album (2001)"  # read first: same songs, other names
        shutil.copytree(self.root / filed, twin)
        for f in twin.glob("*.flac"):
            from mutagen.flac import FLAC

            x = FLAC(f)
            x["ALBUM"], x["ALBUMARTIST"], x["ARTIST"] = "Another Album", "Aardvark", "Aardvark"
            x.save()
        again = inbox.add_folder(self.root, self.src)
        self.assertEqual(
            inbox.prepare(self.root, again["id"], None, ctdb_session=FakeCTDB([]))["duplicate"]["folder"], filed
        )

    def test_a_better_copy_replaces_the_librarys_which_goes_to_the_trash(self):
        filed = inbox.file_album(
            self.root,
            inbox.prepare(self.root, inbox.add_folder(self.root, self.src)["id"], FakeMB(), ctdb_session=FakeCTDB([]))[
                "id"
            ],
        )["folder"]
        hires = Path(self.tmp.name) / "hires" / "Kind of Blue"
        tone_flac(hires / "1.flac", 96000 * 3, rate=96000, TITLE="So What", ARTIST="Miles Davis", ALBUM="Kind of Blue")
        tone_flac(
            hires / "2.flac",
            96000 * 2,
            rate=96000,
            freq=330,
            TITLE="Freddie Freeloader",
            ARTIST="Miles Davis",
            ALBUM="Kind of Blue",
        )
        # 16-bit at 96 kHz still reads hi-res (above 48 kHz)
        item = inbox.prepare(self.root, inbox.add_folder(self.root, hires)["id"], None, ctdb_session=FakeCTDB([]))
        self.assertTrue(item["duplicate"]["better"])
        done = inbox.file_album(self.root, item["id"], as_it_is=True, replace=True)
        self.assertEqual(done["folder"], filed)
        self.assertTrue(Path(done["replaced"]).is_dir())  # the old copy, in the Trash
        self.assertEqual(
            sorted(p.name for p in (self.root / filed).iterdir()), ["1.flac", "2.flac", "cover.jpg"]
        )  # the old copy's cover comes with it
        self.assertEqual([p.name for p in (self.root / "Miles Davis").iterdir()], ["Kind of Blue (1959)"])

    def test_a_copy_made_from_an_mp3_says_why_it_isnt_better(self):
        # night re-check N5: a FLAC made from the library's MP3 isn't better, and the Inbox says why in Check
        # quality's words
        from unittest import mock

        filed = inbox.file_album(
            self.root,
            inbox.prepare(self.root, inbox.add_folder(self.root, self.src)["id"], FakeMB(), ctdb_session=FakeCTDB([]))[
                "id"
            ],
        )["folder"]
        hires = Path(self.tmp.name) / "frommp3" / "Kind of Blue"
        tone_flac(hires / "1.flac", 96000 * 3, rate=96000, TITLE="So What", ARTIST="Miles Davis", ALBUM="Kind of Blue")
        tone_flac(
            hires / "2.flac",
            96000 * 2,
            rate=96000,
            freq=330,
            TITLE="Freddie Freeloader",
            ARTIST="Miles Davis",
            ALBUM="Kind of Blue",
        )
        from libmn.gui.settings import Settings

        mp3 = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16700, "grid": [], "mp3_grid": [{"contrast": 60}]}
        dropouts = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16700, "grid": [], "mp3_grid": [], "dropouts": 0.3}
        waiting = inbox.add_folder(self.root, hires)["id"]
        for found, on, better, why in (
            (mp3, True, False, "Made from an MP3 file: sound stops at 16.7 kHz"),
            (mp3, False, True, ""),  # the quality check is off: no call
            (dropouts, True, True, ""),  # dropouts make no call
        ):
            with (
                mock.patch("libmn.gui.audio.analyze", return_value=found),
                mock.patch.object(Settings, "load", return_value=Settings(quality_check=on)),
            ):
                item = inbox.prepare(self.root, waiting, None, ctdb_session=FakeCTDB([]))
            dup = item["duplicate"]
            self.assertEqual(dup["folder"], filed)
            self.assertEqual((dup["better"], dup["why"]), (better, why), (on, found.get("dropouts")))
        self.assertIn("d.why", (Path(inbox.__file__).parent / "gui/static/js/inbox.js").read_text(encoding="utf-8"))

    def test_the_inbox_is_never_read_as_music(self):
        from libmn import library_index

        inbox.add_folder(self.root, self.src)
        self.assertEqual(library_index.album_folders(self.root), [])
        self.assertEqual(organize.layout(self.root), [])


if __name__ == "__main__":
    unittest.main()
