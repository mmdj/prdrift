"""GET /health: is the server up, and which PRDrift version does it run."""

from importlib.metadata import version

from fastapi import APIRouter

PRDRIFT_VERSION = version("prdrift")

router = APIRouter(tags=["health"])


@router.get("/health")
def get_health() -> dict[str, str]:
    """Say that the server is up and which PRDrift version it runs."""
    return {"status": "ok", "version": PRDRIFT_VERSION}
