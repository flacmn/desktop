"""Send Music: to the phone (phone.py, phonelink.py) and to a folder (sendout.py)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import (
    decide,
    phone,
)
from .. import folders as music_folders
from . import phonestorage
from .errors import NotFound
from .jobs import Job


class Sending:
    """Mixed into App (service.py): sending music out; uses its settings, jobs, lock and broadcast."""

    def _phone_library(self) -> list:
        """The library's albums for the phone to choose from (phonelink's /phone/library): each with its size at the
        size Send Music starts on (Medium), worked out from the index alone (phone.quick_size)."""
        self._ensure_library()
        plays = self.link().pairings.plays()
        out = []
        for a in self.library.albums if self.library else []:
            if a.quality == "unreadable":
                continue  # can't be sent
            q = {"verdict": "lossy" if a.quality == "lossy" else "unchecked", "hires": a.quality == "hires"}
            fmt = decide.tier_pick(q, "medium")["format"]
            out.append(
                {
                    "folder": a.folder,
                    "title": a.album,
                    "artist": a.artist,
                    "year": a.year,
                    "quality": a.quality,
                    "mixed": a.mixed,
                    "cover": a.has_cover,
                    "size": phone.quick_size(a.formats, a.size, a.seconds, fmt, plays),
                }
            )
        return out

    def phone_want(self, folders: list) -> dict:
        """Albums chosen on the phone (POST /phone/want): onto On my phone as if picked in Send Music › Phone at the
        size it starts on (Medium: decide.tier_pick, each album by its own check), then got ready (a job). An album
        already on the phone keeps its format."""
        on = self.link().on_phone.albums()
        new = [f for f in folders if f not in on]
        formats = {}
        if new:
            est = self.phone_estimate(new)
            formats = {c["folder"]: c["format"] for c in est["tiers"]["medium"]["choices"]}
        if formats:
            self._offer_job(formats)
        return {
            "albums": [
                {"folder": f, "format": formats.get(f) or on.get(f, {}).get("format", "")}
                for f in folders
                if f in formats or f in on
            ]
        }

    def _phone_plays_changed(self) -> None:
        """A phone said it plays other formats than before (an Android phone plays Ogg and Opus): the albums on the
        phone are got ready again, so what it can play goes as it is."""
        if self.link().on_phone.albums():
            self._offer_job({})

    def phone_start(self) -> dict:
        """Be found by phones on this network, with a fresh pairing code. The albums already on the phone are offered
        again (made in the background: converted ones come from the cache), so it can pick up what changed."""
        link = self.link()
        if not link.offer and link.on_phone.albums():
            link.preparing()  # the phone's sync waits for the offer (phonelink)
            status = link.start()
            self._offer_job({})
            return status
        return link.start()

    def phone_resume(self) -> None:
        """At start-up: with albums On my phone, be found by the phone at once, so it can pick up what changed by
        itself (it only answers phones paired with a code)."""
        try:
            if self.settings.library_path and self.settings.library_path.is_dir() and self.link().on_phone.albums():
                self.phone_start()
        except Exception as exc:  # the app works without it; Send to phone can start it again
            print(f"flacmn: couldn't start the phone link: {exc}", flush=True)

    def phone_status(self) -> dict:
        return self.link().status() if self._link is not None else {"running": False}

    def phone_stop(self) -> dict:
        if self._link is not None:
            self._link.stop()
        return {"running": False}

    def phone_forget(self) -> dict:
        """Forget every paired phone: each has to pair again with a new code."""
        self.link().pairings.forget()
        return self.link().status()

    def phone_estimate(self, folders: list, overrides: dict | None = None) -> dict:
        """How big these albums are in each format, which formats this computer can make, and the three sizes (Small,
        Medium, Large: each album's format and why, decide.py). `room` is what the phone has room for (its reported free
        space, less a margin; None when not known), to mark a size that won't fit."""
        root = self._library()
        available = phone.available()
        missing = [
            f for f in folders if not music_folders.join(root, f).is_dir()
        ]  # renamed or moved since it was picked
        folders = [f for f in folders if f not in missing]
        plays = self.link().pairings.plays()  # an iPhone's unless every paired phone says it plays more
        plans, guessed, measuring = self._plans(root, folders, plays)
        sizes = {fmt: sum(p[fmt] for p in plans.values()) for fmt in phone.FORMATS}
        seen = self._link.seen if self._link is not None else None
        storage = phonestorage.storage_of((seen or {}).get("device", ""))
        qs = {f: self.quality_album(f, cached_only=True) if f not in guessed else guessed[f] for f in folders}
        notes = self._lossy_twins(qs)
        tiers = {t: self._tier(t, qs, notes, plans, available, overrides or {}) for t in decide.TIER_ORDER}
        return {
            "sizes": sizes,
            "available": available,
            "tiers": tiers,
            "room": decide.room_for(storage),
            "missing": missing,
            "measuring": measuring,  # albums whose sizes are still the index's guess, read in the background
            "free": (storage or {}).get("free") or None,
            "keep": decide.keep_free(storage),
            "unchecked": sum(1 for q in qs.values() if q["verdict"] == "unchecked")
            if self.settings.quality_check
            else 0,
            "formats": [{"id": k, "label": v["label"], "detail": v["detail"]} for k, v in phone.FORMATS.items()],
        }

    def _plans(self, root, folders: list, plays) -> tuple[dict, dict, int]:
        """folder -> {format: bytes on the phone}; folder -> a quality from the index, for the albums still being
        measured while the quality check is off; and how many albums are being measured. An album read before (same files, same phones) has its exact sizes; the rest are worked out from
        the index (phone.quick_size) and read in the background, a "measured" event saying when, since a USB drive
        answers each file slowly."""
        self._ensure_library()
        by = {a.folder: a for a in (self.library.albums if self.library else [])}
        out, todo = {}, []
        for f in folders:
            a = by.get(f)
            hit = self._send_sizes.get(f)
            if a is not None and hit and hit[0] == (a.signature, plays):
                out[f] = hit[1]
            elif a is not None:
                out[f] = {fmt: phone.quick_size(a.formats, a.size, a.seconds, fmt, plays) for fmt in phone.FORMATS}
                todo.append(f)
            else:  # not in the index yet: read now
                out[f] = {
                    fmt: x.size for fmt, x in phone.plan_formats(root, f, list(phone.FORMATS), plays=plays).items()
                }
        if todo:
            self._measure(root, todo, plays, {f: by[f].signature for f in todo})
        if self.settings.quality_check:  # its checks are per song: read them (the songs' tags are kept for the sizes)
            return out, {}, len(todo)
        guess = lambda a: decide.shown(decide.album_quality(a.quality == "lossy", a.quality == "hires", []), False)
        return out, {f: guess(by[f]) for f in todo}, len(todo)

    def _measure(self, root, folders: list, plays, signatures: dict) -> None:
        """Read these albums' files for their exact sizes, in one thread at a time (four albums at once in it)."""
        with self._measure_lock:
            new = [f for f in folders if f not in self._measuring]
            self._measuring.update(new)
        if not new:
            return

        def one(f):
            try:
                plans = phone.plan_formats(root, f, list(phone.FORMATS), plays=plays)
                self._send_sizes[f] = ((signatures[f], plays), {fmt: a.size for fmt, a in plans.items()})
            except Exception:  # noqa: BLE001 - moved or unreadable: it keeps the index's size
                pass
            finally:
                with self._measure_lock:
                    self._measuring.discard(f)

        def run():
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(one, new))
            with self._measure_lock:
                left = len(self._measuring)
            self.broadcast({"type": "phone", "event": "measured", "left": left})

        threading.Thread(target=run, daemon=True, name="send-sizes").start()

    def _lossy_twins(self, qs: dict) -> dict:
        """folder -> a note pointing a lossy-source album at the library's own lossy copy of it, when there is one."""
        self._ensure_library()
        key = lambda a: (a.artist.casefold().strip(), a.album.casefold().strip())
        entries = self.library.albums if self.library else []
        lossy_copies = {key(a): a.folder for a in entries if a.quality == "lossy"}
        by_folder = {a.folder: a for a in entries}
        out = {}
        for f, q in qs.items():
            twin = lossy_copies.get(key(by_folder[f])) if f in by_folder and q["verdict"] == "lossy_source" else None
            if twin and twin != f:
                out[f] = (
                    f". The library also has it as compressed files ({twin}): sending those avoids compressing it twice"
                )
        return out

    def _tier(self, tier: str, qs: dict, notes: dict, plans: dict, available: dict, overrides: dict) -> dict:
        # lossless is sent as FLAC, and genuine hi-res on Large at 24-bit/48 kHz
        choices = []
        for f, q in qs.items():
            pick = decide.tier_pick(q, tier)
            pick["reason"] += notes.get(f, "")
            if not available.get(pick["format"]):
                pick = {
                    "format": "original",
                    "why": "unavailable",
                    "reason": f"this computer can't make {decide.LABELS[pick['format']]} files: sent as it is",
                }
            choices.append({"folder": f, "verdict": q["verdict"], "detail": q["detail"], "sizes": plans[f], **pick})
        for c in choices:
            fmt = overrides.get(c["folder"])
            if fmt in phone.FORMATS and available.get(fmt):
                c.update(format=fmt, reason="your choice", overridden=True)
        for c in choices:
            c["label"] = phone.FORMATS[c["format"]]["label"]
            c["size"] = c["sizes"][c["format"]]
        return {
            "id": tier,
            "label": decide.TIERS[tier]["label"],
            "detail": decide.TIERS[tier]["detail"],
            "choices": choices,
            "size": sum(c["size"] for c in choices),
        }

    def phone_send(self, folders: list, fmt: str, overrides: dict | None = None) -> dict:
        """Put these albums on offer to the phone (a job): convert what the format needs first, so every size is exact.
        `fmt` is a size ("small", "medium" or "large"), each album in that size's format (or `overrides`' choice for
        it), or one format for every album."""
        if not folders:
            raise ValueError("choose at least one album")
        if fmt in decide.TIERS:
            est = self.phone_estimate(folders, overrides)
            formats = {c["folder"]: c["format"] for c in est["tiers"][fmt]["choices"]}
        elif not phone.available().get(fmt):
            raise ValueError(f"this computer can't make {phone.FORMATS.get(fmt, {}).get('label', fmt)} files")
        else:
            formats = {f: fmt for f in folders}
        return {"job_id": self._offer_job(formats)}

    def _offer_job(self, formats: dict) -> str:
        """Add these albums (folder -> format) to On my phone, then offer everything on it: a job, since converting
        takes a while the first time. Albums already made come from the cache at once. An album just chosen that can't
        be made (a damaged file) doesn't stop the rest: it's taken off On my phone again and listed in the result's
        "failed" ([{"folder", "name", "reason"}]) for the page to say."""
        root = self._library()
        link = self.link()
        link.on_phone.add(formats)
        n = len(formats) or len(link.on_phone.albums())

        def run(job: Job):
            with self._offering:
                try:
                    return offer(job)
                finally:
                    link.ready()  # a failed or cancelled job doesn't hold up the phone

        def offer(job: Job):
            emit, albums, failed = self.jobs.progress(job), [], []
            wanted = {f: v["format"] for f, v in link.on_phone.albums().items()}  # as it is now, not when queued
            self._ensure_library()
            distinct = phone.distinct_names(
                [(a.folder, a.artist, a.album, a.year) for a in (self.library.albums if self.library else [])]
            )
            plays = link.pairings.plays()  # Ogg Vorbis and Opus as AAC 256 unless every phone plays them
            plans = [
                (
                    (folder, fmt),
                    lambda folder=folder, fmt=fmt: phone.plan_album(
                        root, folder, fmt, distinct.get(folder, ""), plays=plays
                    ),
                )
                for folder, fmt in wanted.items()
            ]
            # the next album converts while this one is finished (convert ahead)
            for i, ((folder, fmt), album) in enumerate(phone.make_many(plans, progress=emit, cancel=job.cancelled), 1):
                emit({"stage": "phone", "step": "album", "index": i, "total": len(wanted), "folder": folder})
                if isinstance(album, phone.PhoneError):
                    if folder in formats:  # one just chosen: said at the end, the rest still go
                        entry = next(
                            (a for a in (self.library.albums if self.library else []) if a.folder == folder), None
                        )
                        failed.append(
                            {
                                "folder": folder,
                                "reason": str(album),
                                "name": f"{entry.artist} - {entry.album}" if entry else folder,
                            }
                        )
                        link.on_phone.drop([folder])
                    continue  # else gone from the library since: left out of the offer
                try:
                    q = self.quality_album(folder, cached_only=True)
                    album.source = decide.source_note(q)
                    album.verdict = decide.phone_verdict(q)
                    album.origin = self.source_album(folder)
                except (NotFound, OSError):
                    pass
                if link.on_phone.albums().get(folder, {}).get("format") != fmt:
                    continue  # taken off (or sent in another format) while this ran
                link.on_phone.made(folder, album.dir)
                albums.append(album)
            on = link.on_phone.albums()
            link.set_offer([a for a in albums if on.get(a.folder, {}).get("format") == a.format])
            phone.prune_cache()
            return {"albums": len(albums), "bytes": sum(a.size for a in albums), "failed": failed}

        job = self.jobs.submit("phone", f"get {n} album(s) ready for the phone", run)
        self._phone_jobs = [i for i in self._phone_jobs if self._phone_job_open(i)] + [job.id]
        link.getting = lambda: any(self._phone_job_open(i) for i in list(self._phone_jobs))
        return job.id

    def _phone_job_open(self, job_id: str) -> bool:
        """An offer job still queued or running: the phone is told "preparing" until none is (one cancelled before it
        ran too)."""
        j = self.jobs.get(job_id)
        return j is not None and j.state in ("queued", "running")

    def phone_remove(self, folders: list) -> dict:
        """Take albums off the phone: no longer offered, and the phone deletes its copies next time it connects."""
        link = self.link()
        link.on_phone.drop(folders)
        link.set_offer([a for a in link.offer.values() if a.folder not in folders])
        return link.status()

    def _copy_albums(self, folders: list) -> list:
        return [{"folder": f, "dir": self._album_dir(f), "target": self._send_target(f)} for f in folders]

    def copy_plan(self, folders: list, dest: str) -> dict:
        from .. import sendout

        if not dest:
            raise ValueError("choose a folder to copy into")
        return sendout.plan(self._copy_albums(folders), Path(dest).expanduser())

    def copy_run(self, folders: list, dest: str) -> str:
        """Copy the albums' files into dest/<Artist>/<Album>/, never over a file that's there."""
        from .. import sendout

        if not dest:
            raise ValueError("choose a folder to copy into")
        out = Path(dest).expanduser()
        lib = self.settings.library_path
        if any(out.resolve().is_relative_to(r.resolve()) for r in music_folders.roots(lib)):
            raise ValueError("choose a folder outside your music folders")
        albums = self._copy_albums(folders)

        def run(job: Job):
            return sendout.copy_albums(albums, out, progress=self.jobs.progress(job), cancel=job.cancelled)

        return self.jobs.submit("copy", f"copy {len(albums)} album(s) to {out}", run).id
