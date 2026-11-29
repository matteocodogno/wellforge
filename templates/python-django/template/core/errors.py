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
