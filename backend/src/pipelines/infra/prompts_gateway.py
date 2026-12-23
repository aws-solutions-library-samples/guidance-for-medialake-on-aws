"""Prompt Service gateway — binding validation and the binding rows (prompts v3).

Calls ``POST /prompts/{ref}/bindings/validate`` — the Prompt Service's PUBLIC,
``prompts:read``-gated route — as the ``pipelines-api`` service principal over
SigV4 through the universal authorizer, ON THE SAVING USER'S BEHALF (signed
``X-On-Behalf-Of-User`` and ``-Permissions``). When the pipeline id is
known the same call writes the ``BINDING#`` row synchronously; a delete
calls ``POST /prompts/{ref}/bindings/remove``. There is no internal API surface;
the canvas calls the same route as the user.

Fail-closed contract: an unreachable Prompt Service raises
:class:`shared_utilities.exceptions.CircuitBreakerOpenError`, so a save that
cannot have its bindings checked is refused with 503 rather than silently
accepted. A ``404`` is a *verdict* (the prompt does not exist here), not an outage.

"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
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

__all__ = [
    "Actor",
    "BindingContext",
    "PromptsGateway",
    "get_prompts_gateway",
    "reset_prompts_gateway",
]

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


@dataclass(frozen=True)
class Actor:
    """The person a binding call is made for; the Prompts service checks THEIR permission."""

    user_id: str = ""
    permissions: tuple[str, ...] = ()

    def headers(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if self.user_id:
            out["X-On-Behalf-Of-User"] = self.user_id
            if self.permissions:
                out["X-On-Behalf-Of-Permissions"] = ",".join(self.permissions)
        return out


@dataclass(frozen=True)
class BindingContext:
    """The pipeline and node a binding row is written for."""

    pipeline_id: str
    pipeline_name: str = ""


class PromptsGateway:
    """Asks the Prompt Service whether a node's binding fits the prompt, and records it."""

    def __init__(self, endpoint: str | None = None, timeout: float = _DEFAULT_TIMEOUT_SECONDS):
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._timeout = timeout

    def _headers(self, tenant_id: str, actor: Actor | None) -> dict[str, str]:
        return {
            "X-Source-Service": _SOURCE_SERVICE,
            "X-Tenant-ID": tenant_id,
            **((actor or Actor()).headers()),
        }

    def validate_binding(
        self,
        tenant_id: str,
        binding: PromptBinding,
        *,
        actor: Actor | None = None,
        context: BindingContext | None = None,
    ) -> BindingVerdict:
        """The Prompt Service's verdict on one binding. Raises on an outage.

        With ``context`` the Prompt Service writes the ``BINDING#`` row in the same call.
        """
        if not self._endpoint:
            raise CircuitBreakerOpenError("prompts")
        ref = binding.prompt_ref or "inline"
        url = f"{self._endpoint}/prompts/{quote(ref, safe='')}/bindings/validate"
        body: dict[str, Any] = {"variableNames": list(binding.variable_names)}
        if binding.range:
            body["range"] = binding.range
        elif binding.label:
            body["label"] = binding.label
        elif binding.version:
            body["version"] = binding.version
        if binding.model:
            # Sent as the node carries it; the Prompt Service normalises the shapes.
            body["model"] = binding.model if isinstance(binding.model, str) else dict(binding.model)
        if context is not None and binding.inline is None:
            body["binding"] = {
                "pipelineId": context.pipeline_id,
                "nodeId": binding.instance_id,
                "pipelineName": context.pipeline_name,
                "promptRef": binding.prompt_ref,
            }
        try:
            response = _signed_post(url, body, self._headers(tenant_id, actor), self._timeout)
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
            fit = data.get("fit") if isinstance(data.get("fit"), dict) else {}
            return BindingVerdict(
                found=True,
                unknown_variables=tuple(data.get("unknownVariables") or ()),
                missing_required_variables=tuple(data.get("missingRequiredVariables") or ()),
                resolved_against=str(data.get("resolvedAgainst") or "version"),
                resolved_version=data.get("version"),
                declared_variables=tuple(
                    v.get("name", "")
                    for v in data.get("variables") or ()
                    if isinstance(v, dict) and "." not in str(v.get("name", ""))
                ),
                fit_verdict=fit.get("verdict") if fit else None,
                fit_reason=str(fit.get("reason") or "") if fit else "",
                update_available=bool(data.get("updateAvailable")),
            )

        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        code = str(error.get("code") or f"http_{response.status_code}")
        message = str(error.get("message") or "")
        # 404 is the one "does not resolve here" answer (PROMPTS-001 not found,
        # PROMPTS-033 label missing, PROMPTS-038 no matching version); 409 covers
        # archived (PROMPTS-009) and ambiguous slug (PROMPTS-028). All are the author's
        # to fix, so all are a verdict.
        if response.status_code in {404, 409}:
            return BindingVerdict(found=False, detail=f"{code} {message}".strip())
        # A 400/422 is the request or the binding being invalid, not a missing prompt:
        # carry the upstream message so the author sees what to change.
        if response.status_code in {400, 422}:
            return BindingVerdict(found=True, invalid=True, detail=f"{code} {message}".strip())
        # 401/403 mean THIS service is misconfigured (registry ceiling) or the actor
        # lacks prompts:read, which a pipeline author cannot fix here; fail closed.
        logger.error(
            "Prompt binding check refused for the pipelines-api principal",
            extra={"status_code": response.status_code, "code": code, "detail": message},
        )
        raise CircuitBreakerOpenError("prompts")

    def remove_bindings(self, tenant_id: str, prompt_ref: str, pipeline_id: str) -> int:
        """Drop the pipeline's rows on one prompt (a delete was accepted).

        Best effort: a failure is logged, never raised — the bindings-projection
        worker reconciles from ``PipelinePromptBindingsChanged``.
        """
        if not self._endpoint:
            return 0
        url = f"{self._endpoint}/prompts/{quote(prompt_ref, safe='')}/bindings/remove"
        try:
            response = _signed_post(
                url, {"pipelineId": pipeline_id}, self._headers(tenant_id, None), self._timeout
            )
            if response.status_code == 200:
                payload = json.loads(response.text) if response.text else {}
                return int((payload.get("data") or {}).get("removed") or 0)
            logger.warning(
                "Prompt binding removal refused",
                extra={"status_code": response.status_code, "prompt_ref": prompt_ref},
            )
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Prompt binding removal failed", extra={"error": str(exc)})
        return 0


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
