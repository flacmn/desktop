"""Cover art from the Cover Art Archive, and a cover chosen on this computer."""

from __future__ import annotations

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import Response

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.post("/api/covers/find")
    def covers_find(body: dict = Body(...)):
        return core.covers_find(body["folder"])

    @r.get("/api/covers/image/{offer_id}")
    def cover_image(offer_id: str, large: bool = False):
        data, mime = core.cover_image(offer_id, large)
        return Response(data, media_type=mime, headers={"Cache-Control": "max-age=86400"})

    @r.post("/api/covers/use")
    def cover_use(body: dict = Body(...)):
        return core.cover_use(body["folder"], body["id"], bool(body.get("replace")))

    @r.post("/api/covers/upload")
    async def cover_upload(request: Request, folder: str = Query(...)):
        # an image chosen on this computer, sent as the body
        data = await request.body()
        if len(data) > 15 * 1024 * 1024:  # one limit for every picture, as a playlist's (playlists.js)
            raise ValueError("that picture is over 15 MB")
        return core.cover_upload(folder, data)

    return r
