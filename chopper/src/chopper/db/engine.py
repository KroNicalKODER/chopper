"""SQLite engines with the DB.md connection rules, plus Alembic upgrade entry points."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, MetaData, URL, create_engine, event
from sqlalchemy.orm import sessionmaker

from ..core.paths import CHOPPER_DB, VAULT_DB

BUSY_TIMEOUT_MS = int(os.environ.get("CHOPPER_DB_BUSY_TIMEOUT_MS", "30000"))
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
DEFAULT_PATHS = {"chop": CHOPPER_DB, "vault": VAULT_DB}


def make_engine(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)))

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_con, _record) -> None:
        cur = dbapi_con.cursor()
        for pragma in ("journal_mode = WAL", "foreign_keys = ON",
                       f"busy_timeout = {BUSY_TIMEOUT_MS}", "synchronous = NORMAL"):
            cur.execute(f"PRAGMA {pragma}")
        cur.close()

    return engine


def make_sessionmaker(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def _one_at_a_time(path: Path):
    """The app and an agent's server often start together: only one may migrate a database, the other waits (about 10 s).
    shortcut: Windows only; on Linux use fcntl.flock here."""
    import msvcrt

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "ab") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def upgrade(db: str = "chop", path: Path | None = None, revision: str = "head") -> None:
    """Migrate `db` ("chop" or "vault") to `revision`. Safe to call on every start."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR / db))
    cfg.attributes["db_path"] = path = path or DEFAULT_PATHS[db]
    with _one_at_a_time(path):
        command.upgrade(cfg, revision)


def run_env(metadata: MetaData, db: str) -> None:
    """Body of each migrations/<db>/env.py (online mode only)."""
    from alembic import context

    path = Path(context.config.attributes.get("db_path") or DEFAULT_PATHS[db])
    engine = make_engine(path)
    try:
        with engine.connect() as con:
            context.configure(connection=con, target_metadata=metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
