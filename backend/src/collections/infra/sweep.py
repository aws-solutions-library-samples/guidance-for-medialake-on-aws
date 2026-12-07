"""Cross-tenant sweep enumeration — **worker-only**, never reachable from the API.

Scheduled maintenance (dynamic-rule evaluation, purge of expired soft-deletes)
has to cover every tenant, but a bare EventBridge schedule carries no tenant. This
module is the *only* place in the service that reads across tenants, and it is
deliberately structured so that capability cannot leak to a request path:

1. **Separate class, separate module.** ``CollectionsRepository`` stays strictly
   tenant-scoped — every method takes its tenant from the instance. This scanner
   is a different type that is never constructed by ``api/``. A guardrail test
   (``tests/collections/test_sweep_isolation.py``) fails the build if any module
   under ``collections/api/`` imports it.
2. **Tenant comes from the row, never from a caller.** The scanner yields the
   ``tenant_id`` stored on each item, and the worker then builds a normal
   tenant-scoped ``CollectionsRepository`` for that tenant. No caller-supplied
   tenant is ever trusted, and no query spans two tenants.
3. **Read-only and identifier-only.** It returns keys (tenant id, collection id,
   membership type) — never collection metadata, names, member lists or the
   sharing maps. Nothing it returns is shaped for, or reachable by, a client
   response.
4. **No API route, no HTTP surface.** The workers that use it are EventBridge
   targets; they are not wired to API Gateway.

The net effect: the fan-out can enumerate work across tenants, while every read
and write it leads to is still executed inside a single tenant's scope.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")

#: Core-row sort key (mirrors ``CollectionsRepository.CORE_SK``).
CORE_SK = "META#CORE"

_TENANT_PREFIX = "TENANT#"
_COLLECTION_MARKER = "#COLLECTION#"


class SweepTarget:
    """One unit of scheduled work: a single collection in a single tenant."""

    __slots__ = ("collection_id", "membership_type", "status", "tenant_id")

    def __init__(
        self,
        tenant_id: str,
        collection_id: str,
        membership_type: str,
        status: str,
    ) -> None:
        self.tenant_id = tenant_id
        self.collection_id = collection_id
        self.membership_type = membership_type
        self.status = status

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SweepTarget(tenant_id={self.tenant_id!r}, collection_id={self.collection_id!r})"


def _tenant_from_pk(pk: str) -> str:
    """Extract the tenant id from a collection core-row partition key.

    ``TENANT#{tenantId}#COLLECTION#{collectionId}`` → ``{tenantId}``. Returns
    ``""`` for anything that does not match, so a malformed row is skipped rather
    than mis-attributed to another tenant.
    """
    if not pk.startswith(_TENANT_PREFIX) or _COLLECTION_MARKER not in pk:
        return ""
    return pk[len(_TENANT_PREFIX) :].split(_COLLECTION_MARKER, 1)[0]


class CollectionsSweepScanner:
    """Enumerates scheduled-sweep work across every tenant.

    **Do not use from request-handling code.** See the module docstring.
    """

    def __init__(self, table_name: str) -> None:
        self._table = _dynamodb.Table(table_name)

    def iter_collections(
        self, *, page_size: int = 200, max_pages: int = 500
    ) -> Iterator[SweepTarget]:
        """Yield one :class:`SweepTarget` per collection core row.

        Bounded by ``max_pages`` so a single invocation cannot run unbounded; the
        caller decides what to do with an exhausted budget.
        """
        last_key: dict[str, Any] | None = None
        pages = 0
        while pages < max_pages:
            pages += 1
            kwargs: dict[str, Any] = {
                # Identifier-only projection: no names, no metadata, and crucially
                # none of the sharing maps.
                "ProjectionExpression": "PK, tenant_id, collection_id, membership_type, #st",
                "ExpressionAttributeNames": {"#st": "status"},
                "FilterExpression": "SK = :sk",
                "ExpressionAttributeValues": {":sk": CORE_SK},
                "Limit": page_size,
            }
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            page = self._table.scan(**kwargs)

            for item in page.get("Items", []):
                # Prefer the stored tenant_id; fall back to the key so a row
                # written before the attribute existed is still attributed
                # correctly, and skip anything we cannot attribute at all.
                tenant_id = str(item.get("tenant_id") or "") or _tenant_from_pk(
                    str(item.get("PK") or "")
                )
                collection_id = str(item.get("collection_id") or "")
                if not tenant_id or not collection_id:
                    logger.warning("Skipping unattributable collection row")
                    continue
                yield SweepTarget(
                    tenant_id=tenant_id,
                    collection_id=collection_id,
                    membership_type=str(item.get("membership_type") or "manual"),
                    status=str(item.get("status") or "active"),
                )

            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                return
        logger.warning(
            "Sweep page budget exhausted — remaining collections deferred to the "
            "next scheduled run",
            extra={"max_pages": max_pages},
        )

    def iter_tenants(self, **kwargs: Any) -> Iterator[str]:
        """Distinct tenant ids that own at least one collection.

        Derived from the service's own data rather than a tenant registry, so the
        sweep needs no cross-domain dependency and no tenant-enumeration
        privilege outside this service.
        """
        seen: set[str] = set()
        for target in self.iter_collections(**kwargs):
            if target.tenant_id not in seen:
                seen.add(target.tenant_id)
                yield target.tenant_id
