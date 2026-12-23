"""Errors of a copying worker.

Two families. :class:`WorkerError` is what a worker action answers with: an HTTP status, a
code and a message the platform passes to its caller, so a message never carries a URL, a
token or anything read from the store's credentials. :class:`StoreError` is what a
provider's adapter raises about the remote store; :func:`worker_error` turns one into the
other.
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


class StoreError(Exception):
    """The remote store could not be read. ``status`` is its HTTP status (0 for none)."""

    def __init__(self, message: str = "", *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class SignInLost(StoreError):  # noqa: N818 - named for the condition, as SourceChanged is
    """The worker cannot sign in to the store (trust removed, token refused twice)."""


class ObjectGone(StoreError):  # noqa: N818
    """The object, or the version asked for, is not there."""


class StoreRefused(StoreError):  # noqa: N818
    """The store refused the request (no right, bad request)."""


class StoreUnavailable(StoreError):  # noqa: N818
    """The store did not answer in time, or answered 429 or a 5xx after the retries."""


def worker_error(exc: BaseException) -> WorkerError:
    """A store (or platform) failure as the worker's error, without URLs or tokens."""
    from .platform_api import PlatformError

    if isinstance(exc, WorkerError):
        return exc
    if isinstance(exc, SignInLost):
        return WorkerError(409, "SIGN_IN_LOST", "The worker cannot sign in to the remote store")
    if isinstance(exc, ObjectGone):
        return WorkerError(404, "OBJECT_NOT_FOUND", "The remote store has no such object")
    if isinstance(exc, StoreRefused):
        return WorkerError(403, "STORE_REFUSED", "The remote store refused the request")
    if isinstance(exc, StoreUnavailable):
        return WorkerError(502, "STORE_UNAVAILABLE", "The remote store did not answer")
    if isinstance(exc, StoreError):
        return WorkerError(502, "STORE_ERROR", "The remote store failed")
    if isinstance(exc, PlatformError):
        return WorkerError(502, "PLATFORM_UNAVAILABLE", str(exc)[:300])
    return WorkerError(500, "INTERNAL_ERROR", "the connector worker failed")
