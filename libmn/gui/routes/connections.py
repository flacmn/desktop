"""Connections: the listening matrix."""

from __future__ import annotations

from fastapi import APIRouter

from ..service import App
from .common import as_json


def router(core: App) -> APIRouter:
    r = APIRouter()

    @r.get("/api/matrix")
    def matrix_get():
        return as_json(core.matrix())

    @r.post("/api/matrix/build")
    def matrix_build():
        return core.matrix_build()

    return r
