"""What the quality check finds (a Settings switch, off by default) reaches the rest of the app: an album found "made
from an MP3" says so in /api/library (its card and page) and in Health check › Low quality, and still does after a
restart; once its files change, the old verdict no longer stands. Off, or for a call it no longer makes, nothing shows."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index
from tests.test_health import flac_bytes, write_track

MP3 = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16000, "grid": [], "mp3_grid": [{"contrast": 60}]}
UPSAMPLED = {"verdict": "UPSAMPLED", "cutoff_hz": 22050, "grid": [], "mp3_grid": []}  # a cliff alone


class Verdicts(unittest.TestCase):
    def setUp(self):
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        self.album = self.library / "Test Artist" / "Test Album"
        for n in (1, 2, 3):
            write_track(self.album / f"{n:02d}.flac", flac_bytes(0.5), f"Song {n}", n, album="Test Album")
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
        self.folder = "Test Artist/Test Album"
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
        self.apps.append(core)
        return core

    def checked(self, core, result):
        from libmn.gui import audio

        with (
            mock.patch.object(audio, "cached_analysis", return_value=result),
            mock.patch.object(audio, "bits_used", return_value=None),
        ):
            return core.quality_albums([self.folder])[self.folder]

    def entry(self, core):
        return next(a for a in core.library_albums()["albums"] if a["folder"] == self.folder)

    def test_a_verdict_reaches_the_library_and_survives_a_restart(self):
        core = self.app()
        self.assertNotIn("verdict", self.entry(core))
        q = self.checked(core, MP3)
        self.assertEqual(q["verdict"], "lossy_source")
        self.assertTrue(q["changed"])
        self.assertEqual(self.entry(core)["verdict"], "lossy_source")
        self.assertEqual(self.entry(self.app())["verdict"], "lossy_source", "kept in the data folder")

    def test_a_cliff_alone_and_a_fine_album_show_no_verdict(self):
        core = self.app()
        self.checked(core, MP3)
        q = self.checked(core, UPSAMPLED)
        self.assertEqual(q["verdict"], "none")
        self.assertNotIn("verdict", self.entry(core), "a later check replaces the call; no 'lossless' claim")
        core.health_index = health.scan(self.library.resolve())
        album = next(a for a in core.health_report()["albums"] if a["folder"] == self.folder)
        self.assertNotIn(health.QUALITY, album["to_fix"])

    def test_the_cutoff_comes_with_the_verdict(self):
        core = self.app()
        self.checked(core, MP3)
        self.assertEqual(self.entry(core)["verdict_cutoff_hz"], 16000)
        self.assertEqual(self.entry(core)["verdict_codec"], "mp3")

    def test_changed_files_drop_the_old_verdict(self):
        core = self.app()
        self.checked(core, MP3)
        self.assertEqual(self.entry(core)["verdict"], "lossy_source")
        write_track(self.album / "04.flac", flac_bytes(0.5), "Song 4", 4, album="Test Album")
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        self.assertNotIn("verdict", self.entry(core))

    def test_health_check_lists_it_under_low_quality(self):
        core = self.app()
        core.health_index = health.scan(self.library.resolve())
        before = core.health_report()
        self.checked(core, MP3)
        report = core.health_report()
        album = next(a for a in report["albums"] if a["folder"] == self.folder)
        self.assertIn(health.QUALITY, album["to_fix"])
        # in the words every screen uses (decide.note, qualityNote in ui.js), so they never disagree
        self.assertTrue(any(f["text"] == "Made from an MP3 file: sound stops at 16.0 kHz" for f in album["findings"]))
        self.assertEqual(report["counts"][health.QUALITY], before["counts"][health.QUALITY] + 1)

    def test_off_by_default_shows_no_verdict_and_measures_nothing(self):
        from libmn.gui import audio
        from libmn.gui.settings import Settings

        self.assertFalse(Settings().quality_check)
        self.settings.quality_check = False
        core = self.app()
        with (
            mock.patch.object(audio, "analyze") as analyze,
            mock.patch.object(audio, "cached_analysis", return_value=MP3) as cached,
            mock.patch.object(audio, "bits_used", return_value=16),
        ):
            q = core.quality_albums([self.folder])[self.folder]
            q2 = core.quality_album(self.folder)
        analyze.assert_not_called()
        cached.assert_not_called()
        self.assertEqual((q["verdict"], q2["verdict"]), ("unchecked", "unchecked"))
        self.assertEqual(q["detail"], "")
        self.assertNotIn("verdict", self.entry(core))
        self.assertEqual(core._noted_verdicts(), {})

    def test_an_old_verdict_of_a_dropped_kind_is_not_shown(self):
        """quality.json from earlier scans: 'lossless', 'upsampled', and a lossy source by dropouts (no codec, no grid)."""
        import json

        from libmn import paths

        core = self.app()
        entry = next(a for a in core.library.albums if a.folder == self.folder)
        data = paths.data_dir()
        data.mkdir(parents=True, exist_ok=True)
        for old, shown in (
            ({"verdict": "upsampled", "cutoff_hz": 22050}, None),
            ({"verdict": "lossless"}, None),
            ({"verdict": "inconclusive", "why": "cliff"}, None),
            ({"verdict": "lossy_source", "cutoff_hz": 16000, "codec": None}, None),
            ({"verdict": "lossy_source", "codec": "aac"}, "lossy_source"),
            ({"verdict": "padded"}, "padded"),
        ):
            (data / "quality.json").write_text(
                json.dumps({self.folder: {**old, "audio_signature": entry.audio_signature}}), encoding="utf-8"
            )
            core = self.app()
            self.assertEqual(self.entry(core).get("verdict"), shown, old)
            core.health_index = health.scan(self.library.resolve())
            album = next(a for a in core.health_report()["albums"] if a["folder"] == self.folder)
            self.assertEqual(health.QUALITY in album["to_fix"], shown is not None, old)

    def test_one_song_from_an_mp3_makes_the_album_compressed(self):
        """Every song checked counts, and one is enough."""
        from libmn.gui import audio

        core = self.app()
        songs = sorted(self.album.glob("*.flac"))
        found = {songs[1].name: MP3}
        with (
            mock.patch.object(audio, "cached_analysis", side_effect=lambda p: found.get(p.name, {"verdict": "PASS"})),
            mock.patch.object(audio, "bits_used", return_value=None),
        ):
            q = core.quality_albums([self.folder])[self.folder]
        self.assertEqual((q["verdict"], q["songs"], q["checked"]), ("lossy_source", 1, 3))
        self.assertEqual(self.entry(core)["verdict"], "lossy_source", "the card says Compressed (qualityOf in ui.js)")

    def test_a_cover_added_leaves_the_verdict(self):
        """Upload cover or Find covers put cover.png in the folder: the verdict is signed on the audio files alone."""
        core = self.app()
        self.checked(core, MP3)
        (self.album / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        self.assertEqual(self.entry(core)["verdict"], "lossy_source", "a cover is not a change to the songs")
        self.assertEqual(self.entry(self.app())["verdict"], "lossy_source", "nor after a restart")
        song = self.album / "02.flac"
        song.write_bytes(song.read_bytes() + b"\0" * 16)
        os.utime(song, (song.stat().st_atime, song.stat().st_mtime + 10))
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        self.assertNotIn("verdict", self.entry(core), "a changed song drops it")

    def test_a_verdict_kept_before_the_audio_signature_is_re_signed(self):
        """quality.json written before the audio signature carries only "signature" (audio and covers): it stands while that matches,
        and is re-signed with the audio files alone, so a cover added afterwards leaves it."""
        import json

        from libmn import paths

        core = self.app()
        entry = next(a for a in core.library.albums if a.folder == self.folder)
        data = paths.data_dir()
        data.mkdir(parents=True, exist_ok=True)
        (data / "quality.json").write_text(
            json.dumps({self.folder: {"verdict": "padded", "detail": "", "signature": entry.signature}}),
            encoding="utf-8",
        )
        core = self.app()
        self.assertEqual(self.entry(core)["verdict"], "padded")
        kept = json.loads((data / "quality.json").read_text(encoding="utf-8"))[self.folder]
        self.assertEqual(kept.get("audio_signature"), entry.audio_signature)
        (self.album / "cover.jpg").write_bytes(b"\xff\xd8\xff" + b"\0" * 64)
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        self.assertEqual(self.entry(core)["verdict"], "padded")

    def test_a_tag_save_and_its_undo_keep_the_verdict(self):
        # a save changes each file's size and time, not its audio
        core = self.app()
        self.checked(core, MP3)
        meta = core.album_tags(self.folder)["meta"]
        meta["genre"] = "Ambient"
        saved = core.album_tags_save(self.folder, meta)
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        self.assertEqual(self.entry(core).get("verdict"), "lossy_source", "after the save")
        core.album_tags_undo(self.folder, saved["undo"])
        core.library = library_index.scan(self.library.resolve(), layout_only=True)
        self.assertEqual(self.entry(core).get("verdict"), "lossy_source", "after its Undo")

    def test_an_old_verdict_whose_files_changed_is_dropped(self):
        import json

        from libmn import paths

        data = paths.data_dir()
        data.mkdir(parents=True, exist_ok=True)
        (data / "quality.json").write_text(
            json.dumps({self.folder: {"verdict": "upsampled", "signature": "not-the-files-now"}}), encoding="utf-8"
        )
        self.assertNotIn("verdict", self.entry(self.app()))


if __name__ == "__main__":
    unittest.main()
