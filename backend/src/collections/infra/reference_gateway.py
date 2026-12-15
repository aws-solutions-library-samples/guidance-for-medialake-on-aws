"""Whether referenced assets and entities exist in a tenant.

Assets answer through ``POST /assets/resolve`` (100 refs per call, shared with the media-type
check, so one call serves both) and entities through ``POST /entities/batch-get`` (100 ids per
call). Both are SigV4-signed as ``collections-service``. Calls go out concurrently, and a call
that fails marks only its own references ``unavailable``: nothing is stored on a guess, and one
failing service never fails the whole batch.

An entity counts as existing when it is ``found``. ``not_found`` and ``no_access`` (a trashed
entity the service may not see) both read as "no such entity", so an id of another tenant gives
the same answer as one that never existed.
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests
from aws_lambda_powertools import Logger
from domain import keys
from domain.models import ItemKind, ItemRef
from domain.ports import REF_FOUND, REF_NOT_FOUND, REF_UNAVAILABLE, RefCheck
from infra.assets_gateway import (
    _DEFAULT_TIMEOUT_SECONDS,
    MAX_PARALLEL_CALLS,
    REFS_PER_CALL,
    SOURCE_SERVICE,
    AssetsMediaTypes,
    Poster,
    _signed_post,
)

from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

#: The ids ``POST /entities/batch-get`` accepts per call.
ENTITIES_PER_CALL = 100


class ReferenceGateway:
    """Implements :class:`domain.ports.ReferenceChecker`."""

    def __init__(
        self,
        assets: AssetsMediaTypes | None = None,
        endpoint: str | None = None,
        *,
        poster: Poster = _signed_post,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._assets = assets or AssetsMediaTypes(endpoint, poster=poster, timeout=timeout)
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._poster = poster
        self._timeout = timeout

    def check(self, tenant_id: str, refs: Sequence[ItemRef]) -> dict[str, RefCheck]:
        asset_ids: list[str] = []
        entity_ids: list[str] = []
        for ref in refs:
            owner_id = keys.owning_id(ref.ref_key)
            if ref.kind is ItemKind.ENTITY:
                entity_ids.append(owner_id)
            else:
                asset_ids.append(owner_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            assets_future = pool.submit(self._assets.existence, tenant_id, asset_ids)
            entities_future = pool.submit(self._entities, tenant_id, entity_ids)
            assets = assets_future.result()
            entities = entities_future.result()
        out: dict[str, RefCheck] = {}
        for ref in refs:
            owner_id = keys.owning_id(ref.ref_key)
            answer = (entities if ref.kind is ItemKind.ENTITY else assets).get(owner_id)
            out[ref.ref_key] = answer or RefCheck(REF_UNAVAILABLE)
        return out

    def _entities(self, tenant_id: str, entity_ids: Sequence[str]) -> dict[str, RefCheck]:
        unique = list(dict.fromkeys(entity_ids))
        if not unique:
            return {}
        if not self._endpoint:
            return {entity_id: RefCheck(REF_UNAVAILABLE) for entity_id in unique}
        chunks = [
            unique[i : i + ENTITIES_PER_CALL] for i in range(0, len(unique), ENTITIES_PER_CALL)
        ]
        with ThreadPoolExecutor(max_workers=min(len(chunks), MAX_PARALLEL_CALLS)) as pool:
            answers = list(pool.map(lambda chunk: self._entity_chunk(tenant_id, chunk), chunks))
        out: dict[str, RefCheck] = {}
        for answer in answers:
            out.update(answer)
        return out

    def _entity_chunk(self, tenant_id: str, chunk: list[str]) -> dict[str, RefCheck]:
        unavailable = {entity_id: RefCheck(REF_UNAVAILABLE) for entity_id in chunk}
        try:
            response = self._poster(
                f"{self._endpoint}/entities/batch-get",
                {"entityIds": chunk},
                {"X-Source-Service": SOURCE_SERVICE, "X-Tenant-ID": tenant_id},
                self._timeout,
            )
        except requests.RequestException as error:
            logger.warning("Entities service unreachable", extra={"error": type(error).__name__})
            return unavailable
        if response.status_code != 200:
            logger.warning("Entities read refused", extra={"status_code": response.status_code})
            return unavailable
        try:
            results: Any = response.json().get("data", {}).get("results", [])
        except ValueError:
            return unavailable
        found: dict[str, str] = {}
        for item in results if isinstance(results, list) else []:
            if isinstance(item, dict) and isinstance(item.get("entityId"), str):
                found[item["entityId"]] = str(item.get("result"))
        out: dict[str, RefCheck] = {}
        for entity_id in chunk:
            result = found.get(entity_id)
            if result is None:
                out[entity_id] = RefCheck(REF_UNAVAILABLE)
            elif result == "found":
                out[entity_id] = RefCheck(REF_FOUND)
            else:
                out[entity_id] = RefCheck(REF_NOT_FOUND)
        return out


__all__ = ["ENTITIES_PER_CALL", "REFS_PER_CALL", "ReferenceGateway"]
