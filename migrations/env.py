"""Alembic. The app passes its own connection; on the command line it uses DATABASE_URL_DIRECT."""

from alembic import context
from sqlalchemy import NullPool, create_engine

from app.config import get_settings
from app.db import psycopg_url
from app.models import Base


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_server_default=False)
    with context.begin_transaction():
        context.run_migrations()


given = context.config.attributes.get("connection")
if given is not None:
    run(given)
else:
    engine = create_engine(psycopg_url(get_settings().direct_url), poolclass=NullPool, hide_parameters=True)
    with engine.connect() as conn:
        run(conn)
