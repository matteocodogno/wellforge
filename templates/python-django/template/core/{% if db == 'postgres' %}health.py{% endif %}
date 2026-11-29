"""The health check's logic — plain functions, no decorator, so mutation testing reaches them
(mutmut skips decorated functions, and every Ninja route is decorated). The route in
core/api.py only delegates here."""

import logging
from typing import Literal

from django.db import DatabaseError, connection

logger = logging.getLogger(__name__)

DbStatus = Literal["up", "down"]


def database_status() -> DbStatus:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError as error:
        logger.warning("database health check failed: %s", error)
        return "down"
    return "up"


def report(database: DbStatus) -> tuple[int, dict[str, object]]:
    """HTTP status and body for a database status: 503 when it is down, so an orchestrator
    stops routing traffic here."""
    healthy = database == "up"
    return (200 if healthy else 503), {
        "status": "healthy" if healthy else "unhealthy",
        "services": {"database": database},
    }
