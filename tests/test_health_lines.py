"""Health check's three lines from the feature audit: Same file twice (samefiles.py, by SHA-256, the extra
copies to the Trash with Undo), Clipped (Scan audio's clipping measure, audio.clipping and decide.clipping_finding) and
No ReplayGain (tagging reads it, health counts it, Even loudness for the line's albums)."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from libmn import decide, health, library_index, organize, samefiles, tagging
from libmn.gui import audio
from tests.test_health import flac_bytes, write_track

STATIC = Path(__file__).resolve().parent.parent / "libmn" / "gui" / "static"


class Env(unittest.TestCase):
    """A scratch music folder, data folder and Trash (never the user's own)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # the app may still be writing its index
        base = Path(self.tmp.name)
        (base / "Music").mkdir()
        self.root = (base / "Music").resolve()
        self.trash = base / "Trash"
        self.trash.mkdir()
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
                "LIBMN_TRASH": str(self.trash),
            },
        )
        self.env.start()
        self.cache = base / "samefiles.json"

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def put(self, rel: str, data: bytes) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


SONG = b"ID3\x04\x00\x00\x00\x00\x00\x00" + bytes(range(256)) * 40
OTHER = b"ID3\x04\x00\x00\x00\x00\x00\x00" + bytes(reversed(range(256))) * 40  # the same size, other bytes


class SameFiles(Env):
    def setUp(self):
        super().setUp()
        self.put("Juniper Hale/Orchard Lights/01 Kite Song.mp3", SONG)
        self.put("Downloads/01 Kite Song (1).mp3", SONG)
        self.put("Juniper Hale/Orchard Lights/02 Cider Press.mp3", OTHER)

    def test_identical_files_found_and_the_layout_copy_kept(self):
        r = samefiles.find(self.root, self.cache)
        self.assertEqual(r["files"], 3)
        self.assertEqual(len(r["groups"]), 1, "a file of the same size with other bytes isn't a copy")
        g = r["groups"][0]
        self.assertEqual(g["keep"], "Juniper Hale/Orchard Lights/01 Kite Song.mp3")
        self.assertEqual(g["files"], ["Juniper Hale/Orchard Lights/01 Kite Song.mp3", "Downloads/01 Kite Song (1).mp3"])
        self.assertEqual(r["hashed"], 3)
        self.assertEqual(samefiles.find(self.root, self.cache)["hashed"], 0, "unchanged files aren't read again")

    def test_a_lone_size_is_never_read(self):
        self.put("Other/Solo.mp3", SONG + b"x")
        r = samefiles.find(self.root, self.cache)
        self.assertNotIn("Other/Solo.mp3", json.dumps(r))

    def test_moved_to_the_trash_and_undo_brings_it_back(self):
        samefiles.find(self.root, self.cache)
        p = samefiles.plan(self.root, self.cache)
        self.assertEqual(p["files"], 1)
        self.assertEqual(p["bytes"], len(SONG))
        r = samefiles.apply(self.root, self.cache, p["token"])
        extra = self.root / "Downloads/01 Kite Song (1).mp3"
        self.assertFalse(extra.exists())
        self.assertFalse((self.root / "Downloads").exists(), "the folder left empty is taken away")
        self.assertTrue((self.root / "Juniper Hale/Orchard Lights/01 Kite Song.mp3").is_file(), "one copy stays")
        moved = Path(r["trashed"][0][1])
        self.assertTrue(moved.is_relative_to(self.trash), "to the Trash, not deleted")
        self.assertEqual(moved.read_bytes(), SONG)
        self.assertEqual(samefiles.standing(self.root, samefiles.load(self.cache)), [])
        u = organize.undo(self.root, r["journal"])
        self.assertEqual(len(u["moved"]), 1)
        self.assertEqual(extra.read_bytes(), SONG)
        self.assertEqual(len(samefiles.standing(self.root, samefiles.load(self.cache))), 1, "the line comes back")

    def test_a_copy_changed_after_the_list_is_refused(self):
        samefiles.find(self.root, self.cache)
        p = samefiles.plan(self.root, self.cache)
        time.sleep(0.01)
        self.put("Downloads/01 Kite Song (1).mp3", OTHER)
        with self.assertRaises(samefiles.SameFilesError):
            samefiles.apply(self.root, self.cache, p["token"])
        self.assertTrue((self.root / "Downloads/01 Kite Song (1).mp3").is_file())
        self.assertEqual(samefiles.plan(self.root, self.cache)["files"], 0, "a changed copy isn't a copy")

    def test_an_ignored_folder_keeps_its_copy(self):
        samefiles.find(self.root, self.cache)
        self.assertEqual(samefiles.plan(self.root, self.cache, skip_folders={"Downloads"})["files"], 0)


class Clipping(unittest.TestCase):
    RATE = 44100

    def sine(self, gain: float, seconds: float = 1.0) -> np.ndarray:
        t = np.arange(int(self.RATE * seconds)) / self.RATE
        x = (gain * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        return np.stack([x, x], axis=1)

    def test_a_clean_master_has_no_runs(self):
        c = audio.clipping([self.sine(0.5)], 60.0, self.RATE, 16)
        self.assertEqual(c["runs"], 0)
        self.assertIsNone(decide.clipping_finding(c))
        self.assertFalse(decide.clipped(c))

    def test_flat_tops_at_full_scale_are_counted_and_scaled_to_the_song(self):
        x = np.clip(self.sine(2.0), -1.0, 1.0)  # every half wave flat at the peak
        c = audio.clipping([x], 60.0, self.RATE, 16)
        self.assertEqual(c["runs"], 220 * 2 * 2, "each half wave, in both channels")
        self.assertGreaterEqual(c["longest"], 60)  # a third of each 200-sample period
        self.assertEqual(c["song_runs"], c["runs"] * 60)
        self.assertEqual(c["peak_dbfs"], 0.0)
        f = decide.clipping_finding(c)
        self.assertEqual(f["kind"], "clipping")
        self.assertTrue(decide.clipped(c))

    def test_a_quiet_limit_is_not_clipping(self):
        x = np.clip(self.sine(2.0), -0.5, 0.5)  # flat, but 6 dB under full scale
        self.assertEqual(audio.clipping([x], 60.0, self.RATE, 16)["runs"], 0)

    def test_a_few_short_runs_are_not_said(self):
        c = {"song_runs": 5, "longest": 4}
        self.assertEqual(decide.clipping_finding(c)["verdict"], "info")
        self.assertFalse(decide.clipped(c))

    def test_clipped_is_not_a_scan_audio_problem(self):
        from libmn.gui.audioscan import _report_problem

        self.assertFalse(_report_problem({"forensics": {"facts": {"facts": [{"kind": "clipped"}]}}}))
        self.assertTrue(_report_problem({"forensics": {"facts": {"facts": [{"kind": "damaged"}]}}}))


@unittest.skipUnless(
    __import__("shutil").which("flac") and __import__("shutil").which("ffmpeg"), "needs flac and ffmpeg"
)
class ClippingInTheScan(Env):
    """Scan audio's measure (audio.analyze) carries clipping, on the excerpts it decodes; a song measured before
    clipping was gets it once, its verdict kept."""

    def song(self, gain: float) -> Path:
        from tests.helpers import encode_flac, pcm_wav

        rate = 44100
        t = np.arange(rate * 12) / rate
        x = np.clip(gain * np.sin(2 * np.pi * 220 * t), -1.0, 1.0)
        return self.put(f"A/B/{gain}.flac", encode_flac(pcm_wav(np.stack([x, x], axis=1), rate)))

    def test_measured_with_the_verdict(self):
        clipped, clean = audio.analyze(self.song(2.0)), audio.analyze(self.song(0.5))
        self.assertGreater(clipped["clipping"]["runs"], 0)
        self.assertTrue(decide.clipped(clipped["clipping"]))
        self.assertEqual(clean["clipping"]["runs"], 0)

    def test_an_older_measure_gets_clipping_once(self):
        p = self.song(2.0)
        a = audio.analyze(p)
        a.pop("clipping")
        audio._keep(audio._derived(p, "analysis", "json"), {**a, "verdict_marker": 1})
        again = audio.analyze(p)
        self.assertEqual(again["verdict_marker"], 1, "the measure stands")
        self.assertGreater(again["clipping"]["runs"], 0)
        self.assertIn("clipping", audio.cached_analysis(p))


class ReplayGain(Env):
    def album(self, rel: str, gain: bool):
        for n in (1, 2):
            write_track(
                self.root / rel / f"{n:02d}.flac",
                flac_bytes(0.5),
                f"Song {n}",
                n,
                album=rel.split("/")[-1],
                tags={"REPLAYGAIN_ALBUM_GAIN": "-6.00 dB"} if gain else None,
            )

    def test_read_from_the_tags(self):
        self.album("Test Artist/Even", True)
        self.album("Test Artist/Loud", False)
        self.assertTrue(tagging.read_track(self.root / "Test Artist/Even/01.flac")["replaygain"])
        self.assertFalse(tagging.read_track(self.root / "Test Artist/Loud/01.flac")["replaygain"])

    def test_an_mp3s_txxx_frame(self):
        from mutagen.id3 import ID3, TIT2, TXXX

        p = self.put("A/B/01.mp3", b"")
        tags = ID3()
        tags.add(TIT2(encoding=3, text="x"))
        tags.add(TXXX(encoding=3, desc="replaygain_album_gain", text="-3.00 dB"))
        tags.save(str(p))
        with open(p, "ab") as fh:
            fh.write(b"\xff\xfb\x90\x00" + b"\x00" * 413)
        self.assertTrue(tagging._replaygain(__import__("libmn.tagfile", fromlist=["ID3"]).ID3(p)))

    def test_a_track_gain_alone_isnt_enough(self):
        # owner, 2026-12-04: "Need album gain", the same test as Even loudness's skip (loudness.has_gain)
        from libmn import loudness

        for n in (1, 2):
            write_track(
                self.root / "Test Artist/Half" / f"{n:02d}.flac",
                flac_bytes(0.5),
                f"Song {n}",
                n,
                album="Half",
                tags={"REPLAYGAIN_TRACK_GAIN": "-6.00 dB"},
            )
        self.album("Test Artist/Even", True)
        files = sorted((self.root / "Test Artist/Half").glob("*.flac"))
        self.assertFalse(tagging.read_track(files[0])["replaygain"])
        self.assertFalse(loudness.has_gain(files))
        report = {a.folder: a for a in health.scan(self.root).albums}
        self.assertEqual(report["Test Artist/Half"].no_replaygain, 2, "listed, and Even loudness fixes it")
        self.assertEqual(report["Test Artist/Even"].no_replaygain, 0)
        self.assertTrue(loudness.has_gain(sorted((self.root / "Test Artist/Even").glob("*.flac"))))

    def test_health_counts_the_songs_without_it(self):
        self.album("Test Artist/Even", True)
        self.album("Test Artist/Loud", False)
        report = health.scan(self.root)
        by = {a.folder: a for a in report.albums}
        self.assertEqual(by["Test Artist/Even"].no_replaygain, 0)
        self.assertEqual(by["Test Artist/Loud"].no_replaygain, 2)
        self.assertEqual(by["Test Artist/Loud"].to_dict()["no_replaygain"], 2)

    def test_an_album_checked_before_is_read_again_once(self):
        self.album("Test Artist/Loud", False)
        cache = Path(self.tmp.name) / "health.json"
        health.scan(self.root, cache=cache)
        data = json.loads(cache.read_text(encoding="utf-8"))
        albums = data["albums"] if isinstance(data.get("albums"), list) else list(data["albums"].values())
        for a in albums:
            for t in a["tracks"]:
                t.pop("replaygain", None)
        cache.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNone(health.AlbumHealth.from_dict(albums[0]).no_replaygain, "old cache: not known")
        steps = []
        report = health.scan(self.root, cache=cache, progress=steps.append)
        self.assertEqual(report.albums[0].no_replaygain, 2)
        self.assertTrue(any(s.get("step") == "reading" and s.get("folder") == "Test Artist/Loud" for s in steps))


class InTheApp(Env):
    """The service's report and fixes: same_files, clipping, no_replaygain; the move to the Trash with Undo; Even
    loudness for the line's albums."""

    def setUp(self):
        super().setUp()
        for n in (1, 2):
            write_track(self.root / "Test Artist/Test Album" / f"{n:02d}.flac", flac_bytes(0.5), f"Song {n}", n)
        self.put("Test Artist/Test Album/03 Kite Song.mp3", SONG)
        self.put("Loose/Kite Song copy.mp3", SONG)
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.core = App(settings=Settings(library=str(self.root)))
        self.core.library = library_index.scan(self.root, layout_only=True)
        self.core.health_index = health.scan(self.root)
        samefiles.find(self.root, self.core._samefiles_cache())

    def tearDown(self):
        self.core.shutdown()
        super().tearDown()

    def wait(self, job_id: str):
        for _ in range(500):
            j = self.core.jobs.get(job_id)
            if j.state not in ("queued", "running"):
                self.assertEqual(j.state, "done", j.error)
                return j.result
            time.sleep(0.02)
        self.fail("the job didn't end")

    def test_the_report_has_the_three_lines(self):
        folder = "Test Artist/Test Album"
        entry = next(a for a in self.core.library.albums if a.folder == folder)
        self.core._audio_reports()["albums"][folder] = {
            "signature": entry.audio_signature,
            "at": 1,
            "clipping": {"measured": 2, "clipped": [f"{folder}/01.flac"]},
        }
        r = self.core.health_report()
        self.assertEqual(r["same_files"]["copies"], 1)
        self.assertEqual(r["same_files"]["groups"][0]["extra"], ["Loose/Kite Song copy.mp3"])
        self.assertEqual(
            r["clipping"],
            {"albums": [{"folder": folder, "clipped": [f"{folder}/01.flac"], "measured": 2}], "measured": 1},
        )
        album = next(a for a in r["albums"] if a["folder"] == folder)
        self.assertEqual(album["no_replaygain"], 2, "the two FLACs; the stand-in MP3 can't be read")
        for k in ("same_files", "clipping", "replaygain"):
            self.assertIn(k, r["about"])

    def test_a_folder_with_an_extra_copy_needs_attention(self):
        # owner, 2026-12-04: "Count duplicates": Same file twice adds to "n albums need attention"
        r = self.core.health_report()
        loose = next(a for a in r["albums"] if a["folder"] == "Loose")
        self.assertTrue(loose["same_files"])
        self.assertTrue(loose["group"])
        self.assertTrue(loose["track_count"])

    def test_counted_once_and_a_fine_album_moves_to_worth_fixing(self):
        from libmn.gui.service import App

        fine = {"folder": "A/Fine", "group": "", "track_count": 3}
        fix = {"folder": "A/Damaged", "group": health.FIX, "track_count": 3}
        out = {
            "albums": [fine, fix],
            "counts": {"attention": 1, "healthy": 1},
            "same_files": {
                "groups": [
                    {"keep": "B/x.flac", "extra": ["A/Fine/x.flac", "A/Fine/y.flac", "A/Damaged/x.flac"]},
                    {"keep": "B/z.flac", "extra": ["New/z.flac"]},
                ]
            },
        }
        (self.root / "New").mkdir()
        (self.root / "New/z.flac").write_bytes(b"x")
        App._add_same_files(out, self.root)
        self.assertEqual(fine["group"], health.WORTH)
        self.assertEqual(fix["group"], health.FIX, "a must-fix album stays must-fix")
        new = next(a for a in out["albums"] if a["folder"] == "New")
        self.assertEqual((new["group"], new["track_count"]), (health.WORTH, 1))
        self.assertEqual(out["counts"], {"attention": 3, "healthy": 0}, "A/Fine and New, each once")

    def test_clipped_and_no_replaygain_stay_uncounted(self):
        folder = "Test Artist/Test Album"
        entry = next(a for a in self.core.library.albums if a.folder == folder)
        before = self.core.health_report()["counts"]["attention"]
        self.core._audio_reports()["albums"][folder] = {
            "signature": entry.audio_signature,
            "at": 1,
            "clipping": {"measured": 2, "clipped": [f"{folder}/01.flac"]},
        }
        self.assertEqual(self.core.health_report()["counts"]["attention"], before)

    def test_clipping_measured_before_the_songs_changed_is_left_out(self):
        self.core._audio_reports()["albums"]["Test Artist/Test Album"] = {
            "signature": "old",
            "clipping": {"measured": 2, "clipped": ["x"]},
        }
        self.assertEqual(self.core.health_report()["clipping"]["albums"], [])

    def test_an_ignored_album_keeps_its_copies(self):
        self.core.health_approve("Loose")
        self.assertEqual(self.core.health_report()["same_files"]["copies"], 0)
        self.assertEqual(self.core.health_same_files_plan()["files"], 0)

    def test_move_to_the_trash_then_undo(self):
        p = self.core.health_same_files_plan()
        self.assertEqual(p["files"], 1)
        r = self.wait(self.core.health_same_files(p["token"])["job_id"])
        self.assertFalse((self.root / "Loose/Kite Song copy.mp3").exists())
        self.assertTrue(Path(r["trashed"][0][1]).is_relative_to(self.trash))
        self.assertEqual(self.core.health_report()["same_files"]["copies"], 0)
        self.core.organize_undo(r["journal"])
        self.assertEqual((self.root / "Loose/Kite Song copy.mp3").read_bytes(), SONG)
        self.assertEqual(self.core.health_report()["same_files"]["copies"], 1)

    def test_even_loudness_for_the_lines_albums_only(self):
        folder = "Test Artist/Test Album"
        with mock.patch("libmn.loudness.album") as measure:
            r = self.wait(self.core.loudness_run(folders=[folder, "../outside"])["job_id"])
        self.assertEqual(measure.call_count, 1)
        self.assertEqual(r["measured"], 1)
        self.assertEqual(r["failed"], [{"folder": "../outside", "reason": "not in the music folder"}])
        entry = next(a for a in self.core.health_index.albums if a.folder == folder)
        self.assertEqual(entry.no_replaygain, 0, "the line forgets it without reading the album again")


class Page(unittest.TestCase):
    def setUp(self):
        self.health = (STATIC / "js" / "health.js").read_text(encoding="utf-8")

    def test_the_lines_and_their_fixes(self):
        self.assertIn('["samefiles", "warn", "Same file twice"]', self.health)
        self.assertIn('title: "Clipped"', self.health)
        self.assertIn('title: "No ReplayGain"', self.health)
        self.assertIn('`Move ${plural(c, "copy", "copies")} to the Trash`', self.health)
        self.assertIn("`Even loudness for all ${rg.length}`", self.health)
        self.assertIn('"/health-check/same-files/plan"', self.health)
        self.assertIn('api("/cleanup/loudness", { method: "POST", body: { folders } })', self.health)
        self.assertIn("fn: () => undoMerges([r.journal])", self.health, "Undo after the Trash")


if __name__ == "__main__":
    unittest.main()
