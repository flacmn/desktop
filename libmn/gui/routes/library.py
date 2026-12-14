"""The music folder's albums: the list, an album's page and tags, opening one on its own, its file and cover."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, Response

from ..service import App
from .common import MIME, as_json


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/library")
    def library():
        return as_json(core.library_albums())

    @r.get("/api/library/added")
    def library_added():
        return core.library_added()

    @r.post("/api/library/colour")
    def library_colour(body: dict = Body(default={})):
        return core.library_colour(str(body.get("folder") or ""), str(body.get("colour") or ""))

    @r.post("/api/library/played")
    def library_played(body: dict = Body(default={})):
        return core.library_played(str(body.get("path") or ""))

    @r.post("/api/library/added/dismiss")
    def library_added_dismiss(body: dict = Body(default={})):
        return core.library_added_dismiss(body.get("folders"))

    @r.post("/api/library/scan")
    def library_scan():
        return core.library_scan()

    @r.get("/api/library/credits")
    def library_credits(folder: str):
        return core.library_credits(folder)

    @r.get("/api/library/album")
    def library_album(folder: str):
        return core.library_album(folder)

    @r.get("/api/library/source")
    def library_source(folder: str):
        return core.source_album(folder)

    @r.get("/api/library/tags")
    def album_tags(folder: str):
        return core.album_tags(folder)

    @r.post("/api/library/tags/musicbrainz")
    def album_tags_musicbrainz(body: dict = Body(...)):
        return core.album_tags_musicbrainz(body["folder"], body.get("artist", ""), body.get("album", ""))

    @r.post("/api/library/tags/preview")
    def album_tags_preview(body: dict = Body(...)):
        return core.album_tags_preview(
            body["folder"], body["meta"], body.get("release_id", ""), bool(body.get("only_empty"))
        )

    @r.put("/api/library/tags")
    def album_tags_save(body: dict = Body(...)):
        return core.album_tags_save(
            body["folder"],
            body["meta"],
            bool(body.get("rename")),
            list(body.get("kept") or []),
            str(body.get("label") or ""),
        )

    @r.get("/api/library/tags/undo")
    def album_tags_last_undo(folder: str):
        return core.album_tags_last_undo(folder)

    @r.post("/api/library/tags/undo")
    def album_tags_undo(body: dict = Body(...)):
        return core.album_tags_undo(body["folder"], str(body.get("undo") or ""))

    @r.post("/api/library/open")
    def library_open(body: dict = Body(...)):
        return core.open_album(body["path"])

    @r.get("/api/library/file")
    def library_file(path: str):
        p = core.library_file(path)
        # revalidated each time (a 304 when unchanged), so a cover replaced under the same name shows at once
        return FileResponse(
            p, media_type=MIME.get(p.suffix.lower(), "application/octet-stream"), headers={"Cache-Control": "no-cache"}
        )

    @r.get("/api/library/cover")
    def library_cover(path: str = "", folder: str = "", thumb: bool = False, px: int = 0):
        """An album's cover: a cover file, or the picture embedded in a track when the album has no cover file. With
        `thumb`, a 128 px copy made once and cached, for lists (`px=520`: the larger one, for Albums' cards)."""
        data, mime = core.library_cover(path, folder, thumb, px)
        if isinstance(data, Path):
            return FileResponse(data, media_type=mime, headers={"Cache-Control": "no-cache"})
        return Response(data, media_type=mime, headers={"Cache-Control": "no-cache"})

    return r
