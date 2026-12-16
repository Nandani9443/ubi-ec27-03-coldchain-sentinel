"""FastAPI application entry point."""

from uuid import uuid4

from fastapi import FastAPI, Request

from coldchain_sentinel.api.routers.auth import router as auth_router
from coldchain_sentinel.api.routers.dispositions import router as dispositions_router
from coldchain_sentinel.api.routers.health import router as health_router
from coldchain_sentinel.api.routers.shipments import router as shipments_router
from coldchain_sentinel.api.routers.uploads import router as uploads_router

app = FastAPI(
    title="ColdChain Sentinel API",
    version="0.1.0",
    description=(
        "Backend API for monitoring cold-chain shipments, temperature excursions, "
        "and quality workflows."
    ),
)
app.include_router(health_router)
app.include_router(shipments_router)
app.include_router(auth_router)
app.include_router(uploads_router)
app.include_router(dispositions_router)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):  # noqa: ANN001
    """Attach a server-generated request ID for structured application logs."""
    request.state.request_id = str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response
