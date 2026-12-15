"""Adapters of the purge worker's ports: the index, Search and the Display bucket."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The caller identity the authorizer resolves to the ``search.saved-matches:write`` ceiling.
SOURCE_SERVICE = "collections-service"


class OpenSearchSubtreeIndex:
    """Descendants of a collection from the collections index: every document whose ``path``
    holds the root's id, in id order, paged with ``search_after`` (a query, never a scan)."""

    def __init__(self, client: Any, index: str) -> None:
        self._client = client
        self._index = index

    def descendant_ids(
        self, tenant_id: str, root_id: str, *, after: str | None, size: int
    ) -> list[str]:
        body: dict[str, Any] = {
            "size": size,
            "_source": False,
            "docvalue_fields": ["collectionId"],
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"tenantId": tenant_id}},
                        {"term": {"path": root_id}},
                    ]
                }
            },
            "sort": [{"collectionId": {"order": "asc"}}],
        }
        if after is not None:
            body["search_after"] = [after]
        response = self._client.search(index=self._index, routing=tenant_id, body=body)
        ids: list[str] = []
        for hit in response.get("hits", {}).get("hits", []):
            values = (hit.get("fields") or {}).get("collectionId") or []
            if values:
                ids.append(str(values[0]))
        return ids


class SearchSavedMatches:
    """Removes a rule's saved match with a signed owner call to Search.

    ``DELETE /search/saved-matches/{ownerRef}`` answers 202 whether or not the saved match
    exists, so a repeat after a failure is safe. The call carries Collections' service identity
    and the tenant in signed headers (``shared_utilities.service_signing``); a 404 is also
    treated as done.
    """

    def __init__(
        self,
        *,
        http_client: Any = None,
        signer: Callable[[str, str, str], dict[str, str]] | None = None,
        base_url: Callable[[], str] | None = None,
        timeout_seconds: int = 15,
    ) -> None:
        self._http = http_client
        self._signer = signer
        self._base_url = base_url
        self._timeout = timeout_seconds

    def _base(self) -> str:
        if self._base_url is not None:
            return self._base_url().rstrip("/")
        from shared_utilities.service_urls import get_base_url

        return get_base_url().rstrip("/")

    def _client(self) -> Any:
        if self._http is None:
            from shared_utilities.http_client import HttpClient, HttpClientConfig, RetryPolicy

            self._http = HttpClient(
                config=HttpClientConfig(
                    service_name="search-service",
                    base_url=self._base(),
                    timeout_seconds=self._timeout,
                    retry_policy=RetryPolicy(
                        max_attempts=3, base_delay_seconds=0.5, max_delay_seconds=4.0
                    ),
                    # The tenant travels in the signed X-Tenant-ID header only.
                    propagate_context=False,
                )
            )
        return self._http

    def _headers(self, url: str, tenant_id: str) -> dict[str, str]:
        if self._signer is not None:
            return self._signer("DELETE", url, tenant_id)
        from shared_utilities.service_signing import signed_platform_headers

        return signed_platform_headers(
            "DELETE", url, headers={"X-Source-Service": SOURCE_SERVICE, "X-Tenant-ID": tenant_id}
        )

    def deregister(self, tenant_id: str, owner_ref: str) -> None:
        from shared_utilities.http_exceptions import HttpNotFoundError
        from shared_utilities.service_urls import ServicePaths

        path = f"{ServicePaths.SEARCH}/saved-matches/{urllib.parse.quote(owner_ref, safe=':')}"
        url = f"{self._base()}{path}"
        try:
            self._client().delete(
                path, headers=self._headers(url, tenant_id), timeout=self._timeout
            )
        except HttpNotFoundError:
            return
