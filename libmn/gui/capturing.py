"""Add music: downloads from a folder or a zip, and recording records, tapes and digital decks (capture/)."""

from __future__ import annotations

import os
import time
from pathlib import Path

from .. import (
    tagging,
)
from .errors import NotFound
from .jobs import Job


class Capturing:
    """Mixed into App (service.py): adding and recording music; uses its settings, jobs, lock and broadcast."""

    def import_plan(self, source: str) -> str:
        """Look through a folder or zip for albums (a job: a big zip takes a while to unpack). The job's result is
        {"source", "albums": [...]} as imports.plan gives them."""
        from ..capture import imports

        root = self._library()
        self._ensure_library()

        def run(job: Job):
            try:
                return {
                    "source": source,
                    "albums": imports.plan(Path(source), root, self.library, cancel=job.cancelled),
                }
            except imports.ImportProblem as exc:
                raise ValueError(str(exc)) from exc

        return self.jobs.submit("import", "look for albums", run).id

    def import_run(self, albums: list) -> str:
        """Copy the chosen albums (as import_plan listed them) into the library, each FLAC checked for damage first."""
        from ..capture import imports

        root = self._library()

        def run(job: Job):
            emit, done = self.jobs.progress(job), []
            try:
                for i, item in enumerate(albums, 1):
                    emit(
                        {
                            "stage": "import",
                            "step": "album",
                            "index": i,
                            "total": len(albums),
                            "folder": item.get("target", ""),
                        }
                    )
                    done.append(imports.import_album(item, root, progress=emit, cancel=job.cancelled))
            finally:
                if done:
                    self.library = None
                    self.broadcast({"type": "library", "changed": done[-1]["folder"]})
            return {"albums": done}

        return self.jobs.submit("import", f"add {len(albums)} album(s) to the library", run).id

    def capture_inputs(self) -> dict:
        """The inputs to record from: $LIBMN_CAPTURE_FILE's stand-in first while developing, then every input the
        computer sees, with this Mac's own sound first. `error` says why there are no devices (sounddevice or
        PortAudio missing)."""
        from ..capture import inputs

        out, error = [], ""
        if (stand_in := inputs.FileInput.from_env()) is not None:
            out.append(stand_in.info.to_dict())
        out += [i.to_dict() for i in inputs.SystemInput.list()]
        try:
            out += [i.to_dict() for i in inputs.DeviceInput.list()]
        except inputs.InputError as exc:
            error = str(exc)
        return {"inputs": out, "error": error, "busy": self._capture_job}

    def _capture_input(self, info: dict):
        from ..capture import inputs

        if str(info.get("id", "")).startswith("file:"):
            stand_in = inputs.FileInput.from_env()
            if stand_in is None or stand_in.info.id != info["id"]:
                raise NotFound("that test input isn't set up ($LIBMN_CAPTURE_FILE)")
            return stand_in
        if info.get("id") == inputs.SystemInput.ID:
            return inputs.SystemInput(bits=int(info["bits"]))
        return inputs.DeviceInput(
            info["name"], rate=int(info["rate"]), channels=int(info["channels"]), bits=int(info["bits"])
        )

    def _find_input(self, input_id: str, rate: int | None = None, bits: int | None = None) -> dict:
        found = next((i for i in self.capture_inputs()["inputs"] if i["id"] == input_id), None)
        if found is None:
            raise NotFound(f"{input_id.split(':', 1)[-1]} isn't connected")
        if rate:
            if found["rates"] and int(rate) not in found["rates"]:
                raise ValueError(f"{found['name']} can't record at {int(rate) / 1000:g} kHz")
            found["rate"] = int(rate)
        if bits:
            if int(bits) not in (16, 24) or (found["kind"] == "file" and int(bits) != found["bits"]):
                raise ValueError("recordings are 16 or 24 bit")
            found["bits"] = int(bits)
        return found

    def capture_transfers(self) -> dict:
        from ..capture import transfer

        busy = (self._capture_live,) if self._capture_live else ()
        return {
            "transfers": [t.summary() for t in transfer.list_transfers(transfer.root(), busy)],
            "recording": self._capture_live,
            "busy": self._capture_job,
        }

    def _transfer(self, transfer_id: str):
        from ..capture import record, transfer

        folder = transfer.root() / transfer_id
        bad = "/" in transfer_id or "\\" in transfer_id or transfer_id in ("", ".", "..")
        if bad or not (folder / "transfer.json").is_file():
            raise NotFound(transfer_id)
        try:
            return transfer.Transfer.load(folder, recover_cut=transfer_id != self._capture_live)
        except record.RecordError as exc:
            raise ValueError(str(exc)) from exc

    def capture_transfer(self, transfer_id: str) -> dict:
        return self._transfer(transfer_id).summary()

    def capture_delete(self, transfer_id: str, trash: Path | None = None) -> dict:
        """Throw a recording away: its folder goes to the Trash (or is deleted where there is none). What was added to
        the library from it stays there."""
        import shutil

        t = self._transfer(transfer_id)
        if transfer_id == self._capture_live:
            raise ValueError("stop the recording first")
        trash = trash or (
            Path(os.environ["LIBMN_TRASH"]) if os.environ.get("LIBMN_TRASH") else Path("~/.Trash").expanduser()
        )
        if trash.is_dir() and os.access(trash, os.W_OK):
            dest = trash / f"flacmn recording {t.folder.name} ({time.strftime('%H%M%S')})"
            shutil.move(str(t.folder), str(dest))
            return {"deleted": transfer_id, "trash": str(dest)}
        shutil.rmtree(t.folder)
        return {"deleted": transfer_id, "trash": None}

    def capture_new(
        self,
        source: str,
        input_id: str,
        *,
        rate: int | None = None,
        bits: int | None = None,
        equipment: str = "",
        speed: str = "",
    ) -> dict:
        """Start a transfer: a folder for its sides, with the input and its format fixed for all of them."""
        from ..capture import transfer

        info = self._find_input(input_id, rate, bits)
        return transfer.Transfer.create(transfer.root(), source, info, equipment=equipment, speed=speed).summary()

    def _capture_busy(self) -> None:
        if self._capture_job:
            raise ValueError("a recording is already running: stop it first")

    def capture_monitor(self, input_id: str = "", rate: int | None = None, transfer_id: str = "") -> dict:
        """Show the input's levels without recording (a job, until Stop). For a transfer, what is heard goes into its
        album meter, so playing the whole album through sets the gain from its loudest point."""
        from ..capture import levels, record

        t = self._transfer(transfer_id) if transfer_id else None
        inp = self._capture_input(t.input if t else self._find_input(input_id, rate))
        with self._lock:
            self._capture_busy()
            self._capture_stop.clear()

            def run(job: Job):
                emit = self.jobs.progress(job)

                def progress(e: dict) -> None:
                    e = {**e, "suggest_db": levels.suggest_gain(max(e["loudest"]["true_peak_db"]))}
                    if t is not None:
                        before = dict(t.levels)
                        e["album"] = t.add_levels(e["loudest"], e["seconds"])  # a preview, put back: saved at the end
                        t.levels = before
                    emit(e)

                try:
                    totals = record.monitor(
                        inp, stop=lambda: self._capture_stop.is_set() or job.cancelled(), progress=progress
                    )
                    if t is not None:
                        totals["album"] = t.add_levels(totals, totals.get("seconds", 0))
                        t.save()
                    return totals
                finally:
                    with self._lock:
                        self._capture_job = None

            self._capture_job = self.jobs.submit("capture-monitor", f"levels: {inp.info.name}", run).id
            return {"job_id": self._capture_job}

    def capture_loopback(self, input_id: str, path: str, at: float, seconds: float | None = None) -> dict:
        """Check the sound path (a job): record what plays for a few seconds while `path` plays in flacmn (it was at
        `at` seconds), and compare it with the file sample by sample (capture/loopback.py). `path` is the song's path
        in the library, as the player has it."""
        from ..capture import loopback

        song = self.library_file(path)
        if not song.is_file():
            raise NotFound(f"{song.name} isn't there")
        inp = self._capture_input(self._find_input(input_id))
        length = max(2.0, min(float(seconds or loopback.RECORD_SECONDS), 30.0))
        with self._lock:
            self._capture_busy()
            self._capture_stop.clear()

            def run(job: Job):
                try:
                    return loopback.check(
                        inp,
                        song,
                        max(0.0, float(at)),
                        seconds=length,
                        progress=self.jobs.progress(job),
                        stop=lambda: self._capture_stop.is_set() or job.cancelled(),
                    )
                finally:
                    with self._lock:
                        self._capture_job = None

            self._capture_job = self.jobs.submit("capture-loopback", f"sound check: {song.name}", run).id
            return {"job_id": self._capture_job}

    def capture_reset_levels(self, transfer_id: str) -> dict:
        """Start the album meter again (the gain was changed)."""
        t = self._transfer(transfer_id)
        t.reset_levels()
        t.save()
        return t.summary()

    def capture_record(self, transfer_id: str, side: str | None = None, silence_stop: float | None = None) -> dict:
        """Record a side of a transfer (a job): the next side, or `side` again (the earlier take is kept). It stops
        after the silence at its end, or on Stop; the side's file stays whole either way."""
        from ..capture import record

        t = self._transfer(transfer_id)
        inp = self._capture_input(t.input)
        stop_after = record.SILENCE_STOP if silence_stop is None else float(silence_stop) or None
        with self._lock:
            self._capture_busy()
            self._capture_stop.clear()
            i = t.input
            record.check_room(t.folder, int(i["rate"]), int(i["channels"]), int(i["bits"]))
            s = t.new_side(side)

            def run(job: Job):
                try:
                    try:
                        record.record_side(
                            inp,
                            s,
                            t.folder,
                            stop=lambda: self._capture_stop.is_set() or job.cancelled(),
                            silence_stop=stop_after,
                            progress=self.jobs.progress(job),
                            on_start=t.save,
                            wait_for_sound=True,
                        )
                    except Exception:
                        if not s.frames:  # it never started (no permission, unplugged, stopped before any sound)
                            t.drop_side(s)
                            t.save()
                        raise
                    t.add_levels({"peak_db": s.peak_db, "true_peak_db": s.true_peak_db}, s.seconds)
                    t.save()
                    out = {"transfer": t.summary(), "side": s.to_dict()}
                    self.broadcast({"type": "capture", "event": "side", "transfer": t.id, "side": s.to_dict()})
                    return out
                finally:
                    with self._lock:
                        self._capture_job = self._capture_live = None

            self._capture_live = t.id
            self._capture_job = self.jobs.submit("capture-record", f"record side {s.name}", run).id
            return {"job_id": self._capture_job, "side": s.name}

    def _side(self, transfer_id: str, name: str):
        t = self._transfer(transfer_id)
        side = t.side(name)
        if side is None or not side.stopped or not (t.folder / side.file).is_file():
            raise NotFound(f"side {name}")
        return t, side

    def capture_side(self, transfer_id: str, name: str) -> dict:
        """A recorded side for the split screen: its waveform (every window, up to an hour's, so it can be zoomed into),
        where its music is, and the gaps found in it."""
        from ..capture import split

        t, side = self._side(transfer_id, name)
        w = split.windows(t.folder / side.file, side)
        return {
            "name": name,
            "seconds": round(w.seconds, 3),
            "waveform": split.overview(w, buckets=72000),
            "span": split.music_span(w),
            "gaps": split.gaps(w),
        }

    def capture_side_file(self, transfer_id: str, name: str) -> Path:
        """The recorded side's own FLAC file, to play it through."""
        t, side = self._side(transfer_id, name)
        return t.folder / side.file

    def capture_side_audio(self, transfer_id: str, name: str, start: float, seconds: float) -> bytes:
        """A few seconds of a side as a WAV, to hear a split point."""
        from ..capture import split

        t, side = self._side(transfer_id, name)
        seconds = max(0.1, min(float(seconds), 30.0))
        a = max(0, int(float(start) * side.rate))
        x = split.decode(t.folder / side.file, side, a, int(seconds * side.rate))
        return split.wav_bytes(x, side.rate, side.bits)

    def capture_split(
        self,
        transfer_id: str,
        name: str,
        lengths: list | None = None,
        count: int | None = None,
        span: list | None = None,
    ) -> dict:
        """Split points for a side, between `span` (the start and end the user set; the music's otherwise): where the
        tracks' lengths put them, for a number of tracks, or at its gaps."""
        from ..capture import split

        t, side = self._side(transfer_id, name)
        w = split.windows(t.folder / side.file, side)
        within = (
            (float(span[0]), float(span[1])) if span and len(span) == 2 and float(span[1]) > float(span[0]) else None
        )
        if lengths:
            points = split.from_lengths(w, [float(x) if x else None for x in lengths], span=within)
        elif count:
            points = split.from_count(w, max(1, min(int(count), 200)), span=within)
        else:
            points = split.from_silence(w, span=within)
        return {"points": points, "span": list(within) if within else split.music_span(w)}

    def capture_releases(self, transfer_id: str, artist: str = "", album: str = "", code: str = "") -> dict:
        """Find the release on MusicBrainz (a job): by artist and album, or by barcode or catalogue number."""
        from ..capture import releases

        t = self._transfer(transfer_id)
        if not (artist.strip() or album.strip() or code.strip()):
            raise ValueError("type the artist and album, or a barcode or catalogue number")
        return {
            "job_id": self.jobs.submit(
                "capture-releases",
                f"MusicBrainz: {artist} / {album or code}",
                lambda job: releases.search(self.mb, t.source, artist, album, code),
            ).id
        }

    def capture_release(self, transfer_id: str, release_id: str) -> dict:
        """A release's tags and its tracks by side (a job: one request). A release that doesn't number its tracks by
        side has them shared out to the recorded sides by length."""
        from ..capture import releases, split

        t = self._transfer(transfer_id)

        def run(job: Job):
            out = releases.plan(self.mb.release(release_id), t.source)
            recorded = [s for s in t.sides if s.stopped and (t.folder / s.file).is_file()]
            if not out["sides"] and recorded:
                spans = [split.music_span(split.windows(t.folder / s.file, s)) for s in recorded]
                tracks = out["meta"]["tracks"]
                counts = releases.share_by_length([x.get("length") for x in tracks], [b - a for a, b in spans])
                i, out["sides"] = 0, []
                for s, n in zip(recorded, counts):
                    out["sides"].append(
                        {"name": s.name, "tracks": [x["source"] for x in tracks[i : i + n]], "shared": True}
                    )
                    i += n
            return out

        return {"job_id": self.jobs.submit("capture-release", f"MusicBrainz: release {release_id}", run).id}

    def capture_save_plan(self, transfer_id: str, plan: dict) -> dict:
        """Keep the tags, release and split points chosen so far, so they're there next time."""
        if transfer_id == self._capture_live:
            raise ValueError("wait for the side to finish recording")
        t = self._transfer(transfer_id)
        t.plan = dict(plan or {})
        t.save()
        return {"saved": True}

    def capture_destination(self, meta: dict) -> dict:
        """Where an album with these tags would go in the library."""
        from ..capture import filing

        root = self._library()
        m = tagging.AlbumMeta.from_dict(meta)
        if filing.is_collection(m):
            m.albumartist = filing.VARIOUS
        try:
            folder = filing.destination(root, m)
        except ValueError as exc:
            return {"folder": "", "error": str(exc)}
        out = {"folder": folder.relative_to(root).as_posix(), "exists": folder.exists()}
        if filing.is_collection(m):
            out["next"] = filing.collection_next(folder)  # the number the song will get
        return out

    def capture_collections(self) -> dict:
        """The Various Artists collections in the library, to add a recorded song to."""
        from ..capture import filing

        return {"collections": filing.collections(self._library())}

    def capture_file(
        self, transfer_id: str, meta: dict, cuts: list, media: str = "", release: dict | None = None, fades: bool = True
    ) -> dict:
        """Add the transfer to the library (a job): each track cut, tagged, with the
        transfer's log."""
        from ..capture import filing

        root = self._library()
        t = self._transfer(transfer_id)
        m = tagging.AlbumMeta.from_dict(meta)
        if not m.albumartist.strip() or not m.album.strip():
            raise ValueError("type the artist and the title first")
        if t.source not in ("digital", "minidisc"):
            m.releasetype = ""  # album or single is a Digital in choice
        with self._lock:
            if transfer_id == self._capture_live:
                raise ValueError("wait for the side to finish recording")

            def run(job: Job):
                out = filing.file_album(
                    t,
                    root,
                    m,
                    cuts,
                    media=media,
                    release=release,
                    fades=fades,
                    progress=self.jobs.progress(job),
                    cancel=job.cancelled,
                )
                self.library = None
                self.broadcast({"type": "library", "changed": out["folder"]})
                return out

            return {"job_id": self.jobs.submit("capture-file", f"add {m.albumartist} / {m.album}", run).id}

    def capture_stop(self) -> dict:
        """Stop the recording or level check: a side being recorded is closed and kept."""
        self._capture_stop.set()
        return {"stopping": self._capture_job}
