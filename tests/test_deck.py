"""Send Music › flacmn deck (libmn/deck/client.py) against a stand-in deck: a small HTTP server here that answers as the
flacmn-pi repo's docs/receive-albums.md says the deck's phone service does."""

import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from libmn import sendout
from libmn.deck import client as deck
from libmn.events import Cancelled

CODE, TOKEN = "123456", "deck-token"


class StandIn:
    """The deck's side: pairing, info, and receiving albums into `root`, as docs/receive-albums.md
    says: errors {"error", "detail"}, refusals decided from the headers and answered before the body (after
    `100 Continue` is withheld, or with Connection: close), done 404 for an album nothing was received of."""

    def __init__(self, root: Path, free: int = 10 << 20, receive: bool = True):
        self.root, self.free, self.receive = root, free, receive
        self.done, self.puts, self.paired = [], [], []
        self.colours, self.takes_colours = None, True  # POST /phone/colours; an older deck: 404
        self.bodies_read = 0  # bytes of PUT bodies read: none for a refused file
        stand = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def reply(self, status, body, close=False):
                if "error" in body:
                    body = {**body, "detail": body["error"]}
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if close:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(data)

            def refusal(self):
                """(status, body) when the PUT is answered from its headers alone, else None."""
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return 401, {"error": "pair first"}
                if self.headers.get("Content-Length") is None:
                    return 400, {"error": "a file needs its Content-Length"}
                _, q = self.query()
                size = int(self.headers["Content-Length"])
                out = stand.root / q.get("album", "") / q.get("path", "")
                if os.path.splitext(q.get("path", ""))[1].lower() not in deck.TAKES:
                    return 415, {"error": "not a file the deck keeps"}
                if out.exists():
                    if out.is_file() and out.stat().st_size == size:
                        return 200, {"have": True}
                    return 409, {"error": "a different file is there"}
                if size > stand.free:
                    return 507, {"error": "not enough room on the deck's SD card", "free": stand.free}
                return None

            def handle_expect_100(self):
                said = self.refusal()
                if said:
                    self.reply(*said, close=True)
                    return False
                return super().handle_expect_100()

            def authorised(self):
                if self.headers.get("Authorization") == f"Bearer {TOKEN}":
                    return True
                self.reply(401, {"detail": "pair first"})
                return False

            def query(self):
                url = urllib.parse.urlparse(self.path)
                return url.path, {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}

            def body(self):
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def do_POST(self):
                path, _ = self.query()
                body = json.loads(self.body() or b"{}")
                if path == "/phone/pair":
                    if body.get("code") != CODE:
                        return self.reply(401, {"detail": "that is not the code the player shows"})
                    stand.paired.append(body.get("device"))
                    return self.reply(200, {"token": TOKEN, "id": "deck-1", "name": "flacmn deck on pi"})
                if not self.authorised():
                    return
                if path == "/phone/colours":
                    if not stand.takes_colours:
                        return self.reply(404, {"detail": "not found"})
                    stand.colours = body["colours"]
                    return self.reply(200, {"ok": True, "colours": len(stand.colours)})
                if path == "/phone/receive/done":
                    if not (stand.root / body["album"]).is_dir():
                        return self.reply(404, {"error": "nothing was received for that album"})
                    stand.done.append(body["album"])
                    return self.reply(200, {"ok": True, "albums": len(stand.done)})
                self.reply(404, {"detail": "not found"})

            def do_GET(self):
                path, q = self.query()
                if not self.authorised():
                    return
                if path == "/phone/info":
                    info = {"id": "deck-1", "name": "flacmn deck on pi", "formats": []}
                    if stand.receive:
                        info["receive"] = {"free": stand.free}
                    return self.reply(200, info)
                if path == "/phone/receive":
                    album = stand.root / q["album"]
                    files = (
                        {
                            p.relative_to(album).as_posix(): p.stat().st_size
                            for p in album.rglob("*")
                            if p.is_file() and not p.name.endswith(".part")
                        }
                        if album.is_dir()
                        else {}
                    )
                    return self.reply(200, {"files": files})
                self.reply(404, {"detail": "not found"})

            def do_PUT(self):
                path, q = self.query()
                said = self.refusal()  # a sender without Expect: answered before the body
                if said:
                    return self.reply(*said, close=True)
                size = int(self.headers["Content-Length"])
                out = stand.root / q["album"] / q["path"]
                out.parent.mkdir(parents=True, exist_ok=True)
                part = out.with_name(out.name + ".part")
                got = 0
                with open(part, "wb") as f:
                    while got < size:
                        block = self.rfile.read(min(65536, size - got))
                        if not block:
                            break
                        f.write(block)
                        got += len(block)
                        stand.bodies_read += len(block)
                if got < size:
                    part.unlink()
                    self.close_connection = True
                    return
                part.rename(out)
                stand.free -= size
                stand.puts.append(q["path"])
                self.reply(201, {"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.received = base / "received"
        self.received.mkdir()
        self.album = base / "Music" / "Nina Simone" / "Wild Is the Wind"
        (self.album / "CD1").mkdir(parents=True)
        (self.album / "01 - Wild Is the Wind.flac").write_bytes(b"f" * 300_000)
        (self.album / "CD1" / "02 - Lilac Wine.flac").write_bytes(b"g" * 200_000)
        (self.album / "cover.jpg").write_bytes(b"j" * 5_000)
        (self.album / "notes.nfo").write_bytes(b"n")  # the deck doesn't take these
        (self.album / ".DS_Store").write_bytes(b"x")
        (self.album / "._01 - Wild Is the Wind.flac").write_bytes(b"x")
        self.deck = StandIn(self.received)
        self.client = deck.Client("127.0.0.1", self.deck.port, timeout=5)

    def tearDown(self):
        self.deck.close()
        self.tmp.cleanup()

    def paired(self):
        self.client.pair(CODE, "Test Mac")
        return self.client


class Pairing(Base):
    def test_a_wrong_code_is_said_in_words(self):
        with self.assertRaises(deck.DeckError) as e:
            self.client.pair("000000", "Test Mac")
        self.assertEqual(e.exception.status, 401)
        self.assertIn("code", str(e.exception))

    def test_pairs_with_the_code_and_says_it_takes_albums(self):
        r = self.client.pair(CODE, "Test Mac")
        self.assertEqual((r["id"], self.client.token), ("deck-1", TOKEN))
        self.assertEqual(self.deck.paired, ["Test Mac"])
        self.assertEqual(self.client.info()["receive"]["free"], 10 << 20)

    def test_without_the_token_the_deck_refuses(self):
        with self.assertRaises(deck.DeckError) as e:
            self.client.info()
        self.assertEqual(e.exception.status, 401)

    def test_a_deck_that_isnt_there(self):
        self.deck.close()
        with self.assertRaises(deck.DeckError) as e:
            deck.Client("127.0.0.1", self.deck.port, timeout=2).info()
        self.assertNotIn("Errno", str(e.exception), "plain words, not the system's (audit 2026-12-03)")
        self.assertIn("The Deck at 127.0.0.1", str(e.exception))
        self.deck = StandIn(self.received)  # for tearDown

    def test_why_a_deck_didnt_answer_in_words(self):
        import errno
        import socket

        cases = {
            OSError(errno.ENETUNREACH, "Network is unreachable"): "Can't reach the Deck at 10.0.0.9 on this network",
            TimeoutError("timed out"): "didn't answer: check it's on",
            socket.gaierror(8, "nodename nor servname provided"): "No Deck called 10.0.0.9",
        }
        for exc, words in cases.items():
            said = deck.unreachable("10.0.0.9", exc)
            self.assertIn(words, said)
            self.assertNotIn("Errno", said)


class Sending(Base):
    def test_sends_the_albums_files_as_they_are_then_says_done(self):
        events = []
        r = deck.send_album(
            self.paired(), "Nina Simone/Wild Is the Wind", sendout.album_files(self.album), progress=events.append
        )
        got = self.received / "Nina Simone" / "Wild Is the Wind"
        self.assertEqual(
            sorted(p.relative_to(got).as_posix() for p in got.rglob("*") if p.is_file()),
            ["01 - Wild Is the Wind.flac", "CD1/02 - Lilac Wine.flac", "cover.jpg"],
        )
        self.assertEqual((got / "CD1" / "02 - Lilac Wine.flac").read_bytes(), b"g" * 200_000)
        self.assertEqual((r["sent"], r["have"], r["skipped"]), (3, 0, ["notes.nfo"]))
        self.assertEqual(self.deck.done, ["Nina Simone/Wild Is the Wind"])
        self.assertEqual(events[-1]["done"], events[-1]["bytes"])
        self.assertEqual(events[-1]["bytes"], 505_000)

    def test_files_the_deck_has_are_skipped_so_a_cut_off_send_carries_on(self):
        c = self.paired()
        got = self.received / "Nina Simone" / "Wild Is the Wind"
        got.mkdir(parents=True)
        (got / "01 - Wild Is the Wind.flac").write_bytes(b"f" * 300_000)
        r = deck.send_album(c, "Nina Simone/Wild Is the Wind", sendout.album_files(self.album))
        self.assertEqual((r["sent"], r["have"]), (2, 1))
        self.assertNotIn("01 - Wild Is the Wind.flac", self.deck.puts)
        again = deck.send_album(c, "Nina Simone/Wild Is the Wind", sendout.album_files(self.album))
        self.assertEqual((again["sent"], again["have"]), (0, 3))

    def test_a_different_file_on_the_deck_is_never_written_over(self):
        c = self.paired()
        got = self.received / "Nina Simone" / "Wild Is the Wind"
        got.mkdir(parents=True)
        (got / "cover.jpg").write_bytes(b"other")
        with self.assertRaises(deck.DeckError) as e:
            deck.send_album(c, "Nina Simone/Wild Is the Wind", sendout.album_files(self.album))
        self.assertEqual(e.exception.status, 409)
        self.assertIn("delete the album on the Deck", str(e.exception))
        self.assertEqual((got / "cover.jpg").read_bytes(), b"other")
        self.assertEqual(self.deck.done, [])

    def test_a_refused_file_is_answered_before_its_body_is_sent(self):
        c = self.paired()
        got = self.received / "Nina Simone" / "Wild Is the Wind"
        got.mkdir(parents=True)
        (got / "01 - Wild Is the Wind.flac").write_bytes(b"other")
        with self.assertRaises(deck.DeckError) as e:
            c.put_file(
                "Nina Simone/Wild Is the Wind",
                "01 - Wild Is the Wind.flac",
                self.album / "01 - Wild Is the Wind.flac",
                300_000,
            )
        self.assertEqual(e.exception.status, 409)
        self.assertEqual(self.deck.bodies_read, 0)
        # the next file goes on a connection of its own, and arrives whole
        self.assertEqual(
            c.put_file("Nina Simone/Wild Is the Wind", "cover.jpg", self.album / "cover.jpg", 5_000), "sent"
        )
        self.assertEqual((got / "cover.jpg").read_bytes(), b"j" * 5_000)
        (got / "01 - Wild Is the Wind.flac").unlink()
        self.assertEqual(
            c.put_file("Nina Simone/Wild Is the Wind", "cover.jpg", self.album / "cover.jpg", 5_000), "have"
        )
        self.assertEqual(self.deck.bodies_read, 5_000)

    def test_an_album_with_nothing_the_deck_keeps_is_said(self):
        only = Path(self.tmp.name) / "Music" / "X" / "Y"
        only.mkdir(parents=True)
        (only / "notes.nfo").write_bytes(b"n")
        with self.assertRaises(deck.DeckError):
            deck.send_album(self.paired(), "X/Y", sendout.album_files(only))
        self.assertEqual(self.deck.done, [])

    def test_a_full_deck_is_said(self):
        self.deck.free = 100
        with self.assertRaises(deck.DeckError) as e:
            deck.send_album(self.paired(), "Nina Simone/Wild Is the Wind", sendout.album_files(self.album))
        self.assertEqual(e.exception.status, 507)
        self.assertIn("Not enough room", str(e.exception))

    def test_cancel_stops_mid_file_and_leaves_nothing_under_its_name(self):
        c = self.paired()
        calls = {"n": 0}

        def cancel():
            calls["n"] += 1
            return calls["n"] > 1  # after the first block of the first file

        with self.assertRaises(Cancelled):
            deck.send_album(c, "Nina Simone/Wild Is the Wind", sendout.album_files(self.album), cancel=cancel)
        got = self.received / "Nina Simone" / "Wild Is the Wind"
        import time

        time.sleep(0.3)  # the stand-in sees the connection close
        self.assertFalse((got / "01 - Wild Is the Wind.flac").exists())
        self.assertEqual(self.deck.done, [])


class Store(unittest.TestCase):
    def test_tokens_are_kept_for_this_user_only_and_never_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = deck.Decks(Path(tmp) / "decks.json")
            store.put("deck-1", "flacmn deck on pi", "192.168.1.20", 8780, "secret")
            self.assertEqual(store.client("deck-1").token, "secret")
            self.assertNotIn("token", store.all()[0])
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE((Path(tmp) / "decks.json").stat().st_mode), 0o600)
            store.moved("deck-1", "192.168.1.21", 8780)
            self.assertEqual(store.get("deck-1")["host"], "192.168.1.21")
            store.forget("deck-1")
            self.assertEqual(store.all(), [])
            with self.assertRaises(deck.DeckError):
                store.client("deck-1")


class Finding(unittest.TestCase):
    def test_a_deck_is_listed_and_other_computers_are_not(self):
        d = deck.describe({b"id": b"abc", b"name": b"flacmn deck on pi"}, ["fe80::1", "192.168.1.20"], 8780)
        self.assertEqual(d, {"id": "abc", "name": "flacmn deck on pi", "host": "192.168.1.20", "port": 8780})
        self.assertIsNone(deck.describe({b"id": b"x", b"name": b"flacmn on Sam's Mac"}, ["192.168.1.5"], 50000))
        self.assertIsNone(deck.describe({b"name": b"flacmn deck"}, [], 8780))

    def test_a_typed_address(self):
        self.assertEqual(deck.resolve_address(" 192.168.1.20 "), ("192.168.1.20", 8780))
        self.assertEqual(deck.resolve_address("deck.local:9000"), ("deck.local", 9000))
        self.assertEqual(deck.resolve_address("[fe80::1]:8780"), ("fe80::1", 8780))
        with self.assertRaises(deck.DeckError):
            deck.resolve_address("")


class CopyToAFolder(unittest.TestCase):
    """Send Music › Copy to a folder (libmn/sendout.py)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.album = base / "Music" / "Miles Davis" / "Kind of Blue"
        (self.album / "Disc 2").mkdir(parents=True)
        (self.album / "01 - So What.flac").write_bytes(b"a" * 3_000_000)
        (self.album / "Disc 2" / "01 - Blue in Green.flac").write_bytes(b"b" * 1000)
        (self.album / "cover.jpg").write_bytes(b"c" * 10)
        (self.album / ".DS_Store").write_bytes(b"x")
        self.dest = base / "USB"
        self.albums = [
            {
                "folder": "Miles Davis/Kind of Blue",
                "dir": self.album,
                "target": sendout.target("Miles Davis/Kind of Blue"),
            }
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def files(self, root):
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())

    def test_names_come_from_the_library_folder_made_safe(self):
        self.assertEqual(sendout.target("AC-DC/Live - At Donington"), "AC-DC/Live - At Donington")
        self.assertEqual(sendout.target("/elsewhere/x/y", "AC/DC", "Live: At Donington?"), "AC-DC/Live - At Donington")
        self.assertEqual(sendout.target("/elsewhere/Loose"), "elsewhere/Loose")

    def test_copies_artist_album_with_disc_folders_and_no_hidden_files(self):
        plan = sendout.plan(self.albums, self.dest)
        self.assertEqual((plan["bytes"], plan["albums"][0]["exists"]), (3_001_010, False))
        self.assertIsNotNone(plan["free"])
        events = []
        r = sendout.copy_albums(self.albums, self.dest, progress=events.append)
        self.assertEqual(
            self.files(self.dest),
            [
                "Miles Davis/Kind of Blue/01 - So What.flac",
                "Miles Davis/Kind of Blue/Disc 2/01 - Blue in Green.flac",
                "Miles Davis/Kind of Blue/cover.jpg",
            ],
        )
        self.assertEqual((r["albums"][0]["copied"], r["failed"], r["bytes"]), (3, 0, 3_001_010))
        self.assertEqual(events[-1]["done"], 3_001_010)
        self.assertEqual((self.album / "01 - So What.flac").read_bytes(), b"a" * 3_000_000)  # the original stays

    def test_never_writes_over_a_file_that_is_there(self):
        out = self.dest / "Miles Davis" / "Kind of Blue"
        out.mkdir(parents=True)
        (out / "cover.jpg").write_bytes(b"mine")
        (out / "Disc 2").mkdir()
        (out / "Disc 2" / "01 - Blue in Green.flac").write_bytes(b"b" * 1000)
        r = sendout.copy_albums(self.albums, self.dest)["albums"][0]
        self.assertEqual((out / "cover.jpg").read_bytes(), b"mine")
        self.assertEqual((r["copied"], r["have"], r["kept"]), (1, 1, ["cover.jpg"]))
        self.assertIn("left as they were", r["error"])

    def test_cancel_leaves_no_part_file(self):
        n = {"i": 0}

        def cancel():
            n["i"] += 1
            return n["i"] > 2

        with self.assertRaises(Cancelled):
            sendout.copy_albums(self.albums, self.dest, cancel=cancel)
        self.assertEqual(self.files(self.dest), [])

    def test_an_album_that_fails_is_said_and_the_next_goes_on(self):
        gone = {"folder": "Gone/Album", "dir": Path(self.tmp.name) / "nothing", "target": "Gone/Album"}
        r = sendout.copy_albums([gone] + self.albums, self.dest)
        self.assertTrue(r["albums"][0]["error"])
        self.assertEqual(r["albums"][1]["copied"], 3)
        self.assertEqual(r["failed"], 1)


class Api(Base):
    """The routes Send Music uses: pairing and sending to a deck, copying to a folder."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        base = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LIBMN_CONFIG": str(base / "config.json"),
                "LIBMN_CACHE": str(base / "cache"),
                "LIBMN_DATA": str(base / "data"),
            },
        )
        self.env.start()
        self.core = App(settings=Settings(library=str(base / "Music")), mb_client=object())
        self.http = TestClient(create_app(self.core, token="t"))
        self.http.get("/?token=t")

    def tearDown(self):
        self.http.close()
        self.core.shutdown()
        self.env.stop()
        super().tearDown()

    def wait(self, job_id):
        import time

        for _ in range(200):
            j = self.http.get(f"/api/jobs/{job_id}").json()
            if j["state"] in ("done", "failed", "cancelled"):
                return j
            time.sleep(0.05)
        self.fail("the job didn't finish")

    def test_pair_then_send_an_album(self):
        bad = self.http.post("/api/deck/pair", json={"host": f"127.0.0.1:{self.deck.port}", "code": "111111"})
        self.assertEqual(bad.status_code, 400)
        r = self.http.post("/api/deck/pair", json={"host": f"127.0.0.1:{self.deck.port}", "code": "123 456"}).json()
        self.assertEqual((r["deck"]["id"], r["receive"], r["free"]), ("deck-1", True, 10 << 20))
        self.assertNotIn("token", r["deck"])
        self.assertIn("deck-1", (Path(self.tmp.name) / "data" / "decks.json").read_text())
        j = self.wait(
            self.http.post("/api/deck/deck-1/send", json={"folders": ["Nina Simone/Wild Is the Wind"]}).json()["job_id"]
        )
        self.assertEqual(j["state"], "done", j["error"])
        self.assertEqual((j["result"]["failed"], j["result"]["albums"][0]["sent"]), (0, 3))
        self.assertEqual(self.deck.done, ["Nina Simone/Wild Is the Wind"])

    def test_colours_chosen_here_go_to_the_deck(self):
        import time

        self.http.post("/api/deck/pair", json={"host": f"127.0.0.1:{self.deck.port}", "code": CODE})
        self.assertEqual(self.deck.colours, [])  # paired: it's told what's chosen (nothing yet)
        r = self.http.post("/api/library/colour", json={"folder": "Nina Simone/Wild Is the Wind", "colour": "#12AB34"})
        self.assertEqual(r.status_code, 200)
        for _ in range(100):  # sent in the background as it's chosen
            if self.deck.colours:
                break
            time.sleep(0.05)
        self.assertEqual(
            [(c["album"], c["colour"]) for c in self.deck.colours], [("Nina Simone/Wild Is the Wind", "#12ab34")]
        )
        self.deck.colours = None
        self.assertEqual(self.http.get("/api/deck/deck-1").json()["colours"], 1)  # and again whenever it's reached
        self.assertEqual(len(self.deck.colours), 1)
        self.deck.takes_colours = False  # an older deck: carried on without
        info = self.http.get("/api/deck/deck-1").json()
        self.assertTrue(info["online"] and info["colours"] is None)

    def test_a_deck_without_receive_is_not_offered(self):
        self.deck.receive = False
        r = self.http.post("/api/deck/pair", json={"host": "127.0.0.1", "port": self.deck.port, "code": CODE}).json()
        self.assertFalse(r["receive"])
        self.assertIn("can't take albums", r["error"])

    def test_copy_to_a_folder(self):
        dest = Path(self.tmp.name) / "Stick"
        plan = self.http.post(
            "/api/copy/plan", json={"folders": ["Nina Simone/Wild Is the Wind"], "dest": str(dest)}
        ).json()
        self.assertEqual(plan["albums"][0]["target"], "Nina Simone/Wild Is the Wind")
        j = self.wait(
            self.http.post(
                "/api/copy/run", json={"folders": ["Nina Simone/Wild Is the Wind"], "dest": str(dest)}
            ).json()["job_id"]
        )
        self.assertEqual(j["result"]["albums"][0]["copied"], 4)  # notes.nfo too: a folder takes anything
        inside = self.http.post(
            "/api/copy/run",
            json={"folders": ["Nina Simone/Wild Is the Wind"], "dest": str(Path(self.tmp.name) / "Music" / "Copies")},
        )
        self.assertEqual(inside.status_code, 400)


if __name__ == "__main__":
    unittest.main()
