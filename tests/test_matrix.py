import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn import library_index, matrix
from libmn.library_index import AlbumEntry, LibraryIndex
from libmn.listenbrainz import LBClient, LBError
from libmn.musicbrainz import MBError

RH, NG, THOM, BECK, GUEST = "art-rh", "art-ng", "art-thom", "art-beck", "art-guest"
PARLO, BIG = "lab-parlo", "lab-big"


def artist(mbid, name):
    return {"id": mbid, "name": name}


def credit(mbid, name):
    return [{"name": name, "artist": artist(mbid, name), "joinphrase": ""}]


def rel(kind, mbid, name, target="artist", direction="forward"):
    return {"type": kind, "target-type": target, "direction": direction, target: artist(mbid, name)}


def release(rid, rg, title, by, by_id, *, relations=(), recording_rels=(), label=None, year="1997", guest=None):
    track = {"title": "a song", "recording": {"id": f"rec-{rid}", "relations": list(recording_rels)}}
    if guest:
        track["artist-credit"] = credit(by_id, by) + credit(*guest)
    return {
        "id": rid,
        "title": title,
        "date": f"{year}-05-21",
        "artist-credit": credit(by_id, by),
        "release-group": {"id": rg, "title": title, "first-release-date": year},
        "relations": list(relations),
        "media": [{"format": "CD", "tracks": [track]}],
        "label-info": [{"label": artist(*label)}] if label else [],
    }


WRITTEN = {
    "type": "performance",
    "target-type": "work",
    "work": {"id": "w1", "relations": [rel("composer", THOM, "Thom Yorke")]},
}

RELEASES = {
    "r-a1": release(
        "r-a1",
        "rg-a1",
        "OK Computer",
        "Radiohead",
        RH,
        relations=[rel("producer", NG, "Nigel Godrich")],
        recording_rels=[rel("engineer", "art-unk", "[unknown]"), WRITTEN],
        label=(PARLO, "Parlophone"),
        guest=(GUEST, "A Guest"),
    ),
    "r-a2": release(
        "r-a2",
        "rg-a2",
        "Kid A",
        "Radiohead",
        RH,
        relations=[rel("producer", NG, "Nigel Godrich")],
        label=(PARLO, "Parlophone"),
        year="2000",
    ),
    "r-a3": release(
        "r-a3",
        "rg-a3",
        "Sea Change",
        "Beck",
        BECK,
        recording_rels=[rel("producer", NG, "Nigel Godrich")],
        label=(BIG, "Big Label"),
        year="2002",
    ),
    "r-a5": release("r-a5", "rg-a5", "Mutations", "Beck", BECK, label=(BIG, "Big Label"), year="1998"),
    "r-x4": release("r-x4", "rg-x4", "Ultra", "Someone", "art-some", year="2005"),
}


class FakeMB:
    def __init__(self):
        self.calls = []

    def release_credits(self, rid):
        self.calls.append(("credits", rid))
        if rid not in RELEASES:
            raise MBError("not found")
        return RELEASES[rid]

    def release(self, rid):
        self.calls.append(("release", rid))
        return RELEASES[rid]

    def group_releases(self, rg, limit=100):
        return [{"id": "r-a5", "status": "Official"}] if rg == "rg-a5" else []

    def artist_links(self, mbid):
        self.calls.append(("artist", mbid))
        if mbid == RH:
            return {"relations": [rel("member of band", THOM, "Thom Yorke", direction="backward")]}
        if mbid == NG:
            return {
                "relations": [
                    {"type": "producer", "target-type": "release", "release": {"id": "r-a1", "title": "OK Computer"}},
                    {"type": "producer", "target-type": "release", "release": {"id": "r-x4", "title": "Ultra"}},
                    {"type": "producer", "target-type": "release", "release": {"id": "r-x4b", "title": "ultra"}},
                    rel("member of band", "art-ultraista", "Ultraista"),
                ]
            }
        return {"relations": []}

    def label_releases(self, mbid, limit=100):
        if mbid == BIG:
            return {"release-count": 5000, "releases": []}
        return {
            "release-count": 50,
            "releases": [
                {"id": "p1", "title": "OK Computer", "release-group": {"id": "rg-a1", "title": "OK Computer"}},
                {
                    "id": "p2",
                    "title": "In Rainbows",
                    "release-group": {"id": "rg-x1", "title": "In Rainbows"},
                    "artist-credit": credit(RH, "Radiohead"),
                },
                {
                    "id": "p3",
                    "title": "Parachutes",
                    "release-group": {"id": "rg-x6", "title": "Parachutes", "first-release-date": "2000"},
                    "artist-credit": credit("art-cp", "Coldplay"),
                },
            ],
        }


class FakeLB:
    def top_release_groups(self, mbid):
        if mbid == RH:
            owned = [
                {
                    "rg": "rg-a1",
                    "title": "OK Computer",
                    "artist": "Radiohead",
                    "artist_ids": [RH],
                    "listens": 9,
                    "users": 90000,
                }
            ]
            return (
                owned
                + [
                    {
                        "rg": f"rg-rh{i}",
                        "title": f"Album {i}",
                        "artist": "Radiohead",
                        "artist_ids": [RH],
                        "listens": 1,
                        "users": 100 + i,
                    }
                    for i in range(12)
                ]
                + [
                    {
                        "rg": "rg-x1",
                        "title": "In Rainbows",
                        "artist": "Radiohead",
                        "artist_ids": [RH],
                        "listens": 1,
                        "users": 5000,
                    }
                ]
            )
        if mbid == BECK:
            return [
                {"rg": "rg-x3", "title": "Odelay", "artist": "Beck", "artist_ids": [BECK], "listens": 1, "users": 2000}
            ]
        return []

    def release_group_popularity(self, ids):
        table = {"rg-a1": (1, 40000), "rg-a2": (1, 30000), "rg-x6": (1, 8000), "rg-x1": (1, 5000)}
        return {i: table[i] for i in ids if i in table}

    def release_popularity(self, ids):
        table = {"r-a1": (1, 9999), "r-x4": (1, 100), "r-x4b": (1, 50)}
        return {i: table[i] for i in ids if i in table}


def library():
    def entry(folder, rid="", rg=""):
        return AlbumEntry(folder=folder, artist="x", album=folder, mb_release_id=rid, mb_releasegroup_id=rg)

    return LibraryIndex(
        root="/music",
        albums=[
            entry("ok", "r-a1"),
            entry("kida", "r-a2"),
            entry("sea", "r-a3"),
            entry("untagged"),
            entry("mutations", rg="rg-a5"),
        ],
    )


def rows(data, table):
    cols = data[table]
    return [dict(zip(cols, values)) for values in zip(*cols.values())]


class ReleaseCredits(unittest.TestCase):
    def test_everyone_credited_once_per_role_and_placeholders_left_out(self):
        got = {(m, role) for m, _name, _kind, role in matrix.release_credits(RELEASES["r-a1"])}
        self.assertEqual(
            got, {(RH, "artist"), (NG, "producer"), (THOM, "writer"), (GUEST, "musician"), (PARLO, "label")}
        )

    def test_various_artists_is_not_a_person(self):
        va = release("r", "rg", "Comp", "Various Artists", "89ad4ac3-39f7-470e-963a-56509c546377")
        self.assertEqual(matrix.release_credits(va), [])

    def test_artwork_credits_are_not_taste(self):
        r = release(
            "r",
            "rg",
            "T",
            "A",
            "a1",
            relations=[rel("design/illustration", "d1", "Designer"), rel("photography", "p1", "Photographer")],
        )
        self.assertEqual([c[3] for c in matrix.release_credits(r)], ["artist"])


class Popularity(unittest.TestCase):
    def test_scale(self):
        self.assertEqual(matrix.popularity(0), 0)
        self.assertEqual(matrix.popularity(1), 16)
        self.assertEqual(matrix.popularity(63000), 255)
        self.assertEqual(matrix.popularity(10**9), 255)
        self.assertLess(matrix.popularity(100), matrix.popularity(1000))


class Build(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mb = FakeMB()
        cls.data = matrix.build(library(), cls.mb, FakeLB())
        cls.albums = rows(cls.data, "albums")
        cls.people = rows(cls.data, "people")
        cls.by_rg = {a["rg"]: i for i, a in enumerate(cls.albums)}
        cls.person = {p["mbid"]: i for i, p in enumerate(cls.people)}
        cls.credits = rows(cls.data, "credits")

    def credited(self, rg):
        """{(person mbid, role)} on an album."""
        a = self.by_rg[rg]
        return {
            (self.people[c["person"]]["mbid"], self.data["roles"][c["role"]]) for c in self.credits if c["album"] == a
        }

    def test_your_albums_and_the_untagged_count(self):
        st = self.data["stats"]
        self.assertEqual((st["owned"], st["unlinked"], st["failed"]), (4, 1, 0))
        owned = {a["rg"] for a in self.albums if a["own"]}
        self.assertEqual(owned, {"rg-a1", "rg-a2", "rg-a3", "rg-a5"})
        ok = self.albums[self.by_rg["rg-a1"]]
        self.assertEqual(
            (ok["title"], ok["artist"], ok["year"], ok["release"]), ("OK Computer", "Radiohead", 1997, "r-a1")
        )

    def test_an_album_tagged_with_only_its_group_is_found_through_a_release(self):
        self.assertIn((BIG, "label"), self.credited("rg-a5"))

    def test_your_albums_get_their_listener_counts(self):
        self.assertEqual(self.albums[self.by_rg["rg-a1"]]["pop"], matrix.popularity(40000))
        self.assertEqual(self.albums[self.by_rg["rg-a3"]]["pop"], 0)

    def test_an_artist_on_two_of_yours_brings_in_their_most_played_others_capped(self):
        rh = {a["rg"] for a in self.albums if not a["own"] and (RH, "artist") in self.credited(a["rg"])}
        self.assertLessEqual(len(rh), matrix.PER_PERSON)
        self.assertIn("rg-x1", rh)  # the most played comes first
        self.assertNotIn("rg-rh0", rh)  # the least played are cut
        self.assertIn("rg-x3", self.by_rg)  # Beck is on two of yours as well

    def test_one_album_brought_in_twice_is_one_node(self):
        self.assertEqual(sum(1 for a in self.albums if a["rg"] == "rg-x1"), 1)
        self.assertEqual(self.credited("rg-x1"), {(RH, "artist"), (PARLO, "label")})

    def test_a_small_label_brings_in_its_most_played_albums_with_their_artists(self):
        self.assertEqual(self.credited("rg-x6"), {(PARLO, "label"), ("art-cp", "artist")})
        self.assertEqual(self.albums[self.by_rg["rg-x6"]]["year"], 2000)
        self.assertEqual(self.people[self.person[PARLO]]["n"], 50)

    def test_a_big_label_brings_in_nothing(self):
        self.assertEqual(self.data["stats"]["skipped_labels"], 1)
        self.assertEqual(self.people[self.person[BIG]]["kind"], matrix.KINDS.index("label"))

    def test_a_producer_brings_in_another_album_ranked_over_its_editions(self):
        self.assertEqual(self.credited("rg-x4"), {(NG, "producer"), ("art-some", "artist")})
        self.assertEqual(self.albums[self.by_rg["rg-x4"]]["pop"], matrix.popularity(150))
        self.assertEqual(self.people[self.person[NG]]["n"], 2)  # OK Computer and Ultra, editions counted once
        self.assertEqual(sum(1 for c in self.mb.calls if c == ("release", "r-x4b")), 0)

    def test_links_only_between_people_in_the_file(self):
        links = {
            (self.people[f]["mbid"], self.people[t]["mbid"], self.data["link_kinds"][k])
            for f, t, k in zip(*self.data["links"].values())
        }
        self.assertEqual(links, {(THOM, RH, "member")})

    def test_columns_line_up_and_credits_are_sorted_by_album(self):
        for table in ("albums", "people", "credits", "links"):
            self.assertEqual(len({len(v) for v in self.data[table].values()}), 1, table)
        self.assertEqual(self.data["credits"]["album"], sorted(self.data["credits"]["album"]))
        self.assertTrue(all(0 <= c["person"] < len(self.people) for c in self.credits))
        self.assertNotIn("art-unk", self.person)

    def test_written_gzipped_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = matrix.write(self.data, Path(tmp) / "m.json.gz")
            first = path.read_bytes()
            self.assertEqual(matrix.read(path), self.data)
            matrix.write(self.data, path)
            self.assertEqual(path.read_bytes(), first)  # same matrix, same bytes (so an ETag holds)


class Suggest(unittest.TestCase):
    """With the credit embeddings, each of your albums brings in its nearest albums in the whole catalogue that aren't
    on the map yet and aren't by its own artists (matrix._suggest)."""

    GROUPS = {
        "rg-s1": {
            "title": "Elsewhere",
            "first-release-date": "2003",
            "artist-credit": credit("art-else", "Elsewhere Band"),
            "releases": [{"id": "r-s1b", "status": "Bootleg"}, {"id": "r-s1", "status": "Official"}],
        },
        "rg-s2": {"title": "Amnesiac", "artist-credit": credit(RH, "Radiohead"), "releases": [{"id": "r-s2"}]},
        "rg-s3": {"title": "Far", "artist-credit": credit("art-far", "Far Away"), "releases": [{"id": "r-s3"}]},
    }

    def setUp(self):
        import numpy as np
        from libmn import credits

        RELEASES["r-s1"] = release(
            "r-s1",
            "rg-s1",
            "Elsewhere",
            "Elsewhere Band",
            "art-else",
            relations=[rel("producer", NG, "Nigel Godrich")],
            year="2003",
        )
        self.addCleanup(RELEASES.pop, "r-s1")
        groups = self.GROUPS

        class MB(FakeMB):
            def release_group(self, rg):
                self.calls.append(("group", rg))
                if rg not in groups:
                    raise MBError("not found")
                return groups[rg]

        self.mb = MB()
        # OK Computer's nearest: Kid A (on the map already), Amnesiac (its own artist), Elsewhere, then Far (too far)
        rgs = ["rg-a1", "rg-a2", "rg-s2", "rg-s1", "rg-s3", "rg-a3"]
        vec = np.array(
            [[1, 0, 0], [0.99, 0.1, 0], [0.98, 0.2, 0], [0.9, 0.3, 0], [0.2, 0, 1], [0, 1, 0]], dtype=np.float32
        )
        self.emb = credits.Embeddings(rgs, vec)

    def test_the_nearest_new_album_by_someone_else_comes_in_with_its_credits(self):
        data = matrix.build(library(), self.mb, FakeLB(), emb=self.emb, suggest=1)
        albums = rows(data, "albums")
        rgs = [a["rg"] for a in albums]
        self.assertIn("rg-s1", rgs)
        self.assertNotIn("rg-s2", rgs)  # Radiohead's own: not a connection
        self.assertNotIn("rg-s3", rgs)  # below SUGGEST_MIN
        s1 = albums[rgs.index("rg-s1")]
        self.assertEqual(
            (s1["own"], s1["title"], s1["artist"], s1["release"]), (0, "Elsewhere", "Elsewhere Band", "r-s1")
        )
        people = rows(data, "people")
        on_s1 = {people[c["person"]]["mbid"] for c in rows(data, "credits") if c["album"] == rgs.index("rg-s1")}
        self.assertIn(NG, on_s1)  # who links it: the producer it shares
        self.assertIn(("credits", "r-s1"), self.mb.calls)  # the official release, not the bootleg
        self.assertGreaterEqual(data["stats"]["suggested"], 1)

    def test_without_embeddings_nothing_is_suggested(self):
        data = matrix.build(library(), self.mb, FakeLB())
        self.assertEqual(data["stats"]["suggested"], 0)
        self.assertFalse([c for c in self.mb.calls if c[0] == "group"])


class Failures(unittest.TestCase):
    def test_a_release_musicbrainz_does_not_know_is_counted_not_fatal(self):
        index = LibraryIndex(
            root="/m", albums=[AlbumEntry(folder="gone", artist="x", album="y", mb_release_id="r-gone")]
        )
        data = matrix.build(index, FakeMB(), FakeLB())
        self.assertEqual((data["stats"]["failed"], data["stats"]["owned"]), (1, 0))

    def test_listenbrainz_down_still_builds(self):
        class DownLB(FakeLB):
            def top_release_groups(self, mbid):
                raise LBError("down")

            def release_group_popularity(self, ids):
                raise LBError("down")

            def release_popularity(self, ids):
                raise LBError("down")

        data = matrix.build(library(), FakeMB(), DownLB())
        self.assertEqual(data["stats"]["owned"], 4)
        self.assertGreater(data["stats"]["failed"], 0)


class FakeResponse:
    def __init__(self, status, data=None, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, answers):
        self.headers, self.answers, self.calls = {}, answers, []

    def get(self, url, timeout=None):
        self.calls.append(("GET", url, None))
        return self.answers(url, None)

    def post(self, url, json=None, timeout=None):
        self.calls.append(("POST", url, json))
        return self.answers(url, json)


class ListenBrainz(unittest.TestCase):
    def client(self, answers):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        session = FakeSession(answers)
        return LBClient(cache_dir=Path(self.tmp.name), session=session, min_interval=0), session

    def test_an_artists_top_albums(self):
        reply = [
            {
                "artist": {"artist_credit_name": "Radiohead", "artist_mbids": [RH]},
                "release_group": {"name": "OK Computer", "release_group_mbid": "rg-a1"},
                "total_listen_count": 1432,
                "total_user_count": 82,
            }
        ]
        lb, session = self.client(lambda url, body: FakeResponse(200, reply))
        got = lb.top_release_groups(RH)
        self.assertEqual(
            got,
            [
                {
                    "rg": "rg-a1",
                    "title": "OK Computer",
                    "artist": "Radiohead",
                    "artist_ids": [RH],
                    "listens": 1432,
                    "users": 82,
                }
            ],
        )
        self.assertTrue(session.calls[0][1].endswith(f"/popularity/top-release-groups-for-artist/{RH}"))
        lb.top_release_groups(RH)
        self.assertEqual(len(session.calls), 1)  # cached

    def test_an_artist_listenbrainz_does_not_know(self):
        lb, _ = self.client(lambda url, body: FakeResponse(404))
        self.assertEqual(lb.top_release_groups("nobody"), [])

    def test_popularity_in_batches_with_unknown_ones_left_out(self):
        def answers(url, body):
            ids = body["release_group_mbids"]
            return FakeResponse(
                200,
                [
                    {
                        "release_group_mbid": i,
                        "total_listen_count": None if i == "b" else 5,
                        "total_user_count": None if i == "b" else 2,
                    }
                    for i in ids
                ],
            )

        lb, session = self.client(answers)
        with mock.patch("libmn.listenbrainz.BATCH", 2):
            got = lb.release_group_popularity(["a", "b", "c"])
        self.assertEqual(got, {"a": (5, 2), "c": (5, 2)})
        self.assertEqual([c[2]["release_group_mbids"] for c in session.calls], [["a", "b"], ["c"]])

    def test_waits_when_rate_limited(self):
        replies = iter([FakeResponse(429, headers={"X-RateLimit-Reset-In": "0"}), FakeResponse(200, [])])
        lb, session = self.client(lambda url, body: next(replies))
        self.assertEqual(lb.release_popularity(["r1"]), {})
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0][2], {"release_mbids": ["r1"]})


class LibraryIds(unittest.TestCase):
    def test_the_index_keeps_the_ids_most_tracks_carry(self):
        tracks = [
            {"format": "FLAC", "mb_release_id": "r1", "mb_releasegroup_id": "g1", "mb_albumartist_id": "a1"},
            {"format": "FLAC", "mb_release_id": "r1", "mb_releasegroup_id": "g1", "mb_albumartist_id": "a1"},
            {"format": "FLAC", "mb_release_id": "", "mb_releasegroup_id": "", "mb_albumartist_id": ""},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Artist" / "Album"
            folder.mkdir(parents=True)
            files = []
            for i in range(3):
                (folder / f"0{i}.flac").write_bytes(b"x")
                files.append(folder / f"0{i}.flac")
            with (
                mock.patch.object(library_index, "read_track", side_effect=tracks),
                mock.patch.object(library_index, "check_tags", return_value=[]),
            ):
                entry = library_index.read_album(Path(tmp), folder, files)
        self.assertEqual((entry.mb_release_id, entry.mb_releasegroup_id, entry.mb_albumartist_id), ("r1", "g1", "a1"))


if __name__ == "__main__":
    unittest.main()


class ConnectionsApi(unittest.TestCase):
    """The desktop's Connections tab: GET /api/matrix answers the built matrix, each of your albums with its folder."""

    def test_before_and_after_a_build(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "Music"
            (lib / "Radiohead" / "OK Computer").mkdir(parents=True)
            with mock.patch.dict(
                os.environ,
                {
                    "LIBMN_DATA": str(base / "data"),
                    "LIBMN_CONFIG": str(base / "c.json"),
                    "LIBMN_CACHE": str(base / "cache"),
                },
            ):
                core = App(settings=Settings(library=str(lib)))
                http = TestClient(create_app(core, token="t"), headers={"x-libmn-token": "t"})
                first = http.get("/api/matrix").json()
                self.assertEqual((first["built"], first["library_ok"]), (False, True))
                core.library = LibraryIndex(
                    root=str(lib),
                    albums=[
                        AlbumEntry(
                            folder="Radiohead/OK Computer",
                            artist="Radiohead",
                            album="OK Computer",
                            mb_releasegroup_id="rg-a1",
                        )
                    ],
                )
                matrix.write(matrix.build(library(), FakeMB(), FakeLB()))
                got = http.get("/api/matrix").json()
                self.assertTrue(got["built"])
                folders = dict(zip(got["albums"]["rg"], got["albums"]["folder"]))
                self.assertEqual(folders["rg-a1"], "Radiohead/OK Computer")
                self.assertEqual(folders["rg-x1"], "", "an album you don't own has no folder")
