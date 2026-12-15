"""The one error a worker action answers with: an HTTP status, a code and a message.

The platform passes ``status`` and ``code`` through to its caller, so a message never
carries a URL, a token or anything read from the store's credentials.
"""

from __future__ import annotations

from typing import Any


class WorkerError(Exception):
    """An action failed in a way the caller should see as ``{status, code, message}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def as_error(self) -> dict[str, Any]:
        return {"status": self.status, "code": self.code, "message": self.message}


def invalid(message: str) -> WorkerError:
    return WorkerError(400, "VALIDATION_ERROR", message)
