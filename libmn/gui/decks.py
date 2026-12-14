"""The flacmn deck: pairing, sending albums to its SD card, tuning the room, and setting up a new deck (libmn/deck)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .. import (
    paths,
    phone,
)
from .errors import NotFound
from .jobs import Job

UNAVAILABLE_ROOM = "Room tuning unavailable on this Deck"  # the deck has no room service, or it isn't answering


class Decks:
    """Mixed into App (service.py): the deck; uses its settings, jobs, lock and broadcast."""

    def decks(self):
        if self._decks is None:
            from ..deck import client as deck

            self._decks = deck.Decks()
        return self._decks

    def deck_status(self) -> dict:
        """The decks paired with this computer, and those found on the network (Bonjour is looked at from the first
        call on, until the app closes)."""
        from ..deck import client as deck

        with self._lock:
            if self._deck_finder is None:
                own = phone.Pairings().computer_id()
                self._deck_finder = deck.Finder(
                    own, on_change=lambda: self.broadcast({"type": "deck", "event": "found"})
                )
                self._deck_finder.start()
        found = self._deck_finder.decks()
        for d in found:  # a paired deck found at a new address keeps working
            self.decks().moved(d["id"], d["host"], d["port"])
        return {
            "paired": self.decks().all(),
            "found": found,
            "error": self._deck_finder.error,
            "device": deck.device_name(),
        }

    def deck_pair(self, host: str, port: int, code: str) -> dict:
        """Pair with the 6-digit code on the deck's screen; the token is kept in decks.json. Then whether it takes
        albums (`receive` in its info)."""
        from ..deck import client as deck

        if not host:
            raise ValueError("choose a Deck, or type its address")
        code = re.sub(r"\D", "", code or "")
        if len(code) != 6:
            raise ValueError("the code is the 6 digits on the Deck's screen")
        client = deck.Client(host, port, timeout=10)
        try:
            r = client.pair(code, deck.device_name())
        except deck.DeckError as exc:
            raise ValueError(str(exc)) from exc
        deck_id = str(r.get("id") or f"{host}:{port}")
        entry = self.decks().put(deck_id, str(r.get("name") or host), host, port, client.token)
        self.deck_colours(deck_id)  # the album colours chosen here go with the pairing
        return {"deck": {k: v for k, v in entry.items() if k != "token"}, **self.deck_info(deck_id)}

    def deck_info(self, deck_id: str) -> dict:
        """-> {"id", "name", "online", "receive", "free", "error"}: whether the deck takes albums and its free space."""
        from ..deck import client as deck

        d = self.decks().get(deck_id)
        if not d:
            raise NotFound(f"no Deck {deck_id!r} is paired")
        out = {"id": deck_id, "name": d.get("name", ""), "online": False, "receive": False, "free": None, "error": ""}
        try:
            info = self.decks().client(deck_id, timeout=6).info()
        except deck.DeckError as exc:
            if exc.status == 401:
                out["error"] = "The Deck no longer knows this computer: pair again"
                out["unpaired"] = True
            else:
                out["error"] = "The Deck isn't answering: off, or not on this network?"
            return out
        recv = info.get("receive")
        out.update(
            online=True,
            name=str(info.get("name") or out["name"]),
            receive=isinstance(recv, dict),
            free=(recv or {}).get("free") if isinstance(recv, dict) else None,
        )
        if not out["receive"]:
            out["error"] = "This Deck can't take albums yet: update its software"
        out["colours"] = self.deck_colours(deck_id).get(deck_id)  # reached: it gets the album colours chosen here
        return out

    def _room_prefs_path(self) -> Path:
        return paths.data_dir() / "room.json"

    def _room_prefs(self) -> dict:
        try:
            d = json.loads(self._room_prefs_path().read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _room_keep(self, **changes) -> None:
        d = {**self._room_prefs(), **changes}
        p = self._room_prefs_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")

    def room_decks(self) -> dict:
        """The paired decks (Settings shows Tune your room only once there is one), without their tokens."""
        return {"decks": [{k: d.get(k) for k in ("id", "name", "host")} for d in self.decks().all()]}

    def room_mics(self) -> dict:
        """The microphones, the one chosen last and each one's calibration file."""
        from .. import room

        prefs = self._room_prefs()
        try:
            mics, error = room.microphones(ask=True), ""
        except room.RoomError as exc:
            mics, error = [], str(exc)
        cals = prefs.get("calibrations") if isinstance(prefs.get("calibrations"), dict) else {}
        return {"mics": mics, "error": error, "mic": prefs.get("mic") or "", "calibrations": cals}

    def _room_client(self, deck_id: str):
        """The deck's room service, at the port its /phone/info gives, opened by the pairing's token."""
        from .. import room
        from ..deck import client as deck

        d = self.decks().get(deck_id)
        if not d:
            raise NotFound(f"no Deck {deck_id!r} is paired")
        name = (d.get("name") or "Deck").split(" on ")[0] or "Deck"
        try:
            info = self.decks().client(deck_id, timeout=6).info()
        except deck.DeckError as exc:
            if exc.status == 401:
                raise room.RoomError(
                    f"{name} no longer knows this computer: pair with it again in Send Music."
                ) from exc
            raise room.RoomError(f"Can't reach {name}. Is it on, and this computer on the same network?") from exc
        port = (info.get("room") or {}).get("port") if isinstance(info.get("room"), dict) else None
        if not port:
            raise room.RoomError(UNAVAILABLE_ROOM)
        return room.Client(d["host"], int(port), d.get("token") or "", name)

    def room_current(self, deck_id: str) -> dict:
        """The correction the deck keeps; its room service not answering is said as one line,
        and the page keeps Start off."""
        from .. import room

        c = self._room_client(deck_id)
        try:
            return c.current()
        except room.RoomError as exc:
            raise room.RoomError(UNAVAILABLE_ROOM) from exc

    def room_start(self, deck_id: str, mic: str, calibration: str = "") -> dict:
        """Record the room's quiet and start measuring. The microphone and its calibration are kept for next time."""
        from .. import room

        if not mic:
            raise ValueError("choose a microphone")
        calibration = (calibration or "").strip()
        tuning = room.Tuning(self._room_client(deck_id), mic, calibration)
        prefs = self._room_prefs()
        cals = prefs.get("calibrations") if isinstance(prefs.get("calibrations"), dict) else {}
        if calibration:
            cals[mic] = calibration
        else:
            cals.pop(mic, None)
        self._room_keep(mic=mic, calibrations=cals)
        self._room = tuning
        return tuning.begin()

    def _tuning(self):
        from .. import room

        if self._room is None:
            raise room.RoomError("Start again: the measuring was interrupted.", 409)
        return self._room

    def room_measure(self) -> dict:
        return self._tuning().measure()

    def room_result(self) -> dict:
        return self._tuning().client.result()

    def room_switch(self, deck_id: str, action: str) -> dict:
        """apply (keep the cuts just measured), on, off or remove the deck's correction. -> the deck's answer."""
        if action not in ("apply", "on", "off", "remove"):
            raise ValueError("apply, on, off or remove")
        client = self._room.client if action == "apply" and self._room is not None else self._room_client(deck_id)
        return getattr(client, action)()

    def deck_forget(self, deck_id: str) -> dict:
        self.decks().forget(deck_id)
        return self.deck_status()

    def deck_send(self, deck_id: str, folders: list) -> str:
        """Send the albums' own files to the deck, one album at a time; one that fails is said and the next goes on.
        Progress: {"stage": "deck", "step": "album" | "file", ...}; the result lists each album."""
        from .. import sendout
        from ..deck import client as deck

        if not self.decks().get(deck_id):
            raise NotFound(f"no Deck {deck_id!r} is paired")
        client = self.decks().client(deck_id)
        albums = [(f, self._album_dir(f)) for f in folders]

        def run(job: Job):
            emit = self.jobs.progress(job)
            results = []
            self.deck_colours(deck_id)  # so an album sent now is washed in its chosen colour there
            for i, (folder, src) in enumerate(albums, 1):
                target = self._send_target(folder)
                r = {"folder": folder, "album": target, "sent": 0, "have": 0, "bytes": 0, "error": ""}
                emit({"stage": "deck", "step": "album", "index": i, "total": len(albums), "album": target})
                try:
                    files = sendout.album_files(src)
                    need = sum(s for rel, _, s in files if deck.takes(rel))
                    free = (client.info().get("receive") or {}).get("free")
                    if isinstance(free, (int, float)) and need > free:
                        raise deck.DeckError(f"Not enough room on the Deck: it needs {need}, {int(free)} free", 507)
                    r.update(
                        deck.send_album(
                            client,
                            target,
                            files,
                            cancel=job.cancelled,
                            progress=lambda e: emit(
                                {
                                    "stage": "deck",
                                    "index": i,  # noqa: B023 - called inside the iteration
                                    "total": len(albums),
                                    "album": target,  # noqa: B023 - called inside the iteration
                                    **e,
                                }
                            ),
                        )
                    )
                except deck.DeckError as exc:
                    r["error"] = str(exc)
                except OSError as exc:
                    r["error"] = f"Couldn't read the album: {exc.strerror or exc}"
                results.append(r)
                self.broadcast({"type": "deck", "event": "album", "result": r})
            return {
                "albums": results,
                "failed": sum(1 for r in results if r["error"]),
                "bytes": sum(r["bytes"] for r in results),
            }

        return self.jobs.submit("deck", f"send {len(albums)} album(s) to the Deck", run).id

    def deck(self) -> dict:
        """The cards that may be written (and why others can't), the deck bundle and the kept Raspberry Pi OS."""
        from ..deck import flash

        out = flash.info(self.settings.music_folders())
        out["job_id"] = getattr(self, "_deck_job", None)
        return out

    def deck_flash(self, body: dict) -> dict:
        """Write a deck's card (a job): Raspberry Pi OS Lite with the deck's first start, then read back."""
        from ..deck import card, flash

        if not body.get("card"):
            raise ValueError("choose a card")
        card.DeckOptions.from_dict({k: v for k, v in body.items() if k in card.DeckOptions.__dataclass_fields__})
        with self._lock:
            if getattr(self, "_deck_job", None):
                raise ValueError("a card is being written already")

            def run(job: Job):
                try:
                    return flash.flash(
                        str(body["card"]),
                        body,
                        self.settings.music_folders(),
                        progress=self.jobs.progress(job),
                        cancelled=job.cancelled,
                    )
                finally:
                    with self._lock:
                        self._deck_job = None

            self._deck_job = self.jobs.submit("deck", "write a Deck card", run).id
            return {"job_id": self._deck_job}
