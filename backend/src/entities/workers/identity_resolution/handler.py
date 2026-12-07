"""Identity Resolution Worker Lambda handler.

Consumes ``EntityCreated`` domain events from SQS (via EventBridge) and runs
a 3-pass resolution algorithm to detect duplicate entities:

1. **Pass 1 — OpenSearch keyword match**: ``multi_match`` query on the
   tenant's ``entities_{t}_read`` alias (entity documents only) against ``name^2``,
   ``aliases``, and ``external_id_values``, returning up to 20 candidates
.
2. **Pass 2 — Neptune graph structural match**: shared external IDs,
   shared edges, and graph proximity scoring against the candidate set
   via:class:`EntityAnalyticsGateway`.
3. **Pass 3 — Score threshold evaluation**: handled by ``resolver.py``.
   The top structural candidate is routed to auto-merge
   (combined score ≥ 0.85), human review (≥ 0.60), or no-op
.

Entry point: :func:`handler`.

The handler returns ``batchItemFailures`` for partial batch retry on
individual record failures. Records that are
not ``EntityCreated`` events are skipped silently (the worker only acts
on entity creation).

"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.graph_models import MatchScore
from infra.graph_gateway import EntityAnalyticsGateway
from neptune_client import NeptuneClientError

try:
    # When deployed as a package the resolver lives next to this handler.
    from . import name_match, name_scan, resolver
except ImportError:  # pragma: no cover - exercised only outside the package
    import name_match  # type: ignore[no-redef]
    import name_scan  # type: ignore[no-redef]
    import resolver  # type: ignore[no-redef]

from shared_utilities import background_middleware, content_indexes
from shared_utilities.content_indexes import DocumentKind, Family
from shared_utilities.fifo_batch import FifoGroupGate

logger = Logger()
tracer = Tracer()
metrics = Metrics()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Only EntityCreated events trigger identity resolution.
TRIGGER_DETAIL_TYPE: str = "EntityCreated"

#: A tenant admin's one-off name-variant scan (person-faces). Proposes only.
SCAN_DETAIL_TYPE: str = "IdentityNameScanRequested"

# Pass 1: maximum number of candidate entities to retrieve from OpenSearch
MAX_CANDIDATES: int = 20


# ---------------------------------------------------------------------------
# Lazy module-level singletons (avoid module-load AWS calls)
# ---------------------------------------------------------------------------

_gateway: EntityAnalyticsGateway | None = None
_opensearch_client: Any = None


def _get_gateway() -> EntityAnalyticsGateway:
    """Return a module-level EntityAnalyticsGateway, creating it on first call."""
    global _gateway  # noqa: PLW0603
    if _gateway is None:
        _gateway = EntityAnalyticsGateway()
    return _gateway


def _get_opensearch_client() -> Any:
    """Lazy-load the OpenSearch client from the opensearch-client layer."""
    global _opensearch_client  # noqa: PLW0603
    if _opensearch_client is None:
        # Imported lazily so unit tests that patch ``opensearch_client.get_client``
        # see the patched version.
        from opensearch_client import get_client

        _opensearch_client = get_client()
    return _opensearch_client


# ---------------------------------------------------------------------------
# Pass 1 — OpenSearch keyword match
# ---------------------------------------------------------------------------


def _entities_index_name(tenant_id: str) -> str:
    """The tenant's entities read alias (``entities_{t}_read``), for logs."""
    return content_indexes.read_alias(Family.ENTITIES, tenant_id, DocumentKind.ENTITY)


@tracer.capture_method
def _opensearch_keyword_match(
    *,
    tenant_id: str,
    name: str,
    aliases: list[str],
    external_ids: list[str],
    exclude_entity_id: str,
) -> list[dict[str, Any]]:
    """Pass 1: keyword match against OpenSearch.

    Builds a ``multi_match`` query using the new entity's ``name`` plus any
    aliases and external IDs as the query text, searching across the same
    three fields. Returns up to :data:`MAX_CANDIDATES` candidate hits with
    the new entity itself excluded (to avoid self-matching since the
    GraphSyncWorker may have already indexed it).

    Returns:
        List of OpenSearch hit dicts (each with ``_id``, ``_score``,
        ``_source``). Empty list if no candidates are found or the index
        does not yet exist.
    """
    # Combine all keyword sources into a single query string. ``multi_match``
    # tokenizes the query, so duplicates across name/aliases/external_ids
    # naturally boost precision.
    query_terms: list[str] = []
    if name:
        query_terms.append(name)
    query_terms.extend(a for a in aliases if a)
    query_terms.extend(x for x in external_ids if x)

    query_text = " ".join(query_terms).strip()
    if not query_text:
        # Without any searchable text we cannot match candidates.
        return []

    body = {
        "size": MAX_CANDIDATES,
        "query": {
            "bool": {
                "must": [
                    {
                        "multi_match": {
                            "query": query_text,
                            "fields": ["name^2", "aliases", "external_id_values"],
                        }
                    }
                ],
                # Exclude the new entity itself; it may have already been
                # indexed. The OpenSearch doc id is ``{tenant_id}:{entity_id}``.
                "must_not": [{"ids": {"values": [f"{tenant_id}:{exclude_entity_id}"]}}],
            }
        },
    }

    client = _get_opensearch_client()
    index_name = _entities_index_name(tenant_id)

    try:
        # The tenant and kind filters come from content_indexes.
        response = content_indexes.search(
            client,
            Family.ENTITIES,
            DocumentKind.ENTITY,
            tenant=tenant_id,
            body=body,
            lifecycle=False,
        )
    except Exception as exc:  # noqa: BLE001
        # An index_not_found error means we have no candidates yet — treat as
        # no-match rather than failing the SQS message. Other errors propagate
        # so the message is retried.
        message = str(exc).lower()
        if "index_not_found" in message or "no such index" in message:
            logger.info(
                "Entities index does not yet exist — no candidates",
                extra={"index": index_name, "tenant_id": tenant_id},
            )
            return []
        raise

    hits = response.get("hits", {}).get("hits", [])
    logger.info(
        "OpenSearch keyword match complete",
        extra={
            "tenant_id": tenant_id,
            "index": index_name,
            "candidate_count": len(hits),
        },
    )
    return hits


# ---------------------------------------------------------------------------
# Pass 2 — Neptune graph structural match
# ---------------------------------------------------------------------------


@tracer.capture_method
def _structural_match(
    *,
    entity_id: str,
    candidate_ids: list[str],
    tenant_id: str,
    external_ids: list[str] | None = None,
) -> list[MatchScore]:
    """Pass 2: structural similarity scoring via the Neptune graph.

    Delegates to :meth:`EntityAnalyticsGateway.structural_match` which
    evaluates shared external IDs, shared edges, and graph proximity per
    candidate.

    ``external_ids`` is forwarded because the graph stores them as a framed
    delimited scalar rather than a list, so the shared-id term is built from the
    values this worker already received on the event instead of being read back
    off the vertex.
    """
    if not candidate_ids:
        return []

    return _get_gateway().structural_match(
        entity_id=entity_id,
        candidate_ids=candidate_ids,
        tenant_id=tenant_id,
        external_ids=external_ids or [],
    )


# ---------------------------------------------------------------------------
# Resolution orchestration (Pass 1 → Pass 2 → Pass 3)
# ---------------------------------------------------------------------------


@tracer.capture_method
def _candidate_entity_id(hit: dict[str, Any], tenant_id: str) -> str | None:
    """The bare entity id of a Pass 1 hit.

    The entity indexer writes documents with ``_id = "{tenant_id}:{entity_id}"``
    and the bare id in ``_source.entity_id``. Using ``_id`` directly handed
    ``default:entity-...`` to the structural match, which matches vertices on
    the bare ``id`` and so scored every candidate 0; the same prefixed id then
    reached the review queue and, on a high score, ``EntityMerged``. Prefer the
    source field, and strip the tenant prefix when only ``_id`` is available.
    """
    source = hit.get("_source", {}) or {}
    for key in ("entity_id", "id"):
        value = source.get(key)
        if value:
            return str(value)
    raw = hit.get("_id")
    if not raw:
        return None
    raw = str(raw)
    prefix = f"{tenant_id}:"
    return raw[len(prefix) :] if raw.startswith(prefix) else raw


def resolve_identity(
    *,
    tenant_id: str,
    entity_id: str,
    name: str,
    aliases: list[str],
    external_ids: list[str],
    entity_type: str = "",
) -> list[MatchScore]:
    """Run the 3-pass identity resolution for a single new entity.

    This function performs Pass 1 (OpenSearch keyword match) and Pass 2
    (Neptune structural match) and returns the raw ``MatchScore`` list.
    Pass 3 (threshold evaluation, auto-merge vs. review-queue) is owned
    by ``resolver.evaluate_resolution`` and is invoked from
    :func:`_process_record` after this function returns.

    Args:
        tenant_id: Tenant identifier for isolation. Required.
        entity_id: ID of the newly created entity.
        name: Entity display name (used in OpenSearch query).
        aliases: Entity aliases (used in OpenSearch query).
        external_ids: External system identifiers (used in OpenSearch query).
        entity_type: The new entity's type. The name-similarity signal is scoped
            to candidates of the SAME type, because dedup is only meaningful
            within a type — an interview title that happens to contain an
            organisation's name is not a duplicate of that organisation. Empty
            means "do not scope" (no type available), preserving prior behaviour.

    Returns:
        List of :class:`MatchScore` objects (unsorted — the resolver
        selects the top score). Empty list when no candidates were
        found in Pass 1 or when structural scoring returns no results.
    """
    # Pass 1: OpenSearch keyword match
    candidate_hits = _opensearch_keyword_match(
        tenant_id=tenant_id,
        name=name,
        aliases=aliases,
        external_ids=external_ids,
        exclude_entity_id=entity_id,
    )

    if not candidate_hits:
        logger.info(
            "No candidates from OpenSearch — no resolution needed",
            extra={"tenant_id": tenant_id, "entity_id": entity_id},
        )
        return []

    # Extract candidate entity IDs and keep each candidate's surface forms
    # (name + aliases) for the name-similarity pass. See ``_candidate_entity_id``
    # for why ``_id`` cannot be used as-is.
    candidate_ids: list[str] = []
    candidate_profiles: dict[str, dict[str, Any]] = {}
    for hit in candidate_hits:
        source = hit.get("_source", {}) or {}
        cid = _candidate_entity_id(hit, tenant_id)
        if not cid or cid == entity_id:
            continue
        candidate_ids.append(cid)
        candidate_profiles[cid] = {
            "name": source.get("name", "") or "",
            "aliases": source.get("aliases") or [],
            # The entity indexer writes the type under ``entity_type_id`` (see
            # index_entities EntityIndexDocument); the EntityCreated event uses
            # ``entity_type``. Read the index field first, fall back to the event
            # spelling so both shapes work.
            "entity_type": source.get("entity_type_id") or source.get("entity_type", "") or "",
        }

    # Pass 2: Neptune structural match. A permanent client error (4xx) — for
    # example an openCypher construct the current Neptune engine release does
    # not support — must not sink the whole resolution: retrying can never
    # succeed, and the name/keyword signal from Pass 1 is still worth a review
    # decision. So we degrade to no structural scores on a 4xx and press on.
    # Transient errors (5xx, timeouts) still propagate so SQS retries the
    # message, preserving the existing fail-and-retry contract for those.
    try:
        scores = _structural_match(
            entity_id=entity_id,
            candidate_ids=candidate_ids,
            tenant_id=tenant_id,
            external_ids=external_ids,
        )
    except NeptuneClientError as exc:
        status = getattr(exc, "status_code", None)
        if status is not None and 400 <= status < 500:
            logger.warning(
                "Structural match unavailable (Neptune client error) — degrading "
                "to name/keyword signal only",
                extra={
                    "tenant_id": tenant_id,
                    "entity_id": entity_id,
                    "status_code": status,
                    "error": str(exc),
                },
            )
            metrics.add_metric(name="StructuralMatchDegraded", unit=MetricUnit.Count, value=1)
            scores = []
        else:
            raise

    # Fill in the non-structural name-similarity signal. This is what makes the
    # cross-asset duplicate visible: structural scoring returns zero for a
    # candidate in a different asset (disjoint subgraph), so without this the
    # pair would never reach review. Kept separate from ``combined_score`` on
    # purpose — see ``MatchScore`` and ``resolver`` — so name resemblance alone
    # can only ever suggest a review, never trigger an auto-merge.
    scores = _augment_name_similarity(
        scores,
        name=name,
        aliases=aliases,
        candidate_profiles=candidate_profiles,
        entity_type=entity_type,
    )

    logger.info(
        "Identity resolution complete (Pass 1 + Pass 2)",
        extra={
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "candidate_count": len(candidate_ids),
            "scored_count": len(scores),
        },
    )

    # Pass 3 (threshold evaluation) is performed by ``resolver.evaluate_resolution``
    # in :func:`_process_record` after this function returns.
    return scores


def _augment_name_similarity(
    scores: list[MatchScore],
    *,
    name: str,
    aliases: list[str],
    candidate_profiles: dict[str, dict[str, Any]],
    entity_type: str = "",
) -> list[MatchScore]:
    """Attach a name-similarity score to each candidate, keyed by candidate id.

    A candidate that Pass 2 already scored is enriched in place. A candidate
    Pass 1 surfaced but Pass 2 did not score at all — which is exactly the
    cross-asset case, where the two live in disjoint subgraphs and the
    structural query returns no row — is added with zero structural terms so a
    strong name resemblance can still carry it into review. Candidates with no
    resemblance are left out to avoid manufacturing noise.

    Scoped to the SAME entity type. Pass 1 matches on text and returns
    candidates of any type, so without this an interview whose title contains an
    organisation's name scores 1.0 against that organisation and floods review
    with cross-type non-duplicates. Dedup is only meaningful within a type, so a
    candidate whose type differs from ``entity_type`` contributes no
    name-similarity signal. When ``entity_type`` is empty (unavailable) the scope
    is not applied, preserving prior behaviour.
    """
    ours = [name, *aliases]
    by_id: dict[str, MatchScore] = {s.candidate_id: s for s in scores}

    for cid, profile in candidate_profiles.items():
        # Only compare like with like. A candidate of a different type is not a
        # duplicate no matter how alike the strings read.
        cand_type = profile.get("entity_type", "") or ""
        if entity_type and cand_type and cand_type != entity_type:
            continue
        theirs = [profile.get("name", ""), *(profile.get("aliases") or [])]
        similarity = name_match.best_name_similarity(ours, theirs)
        existing = by_id.get(cid)
        if existing is not None:
            existing.name_similarity = similarity
        elif similarity > 0.0:
            scores.append(
                MatchScore(
                    candidate_id=cid,
                    combined_score=0.0,
                    shared_external_ids=0,
                    shared_edges=0,
                    graph_proximity=0.0,
                    name_similarity=similarity,
                )
            )

    return scores


# ---------------------------------------------------------------------------
# SQS record processing
# ---------------------------------------------------------------------------


def _validate_envelope(body: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Validate EventBridge envelope and extract detail-type, detail, tenant_id.

    Raises:
        ValueError: If required fields are missing or invalid.
    """
    detail_type = body.get("detail-type")
    if not detail_type:
        raise ValueError("Missing 'detail-type' in event envelope")

    detail = body.get("detail")
    if not isinstance(detail, dict):
        raise ValueError("Missing or invalid 'detail' in event envelope")

    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise ValueError("Missing 'tenant_id' in event detail")

    return detail_type, detail, tenant_id


@tracer.capture_method
def _process_record(record: dict[str, Any]) -> bool:
    """Process a single SQS record carrying an EventBridge envelope.

    Returns:
        ``True`` if the record was processed (or skipped because it's not
        an ``EntityCreated`` event); ``False`` is never returned — failures
        raise so the caller can record a batch item failure.

    Raises:
        json.JSONDecodeError: If the record body is not valid JSON.
        ValueError: If required fields are missing.
        Exception: Any error from OpenSearch or Neptune (caller will
            convert to a batch item failure).
    """
    body = json.loads(record.get("body", "") or "{}")
    detail_type, detail, tenant_id = _validate_envelope(body)

    if detail_type == SCAN_DETAIL_TYPE:
        _run_name_scan(tenant_id, str(detail.get("entity_type_id") or "person"))
        return True

    # The worker only acts on EntityCreated events.
    # We skip silently rather than failing because EventBridge filters may
    # over-deliver during rollouts.
    if detail_type != TRIGGER_DETAIL_TYPE:
        logger.debug(
            "Skipping non-EntityCreated event",
            extra={"detail_type": detail_type, "tenant_id": tenant_id},
        )
        return True

    entity_id = detail.get("entity_id")
    if not entity_id:
        raise ValueError("EntityCreated event missing 'entity_id'")

    name = detail.get("name", "") or ""
    aliases = detail.get("aliases") or []
    external_ids = detail.get("external_ids") or []
    # ``EntityCreated`` carries ``entity_type`` (see domain.events); it scopes the
    # name-similarity signal to same-type candidates.
    entity_type = detail.get("entity_type", "") or ""

    if not isinstance(aliases, list):
        aliases = []
    if not isinstance(external_ids, list):
        external_ids = []

    logger.info(
        "Resolving identity for new entity",
        extra={
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "entity_type": entity_type,
            "alias_count": len(aliases),
            "external_id_count": len(external_ids),
        },
    )

    scores = resolve_identity(
        tenant_id=tenant_id,
        entity_id=entity_id,
        name=name,
        aliases=aliases,
        external_ids=external_ids,
        entity_type=entity_type,
    )

    # Emit the top-scoring candidate at INFO so operators can observe Pass
    # 2 results without enabling DEBUG.
    if scores:
        top = scores[0]
        logger.info(
            "Top structural-match candidate",
            extra={
                "tenant_id": tenant_id,
                "entity_id": entity_id,
                "candidate_id": top.candidate_id,
                "combined_score": top.combined_score,
                "shared_external_ids": top.shared_external_ids,
                "shared_edges": top.shared_edges,
                "graph_proximity": top.graph_proximity,
                "name_similarity": top.name_similarity,
            },
        )

    metrics.add_metric(name="CandidatesEvaluated", unit=MetricUnit.Count, value=len(scores))

    # Pass 3 — score evaluation. Routes the top candidate to
    # auto-merge (>=0.85), review queue (>=0.60), or no-op based on the
    # combined score.
    decision = resolver.evaluate_resolution(
        scores,
        new_entity_id=entity_id,
        tenant_id=tenant_id,
    )

    decision_name = type(decision).__name__
    metrics.add_metric(name=f"Decision{decision_name}", unit=MetricUnit.Count, value=1)
    logger.info(
        "Identity resolution decision",
        extra={
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "decision": decision_name,
        },
    )

    return True


@tracer.capture_method
def _run_name_scan(tenant_id: str, entity_type_id: str) -> dict[str, int]:
    """``IdentityNameScanRequested``: propose every name-variant pair (person-faces).

    Pages the tenant's persons through the same content-index client and alias Pass 1
    reads, so this role needs nothing new. Every pair at or above
    ``NAME_SIMILARITY_REVIEW_THRESHOLD`` goes to the review queue through
    ``resolver._send_to_review_queue`` and nowhere else: the scan never merges.
    """
    client = _get_opensearch_client()
    persons = name_scan.page_persons(
        # The tenant and kind filters come from content_indexes.
        lambda body: content_indexes.search(
            client,
            Family.ENTITIES,
            DocumentKind.ENTITY,
            tenant=tenant_id,
            body=body,
            lifecycle=False,
        ),
        tenant_id=tenant_id,
        entity_type_id=entity_type_id,
    )
    counts = name_scan.propose_pairs(
        persons,
        tenant_id=tenant_id,
        threshold=resolver.NAME_SIMILARITY_REVIEW_THRESHOLD,
        send=resolver._send_to_review_queue,
    )
    metrics.add_metric(name="NameScanProposed", unit=MetricUnit.Count, value=counts["proposed"])
    logger.info(
        "IDENTITY_NAME_SCAN_COMPLETED",
        extra={"tenant_id": tenant_id, "entity_type_id": entity_type_id, **counts},
    )
    return counts


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@background_middleware(logger, tracer, metrics)
def handler(
    event: dict[str, Any],
    context: LambdaContext,  # noqa: ARG001
) -> dict[str, Any]:
    """SQS batch handler for identity resolution.

    Processes up to 10 SQS records per invocation. Each record contains an
    EventBridge ``EntityCreated`` event; non-EntityCreated events are
    skipped. Returns ``batchItemFailures`` for partial retry on individual
    message failures.
    """
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    processed_count = 0
    skipped_count = 0

    # FIFO: after a record fails, every later record of its message group must
    # fail too, or Lambda deletes them and the group is applied out of order.
    gate = FifoGroupGate()
    for record in records:
        message_id = record.get("messageId", "")
        if gate.blocked(record):
            batch_item_failures.append({"itemIdentifier": message_id})
            continue
        try:
            _process_record(record)
            processed_count += 1
        except json.JSONDecodeError as exc:
            logger.error(
                "Malformed JSON in SQS record body",
                extra={
                    "message_id": message_id,
                    "error": str(exc),
                    "body_preview": (record.get("body", "") or "")[:200],
                },
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})
        except ValueError as exc:
            logger.error(
                "Invalid event structure — missing required fields",
                extra={
                    "message_id": message_id,
                    "error": str(exc),
                    "body_preview": (record.get("body", "") or "")[:200],
                },
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Unexpected error processing identity-resolution event",
                extra={"message_id": message_id, "error": str(exc)},
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="EventsProcessed", unit=MetricUnit.Count, value=processed_count)
    metrics.add_metric(name="EventsSkipped", unit=MetricUnit.Count, value=skipped_count)
    metrics.add_metric(name="EventsFailed", unit=MetricUnit.Count, value=len(batch_item_failures))

    logger.info(
        "Identity-resolution batch complete",
        extra={
            "total_records": len(records),
            "processed": processed_count,
            "failures": len(batch_item_failures),
            "environment": os.environ.get("ENVIRONMENT", "dev"),
        },
    )

    return {"batchItemFailures": batch_item_failures}
