"""What happens by itself: migrations, the first admin, demo data, and the hourly job."""

import asyncio
import logging
from datetime import timedelta

from alembic import command
from alembic.config import Config
from sqlalchemy import NullPool, create_engine, delete, func, select, text
from sqlalchemy.orm import Session

from .config import ROOT, get_settings
from .db import engine, psycopg_url
from .models import Admin, AdminLoginAttempt, AdminSession, utcnow
from .security import hasher, random_password
from .seed import seed_if_empty
from .services import run_billing

log = logging.getLogger("uvicorn.error")

LOCK = text("SELECT pg_advisory_xact_lock(hashtext('myclasshub:' || current_schema()))")


def create_first_admin(db: Session) -> None:
    if db.scalar(select(func.count()).select_from(Admin)):
        return
    s = get_settings()
    username, password = s.admin_username.strip().lower(), s.admin_password
    if not password:
        password = random_password() + random_password()
        s.admin_login_file.write_text(
            f"MyClassHub admin login (change it after signing in)\nusername: {username}\npassword: {password}\n",
            encoding="utf-8",
        )
        log.info("First admin created; the login is in %s", s.admin_login_file.name)
    must_change = s.admin_must_change or not s.admin_password
    db.add(Admin(username=username, password_hash=hasher.hash(password), must_change_password=must_change))
    db.flush()


def prepare_database() -> None:
    """One transaction under an advisory lock, so several servers can start at once."""
    direct = create_engine(
        psycopg_url(get_settings().direct_url),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"prepare_threshold": None, "connect_timeout": 30},
    )
    with direct.begin() as conn:
        conn.execute(LOCK)
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        with Session(bind=conn, join_transaction_mode="rollback_only") as db:
            create_first_admin(db)
            seed_if_empty(db)
            db.commit()
    direct.dispose()


def hourly_job() -> None:
    with Session(engine) as db:
        made = run_billing(db)
        now = utcnow()
        db.execute(delete(AdminSession).where(AdminSession.expires_at < now))
        db.execute(delete(AdminLoginAttempt).where(AdminLoginAttempt.updated_at < now - timedelta(days=1)))
        db.commit()
    if made:
        log.info("Created %d invoices", made)


async def run_hourly() -> None:
    while True:
        try:
            await asyncio.to_thread(hourly_job)
        except Exception as exc:
            log.error("hourly job failed: %s", type(exc).__name__)
        await asyncio.sleep(3600)
