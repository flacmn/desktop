"""Cover art: found in the Cover Art Archive when asked, chosen or uploaded, and an album's cover as the pages show it."""

from __future__ import annotations

from pathlib import Path

from .. import (
    covers,
    health,
    library_index,
    tagging,
)
from .. import folders as music_folders
from .. import (
    musicbrainz as mb,
)
from . import audio
from .errors import NotFound
from .jobs import Job


def image_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    if data[:2] in (b"II", b"MM"):
        return "image/tiff"
    if data[:2] == b"BM":
        return "image/bmp"
    return "image/jpeg"


class AlbumCovers:
    """Mixed into App (service.py): an album's cover; uses its settings, jobs, lock and broadcast."""

    def _album_health(self, folder: str) -> health.AlbumHealth:
        """The album as the health check sees it: from the last check, else read now (offline, just this folder)."""
        entry = self.health_index.get(folder) if self.health_index is not None else None
        entry = entry or self.album_checks.get(folder)
        return entry if entry is not None else health.check_one(self._library(), folder)

    def covers_find(self, folder: str) -> dict:
        """Look for the album's front covers (a job: a few MusicBrainz lookups at one a second). The album is read
        again now (offline, just this folder): the last Health check's names can be out of date (tags changed since,
        in another app or the Finder), and the search then looked for the album it used to be."""
        entry = health.check_one(self._library(), folder)

        def run(job: Job):
            found = covers.find(self.mb, entry, progress=self.jobs.progress(job), cancel=job.cancelled)
            for o in found["covers"]:
                self.cover_offers[o["id"]] = o
            return {"folder": folder, **found}

        return {"job_id": self.jobs.submit("covers", f"covers for {entry.artist} / {entry.album}", run).id}

    def _offer(self, offer_id: str) -> dict:
        o = self.cover_offers.get(offer_id)
        if o is None:
            raise NotFound(f"cover {offer_id} gone: search again")
        return o

    def cover_image(self, offer_id: str, large: bool = False) -> tuple:
        o = self._offer(offer_id)
        try:
            data = self.mb.image(o["large"] if large else o["thumb"])
        except mb.MBError as exc:
            raise audio.AudioError(f"the Cover Art Archive did not send the image: {exc}") from exc
        return data, image_mime(data)

    def cover_use(self, folder: str, offer_id: str, replace: bool = False) -> dict:
        """Save a found cover into the album folder; with `replace`, in place of its own (which goes to the Trash)."""
        data, _ = self.cover_image(offer_id, large=True)
        out = health.save_cover(self._library(), self._album_health(folder), data, replace=replace)
        self._health_refresh(folder)
        self.library = None
        self.broadcast({"type": "library", "changed": folder})
        return {**out, "px": health.image_px(data)}

    def cover_upload(self, folder: str, data: bytes) -> dict:
        """Save an image chosen on this computer as the album's cover, in place of its own, which goes to the Trash as with Use this cover. JPEG or PNG."""
        if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
            raise health.HealthError("choose a JPEG or PNG image")
        out = health.save_cover(self._library(), self._album_health(folder), data, replace=True)
        self._health_refresh(folder)
        self.library = None
        self.broadcast({"type": "library", "changed": folder})
        return {**out, "px": health.image_px(data)}

    @staticmethod
    def _folder_cover(root: Path, folder: str) -> str | None:
        """The album's cover as a path in the music folder: its cover file, or else the first of its tracks that has
        a picture embedded (served by library_cover). None when it has neither."""
        album = music_folders.join(root, folder)
        try:
            hit = next(
                (c for c in tagging.cover_files(album) if c.stat().st_size and not health.image_check(c)[1]), None
            )  # not an empty or broken one
        except OSError:
            return None
        if hit:
            return music_folders.key_of(root, hit)
        files = library_index.album_files(album, music_folders.locate(root, folder)[0])
        for f in files[:3]:  # tagged albums embed it in every track: a few is enough to ask
            if health.embedded_cover(f):
                return music_folders.key_of(root, f)
        return None

    def library_cover(self, rel: str = "", folder: str = "", thumb: bool = False, px: int = 0) -> tuple:
        """(image bytes or a Path, mime type) for a cover: `rel` is a cover file, or a track whose embedded picture
        is wanted; `folder` an album, whose cover file or embedded picture is found here."""
        if folder:
            root = self._root_for(folder)
            if root is None:  # an album opened on its own: paths in it are absolute
                album = self._album_dir(folder)
                found = self._folder_cover(album.parent, album.name)
                rel = str(album.parent / found) if found else ""
            else:
                rel = self._folder_cover(root, folder) or ""
            if not rel:
                raise NotFound(f"{folder} has no cover")
        path = self.library_file(rel)
        if not path.is_file():
            raise NotFound(rel)
        image = path.suffix.lower() in (".jpg", ".jpeg", ".png")
        if thumb:  # a small cached JPEG for lists (covers.thumbnail)
            small = covers.thumbnail(
                path,
                path.read_bytes if image else lambda: health.embedded_cover(path),
                px=px if px in covers.THUMB_SIZES else covers.THUMB_PX,
            )
            if small is not None:
                return small, "image/jpeg"
        if image:
            return path, "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        data = health.embedded_cover(path)
        if not data:
            raise NotFound(f"{rel} has no picture")
        return data, "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
