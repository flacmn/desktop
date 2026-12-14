import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from libmn import phone, tagging
from libmn.tagging import AlbumMeta, TrackMeta
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC, encode_flac, tone_wav

NEED = unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")
TOKEN = "test-token"


@NEED
class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.flac = encode_flac(tone_wav(44100 * 6))

    def setUp(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        self.album = self.library / "Test Artist" / "Test Album (2001)"
        self.album.mkdir(parents=True)
        paths = {}
        for i in (1, 2, 3):
            p = self.album / f"{i:02d}.flac"
            p.write_bytes(self.flac)
            paths[p.name] = p
        tagging.apply(
            self.album,
            AlbumMeta(
                albumartist="Test Artist",
                album="Test Album",
                date="2001",
                tracks=[TrackMeta(f"{i:02d}.flac", f"Track {i}", i) for i in (1, 2, 3)],
            ),
            paths,
        )
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.core = App(settings=Settings(library=str(self.library), quality_check=True), mb_client=object())
        self.http = TestClient(create_app(self.core, token=TOKEN))
        self.http.get(f"/?token={TOKEN}")  # sets the cookie, like the window does

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail(f"job {job_id} did not finish")

    def test_a_cover_embedded_in_the_tracks_is_the_albums_cover_when_there_is_no_cover_file(self):
        import io
        from mutagen.flac import FLAC, Picture
        from PIL import Image

        def picture(colour):
            out = io.BytesIO()
            Image.new("RGB", (300, 300), colour).save(out, "JPEG")
            return out.getvalue()

        art = picture((40, 90, 200))
        for f in sorted(self.album.glob("*.flac")):
            audio, pic = FLAC(f), Picture()
            pic.type, pic.mime, pic.data = 3, "image/jpeg", art
            audio.add_picture(pic)
            audio.save()
        folder = "Test Artist/Test Album (2001)"
        album = self.http.get("/api/library/album", params={"folder": folder}).json()
        first = sorted(self.album.glob("*.flac"))[0].name
        self.assertEqual(album["cover"], f"{folder}/{first}")  # the first track carrying a picture
        for params in ({"path": album["cover"]}, {"folder": folder}):
            r = self.http.get("/api/library/cover", params=params)
            self.assertEqual((r.status_code, r.headers["content-type"], r.content), (200, "image/jpeg", art), params)

        own = picture((200, 40, 40))  # a cover file wins over the embedded one
        (self.album / "cover.jpg").write_bytes(own)
        album = self.http.get("/api/library/album", params={"folder": folder}).json()
        self.assertEqual(album["cover"], f"{folder}/cover.jpg")
        self.assertEqual(self.http.get("/api/library/cover", params={"folder": folder}).content, own)

    def test_an_albums_songs_are_in_its_track_order_not_its_file_names(self):
        # names that sort wrong as paths: tag numbers decide
        paths = {}
        for f in list(self.album.glob("*.flac")):
            f.unlink()
        for name in ("1 Movin' Out.flac", "10 Only the Good.flac", "2 The Stranger.flac", "A Bonus.flac"):
            (self.album / name).write_bytes(self.flac)
            paths[name] = self.album / name
        numbers = {"1 Movin' Out.flac": 1, "10 Only the Good.flac": 10, "2 The Stranger.flac": 2, "A Bonus.flac": 3}
        meta = AlbumMeta(albumartist="Test Artist", album="Test Album", date="2001")
        for n, p in paths.items():  # tagged where they lie: apply would rename them into order
            tagging.write_track(p, meta, TrackMeta(n, n[:-5], numbers[n]))
        album = self.http.get("/api/library/album", params={"folder": "Test Artist/Test Album (2001)"}).json()
        self.assertEqual([t["track"] for t in album["tracks"]], [1, 2, 3, 10])

    def test_an_album_with_no_cover_at_all_has_none(self):
        folder = "Test Artist/Test Album (2001)"
        self.assertIsNone(self.http.get("/api/library/album", params={"folder": folder}).json()["cover"])
        self.assertEqual(self.http.get("/api/library/cover", params={"folder": folder}).status_code, 404)
        first = sorted(self.album.glob("*.flac"))[0].name
        self.assertEqual(self.http.get("/api/library/cover", params={"path": f"{folder}/{first}"}).status_code, 404)
        self.assertEqual(self.http.get("/api/library/cover", params={"path": "../../etc/hosts"}).status_code, 404)

    def test_sizes_show_at_once_and_are_measured_in_the_background(self):
        folder = "Test Artist/Test Album (2001)"
        first = self.http.post("/api/phone/estimate", json={"folders": [folder]}).json()
        self.assertEqual(first["measuring"], 1, "the index's guess first, the files read after")
        self.assertGreater(first["sizes"]["original"], 0)
        for _ in range(100):
            est = self.http.post("/api/phone/estimate", json={"folders": [folder]}).json()
            if not est["measuring"]:
                break
            time.sleep(0.05)
        self.assertEqual(est["measuring"], 0)
        exact = phone.plan_formats(self.library, folder, list(phone.FORMATS))
        self.assertEqual(est["sizes"], {f: a.size for f, a in exact.items()})
        with mock.patch("libmn.tagging.read_track", side_effect=AssertionError("read again")):
            self.assertEqual(
                phone.plan_formats(self.library, folder, ["original"])["original"].size, exact["original"].size
            )

    def test_sizes_after_the_albums_are_checked(self):
        folder = "Test Artist/Test Album (2001)"
        est = self.http.post("/api/phone/estimate", json={"folders": [folder]}).json()
        self.assertEqual(set(est["tiers"]), {"small", "medium", "large"})
        self.assertEqual(est["unchecked"], 1)
        self.assertNotIn("recommended", est, "no size is recommended (owner, 2026-11-30)")
        self.assertIsNone(est["room"], "no phone has reported its space")
        large = est["tiers"]["large"]["choices"][0]
        self.assertEqual((large["verdict"], large["format"]), ("unchecked", "flac16"))
        job = self.http.post("/api/quality/sweep", json={"folders": [folder]}).json()["job_id"]
        self.assertEqual(self.wait(job)["albums"], 1)
        q = self.http.post("/api/quality/albums", json={"folders": [folder]}).json()[folder]
        self.assertNotEqual(q["verdict"], "unchecked")
        self.assertEqual(q["checked"], 3)
        est = self.http.post("/api/phone/estimate", json={"folders": [folder]}).json()
        for t, tier in est["tiers"].items():
            c = tier["choices"][0]
            self.assertEqual(c["verdict"], q["verdict"])
            self.assertTrue(c["reason"], t)
            self.assertEqual(tier["size"], est["sizes"][c["format"]], t)
        if est["available"]["aac256"]:
            self.assertLess(est["tiers"]["small"]["size"], est["tiers"]["medium"]["size"])
        est = self.http.post("/api/phone/estimate", json={"folders": [folder], "overrides": {folder: "aac128"}}).json()
        c = est["tiers"]["medium"]["choices"][0]
        if est["available"]["aac128"]:
            self.assertEqual((c["format"], c["reason"], c.get("overridden")), ("aac128", "your choice", True))
        with mock.patch("libmn.gui.phonelink.PhoneLink.set_offer") as offer:
            job = self.http.post(
                "/api/phone/send", json={"folders": [folder], "format": "large", "overrides": {folder: "original"}}
            ).json()["job_id"]
            self.assertEqual(self.wait(job)["albums"], 1)
        self.assertEqual(offer.call_args[0][0][0].format, "original")
        with mock.patch("libmn.gui.phonelink.PhoneLink.set_offer") as offer:
            job = self.http.post("/api/phone/send", json={"folders": [folder], "format": "medium"}).json()["job_id"]
            self.assertEqual(self.wait(job)["albums"], 1)
        self.assertEqual(offer.call_args[0][0][0].format, "flac16")

    def test_a_lossy_source_points_at_the_librarys_lossy_copy(self):
        from libmn.gui import audio

        folder = "Test Artist/Test Album (2001)"
        mp3 = self.library / "Test Artist" / "Test Album (MP3)"
        mp3.mkdir()
        for f in sorted(self.album.glob("*.flac")):
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(f),
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "128k",
                    str(mp3 / (f.stem + ".mp3")),
                ],
                check=True,
            )
        self.core.library = None
        lossy = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16000, "grid": [], "mp3_grid": [{"contrast": 60}]}
        with mock.patch.object(audio, "cached_analysis", return_value=lossy):
            c = self.http.post("/api/phone/estimate", json={"folders": [folder]}).json()["tiers"]["medium"]["choices"][
                0
            ]
        self.assertEqual(c["verdict"], "lossy_source")
        self.assertIn("Test Artist/Test Album (MP3)", c["reason"])
        # with the quality check off the same analysis is ignored: no AAC 256 floor, no verdict
        self.core.settings.quality_check = False
        with mock.patch.object(audio, "cached_analysis", return_value=lossy):
            est = self.http.post("/api/phone/estimate", json={"folders": [folder]}).json()
        c = est["tiers"]["medium"]["choices"][0]
        self.assertEqual((c["verdict"], c["format"]), ("unchecked", "flac16"))
        self.assertEqual(est["unchecked"], 0, "nothing is waiting for a check that is off")

    def first_track(self):
        album = self.http.get("/api/library/album", params={"folder": "Test Artist/Test Album (2001)"}).json()
        return album, album["tracks"][0]["path"]

    # ---- guard -----------------------------------------------------------------------------------------------
    def test_the_api_needs_the_token(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app

        bare = TestClient(create_app(self.core, token=TOKEN))
        self.assertEqual(bare.get("/api/health").status_code, 401)
        self.assertEqual(bare.get("/api/health", headers={"x-libmn-token": "wrong"}).status_code, 401)
        self.assertEqual(bare.get("/api/health", headers={"x-libmn-token": TOKEN}).status_code, 200)

    def test_other_hosts_are_refused(self):
        self.assertEqual(self.http.get("/api/health", headers={"host": "evil.example:80"}).status_code, 403)

    # ---- library ---------------------------------------------------------------------------------------------
    def test_scan_lists_the_album_and_its_tracks(self):
        self.wait(self.http.post("/api/library/scan").json()["job_id"])
        lib = self.http.get("/api/library").json()
        self.assertEqual(
            [(a["artist"], a["album"], a["year"], a["tracks"]) for a in lib["albums"]],
            [("Test Artist", "Test Album", "2001", 3)],
        )
        album, _ = self.first_track()
        self.assertEqual([t["title"] for t in album["tracks"]], ["Track 1", "Track 2", "Track 3"])
        self.assertIn("no cover", album["issues"])

    def test_an_albums_colour_can_be_chosen_and_given_back_to_its_cover(self):
        from PIL import Image

        Image.new("RGB", (100, 100), (31, 79, 143)).save(self.album / "cover.png")
        self.wait(self.http.post("/api/library/scan").json()["job_id"])
        album = lambda: self.http.get("/api/library").json()["albums"][0]
        self.assertEqual((album()["colour"], album()["colour_auto"]), ("#1f4f8f", "#1f4f8f"))
        folder = album()["folder"]
        self.http.post("/api/library/colour", json={"folder": folder, "colour": "#B0563A"})
        self.assertEqual((album()["colour"], album()["colour_auto"]), ("#b0563a", "#1f4f8f"))
        self.assertEqual(
            self.http.post("/api/library/colour", json={"folder": folder, "colour": "red"}).status_code, 400
        )
        self.http.post("/api/library/colour", json={"folder": folder, "colour": ""})  # back to the cover's
        self.assertEqual(album()["colour"], "#1f4f8f")

    def test_a_new_album_with_problems_is_said_once(self):
        self.wait(self.http.post("/api/library/scan").json()["job_id"])
        self.assertEqual(self.http.get("/api/library/added").json()["albums"], [])  # the first read only remembers
        new = self.library / "Test Artist" / "Second (2002)"
        new.mkdir()
        (new / "01.flac").write_bytes(self.flac)  # no tags, no cover
        self.core.library = None
        self.wait(self.http.post("/api/library/scan").json()["job_id"])
        added = self.http.get("/api/library/added").json()["albums"]
        self.assertEqual([a["folder"] for a in added], ["Test Artist/Second (2002)"])
        self.assertIn("no cover", added[0]["problems"])
        self.assertIn("Test Artist/Second (2002)", self.http.get("/api/health-check").json()["album_checks"])
        self.assertEqual(self.http.post("/api/library/added/dismiss", json={}).json()["albums"], [])
        self.core.library = None
        self.wait(self.http.post("/api/library/scan").json()["job_id"])
        self.assertEqual(self.http.get("/api/library/added").json()["albums"], [])  # said once, not again

    def test_library_needs_a_folder(self):
        self.core.settings.library = ""
        r = self.http.post("/api/library/scan")
        self.assertEqual(r.status_code, 400)
        self.assertIn("library", r.json()["error"])

    def test_library_paths_cannot_escape(self):
        self.assertEqual(self.http.get("/api/library/file", params={"path": "../config.json"}).status_code, 404)
        self.assertEqual(self.http.get("/api/audio", params={"path": "../config.json"}).status_code, 404)

    # ---- audio -----------------------------------------------------------------------------------------------
    def test_peaks_spectrogram_analysis_and_playback_of_a_library_track(self):
        _, path = self.first_track()
        q = {"path": path}
        peaks = self.http.get("/api/track/peaks", params={**q, "n": 200}).json()
        self.assertEqual((peaks["n"], len(peaks["peaks"])), (200, 400))
        self.assertTrue(max(peaks["peaks"]) > 0.1)
        png = self.http.get("/api/track/spectrogram.png", params={**q, "w": 400, "h": 200})
        self.assertEqual((png.status_code, png.content[:4]), (200, b"\x89PNG"))
        analysis = self.http.get("/api/track/analysis", params=q).json()
        self.assertEqual(analysis["sample_rate"], 44100)
        self.assertIn("verdict", analysis)
        wf = self.http.get("/api/track/spectrum3d", params={**q, "slices": 12, "bins": 48}).json()
        self.assertEqual((wf["slices"], wf["bins"], len(wf["levels"]), len(wf["levels"][0])), (12, 48, 12, 48))
        full = self.http.get("/api/audio", params=q)
        self.assertEqual((full.status_code, full.headers["content-type"]), (200, "audio/flac"))
        part = self.http.get("/api/audio", params=q, headers={"range": "bytes=0-99"})
        self.assertEqual((part.status_code, len(part.content)), (206, 100))
        self.assertEqual(full.content, (self.library / path).read_bytes())
        wav = self.http.get("/api/audio", params={**q, "wav": True})
        self.assertEqual((wav.status_code, wav.content[:4]), (200, b"RIFF"))

    # ---- settings and events ---------------------------------------------------------------------------------
    def test_settings_round_trip_and_reject_bad_values(self):
        other = Path(self.tmp.name) / "Other"
        r = self.http.put("/api/settings", json={"library": str(other), "nope": 1}).json()
        self.assertEqual(r["settings"]["library"], str(other))
        self.assertEqual(r["rejected"], ["nope"])
        self.assertEqual(self.http.get("/api/settings").json()["library"], str(other))
        r = self.http.put("/api/settings", json={"cd_offset": 45}).json()
        self.assertEqual(r["settings"]["cd_offset"], 45)
        self.assertEqual(self.http.put("/api/settings", json={"cd_offset": "soon"}).json()["rejected"], ["cd_offset"])

    def test_events_arrive_over_the_websocket(self):
        with self.http.websocket_connect("/api/events") as ws:
            self.assertEqual(ws.receive_json()["type"], "hello")
            self.http.post("/api/library/scan")
            kinds = set()
            for _ in range(200):
                e = ws.receive_json()
                kinds.add(e["type"])
                if e["type"] == "library":
                    break
            self.assertIn("job", kinds)
            self.assertIn("library", kinds)

    # ---- Health check › Clean up and the Inbox ------------------------------------------------------------------
    def test_tidy_look_write_and_undo(self):
        from mutagen.flac import FLAC

        song = sorted(self.album.glob("*.flac"))[0]
        f = FLAC(song)
        f["TITLE"] = "Track 1 (feat. Someone)"
        f["COMMENT"] = "ripped by xyz"
        f.save()
        found = self.wait(self.http.post("/api/cleanup/tidy/look").json()["job_id"])
        counts = {r["rule"]: r["count"] for r in found["rules"]}
        self.assertEqual(counts["feat"], 2)  # the title, and the artist it joins
        self.assertGreaterEqual(counts["junk"], 1)
        done = self.wait(self.http.post("/api/cleanup/tidy/apply", json={"rules": ["feat"]}).json()["job_id"])
        self.assertEqual(done["problems"], [])
        f = FLAC(song)
        self.assertEqual(f["TITLE"], ["Track 1"])
        self.assertEqual(f["COMMENT"], ["ripped by xyz"])  # not chosen, so kept
        tidies = self.http.get("/api/cleanup/tidy/history").json()["tidies"]
        self.assertEqual(len(tidies), 1)
        self.http.post("/api/cleanup/tidy/undo", json={"journal": tidies[0]["journal"]}).raise_for_status()
        self.assertEqual(FLAC(song)["TITLE"], ["Track 1 (feat. Someone)"])
        self.settle()

    def test_songs_named_from_their_tags(self):
        for i, p in enumerate(sorted(self.album.glob("*.flac")), 1):
            p.rename(p.with_name(f"take {i}.flac"))
        plan = self.wait(self.http.post("/api/cleanup/rename/look").json()["job_id"])
        self.assertEqual(
            sorted(m["to"].split("/")[-1] for m in plan["moves"]),
            ["01 - Track 1.flac", "02 - Track 2.flac", "03 - Track 3.flac"],
        )
        r = self.http.post("/api/cleanup/rename/apply", json={"token": plan["token"]}).json()
        self.assertEqual(len(r["moved"]), 3)
        self.assertTrue((self.album / "02 - Track 2.flac").is_file())
        self.assertFalse(list(self.album.glob("take *")))
        self.settle()

    def settle(self, timeout=30):
        """Wait for the jobs a change starts (the library read again) to finish before the folder is removed."""
        deadline = time.time() + timeout
        while time.time() < deadline and any(
            j["state"] in ("queued", "running") for j in self.http.get("/api/jobs").json()
        ):
            time.sleep(0.05)

    def test_an_album_comes_in_through_the_inbox(self):
        self.core.mb = None  # no MusicBrainz here: filed by its own tags
        src = Path(self.tmp.name) / "Downloads" / "Test Artist - Second"
        src.mkdir(parents=True)
        for i in (1, 2):
            (src / f"{i:02d} x.flac").write_bytes(self.flac)
        tagging.apply(
            src,
            AlbumMeta(
                albumartist="Test Artist",
                album="Second",
                date="2003",
                tracks=[TrackMeta(f"{i:02d} x.flac", f"Song {i}", i) for i in (1, 2)],
            ),
            {p.name: p for p in src.glob("*.flac")},
        )
        for i, p in enumerate(sorted(src.glob("*.flac")), 1):  # named as a download might be
            p.rename(p.with_name(f"Test Artist - Second - {i}.flac"))
        job = self.http.post(
            "/api/inbox/import", json={"albums": [{"src": str(src), "target": "Test Artist/Second"}]}
        ).json()
        self.wait(job["job_id"])
        deadline = time.time() + 60
        while time.time() < deadline:
            items = self.http.get("/api/inbox").json()["items"]
            if items and items[0]["state"] in ("ready", "failed"):
                break
            time.sleep(0.1)
        item = items[0]
        self.assertEqual(item["state"], "ready", item.get("error"))
        self.assertEqual(item["target"], "Test Artist/Second (2003)")
        out = self.http.post(f"/api/inbox/{item['id']}/file", json={}).json()
        self.assertEqual(out["folder"], "Test Artist/Second (2003)")
        filed = self.library / "Test Artist" / "Second (2003)"
        self.assertEqual(sorted(p.name for p in filed.glob("*.flac")), ["01 - Song 1.flac", "02 - Song 2.flac"])
        self.assertEqual(len(list(src.glob("*.flac"))), 2)  # the download itself is never moved
        self.assertEqual(self.http.get("/api/inbox").json()["items"], [])
        self.settle()


if __name__ == "__main__":
    unittest.main()
