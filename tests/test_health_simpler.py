"""Health check, simpler: the report says which albums need
attention in two groups, Fix these (damaged files, files that can't be read or are another format under the name) and
Worth fixing (covers, tags, missing songs, duplicates); Low quality and Not matched to MusicBrainz are More checks,
counted nowhere. Check quality's firm verdicts (made from an MP3, upscaled) count in Worth fixing while
health.QUALITY_IN_MAIN is on, and are More checks › Low quality when it's off. The last damage
check's files come with the report, by album."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, integrity, library_index
from tests.test_health import flac_bytes, jpeg, mp3_bytes, write_track

MP3 = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16000, "grid": [], "mp3_grid": [{"contrast": 60}]}


class Simpler(unittest.TestCase):
    def setUp(self):
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        # a fine album (a cover, its tags whole): only "Not matched to MusicBrainz", which is More checks
        self.good = self.library / "Good Artist" / "Good Album"
        for n in (1, 2, 3):
            write_track(
                self.good / f"{n:02d}.flac", flac_bytes(0.5), f"Song {n}", n, artist="Good Artist", album="Good Album"
            )
        (self.good / "cover.jpg").write_bytes(jpeg(600))
        # no cover: Worth fixing
        self.bare = self.library / "Bare Artist" / "Bare Album"
        for n in (1, 2):
            write_track(
                self.bare / f"{n:02d}.flac", flac_bytes(0.5), f"Tune {n}", n, artist="Bare Artist", album="Bare Album"
            )
        # MP3s with a cover: Low quality, nothing else
        self.lossy = self.library / "Lossy Artist" / "Lossy Album"
        for n in (1, 2):
            write_track(
                self.lossy / f"{n:02d}.mp3", mp3_bytes(128), f"Bit {n}", n, artist="Lossy Artist", album="Lossy Album"
            )
        (self.lossy / "cover.jpg").write_bytes(jpeg(600))
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.settings = Settings(library=str(self.library), quality_check=True)
        self.apps = []

    def tearDown(self):
        for a in self.apps:
            a.shutdown()
        self.env.stop()
        self.tmp.cleanup()

    def app(self):
        from libmn.gui.service import App

        core = App(settings=self.settings)
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        core.health_index = health.scan(self.library.resolve())
        self.apps.append(core)
        return core

    def row(self, report, folder):
        return next(a for a in report["albums"] if a["folder"] == folder)

    def checked(self, core, folder, result):
        from libmn.gui import audio

        with (
            mock.patch.object(audio, "cached_analysis", return_value=result),
            mock.patch.object(audio, "bits_used", return_value=None),
        ):
            return core.quality_albums([folder])[folder]

    def test_attention_counts_the_two_groups_only(self):
        report = self.app().health_report()
        c = report["counts"]
        self.assertEqual(self.row(report, "Bare Artist/Bare Album")["group"], health.WORTH)
        self.assertEqual(self.row(report, "Good Artist/Good Album")["group"], "", "Not matched isn't counted")
        lossy = self.row(report, "Lossy Artist/Lossy Album")
        self.assertEqual(lossy["group"], "", "Low quality isn't counted")
        self.assertEqual({f["place"] for f in lossy["findings"]}, {health.MORE})
        self.assertEqual(lossy["lossless"], 0, "nothing for Check quality to check (E10)")
        self.assertEqual((c["attention"], c["severe"]), (1, 0))
        self.assertEqual(c[health.QUALITY], 1, "the old counts stay")
        self.assertNotIn("labels", report)
        self.assertNotIn("groups", report)

    def test_no_quality_notes_with_the_quality_check_off(self):
        self.settings.quality_check = False
        report = self.app().health_report()
        lossy = self.row(report, "Lossy Artist/Lossy Album")
        self.assertNotIn(health.QUALITY, {f["kind"] for f in lossy["findings"]}, "no Low quality note")
        self.assertNotIn(health.QUALITY, lossy["kinds"])
        self.assertEqual(report["counts"][health.QUALITY], 0)
        entry = next(a for a in self.app().health_index.albums if a.folder == "Lossy Artist/Lossy Album")
        self.assertNotIn("compressed", health.brief(entry, quality=False))
        self.assertIn("compressed", health.brief(entry))

    def test_a_duplicate_pair_is_one_row_counted_once(self):
        # night re-check N7: two folders of one album were two Worth fixing rows, each saying "Also in" the other
        twin = self.library / "Downloads" / "Bare Artist - Bare Album"
        for n in (1, 2):
            write_track(twin / f"{n:02d}.mp3", mp3_bytes(128), f"Tune {n}", n, artist="Bare Artist", album="Bare Album")
        (twin / "cover.jpg").write_bytes(jpeg(600))
        report = self.app().health_report()
        dupes = [
            a
            for a in report["albums"]
            if any(f["kind"] == health.DUPES and f["place"] == health.WORTH for f in a["findings"])
        ]
        self.assertEqual(len(dupes), 1, "one row for the pair")
        lead, other = (
            dupes[0]["folder"],
            next(
                f for f in ("Bare Artist/Bare Album", "Downloads/Bare Artist - Bare Album") if f != dupes[0]["folder"]
            ),
        )
        row = self.row(report, other)
        self.assertEqual({f["place"] for f in row["findings"] if f["kind"] == health.DUPES}, {health.PAIR})
        self.assertIn(other, next(f for f in dupes[0]["findings"] if f["kind"] == health.DUPES)["text"])
        # the pair counts once: the lead (no cover, a duplicate) and nothing for the other unless it has more to fix
        worth = [a["folder"] for a in report["albums"] if a["group"] == health.WORTH]
        self.assertEqual(report["counts"]["attention"], len(worth))
        self.assertIn(lead, worth)
        self.assertEqual(row["group"] in ("", health.WORTH), True)
        if not [f for f in row["findings"] if f["place"] == health.WORTH]:
            self.assertNotIn(other, worth)
        # approving the row's album takes the pair away: the other folder doesn't come up in its place
        a = health.AlbumHealth(
            folder="b",
            artist="x",
            album="y",
            findings=[health.Finding(health.DUPES, "warn", "Also in a", folders=["a", "b"])],
        )
        self.assertEqual(a.group_in({"a", "b"}), "")
        self.assertEqual(a.group_in({"b"}), health.WORTH, "the lead gone from the report: this folder carries it")

    def test_unreadable_and_misnamed_files_are_fix_these(self):
        bad = health.Finding(health.QUALITY, "bad", "2 files can't be read (01.flac, ...)")
        named = health.Finding(health.QUALITY, "warn", "01.flac: MP3 data, .flac name")
        low = health.Finding(health.QUALITY, "bad", "Compressed: 2 MP3 at 128 kbps (low bitrate)")
        self.assertEqual([health.place(f) for f in (bad, named, low)], [health.FIX, health.FIX, health.MORE])
        a = health.AlbumHealth(folder="x", artist="a", album="b", findings=[low, named])
        self.assertEqual(a.group, health.FIX)

    def test_damaged_files_come_with_the_report(self):
        core = self.app()
        before = core.health_report()["counts"]
        integrity.save(
            {
                "root": str(self.library),
                "checked_at": time.time(),
                "files": 7,
                "checked": 7,
                "ok": 5,
                "damaged": [
                    {"folder": "Good Artist/Good Album", "file": "02.flac", "detail": "MD5 differs"},
                    {"folder": "Gone/Somewhere", "file": "a.flac", "detail": "won't decode"},
                ],
                "no_checksum": [],
                "misnamed": [],
                "stopped": False,
            },
            self.library.resolve(),
        )
        report = core.health_report()
        good = self.row(report, "Good Artist/Good Album")
        self.assertEqual(good["group"], health.FIX)
        # an older report's raw words come out as the terse reason
        self.assertEqual(good["damaged"], [{"file": "02.flac", "detail": "audio doesn't match its checksum"}])
        stub = self.row(report, "Gone/Somewhere")
        self.assertEqual((stub["group"], stub["album"]), (health.FIX, "Somewhere"), "a folder the report doesn't have")
        c = report["counts"]
        self.assertEqual(c["attention"], before["attention"] + 2)
        self.assertEqual(c["severe"], 2)
        self.assertEqual(c["healthy"], before["healthy"] - 1)
        self.assertEqual(report["damage"]["files"], 7)
        # approved: out of the groups and the count, in the approved list with its files
        core.health_approve("Good Artist/Good Album")
        after = core.health_report()
        self.assertNotIn("Good Artist/Good Album", {a["folder"] for a in after["albums"]})
        kept = next(a for a in after["approved"] if a["folder"] == "Good Artist/Good Album")
        self.assertEqual(kept["damaged"][0]["file"], "02.flac")
        self.assertEqual(after["counts"]["attention"], c["attention"] - 1)

    def test_everything_on_the_page_says_what_it_means_and_what_fixes_it(self):
        # owner, 2026-12-01: "Everything that shows up in the health check should be fully documented within that screen"
        core = self.app()
        report = core.health_report()
        for key in ("fix", "worth", "low_quality", "not_matched", "damage_check", "damaged", "damaged_fix", "misnamed"):
            self.assertTrue(report["about"].get(key), key)
        findings = [f for a in report["albums"] for f in a["findings"]]
        self.assertTrue(findings)
        for f in findings:
            self.assertTrue(f["means"] and f["fix"], f["text"])
        texts = [
            "No cover",
            "Small cover (300 px)",
            "Cover can't be shown (truncated)",
            health.NO_MB,
            "2 FLAC files with ID3 tags only: save them in Edit tags",
            "songs differ on the album: A / B",
            "disc 1: no track 4",
            "3 songs with no title",
            "Missing 2 of 12 songs: 4, 7",
            "1 song twice in this folder",
            "The rest of this album is in X",
            "Also in X (FLAC)",
            "Compressed: 11 MP3 at 320 kbps",
            "Mixed: 2 compressed and 15 lossless songs",
            "1 lossless track below CD quality (16-bit / 32 kHz)",
            "2 files can't be read (01.flac, ...)",
            "Kite.flac: MP3 data, .flac name",
        ]
        kinds = [health.ART] * 3 + [health.TAGS] * 5 + [health.MISSING] + [health.DUPES] * 3 + [health.QUALITY] * 5
        for kind, text in zip(kinds, texts):
            said = health.explain({"kind": kind, "text": text})
            self.assertTrue(said["means"] and said["fix"], text)
        for verdict in ("lossy_source", "padded"):
            self.assertTrue(health.explain({"kind": health.QUALITY, "text": "x", "verdict": verdict})["means"], verdict)

    def test_damaged_files_carry_where_how_much_and_when(self):
        core = self.app()
        integrity.save(
            {
                "root": str(self.library),
                "checked_at": time.time(),
                "files": 7,
                "checked": 7,
                "ok": 6,
                "damaged": [
                    {
                        "folder": "Good Artist/Good Album",
                        "file": "02.flac",
                        "detail": "corrupt audio at 0:03",
                        "at": [3.4, 14.1],
                        "lost": 0.57,
                        "affected": 0.6,
                        "length": 253.5,
                        "tested_at": 5.0,
                    }
                ],
                "no_checksum": [],
                "misnamed": [],
                "stopped": False,
            },
            self.library.resolve(),
        )
        good = self.row(core.health_report(), "Good Artist/Good Album")
        self.assertEqual(
            good["damaged"],
            [
                {
                    "file": "02.flac",
                    "detail": "corrupt audio at 0:03",
                    "at": [3.4, 14.1],
                    "lost": 0.57,
                    "affected": 0.6,
                    "length": 253.5,
                    "tested_at": 5.0,
                }
            ],
        )

    def test_check_quality_says_the_damage_check_s_files_at_once(self):
        # owner, 2026-12-01: "I can see a file is corrupt in the health check but when I go to the album I have to
        # rerun the check of each track"
        core = self.app()
        self.assertIsNone(core.forensics_known("Good Artist/Good Album")["known"], "nothing known yet")
        integrity.save(
            {
                "root": str(self.library),
                "checked_at": time.time(),
                "files": 7,
                "checked": 7,
                "ok": 6,
                "damaged": [
                    {"folder": "Good Artist/Good Album", "file": "02.flac", "detail": "MD5 differs"},
                    {"folder": "Good Artist/Good Album", "file": "09.flac", "detail": "MD5 differs"},
                ],
                "no_checksum": [],
                "misnamed": [],
                "stopped": False,
            },
            self.library.resolve(),
        )
        known = core.forensics_known("Good Artist/Good Album")["known"]
        song = "Good Artist/Good Album/02.flac"
        self.assertEqual(
            known["facts"]["facts"],
            [{"kind": "damaged", "songs": [song], "fixes": {}, "where": {song: "audio doesn't match its checksum"}}],
            "a song no longer there (09) isn't said",
        )
        self.assertEqual(known["facts"]["tracks"], {song: ["damaged"]}, "its row says Damaged")
        self.assertIsNone(core.forensics_known("Bare Artist/Bare Album")["known"], "another album's damage isn't said")

    def test_firm_quality_verdicts_count_while_the_switch_is_on(self):
        folder = "Good Artist/Good Album"
        for on, group, attention, place in ((True, health.WORTH, 2, health.WORTH), (False, "", 1, health.MORE)):
            with self.subTest(quality_in_main=on), mock.patch.object(health, "QUALITY_IN_MAIN", on):
                core = self.app()
                self.checked(core, folder, MP3)
                report = core.health_report()
                self.assertIs(report["quality_in_main"], on, "the page learns it from the report")
                album = self.row(report, folder)
                self.assertEqual(album["group"], group)
                verdict = next(f for f in album["findings"] if f["verdict"])
                self.assertEqual((verdict["verdict"], verdict["place"]), ("lossy_source", place))
                self.assertEqual(report["counts"]["attention"], attention)

    def test_a_16_bit_verdict_stays_in_more_checks(self):
        a = health.AlbumHealth(
            folder="x",
            artist="a",
            album="b",
            findings=[
                health.Finding(
                    health.QUALITY,
                    "warn",
                    "Lossless · 16-bit audio: 24-bit files carrying 16-bit audio",
                    verdict="padded",
                )
            ],
        )
        self.assertEqual(a.group, "")


class FormatSummary(unittest.TestCase):
    def test_bit_rates_within_two_kbps_are_one(self):
        a = health.AlbumHealth(folder="A/B", artist="A", album="B")
        a.tracks = [{"format": "MP3", "kbps": k} for k in (157, 158, 157, 320)]
        self.assertEqual(health._format_summary(a), "3 MP3 157–158 kbps, 1 MP3 320 kbps")


if __name__ == "__main__":
    unittest.main()
