"""CDs: rip a disc into the library, burn an album or playlist, verify a burn (cd/)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from .. import (
    paths,
)
from .errors import NotFound
from .jobs import Job


class CDs:
    """Mixed into App (service.py): the CD drive; uses its settings, jobs, lock and broadcast."""

    def cd_drive(self):
        """The drive, or None. A disc image ($LIBMN_CD_IMAGE) is the drive while developing; it is kept, so an eject
        holds until the app restarts."""
        from ..cd import drive as cddrive

        with self._lock:
            image = self._drive is not None and self._drive.kind == "image"
            if not image and time.monotonic() - self._drive_looked > 3:
                self._drive_looked = time.monotonic()
                try:
                    found = cddrive.find_drive()
                    same = (
                        found is not None
                        and self._drive is not None
                        and found.kind == self._drive.kind == "mac"
                        and (found.bsd, found.mount, found.blank)
                        == (self._drive.bsd, self._drive.mount, self._drive.blank)
                    )
                    if not same:  # keep the one already read (its TOC) while the disc stays
                        self._drive = found
                except (OSError, ValueError) as exc:  # a broken $LIBMN_CD_IMAGE: say so, don't fail the app
                    print(f"flacmn library: no CD drive: {exc}", flush=True)
                    self._drive = None
            return self._drive

    def _burner(self):
        from ..cd import burn as cdburn

        drive = self.cd_drive()
        if drive is not None and drive.kind == "image":  # developing: "burn" into a disc image, then read it back
            return cdburn.FakeBurner(paths.data_dir() / "cd-burned" / time.strftime("%Y%m%d-%H%M%S"))
        cdrdao = cdburn.CdrdaoBurner(drive=drive)
        return cdrdao if cdrdao.available() or sys.platform != "darwin" else cdburn.DrutilBurner(drive=drive)

    def cd_status(self) -> dict:
        drive = self.cd_drive()
        if drive is None:
            return {"present": False}
        from ..cd.drive import DriveError

        try:
            disc = drive.has_disc()
        except (DriveError, NotImplementedError):
            disc = False
        burner = self._burner()
        kind = drive.disc_kind() if hasattr(drive, "disc_kind") else ("audio" if disc else "")
        return {
            "present": True,
            "drive": drive.info(),
            "disc": disc,
            "disc_kind": kind,
            "can_read": kind == "audio",
            "can_burn": kind == "blank" or drive.kind == "image",
            "burner": burner.info(),
            "offset": self.settings.cd_offset,
            "busy": self._cd_job,
        }

    def _toc(self):
        from ..cd.drive import NoDisc

        drive = self.cd_drive()
        if drive is None:
            raise NotFound("no CD drive is connected")
        try:
            return drive, drive.read_toc()
        except NoDisc as exc:
            raise NotFound("there is no disc in the drive") from exc

    def cd_disc(self) -> dict:
        """The disc in the drive: its tracks, lengths and flags, its disc ID, and tags to start from (CD-Text)."""
        from ..cd import rip as cdrip

        _, toc = self._toc()
        if not toc.audio_tracks:
            raise ValueError("this disc has no audio tracks")
        draft = cdrip.blank_meta(toc)
        return {
            "toc": toc.to_dict(),
            "draft": draft.to_dict(),
            "submit_url": toc.submit_url(),
            "library": self.settings.library,
        }

    def cd_lookup(self) -> dict:
        """Look the disc up on MusicBrainz by its disc ID (a job: one request)."""
        from ..cd import rip as cdrip

        _, toc = self._toc()
        return {
            "job_id": self.jobs.submit(
                "cd-lookup", f"MusicBrainz: disc {toc.disc_id()}", lambda job: cdrip.lookup(self.mb, toc)
            ).id
        }

    def cd_destination(self, meta: dict) -> dict:
        """Where a rip with these tags would go in the library."""
        from ..cd import rip as cdrip

        root = self._library()
        m = cdrip.RipMeta.from_dict(meta)
        try:
            folder = cdrip.target_folder(root, m)
        except ValueError as exc:
            return {"folder": "", "error": str(exc)}
        return {"folder": folder.relative_to(root).as_posix(), "exists": folder.exists()}

    def _cd_busy(self) -> None:
        if self._cd_job:
            raise ValueError("the drive is busy: wait for the rip or burn to finish")

    def cd_rip(self, meta: dict, release: dict | None = None, offset: int | None = None) -> dict:
        """Rip the disc into the library with these tags (a job). Progress per track, then the verdict and log."""
        from ..cd import rip as cdrip

        root = self._library()
        drive, toc = self._toc()
        m = cdrip.RipMeta.from_dict(meta)
        if not m.albumartist.strip() or not m.album.strip():
            raise ValueError("type the artist and the album first")
        if offset is not None:
            if not -3000 <= int(offset) <= 3000:
                raise ValueError("a read offset is a few hundred samples at most")
            self.settings.cd_offset = int(offset)
            self.settings.save()
        with self._lock:
            self._cd_busy()

            def run(job: Job):
                emit = self.jobs.progress(job)

                def progress(e: dict) -> None:
                    emit(e)
                    if e.get("step") == "track":  # never dropped by the progress throttle
                        self.broadcast({"type": "cd", "event": "track", "job_id": job.id, "track": e["result"]})

                try:
                    result = cdrip.rip(
                        drive,
                        root,
                        m,
                        offset=self.settings.cd_offset,
                        release=release or {},
                        progress=progress,
                        cancel=job.cancelled,
                    )
                    out = result.to_dict()
                    out["folder"] = Path(result.folder).relative_to(root).as_posix()
                    self.library = None
                    self.broadcast({"type": "library", "changed": out["folder"]})
                    return out
                finally:
                    with self._lock:
                        self._cd_job = None
                    self.broadcast({"type": "cd", "event": "idle"})

            self._cd_job = self.jobs.submit("cd-rip", f"rip {m.albumartist} / {m.album}", run).id
            return {"job_id": self._cd_job}

    def cd_eject(self) -> dict:
        drive = self.cd_drive()
        if drive is None:
            raise NotFound("no CD drive is connected")
        self._cd_busy()
        drive.eject()
        self.broadcast({"type": "cd", "event": "ejected"})
        return {"ejected": True}

    def _burn_plan(self, body: dict):
        from ..cd import burn as cdburn

        root = self._library()
        src = body.get("source") or {}
        minutes = int(body.get("minutes") or 80)
        try:
            if src.get("album"):
                plan = cdburn.plan_album(root, src["album"], minutes)
            elif src.get("playlist"):
                try:
                    p = self.playlists.get(src["playlist"])
                except LookupError as exc:
                    raise NotFound(str(exc)) from exc
                plan = cdburn.plan_songs(root, p.tracks, p.name, "playlist", minutes)
            elif src.get("tracks"):
                plan = cdburn.plan_songs(
                    root, list(src["tracks"]), str(src.get("name") or "A selection"), "selection", minutes
                )
            else:
                raise ValueError("choose an album or a playlist to burn")
            return cdburn.apply_changes(
                plan,
                body.get("gaps") or {},
                minutes,
                body.get("cdtext"),
                body.get("title"),
                body.get("performer"),
                body.get("gap"),
            )
        except cdburn.BurnError as exc:
            raise ValueError(str(exc)) from exc

    def cd_burn_plan(self, body: dict) -> dict:
        """What would be burned: the tracks, gaps, fit, CD-Text as a player shows it, and what the writer runs."""
        from ..cd import burn as cdburn

        plan = self._burn_plan(body)
        burner = self._burner()
        out = plan.summary()
        out["burner"] = burner.info()
        out["command"] = burner.command("disc.cue" if burner.kind == "drutil" else "disc.toc")
        out["fallback"] = cdburn.drutil_command(Path("<the prepared WAVs>"))
        return out

    def cd_burn(self, body: dict) -> dict:
        """Prepare the audio, burn it, and read the disc back (a job)."""
        from ..cd import burn as cdburn

        plan = self._burn_plan(body)
        if not plan.summary()["fit"]:
            raise ValueError(f"it doesn't fit on a {plan.minutes} minute CD")
        burner = self._burner()
        if not burner.available():
            raise ValueError("no CD writer was found on this computer")
        drive = self.cd_drive()
        if drive is None and burner.kind != "image":
            raise ValueError("connect a CD drive to burn a CD")
        if drive is not None and drive.kind == "mac" and drive.disc_kind() != "blank":
            raise ValueError("put a blank CD-R in the drive first")
        with self._lock:
            self._cd_busy()

            def run(job: Job):
                emit = self.jobs.progress(job)
                try:
                    work = cdburn.burn_dir(f"{plan.kind}\0{plan.name}\0{time.time()}")
                    prepared = cdburn.prepare(plan, work, progress=emit, cancel=job.cancelled)
                    written = burner.burn(prepared, progress=emit, cancel=job.cancelled)
                    self._burned = (prepared, burner)
                    cdburn.prune_burns()
                    back = burner.readback()
                    checked = (
                        cdburn.verify(back, prepared, self.settings.cd_offset, progress=emit, cancel=job.cancelled)
                        if back is not None
                        else None
                    )
                    return {
                        "burned": written,
                        "tracks": len(prepared.tracks),
                        "verify": checked,
                        "summary": prepared.summary,
                    }
                finally:
                    with self._lock:
                        self._cd_job = None
                    self.broadcast({"type": "cd", "event": "idle"})

            self._cd_job = self.jobs.submit("cd-burn", f"burn {plan.name}", run).id
            return {"job_id": self._cd_job}

    def cd_verify(self) -> dict:
        """Read the last burned disc back again and compare it with what was burned (a job)."""
        from ..cd import burn as cdburn

        if self._burned is None:
            raise ValueError("nothing has been burned since the app started")
        prepared, burner = self._burned
        back = burner.readback()
        if back is None:
            raise NotFound("no drive to read the disc back from")
        return {
            "job_id": self.jobs.submit(
                "cd-verify",
                "check the burned CD",
                lambda job: cdburn.verify(
                    back, prepared, self.settings.cd_offset, progress=self.jobs.progress(job), cancel=job.cancelled
                ),
            ).id
        }
