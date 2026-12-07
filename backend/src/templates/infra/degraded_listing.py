"""The one declared degraded path: base-table listing when the projection is down.

The product promises a usable listing during a search outage, and is explicit that
degradation may reduce **features**, never **visibility scope**. So this path:

* performs the **same three-partition union** as the primary path
  (``SYSTEM ∪ PLATFORM ∪ TENANT#{caller}``) — a ``SYSTEM``-only fallback would
  quietly narrow what a tenant can see, which is a correctness bug dressed as a
  degradation;
* enforces the **same availability specification**, evaluated with the
  ``browse`` verb, so a hidden or excluded entry stays hidden;
* withdraws free-text, facets and facet counts, and **says so** in the response;
* orders **sort-key lexicographically within kind** rather than by publish date,
  because the partition model leaves no index that supports date ordering — and **declares that
  ordering** rather than letting the UI assume the usual one;
* declares any partition leg it could not serve, instead of returning a quietly
  narrower set.

This is deliberately the *only* fallback in the service. Store routing is
otherwise static per endpoint; the risk of per-endpoint improvisation is excluded
by keeping this path singular and named.

"""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger
from domain.availability import (
    EntryState,
    RequestEnv,
    entry_state_from_root,
    evaluate,
)
from domain.partitions import (
    PLATFORM_TENANT_ID,
    SYSTEM_TENANT_ID,
    tenant_from_pk,
)

logger = Logger(child=True)

__all__ = [
    "DEGRADED_ORDERING",
    "WITHDRAWN_FEATURES",
    "DegradedPage",
    "list_degraded",
    "list_degraded_multi",
]

#: Named so the API response and the UI banner cannot disagree about what was lost.
#: ``total_count`` is withdrawn because a base-table union cannot answer "how many
#: match" without draining every leg — and a page count presented as a total would
#: be a quiet lie about the size of the catalog.
WITHDRAWN_FEATURES: tuple[str, ...] = (
    "free_text_search",
    "facets",
    "facet_counts",
    "total_count",
)

#: The ordering actually delivered — not publish date. Declared, never assumed.
DEGRADED_ORDERING = "sort_key_lexicographic"

#: doc_type → (sort-key prefix, entity_type discriminator)
_ROOT_SHAPES: dict[str, tuple[str, str]] = {
    "package": ("PACKAGE#", "Package"),
    "resource": ("RESOURCE#", "StandaloneResourceRoot"),
    "internal_template": ("TEMPLATE#", "InternalTemplate"),
}


@dataclass
class DegradedPage:
    """A degraded listing page plus an honest account of what it is missing."""

    items: list[dict[str, Any]] = field(default_factory=list)
    cursor: str | None = None
    #: Partitions that could not be read. Non-empty means the set IS narrower,
    #: and the response says which scope is absent rather than hiding it.
    omitted_partitions: list[str] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "degraded": True,
            "withdrawn": list(WITHDRAWN_FEATURES),
            "ordering": DEGRADED_ORDERING,
            "omittedPartitions": list(self.omitted_partitions),
        }


def _partitions_for(doc_type: str, tenant_id: str) -> list[str]:
    """The legs to read.

    External catalog content is shipped, so it lives only in ``SYSTEM``. Internal
    templates use the full union — the same one the primary path queries.
    """
    if doc_type == "internal_template":
        legs = [SYSTEM_TENANT_ID, PLATFORM_TENANT_ID]
        if tenant_id and tenant_id not in legs:
            legs.append(tenant_id)
        return legs
    return [SYSTEM_TENANT_ID]


def _encode_cursor(per_leg: dict[str, str]) -> str | None:
    """One opaque cursor carrying one ``LastEvaluatedKey`` per leg."""
    if not per_leg:
        return None
    return base64.urlsafe_b64encode(json.dumps(per_leg, sort_keys=True).encode()).decode()


def _decode_cursor(cursor: str | None) -> dict[str, str]:
    if not cursor:
        return {}
    try:
        decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        return decoded if isinstance(decoded, dict) else {}
    except Exception:  # noqa: BLE001 — a malformed cursor restarts, never 500s
        logger.warning("Discarding malformed degraded cursor")
        return {}


def _entry_state(item: dict[str, Any], doc_type: str) -> EntryState:
    """Availability facts for a raw item.

    Internal templates carry no per-tenant targeting — their reach is the
    partition — so they are admitted as-is and the partition union is what scopes
    them. External entries go through the full specification.
    """
    if doc_type == "internal_template":
        return EntryState()
    return entry_state_from_root(_Attrs(item))


class _Attrs:
    """Adapt a raw DynamoDB item to the attribute access the adapter expects."""

    def __init__(self, item: dict[str, Any]) -> None:
        self._item = item

    def __getattr__(self, name: str) -> Any:
        if name == "tenant_availability":
            raw = self._item.get("tenant_availability") or {}
            return _Targeting(raw) if raw else None
        return self._item.get(name)


class _Targeting:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.mode = raw.get("mode", "all_tenants")
        self.tenant_ids = raw.get("tenant_ids") or []


def list_degraded(
    repo: Any,
    *,
    doc_type: str,
    tenant_id: str,
    page_size: int,
    cursor: str | None = None,
) -> DegradedPage:
    """List one catalog doc type from the base table, enforcing visibility."""
    return list_degraded_multi(
        repo,
        doc_types=(doc_type,),
        tenant_id=tenant_id,
        page_size=page_size,
        cursor=cursor,
    )


def list_degraded_multi(
    repo: Any,
    *,
    doc_types: Sequence[str],
    tenant_id: str,
    page_size: int,
    cursor: str | None = None,
) -> DegradedPage:
    """List one or more catalog doc types from the base table, enforcing visibility.

    The primary path serves packages and standalone resources as one list,
    so the fallback has to as well: a degradation that silently drops half the
    catalog's content types is a visibility reduction, which the product forbids —
    degradation costs features, never scope.

    Each (doc type, partition) pair is one leg with its own continuation key, all
    carried in the single opaque cursor.
    """
    if not doc_types:
        raise ValueError("a degraded listing must name at least one doc_type")
    unknown = [d for d in doc_types if d not in _ROOT_SHAPES]
    if unknown:
        raise ValueError(f"no degraded listing for doc_type {unknown[0]!r}")

    resume = _decode_cursor(cursor)
    # A cursor that failed to decode must restart the listing, not suppress it.
    # Keying "is this a resume?" off the raw cursor string instead made a
    # malformed cursor skip every leg and return an empty page — an outage inside
    # an outage.
    resuming = bool(resume)
    env = RequestEnv(tenant_id=tenant_id)

    collected: list[dict[str, Any]] = []
    next_per_leg: dict[str, str] = {}
    omitted: list[str] = []
    all_leg_keys: list[str] = []

    for doc_type in doc_types:
        sk_prefix, entity_type = _ROOT_SHAPES[doc_type]
        for partition in _partitions_for(doc_type, tenant_id):
            leg_key = f"{doc_type}:{partition}"
            all_leg_keys.append(leg_key)
            # A leg already exhausted on a previous page contributes nothing further.
            if resuming and leg_key not in resume:
                continue
            try:
                items, leg_cursor = repo.list_roots_in_partition(
                    partition,
                    sk_prefix=sk_prefix,
                    entity_type=entity_type,
                    limit=page_size,
                    cursor=resume.get(leg_key),
                )
            except Exception:  # noqa: BLE001 — one bad leg must not fail the whole page
                logger.exception(
                    "Degraded listing leg failed", extra={"partition": partition, "doc": doc_type}
                )
                # Reported by partition: the omission a tenant cares about is
                # "whose content is missing", not which sort-key prefix failed.
                if partition not in omitted:
                    omitted.append(partition)
                continue

            for item in items:
                if not evaluate("browse", _entry_state(item, doc_type), env).visible:
                    continue
                if item.get("is_deleted"):
                    continue
                collected.append(_to_listing_item(item, doc_type))
            if leg_cursor:
                next_per_leg[leg_key] = leg_cursor

    # Sort-key lexicographic within kind, merged across legs. Declared, not implied.
    collected.sort(key=lambda i: (str(i.get("kind") or ""), str(i.get("_sk") or "")))
    for item in collected:
        item.pop("_sk", None)

    page = collected[:page_size]
    if len(collected) > page_size:
        # More merged rows than one page: keep the leg cursors so the next call
        # resumes rather than silently dropping the overflow.
        next_per_leg = next_per_leg or {all_leg_keys[0]: ""}

    return DegradedPage(
        items=page,
        cursor=_encode_cursor(next_per_leg),
        omitted_partitions=omitted,
    )


def _to_listing_item(item: dict[str, Any], doc_type: str) -> dict[str, Any]:
    """Shape a raw item into the same envelope shape browse returns.

    Feature-reduced, not shape-changed: the UI renders one row component either
    way, so a degraded page must not require a second renderer.
    """
    kind = item.get("kind") or item.get("domain") or ""
    return {
        "doc_type": doc_type,
        "package_id": item.get("package_id"),
        "standalone_resource_id": item.get("standalone_resource_id"),
        "template_id": item.get("template_id"),
        "name": item.get("name", ""),
        "description": item.get("description", ""),
        "category": item.get("category", ""),
        "tags": item.get("tags") or [],
        "kind": [kind] if isinstance(kind, str) and kind else list(kind or []),
        "origin": item.get("origin", "external"),
        "latest_release_version": item.get("latest_release_version"),
        "current_version": item.get("current_version"),
        "tenant_id": tenant_from_pk(item.get("PK")),
        "_sk": item.get("SK", ""),
    }
