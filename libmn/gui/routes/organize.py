"""Organize files, and its Undo."""

from __future__ import annotations

from fastapi import APIRouter, Body

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.post("/api/organize/read")
    def organize_read():
        return core.organize_pool()

    def _flag(body: dict, key: str):
        return bool(body[key]) if key in body else None

    @r.post("/api/organize/plan")
    def organize_plan(body: dict = Body(...)):
        return core.organize_plan(list(body.get("assignments") or []), _flag(body, "rename"))

    @r.post("/api/organize/apply")
    def organize_apply(body: dict = Body(...)):
        return core.organize_apply(
            list(body.get("assignments") or []), str(body.get("token") or ""), _flag(body, "rename")
        )

    @r.post("/api/organize/undo")
    def organize_undo(body: dict = Body(...)):
        return core.organize_undo(str(body.get("journal") or ""))

    @r.get("/api/organize/history")
    def organize_history():
        return core.organize_history()

    return r
