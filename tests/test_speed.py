"""Speed work: albums read in several processes (parallel.py), small
cached covers for lists (covers.thumbnail), and converting the next album ahead for Send to phone (phone.make_many)."""

import os
import threading
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest import mock

from libmn import covers, health, library_index, parallel, phone
from libmn.events import Cancelled
from tests.test_health import Base, jpeg


def square(x):
    return x * x


def boom(x):
    if x == 3:
        raise ValueError("three")
    return x


class Parallel(unittest.TestCase):
    def collect(self, fn, items, **kw):
        out = {}
        parallel.run(fn, [(i,) for i in items], done=lambda j, r: out.__setitem__(j, r), **kw)
        return [out[j] for j in range(len(items))]

    def test_processes_give_what_a_serial_read_gives(self):
        self.assertEqual(self.collect(square, range(30), max_workers=2, min_items=1), [i * i for i in range(30)])

    def test_few_items_are_read_here(self):
        with mock.patch.object(parallel, "ProcessPoolExecutor") as pool:
            self.assertEqual(self.collect(square, range(5)), [0, 1, 4, 9, 16])
            pool.assert_not_called()

    def test_a_pool_that_cannot_start_falls_back_to_serial(self):
        with mock.patch.object(parallel, "ProcessPoolExecutor", side_effect=OSError("no processes")):
            self.assertEqual(self.collect(square, range(30), max_workers=2, min_items=1), [i * i for i in range(30)])

    def test_a_broken_pool_finishes_serially(self):
        from concurrent.futures.process import BrokenProcessPool

        class Broken:
            def __init__(self, *a, **k):
                pass

            def submit(self, *a, **k):
                raise BrokenProcessPool("a worker died")

            def shutdown(self, *a, **k):
                pass

        with mock.patch.object(parallel, "ProcessPoolExecutor", Broken):
            self.assertEqual(self.collect(square, range(30), max_workers=2, min_items=1), [i * i for i in range(30)])

    def test_an_error_in_a_worker_is_raised_here(self):
        with self.assertRaises(ValueError):
            self.collect(boom, range(30), max_workers=2, min_items=1)

    def test_cancel_stops_it(self):
        with self.assertRaises(Cancelled):
            self.collect(square, range(30), max_workers=2, min_items=1, cancel=lambda: True)

    def test_the_switch_reads_serially(self):
        with (
            mock.patch.dict(os.environ, {parallel.ENV_OFF: "1"}),
            mock.patch.object(parallel, "ProcessPoolExecutor") as pool,
        ):
            self.collect(square, range(30), max_workers=2, min_items=1)
            pool.assert_not_called()


class ScansInProcesses(Base):
    def setUp(self):
        super().setUp()
        for i in range(6):
            self.album(f"Artist {i}/Album {i}", [(1, "One"), (2, "Two")], cover=jpeg(64))

    def both(self, scan):
        with mock.patch.object(parallel, "MIN_ITEMS", 10_000):
            serial = scan("serial")
        with mock.patch.object(parallel, "MIN_ITEMS", 1):
            pooled = scan("pooled")
        return serial, pooled

    def test_library_read_is_the_same_in_processes(self):
        def scan(name):
            idx = library_index.scan(self.root, cache=Path(self.tmp.name) / f"{name}.json")
            return [{k: v for k, v in asdict(a).items()} for a in idx.albums]

        serial, pooled = self.both(scan)
        self.assertEqual(len(serial), 6)
        self.assertEqual(serial, pooled)

    def test_health_check_is_the_same_in_processes(self):
        def scan(name):
            r = health.scan(self.root, cache=Path(self.tmp.name) / f"h-{name}.json")
            return [a.to_dict(tracks=True) for a in r.albums]

        serial, pooled = self.both(scan)
        self.assertEqual(len(serial), 6)
        self.assertEqual(serial, pooled)

    def test_progress_counts_every_album(self):
        seen = []
        with mock.patch.object(parallel, "MIN_ITEMS", 1):
            library_index.scan(self.root, cache=Path(self.tmp.name) / "p.json", progress=seen.append)
        reading = [e["index"] for e in seen if e.get("step") == "reading"]
        self.assertEqual(sorted(reading), list(range(1, 7)))


class Thumbnails(Base):
    def test_a_small_cached_jpeg(self):
        from PIL import Image

        src = Path(self.tmp.name) / "cover.jpg"
        src.write_bytes(jpeg(1200))
        with mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(self.tmp.name) / "cache")}):
            t = covers.thumbnail(src, src.read_bytes)
            self.assertEqual(Image.open(t).size, (128, 128))
            self.assertLess(t.stat().st_size, src.stat().st_size)
            calls = []
            self.assertEqual(covers.thumbnail(src, lambda: calls.append(1)), t, "made once")
            self.assertEqual(calls, [])
            os.utime(src, ns=(time.time_ns(), time.time_ns() + 10**9))
            self.assertNotEqual(covers.thumbnail(src, src.read_bytes), t, "a changed cover gets a new one")

    def test_unreadable_gives_none(self):
        src = Path(self.tmp.name) / "cover.jpg"
        src.write_bytes(b"not a picture")
        with mock.patch.dict(os.environ, {"LIBMN_CACHE": str(Path(self.tmp.name) / "cache")}):
            self.assertIsNone(covers.thumbnail(src, src.read_bytes))


class ConvertAhead(unittest.TestCase):
    def setUp(self):
        self.made, self.lock = [], threading.Lock()

    def fake_make(self, album, progress=None, cancel=None):
        time.sleep(0.05)
        if cancel and cancel():
            raise Cancelled()
        with self.lock:
            self.made.append(album)
        return album

    def test_in_order_with_the_next_converting_ahead(self):
        running, peak = [0], [0]

        def make(album, progress=None, cancel=None):
            with self.lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with self.lock:
                running[0] -= 1
            return album

        with mock.patch.object(phone, "make", make):
            out = list(phone.make_many([(i, lambda i=i: i) for i in range(5)], ahead=1))
        self.assertEqual(out, [(i, i) for i in range(5)])
        self.assertEqual(peak[0], 2, "the current album and one ahead, no more")

    def test_a_phone_error_is_handed_back_not_raised(self):
        def plan():
            raise phone.PhoneError("gone")

        with mock.patch.object(phone, "make", self.fake_make):
            out = list(phone.make_many([("a", lambda: "A"), ("b", plan), ("c", lambda: "C")]))
        self.assertEqual(out[0], ("a", "A"))
        self.assertIsInstance(out[1][1], phone.PhoneError)
        self.assertEqual(out[2], ("c", "C"))

    def test_stopping_early_drops_the_rest(self):
        with mock.patch.object(phone, "make", self.fake_make):
            gen = phone.make_many([(i, lambda i=i: i) for i in range(20)], ahead=1)
            next(gen)
            gen.close()
        self.assertLess(len(self.made), 5, "only the albums already started finish")

    def test_cancel(self):
        flag = [False]
        with mock.patch.object(phone, "make", self.fake_make):
            gen = phone.make_many([(i, lambda i=i: i) for i in range(20)], cancel=lambda: flag[0])
            next(gen)
            flag[0] = True
            with self.assertRaises(Cancelled):
                list(gen)
        self.assertLess(len(self.made), 5)


if __name__ == "__main__":
    unittest.main()
