"""SQLite engine, sessions, and Alembic migration entry points."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic.config import Config
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from accounting_db.config import AppSettings, project_root
from alembic import command


def build_engine(settings: AppSettings) -> Engine:
    """Build a local SQLite engine and enforce SQLite foreign keys."""

    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(settings.database_url, future=True)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def build_session_factory(settings: AppSettings) -> sessionmaker[Session]:
    return sessionmaker(bind=build_engine(settings), expire_on_commit=False)


@contextmanager
def session_scope(settings: AppSettings) -> Iterator[Session]:
    """Yield a transaction and roll it back if the requested operation fails."""

    factory = build_session_factory(settings)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def migrate_database(settings: AppSettings) -> None:
    """Apply the local Alembic schema history to the selected SQLite database."""

    config_path = project_root() / "alembic.ini"
    config = Config(str(config_path))
    config.set_main_option("sqlalchemy.url", settings.database_url)
    command.upgrade(config, "head")


def database_exists(settings: AppSettings) -> bool:
    return Path(settings.database_path).exists()
