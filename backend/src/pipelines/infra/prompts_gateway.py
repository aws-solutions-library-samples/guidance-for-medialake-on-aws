"""Prompt Service gateway — binding validation at pipeline save time.

Calls ``POST /prompts/{ref}/bindings/validate`` — the Prompt Service's PUBLIC,
``prompts:read``-gated route — as the ``pipelines-api`` service principal over
SigV4 through the universal authorizer, whose seeded ceiling carries
``prompts:read`` for exactly this. There is no internal API surface; the canvas
calls the same route as the user.

Fail-closed contract: an unreachable Prompt Service raises
:class:`shared_utilities.exceptions.CircuitBreakerOpenError`, so a save that
cannot have its bindings checked is refused with 503 rather than silently
accepted — the same stance the Nodes-catalog lookup takes on the same save.
A ``404`` is a *verdict* (the prompt does not exist here), not an outage.

"""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import quote

import botocore.session
import requests
from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest
from domain.prompt_bindings import BindingVerdict, PromptBinding

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

__all__ = ["PromptsGateway", "get_prompts_gateway", "reset_prompts_gateway"]

_SIGV4_SERVICE = "execute-api"
#: Must match the registry key in ``infra/stacks/api_stack.py::_seed_service_registry``.
_SOURCE_SERVICE = "pipelines-api"
_DEFAULT_TIMEOUT_SECONDS = 5.0
_TRANSIENT = frozenset({408, 425, 429, 500, 502, 503, 504})


def _signed_post(
    url: str, body: dict[str, Any], headers: dict[str, str], timeout: float
) -> requests.Response:
    payload = json.dumps(body)
    request_headers = {"Content-Type": "application/json", **headers}
    session = botocore.session.Session()
    credentials = session.get_credentials()
    region = os.environ.get("AWS_REGION", "us-east-1")
    aws_request = AWSRequest(method="POST", url=url, data=payload, headers=request_headers)
    sign_platform_request(aws_request, credentials=credentials, region=region)
    return requests.post(url, headers=dict(aws_request.headers), data=payload, timeout=timeout)


class PromptsGateway:
    """Asks the Prompt Service whether a node's binding fits the prompt."""

    def __init__(self, endpoint: str | None = None, timeout: float = _DEFAULT_TIMEOUT_SECONDS):
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._timeout = timeout

    def validate_binding(self, tenant_id: str, binding: PromptBinding) -> BindingVerdict:
        """The Prompt Service's verdict on one binding. Raises on an outage."""
        if not self._endpoint:
            raise CircuitBreakerOpenError("prompts")
        url = f"{self._endpoint}/prompts/{quote(binding.prompt_ref, safe='')}/bindings/validate"
        body: dict[str, Any] = {"slotNames": list(binding.slot_names)}
        if binding.prompt_alias:
            body["alias"] = binding.prompt_alias
        try:
            response = _signed_post(
                url,
                body,
                {"X-Source-Service": _SOURCE_SERVICE, "X-Tenant-ID": tenant_id},
                self._timeout,
            )
        except requests.RequestException as exc:
            logger.warning("Prompt binding check failed", extra={"error": str(exc)})
            raise CircuitBreakerOpenError("prompts") from exc

        if response.status_code in _TRANSIENT:
            raise CircuitBreakerOpenError("prompts")
        try:
            payload = json.loads(response.text) if response.text else {}
        except ValueError as exc:
            raise CircuitBreakerOpenError("prompts") from exc

        if response.status_code == 200:
            data = payload.get("data", {}) if isinstance(payload, dict) else {}
            return BindingVerdict(
                found=True,
                unknown_slots=tuple(data.get("unknownSlots") or ()),
                missing_required_slots=tuple(data.get("missingRequiredSlots") or ()),
                resolved_against=str(data.get("resolvedAgainst") or "version"),
                declared_slots=tuple(
                    s.get("name", "") for s in data.get("slots") or () if isinstance(s, dict)
                ),
            )

        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        code = str(error.get("code") or f"http_{response.status_code}")
        message = str(error.get("message") or "")
        # PROMPTS-001 not found, PROMPTS-009 archived, PROMPTS-003 alias missing,
        # PROMPTS-028 ambiguous slug: all are "this binding cannot resolve here" and
        # all are the author's to fix, so all are a verdict rather than an outage.
        if response.status_code in {400, 404, 409}:
            return BindingVerdict(found=False, detail=f"{code} {message}".strip())
        # 401/403 mean THIS service is misconfigured (registry ceiling), which a
        # pipeline author cannot fix; fail closed and say so in the logs.
        logger.error(
            "Prompt binding check refused for the pipelines-api principal",
            extra={"status_code": response.status_code, "code": code, "detail": message},
        )
        raise CircuitBreakerOpenError("prompts")


_gateway: PromptsGateway | None = None


def get_prompts_gateway() -> PromptsGateway:
    """Per-container singleton (warm reuse)."""
    global _gateway
    if _gateway is None:
        _gateway = PromptsGateway()
    return _gateway


def reset_prompts_gateway() -> None:
    """Test isolation seam."""
    global _gateway
    _gateway = None
