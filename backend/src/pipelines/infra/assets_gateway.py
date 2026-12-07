"""Asset Service gateway — launch-time subject verification.

``POST /pipelines/run-groups`` used to trust the Bin: a subject's ``assetType`` came
from the client and nothing checked the asset existed, so a direct call naming an id
that does not exist (or belongs to another tenant) was accepted with 201 and failed a
minute later at the first node (``source-media-info`` could not resolve its subject).
Found live in a dev account.

This gateway asks the Assets service, through its batch reference resolver
(``POST /assets/resolve`` with ``refs``, IAM SigV4 as ``SERVICE#pipelines-api``, capability
``assets:read``), which of the launch's asset-bearing references exist in the caller's
tenant and what type they are. The route refuses the launch for a reference that does
not resolve and uses the resolved type — not the client's — for the eligibility check.

Fail-closed: an unreachable or erroring Assets service raises
:class:`~shared_utilities.exceptions.CircuitBreakerOpenError` (503). Letting a launch
through unverified would reinstate the behaviour this exists to remove.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import botocore.session
import requests
from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

__all__ = [
    "AssetsGateway",
    "ResolvedSubject",
    "get_assets_gateway",
    "reset_assets_gateway",
]

#: Must match the registry key in ``infra/stacks/api_stack.py::_seed_service_registry``.
_SOURCE_SERVICE = "pipelines-api"
_DEFAULT_TIMEOUT_SECONDS = 5.0
_TRANSIENT = frozenset({408, 425, 429, 500, 502, 503, 504})
#: The resolver's own per-request ceiling (``MAX_RESOLVE_REFS``); larger launches are chunked.
_REFS_PER_CALL = 100


@dataclass(frozen=True)
class ResolvedSubject:
    """What the Assets service says about one reference."""

    #: ``resolved`` | ``no_match`` | ``denied`` | ``invalid`` | ``unsupported`` | ``error``
    decision: str
    #: The asset's type as the service knows it (``video``, ``image``…), when resolved.
    asset_type: str | None = None
    reason: str | None = None

    @property
    def exists(self) -> bool:
        return self.decision == "resolved"


def _signed_post(
    url: str, body: dict[str, Any], headers: dict[str, str], timeout: float
) -> requests.Response:
    payload = json.dumps(body)
    request_headers = {"Content-Type": "application/json", **headers}
    credentials = botocore.session.Session().get_credentials()
    region = os.environ.get("AWS_REGION", "us-east-1")
    aws_request = AWSRequest(method="POST", url=url, data=payload, headers=request_headers)
    # The custom-authorized API verifies the identity proof, not SigV4 alone.
    sign_platform_request(
        aws_request, credentials=credentials.get_frozen_credentials(), region=region
    )
    return requests.post(url, headers=dict(aws_request.headers), data=payload, timeout=timeout)


class AssetsGateway:
    """Resolves platform references against the Assets service."""

    def __init__(self, endpoint: str | None = None, timeout: float = _DEFAULT_TIMEOUT_SECONDS):
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._timeout = timeout

    def resolve_refs(self, tenant_id: str, refs: list[dict[str, Any]]) -> list[ResolvedSubject]:
        """One :class:`ResolvedSubject` per ``ref``, in order. Raises on an outage.

        ``refs`` are platform ``Ref`` wire forms (``{"kind": "asset", "assetId": …}``, or
        an ``asset_segment`` with its ``extent``). Entity refs come back ``unsupported``:
        the Assets service does not know them, and the caller decides what that means.
        """
        if not refs:
            return []
        if not self._endpoint:
            raise CircuitBreakerOpenError("assets")
        out: list[ResolvedSubject] = []
        for start in range(0, len(refs), _REFS_PER_CALL):
            out.extend(self._resolve_chunk(tenant_id, refs[start : start + _REFS_PER_CALL]))
        return out

    def _resolve_chunk(self, tenant_id: str, refs: list[dict[str, Any]]) -> list[ResolvedSubject]:
        url = f"{self._endpoint}/assets/resolve"
        try:
            response = _signed_post(
                url,
                {"refs": refs, "include": ["display"]},
                {"X-Source-Service": _SOURCE_SERVICE, "X-Tenant-ID": tenant_id},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            logger.warning("Assets service unreachable", extra={"error": str(exc)})
            raise CircuitBreakerOpenError("assets") from exc
        if response.status_code in _TRANSIENT or response.status_code >= 500:
            logger.warning(
                "Assets service failed the resolve", extra={"status_code": response.status_code}
            )
            raise CircuitBreakerOpenError("assets")
        if response.status_code not in (200, 207):
            # 4xx here is OUR request being wrong (a malformed ref list, a lost capability):
            # not a statement about the assets, so it cannot become "they do not exist".
            logger.error("Assets resolve refused", extra={"status_code": response.status_code})
            raise CircuitBreakerOpenError("assets")
        try:
            results = response.json().get("data", {}).get("results", [])
        except ValueError as exc:
            raise CircuitBreakerOpenError("assets") from exc
        if len(results) != len(refs):
            logger.error(
                "Assets resolve answered a different number of refs",
                extra={"sent": len(refs), "received": len(results)},
            )
            raise CircuitBreakerOpenError("assets")
        return [_as_resolved(item) for item in results]


def _as_resolved(item: dict[str, Any]) -> ResolvedSubject:
    decision = str(item.get("decision") or "error")
    asset = item.get("asset") if isinstance(item.get("asset"), dict) else {}
    raw_type = asset.get("type") if asset else None
    error = item.get("error") if isinstance(item.get("error"), dict) else {}
    return ResolvedSubject(
        decision=decision,
        asset_type=str(raw_type).strip().lower()
        if isinstance(raw_type, str) and raw_type
        else None,
        reason=str(error.get("reason")) if error.get("reason") else None,
    )


_gateway: AssetsGateway | None = None


def get_assets_gateway() -> AssetsGateway:
    """Per-container singleton (warm reuse)."""
    global _gateway
    if _gateway is None:
        _gateway = AssetsGateway()
    return _gateway


def reset_assets_gateway() -> None:
    """Test isolation seam."""
    global _gateway
    _gateway = None
