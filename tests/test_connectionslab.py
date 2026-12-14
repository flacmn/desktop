"""Connections on its own (libmn/connectionslab): the list, categories, closeness words, Deep cuts and Proximity."""

import unittest

import numpy as np

from libmn.connectionslab import engine


def matrix():
    # albums: 0 yours (A by Alpha), 1 by Beta (shares producer P and musician M), 2 by Alpha (same artist),
    # 3 a live album by Gamma (shares P), 4 by Delta (shares only the label L), 5 by Eps (shares no one, near 0;
    # its musician Q played on album 6 with M), 6 by Zeta (has M and Q)
    people = ["Alpha", "Beta", "Gamma", "Delta", "Eps", "Zeta", "P", "M", "L", "Q"]
    roles = ["artist", "producer", "musician", "engineer", "writer", "label"]
    credits = [
        (0, 0, 0),
        (0, 6, 1),
        (0, 7, 2),
        (0, 8, 5),
        (1, 1, 0),
        (1, 6, 1),
        (1, 7, 2),
        (2, 0, 0),
        (2, 6, 1),
        (3, 2, 0),
        (3, 6, 1),
        (4, 3, 0),
        (4, 8, 5),
        (5, 4, 0),
        (5, 9, 2),
        (6, 5, 0),
        (6, 7, 2),
        (6, 9, 2),
    ]
    return {
        "roles": roles,
        "kinds": ["artist", "label"],
        "link_kinds": ["member", "same person", "collaboration"],
        "albums": {
            "rg": [f"rg{i}" for i in range(7)],
            "release": [""] * 7,
            "title": ["A", "B", "C", "Live D", "E", "F", "G"],
            "artist": ["Alpha", "Beta", "Alpha", "Gamma", "Delta", "Eps", "Zeta"],
            "year": [2000] * 7,
            "own": [1, 0, 0, 0, 0, 0, 0],
            "type": ["Album", "Album", "Album", "Album+Live", "Album", "Album", "Album"],
        },
        "people": {
            "mbid": [f"p{i}" for i in range(len(people))],
            "name": people,
            "kind": [1 if n == "L" else 0 for n in people],
            "n": [0] * len(people),
        },
        "credits": {
            "album": [c[0] for c in credits],
            "person": [c[1] for c in credits],
            "role": [c[2] for c in credits],
        },
        "links": {"from": [], "to": [], "kind": []},
    }


def space(order):
    """Embeddings where album rg0 is nearest the albums in `order`, in that order, then 800 filler albums."""
    rgs = ["rg0"] + list(order) + [f"x{i}" for i in range(800)]
    vec = np.zeros((len(rgs), 2), dtype=np.float32)
    vec[0] = [1, 0]
    for i in range(1, len(rgs)):
        angle = i * (np.pi / 2) / len(rgs)
        vec[i] = [np.cos(angle), np.sin(angle)]
    return engine.Space(rgs, vec.astype(np.float16))


class ConnectionsTest(unittest.TestCase):
    def test_list_leaves_out_same_artist_and_live_most_shared_first(self):
        lab = engine.Lab(matrix())
        rows = lab.connections(0)
        self.assertEqual([r["title"] for r in rows], ["B", "G", "E"])  # not C (Alpha), not Live D; ties by weight
        self.assertEqual(rows[0]["count"], 2)
        self.assertEqual(rows[0]["reason"], "P produced both; M plays on both")
        self.assertEqual(rows[1]["reason"], "M plays on both")
        self.assertEqual(rows[2]["reason"], "Both on L")

    def test_category(self):
        lab = engine.Lab(matrix())
        self.assertEqual([r["title"] for r in lab.connections(0, "label")], ["E"])
        self.assertEqual([r["title"] for r in lab.connections(0, "producer")], ["B"])
        counts = lab.counts(0)
        self.assertEqual(
            (counts[""], counts["producer"], counts["musician"], counts["label"], counts["writer"]), (3, 1, 2, 1, 0)
        )

    def test_hide_my_albums(self):
        m = matrix()
        m["albums"]["own"][1] = 1  # B is yours too
        lab = engine.Lab(m)
        self.assertEqual([r["title"] for r in lab.connections(0, others=True)], ["G", "E"])
        self.assertEqual(lab.counts(0, others=True)[""], 2)

    def test_hidden(self):
        lab = engine.Lab(matrix(), hidden={"rg1"})
        self.assertEqual([r["title"] for r in lab.connections(0)], ["G", "E"])

    def test_words(self):
        self.assertEqual(
            [engine.word(r) for r in (1, 500, 501, 5000, 5001)], ["Close", "Close", "Far", "Far", "Farther"]
        )
        self.assertEqual(engine.phrase("X", ["artist"], ["producer"]), "X: artist here, producer there")
        self.assertEqual(
            engine.phrase("X", ["producer", "engineer"], ["engineer"], role="engineer"), "X engineered both"
        )

    def test_studio(self):
        self.assertTrue(engine.studio("Album", "OK Computer"))
        self.assertFalse(engine.studio("Album+Live", "Anything"))
        self.assertFalse(engine.studio("EP", "Anything"))
        self.assertFalse(engine.studio("", "Live at Leeds"))
        self.assertFalse(engine.studio("Album", "The Remixes"))
        # radio shows and DJ mixes; an album called "Radio" stays
        self.assertFalse(engine.studio("", "2009-11-28: BBC Radio 1 Essential Mix"))
        self.assertFalse(engine.studio("", "2008-04-11: Solid Steel Radio Show"))
        self.assertFalse(engine.studio("", "DJ-Kicks: Kruder & Dorfmeister"))
        self.assertTrue(engine.studio("Album", "Radio"))
        self.assertTrue(engine.studio("Album", "Radio Music Society"))

    def test_closeness_and_deep_cuts(self):
        sp = space(["rg1"] + [f"y{i}" for i in range(600)] + ["rg4"])
        lab = engine.Lab(matrix(), space=sp)
        rows = {r["title"]: r for r in lab.connections(0)}
        self.assertEqual(rows["B"]["rank"], 1)
        self.assertEqual(rows["B"]["closeness"], "Close")
        self.assertEqual(rows["E"]["closeness"], "Far")
        # E is far but linked only by the label: no deep cut; B is close: no deep cut
        self.assertEqual(lab.connections(0, deep=True), [])

    def test_proximity_shares_no_one_and_has_a_chain(self):
        sp = space(["rg1", "rg5", "rg6"])
        lab = engine.Lab(matrix(), space=sp)
        found = lab.proximity(0, "close")
        titles = [r["title"] for r in found["rows"]]
        self.assertNotIn("B", titles)  # shares people: a connection, not proximity
        self.assertIn("F", titles)
        f = next(r for r in found["rows"] if r["title"] == "F")
        self.assertEqual(f["chain"]["lines"], ["A → M (musician) → G → Q (musician) → F"])

    def test_proximity_one_kind_stops_at_want(self):
        sp = space(["rg1", "rg5", "rg6"])
        lab = engine.Lab(matrix(), space=sp)
        every = lab.proximity(0)
        got = lab.proximity(0, kind="rows", want=1)
        self.assertEqual([r["title"] for r in got["rows"]], [every["rows"][0]["title"]])
        self.assertEqual(got["deep"], [])
        self.assertIsNotNone(got["next"])
        on = lab.proximity(0, kind="rows", want=1, start=got["next"])
        self.assertNotIn(got["rows"][0]["title"], [r["title"] for r in on["rows"]])

    def test_proximity_without_embeddings(self):
        self.assertEqual(engine.Lab(matrix()).proximity(0)["problem"], "no-embeddings")

    def test_proximity_looks_up_albums_outside_the_matrix(self):
        class MB:
            def release_group(self, rg):
                return {
                    "title": "Far Out",
                    "primary-type": "Album",
                    "secondary-types": [],
                    "artist-credit": [{"name": "Omega", "artist": {"id": "p-omega", "name": "Omega"}}],
                    "first-release-date": "2010",
                    "releases": [{"id": "rel1", "status": "Official"}],
                }

            def release_credits(self, rid):
                return {
                    "id": rid,
                    "artist-credit": [{"artist": {"id": "p-omega", "name": "Omega"}}],
                    "relations": [{"target-type": "artist", "type": "instrument", "artist": {"id": "p9", "name": "Q"}}],
                }

        sp = space(["new1"])
        lab = engine.Lab(matrix(), space=sp, mb=MB())
        rows = lab.proximity(0, "close", tries=1)["rows"]
        self.assertEqual(rows[0]["title"], "Far Out")
        self.assertEqual(rows[0]["chain"]["text"], "A → M (musician) → G → Q (musician) → Far Out")


class AlbumCreditsTest(unittest.TestCase):
    """album-credits.sqlite in place of MusicBrainz: no lookups, and chains through albums outside the matrix."""

    def file(self, tmp):
        from libmn.connectionslab import albumcredits

        # far1 (Omega, credits R) and far2 (Sigma live) aren't in the matrix; R and P both worked on hub "Third"
        people = [("p-omega", "Omega", 0), ("p-r", "R", 0), ("p6", "P", 0), ("p-sigma", "Sigma", 0), ("p-l", "L2", 1)]
        albums = [
            ("far1", "Far Out", "Omega", 2010, "Album"),
            ("far2", "Live Out", "Sigma", 2011, "Album+Live"),
            ("third", "Third", "Nobody", 2005, "Album"),
            ("comp", "Party Hits", "Various", 2004, "Album+Compilation"),
        ]
        credits = [
            (0, 0, "artist"),
            (0, 1, "producer"),
            (0, 4, "label"),
            (1, 3, "artist"),
            (3, 1, "musician"),
            (3, 2, "producer"),
            (2, 1, "musician"),
            (2, 2, "producer"),
        ]
        return albumcredits.write(f"{tmp}/album-credits.sqlite", albums, people, credits, source="test")

    def test_proximity_reads_the_file_and_chains_through_it(self):
        import tempfile
        from libmn.connectionslab import albumcredits

        class NoMB:
            def release_group(self, rg):
                raise AssertionError("asked MusicBrainz")

        with tempfile.TemporaryDirectory() as tmp:
            ac = albumcredits.load(self.file(tmp))
            try:
                found = ac.album("far1")
                self.assertEqual((found["title"], found["main"], found["year"]), ("Far Out", {"p-omega"}, 2010))
                lab = engine.Lab(matrix(), space=space(["far1", "far2"]), mb=NoMB(), credits=ac)
                out = lab.proximity(0, "close")
                self.assertEqual([r["title"] for r in out["rows"]], ["Far Out"])  # not the live one
                self.assertEqual((out["looked_up"], out["local"]), (0, True))
                self.assertEqual(
                    out["rows"][0]["chain"]["lines"], ["A → P (producer) → Third → R (producer) → Far Out"]
                )  # one path of arrows
            finally:
                ac.close()

    def test_older_file_refused(self):
        import sqlite3
        import tempfile
        from libmn.connectionslab import albumcredits

        with tempfile.TemporaryDirectory() as tmp:
            path = self.file(tmp)
            db = sqlite3.connect(path)
            db.execute("UPDATE meta SET value = '0' WHERE key = 'version'")
            db.commit()
            db.close()
            with self.assertRaises(ValueError):
                albumcredits.load(path)


class ShopsTest(unittest.TestCase):
    def test_links_best_first_and_search_without_bandcamp(self):
        from libmn.connectionslab import shops

        class MB:
            calls = []

            def _get(self, url, params, **kw):
                self.calls.append((url, params, kw))
                group = {"relations": [{"target-type": "url", "url": {"resource": "https://www.discogs.com/master/1"}}]}
                return {
                    "releases": [
                        {
                            "release-group": group,
                            "relations": [
                                {"target-type": "url", "url": {"resource": "https://x.bandcamp.com/album/y"}}
                            ],
                        },
                        {
                            "release-group": group,
                            "relations": [{"target-type": "url", "url": {"resource": "https://www.qobuz.com/album/z"}}],
                        },
                    ]
                }

        mb = MB()
        got = shops.links(mb, "rg", "A", "B")
        self.assertEqual([l["site"] for l in got["links"]], ["Bandcamp", "Qobuz", "Discogs"])
        self.assertEqual(len(mb.calls), 1)  # one request, short and with one retry
        self.assertEqual(mb.calls[0][2], {"tries": 2, "timeout": (3, 5)})
        self.assertIsNone(got["search"])

        class Down:
            def _get(self, url, params, **kw):
                raise OSError("offline")

        got = shops.links(Down(), "rg", "Kid Cudi", "Man on the Moon")
        self.assertEqual((got["links"], got["problem"]), ([], "musicbrainz"))
        self.assertEqual(got["search"]["url"], "https://bandcamp.com/search?q=Kid+Cudi+Man+on+the+Moon&item_type=a")


if __name__ == "__main__":
    unittest.main()


class ReissueTest(unittest.TestCase):
    def test_reissues_are_not_studio_albums(self):
        from libmn.connectionslab import engine

        for t in (
            "The Fifth of Never (Gold Cup Edition)",
            "Blonde (Deluxe)",
            "Abbey Road (2019 Remaster)",
            "OK Computer OKNOTOK 1997 2017 (20th Anniversary)",
            "Pet Sounds (Expanded)",
            "Kind of Blue (Reissue)",
        ):
            self.assertFalse(engine.studio("Album", t), t)
        for t in ("Blonde", "The Life of Pablo", "Channel Orange"):
            self.assertTrue(engine.studio("Album", t), t)


class MatrixPathTest(unittest.TestCase):
    def test_the_lab_matrix_is_read_when_newer_or_after_a_start_over(self):
        import os
        import tempfile
        import time
        from pathlib import Path
        from libmn.connectionslab import routes

        with tempfile.TemporaryDirectory() as tmp:
            old = {k: os.environ.get(k) for k in ("LIBMN_DATA", "LIBMN_CONNECTIONS_MATRIX")}
            given = Path(tmp) / "given.json.gz"
            given.write_bytes(b"")
            os.environ["LIBMN_DATA"], os.environ["LIBMN_CONNECTIONS_MATRIX"] = tmp, str(given)
            try:
                self.assertEqual(routes.matrix_path(), given)
                time.sleep(0.01)
                routes.lab_matrix_path().write_bytes(b"")
                self.assertEqual(routes.matrix_path(), routes.lab_matrix_path())
                os.environ.pop("LIBMN_CONNECTIONS_MATRIX")
                (Path(tmp) / routes.STARTED_OVER).write_text("x")  # a marker an older version left
                self.assertEqual(routes.matrix_path(), routes.lab_matrix_path())
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()


class KeepCacheTest(unittest.TestCase):
    """The lab's build keeps every MusicBrainz answer for good, so a second Add albums asks only about new albums."""

    def test_old_answer_used_when_kept(self):
        import json as _json
        import os as _os
        import tempfile as _tempfile
        import time as _time
        from libmn.musicbrainz import MBClient

        class NoNet:
            headers: dict = {}

            def get(self, *a, **k):
                raise AssertionError("asked the network")

        with _tempfile.TemporaryDirectory() as d:
            mb = MBClient(cache_dir=d, session=NoNet(), keep=True)
            import hashlib

            url, params = "https://musicbrainz.org/ws/2/release/x", {"inc": "y"}
            key = hashlib.sha1(_json.dumps([url, params], sort_keys=True).encode()).hexdigest()
            from pathlib import Path

            path = Path(d) / key[:2] / f"{key}.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"id": "x"}')
            old = _time.time() - 400 * 24 * 3600
            _os.utime(path, (old, old))
            self.assertEqual(mb._get(url, params, ttl=1), {"id": "x"})
            mb.keep = False
            with self.assertRaises(AssertionError):
                mb._get(url, params, ttl=1, tries=1)


class SyncTest(unittest.TestCase):
    """Connections follows the music folder: /api/connlab/sync says what's new, gone and unmatched."""

    def test_new_gone_and_unmatched(self):
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace as NS
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from libmn import matrix
        from libmn.connectionslab import routes

        with tempfile.TemporaryDirectory() as tmp:
            old = {k: os.environ.get(k) for k in ("LIBMN_DATA", "LIBMN_CONNECTIONS_MATRIX")}
            os.environ["LIBMN_DATA"] = tmp
            os.environ.pop("LIBMN_CONNECTIONS_MATRIX", None)
            try:
                matrix.write(
                    {"albums": {"rg": ["rg-a", "rg-b", "rg-c"], "release": ["", "rel-b", ""], "own": [1, 1, 0]}},
                    routes.lab_matrix_path(),
                )
                albums = [
                    NS(mb_release_id="", mb_releasegroup_id="rg-a"),  # had
                    NS(mb_release_id="rel-new", mb_releasegroup_id=""),  # new
                    NS(mb_release_id="", mb_releasegroup_id=""),
                ]  # unmatched; rg-b gone

                class Core:
                    settings = NS(library_path=Path(tmp))
                    library = NS(albums=albums)
                    jobs = NS(get=lambda _id: None)

                    def _ensure_library(self):
                        pass

                api = FastAPI()
                routes.extend(api, core=Core())
                got = TestClient(api).get("/api/connlab/sync").json()
                self.assertEqual((got["new"], got["gone"], got["unmatched"], got["job"]), (1, 1, 1, None))
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_new_albums_are_looked_up_without_the_page_open(self):
        import os
        import tempfile
        import threading
        from pathlib import Path
        from types import SimpleNamespace as NS
        from fastapi import FastAPI
        from libmn import matrix
        from libmn.connectionslab import routes

        with tempfile.TemporaryDirectory() as tmp:
            old = {k: os.environ.get(k) for k in ("LIBMN_DATA", "LIBMN_CONNECTIONS_MATRIX")}
            os.environ["LIBMN_DATA"] = tmp
            os.environ.pop("LIBMN_CONNECTIONS_MATRIX", None)
            submitted = threading.Event()
            try:
                matrix.write({"albums": {"rg": ["rg-a"], "release": [""], "own": [1]}}, routes.lab_matrix_path())

                class Core:
                    settings = NS(library_path=Path(tmp))
                    library = NS(albums=[NS(mb_release_id="rel-new", mb_releasegroup_id="")])
                    jobs = NS(
                        get=lambda _id: None,
                        submit=lambda kind, title, run: (submitted.set(), NS(id="j1"))[1],
                    )

                    def _ensure_library(self):
                        pass

                    def _library(self):
                        return Path(tmp)

                api = FastAPI()
                routes.extend(api, core=Core())
                stop = api.state.connlab_start(first=0)
                try:
                    self.assertTrue(submitted.wait(5), "the build started by itself")
                finally:
                    stop.set()
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class ShopsKeptTest(unittest.TestCase):
    """Shop links are kept once found, and a busy MusicBrainz's answer isn't."""

    def test_links_asked_once_then_read_from_the_data_folder(self):
        import os
        import tempfile
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from libmn.connectionslab import routes

        class MB:
            calls = 0
            down = True

            def _get(self, url, params, **kw):
                MB.calls += 1
                if MB.down:
                    raise OSError("busy")
                return {
                    "releases": [
                        {
                            "release-group": {},
                            "relations": [
                                {"target-type": "url", "url": {"resource": "https://x.bandcamp.com/album/y"}}
                            ],
                        }
                    ]
                }

        class Core:
            mb = MB()

        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("LIBMN_DATA")
            os.environ["LIBMN_DATA"] = tmp
            try:

                def client():
                    api = FastAPI()
                    routes.extend(api, core=Core())
                    return TestClient(api)

                c = client()
                q = "/api/connlab/links?rg=g1&artist=A&title=B"
                self.assertEqual(c.get(q).json()["problem"], "musicbrainz")
                MB.down = False
                self.assertEqual(c.get(q).json()["links"][0]["site"], "Bandcamp")
                self.assertEqual(MB.calls, 2)
                self.assertEqual(client().get(q).json()["links"][0]["site"], "Bandcamp")  # a new start: from the file
                self.assertEqual(MB.calls, 2)
                self.assertTrue((routes.paths.data_dir() / routes.SHOPS).is_file())
            finally:
                if old is None:
                    os.environ.pop("LIBMN_DATA", None)
                else:
                    os.environ["LIBMN_DATA"] = old


class CoversTest(unittest.TestCase):
    """Covers of albums you don't own: fetched once, kept on disk, a missing one remembered."""

    def test_fetched_once_then_from_disk(self):
        import os
        import tempfile
        import time as _t
        from libmn.connectionslab import covers

        class R:
            def __init__(self, code, content=b""):
                self.status_code, self.content = code, content

        class Session:
            headers: dict = {}
            calls = []

            def get(self, url, timeout=None):
                Session.calls.append(url)
                return R(404) if "0000" in url else R(200, b"jpeg")

        rg, none = (
            "a" * 8 + "-" + "b" * 4 + "-" + "c" * 4 + "-" + "d" * 4 + "-" + "e" * 12,
            "0000" + "a" * 4 + "-" + "b" * 4 + "-" + "c" * 4 + "-" + "d" * 4 + "-" + "e" * 12,
        )
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("LIBMN_CACHE")
            os.environ["LIBMN_CACHE"] = tmp
            try:
                c = covers.Covers(session=Session())
                self.assertEqual(c.get(rg), b"jpeg")
                self.assertEqual(covers.Covers(session=Session()).get(rg), b"jpeg")
                self.assertIsNone(c.get(none))
                self.assertIsNone(c.get(none))
                self.assertEqual(len(Session.calls), 2)
                self.assertIsNone(c.get("../etc"))
                c.warm([none.replace("0000", "1111")])
                for _ in range(50):
                    if len(Session.calls) == 3:
                        break
                    _t.sleep(0.05)
                self.assertEqual(len(Session.calls), 3)
            finally:
                if old is None:
                    os.environ.pop("LIBMN_CACHE", None)
                else:
                    os.environ["LIBMN_CACHE"] = old
