"""Typed errors for the Box API client.

Every error carries the HTTP status and Box's own ``code`` and ``request_id`` when
the response had them. Messages never contain tokens or download URLs.
"""

from __future__ import annotations


class BoxError(Exception):
    """Base class for every Box client failure."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.request_id = request_id


class BoxBadRequest(BoxError):
    """400 or another 4xx the caller must fix (bad id, bad field, bad range)."""


class BoxNotFound(BoxError):
    """404: the item does not exist, or the user cannot see it."""


class BoxNoAccess(BoxError):
    """403: the user or app lacks permission (scope, collaboration role)."""


class BoxBlockedByPolicy(BoxNoAccess):
    """403 caused by an enterprise policy (Shield, information barrier, retention).

    A subclass of ``BoxNoAccess``: retrying or re-signing in does not help.
    """


class BoxGone(BoxError):
    """410: the item or the download link is permanently gone."""


class BoxSignInLost(BoxError):
    """401 again after the token was refreshed: the user must reconnect Box."""


class BoxRateLimited(BoxError):
    """429 persisted after the bounded retries. ``retry_after`` is seconds, if sent."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kw) -> None:
        super().__init__(message, **kw)
        self.retry_after = retry_after


class BoxServerError(BoxError):
    """5xx or a network failure persisted after the bounded retries."""


class BoxRedirectRefused(BoxError):
    """A download redirect pointed outside the Box download host allowlist."""


class BoxDownloadNotReady(BoxError):
    """202 (file not ready) persisted after the bounded waits."""


class BoxRangeNotSatisfiable(BoxBadRequest):
    """416: the requested byte range is outside the file."""


class InvalidBoxLink(ValueError):
    """The text is not a usable Box folder link or id (includes the root folder)."""
