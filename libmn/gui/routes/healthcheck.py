"""Library Health Check: the report, approving, confirming a match, and the fixes for what it finds."""

from __future__ import annotations

from fastapi import APIRouter, Body

from ..service import App
from .common import as_json


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/health-check")
    def health_report():
        return as_json(core.health_report())

    @r.post("/api/health-check/scan")
    def health_scan(body: dict = Body(default={})):
        return core.health_scan(bool(body.get("musicbrainz")))

    @r.get("/api/health-check/album")
    def health_album(folder: str):
        return core.health_album(folder)

    @r.get("/api/health-check/suggestions")
    def health_suggestions():
        return core.health_suggestions()

    @r.post("/api/health-check/confirm")
    def health_confirm(body: dict = Body(...)):
        return core.health_confirm(list(body.get("items") or []))

    @r.post("/api/health-check/confirm/preview")
    def health_confirm_preview(body: dict = Body(...)):
        return core.health_confirm_preview(list(body.get("items") or []))

    @r.post("/api/health-check/confirm/undo")
    def health_confirm_undo(body: dict = Body(...)):
        return core.health_confirm_undo(list(body.get("items") or []))

    @r.post("/api/library/pressings")
    def album_pressings(body: dict = Body(...)):
        return core.album_pressings(body["folder"])

    @r.post("/api/library/pressing")
    def album_pressing_use(body: dict = Body(...)):
        return core.album_pressing_use(body["folder"], body["release_id"])

    @r.post("/api/library/tags/apply")
    def album_tags_apply(body: dict = Body(...)):
        return core.album_tags_apply(body["folder"], body["release_id"], bool(body.get("only_empty")))

    # an album accepted as it is: out of Health check's lists and count until its songs change
    @r.post("/api/health-check/approve")
    def health_approve(body: dict = Body(...)):
        # "folders" for Ignore all in a group, "folder" for one row
        if isinstance(body.get("folders"), list):
            return core.health_approve_many([str(f) for f in body["folders"] if f])
        return core.health_approve(str(body.get("folder") or ""))

    @r.post("/api/health-check/unapprove")
    def health_unapprove(body: dict = Body(...)):
        return core.health_unapprove(str(body.get("folder") or ""))

    @r.post("/api/health-check/album")
    def health_check_album(body: dict = Body(...)):
        return core.health_check_album(body["folder"])

    @r.post("/api/health-check/rename-misnamed")
    def health_rename_misnamed(body: dict = Body(...)):
        return core.health_rename_misnamed(list(body.get("folders") or []))

    @r.post("/api/health-check/rename-misnamed/undo")
    def health_rename_undo(body: dict = Body(...)):
        return core.health_rename_undo(list(body.get("renamed") or []))

    @r.post("/api/health-check/same-files/plan")
    def health_same_files_plan():
        return core.health_same_files_plan()

    @r.post("/api/health-check/same-files")
    def health_same_files(body: dict = Body(...)):
        return core.health_same_files(str(body.get("token") or ""))

    @r.post("/api/health-check/merge-plan")
    def health_merge_plan(body: dict = Body(...)):
        return core.health_merge_plan(list(body.get("folders") or []))

    @r.post("/api/health-check/merge")
    def health_merge(body: dict = Body(...)):
        return core.health_merge(list(body.get("folders") or []), body.get("token", ""))

    return r
