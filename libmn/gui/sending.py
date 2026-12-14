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


def copy_album(afc, album, cancel, emit, colour: str = "") -> None:
    """One album into From flacmn on the phone, as receive.dart writes it: each file under a hidden ".name.part" and
    renamed when whole (a file there already at its size and hash is kept), then its hashes and labels beside it."""
    import json
    import posixpath

    from .. import iphone

    base = f"{iphone.RECEIVE}/{album.dir}"
    afc.makedirs(base)
    kept = afc.read_json(f"{base}/.flacmn-sha256.json")
    sent = 0
    for f in album.files:
        dest = f"{base}/{f.path}"
        if afc.size(dest) == f.size and kept.get(f.path) in (None, f.sha256 or None):
            sent += f.size
            continue
        folder, name = posixpath.split(dest)
        afc.makedirs(folder)
        part = f"{folder}/.{name}.part"
        try:
            afc.write(
                part,
                f.made or f.src,
                lambda n, s=sent: emit(
                    {"stage": "phone", "step": "cable", "folder": album.folder, "sent": s + n, "size": album.size}
                ),
                cancel,
            )
        except iphone.CableStopped:
            afc.remove(part)
            afc.remove(base)  # half an album isn't kept: it's sent whole next time
            raise
        afc.remove(dest)
        afc.rename(part, dest)
        sent += f.size
        if f.sha256:
            kept[f.path] = f.sha256
    afc.write(f"{base}/.flacmn-sha256.json", json.dumps(kept).encode())
    label = {k: v for k, v in album.offer().items() if k in ("source", "verdict", "origin")}
    if colour:
        label["colour"] = colour
    if label:
        afc.write(f"{base}/.flacmn.json", json.dumps(label).encode())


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
        # converted in the order they were picked, as the list on the page shows them
        formats = {f: formats[f] for f in folders if f in formats} | formats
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
                    if job.cancelled():
                        return None  # dropped for a send while it waited
                    return offer(job)
                finally:
                    link.ready()  # a failed or cancelled job doesn't hold up the phone

        def offer(job: Job):
            emit, albums, failed, done = self.jobs.progress(job), [], [], []
            wanted = {f: v["format"] for f, v in link.on_phone.albums().items()}  # as it is now, not when queued
            self._ensure_library()
            distinct = phone.distinct_names(
                [(a.folder, a.artist, a.album, a.year) for a in (self.library.albums if self.library else [])]
            )
            plays = link.pairings.plays()  # Ogg Vorbis and Opus as AAC 256 unless every phone plays them

            def plan(folder, fmt):
                # this album's turn to convert, with those already made: progress is sampled, so a quick album's own
                # "album" event can be missed
                emit({"stage": "phone", "step": "making", "folder": folder, "done": list(done)})
                return phone.plan_album(root, folder, fmt, distinct.get(folder, ""), plays=plays)

            # the albums just chosen first: the phone can start on them while the rest are checked
            order = [f for f in formats if f in wanted] + [f for f in wanted if f not in formats]
            chosen = sum(1 for f in order if f in formats)
            plans = [((f, wanted[f]), lambda f=f, x=wanted[f]: plan(f, x)) for f in order]
            # one album at a time, so the list can say which is converting and which are queued (each album's files
            # still convert several at once)
            made_one_by_one = phone.make_many(plans, ahead=0, progress=emit, cancel=job.cancelled)

            def take(i, folder, fmt, album):
                done.append(folder)
                emit(
                    {
                        "stage": "phone",
                        "step": "album",
                        "index": i,
                        "total": len(wanted),
                        "folder": folder,
                        "done": list(done),
                    }
                )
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
                    return  # else gone from the library since: left out of the offer
                try:
                    q = self.quality_album(folder, cached_only=True)
                    album.source = decide.source_note(q)
                    album.verdict = decide.phone_verdict(q)
                    album.origin = self.source_album(folder)
                except (NotFound, OSError):
                    pass
                if link.on_phone.albums().get(folder, {}).get("format") != fmt:
                    return  # taken off (or sent in another format) while this ran
                link.on_phone.made(folder, album.dir)
                albums.append(album)

            for i, ((folder, fmt), album) in enumerate(made_one_by_one, 1):
                take(i, folder, fmt, album)
                if i <= chosen and albums and albums[-1].folder == folder:
                    # a chosen album is made: offered at once, beside what's offered already, so the phone can take it
                    # while the next converts
                    link.set_offer([a for a in link.offer.values() if a.folder != folder] + [album])
                if i == chosen and chosen < len(order):
                    emit({"stage": "phone", "step": "ready"})  # the chosen ones are made; the rest are on the phone
            on = link.on_phone.albums()
            link.set_offer([a for a in albums if on.get(a.folder, {}).get("format") == a.format])
            phone.prune_cache(keep=[f.made for a in albums for f in a.files])
            return {"albums": len(albums), "bytes": sum(a.size for a in albums), "failed": failed}

        if formats:  # a send does every album on the phone itself, its own first: a re-offer waiting is dropped
            for i in [i for i in self._phone_jobs if i in self._reoffers]:
                self.jobs.cancel(i)
        job = self.jobs.submit("phone", f"get {n} album(s) ready for the phone", run)
        if not formats:
            self._reoffers.add(job.id)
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

    def phone_stop_send(self, folders: list) -> dict:
        """Stop sending these albums: their conversion stops, and those not yet whole on the phone are taken back (the
        phone is told 410 for their files and deletes what came of them at its next sync). Albums already on the phone
        stay. Returns {"kept": [folder], "stopped": [folder]}."""
        for i in list(self._phone_jobs):
            if self._phone_job_open(i):
                self.jobs.cancel(i)
        link = self.link()
        whole = {
            s["folder"]
            for s in (link._album_state(a) for a in link.offer.values())
            if s["on_phone"] or s["sent"] >= s["size"]
        }
        on = link.on_phone.albums()
        kept = [f for f in folders if f in whole]
        stopped = [f for f in folders if f not in whole and f in on]
        if stopped:
            link.stop_albums(stopped)
            link.on_phone.drop(stopped)
        return {"kept": kept, "stopped": stopped, "status": link.status()}

    # ---- over a cable: straight into flacmn's folder on a plugged-in iPhone (iphone.py) ------------------------------
    def iphone_status(self) -> dict:
        """The iPhones on a cable: each with its name, and why it can't be used ("error"), when it can't."""
        from .. import iphone

        out = []
        for d in iphone.devices():
            known = self._cables.get(d["serial"])
            if known is None or known.get("error"):  # opened once per plug-in; a refusal is asked again (Trust)
                try:
                    phone_, afc = iphone.open_folder(d)
                    afc.close()
                    known = {"serial": d["serial"], "name": phone_.name}
                except iphone.CableError as exc:
                    known = {"serial": d["serial"], "name": "iPhone", "error": str(exc)}
                except OSError as exc:
                    known = {"serial": d["serial"], "name": "iPhone", "error": f"Couldn't reach it: {exc}"}
                self._cables[d["serial"]] = known
            out.append(known)
        plugged = {d["serial"] for d in out}
        for gone in [k for k in self._cables if k not in plugged]:
            del self._cables[gone]
        return {"devices": out}

    def iphone_send(self, folders: list, fmt: str, serial: str, overrides: dict | None = None) -> dict:
        """Send albums over the cable: each converted, then copied into flacmn's
        From flacmn folder on the phone while the next converts, as the phone itself would write them. They join On my phone, so the Wi-Fi keeps
        them in step afterwards. A stop keeps the albums copied whole and takes off the one half copied."""
        from .. import iphone

        if not folders:
            raise ValueError("choose at least one album")
        device = next((d for d in iphone.devices() if d["serial"] == serial), None)
        if device is None:
            raise ValueError("the iPhone isn't plugged in")
        if fmt in decide.TIERS:
            est = self.phone_estimate(folders, overrides)
            formats = {c["folder"]: c["format"] for c in est["tiers"][fmt]["choices"]}
        else:
            formats = {f: fmt for f in folders}
        root = self._library()
        link = self.link()
        link.on_phone.add(formats)

        def run(job: Job):
            emit, made, failed = self.jobs.progress(job), [], []
            self._ensure_library()
            entries = self.library.albums if self.library else []
            distinct = phone.distinct_names([(a.folder, a.artist, a.album, a.year) for a in entries])
            plays = link.pairings.plays()

            converted = []
            link.cabling |= set(formats)

            def plan(f, x):
                emit({"stage": "phone", "step": "making", "folder": f, "done": list(converted)})
                return phone.plan_album(root, f, x, distinct.get(f, ""), plays=plays)

            plans = [((f, x), lambda f=f, x=x: plan(f, x)) for f, x in formats.items()]
            done, stopped = [], []
            try:
                _, afc = iphone.open_folder(device)
                try:
                    # each album is copied as soon as it's made, while the next one converts
                    for (folder, _), album in phone.make_many(plans, ahead=0, progress=emit, cancel=job.cancelled):
                        converted.append(folder)
                        emit({"stage": "phone", "step": "album", "folder": folder, "done": list(converted)})
                        if isinstance(album, phone.PhoneError):
                            failed.append({"folder": folder, "reason": str(album), "name": folder})
                            link.on_phone.drop([folder])
                            continue
                        self._label_album(album)
                        made.append(album)
                        if job.cancelled():
                            break
                        emit({"stage": "phone", "step": "cable", "folder": album.folder, "sent": 0, "size": album.size})
                        copy_album(afc, album, job.cancelled, emit, link.colours().get(album.folder, ""))
                        link.on_phone.made(album.folder, album.dir)
                        link.cabled[album.folder] = album.dir
                        done.append(album.folder)
                        emit({"stage": "phone", "step": "cable-done", "folder": album.folder})
                finally:
                    afc.close()
            except (iphone.CableStopped, phone.Cancelled):
                pass
            finally:
                link.cabling -= set(formats)
                stopped = [f for f in formats if f not in done and f not in {x["folder"] for x in failed}]
                if stopped:
                    link.on_phone.drop(stopped)
            phone.prune_cache(keep=[f.made for a in [*made, *link.offer.values()] for f in a.files])
            if done and link._server is not None:
                self._offer_job({})  # the Wi-Fi offer has them too, so the phone's sync knows them
            return {
                "albums": len(done),
                "bytes": sum(a.size for a in made if a.folder in done),
                "failed": failed,
                "stopped": stopped if job.cancelled() else [],
            }

        for i in [i for i in self._phone_jobs if i in self._reoffers]:
            self.jobs.cancel(i)  # it runs again after the copy, from the cache
        job = self.jobs.submit("phone", f"copy {len(formats)} album(s) to the iPhone", run)
        return {"job_id": job.id}

    def _label_album(self, album) -> None:
        """What the phone shows beside an album: its source, the quality check's verdict, where it came from."""
        try:
            q = self.quality_album(album.folder, cached_only=True)
            album.source = decide.source_note(q)
            album.verdict = decide.phone_verdict(q)
            album.origin = self.source_album(album.folder)
        except (NotFound, OSError):
            pass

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
