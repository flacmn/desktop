"""Playlists as M3U: export as extended M3U8 with relative paths when
the songs are under the file's folder, else absolute; import M3U/M3U8 (relative, absolute, file:// URLs, Windows
separators) into a new playlist, matching by path, then by artist and title; songs not found stay as missing."""

import os
import unittest
from pathlib import Path
from unittest import mock

from libmn import playlists
from tests.test_health import Base, FakeMB


class Parse(unittest.TestCase):
    def test_extended_lines(self):
        data = (
            "\ufeff#EXTM3U\n#EXTINF:215,Radiohead - Airbag\nRadiohead/OK Computer/01 - Airbag.flac\n\n"
            "# a comment\nC:\\Music\\Björk\\Homogenic\\01 - Hunter.flac\n"
            '#EXTINF:-1 tvg-id="x",Just a title\nfile:///Users/me/Music/a%20b.flac\n'
        ).encode("utf-8")
        got = playlists.parse_m3u(data)
        self.assertEqual(
            [e["location"] for e in got],
            [
                "Radiohead/OK Computer/01 - Airbag.flac",
                "C:\\Music\\Björk\\Homogenic\\01 - Hunter.flac",
                "file:///Users/me/Music/a%20b.flac",
            ],
        )
        self.assertEqual((got[0]["length"], got[0]["artist"], got[0]["title"]), (215.0, "Radiohead", "Airbag"))
        self.assertEqual((got[1]["artist"], got[1]["title"]), ("", ""), "no #EXTINF: nothing carried over")
        self.assertEqual((got[2]["artist"], got[2]["title"]), ("", "Just a title"))

    def test_latin1_m3u(self):
        got = playlists.parse_m3u("Björk/Homogenic/01 - Jóga.mp3\n".encode("cp1252"))
        self.assertEqual(got[0]["location"], "Björk/Homogenic/01 - Jóga.mp3")

    def test_targets(self):
        folder = Path("/Music/Playlists")
        self.assertEqual(playlists.m3u_target("../A/B/01.flac", folder), "/Music/Playlists/../A/B/01.flac")
        self.assertEqual(playlists.m3u_target("C:\\Music\\A\\01.flac", folder), "C:/Music/A/01.flac")
        self.assertEqual(playlists.m3u_target("file:///C:/Music/A%20B/01.flac", folder), "C:/Music/A B/01.flac")
        self.assertEqual(playlists.m3u_target("file://nas/music/01.flac", folder), "//nas/music/01.flac")
        self.assertEqual(playlists.m3u_target("file:///Users/me/01.flac", folder), "/Users/me/01.flac")
        self.assertIsNone(playlists.m3u_target("https://radio.example/stream", folder))

    def test_text_and_locations(self):
        base = Path("/Music/Playlists")
        self.assertEqual(playlists.m3u_location(Path("/Music/Playlists/x/01.flac"), base), "x/01.flac")
        self.assertEqual(playlists.m3u_location(Path("/Music/A/01.flac"), base, Path("/Music")), "../A/01.flac")
        self.assertEqual(playlists.m3u_location(Path("/Music/A/01.flac"), base), str(Path("/Music/A/01.flac")))
        text = playlists.m3u_text(
            [
                {"location": "A/01.flac", "length": 214.6, "artist": "Radiohead", "title": "Airbag"},
                {"location": "A/02.flac", "length": 0, "artist": "", "title": ""},
            ]
        )
        self.assertEqual(text, "#EXTM3U\n#EXTINF:215,Radiohead - Airbag\nA/01.flac\n#EXTINF:-1,02\nA/02.flac\n")


class Match(unittest.TestCase):
    SONGS = [
        "Radiohead/OK Computer/01 - Airbag.flac",
        "Björk/Homogenic/01 - Hunter.flac",
        "Various Artists/Hits/01 - Song.flac",
        "Other/Hits/01 - Song.flac",
    ]

    def test_by_path_then_end_then_tags(self):
        root = Path("/Users/me/Music")
        entries = playlists.parse_m3u(
            (
                "#EXTM3U\n"
                "../Radiohead/OK Computer/01 - Airbag.flac\n"  # relative, from Music/Playlists
                "D:\\Music\\björk\\Homogenic\\01 - Hunter.flac\n"  # another computer's, Windows, other case
                "#EXTINF:200,Radiohead - Airbag\nsomewhere/else.mp3\n"  # by its tags
                "Hits/01 - Song.flac\n"  # two albums end so: not guessed
                "/Users/me/Music/Gone/Album/09 - Gone.flac\n"  # in the music folder, not there
                "https://radio.example/stream\n"
            ).encode()
        )
        tags = {("radiohead", "airbag"): self.SONGS[0]}
        found = lambda a, t: tags.get((a.casefold(), t.casefold()))
        tracks, missing = playlists.match_m3u(entries, root / "Playlists", root, self.SONGS, found)
        self.assertEqual(
            tracks,
            [self.SONGS[0], self.SONGS[1], self.SONGS[0], "Playlists/Hits/01 - Song.flac", "Gone/Album/09 - Gone.flac"],
        )
        self.assertEqual(missing, 3, "the ambiguous one, the gone one and the stream")


class Api(Base):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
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
        self.album("Test Artist/Test Album", [(1, "One"), (2, "Two")])
        self.root = self.root.resolve()
        self.core = App(settings=Settings(library=str(self.root)), mb_client=FakeMB([]))
        self.http = TestClient(create_app(self.core, token="t"))
        self.http.get("/?token=t")
        self.one, self.two = "Test Artist/Test Album/01 - One.flac", "Test Artist/Test Album/02 - Two.flac"

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        super().tearDown()

    def test_export_into_the_music_folder_and_back(self):
        p = self.http.post(
            "/api/playlists", json={"name": "Road trip", "tracks": [self.two, self.one, "Gone/x.flac"]}
        ).json()
        r = self.http.post(f"/api/playlists/{p['id']}/export", json={"music_folder": True}).json()
        out = self.root / "Playlists" / "Road trip.m3u8"
        self.assertEqual((Path(r["path"]), r["count"], r["left_out"]), (out, 2, 1))
        lines = out.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertRegex(lines[1], r"^#EXTINF:\d+,Test Artist - Two$")
        self.assertEqual(lines[2], "../" + self.two)
        # read back: the same songs, in order
        back = self.http.post("/api/playlists/import", json={"path": str(out)}).json()
        self.assertEqual((back["name"], back["count"], back["missing"]), ("Road trip", 2, 0))
        got = self.http.get(f"/api/playlists/{back['id']}").json()
        self.assertEqual([t["path"] for t in got["tracks"]], [self.two, self.one])
        self.assertEqual(self.http.get("/api/library").status_code, 200)

    def test_export_with_the_picker_relative_or_absolute(self):
        self.http.post("/api/liked", json={"path": self.one})
        inside = self.root / "Test Artist" / "liked.m3u8"
        self.http.post("/api/playlists/liked/export", json={"path": str(inside)})
        self.assertEqual(inside.read_text(encoding="utf-8").splitlines()[2], "Test Album/01 - One.flac")
        outside = Path(self.tmp.name) / "elsewhere" / "liked"
        r = self.http.post("/api/playlists/liked/export", json={"path": str(outside)}).json()
        self.assertTrue(r["path"].endswith("liked.m3u8"))
        self.assertEqual(Path(r["path"]).read_text(encoding="utf-8").splitlines()[2], str(self.root / self.one))
        self.assertEqual(self.http.post("/api/playlists/liked/export", json={}).status_code, 400)

    def test_import_by_tags_and_missing(self):
        m3u = Path(self.tmp.name) / "other.m3u"
        m3u.write_text(
            "#EXTM3U\n#EXTINF:1,Test Artist - Two\nE:\\Lib\\x\\y\\z.flac\n"
            "#EXTINF:1,Nobody - Nothing\nNobody/Nothing/01.flac\n",
            encoding="utf-8",
        )
        r = self.http.post("/api/playlists/import", json={"path": str(m3u)}).json()
        self.assertEqual((r["name"], r["count"], r["missing"]), ("other", 2, 1))
        got = self.http.get(f"/api/playlists/{r['id']}").json()["tracks"]
        self.assertEqual(got[0]["path"], self.two)
        self.assertTrue(got[1]["missing"], "not found: kept, shown missing")
        self.assertEqual(
            self.http.post("/api/playlists/import", json={"path": str(self.root / self.one)}).status_code, 400
        )

    def test_import_text_from_a_browser(self):
        r = self.http.post("/api/playlists/import", json={"text": f"{self.one}\n", "name": "Up"}).json()
        self.assertEqual((r["name"], r["count"], r["missing"]), ("Up", 1, 0))


if __name__ == "__main__":
    unittest.main()
