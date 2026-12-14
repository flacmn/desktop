"""Clean up (names, tags, loudness, CD rips) and the Inbox."""

from __future__ import annotations

from fastapi import APIRouter, Body, Request
from fastapi.responses import FileResponse

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.post("/api/cleanup/rename/look")
    def rename_look():
        return core.rename_look()

    @r.post("/api/cleanup/rename/apply")
    def rename_apply(body: dict = Body(...)):
        return core.rename_apply(str(body.get("token") or ""), [str(f) for f in body.get("folders") or []])

    @r.post("/api/cleanup/tidy/look")
    def tidy_look():
        return core.tidy_look()

    @r.post("/api/cleanup/tidy/apply")
    def tidy_apply(body: dict = Body(...)):
        return core.tidy_apply([str(r) for r in body.get("rules") or []])

    @r.get("/api/cleanup/tidy/history")
    def tidy_history():
        return core.tidy_history()

    @r.post("/api/cleanup/tidy/undo")
    def tidy_undo(body: dict = Body(...)):
        return core.tidy_undo(str(body.get("journal") or ""))

    @r.post("/api/cleanup/loudness")
    def loudness_run(body: dict = Body(default={})):
        folders = (body or {}).get("folders")
        return core.loudness_run(
            bool((body or {}).get("again")), [str(f) for f in folders] if isinstance(folders, list) else None
        )

    @r.post("/api/cleanup/cdcheck")
    def cdcheck_run():
        return core.cdcheck_run()

    @r.get("/api/inbox")
    def inbox_list():
        return core.inbox_list()

    @r.post("/api/inbox/import")
    def inbox_import(body: dict = Body(...)):
        return {"job_id": core.inbox_import(list(body.get("albums") or []))}

    @r.post("/api/inbox/file-all")
    def inbox_file_all():
        return core.inbox_file_all()

    @r.get("/api/inbox/{item_id}")
    def inbox_item(item_id: str):
        return core.inbox_item(item_id)

    @r.get("/api/inbox/{item_id}/cover")
    def inbox_cover(item_id: str):
        return FileResponse(core.inbox_cover(item_id), headers={"Cache-Control": "no-store"})

    @r.post("/api/inbox/{item_id}/cover")
    async def inbox_cover_upload(item_id: str, request: Request):
        data = await request.body()  # the image itself, as Upload cover sends it (/api/covers/upload)
        if len(data) > 15 * 1024 * 1024:
            raise ValueError("that picture is over 15 MB")
        return core.inbox_cover_upload(item_id, data)

    @r.post("/api/inbox/{item_id}/use")
    def inbox_use(item_id: str, body: dict = Body(...)):
        return core.inbox_use(item_id, str(body.get("release_id") or ""))

    @r.post("/api/inbox/{item_id}/file")
    def inbox_file(item_id: str, body: dict = Body(default={})):
        return core.inbox_file(item_id, bool((body or {}).get("as_it_is")), bool((body or {}).get("replace")))

    @r.post("/api/inbox/{item_id}/again")
    def inbox_again(item_id: str):
        return core.inbox_again(item_id)

    @r.post("/api/inbox/{item_id}/remove")
    def inbox_remove(item_id: str):
        return core.inbox_remove(item_id)

    return r
