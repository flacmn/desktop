"""Start Connections on its own: flacmn desktop's server and window (gui/app.py), titled "Connections", serving this
app's page with its routes added (routes.py), as Album search does.

    libmn-connections                                   window
    libmn-connections --browser                         in the default browser
    libmn-connections --matrix FILE --embeddings FILE   another matrix (matrix.json.gz) or embeddings file (.npz)
    libmn-connections --credits FILE                    every album's credits (album-credits.sqlite), so Proximity
                                                        needs no MusicBrainz lookups

Without --matrix it reads the matrix the desktop app last built; without --embeddings, credits.py's file
(credit-embeddings.npz in the data folder, or LIBMN_CREDIT_EMBEDDINGS).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from ..gui import app as gui_app
from ..gui.server import create_app
from .routes import PAGE, extend

TITLE = "Connections"


def make_app(**kwargs):
    return create_app(page=PAGE, extend=extend, **kwargs)


def _take(argv: list, flag: str, env: str) -> list:
    """Takes `flag FILE` (or `flag=FILE`) out of argv into the environment variable `env`."""
    out, i = [], 0
    while i < len(argv):
        arg = argv[i]
        if arg == flag and i + 1 < len(argv):
            os.environ[env] = str(Path(argv[i + 1]).expanduser().resolve())
            i += 2
            continue
        if arg.startswith(flag + "="):
            os.environ[env] = str(Path(arg.split("=", 1)[1]).expanduser().resolve())
        else:
            out.append(arg)
        i += 1
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    argv = _take(argv, "--matrix", "LIBMN_CONNECTIONS_MATRIX")
    argv = _take(argv, "--embeddings", "LIBMN_CREDIT_EMBEDDINGS")
    argv = _take(argv, "--credits", "LIBMN_ALBUM_CREDITS")
    return gui_app.main(argv, prog="libmn-connections", title=TITLE, make_app=make_app)


if __name__ == "__main__":
    sys.exit(main())
