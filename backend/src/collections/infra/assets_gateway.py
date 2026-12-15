"""Media types of assets, from the Assets batch resolve route.

``POST /assets/resolve`` with ``refs`` answers up to 100 references per call (T1.11) with a
display projection that carries the asset's type. The call is SigV4-signed as
``collections-service`` (registry ceiling ``assets:read``), like the Pipelines gateway it follows.

Fail closed: an unreachable or erroring Assets service raises. An add is never allowed on a
guess about an asset's media type.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests
from aws_lambda_powertools import Logger
from domain.ports import REF_FOUND, REF_NOT_FOUND, REF_UNAVAILABLE, RefCheck

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

#: Must match the registry key in ``infra/stacks/api_stack.py::_seed_service_registry``.
SOURCE_SERVICE = "collections-service"
#: The resolver's per-request ceiling (``MAX_RESOLVE_REFS`` in the Assets resolve route).
REFS_PER_CALL = 100
_DEFAULT_TIMEOUT_SECONDS = 8.0
#: Calls to one service made at the same time (250 items are 3 calls).
MAX_PARALLEL_CALLS = 4

#: ``(url, body, headers, timeout) -> response``. Tests replace it.
Poster = Callable[[str, dict[str, Any], dict[str, str], float], requests.Response]


def _signed_post(
    url: str, body: dict[str, Any], headers: dict[str, str], timeout: float
) -> requests.Response:
    import botocore.session
    from botocore.awsrequest import AWSRequest

    from shared_utilities.service_signing import sign_platform_request

    payload = json.dumps(body)
    request = AWSRequest(
        method="POST",
        url=url,
        data=payload,
        headers={"Content-Type": "application/json", **headers},
    )
    credentials = botocore.session.Session().get_credentials()
    sign_platform_request(
        request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    return requests.post(url, headers=dict(request.headers), data=payload, timeout=timeout)


class AssetsMediaTypes:
    """Implements :class:`domain.ports.MediaTypeResolver`."""

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        poster: Poster = _signed_post,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._poster = poster
        self._timeout = timeout

    def media_types(self, tenant_id: str, asset_ids: Sequence[str]) -> dict[str, str | None]:
        unique = list(dict.fromkeys(asset_ids))
        if not unique:
            return {}
        if not self._endpoint:
            raise CircuitBreakerOpenError("assets")
        out: dict[str, str | None] = {}
        for start in range(0, len(unique), REFS_PER_CALL):
            chunk = unique[start : start + REFS_PER_CALL]
            out.update(zip(chunk, self._resolve(tenant_id, chunk), strict=True))
        return out

    def existence(self, tenant_id: str, asset_ids: Sequence[str]) -> dict[str, RefCheck]:
        """Whether each asset exists in the tenant, and its media type when it does.

        Chunks of 100 go out concurrently. A chunk that cannot be answered marks only its own
        assets ``unavailable``; this method never raises, so one failing call never fails a batch.
        """
        unique = list(dict.fromkeys(asset_ids))
        if not unique:
            return {}
        if not self._endpoint:
            return {asset_id: RefCheck(REF_UNAVAILABLE) for asset_id in unique}
        chunks = [unique[i : i + REFS_PER_CALL] for i in range(0, len(unique), REFS_PER_CALL)]

        def one(chunk: list[str]) -> list[RefCheck]:
            try:
                return self._classify(self._results(tenant_id, chunk), len(chunk))
            except CircuitBreakerOpenError:
                return [RefCheck(REF_UNAVAILABLE)] * len(chunk)

        with ThreadPoolExecutor(max_workers=min(len(chunks), MAX_PARALLEL_CALLS)) as pool:
            answers = list(pool.map(one, chunks))
        out: dict[str, RefCheck] = {}
        for chunk, answer in zip(chunks, answers, strict=True):
            out.update(zip(chunk, answer, strict=True))
        return out

    @staticmethod
    def _classify(results: list[Any], expected: int) -> list[RefCheck]:
        checks: list[RefCheck] = []
        for item in results[:expected]:
            decision = item.get("decision") if isinstance(item, dict) else None
            asset = item.get("asset") if isinstance(item, dict) else None
            raw = asset.get("type") if isinstance(asset, dict) else None
            if decision == "resolved":
                media = raw.strip().lower() if isinstance(raw, str) and raw.strip() else None
                checks.append(RefCheck(REF_FOUND, media))
            elif decision == "error":
                checks.append(RefCheck(REF_UNAVAILABLE))
            else:
                # no_match, denied, invalid and unsupported all read as "no such asset here":
                # an asset of another tenant answers exactly like one that never existed.
                checks.append(RefCheck(REF_NOT_FOUND))
        return checks

    def _resolve(self, tenant_id: str, asset_ids: list[str]) -> list[str | None]:
        results = self._results(tenant_id, asset_ids)
        types: list[str | None] = []
        for item in results:
            asset = item.get("asset") if isinstance(item, dict) else None
            raw = asset.get("type") if isinstance(asset, dict) else None
            if item.get("decision") == "resolved" and isinstance(raw, str) and raw.strip():
                types.append(raw.strip().lower())
            else:
                types.append(None)
        return types

    def _results(self, tenant_id: str, asset_ids: list[str]) -> list[Any]:
        refs = [{"kind": "asset", "assetId": asset_id} for asset_id in asset_ids]
        try:
            response = self._poster(
                f"{self._endpoint}/assets/resolve",
                {"refs": refs, "include": ["display"]},
                {"X-Source-Service": SOURCE_SERVICE, "X-Tenant-ID": tenant_id},
                self._timeout,
            )
        except requests.RequestException as error:
            logger.warning("Assets service unreachable", extra={"error": type(error).__name__})
            raise CircuitBreakerOpenError("assets") from error
        if response.status_code not in (200, 207):
            logger.warning("Assets resolve refused", extra={"status_code": response.status_code})
            raise CircuitBreakerOpenError("assets")
        try:
            results = response.json().get("data", {}).get("results", [])
        except ValueError as error:
            raise CircuitBreakerOpenError("assets") from error
        if len(results) != len(refs):
            logger.error(
                "Assets resolve answered a different number of refs",
                extra={"sent": len(refs), "received": len(results)},
            )
            raise CircuitBreakerOpenError("assets")
        return results
