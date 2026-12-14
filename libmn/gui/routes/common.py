"""What the routers share."""

from __future__ import annotations

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

MIME = {
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def as_json(content) -> JSONResponse:
    """The response FastAPI would make of `content`, without its jsonable_encoder walking every value first when the
    content is plain JSON already (a tenth of a second for each big list: the library, the health report)."""
    try:
        return JSONResponse(content)
    except TypeError:  # a set, a Path...: what jsonable_encoder is for
        return JSONResponse(jsonable_encoder(content))
