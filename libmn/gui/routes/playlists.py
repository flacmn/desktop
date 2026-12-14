"""Playlists and liked songs."""

from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse

from ..service import App
from .common import MIME


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/playlists")
    def playlists_all():
        return core.playlists_all()

    @r.get("/api/liked")
    def liked():
        return core.liked()

    @r.post("/api/liked")
    def like(body: dict = Body(...)):
        return core.like(str(body.get("path") or ""), bool(body.get("liked", True)))

    @r.get("/api/playlists/{pid}")
    def playlist(pid: str):
        return core.playlist(pid)

    @r.post("/api/playlists")
    def playlist_create(body: dict = Body(...)):
        return core.playlist_change("create", name=body.get("name", ""), tracks=body.get("tracks"))

    @r.put("/api/playlists/{pid}")
    def playlist_update(pid: str, body: dict = Body(...)):
        return core.playlist_change(
            "update", pid, name=body.get("name"), tracks=body.get("tracks"), cover=body.get("cover")
        )

    @r.post("/api/playlists/{pid}/image")
    def playlist_image_set(pid: str, body: dict = Body(...)):
        import base64

        try:
            data = base64.b64decode(str(body.get("data", "")).split(",")[-1], validate=True)
        except ValueError as exc:
            raise ValueError("the picture did not arrive whole") from exc
        return core.playlist_change("image", pid, image=data)

    @r.get("/api/playlists/{pid}/image")
    def playlist_image(pid: str):
        p = core.playlist_image(pid)
        return FileResponse(
            p,
            media_type=MIME.get(p.suffix.lower(), "image/" + p.suffix.lower().lstrip(".")),
            headers={"Cache-Control": "no-cache"},
        )

    @r.post("/api/playlists/{pid}/add")
    def playlist_add(pid: str, body: dict = Body(...)):
        return core.playlist_change("add", pid, tracks=list(body.get("tracks") or []))

    @r.post("/api/playlists/import")
    def playlist_import(body: dict = Body(...)):
        return core.playlist_import(
            path=str(body.get("path") or ""), text=str(body.get("text") or ""), name=str(body.get("name") or "")
        )

    @r.post("/api/playlists/{pid}/export")
    def playlist_export(pid: str, body: dict = Body(...)):
        return core.playlist_export(pid, dest=str(body.get("path") or ""), music_folder=bool(body.get("music_folder")))

    @r.delete("/api/playlists/{pid}")
    def playlist_delete(pid: str):
        return core.playlist_change("delete", pid)

    return r
