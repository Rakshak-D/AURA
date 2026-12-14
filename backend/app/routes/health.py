"""Liveness and readiness. Neither needs a model or reveals local paths."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..runtime_diagnostics import readiness_status

router = APIRouter()


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
def ready():
    body = readiness_status()
    return body if body["status"] == "ready" else JSONResponse(status_code=503, content=body)
