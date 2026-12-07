"""Typed HTTP errors for ``modelctl-api`` (AGENTS.md backend rule 14).

The domain raises :class:`~..errors.RuntimeModelError` with a stable :class:`ErrorCode`;
the routes translate it once, here, into a :class:`MediaLakeError` carrying the same code
and the status the contract gives it, so the shared exception handler renders the standard
error envelope:

* ``404`` — ``NOT_FOUND``, ``PREVIEW_NOT_FOUND``;
* ``410`` — ``PREVIEW_EXPIRED`` (also after the item's TTL deletion, by ULID age);
* ``409`` — a conflict with current state: consumed, stale or mismatched previews, a key
  reused with another payload, a version in use, an open Rollout, an existing source…;
* ``423`` — ``MODEL_LOCKED`` (the worker holds the Model; retry);
* ``422`` — everything else: a placement, driver, image-contract or deadline refusal and
  any other semantically invalid request.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from shared_utilities.exceptions import MediaLakeError

from ..errors import ErrorCode, ManifestError, RuntimeModelError, SourceConflictError

__all__ = [
    "RuntimeApiError",
    "WorkerUnavailableError",
    "status_for",
    "to_http_error",
    "translate_errors",
]

_STATUS: dict[ErrorCode, int] = {
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.PREVIEW_NOT_FOUND: 404,
    ErrorCode.PREVIEW_EXPIRED: 410,
    ErrorCode.PREVIEW_CONSUMED: 409,
    ErrorCode.PREVIEW_STALE: 409,
    ErrorCode.PLAN_STALE: 409,
    ErrorCode.BUDGET_ACK_REQUIRED: 409,
    ErrorCode.PLAN_EXPIRED: 409,
    ErrorCode.PREVIEW_MISMATCH: 409,
    ErrorCode.IDEMPOTENCY_KEY_REUSED: 409,
    ErrorCode.VERSION_IN_USE: 409,
    ErrorCode.VERSION_TOKEN_STALE: 409,
    ErrorCode.ROLLOUT_IN_PROGRESS: 409,
    ErrorCode.SOURCE_CONFLICT: 409,
    ErrorCode.STATE_CONFLICT: 409,
    ErrorCode.RECORD_VERSION_CONFLICT: 409,
    ErrorCode.DEPLOYMENT_EXISTS: 409,
    ErrorCode.DEPLOYKEY_NOT_HELD: 409,
    ErrorCode.UNINSTALL_BLOCKED: 409,
    ErrorCode.NAME_CONFLICT: 409,
    ErrorCode.MODEL_LOCKED: 423,
    ErrorCode.PREFLIGHT_NOT_FOUND: 404,
    ErrorCode.PREFLIGHT_EXPIRED: 410,
    ErrorCode.PREFLIGHT_CONSUMED: 409,
    ErrorCode.PREFLIGHT_MISMATCH: 409,
    ErrorCode.PREFLIGHT_NOT_PASSED: 409,
    # Location attach: the satellite's state, not the request, is the conflict.
    ErrorCode.SATELLITE_NOT_ACTIVE: 409,
    ErrorCode.SATELLITE_ALREADY_ATTACHED: 409,
    ErrorCode.LOCATION_EXISTS: 409,
    ErrorCode.INSTANCE_NOT_ALLOWED: 400,
    ErrorCode.LOCATION_IN_USE: 409,
    ErrorCode.LOCATION_PROTECTED: 409,
    ErrorCode.HUB_IMPORT_NOT_ALLOWED: 403,
    ErrorCode.HUB_TOKEN_UNAVAILABLE: 503,
    ErrorCode.PREFLIGHT_REQUIRED: 400,
}


class RuntimeApiError(MediaLakeError):
    """A runtime refusal as an HTTP error: ``error.code`` is the :class:`ErrorCode` value."""


class WorkerUnavailableError(MediaLakeError):
    """The state change committed but ``deploy_model`` did not accept the hand-off (503).

    Retrying the same request with the same ``Idempotency-Key`` replays the stored result
    and re-sends the command.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="WORKER_UNAVAILABLE", status_code=503)


def status_for(code: ErrorCode) -> int:
    return _STATUS.get(code, 422)


def to_http_error(exc: RuntimeModelError) -> RuntimeApiError:
    details: dict[str, Any] = {}
    if isinstance(exc, SourceConflictError):
        # Installing an existing sourceKey returns that installation.
        details["installationId"] = exc.existing_installation_id
    if isinstance(exc, ManifestError):
        details["issues"] = [
            {"code": i.code.value, "loc": i.loc, "message": i.message} for i in exc.issues
        ]
    return RuntimeApiError(
        exc.message,
        error_code=exc.code.value,
        status_code=status_for(exc.code),
        details=details or None,
    )


def translate_errors[F: Callable[..., Any]](fn: F) -> F:
    """Route decorator: a :class:`RuntimeModelError` leaves as its typed HTTP error."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except RuntimeModelError as exc:
            raise to_http_error(exc) from exc

    return wrapper  # type: ignore[return-value]
