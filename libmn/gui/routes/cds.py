"""CDs: rip and burn."""

from __future__ import annotations

from fastapi import APIRouter, Body

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/cd")
    def cd_status():
        return core.cd_status()

    @r.get("/api/cd/disc")
    def cd_disc():
        return core.cd_disc()

    @r.post("/api/cd/lookup")
    def cd_lookup():
        return core.cd_lookup()

    @r.post("/api/cd/destination")
    def cd_destination(body: dict = Body(...)):
        return core.cd_destination(body.get("meta") or {})

    @r.post("/api/cd/rip")
    def cd_rip(body: dict = Body(...)):
        return core.cd_rip(body.get("meta") or {}, body.get("release"), body.get("offset"))

    @r.post("/api/cd/eject")
    def cd_eject():
        return core.cd_eject()

    @r.post("/api/cd/burn/plan")
    def cd_burn_plan(body: dict = Body(...)):
        return core.cd_burn_plan(body)

    @r.post("/api/cd/burn")
    def cd_burn(body: dict = Body(...)):
        return core.cd_burn(body)

    @r.post("/api/cd/verify")
    def cd_verify():
        return core.cd_verify()

    return r
