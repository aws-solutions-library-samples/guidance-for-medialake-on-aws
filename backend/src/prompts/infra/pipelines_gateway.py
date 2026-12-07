"""Pipelines Service gateway — archive reference-safety check.

Queries ``GET /v1/pipelines/prompt-references/{promptId}`` so the Prompt Service
can block archiving a prompt that active pipelines still bind. If the Pipelines
Service is unreachable, the caller fails the archive **closed**
(``SERVICE_UNAVAILABLE``) — it never archives blind.

The route is the pipelines domain's PUBLIC, ``pipelines:read``-gated lookup;
there is no internal API surface. This call is SigV4-signed and identifies
itself as ``prompts-api`` (``X-Source-Service``), whose seeded capability
ceiling carries ``pipelines:read``; the universal authorizer's IAM strategy
scopes it to the tenant in ``X-Tenant-ID``.

It runs as the service principal, NOT on the deleting user's behalf, and that is
deliberate. The check is a safety property of the archive ("does anything still
use this?"), not a data read the user is entitled to: carrying the user via
``X-On-Behalf-Of-*`` would intersect the ceiling with their scopes, so a prompt
administrator without ``pipelines:read`` would be denied here and — through the
fail-closed branch — could never archive anything. The only thing the response
discloses to that user is the ids of pipelines blocking the archive, which
``PromptReferencedError`` reports to them regardless.

"""

from __future__ import annotations

import json
from urllib.parse import quote

from aws_lambda_powertools import Logger
from infra.sigv4 import signed_request

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

# Endpoint resolution lives in shared_utilities.service_urls.


class PipelinesGateway:
    """Looks up active pipeline references to a prompt for archive safety."""

    def __init__(self, endpoint: str | None = None) -> None:
        # The base URL carries the ``/v1`` stage and paths below are bare, so an
        # explicit override keeps its stage — only the trailing slash is trimmed.
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )

    def references_prompt(self, tenant_id: str, prompt_id: str) -> list[str]:
        """Return the IDs of active pipelines referencing ``prompt_id``.

        Raises :class:`CircuitBreakerOpenError` (``SERVICE_UNAVAILABLE``) when the
        Pipelines Service cannot be reached so the caller fails archive closed.
        """
        if not self._endpoint:
            raise CircuitBreakerOpenError("pipelines")

        url = f"{self._endpoint}/pipelines/prompt-references/{quote(prompt_id)}"
        try:
            response = signed_request("GET", url, headers={"X-Tenant-ID": tenant_id}, timeout=5.0)
        except Exception as exc:
            logger.warning("Pipelines reference check failed", extra={"error": str(exc)})
            raise CircuitBreakerOpenError("pipelines") from exc

        if response.status_code >= 500:
            raise CircuitBreakerOpenError("pipelines")
        if response.status_code != 200:
            # 4xx (e.g. endpoint not yet implemented) — fail closed to be safe.
            raise CircuitBreakerOpenError("pipelines")

        try:
            payload = json.loads(response.text)
        except ValueError as exc:
            raise CircuitBreakerOpenError("pipelines") from exc

        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        items = data.get("items", []) if isinstance(data, dict) else []
        return [
            item.get("pipelineId") or item.get("id") or item.get("pipeline_id", "")
            for item in items
            if isinstance(item, dict)
        ]
