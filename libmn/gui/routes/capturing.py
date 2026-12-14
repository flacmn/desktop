"""Add music: files from a folder or a zip, and recording records, tapes and digital decks."""

from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, Response

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.post("/api/import/plan")
    def import_plan(body: dict = Body(...)):
        return {"job_id": core.import_plan(str(body.get("source") or ""))}

    @r.post("/api/import/run")
    def import_run(body: dict = Body(...)):
        return {"job_id": core.import_run(list(body.get("albums") or []))}

    @r.get("/api/capture/inputs")
    def capture_inputs():
        return core.capture_inputs()

    @r.get("/api/capture/transfers")
    def capture_transfers():
        return core.capture_transfers()

    @r.post("/api/capture/transfers")
    def capture_new(body: dict = Body(...)):
        return core.capture_new(
            str(body.get("source") or ""),
            str(body.get("input") or ""),
            rate=body.get("rate"),
            bits=body.get("bits"),
            equipment=str(body.get("equipment") or ""),
            speed=str(body.get("speed") or ""),
        )

    @r.get("/api/capture/transfers/{transfer_id}")
    def capture_transfer(transfer_id: str):
        return core.capture_transfer(transfer_id)

    @r.delete("/api/capture/transfers/{transfer_id}")
    def capture_delete(transfer_id: str):
        return core.capture_delete(transfer_id)

    @r.post("/api/capture/transfers/{transfer_id}/record")
    def capture_record(transfer_id: str, body: dict = Body(default={})):
        return core.capture_record(transfer_id, body.get("side"), body.get("silence_stop"))

    @r.post("/api/capture/monitor")
    def capture_monitor(body: dict = Body(...)):
        return core.capture_monitor(str(body.get("input") or ""), body.get("rate"), str(body.get("transfer") or ""))

    @r.post("/api/capture/loopback")
    def capture_loopback(body: dict = Body(...)):
        return core.capture_loopback(
            str(body.get("input") or ""), str(body.get("path") or ""), float(body.get("at") or 0), body.get("seconds")
        )

    @r.post("/api/capture/transfers/{transfer_id}/levels/reset")
    def capture_reset_levels(transfer_id: str):
        return core.capture_reset_levels(transfer_id)

    @r.get("/api/capture/transfers/{transfer_id}/sides/{name}")
    def capture_side(transfer_id: str, name: str):
        return core.capture_side(transfer_id, name)

    @r.get("/api/capture/transfers/{transfer_id}/sides/{name}/audio")
    def capture_side_audio(transfer_id: str, name: str, start: float = 0.0, seconds: float = 6.0):
        return Response(core.capture_side_audio(transfer_id, name, start, seconds), media_type="audio/wav")

    @r.get("/api/capture/transfers/{transfer_id}/sides/{name}/file")
    def capture_side_file(transfer_id: str, name: str):
        return FileResponse(core.capture_side_file(transfer_id, name), media_type="audio/flac")

    @r.post("/api/capture/transfers/{transfer_id}/sides/{name}/split")
    def capture_split(transfer_id: str, name: str, body: dict = Body(default={})):
        return core.capture_split(transfer_id, name, body.get("lengths"), body.get("count"), body.get("span"))

    @r.post("/api/capture/transfers/{transfer_id}/releases")
    def capture_releases(transfer_id: str, body: dict = Body(...)):
        return core.capture_releases(
            transfer_id, str(body.get("artist") or ""), str(body.get("album") or ""), str(body.get("code") or "")
        )

    @r.post("/api/capture/transfers/{transfer_id}/release")
    def capture_release(transfer_id: str, body: dict = Body(...)):
        return core.capture_release(transfer_id, str(body.get("release_id") or ""))

    @r.put("/api/capture/transfers/{transfer_id}/plan")
    def capture_save_plan(transfer_id: str, body: dict = Body(...)):
        return core.capture_save_plan(transfer_id, body)

    @r.get("/api/capture/collections")
    def capture_collections():
        return core.capture_collections()

    @r.post("/api/capture/destination")
    def capture_destination(body: dict = Body(...)):
        return core.capture_destination(body.get("meta") or {})

    @r.post("/api/capture/transfers/{transfer_id}/file")
    def capture_file(transfer_id: str, body: dict = Body(...)):
        return core.capture_file(
            transfer_id,
            body.get("meta") or {},
            list(body.get("cuts") or []),
            str(body.get("media") or ""),
            body.get("release"),
            bool(body.get("fades", True)),
        )

    @r.post("/api/capture/stop")
    def capture_stop():
        return core.capture_stop()

    return r
