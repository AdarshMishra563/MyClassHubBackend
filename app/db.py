"""Database engine and the per-request session."""

import time

import psycopg
from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DisconnectionError
from sqlalchemy.orm import Session

from .config import get_settings


def psycopg_url(url: str) -> str:
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


engine = create_engine(
    psycopg_url(get_settings().database_url),
    pool_size=5,
    max_overflow=5,
    pool_timeout=15,
    pool_recycle=240,
    hide_parameters=True,  # never put personal data or hashes in error messages
    # Neon's pooler runs in transaction mode, so server-side prepared statements can't be used.
    connect_args={"prepare_threshold": None, "connect_timeout": 15},
)


# Like pool_pre_ping, but only for a connection that was idle a while: a ping on every request is a wasted round trip.
PING_AFTER = 20  # seconds


@event.listens_for(engine, "checkin")
def _checkin(_dbapi, record):
    record.info["used"] = time.monotonic()


@event.listens_for(engine, "checkout")
def _checkout(dbapi, record, _proxy):
    if time.monotonic() - record.info.get("used", time.monotonic()) < PING_AFTER:
        return
    try:
        dbapi.execute("SELECT 1")
        dbapi.rollback()
    except psycopg.Error as exc:
        raise DisconnectionError() from exc


# Reads don't need a transaction: autocommit saves the BEGIN / ROLLBACK round trips.
read_engine = engine.execution_options(isolation_level="AUTOCOMMIT")


def get_db(request: Request):
    """Endpoints that write must call db.commit(); anything else is rolled back."""
    bind = read_engine if request.method in ("GET", "HEAD") else engine
    with Session(bind, expire_on_commit=False) as db:
        yield db
