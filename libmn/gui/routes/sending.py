"""Send Music: to the phone and to a folder."""

from __future__ import annotations

from fastapi import APIRouter, Body

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/phone")
    def phone_status():
        return core.phone_status()

    @r.post("/api/phone/start")
    def phone_start():
        return core.phone_start()

    @r.post("/api/phone/stop")
    def phone_stop():
        return core.phone_stop()

    @r.post("/api/phone/forget")
    def phone_forget():
        return core.phone_forget()

    @r.post("/api/phone/remove")
    def phone_remove(body: dict = Body(...)):
        return core.phone_remove(list(body.get("folders") or []))

    @r.post("/api/phone/stop-send")
    def phone_stop_send(body: dict = Body(...)):
        return core.phone_stop_send(list(body.get("folders") or []))

    @r.get("/api/iphone")
    def iphone_status():
        return core.iphone_status()

    @r.post("/api/iphone/send")
    def iphone_send(body: dict = Body(...)):
        return core.iphone_send(
            list(body.get("folders") or []),
            str(body.get("format") or "medium"),
            str(body.get("serial") or ""),
            dict(body.get("overrides") or {}),
        )

    @r.post("/api/phone/estimate")
    def phone_estimate(body: dict = Body(...)):
        return core.phone_estimate(list(body.get("folders") or []), dict(body.get("overrides") or {}))

    @r.post("/api/phone/send")
    def phone_send(body: dict = Body(...)):
        return core.phone_send(
            list(body.get("folders") or []), str(body.get("format") or "original"), dict(body.get("overrides") or {})
        )

    @r.post("/api/copy/plan")
    def copy_plan(body: dict = Body(...)):
        return core.copy_plan(list(body.get("folders") or []), str(body.get("dest") or ""))

    @r.post("/api/copy/run")
    def copy_run(body: dict = Body(...)):
        return {"job_id": core.copy_run(list(body.get("folders") or []), str(body.get("dest") or ""))}

    return r
