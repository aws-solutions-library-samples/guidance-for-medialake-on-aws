"""reviews-indexer worker Lambda entry point.

Consumes the reviews table's DynamoDB Streams via an event source mapping
filtered to review ``METADATA`` rows on ``INSERT``/``MODIFY``.
The table — not the event bus — is the projection's source of truth. This
worker has a **dual duty per record**:

(a) **Projection upsert** — deserialize ``NewImage`` (TypeDeserializer), build
    the whole ``reviews-0001`` document (snake_case) and upsert it keyed by
    ``review_id``. Idempotent, last-write-wins guarded by the item's monotonic
    ``version`` (never ``updated_at``): a doc with a newer indexed version
    is left untouched.
(b) **Row closure** — on a decision-finalizing transition (``NewImage.status``
    in ``DECISION_FINALIZING_STATUSES`` and ``OldImage.status`` was not), close
    the remaining open assignment rows (drop GSI2 keys, set ``row_state``). The
    deciding reviewer's own row closes in the decision transaction; these
    are the *other* rows. Monotonic + idempotent, so ESM retry is safe.

Partial failure is contained by ESM retry/bisect-on-error + a DLQ and reported
via ``report_batch_item_failures`` so only failed records are retried. An
on-demand ``{"action": "reindex"}`` maintenance invocation (pipelines
precedent) rebuilds the projection from a table scan of ``METADATA`` rows and
sweeps unclosed rows for reviews already in decision-finalized states.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from domain.models import Review, RowState
from domain.state_machine import DECISION_FINALIZING_STATUSES, is_decision_finalizing
from infra import keys

from shared_utilities import background_middleware
from shared_utilities.time_utils import from_iso, utc_now

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

INDEX_NAME = os.environ.get("REVIEWS_INDEX", "reviews-0001")
TABLE_ENV = "REVIEWS_TABLE_NAME"

# Assignment rows the indexer closes on a decision-finalizing transition are the
# *non-decider* rows superseded by the finalizing outcome. The deciding
# reviewer's own row closes ``done`` inside the decision transaction; skip /
# reassign are closed by their own routes. So the indexer sweep uses one state.
_SUPERSEDED = RowState.SUPERSEDED


def _get_os_client() -> Any:
    """Lazy-load the OpenSearch client from the opensearch-client layer."""
    from opensearch_client import get_client

    return get_client()


def _deserialize_image(image: dict[str, Any]) -> dict[str, Any]:
    """Convert a DynamoDB JSON image to a plain Python dict."""
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _status_of(image: dict[str, Any] | None) -> str:
    """Extract the (deserialized-or-raw) ``status`` string from an image."""
    if not image:
        return ""
    raw = image.get("status")
    if isinstance(raw, dict):  # un-deserialized stream image
        return raw.get("S", "")
    return raw or ""


def _compute_is_overdue(review: Review) -> bool:
    """A review is overdue when its ``due_at`` has passed and it is still open."""
    if review.due_at is None or is_decision_finalizing(review.status):
        return False
    try:
        return from_iso(review.due_at) < utc_now()
    except (TypeError, ValueError):
        return False


def _to_projection_document(item: dict[str, Any]) -> dict[str, Any]:
    """Build the full ``reviews-0001`` projection document from a review item.

    ``item`` is the deserialized ``NewImage`` (snake_case business attrs). The
    document mirrors ``OpenSearch.REVIEWS_TEMPLATE_BODY`` exactly; the search
    gateway maps snake_case → camelCase at the API edge.
    """
    review = Review.model_validate(item)
    if review.is_segmented and not review.subject_keys():
        # Subjects live in their own SUBJECT# rows, not on the streamed item:
        # read them so labels and keys stay searchable.
        _repo_for(review.tenant_id).hydrate_subjects(review)
    finalized = is_decision_finalizing(review.status)
    doc: dict[str, Any] = {
        "id": review.review_id,
        "tenant_id": review.tenant_id,
        "title": review.title,
        "type_id": review.type_id,
        "mode": review.mode.value,
        "status": review.status.value,
        # Priority split: ordinal (P0..P3) is the sort key; label is the filter
        # facet + display value (the outward API `priority`).
        "priority_ordinal": review.priority.ordinal,
        "priority_label": review.priority.value,
        "due_at": review.due_at,
        "is_overdue": _compute_is_overdue(review),
        "requested_by": review.created_by,
        # Creator attribution for the list rows' creator icon/tooltip:
        # workflow/agent-created reviews must render their type in every listing.
        "created_by_type": review.created_by_type.value,
        "queue_id": review.queue_id,
        "assignees": list(review.assignees),
        "unassigned": review.is_unassigned,
        "claim_user_id": review.claim_user_id,
        "mentioned_users": list(review.mentioned_users),
        "asset_ids": [a.asset_id for a in review.assets],
        "revision_cycle": review.revision_cycle,
        "created_at": review.created_at,
        "updated_at": review.updated_at,
        "instructions": review.instructions,
        "has_segments": review.is_segmented,
        "segment_labels": [
            subject.label for asset in review.assets for subject in asset.subjects if subject.label
        ],
        # Per-subject decisions live in their own rows; the projection carries
        # the aggregate counts the item keeps and the subject keys for filtering.
        "subject_counts": item.get("subject_counts") or {},
        "subject_keys": review.subject_keys(),
        "needs_staffing": bool(item.get("needs_staffing")),
        "version": review.version,
    }
    # decided_by / decision are present on the item only once finalized (written
    # by the decision transaction / auto-decide worker); surface them for the UI.
    # person-faces the identity queue filters on the proposal kind server-side
    # (absent for every other purpose).
    proposal = review.identity_proposal
    if proposal is not None:
        doc["proposal_kind"] = proposal.proposal_kind.value
        # The queue screen renders each item from the listing: the purpose and
        # the bounded payload (at most 4 subjects and 24 evidence entries) ride the
        # projection, stored but not indexed.
        doc["purpose"] = str(review.purpose)
        doc["identity_proposal"] = proposal.model_dump(mode="json", exclude_none=True)
    if finalized:
        doc["decided_by"] = item.get("decided_by")
        doc["decision"] = item.get("decision")
    return doc


def _index_with_lww(os_client: Any, doc: dict[str, Any]) -> bool:
    """Upsert the document unless the indexed doc's ``version`` is newer.

    LWW is guarded by the item's monotonic ``version`` — never ``updated_at``.
    Returns True if the upsert was applied, False if skipped as stale.
    """
    review_id = doc["id"]
    new_version = doc.get("version", 0) or 0
    try:
        existing = os_client.get(index=INDEX_NAME, id=review_id, ignore=[404])
    except Exception:  # noqa: BLE001 - a read failure must not block the upsert
        existing = None
    if isinstance(existing, dict) and existing.get("found"):
        current_version = (existing.get("_source") or {}).get("version", 0) or 0
        if current_version > new_version:
            logger.info(
                "Skipping stale projection upsert (LWW)",
                extra={
                    "review_id": review_id,
                    "current_version": current_version,
                    "new_version": new_version,
                },
            )
            return False
    os_client.index(index=INDEX_NAME, id=review_id, body=doc)
    return True


# Per-tenant repositories are cached across warm invocations for row closure.
_repos: dict[str, Any] = {}


def _repo_for(tenant_id: str) -> Any:
    """Return a (cached) ReviewRepository bound to ``tenant_id`` for row closure."""
    repo = _repos.get(tenant_id)
    if repo is None:
        from infra.repositories import ReviewRepository

        repo = ReviewRepository(os.environ[TABLE_ENV], tenant_id)
        _repos[tenant_id] = repo
    return repo


def _close_remaining_rows(review: Review, *, now_iso: str) -> int:
    """Close every still-open assignment row on a decision-finalized review.

    The deciding reviewer's own row is already closed (the decision transaction's 4th item); this
    supersedes the rest. Monotonic + idempotent (each ``close_row`` is a no-op
    once the row is closed), so ESM retry / reindex replay is safe.
    """
    repo = _repo_for(review.tenant_id)
    return repo.close_open_rows_except(
        review,
        except_assignee=None,
        except_type=None,
        new_state=_SUPERSEDED,
        closed_at=now_iso,
    )


@tracer.capture_method
def _process_record(record: dict[str, Any], os_client: Any) -> None:
    """Process one DynamoDB Streams record: projection upsert (+ row closure)."""
    event_name = record.get("eventName", "")
    dynamodb_data = record.get("dynamodb", {})

    if event_name not in ("INSERT", "MODIFY"):
        # REMOVE / unknown never reach here (ESM filter is INSERT/MODIFY only) —
        # defensive: the indexer never deletes projection docs.
        logger.debug("Indexer ignoring event", extra={"event_name": event_name})
        return

    new_image = dynamodb_data.get("NewImage")
    if not new_image:
        logger.warning("No NewImage in INSERT/MODIFY record")
        return

    item = _deserialize_image(new_image)
    # (a) Projection upsert (version-guarded LWW).
    doc = _to_projection_document(item)
    _index_with_lww(os_client, doc)

    # (b) Row closure on the decision-finalizing transition (MODIFY into a
    # finalizing status from a non-finalizing one). INSERT never finalizes (new
    # reviews are pending); a MODIFY that stays finalizing is a no-op sweep.
    new_status = item.get("status", "")
    old_status = _status_of(dynamodb_data.get("OldImage"))
    became_finalizing = new_status in {
        s.value for s in DECISION_FINALIZING_STATUSES
    } and old_status not in {s.value for s in DECISION_FINALIZING_STATUSES}
    if event_name == "MODIFY" and became_finalizing:
        review = Review.model_validate(item)
        closed = _close_remaining_rows(review, now_iso=doc["updated_at"] or "")
        logger.info(
            "Closed non-decider rows on finalizing transition",
            extra={
                "review_id": review.review_id,
                "status": new_status,
                "rows_closed": closed,
            },
        )


def _reindex_all(os_client: Any) -> dict[str, Any]:
    """Rebuild the projection from the table + sweep unclosed finalized rows.

    Self-heal after an outage exceeding the 24h Streams retention: re-index every
    ``METADATA`` row and close any still-open assignment rows on reviews already
    in a decision-finalized state (repairing both Streams-driven duties).
    Invoked on demand with ``{"action": "reindex"}`` — never on the stream path.
    """
    from infra.repositories import ReviewRepository

    table_name = os.environ[TABLE_ENV]
    # A tenant-agnostic scan of METADATA rows (reindex rebuilds the whole index).
    scanner = ReviewRepository(table_name, tenant_id="_reindex")
    reviews = scanner.scan_review_metadata()

    now_iso = utc_now().isoformat().replace("+00:00", "Z")
    indexed = 0
    swept = 0
    for review in reviews:
        item = review.model_dump(mode="json", exclude_none=True)
        # Version-guarded like the stream path: streams keep flowing during a
        # reindex, and a scanned older version must not overwrite a newer document.
        if _index_with_lww(os_client, _to_projection_document(item)):
            indexed += 1
        if is_decision_finalizing(review.status):
            swept += _close_remaining_rows(review, now_iso=now_iso)

    logger.info("Reindex complete", extra={"indexed": indexed, "rows_swept": swept})
    return {"reindexed": indexed, "rows_swept": swept}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """DynamoDB Streams handler — projection upsert + row closure (dual duty).

    Also supports an on-demand ``{"action": "reindex"}`` maintenance invocation
    (self-heal). Returns ``report_batch_item_failures`` output so the ESM
    retries only the records that failed.
    """
    if event.get("action") == "reindex":
        return _reindex_all(_get_os_client())

    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return {"batchItemFailures": []}

    os_client = _get_os_client()
    failures: list[dict[str, str]] = []

    for record in records:
        try:
            _process_record(record, os_client)
        except Exception:
            event_id = record.get("eventID", "")
            keys_map = record.get("dynamodb", {}).get("Keys", {})
            logger.exception(
                "Failed to process record", extra={"keys": keys_map, "eventID": event_id}
            )
            # Stream ESMs checkpoint on the record's SequenceNumber; an eventID is not a
            # position, so the batch could not resume at the failed record.
            failures.append({"itemIdentifier": record["dynamodb"]["SequenceNumber"]})

    if failures:
        logger.warning(
            "Some records failed", extra={"failed": len(failures), "total": len(records)}
        )

    return {"batchItemFailures": failures}


# Re-export for tests / callers that build keys off the projection.
__all__ = ["INDEX_NAME", "handler", "keys"]
