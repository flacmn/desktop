"""Read many albums in several processes: mutagen is pure Python, so threads only fight over the GIL, while processes
read a big library about four times faster.

Used for the first read of a library and the Health check's reading, when there are enough albums to be worth starting
processes for. Always the "spawn" start method (the same on macOS, Windows and Linux, and the one a frozen PyInstaller
app supports, with `multiprocessing.freeze_support` in packaging/launch.py). If the pool can't start or breaks, the
albums not read yet are read here, one after another, so the result is always the same as reading them serially.
"""

from __future__ import annotations

import multiprocessing
import os
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from collections.abc import Callable, Iterable

from .events import CancelCheck, check

MIN_ITEMS = 24  # below this, starting processes (about 0.3 s each with spawn) costs more than it saves
ENV_OFF = "FLACMN_SERIAL"  # set to 1 to always read in this process


def workers() -> int:
    """At most four, leaving a core for the app (and the web view) itself."""
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def _batch(fn, items):
    """In a worker: a few items at a time, so each round trip to the app carries more than one album."""
    return [fn(*item) for item in items]


def _serial(fn, items, done, cancel):
    for i, item in enumerate(items):
        check(cancel)
        done(i, fn(*item))


def run(
    fn: Callable,
    items: Iterable[tuple],
    *,
    done: Callable[[int, object], None],
    cancel: CancelCheck | None = None,
    max_workers: int = 0,
    min_items: int | None = None,
) -> None:
    """Call `fn(*item)` for every item and `done(i, result)` here, in this process, as each one finishes (not
    necessarily in order). `fn` must be a module-level function and its arguments and result picklable. Cancelling
    stops handing out work and drops what's queued; what a worker has started finishes in the background."""
    items = list(items)
    n = max_workers or workers()
    if len(items) < (MIN_ITEMS if min_items is None else min_items) or n < 2 or os.environ.get(ENV_OFF) == "1":
        return _serial(fn, items, done, cancel)
    left = set(range(len(items)))
    try:
        pool = ProcessPoolExecutor(n, mp_context=multiprocessing.get_context("spawn"))
    except (OSError, ValueError, NotImplementedError):
        return _serial(fn, items, done, cancel)
    try:
        # a bounded number in flight, so cancelling is quick and memory stays flat on a big library
        size = max(1, min(8, len(items) // (n * 8)))
        queue = iter([list(range(k, min(k + size, len(items)))) for k in range(0, len(items), size)])
        running = {}

        def top_up():
            for batch in queue:
                running[pool.submit(_batch, fn, [items[i] for i in batch])] = batch
                if len(running) >= n * 3:
                    break

        top_up()
        while running:
            check(cancel)
            finished, _ = wait(running, timeout=0.25, return_when=FIRST_COMPLETED)
            for fut in finished:
                batch = running.pop(fut)
                results = fut.result()  # an error in fn is raised here, as it would be serially
                for i, result in zip(batch, results):
                    left.discard(i)
                    done(i, result)
            top_up()
    except BrokenProcessPool:  # a worker died (or couldn't start): finish here
        pool.shutdown(wait=False, cancel_futures=True)
        return _serial(fn, [items[i] for i in sorted(left)], lambda j, r, rest=sorted(left): done(rest[j], r), cancel)
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
