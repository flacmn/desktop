"""From recorded sides to an album: the album meter, the waveform, split points from silences and from a release's
lengths, MusicBrainz's sides, and filing tracks into the library bit for bit."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from libmn.capture import filing, record, releases, split, transfer
from libmn.capture.inputs import FileInput, Faults
from tests.helpers import HAVE_FFMPEG, HAVE_FLAC

NEED = unittest.skipUnless(HAVE_FLAC, "flac required")
RATE = 48000


def tone(seconds, freq, level=0.3, rate=RATE):
    t = np.arange(int(seconds * rate)) / rate
    env = np.minimum(1, np.minimum(t, seconds - t) / 0.02)  # no clicks at the edges
    return np.stack([level * env * np.sin(2 * np.pi * freq * t), level * env * np.sin(2 * np.pi * freq * 1.5 * t)], 1)


def side_audio(lengths, gap=2.0, rate=RATE):
    """Tracks of these lengths with `gap` seconds of nothing between them (the input adds the surface noise)."""
    parts = []
    for i, n in enumerate(lengths):
        if i:
            parts.append(np.zeros((int(gap * rate), 2)))
        parts.append(tone(n, 220 * (i + 1)))
    return np.concatenate(parts)


def record_into(t, audio, speed=1.0, bits=24):
    """Record a side of `t` from audio played at `speed` (1.02: 2 % fast), with surface noise, lead-in and run-out."""
    if speed != 1.0:
        idx = np.arange(0, len(audio), speed)
        audio = np.stack([np.interp(idx, np.arange(len(audio)), audio[:, c]) for c in range(2)], 1)
    inp = FileInput(audio, rate=RATE, bits=bits, faults=Faults(noise_db=-62, lead_in=3, run_out=8))
    s = t.new_side()
    record.record_side(inp, s, t.folder, silence_stop=None, on_start=t.save)
    t.save()
    return s, inp


def decoded(path):
    out = subprocess.run(["flac", "-d", "-s", "-c", *record.RAW, str(path)], capture_output=True, check=True).stdout
    return split.unpack(out, 2, 24)


@NEED
class Splitting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        info = FileInput(np.zeros((10, 2)), rate=RATE).info.to_dict()
        self.t = transfer.Transfer.create(self.base, "vinyl", info)

    def tearDown(self):
        self.tmp.cleanup()

    def test_windows_span_and_gaps(self):
        s, _ = record_into(self.t, side_audio([20, 30, 25]))
        w = split.windows(self.t.folder / s.file, s)
        self.assertEqual(w.frames, s.frames)
        self.assertTrue((self.t.folder / f".{Path(s.file).stem}.windows.npz").exists())
        again = split.windows(self.t.folder / s.file, s)  # from the cache
        np.testing.assert_array_equal(again.rms_db, w.rms_db)
        start, end = split.music_span(w)
        self.assertAlmostEqual(start, 3 - split.LEAD, delta=0.1)
        self.assertAlmostEqual(end, 3 + 79 + split.LEAD, delta=0.1)
        points = split.from_silence(w)
        self.assertEqual(len(points), 2)
        for p, want in zip(points, (3 + 20 + 1, 3 + 52 + 1)):  # the middle of each 2 s gap
            self.assertAlmostEqual(p, want, delta=0.8)
        wave = split.overview(w, 400)
        self.assertEqual(len(wave), 400)
        self.assertTrue(0.2 < max(wave) <= 0.5)

    def test_from_lengths_on_a_fast_turntable(self):
        lengths = [20, 30, 25, 12]
        s, _ = record_into(self.t, side_audio(lengths), speed=1.02)
        w = split.windows(self.t.folder / s.file, s)
        # MusicBrainz's lengths are a little off too, and don't include the gaps
        points = split.from_lengths(w, [21, 29, 26, 11])
        truth = np.cumsum([x + 2 for x in lengths[:-1]]) - 1
        for p, want in zip(points, 3 + truth / 1.02):
            self.assertAlmostEqual(p, want, delta=0.8)
        segs = split.segments(w, points)
        self.assertEqual(len(segs), 4)

    def test_a_number_of_tracks(self):
        s, _ = record_into(self.t, side_audio([20, 30, 25]))
        w = split.windows(self.t.folder / s.file, s)
        for p, want in zip(split.from_count(w, 3), (3 + 20 + 1, 3 + 52 + 1)):  # at the two gaps
            self.assertAlmostEqual(p, want, delta=0.8)
        four = split.from_count(w, 4)  # one more than the gaps: the longest track is cut in two
        self.assertEqual(len(four), 3)
        self.assertTrue(any(3 + 24 < p < 3 + 52 for p in four), four)
        self.assertEqual(split.from_count(w, 1), [])
        # only between the start and end the user set: the first gap is left out
        self.assertEqual(len(split.from_count(w, 2, span=(30.0, w.seconds))), 1)
        self.assertGreater(split.from_count(w, 2, span=(30.0, w.seconds))[0], 30)

    def test_lengths_fitted_between_a_start_and_end(self):
        s, _ = record_into(self.t, side_audio([20, 30, 25]))
        w = split.windows(self.t.folder / s.file, s)
        points = split.from_lengths(w, [20, 30, 25], span=(1.0, w.seconds - 0.5))
        for p, want in zip(points, (3 + 20 + 1, 3 + 52 + 1)):
            self.assertAlmostEqual(p, want, delta=0.8)

    def test_quiet_music_isnt_a_gap(self):
        quiet = side_audio([20])
        quiet[int(8 * RATE) : int(10 * RATE)] *= 0.05  # a soft passage, -26 dB: still music
        s, _ = record_into(self.t, quiet)
        self.assertEqual(split.from_silence(split.windows(self.t.folder / s.file, s)), [])

    def test_album_meter(self):
        t = self.t
        t.add_levels({"peak_db": [-9.0, -12.0], "true_peak_db": [-8.5, -11.0]}, 600)
        m = t.add_levels({"peak_db": [-14.0, -7.0], "true_peak_db": [-13.0, -6.2]}, 300)
        self.assertEqual(m["true_peak_db"], [-8.5, -6.2])
        self.assertEqual(m["seconds"], 900)
        self.assertEqual(m["suggest_db"], 0.0)  # -6.2: leaves about 6 dB already
        t.save()
        self.assertEqual(transfer.Transfer.load(t.folder).levels["true_peak_db"], [-8.5, -6.2])
        self.assertIn("Album meter", (t.folder / "transfer.log").read_text())
        t.reset_levels()
        self.assertEqual(t.add_levels({"peak_db": [-20.0, -20.0], "true_peak_db": [-19.0, -18.0]})["suggest_db"], 12.0)


@NEED
class Filing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.library = self.base / "Music"
        self.library.mkdir()
        info = FileInput(np.zeros((10, 2)), rate=RATE).info.to_dict()
        self.t = transfer.Transfer.create(self.base / "transfers", "vinyl", info, equipment="test deck", speed="33")

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_sides_into_the_library(self):
        a, inp_a = record_into(self.t, side_audio([12, 15]))
        b, _ = record_into(self.t, side_audio([18]))
        cuts = []
        for s in (a, b):
            w = split.windows(self.t.folder / s.file, s)
            for start, end in split.segments(w, split.from_silence(w)):
                cuts.append({"side": s.name, "start": start, "end": end})
        self.assertEqual(len(cuts), 3)
        meta = {
            "albumartist": "Test Band",
            "album": "Side Show",
            "date": "1977",
            "tracks": [
                {"source": f"t{i:02d}", "title": title, "track": n, "disc": 1}
                for i, (n, title) in enumerate([(1, "One"), (2, "Two"), (3, "Three")], 1)
            ],
        }
        for c, m in zip(cuts, meta["tracks"]):
            c["source"] = m["source"]
        out = filing.file_album(
            self.t,
            self.library,
            filing.AlbumMeta.from_dict(meta),
            cuts,
            media='12" Vinyl',
            release={"title": "Side Show", "release_id": "abc"},
        )
        folder = self.library / out["folder"]
        self.assertEqual(out["folder"], "Test Band/Side Show (1977)")
        files = sorted(p.name for p in folder.glob("*.flac"))
        self.assertEqual(len(files), 3)
        self.assertTrue((folder / "transfer.json").is_file() and (folder / "transfer.log").is_file())
        from mutagen.flac import FLAC

        f = FLAC(str(folder / files[0]))
        self.assertEqual(f["MEDIA"], ['12" Vinyl'])
        self.assertEqual(f["TITLE"], ["One"])
        self.assertEqual(f.info.bits_per_sample, 24)
        self.assertEqual(f.info.sample_rate, RATE)
        # bit for bit between the fades: the second track of side A is untouched end to end, the first starts with a
        # fade in, and the sides themselves are as recorded
        start, end = cuts[1]["start"], cuts[1]["end"]
        got = decoded(folder / files[1])
        want = inp_a.samples[int(round(start * RATE)) : int(round(end * RATE))]
        np.testing.assert_array_equal(got[: -int(filing.FADE_OUT * RATE)], want[: -int(filing.FADE_OUT * RATE)])
        self.assertTrue(np.all(np.abs(got[-10:]) <= np.abs(want[-10:])))
        first = decoded(folder / files[0])
        self.assertEqual(int(first[0].max()), 0)
        np.testing.assert_array_equal(decoded(self.t.folder / a.file), inp_a.samples[: a.frames])
        j = json.loads((folder / "transfer.json").read_text())
        self.assertEqual(j["filed"]["folder"], out["folder"])
        self.assertEqual([x["side"] for x in j["filed"]["tracks"]], ["A", "A", "B"])
        self.assertIn("Added to the library", (folder / "transfer.log").read_text())

    def test_a_single_files_beside_its_album(self):
        _, inp = record_into(self.t, side_audio([14]))
        a = self.t.sides[0]
        w = split.windows(self.t.folder / a.file, a)
        ((start, end),) = split.segments(w, split.from_silence(w))
        album = self.library / "Test Band" / "Song (1977)"  # the album of the same name, already there
        album.mkdir(parents=True)
        (album / "01 - Other.flac").write_bytes(b"")
        meta = filing.AlbumMeta.from_dict(
            {
                "albumartist": "Test Band",
                "album": "Song",
                "date": "1977",
                "releasetype": "single",
                "tracks": [{"source": "t01", "title": "Song", "track": 1, "disc": 1}],
            }
        )
        out = filing.file_album(
            self.t, self.library, meta, [{"source": "t01", "side": "A", "start": start, "end": end}], media='7" Vinyl'
        )
        self.assertEqual(out["folder"], "Test Band/Song (1977) [Single]")
        self.assertEqual(out["tracks"], ["01 - Song.flac"])
        from mutagen.flac import FLAC

        f = FLAC(str(self.library / out["folder"] / "01 - Song.flac"))
        self.assertEqual((f["RELEASETYPE"], f["MEDIA"], f["ALBUM"]), (["single"], ['7" Vinyl'], ["Song"]))
        self.assertEqual(sorted(p.name for p in album.iterdir()), ["01 - Other.flac"], "the album is left alone")

    def test_songs_go_on_the_end_of_a_various_artists_collection(self):
        from mutagen.flac import FLAC

        for n, (artist, title) in enumerate([("Singer One", "First Find"), ("Band Two", "Second Find")], 1):
            info = FileInput(np.zeros((10, 2)), rate=RATE).info.to_dict()
            t = transfer.Transfer.create(self.base / "transfers", "digital", info)
            record_into(t, side_audio([8]))
            a = t.sides[0]
            w = split.windows(t.folder / a.file, a)
            ((start, end),) = split.segments(w, split.from_silence(w))
            meta = filing.AlbumMeta.from_dict(
                {
                    "albumartist": "",
                    "album": "Radio Finds",
                    "date": "2026",
                    "releasetype": "compilation",
                    "tracks": [{"source": "t01", "title": title, "track": 1, "disc": 1, "artist": artist}],
                }
            )
            folder = filing.destination(
                self.library, meta.__class__.from_dict({**meta.to_dict(), "albumartist": filing.VARIOUS})
            )
            self.assertEqual(filing.collection_next(folder), n)
            out = filing.file_album(t, self.library, meta, [{"source": "t01", "side": "A", "start": start, "end": end}])
            self.assertEqual(out["folder"], "Various Artists/Radio Finds")
            self.assertEqual(out["tracks"], [f"{n:02d} - {title}.flac"])
        folder = self.library / "Various Artists" / "Radio Finds"
        tags = [FLAC(str(p)) for p in sorted(folder.glob("*.flac"))]
        self.assertEqual(
            [(f["ARTIST"][0], f["TRACKNUMBER"][0], f["TRACKTOTAL"][0]) for f in tags],
            [("Singer One", "1", "2"), ("Band Two", "2", "2")],
        )
        self.assertTrue(all(f["ALBUMARTIST"] == ["Various Artists"] and f["COMPILATION"] == ["1"] for f in tags))
        self.assertEqual(len(list((folder / "Transfers").glob("*.log"))), 2, "each song's log is kept")
        self.assertEqual(filing.collections(self.library), [{"name": "Radio Finds", "tracks": 2}])
        meta = filing.AlbumMeta.from_dict(
            {
                "album": "Radio Finds",
                "releasetype": "compilation",
                "tracks": [{"source": "t01", "title": "No artist", "track": 1}],
            }
        )
        with self.assertRaises(ValueError):
            filing.file_album(t, self.library, meta, [{"source": "t01", "side": "A", "start": start, "end": end}])

    def test_nothing_is_left_behind_on_failure(self):
        record_into(self.t, side_audio([5]))
        meta = filing.AlbumMeta.from_dict(
            {"albumartist": "X", "album": "Y", "tracks": [{"source": "t01", "title": "a", "track": 1}]}
        )
        with mock.patch.object(filing, "cut", side_effect=RuntimeError("disk")):
            with self.assertRaises(RuntimeError):
                filing.file_album(self.t, self.library, meta, [{"source": "t01", "side": "A", "start": 1, "end": 4}])
        self.assertEqual(list(self.library.iterdir()), [])
        with self.assertRaises(ValueError):
            filing.file_album(self.t, self.library, meta, [{"source": "t02", "side": "A", "start": 1, "end": 4}])


class Releases(unittest.TestCase):
    RELEASE = {
        "id": "r1",
        "title": "Big Record",
        "date": "1979-03-01",
        "artist-credit": [{"name": "The Band", "artist": {"id": "a1"}}],
        "release-group": {"id": "g1", "first-release-date": "1978"},
        "label-info": [{"label": {"name": "Label"}, "catalog-number": "LP 1"}],
        "media": [
            {
                "position": 1,
                "format": '12" Vinyl',
                "track-count": 3,
                "tracks": [
                    {
                        "number": "A1",
                        "position": 1,
                        "title": "One",
                        "length": 200000,
                        "id": "t1",
                        "recording": {"id": "rec1"},
                    },
                    {"number": "A2", "position": 2, "title": "Two", "length": 180000, "recording": {}},
                    {
                        "number": "B1",
                        "position": 3,
                        "title": "Three",
                        "length": 300000,
                        "recording": {},
                        "artist-credit": [{"name": "Guest"}],
                    },
                ],
            },
            {"position": 2, "format": "DVD-Video", "tracks": [{"number": "1", "title": "Film"}]},
        ],
    }

    def test_plan_by_side(self):
        p = releases.plan(self.RELEASE, "vinyl")
        self.assertEqual(p["media"], '12" Vinyl')
        self.assertEqual([(s["name"], s["tracks"]) for s in p["sides"]], [("A", ["t01", "t02"]), ("B", ["t03"])])
        m = p["meta"]
        self.assertEqual(
            (m["albumartist"], m["date"], m["catalog"], m["mb_release_id"]), ("The Band", "1978", "LP 1", "r1")
        )
        self.assertEqual([t["title"] for t in m["tracks"]], ["One", "Two", "Three"])
        self.assertEqual(m["tracks"][2]["artist"], "Guest")
        self.assertEqual(m["tracks"][0]["length"], 200.0)
        self.assertTrue(p["release"]["fits"])

    def test_a_single_says_so(self):
        r = json.loads(json.dumps(self.RELEASE))
        r["release-group"]["primary-type"] = "Single"
        p = releases.plan(r, "vinyl")
        self.assertEqual(p["meta"]["releasetype"], "single")
        self.assertEqual(p["release"]["type"], "single")
        self.assertEqual(releases.plan(self.RELEASE, "vinyl")["meta"]["releasetype"], "")
        r["release-group"]["primary-type"] = "Broadcast"
        self.assertEqual(releases.plan(r, "vinyl")["meta"]["releasetype"], "")

    def test_numbered_tracks_are_shared_by_length(self):
        r = json.loads(json.dumps(self.RELEASE))
        for i, t in enumerate(r["media"][0]["tracks"], 1):
            t["number"] = str(i)
        self.assertEqual(releases.plan(r, "vinyl")["sides"], [])
        self.assertEqual(releases.share_by_length([200, 180, 300], [385, 305]), [2, 1])
        self.assertEqual(releases.share_by_length([200, 180, 300], [690]), [3])

    def test_side_letters(self):
        self.assertEqual(
            [releases.side_of(n) for n in ("A1", "b2", "AA3", "C", "1", "A2a", "")], ["A", "B", "AA", "C", "", "A", ""]
        )

    def test_search_puts_the_format_first(self):
        cd = {**self.RELEASE, "id": "cd", "media": [{"format": "CD", "track-count": 3}]}
        lp = {**self.RELEASE, "id": "lp", "media": [{"format": '12" Vinyl', "track-count": 3}]}
        client = mock.Mock()
        client.search_releases.return_value = [cd, lp]
        out = releases.search(client, "vinyl", "The Band", "Big Record")
        self.assertEqual([m["release_id"] for m in out["matches"]], ["lp", "cd"])
        client.search_release_query.return_value = [lp]
        releases.search(client, "vinyl", code="5012345678900")
        client.search_release_query.assert_called_with("barcode:5012345678900", 25)
        releases.search(client, "vinyl", code="SHVL 804")
        client.search_release_query.assert_called_with('catno:"SHVL 804"', 25)


@unittest.skipUnless(HAVE_FLAC and HAVE_FFMPEG, "flac and ffmpeg required")
class Api(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.library = base / "Music"
        self.library.mkdir()
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
                "LIBMN_CAPTURE_FILE": str(base / "x.wav"),
            },
        )
        self.env.start()
        audio = side_audio([10, 12])
        stand_in = lambda: FileInput(
            audio, rate=RATE, faults=Faults(noise_db=-62, lead_in=2, run_out=4), id=f"file:{base / 'x.wav'}", name="x"
        )
        self.patch = mock.patch.object(FileInput, "from_env", side_effect=stand_in)
        self.patch.start()
        mb = mock.Mock()
        mb.release.return_value = Releases.RELEASE
        mb.search_releases.return_value = [Releases.RELEASE]
        self.core = App(settings=Settings(library=str(self.library)), mb_client=mb)
        self.http = TestClient(create_app(self.core, token="t"))
        self.http.get("/?token=t")

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def wait(self, job_id):
        deadline = time.time() + 60
        while time.time() < deadline:
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                self.assertEqual(j["state"], "done", j.get("error"))
                return j["result"]
            time.sleep(0.05)
        self.fail("the job didn't finish")

    def test_record_split_and_file(self):
        stand_in = self.http.get("/api/capture/inputs").json()["inputs"][0]
        tid = self.http.post("/api/capture/transfers", json={"source": "vinyl", "input": stand_in["id"]}).json()["id"]
        # a level check over the album goes into the album meter
        job = self.http.post("/api/capture/monitor", json={"transfer": tid}).json()["job_id"]
        album = self.wait(job)["album"]
        self.assertTrue(album["true_peak_db"] and "suggest_db" in album)
        self.assertEqual(self.http.get(f"/api/capture/transfers/{tid}").json()["levels"]["seconds"], album["seconds"])
        for _ in range(2):
            r = self.http.post(f"/api/capture/transfers/{tid}/record", json={"silence_stop": 3}).json()
            self.wait(r["job_id"])
        side = self.http.get(f"/api/capture/transfers/{tid}/sides/A").json()
        self.assertEqual(len(side["gaps"]), 1)
        self.assertTrue(side["waveform"])
        wav = self.http.get(f"/api/capture/transfers/{tid}/sides/A/audio", params={"start": 1, "seconds": 2})
        self.assertEqual(wav.headers["content-type"], "audio/wav")
        self.assertGreater(len(wav.content), 2 * RATE * 2 * 2)
        points = self.http.post(f"/api/capture/transfers/{tid}/sides/A/split", json={}).json()["points"]
        self.assertEqual(len(points), 1)
        self.assertEqual(
            len(
                self.http.post(f"/api/capture/transfers/{tid}/sides/A/split", json={"lengths": [10, 12]}).json()[
                    "points"
                ]
            ),
            1,
        )

        found = self.wait(
            self.http.post(
                f"/api/capture/transfers/{tid}/releases", json={"artist": "The Band", "album": "Big Record"}
            ).json()["job_id"]
        )
        self.assertEqual(found["matches"][0]["release_id"], "r1")
        plan = self.wait(
            self.http.post(f"/api/capture/transfers/{tid}/release", json={"release_id": "r1"}).json()["job_id"]
        )
        self.assertEqual([s["name"] for s in plan["sides"]], ["A", "B"])
        self.assertEqual(self.http.put(f"/api/capture/transfers/{tid}/plan", json={"release": "r1"}).status_code, 200)
        self.assertEqual(self.http.get(f"/api/capture/transfers/{tid}").json()["plan"], {"release": "r1"})

        dest = self.http.post("/api/capture/destination", json={"meta": plan["meta"]}).json()
        self.assertEqual(dest["folder"], "The Band/Big Record (1978)")
        a = self.http.get(f"/api/capture/transfers/{tid}/sides/A").json()
        b = self.http.get(f"/api/capture/transfers/{tid}/sides/B").json()
        cut = a["gaps"][0]["cut"]
        cuts = [
            {"source": "t01", "side": "A", "start": a["span"][0], "end": cut},
            {"source": "t02", "side": "A", "start": cut, "end": a["span"][1]},
            {"source": "t03", "side": "B", "start": b["span"][0], "end": b["span"][1]},
        ]
        out = self.wait(
            self.http.post(
                f"/api/capture/transfers/{tid}/file",
                json={"meta": plan["meta"], "cuts": cuts, "media": plan["media"], "release": plan["release"]},
            ).json()["job_id"]
        )
        self.assertEqual(len(out["tracks"]), 3)
        self.assertTrue((self.library / out["folder"] / "transfer.log").is_file())
        self.assertEqual(self.http.get(f"/api/capture/transfers/{tid}").json()["filed"]["folder"], out["folder"])

        reset = self.http.post(f"/api/capture/transfers/{tid}/levels/reset").json()
        self.assertEqual(reset["levels"], {})
        self.assertEqual(self.http.get(f"/api/capture/transfers/{tid}/sides/Z").status_code, 404)

    def test_a_single_from_digital_in_but_not_from_a_record(self):
        stand_in = self.http.get("/api/capture/inputs").json()["inputs"][0]
        for source, folder in (("digital", "Solo/Hit (2001) [Single]"), ("vinyl", "Solo/Hit (2001)")):
            tid = self.http.post("/api/capture/transfers", json={"source": source, "input": stand_in["id"]}).json()[
                "id"
            ]
            self.wait(self.http.post(f"/api/capture/transfers/{tid}/record", json={"silence_stop": 3}).json()["job_id"])
            a = self.http.get(f"/api/capture/transfers/{tid}/sides/A").json()
            meta = {
                "albumartist": "Solo",
                "album": "Hit",
                "date": "2001",
                "releasetype": "single",
                "tracks": [{"source": "t01", "title": "Hit", "track": 1, "disc": 1}],
            }
            out = self.wait(
                self.http.post(
                    f"/api/capture/transfers/{tid}/file",
                    json={
                        "meta": meta,
                        "cuts": [{"source": "t01", "side": "A", "start": a["span"][0], "end": a["span"][1]}],
                    },
                ).json()["job_id"]
            )
            self.assertEqual(out["folder"], folder)


if __name__ == "__main__":
    unittest.main()
