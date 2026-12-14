"""Entry point for the packaged app (PyInstaller needs a script, not a module path)."""

import multiprocessing
import sys

from libmn.gui.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["--deck-write"]:  # Set up a deck's card writer, started elevated on Windows
        from libmn.deck.helper import main as write_card

        sys.exit(write_card(sys.argv[2:]))
    sys.exit(main())
