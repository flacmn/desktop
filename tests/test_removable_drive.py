"""A music folder on a removable drive: its caches are found again when the drive mounts at another path, a FAT32
drive's hour-off file times are no change, the last health check is shown without the drive and what MusicBrainz
said is kept, and the app notices the drive coming and going (watch_tick)."""

import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import health, library_index, volumes
from tests.test_health import Base, FakeMBIds, jpeg, write_track, flac_bytes


class Volumes(unittest.TestCase):
    def test_the_same_folder_on_the_same_drive_has_one_key_wherever_it_is_mounted(self):
        a = volumes.cache_key(Path("/Volumes/MUSIC/Albums"), ("UUID-1", "Albums"))
        b = volumes.cache_key(Path("/Volumes/MUSIC 1/Albums"), ("UUID-1", "Albums"))
        self.assertEqual(a, b)
        self.assertNotEqual(a, volumes.cache_key(Path("/Volumes/MUSIC/Albums"), ("UUID-2", "Albums")))
        self.assertNotEqual(a, volumes.cache_key(Path("/Volumes/MUSIC/Albums"), ("UUID-1", "Other")))

    def test_a_folder_without_a_drive_id_keeps_its_old_key(self):
        with mock.patch.object(volumes, "volume_id", return_value=""):
            self.assertEqual(volumes.cache_key(Path("/home/x/Music")), volumes.path_key(Path("/home/x/Music")))

    def test_the_system_disk_has_no_id(self):
        self.assertEqual(volumes.volume_id(volumes._system_mount()), "")

    def test_find_looks_through_the_mounted_drives(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self._find(Path(tmp))

    def _find(self, drive: Path):
        with (
            mock.patch.object(volumes, "mounted", return_value=[drive]),
            mock.patch.object(volumes, "volume_id", side_effect=lambda m: "UUID-1" if m == drive else ""),
        ):
            self.assertEqual(volumes.find(("UUID-1", ".")), drive)
            self.assertIsNone(volumes.find(("UUID-2", ".")))
            self.assertIsNone(volumes.find(("UUID-1", "no such folder here")))


class Drive(Base):
    """The library moved to another mount point of the same drive: everything is reused."""

    def setUp(self):
        super().setUp()
        self.data = Path(self.tmp.name) / "data"
        self.env = mock.patch.dict(
            os.environ, {"LIBMN_DATA": str(self.data), "LIBMN_CACHE": str(Path(self.tmp.name) / "cache")}
        )
        self.env.start()
        base = Path(self.tmp.name).resolve()
        # every folder in the test's temp directory is "on" one drive, mounted at the temp directory
        self.vol = mock.patch.object(
            volumes, "volume_of", side_effect=lambda p: ("UUID-1", Path(p).resolve().relative_to(base).parts[-1])
        )
        self.vol.start()

    def tearDown(self):
        self.vol.stop()
        self.env.stop()
        super().tearDown()

    def remount(self) -> Path:
        """The same drive at a new path: the folder copied with its file times, as a fresh mount shows them."""
        new = Path(self.tmp.name) / "MUSIC 1" / "Music"
        new.parent.mkdir()
        shutil.copytree(self.root, new, copy_function=shutil.copy2)
        shutil.rmtree(self.root)
        return new

    def tagged(self):
        folder = self.root / "Test Artist" / "Test Album"
        for n, title in ((1, "One"), (2, "Two"), (4, "Four")):
            write_track(
                folder / f"{n:02d} - {title}.flac",
                flac_bytes(),
                title,
                n,
                tags={"MUSICBRAINZ_ALBUMID": "rel-album", "MUSICBRAINZ_TRACKID": f"rec-{title}"},
            )
        (folder / "cover.jpg").write_bytes(jpeg())
        return folder

    def test_a_remounted_drive_is_not_read_again(self):
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())
        first = health.scan(self.root)
        library_index.scan(self.root)
        new = self.remount()
        with (
            mock.patch.object(health, "read_album", side_effect=AssertionError("re-read")),
            mock.patch.object(library_index, "read_album", side_effect=AssertionError("re-read")),
        ):
            again = health.scan(new)
            index = library_index.scan(new)
        self.assertEqual([a.folder for a in again.albums], [a.folder for a in first.albums])
        self.assertEqual(len(index.albums), 1)

    def test_an_hour_off_file_time_is_no_change(self):
        folder = self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")], cover=jpeg())
        health.scan(self.root)
        for p in folder.iterdir():
            st = p.stat()
            os.utime(p, (st.st_atime, st.st_mtime + 3600))
        with mock.patch.object(health, "read_album", side_effect=AssertionError("re-read")):
            health.scan(self.root)
        with mock.patch.object(health, "read_album", side_effect=AssertionError("re-read")):
            health.scan(self.root)  # the signature now is today's, so it settles
        (folder / "01 - One.flac").write_bytes(flac_bytes(3.0))
        with mock.patch.object(health, "read_album", wraps=health.read_album) as read:
            health.scan(self.root)
        self.assertEqual(read.call_count, 1, "a real change is still read again")

    def test_musicbrainz_is_asked_again_only_when_the_album_changes_or_the_answer_is_old(self):
        folder = self.tagged()
        mb = FakeMBIds()
        first = health.scan(self.root, mb_client=mb).albums[0]
        self.assertEqual(mb.calls, [("release", "rel-album")])
        mb.calls.clear()
        again = health.scan(self.root, mb_client=mb).albums[0]
        self.assertEqual(mb.calls, [], "unchanged: what MusicBrainz said is reused")
        self.assertEqual(again.musicbrainz, first.musicbrainz)
        self.assertEqual([m["title"] for f in again.findings if f.kind == health.MISSING for m in f.missing], ["Three"])
        with mock.patch.object(health.time, "time", return_value=time.time() + health.MB_FRESH + 60):
            health.scan(self.root, mb_client=mb)
        self.assertEqual(mb.calls, [("release", "rel-album")], "asked again after MB_FRESH")
        mb.calls.clear()
        (folder / "01 - One.flac").write_bytes((folder / "01 - One.flac").read_bytes() + b"\0")
        health.scan(self.root, mb_client=mb)
        self.assertEqual(mb.calls, [("release", "rel-album")], "asked again when the album changed")

    def test_the_last_report_reads_back_without_the_drive(self):
        self.tagged()
        self.album("Test Artist/Test Album (MP3)", [(1, "One")], fmt="mp3", album="Test Album (MP3)")
        report = health.scan(self.root, mb_client=FakeMBIds())
        cache = health.cache_path(self.root)
        shutil.rmtree(self.root)  # unplugged
        back = health.load_report(self.root, cache)
        self.assertIsNotNone(back)
        self.assertEqual(back.counts(), report.counts())
        self.assertEqual(back.checked_at, report.checked_at)
        a = back.get("Test Artist/Test Album")
        self.assertEqual(a.musicbrainz, report.get("Test Artist/Test Album").musicbrainz)
        self.assertIn(health.MISSING, a.kinds)
        self.assertIsNone(health.load_report(Path(self.tmp.name) / "never checked"))

    def test_an_old_path_keyed_cache_is_picked_up(self):
        self.album("Test Artist/Test Album", [(1, "One")], cover=jpeg())
        legacy = library_index.legacy_cache_path(self.root, prefix="health-")
        health.scan(self.root, cache=legacy)
        with mock.patch.object(health, "read_album", side_effect=AssertionError("re-read")):
            health.scan(self.root)
        self.assertTrue(health.cache_path(self.root).is_file())


class Watch(Base):
    """The app notices the drive: the last report is shown at once, then brought up to date in the background."""

    def setUp(self):
        super().setUp()
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        base = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two"), (4, "Four")], total=4, cover=jpeg())
        self.events = []
        self.App, self.Settings = App, Settings
        self.core = App(settings=Settings(library=str(self.root)), mb_client=FakeMBIds(), broadcast=self.events.append)

    def tearDown(self):
        self.core.shutdown()
        self.env.stop()
        super().tearDown()

    def wait(self, core):
        for _ in range(200):
            if not core._health_job:
                return
            time.sleep(0.02)
        self.fail("the check did not finish")

    def test_reopening_shows_the_last_check_and_updates_it_quietly(self):
        self.core.health_scan()
        self.wait(self.core)
        core = self.App(
            settings=self.Settings(library=str(self.root)), mb_client=FakeMBIds(), broadcast=self.events.append
        )
        out = core.health_report()
        self.assertTrue(out["checked"], "shown straight away, from the cache")
        self.assertEqual(out["counts"]["albums"], 1)
        core.watch_tick()
        self.assertIn({"type": "drive", "connected": True, "library": str(self.root)}, self.events)
        self.assertIsNone(core.health_report()["running"], "the update doesn't hide the report")
        self.wait(core)
        self.assertTrue(core.health_report()["checked"])
        core.shutdown()

    def test_an_unplugged_drive_keeps_its_report_and_is_found_at_a_new_path(self):
        self.core.settings.library_volume, self.core.settings.library_volume_path = "UUID-1", "Music"
        self.core.watch_tick()
        self.wait(self.core)
        self.core.health_scan()
        self.wait(self.core)
        moved = Path(self.tmp.name) / "MUSIC 1" / "Music"
        moved.parent.mkdir()
        self.root.rename(moved)
        with mock.patch.object(volumes, "find", return_value=None):
            self.core.watch_tick()
        out = self.core.health_report()
        self.assertFalse(out["library_ok"])
        self.assertTrue(out["checked"], "the last check stays on screen")
        self.assertEqual(self.events[-1]["type"], "drive")
        self.assertFalse(self.events[-1]["connected"])
        with (
            mock.patch.object(volumes, "find", return_value=moved),
            mock.patch.object(volumes, "volume_of", return_value=("UUID-1", "Music")),
        ):
            self.core.watch_tick()
            self.assertEqual(self.core.settings.library, str(moved))
            self.assertIn({"type": "drive", "connected": True, "library": str(moved)}, self.events)
            self.wait(self.core)
        self.assertTrue(self.core.health_report()["library_ok"])


if __name__ == "__main__":
    unittest.main()
