"""One APIRouter per area of the API (server.py puts them together)."""

from . import (  # noqa: F401 - used as routes.<area>.router(core)
    app,
    audio,
    capturing,
    cds,
    cleaning,
    connections,
    covers,
    decks,
    healthcheck,
    library,
    organize,
    playlists,
    quality,
    sending,
)
