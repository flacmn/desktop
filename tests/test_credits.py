import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from libmn import credits


class Embeddings(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.rgs = ["a", "b", "c", "d"]
        vec = np.array([[1, 0], [0.9, 0.1], [0, 1], [-1, 0]], dtype=np.float32)
        np.savez(self.tmp / "e.npz", rg=np.array(self.rgs), vec=vec)

    def test_no_file_leaves_the_matrix_as_it_was(self):
        m = {"albums": {"rg": ["a"]}, "near": {"album": [], "to": [], "score": []}}
        with mock.patch.dict("os.environ", {"LIBMN_CREDIT_EMBEDDINGS": str(self.tmp / "none.npz")}):
            self.assertNotIn("near", credits.attach(m))

    def test_nearest_by_cosine_and_unknown_albums_left_out(self):
        emb = credits.load(self.tmp / "e.npz")
        self.assertEqual((len(emb), emb.dim), (4, 2))
        m = credits.attach({"albums": {"rg": ["a", "x", "b", "c"]}, "stats": {}}, emb)
        near = m["near"]
        first = [t for a, t in zip(near["album"], near["to"]) if a == 0]
        self.assertEqual(first[0], 2)  # a's nearest is b (index 2 in the matrix)
        self.assertNotIn(1, near["album"] + near["to"])  # "x" has no vector
        self.assertEqual(m["stats"]["embeddings"]["dim"], 2)
        self.assertTrue(all(0 <= s <= 100 for s in near["score"]))

    def test_a_bad_file_is_ignored(self):
        (self.tmp / "bad.npz").write_bytes(b"not a zip")
        self.assertIsNone(credits.load(self.tmp / "bad.npz"))


class WholeCatalogue(unittest.TestCase):
    """credits.py version 2: nearest in the whole file, the album's own artist
    left out."""

    def emb(self):
        rg = ["a", "b", "c", "d", "e"]
        vec = np.array([[1, 0], [0.95, 0.05], [0.9, 0.2], [0, 1], [-1, 0]], dtype=np.float32)
        return credits.Embeddings(rg, vec)

    def test_scan_finds_the_nearest_across_blocks_and_never_the_album_itself(self):
        with mock.patch.object(credits, "CHUNK", 2):
            found = credits.scan(["a", "d", "zz"], self.emb(), k=3)
        self.assertEqual([rg for rg, _ in found["a"]], ["b", "c", "d"])
        self.assertNotIn("d", [rg for rg, _ in found["d"]])
        self.assertNotIn("zz", found)  # no vector, no answer
        scores = [s for _, s in found["a"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_artists_of_reads_the_artist_credits(self):
        m = {
            "albums": {"rg": ["a", "b", "c"]},
            "roles": ["artist", "producer"],
            "credits": {"album": [0, 0, 1, 2], "person": [7, 8, 7, 9], "role": [0, 1, 0, 1]},
        }
        self.assertEqual(credits.artists_of(m), [{7}, {7}, set()])

    def test_nearest_leaves_out_the_albums_own_artist(self):
        emb = self.emb()
        artists = [{1}, {1}, {2}, {3}]  # a and b are the same artist
        near = credits.nearest(["a", "b", "c", "d"], emb, k=2, artists=artists)
        of_a = [t for a, t in zip(near["album"], near["to"]) if a == 0]
        self.assertEqual(of_a, [2, 3])  # c, then d; never b
        of_c = [t for a, t in zip(near["album"], near["to"]) if a == 2]
        self.assertEqual(of_c, [1, 0])  # c has no artist in common with either

    def test_attach_uses_the_matrix_artists(self):
        m = {
            "albums": {"rg": ["a", "b", "c"]},
            "roles": ["artist"],
            "credits": {"album": [0, 1, 2], "person": [5, 5, 6], "role": [0, 0, 0]},
            "stats": {},
        }
        near = credits.attach(m, self.emb())["near"]
        self.assertNotIn((0, 1), set(zip(near["album"], near["to"])))


class Pull(unittest.TestCase):
    def test_pull_links_only_your_albums_same_artist_included(self):
        rg = ["a", "b", "c", "d"]
        emb = credits.Embeddings(rg, np.array([[1, 0], [0.9, 0.1], [0.95, 0], [0, 1]], dtype=np.float32))
        m = {
            "albums": {"rg": rg, "own": [1, 1, 0, 1]},
            "roles": ["artist"],
            "credits": {"album": [0, 1], "person": [5, 5], "role": [0, 0]},
            "stats": {},
        }
        pull = credits.attach(m, emb)["pull"]
        pairs = set(zip(pull["album"], pull["to"]))
        self.assertIn((0, 1), pairs)  # same artist: still drawn together
        self.assertFalse({2} & (set(pull["album"]) | set(pull["to"])))  # not yours: no pull
