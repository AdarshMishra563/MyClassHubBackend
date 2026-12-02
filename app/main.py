"""MyClassHub API. Run with run.ps1 or: uvicorn app.main:app"""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import errors
from .config import get_settings, split
from .db import engine, read_engine
from .routers import admin, owner
from .startup import prepare_database, run_hourly

settings = get_settings()
logging.getLogger("fontTools").setLevel(logging.ERROR)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(prepare_database)
    job = asyncio.create_task(run_hourly())
    yield
    job.cancel()
    with suppress(asyncio.CancelledError):
        await job
    engine.dispose()


class Shield:
    """Security headers on every answer and a limit on the body size."""

    def __init__(self, app, limit: int, hsts: bool):
        self.app, self.limit = app, limit
        self.headers = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cache-control", b"no-store"),
        ]
        if hsts:
            self.headers.append((b"strict-transport-security", b"max-age=31536000"))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        docs = scope["path"] == "/docs"
        size = 0

        async def safe_send(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *self.headers]
                if not docs:  # the docs page loads its scripts from a CDN
                    message["headers"].append((b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
            await send(message)

        async def limited_receive():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > self.limit:
                raise errors.AppError(413, "too_large", "The request is too large.")
            return message

        length = dict(scope["headers"]).get(b"content-length", b"0")
        if not length.isdigit() or int(length) > self.limit:
            answer = JSONResponse(errors.body("too_large", "The request is too large."), 413)
            return await answer(scope, receive, safe_send)
        await self.app(scope, limited_receive, safe_send)


app = FastAPI(
    title="MyClassHub API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if settings.production else "/docs",
    redoc_url=None,
    openapi_url=None if settings.production else "/openapi.json",
)
errors.install(app)
app.add_middleware(Shield, limit=settings.max_body_bytes, hsts=settings.production)
if split(settings.cors_origins):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=split(settings.cors_origins),
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
app.include_router(owner.router, prefix="/v1")
app.include_router(admin.router, prefix="/v1/admin")


@app.get("/health", tags=["health"])
def health():
    try:
        with read_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse({"ok": False, "db": False}, 503)
    return {"ok": True, "db": True}
