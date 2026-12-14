"""The flacmn deck: pairing, sending, setting up, and tuning the room."""

from __future__ import annotations

from fastapi import APIRouter, Body

from ..service import App


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/deck")
    def deck_status():
        return core.deck_status()

    @r.post("/api/deck/pair")
    def deck_pair(body: dict = Body(...)):
        from ...deck import client as deck

        host, port = str(body.get("host") or ""), body.get("port")
        if not port:
            host, port = deck.resolve_address(host) if host else ("", deck.PORT)
        return core.deck_pair(host, int(port), str(body.get("code") or ""))

    @r.get("/api/room/decks")
    def room_decks():
        return core.room_decks()

    @r.get("/api/room/mics")
    def room_mics():
        return core.room_mics()

    @r.get("/api/room/{deck_id}/current")
    def room_current(deck_id: str):
        return core.room_current(deck_id)

    @r.post("/api/room/{deck_id}/start")
    def room_start(deck_id: str, body: dict = Body(...)):
        return core.room_start(deck_id, str(body.get("mic") or ""), str(body.get("calibration") or ""))

    @r.post("/api/room/measure")
    def room_measure():
        return core.room_measure()

    @r.get("/api/room/result")
    def room_result():
        return core.room_result()

    @r.post("/api/room/{deck_id}/{action}")
    def room_switch(deck_id: str, action: str):
        return core.room_switch(deck_id, action)

    # Set up a deck's cards (libmn/deck/flash.py). Before /api/deck/{deck_id}, which would take "setup" for a deck;
    # /api/deck itself is Send Music's paired decks
    @r.get("/api/deck/setup")
    def deck_setup():
        return core.deck()

    @r.get("/api/deck/{deck_id}")
    def deck_info(deck_id: str):
        return core.deck_info(deck_id)

    @r.post("/api/deck/{deck_id}/forget")
    def deck_forget(deck_id: str):
        return core.deck_forget(deck_id)

    @r.post("/api/deck/{deck_id}/send")
    def deck_send(deck_id: str, body: dict = Body(...)):
        return {"job_id": core.deck_send(deck_id, list(body.get("folders") or []))}

    @r.post("/api/deck/flash")
    def deck_flash(body: dict = Body(...)):
        return core.deck_flash(body)

    return r
