"""The percolator index of saved matches: one per tenant, owned by Search.

``saved-matches_{tenant}`` holds one document per saved match, whose ``query`` field is the
compiled rule. A percolate query against it answers which saved matches a content document
satisfies. The index is Search's own: Indexes owns the content families and never sees it.

**Mapping and name:** ``saved_match_mapping`` (the union of the assets and entities baselines
plus the percolator fields). This module makes the OpenSearch calls.

**Tenant isolation.** The index name carries the tenant (``content_indexes.assert_tenant``
refuses anything outside the tenant id grammar, so one tenant's name is never a prefix of
another's), every document carries ``tenant_id``, and the FGAC roles hold ``saved-matches_*``
only.

**Registration** is idempotent and ordered by ``saved_match_version`` (external-gte
versioning): a replayed stream record or a re-registration of the same version succeeds, and a
lower version never overwrites a higher one. Re-registration skips a document whose
``registration_hash`` already equals the hash of the current query and mapping, so the sweep that
runs after every reconcile writes nothing when nothing changed.

The index is created at runtime and lives inside the domain, which deletes it with the domain, so
it is not recorded in the runtime resource registry (the guardrail's category 2).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from domain.saved_match import SavedMatchRecord, percolator_document
from infra.saved_match_mapping import (
    PERCOLATOR_FIELDS,
    index_body,
    index_name,
    mapping_signature,
)

from shared_utilities.exceptions import MediaLakeError

logger = Logger(child=True)

__all__ = [
    "PERCOLATOR_FIELDS",
    "PercolatorIndexMissing",
    "ReregistrationFailed",
    "deregister",
    "ensure_index",
    "index_exists",
    "index_body",
    "index_name",
    "mapping_signature",
    "now_iso",
    "percolate",
    "register",
    "reregister",
]

#: Percolator documents a tenant may hold are bounded by the saved-match limit; this only caps
#: the page one search reads and is far above any limit.
_MAX_HITS = 10_000


class ReregistrationFailed(MediaLakeError):
    """Some saved matches could not be re-registered; the rest were. Retryable."""

    def __init__(self, failed: list[str]) -> None:
        super().__init__(
            f"{len(failed)} saved match(es) could not be re-registered",
            error_code="SAVED_MATCH_REREGISTRATION_FAILED",
            status_code=500,
            details={"ownerRefs": failed[:20]},
        )


class PercolatorIndexMissing(MediaLakeError):
    """The tenant's percolator index does not exist: no saved match has been registered yet."""

    def __init__(self, tenant_id: str) -> None:
        super().__init__(
            "The tenant has no percolator index yet",
            error_code="SAVED_MATCH_INDEX_MISSING",
            status_code=404,
            details={"tenantId": tenant_id},
        )


def _status(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def ensure_index(client: Any, tenant_id: str) -> str:
    """Create the tenant's index with the union mapping, or add any new field to it.

    The index is created first and an "already exists" answer falls through to ``put_mapping``;
    there is no ``HEAD`` existence probe. The registrar's FGAC role holds ``create_index``,
    ``write`` and ``read``, none of which carries ``indices:admin/exists``, so a ``HEAD`` on the
    index is answered 403 and the index was never built.

    ``put_mapping`` only adds fields, so a baseline that gained a field reaches an existing
    index; a changed type or analyzer cannot be applied in place and fails the call loudly.
    """
    name = index_name(tenant_id)
    try:
        client.indices.create(index=name, body=index_body())
        return name
    except Exception as exc:  # noqa: BLE001 - only an existing index is expected
        if "resource_already_exists" not in str(exc):
            raise
    client.indices.put_mapping(index=name, body=index_body()["mappings"])
    return name


def index_exists(client: Any, tenant_id: str) -> bool:
    """Whether the tenant's percolator index exists, answered with a read (no ``HEAD``).

    A zero-size search needs only the ``read`` permission every Search role on this index holds;
    a missing index answers 404.
    """
    try:
        client.search(index=index_name(tenant_id), body={"size": 0})
    except Exception as exc:  # noqa: BLE001
        if _status(exc) == 404:
            return False
        raise
    return True


def now_iso() -> str:
    """An ISO instant in the one format ``registered_at`` and a snapshot are compared in."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _document(record: SavedMatchRecord, document: Any, now: str) -> dict[str, Any]:
    return percolator_document(record, document, now, mapping_signature())


def register(client: Any, record: SavedMatchRecord, document: Any) -> bool:
    """Store the saved match's percolator document. ``False`` when a newer version holds it."""
    name = ensure_index(client, record.tenant_id)
    try:
        client.index(
            index=name,
            id=record.saved_match_id,
            body=_document(record, document, now_iso()),
            version=record.saved_match_version,
            version_type="external_gte",
        )
    except Exception as exc:  # noqa: BLE001
        if _status(exc) == 409:
            logger.info(
                "A newer saved match version is already registered",
                extra={"saved_match_id": record.saved_match_id},
            )
            return False
        raise
    return True


def deregister(client: Any, tenant_id: str, saved_match_id: str, version: int) -> bool:
    """Remove a saved match. ``False`` when it was not there or a newer version holds it."""
    try:
        client.delete(
            index=index_name(tenant_id),
            id=saved_match_id,
            version=version,
            version_type="external_gte",
        )
    except Exception as exc:  # noqa: BLE001
        if _status(exc) in (404, 409):
            return False
        raise
    return True


def percolate(client: Any, tenant_id: str, kind: str, document: dict[str, Any]) -> list[dict]:
    """The saved matches of ``tenant_id`` that ``document`` satisfies.

    Only saved matches whose target equals ``kind`` are evaluated (the filter on
    ``saved_match_target``, and again inside every stored query). Each answer is
    ``{"saved_match_id", "owner_ref", "saved_match_version"}`` of one registered saved match.

    The document is percolated as stored in the content index. A missing percolator index is
    not an empty answer: ``PercolatorIndexMissing`` is raised, so an evaluation is never
    recorded against an index that has not been built yet. Any other error propagates as is.

    Raises:
        PercolatorIndexMissing: the tenant's index does not exist (OpenSearch answered 404).
    """
    try:
        response = client.search(
            index=index_name(tenant_id),
            body={
                "size": _MAX_HITS,
                "track_total_hits": False,
                "_source": ["saved_match_id", "owner_ref", "saved_match_version"],
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenant_id": tenant_id}},
                            {"term": {"saved_match_target": kind}},
                        ],
                        "must": [{"percolate": {"field": "query", "document": document}}],
                    }
                },
            },
        )
    except Exception as exc:  # noqa: BLE001
        if _status(exc) == 404:
            raise PercolatorIndexMissing(tenant_id) from exc
        raise
    matches = []
    for hit in response["hits"]["hits"]:
        source = hit.get("_source") or {}
        matches.append(
            {
                "saved_match_id": str(source.get("saved_match_id") or hit["_id"]),
                "owner_ref": str(source["owner_ref"]),
                "saved_match_version": int(source["saved_match_version"]),
            }
        )
    return matches


def _registered(client: Any, tenant_id: str) -> dict[str, dict[str, Any]]:
    """``{id: {registration_hash, registered_at}}`` of every percolator document of the tenant."""
    response = client.search(
        index=index_name(tenant_id),
        body={
            "size": _MAX_HITS,
            "_source": ["registration_hash", "registered_at"],
            "query": {"term": {"tenant_id": tenant_id}},
        },
    )
    return {hit["_id"]: hit.get("_source") or {} for hit in response["hits"]["hits"]}


def reregister(
    client: Any,
    tenant_id: str,
    records: Iterable[tuple[SavedMatchRecord, Any]],
    *,
    snapshot_at: str,
) -> dict[str, int]:
    """Bring the tenant's percolator index in line with ``records`` under the current mapping.

    ``records`` are ``(record, validated rule document)`` pairs read from the table at
    ``snapshot_at`` (an ISO instant taken before the read). For each one the stored query is
    rebuilt and written unless the document already carries the same ``registration_hash``.
    A percolator document with no record is removed, but only when it was registered before
    ``snapshot_at``: a newer one belongs to a registration the snapshot could not see.

    Returns the counts ``registered``, ``unchanged`` and ``removed``.

    Raises:
        ReregistrationFailed: after attempting every record, if any write failed.
    """
    name = ensure_index(client, tenant_id)
    existing = _registered(client, tenant_id)
    wanted: set[str] = set()
    counts = {"registered": 0, "unchanged": 0, "removed": 0}
    failed: list[str] = []
    for record, document in records:
        wanted.add(record.saved_match_id)
        built = _document(record, document, now_iso())
        current = existing.get(record.saved_match_id)
        if current is not None and current.get("registration_hash") == built["registration_hash"]:
            counts["unchanged"] += 1
            continue
        try:
            client.index(
                index=name,
                id=record.saved_match_id,
                body=built,
                version=record.saved_match_version,
                version_type="external_gte",
            )
            counts["registered"] += 1
        except Exception as exc:  # noqa: BLE001
            if _status(exc) == 409:
                counts["unchanged"] += 1
                continue
            logger.exception(
                "Saved match re-registration failed",
                extra={"owner_ref": record.owner_ref, "tenant_id": tenant_id},
            )
            failed.append(record.owner_ref)
    for saved_match_id, source in existing.items():
        if saved_match_id in wanted:
            continue
        registered_at = str(source.get("registered_at") or "")
        if registered_at and registered_at >= snapshot_at:
            continue
        try:
            client.delete(index=name, id=saved_match_id)
            counts["removed"] += 1
        except Exception as exc:  # noqa: BLE001
            if _status(exc) != 404:
                raise
    if failed:
        raise ReregistrationFailed(failed)
    return counts
