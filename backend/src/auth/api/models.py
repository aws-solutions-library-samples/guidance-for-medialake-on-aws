"""Pydantic request models for the API-key management API.

``BaseRequest`` supplies camelCase alias generation + ``extra="forbid"`` so the
wire contract is camelCase (``allowedActions``, ``expiresAt``) while the domain
stays snake_case.
"""

from pydantic import Field

from shared_utilities.models import BaseRequest


class CreateApiKeyRequest(BaseRequest):
    """Request body for ``POST /auth/api-keys``."""

    name: str = Field(..., min_length=3, max_length=100)
    expires_at: str = Field(..., min_length=1)
    allowed_actions: list[str] = Field(..., min_length=1)
    allowed_resources: list[str] = Field(default_factory=list)
    allowed_ips: list[str] = Field(default_factory=list)
    rate_limit: dict[str, int] | None = Field(default=None)


class RotateApiKeyRequest(BaseRequest):
    """Request body for ``POST /auth/api-keys/{id}/rotate``.

    Body is optional; ``graceHours`` overrides the default grace window.
    """

    grace_hours: int | None = Field(default=None, ge=0, le=168)
