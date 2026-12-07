"""Signed read of one Reviews item (step 1).

The ``identity_review_apply`` worker never trusts the decision event alone: it reads the
review back from the Reviews API, signed with this domain's SigV4 helper under the worker's
own role, as the service identity ``entities-identity-review-apply`` (whose registry ceiling
is ``reviews:read`` only) and in the event's tenant.

``ReviewReadRefused`` (403, 404 or any other 4xx) means "stop, do not retry"; a 5xx, a
throttle or a network failure raises :class:`ReviewReadUnavailable` so EventBridge retries.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import requests

from shared_utilities.service_urls import get_base_url

from .sigv4 import signed_request

#: The X-Source-Service identity the authorizer maps to its registry ceiling.
SOURCE_SERVICE = "entities-identity-review-apply"

_TIMEOUT_SECONDS = 8.0


class ReviewReadRefused(Exception):  # noqa: N818 - a refusal, not a bug
    """The Reviews API refused the read (4xx). ``status`` is the HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class ReviewReadUnavailable(RuntimeError):
    """The Reviews API could not answer (5xx, 429, timeout); the event is retried."""


def get_review(tenant_id: str, review_id: str, *, base_url: str | None = None) -> dict[str, Any]:
    """The review's ``data`` object (camelCase wire shape, with ``decisions``)."""
    url = f"{(base_url or get_base_url()).rstrip('/')}/reviews/{quote(review_id, safe='')}"
    try:
        response = signed_request(
            "GET",
            url,
            headers={"X-Tenant-ID": tenant_id, "X-Source-Service": SOURCE_SERVICE},
            timeout=_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise ReviewReadUnavailable(f"reading review {review_id} failed: {exc}") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise ReviewReadUnavailable(f"reading review {review_id} answered {response.status_code}")
    if response.status_code != 200:
        raise ReviewReadRefused(
            response.status_code, f"reading review {review_id} answered {response.status_code}"
        )
    payload = json.loads(response.text or "{}")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ReviewReadRefused(200, f"review {review_id} answered without a data object")
    return data
