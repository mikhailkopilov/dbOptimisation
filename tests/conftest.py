from __future__ import annotations

import pytest

from accounting_db.config import AppSettings
from accounting_db.db import migrate_database, session_scope
from accounting_db.services.seed import seed_database


@pytest.fixture()
def settings(tmp_path):
    settings = AppSettings(database_path=tmp_path / "accounting.db")
    migrate_database(settings)
    return settings


@pytest.fixture()
def seeded_settings(settings):
    with session_scope(settings) as session:
        seed_database(session, months=3)
    return settings
