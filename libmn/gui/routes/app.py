"""Status, settings, licences, and the jobs the app runs."""

from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse, Response

from .. import licences
from ..errors import NotFound
from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/health")
    def health():
        return core.health()

    @r.get("/api/settings")
    def get_settings():
        return core.settings.to_dict()

    @r.put("/api/settings")
    def put_settings(values: dict = Body(...)):
        return core.update_settings(values)

    # Settings › Music folders: the main folder (Settings' `library`) and the "Also read" folders (folders.py)
    @r.get("/api/folders")
    def music_folders():
        return core.music_folders()

    @r.post("/api/folders/add")
    def music_folder_add(body: dict = Body(default={})):
        return core.music_folder_add(str(body.get("path") or ""))

    @r.post("/api/folders/remove")
    def music_folder_remove(body: dict = Body(default={})):
        return core.music_folder_remove(str(body.get("id") or ""))

    # Settings › About › Licences: what ships under which licence, and the full texts that are here (licences.py)
    @r.get("/api/licences")
    def licence_list():
        return licences.listing()

    @r.get("/api/licences/{text_id}")
    def licence_text(text_id: str):
        p = licences.path(text_id)
        if not p:
            return JSONResponse({"error": "That licence's text isn't in this copy of the app."}, status_code=404)
        return Response(p.read_text(encoding="utf-8", errors="replace"), media_type="text/plain; charset=utf-8")

    @r.get("/api/jobs")
    def jobs():
        return [j.summary() for j in sorted(core.jobs.jobs.values(), key=lambda j: -j.created)[:100]]

    @r.get("/api/jobs/{job_id}")
    def job(job_id: str):
        j = core.jobs.get(job_id)
        if j is None:
            raise NotFound(job_id)
        return j.summary(with_result=True)

    @r.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        return {"cancelled": core.jobs.cancel(job_id)}

    @r.get("/api/estimates")
    def job_estimates():
        """How long each long job may take on this library, and the 50 GB example (libmn/estimates.py)."""
        return core.estimates()

    return r
