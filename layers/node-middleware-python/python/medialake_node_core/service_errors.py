"""Typed errors for a node's calls to a Media Lake service.

A bare ``RuntimeError`` is retried three times whatever it meant (``extensions/nodes/
AUTHORING.md``, "Failing well"). :func:`error_for_response` turns a non-2xx answer into
one of four classes. Each is also a contract class, so the runtime classifies it by
``isinstance`` and retries only what a retry can clear:

======================  ========================  ========================
Status                  Class                     Contract class
======================  ========================  ========================
401, 403                :class:`ServiceDeniedError`   ``NodeCredentialError``
429                     :class:`ServiceThrottledError`  ``NodeThrottledError``
408, 5xx                :class:`ServiceFailedError`   ``NodeTransientError``
any other 4xx           :class:`ServiceRefusedError`  ``NodePermanentError``
======================  ========================  ========================

404 and 409 are refusals here, unlike ``raise_for_status``: a node that wants to react to
``REVISION_CONFLICT`` catches the error and reads ``.code``; one that does not fails the
step once, not three times.

Every error carries ``status_code``, ``code`` (the service's ``error.code``, or
``HTTP_<status>``), ``message`` and ``details`` (``error.details``).
"""

from __future__ import annotations

from typing import Any

from medialake_node_core.errors import (
    NodeCredentialError,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)

__all__ = [
    "ServiceCallError",
    "ServiceDeniedError",
    "ServiceFailedError",
    "ServiceRefusedError",
    "ServiceThrottledError",
    "error_for_response",
]


class ServiceCallError(Exception):
    """Mixin carrying what a service answered. Never raised on its own."""

    status_code: int
    code: str
    message: str
    details: dict[str, Any]

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = dict(details or {})


class ServiceRefusedError(ServiceCallError, NodePermanentError):
    """The service refused the request (a 4xx a retry cannot clear). Not retried."""


class ServiceDeniedError(ServiceCallError, NodeCredentialError):
    """401 or 403: the caller is not allowed. Not retried."""


class ServiceThrottledError(ServiceCallError, NodeThrottledError):
    """429: retried with the long backoff."""


class ServiceFailedError(ServiceCallError, NodeTransientError):
    """5xx or 408: the service failed. Retried."""


def error_for_response(response: Any, *, service: str, action: str) -> ServiceCallError:
    """The typed error for a non-2xx ``response``; the caller raises it."""
    status = int(getattr(response, "status_code", 0) or 0)
    error: Any = {}
    try:
        body = response.json()
        error = body.get("error") if isinstance(body, dict) else {}
    except Exception:  # an unreadable body must not mask the status
        error = {}
    if not isinstance(error, dict):
        error = {}
    code = str(error.get("code") or f"HTTP_{status}")
    detail = str(error.get("message") or "").strip()
    message = f"{service}: {action} failed (HTTP {status}, {code})"
    if detail:
        message += f": {detail}"
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    if status in (401, 403):
        cls: type[ServiceCallError] = ServiceDeniedError
    elif status == 429:
        cls = ServiceThrottledError
    elif status == 408 or status >= 500:
        cls = ServiceFailedError
    else:
        cls = ServiceRefusedError
    return cls(message, status_code=status, code=code, details=details)
