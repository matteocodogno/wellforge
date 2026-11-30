"""The integration lane: a real, ephemeral Postgres from Testcontainers — a fresh container
on a random port per session, so there is no shared database for a sibling worktree to drop.
Needs Docker; run with `mise run test:integration` (pytest -m integration).

pytest-django builds its test database from settings.DATABASES. Overriding
`django_db_modify_db_settings` points that at the container before the test database is
created; everything else (migrations, transactions per test) is pytest-django's own.
"""

from collections.abc import Iterator

import pytest
from testcontainers.community.postgres import PostgresContainer


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer("postgres:16-alpine", driver=None) as container:
        yield container


@pytest.fixture(scope="session")
def django_db_modify_db_settings(postgres: PostgresContainer) -> None:
    from django.conf import settings

    settings.DATABASES["default"].update(
        {
            "HOST": postgres.get_container_host_ip(),
            "PORT": int(postgres.get_exposed_port(5432)),
            "NAME": postgres.dbname,
            "USER": postgres.username,
            "PASSWORD": postgres.password,
        }
    )
