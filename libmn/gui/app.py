"""Start the GUI: the API server on a free 127.0.0.1 port, then a native window (pywebview) showing it.

libmn-gui                 window
libmn-gui --browser       open in the default browser instead (handy while developing the UI)
libmn-gui --server-only   just the server; prints the URL
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .server import create_app


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int, token: str, make_app=create_app) -> uvicorn.Server:
    config = uvicorn.Config(make_app(token=token), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="libmn-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise SystemExit("the flacmn library server did not start")
    return server


class Bridge:
    """Called from the page as window.pywebview.api.* (only inside the app window, not in a browser)."""

    def __init__(self):
        self._window = None

    def choose_folder(self, start: str = ""):
        import webview

        picked = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start or "")
        return picked[0] if picked else None

    def choose_files(self):
        """Music files to add (Add music › Files), several at once: [paths], [] when cancelled."""
        import webview

        picked = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True)
        return list(picked or [])

    def choose_calibration(self, start: str = ""):
        """A measurement microphone's calibration file (Tune your room): a path, or None when cancelled."""
        import webview

        picked = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=start or "",
            file_types=("Calibration files (*.txt;*.cal;*.frd)", "All files (*.*)"),
        )
        return picked[0] if picked else None

    def save_playlist(self, name: str = "Playlist"):
        """Where to save a playlist as M3U8 (the window's save picker): a path, or None when cancelled."""
        import webview
        from ..names import file_component

        picked = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=f"{file_component(name or '') or 'Playlist'}.m3u8",
            file_types=("Playlists (*.m3u8;*.m3u)",),
        )
        if isinstance(picked, (list, tuple)):
            picked = picked[0] if picked else None
        return picked or None

    def choose_playlist(self):
        """An M3U or M3U8 file to import (the window's open picker): a path, or None when cancelled."""
        import webview

        picked = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Playlists (*.m3u8;*.m3u)",))
        return picked[0] if picked else None

    def set_zoom(self, zoom: float):
        """Text size, from ⌘+ / ⌘− / ⌘0 in the page: the web view's own
        page zoom, so the page lays out as in a narrower window, as a browser's zoom does. True once applied."""
        z = max(0.5, min(3.0, float(zoom)))
        native = getattr(self._window, "native", None)
        if sys.platform == "darwin":
            from PyObjCTools import AppHelper
            from webview.platforms.cocoa import BrowserView

            def apply():
                for view in list(BrowserView.instances.values()):
                    view.webview.setPageZoom_(z)

            AppHelper.callAfter(apply)
            return True
        if sys.platform == "win32" and native is not None:  # WebView2 (pywebview's EdgeChrome)
            try:
                from System import Action

                native.Invoke(Action(lambda: setattr(native.webview, "ZoomFactor", z)))
                return True
            except Exception:
                return False
        return False

    def choose_zip(self, start: str = ""):
        import webview

        picked = self._window.create_file_dialog(
            webview.FileDialog.OPEN, directory=start or "", file_types=("Zip files (*.zip)",)
        )
        return picked[0] if picked else None


def give_streams() -> None:
    """A windowed build (Windows, console=False) starts with no stdout or stderr: sys.stdout is None, and uvicorn's
    logging fails on it before the server starts. Send them to a log file in the app's data folder instead (the place
    to look when the window build misbehaves), or nowhere if that cannot be opened."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        from ..paths import data_dir

        log = data_dir() / "flacmn-library.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log, "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main(argv=None, *, prog: str = "libmn-gui", title: str = "flacmn", make_app=create_app) -> int:
    """Start Desktop or a companion app using its own title and page."""
    give_streams()
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--deck-write"]:  # Set up a deck's card writer (Windows, elevated): deck/helper.py
        from ..deck.helper import main as write_card

        return write_card(argv[1:])
    p = argparse.ArgumentParser(prog=prog, description=f"{title} desktop app")
    p.add_argument("--browser", action="store_true", help="open in the default web browser instead of a window")
    p.add_argument("--server-only", action="store_true", help="run the server and print its URL")
    p.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: any free port)")
    p.add_argument("--debug", action="store_true", help="enable the web inspector in the window")
    p.add_argument(
        "--url-file", help="also write the URL (with its token) to this file; for scripted checks of a build"
    )
    args = p.parse_args(argv)
    port, token = args.port or free_port(), secrets.token_urlsafe(24)
    server = start_server(port, token, make_app)
    url = f"http://127.0.0.1:{port}/?token={token}"
    if args.url_file:
        Path(args.url_file).write_text(url + "\n", encoding="utf-8")
    try:
        if args.server_only:
            print(url, flush=True)
            while True:
                time.sleep(3600)
        elif args.browser:
            print(url, flush=True)
            webbrowser.open(url)
            while True:
                time.sleep(3600)
        else:
            import webview

            bridge = Bridge()
            bridge._window = webview.create_window(
                title,
                url,
                width=1440,
                height=900,
                min_size=(1000, 680),
                js_api=bridge,
                # pinch and Ctrl+wheel may zoom
                zoomable=True,
                background_color="#F6F4EE",
            )  # the page's off-white, no flash of another colour
            webview.start(debug=args.debug)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        if not (args.server_only or args.browser):
            quit_now(server)
    return 0


def quit_now(server, wait: float = 5.0) -> None:
    """The window is closed: stop what's running and end the process. Python would otherwise wait at exit for every
    job's worker thread (a conversion, a scan, a measure), with no window, and macOS says the app isn't responding.
    A recording is closed as a whole file and the jobs are told to stop; whatever hasn't ended within `wait` seconds
    is left (jobs keep their work in files that are written whole, or as .part)."""
    core = getattr(getattr(server.config.app, "state", None), "core", None)

    def tidy():
        if core is None:
            return
        try:
            for job_id, job in list(core.jobs.jobs.items()):
                if job.state in ("queued", "running"):
                    core.jobs.cancel(job_id)
            core.shutdown()
        except Exception as exc:  # noqa: BLE001 - quitting goes on regardless
            print(f"flacmn: while quitting: {exc}", flush=True)

    t = threading.Thread(target=tidy, name="libmn-quit", daemon=True)
    t.start()
    t.join(wait)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
