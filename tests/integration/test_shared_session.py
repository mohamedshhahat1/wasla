"""The suite's shared session is configured as the application's own sessions are.

Until 2026-12-31 `db_session` flushed by itself before every SELECT, and a
deployment's sessions do not. Code that looked for a row it had only staged
found it in every test and in no deployment, so a missing flush could not fail
here: one stopped the whole WhatsApp history import with the suite green.
Nothing else would say so if the two drifted apart again.
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config.settings import Settings
from app.shared.database.session import Database

pytestmark = pytest.mark.integration


async def test_the_shared_session_is_configured_as_the_applications_are(
    db_session: AsyncSession, prepared_database: str
) -> None:
    database = Database(
        Settings(_env_file=None, environment="test", database_url=prepared_database)
    )
    try:
        async with database.session_factory() as theirs:
            for option in ("autoflush", "expire_on_commit"):
                assert getattr(db_session.sync_session, option) is getattr(
                    theirs.sync_session, option
                ), option
    finally:
        await database.dispose()
