"""Routes for file integrity, album quality and Scan audio."""

from __future__ import annotations

from fastapi import APIRouter, Body

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/forensics/known")
    def forensics_known(folder: str):
        return core.forensics_known(folder)

    @r.get("/api/integrity")
    def integrity_get():
        return core.integrity()

    @r.post("/api/integrity/recheck")
    def integrity_recheck():
        return core.integrity_recheck()

    @r.post("/api/integrity/check")
    def integrity_check():
        return core.integrity_check()

    @r.post("/api/quality/albums")
    def quality_albums(body: dict = Body(...)):
        return core.quality_albums(list(body.get("folders") or []))

    # Scan audio (Tools › Scan audio; an album's page: Scan this album) and each album's report
    @r.post("/api/audio/scan")
    def audio_scan(body: dict = Body(default={})):
        return core.audio_scan(body.get("folders"), force=bool(body.get("force")))

    @r.get("/api/audio/report")
    def audio_report(folder: str):
        return core.audio_report(folder)

    @r.get("/api/audio/summary")
    def audio_summary():
        return core.audio_summary()

    @r.post("/api/quality/sweep")
    def quality_sweep(body: dict = Body(default={})):
        folders = body.get("folders")
        return core.quality_sweep(list(folders) if folders is not None else None)

    return r
