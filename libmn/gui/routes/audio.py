"""Playing a song and what is known of its sound: waveform, spectrogram, analysis."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response, StreamingResponse

from ... import decide
from .. import audio
from ..service import App
from .common import MIME


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/audio")
    def play(path: str, wav: bool = False):
        p = core.library_file(path)
        if wav:
            return StreamingResponse(audio.transcode_wav(p), media_type="audio/wav")
        return FileResponse(p, media_type=MIME.get(p.suffix.lower(), "application/octet-stream"))

    @r.get("/api/audio/pcm")
    def play_pcm(path: str, rate: int = 48000, start: float = 0.0):
        """Stream the raw float PCM used by the gapless player."""
        p = core.library_file(path)
        return StreamingResponse(
            audio.pcm_stream(p, rate, max(0.0, start)),
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )

    @r.get("/api/track/peaks")
    def peaks(path: str, n: int = 1600):
        return audio.peaks(core.library_file(path), n)

    @r.get("/api/track/spectrogram.png")
    def spectrogram(path: str, w: int = 1200, h: int = 400, legend: bool = False):
        return Response(audio.spectrogram_png(core.library_file(path), w, h, legend), media_type="image/png")

    @r.get("/api/track/spectrum3d")
    def spectrum3d(path: str, slices: int = 40, bins: int = 128):
        return audio.spectrum3d(core.library_file(path), slices, bins)

    @r.get("/api/track/analysis")
    def analysis(path: str):
        # with the song's call (decide.track_verdict), the one rule the album's verdict is made by; the calls only
        # with the quality check on
        a = audio.analyze(core.library_file(path))
        call = decide.track_verdict(a) if core.settings.quality_check else {"verdict": "unchecked", "cutoff_hz": None}
        return {**a, "call": call}

    return r
