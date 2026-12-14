"""Tools › Scan audio and each album's Audio report: the scan
measures every song, keeps each album's report in audio-reports.json under its audio's signature, and the album's page
reads it without measuring anything."""

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import binaries, decide, health, integrity, library_index
from tests.test_codec_traces import FFMPEG, music_like
from tests.test_health import write_track

REAL, MP3 = "Real Artist/Real Album", "Copy Artist/Copy Album"


def song(path: Path, x, mp3: bool = False) -> bytes:
    """A FLAC of `x` (mono float), first through LAME at 192 kbps when `mp3`: its bytes."""
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d) / "in.f32"
        raw.write_bytes(x.tobytes())
        src = ["-f", "f32le", "-ar", "44100", "-ac", "1", "-i", str(raw)]
        out = Path(d) / "out.flac"
        if mp3:
            enc = Path(d) / "enc.mp3"
            subprocess.run(
                [FFMPEG, "-nostdin", "-v", "error", *src, "-c:a", "libmp3lame", "-b:a", "192k", str(enc)],
                check=True,
                **binaries.NO_WINDOW,
            )
            src = ["-i", str(enc)]
        subprocess.run(
            [FFMPEG, "-nostdin", "-v", "error", *src, "-ac", "2", "-sample_fmt", "s16", str(out)],
            check=True,
            **binaries.NO_WINDOW,
        )
        return out.read_bytes()


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class ScanAudio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.mp3_song = song(Path("x"), music_like(seconds=8.0, seed=3), mp3=True)
        except subprocess.CalledProcessError:
            raise unittest.SkipTest("this ffmpeg has no MP3 encoder") from None
        cls.real_song = song(Path("x"), music_like(seconds=8.0, seed=4))

    def setUp(self):
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        for folder, data in ((REAL, self.real_song), (MP3, self.mp3_song)):
            artist, album = folder.split("/")
            for n in (1, 2):
                write_track(self.library / folder / f"{n:02d}.flac", data, f"Song {n}", n, artist=artist, album=album)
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

    def wait(self, core, job_id):
        for _ in range(1200):
            j = core.jobs.get(job_id)
            if j.state in ("done", "stopped", "failed", "cancelled"):
                self.assertNotEqual(j.state, "failed", j.error)
                return j.result
            time.sleep(0.1)
        self.fail("the scan didn't finish")

    def test_an_album_not_scanned_says_so_and_measures_nothing(self):
        core = self.app()
        self.assertEqual(core.audio_report(REAL)["scanned"], False)
        self.assertEqual(list((Path(self.tmp.name) / "cache").rglob("*analysis*")), [], "the report measured nothing")

    def test_the_scan_keeps_each_albums_report_and_lists_what_it_found(self):
        core = self.app()
        r = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual((r["albums"], r["total"], r["problems"], r["stopped"]), (2, 2, 1, False))
        copy = core.audio_report(MP3)
        self.assertTrue(copy["scanned"])
        self.assertFalse(copy["stale"])
        self.assertEqual((copy["quality"]["verdict"], copy["quality"]["codec"]), ("lossy_source", "mp3"))
        self.assertEqual(sorted(copy["tracks"]), [f"{MP3}/01.flac", f"{MP3}/02.flac"], "every song measured")
        # the stand-in for a real song stops sharply at 20 kHz: no call, never a lossy source, never listed
        self.assertEqual(core.audio_report(REAL)["quality"]["verdict"], "none")
        summary = core.audio_summary()
        self.assertEqual([a["folder"] for a in summary["found"]], [MP3])
        self.assertEqual((summary["scanned"], summary["albums"], summary["last"]["stopped"]), (2, 2, False))
        # the whole library's scan ends with the damage check Check library's Damaged files line reads
        self.assertIsNotNone(integrity.load(self.library.resolve()))
        # kept in the data folder: another start of the app shows it without scanning again
        again = self.app()
        self.assertEqual(again.audio_report(MP3)["quality"]["verdict"], "lossy_source")
        self.assertEqual(again.audio_summary()["found"][0]["folder"], MP3)

    def test_the_damage_report_doesnt_decode_the_songs_again(self):
        # 2026-12-04: the album pass tests every FLAC of the albums scanned (integrity.test_file); the library's damage
        # report is built from those answers, and only the FLACs in no album are tested there
        from libmn.gui import audioscan

        core = self.app()
        if not binaries.flac():
            self.skipTest("no flac here: the damage check is ffmpeg's alone")
        for k, folder in enumerate((REAL, MP3)):
            for n in (1, 2):
                write_track(
                    self.library / folder / f"{n:02d}.flac",
                    song(Path("x"), music_like(seconds=4.0, seed=20 + 2 * k + n)),
                    f"Song {n}",
                    n,
                    artist=folder.split("/")[0],
                    album=folder.split("/")[1],
                )
        # flac's runs are counted in this process: the songs on threads here, whatever the app's pool
        pool = mock.patch.object(audioscan, "SCAN_POOL", "threads", create=True)
        pool.start()
        self.addCleanup(pool.stop)
        loose = self.library / "Loose.flac"  # in no album: the damage report tests it as before
        loose.write_bytes(self.real_song)
        bad = self.library / REAL / "02.flac"
        data = bytearray(bad.read_bytes())
        for i in range(len(data) // 2, len(data) // 2 + 2800, 7):
            data[i] ^= 0x5A
        bad.write_bytes(bytes(data))
        tests, real = [], subprocess.Popen
        root = self.library.resolve()

        def counted(args, *a, **kw):
            if isinstance(args, (list, tuple)) and Path(str(args[0])).stem.lower() == "flac" and "-t" in args:
                tests.append(Path(str(args[-1])).resolve().relative_to(root).as_posix())
            return real(args, *a, **kw)

        with mock.patch("subprocess.Popen", side_effect=counted):
            r = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual(r["damaged"], 1)
        report = integrity.load(root)
        self.assertEqual([(d["folder"], d["file"]) for d in report["damaged"]], [(REAL, "02.flac")])
        self.assertEqual((report["files"], report["checked"], report["ok"]), (5, 5, 4))
        # each good song: one flac -t; the loose file: the damage report's own test
        for f in (f"{REAL}/01.flac", f"{MP3}/01.flac", f"{MP3}/02.flac", "Loose.flac"):
            self.assertEqual(tests.count(f), 1, (f, tests))
        # the damaged one: tested twice, then measured (where and how much)
        self.assertGreaterEqual(tests.count(f"{REAL}/02.flac"), 3, tests)
        # its album's report says it, with how much is lost
        facts = core.audio_report(REAL)["forensics"]["facts"]["facts"]
        hit = next(f for f in facts if f["kind"] == "damaged")
        self.assertEqual(hit["songs"], [f"{REAL}/02.flac"])
        self.assertTrue(hit["where"][f"{REAL}/02.flac"], hit)

    def test_only_the_two_checks_run(self):
        core = self.app()
        r = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual((r["albums"], r["problems"], r["damaged"]), (2, 1, 0))
        rep = core.audio_report(MP3)
        self.assertEqual(rep["quality"]["verdict"], "lossy_source")
        self.assertEqual(rep["forensics"]["tracks"], {}, "no per-song findings beyond the two checks")
        self.assertEqual(rep["forensics"]["facts"]["facts"], [])

    def test_with_the_quality_check_off_only_damage_is_scanned(self):
        from libmn.gui import audio

        self.settings.quality_check = False
        core = self.app()
        with mock.patch.object(audio, "analyze", side_effect=AssertionError("analysed")):
            r = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual((r["albums"], r["problems"], r["damaged"]), (2, 0, 0))
        rep = core.audio_report(MP3)
        self.assertEqual((rep["scanned"], rep["quality_check"], rep["quality"]["verdict"]), (True, False, "unchecked"))
        self.assertEqual(rep["tracks"], {}, "no per-song calls")
        self.assertEqual(core.audio_summary()["found"], [])
        self.assertIsNotNone(integrity.load(self.library.resolve()), "the damage check ran")
        self.assertNotIn("verdict", next(a for a in core.library_albums()["albums"] if a["folder"] == MP3))
        # on again: the albums are scanned again for it, though their files didn't change; the verdict was never kept off
        self.settings.quality_check = True
        r = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual((r["scanned"], r["skipped"], r["problems"]), (2, 0, 1))
        self.assertEqual(core.audio_report(MP3)["quality"]["verdict"], "lossy_source")
        # and an old report made with the check on, read with it off, shows nothing
        self.settings.quality_check = False
        self.assertEqual(core.audio_report(MP3)["quality"]["verdict"], "unchecked")
        self.assertEqual(core.audio_summary()["found"], [])

    def decoders(self):
        """A patch counting every ffmpeg and flac run, and the list it counts into."""
        runs, real = [], subprocess.Popen

        def counted(args, *a, **kw):
            if isinstance(args, (list, tuple)) and Path(str(args[0])).stem.lower() in ("ffmpeg", "flac"):
                runs.append(Path(str(args[0])).stem.lower())
            return real(args, *a, **kw)

        return mock.patch("subprocess.Popen", side_effect=counted), runs

    def test_a_second_scan_of_an_unchanged_library_takes_seconds(self):
        # owner, 2026-12-04: Scan audio again skips an album whose files are the ones its report was made on
        bad = self.library / REAL / "02.flac"
        data = bytearray(bad.read_bytes())
        for i in range(len(data) // 2, len(data) // 2 + 2800, 7):
            data[i] ^= 0x5A
        bad.write_bytes(bytes(data))
        core = self.app()
        first = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual((first["scanned"], first["skipped"], first["damaged"]), (2, 0, 1))
        before = integrity.load(self.library.resolve())
        at = {f: core.audio_report(f)["at"] for f in (REAL, MP3)}
        patch, runs = self.decoders()
        t = time.monotonic()
        with patch:
            again = self.wait(core, core.audio_scan()["job_id"])
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual(runs, [], "nothing decoded")
        self.assertEqual((again["albums"], again["total"], again["scanned"], again["skipped"]), (2, 2, 0, 2))
        self.assertEqual((again["problems"], again["damaged"], again["stopped"]), (first["problems"], 1, False))
        self.assertEqual({f: core.audio_report(f)["at"] for f in (REAL, MP3)}, at, "the reports kept as they were")
        after = integrity.load(self.library.resolve())
        self.assertEqual(after["damaged"], before["damaged"], "the damaged file still listed, measured as it was")
        self.assertEqual(
            (after["files"], after["checked"], after["ok"]), (before["files"], before["checked"], before["ok"])
        )
        last = core.audio_summary()["last"]
        self.assertEqual((last["albums"], last["of"], last["scanned"], last["skipped"]), (2, 2, 0, 2))
        # the estimate counts only the albums a rescan would read; Everything, the whole library
        est = core.estimates()
        self.assertEqual((est["scan"]["albums"], est["scan"]["of"], est["scan"]["bytes"]), (0, 2, 0))
        self.assertLess(est["jobs"]["scan"]["seconds"], est["jobs"]["scan-all"]["seconds"] + 1)

    def test_a_changed_file_brings_back_only_its_album(self):
        core = self.app()
        self.wait(core, core.audio_scan()["job_id"])
        at = {f: core.audio_report(f)["at"] for f in (REAL, MP3)}
        f = self.library / REAL / "01.flac"
        later = time.time() + 60
        os.utime(f, (later, later))  # a tag saved: the file's time changes
        self.assertEqual(core.estimates()["scan"]["albums"], 1)
        seen, progress = [], core.jobs.progress

        def recording(j):
            emit = progress(j)
            return lambda e: (seen.append(e), emit(e))[-1]

        with mock.patch.object(core.jobs, "progress", side_effect=recording):
            r = self.wait(core, core.audio_scan()["job_id"])
        self.assertEqual((r["albums"], r["total"], r["scanned"], r["skipped"]), (2, 2, 1, 1))
        albums = [e for e in seen if e.get("stage") == "albums"]
        self.assertEqual({e["albums"] for e in albums}, {1}, "progress counts the albums scanned")
        self.assertEqual({e["total"] for e in albums if "total" in e}, {2}, "and their songs, as they finish")
        self.assertEqual([e["index"] for e in albums if "index" in e], [0, 1, 2])
        self.assertGreater(core.audio_report(REAL)["at"], at[REAL])
        self.assertFalse(core.audio_report(REAL)["stale"])
        self.assertEqual(core.audio_report(MP3)["at"], at[MP3])
        # Everything (force): every album again; an album asked by name is always scanned
        r = self.wait(core, core.audio_scan(force=True)["job_id"])
        self.assertEqual((r["scanned"], r["skipped"]), (2, 0))
        r = self.wait(core, core.audio_scan([MP3])["job_id"])
        self.assertEqual((r["albums"], r["scanned"], r["skipped"]), (1, 1, 0))

    def test_cancel_keeps_whole_albums_only(self):
        # several songs at once: Cancel hands out no new song, keeps the albums finished, never a part
        from libmn.gui import audioscan, scanwork

        core = self.app()
        started, real = [], scanwork.scan_song
        job = {}

        def song_then_cancel(path, quality=True):
            started.append(path)
            if len(started) == 3:  # the second album's first song: Cancel pressed
                core.jobs.cancel(job["id"])
            return real(path, quality)

        with (
            mock.patch.object(audioscan, "SCAN_POOL", "threads", create=True),
            mock.patch.object(audioscan, "SCAN_WORKERS", 1),
            mock.patch.object(scanwork, "scan_song", song_then_cancel),
        ):
            job["id"] = core.audio_scan()["job_id"]
            r = self.wait(core, job["id"])
        self.assertEqual((r["albums"], r["stopped"], r["damaged"]), (1, True, None))
        self.assertEqual(len(started), 3, "no song handed out after Cancel")
        kept = [f for f in (REAL, MP3) if core.audio_report(f)["scanned"]]
        self.assertEqual(len(kept), 1, "the album whose songs were all measured, not the one cut short")
        self.assertEqual(len(core.audio_report(kept[0])["tracks"]), 2)

    def test_a_scan_is_not_a_read_of_the_music_folder(self):
        # Scan audio and the music folder's read kept one job field: a read asked during a scan answered the scan's job,
        # and the albums list said "scanning" the whole time
        core = self.app()
        with mock.patch.object(core.jobs, "submit", side_effect=lambda kind, label, fn: mock.Mock(id=f"job-{kind}")):
            self.assertEqual(core.audio_scan()["job_id"], "job-scan")
            self.assertIsNone(core.library_albums()["scanning"])
            self.assertEqual(core.library_scan()["job_id"], "job-library")

    def test_a_song_that_cant_be_read_leaves_the_rest_reported(self):
        # the lab's unreadable file: the album's report says the songs it could measure (it failed whole before)
        (self.library / MP3 / "03.flac").write_bytes(b"not audio at all" * 64)
        core = self.app()
        r = self.wait(core, core.audio_scan([MP3])["job_id"])
        self.assertEqual((r["albums"], r["failed"]), (1, []))
        rep = core.audio_report(MP3)
        self.assertTrue(rep["scanned"])
        self.assertEqual(rep["quality"]["verdict"], "lossy_source")
        self.assertEqual(sorted(rep["tracks"]), [f"{MP3}/01.flac", f"{MP3}/02.flac"])

    def test_one_album_and_a_change_to_its_files(self):
        core = self.app()
        job = core.audio_scan([REAL])["job_id"]
        r = self.wait(core, job)
        self.assertEqual((r["albums"], r["total"]), (1, 1))
        # timed by the album's own size, never the whole library's estimate
        self.assertLess(core.jobs.get(job).progress["estimate"], 60)
        rep = core.audio_report(REAL)
        self.assertTrue(rep["scanned"])
        # the per-song analysis: the verdict's measures, and the thresholds they're read against
        self.assertEqual(rep["limits"]["mp3_grid_firm"], decide.MP3_GRID_FIRM)
        self.assertEqual(sorted(rep["tracks"]), [f"{REAL}/01.flac", f"{REAL}/02.flac"])
        self.assertFalse(core.audio_report(MP3)["scanned"], "only the album asked")
        self.assertEqual(core.audio_summary()["last"], {}, "one album isn't a library scan")
        f = self.library / REAL / "01.flac"
        later = time.time() + 60
        os.utime(f, (later, later))
        f.write_bytes(f.read_bytes() + b"\0")
        self.assertTrue(core.audio_report(REAL)["stale"], "the files changed since: Scan again")


if __name__ == "__main__":
    unittest.main()
