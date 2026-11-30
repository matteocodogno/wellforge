"""Errors a caller can act on. Raise one from a view; `config.api` turns it into a response.

Anything else that escapes a view is a 500 whose cause is logged and never returned.
"""


class AppError(Exception):
    status = 500
    code = "internal"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(AppError):
    status = 404
    code = "not_found"

    def __init__(self, resource: str, id: object) -> None:
        super().__init__(f"{resource} not found: {id}")


class InvalidError(AppError):
    status = 400
    code = "validation_failed"


def error_body(exc: AppError) -> tuple[int, dict[str, object]]:
    """Status and body for an error a caller can act on."""
    return exc.status, {"error": exc.code, "message": exc.message}


def validation_body(issues: list[dict[str, object]]) -> tuple[int, dict[str, object]]:
    """A request that does not match its schema: 400, with what was wrong."""
    return 400, {
        "error": "validation_failed",
        "message": "the request is not valid",
        "issues": issues,
    }


def internal_body() -> tuple[int, dict[str, object]]:
    """Anything else: a 500 that says nothing about its cause (the log does)."""
    return 500, {"error": "internal", "message": "internal server error"}
