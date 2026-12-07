"""DynamoDB adapter for the Review Service (infra layer).

Every key — base **and** GSI — is built via :mod:`infra.keys` helpers, so every
partition-key value begins ``TENANT#{t}#`` by construction. The
NFR-S1 guardrail test asserts this on every query the repository issues.

What lives here:
- Single-item reads/writes for reviews, types, queues (collection partitions).
- **Four-item decision transaction** — review ``METADATA`` conditional
  (version + non-terminal) + decision item + caller-bound idempotency record +
  the deciding reviewer's own assignment-row closure (REMOVE GSI2 keys, SET
  ``row_state``).
- **Per-subject decision rows** — one
  ``SUBJECT#{subjectKey}`` row per decided subject, written once (conditional,
  first-decision-wins) in a transaction with the review's version bump and
  aggregate counts; hydrated onto ``Review.subject_states`` on read.
- **Sparse-row lifecycle** — ``open_rows`` / ``close_rows`` (monotonic,
  idempotent, GSI2 drop-out) / ``reopen_rows`` (resubmit only, version +
  revision_cycle conditioned) / membership rewrites (``row_state = active``-
  conditional, anti-resurrection).
- **Actor-loop read** — GSI2 USER partition + one query per ctx team, merge
  by SK, ``BatchGetItem`` re-validation with a bounded fill-loop (≤3 rounds) +
  ``UnprocessedKeys`` retry.
- **Idempotency** — caller-bound get/put with 24h TTL.
- **GSI4 queries** — duplicate detection + asset fan-out.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.types import TypeSerializer
from domain.identity import MergeEvidence, ReviewPurpose
from domain.models import (
    Annotation,
    AssignmentRow,
    AssignmentType,
    ChangeRequest,
    ChangeRequestStatus,
    Comment,
    Decision,
    Filter,
    IdempotencyRecord,
    Queue,
    QueueMember,
    Review,
    ReviewStatus,
    ReviewSubject,
    ReviewType,
    RowState,
    SubjectDecision,
    SubjectDecisionState,
)
from domain.services import DuplicateMatch, subject_id_for
from domain.state_machine import TERMINAL_STATUSES
from infra import keys

logger = Logger(child=True)

# Module-level singletons — reused across warm invocations.
_dynamodb = boto3.resource("dynamodb")
_serializer = TypeSerializer()


def _from_values(target: ReviewStatus, prefix: str) -> dict[str, str]:
    """``{":<prefix>0": status, ...}`` for every status the machine lets reach ``target``.

    Every conditional status write builds its source set from here, so the state machine
    is the single place the lifecycle rules live.
    """
    from domain.state_machine import allowed_from

    return {f":{prefix}{i}": s for i, s in enumerate(sorted(x.value for x in allowed_from(target)))}


def _from_placeholders(target: ReviewStatus, prefix: str) -> str:
    return ", ".join(_from_values(target, prefix))


def _subject_bucket(decision: SubjectDecision) -> str:
    """The ``subject_counts`` bucket a subject decision advances."""
    return "approved" if decision is SubjectDecision.APPROVED else "rejected"


_TERMINAL_VALUES = [s.value for s in TERMINAL_STATUSES]

# Actor-loop bounds.
#: Candidates re-validated per BatchGetItem (and rows read per partition query).
_ACTOR_WINDOW = 25
#: Smallest re-validation window, so Next Review (page size 1) can skip a few cheaply.
_ACTOR_MIN_WINDOW = 5
#: Candidates examined per request before serving a possibly-short page.
_ACTOR_MAX_EXAMINED = 200
_BATCH_GET_RETRIES = 3


class _GsiPartition:
    """One GSI2 partition, read lazily in ascending GSI2SK order, one page at a time."""

    def __init__(self, repo: Any, gsi2_pk: str, *, is_user: bool, start_key: dict | None) -> None:
        self.repo = repo
        self.gsi2_pk = gsi2_pk
        self.is_user = is_user
        self._next_key = start_key
        self._buffer: list[dict[str, Any]] = []
        self._exhausted = False

    def _fill(self) -> None:
        while not self._buffer and not self._exhausted:
            kwargs: dict[str, Any] = {
                "IndexName": keys_gsi2_index(),
                "KeyConditionExpression": "GSI2PK = :pk",
                "ExpressionAttributeValues": {":pk": self.gsi2_pk},
                "Limit": _ACTOR_WINDOW,
            }
            if self._next_key:
                kwargs["ExclusiveStartKey"] = self._next_key
            resp = self.repo.table.query(**kwargs)
            self._buffer = list(resp.get("Items", []))
            self._next_key = resp.get("LastEvaluatedKey")
            if not self._next_key:
                self._exhausted = True

    def peek(self) -> dict[str, Any] | None:
        self._fill()
        return self._buffer[0] if self._buffer else None

    def pop(self) -> dict[str, Any]:
        self._fill()
        return self._buffer.pop(0)

    def unpop(self, item: dict[str, Any]) -> None:
        self._buffer.insert(0, item)

    @staticmethod
    def key_of(item: dict[str, Any]) -> dict[str, str]:
        return {k: item[k] for k in ("PK", "SK", "GSI2PK", "GSI2SK")}


#: DynamoDB's TransactWriteItems limit.
_TRANSACT_MAX = 100


def _plus_minutes(now_iso: str, minutes: int) -> str:
    """``now_iso`` plus ``minutes``, in the same ``…Z`` ISO-8601 form."""
    from datetime import datetime, timedelta

    start = datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
    # Same form as ``utc_iso`` (microseconds, ``Z``): claim checks compare these as
    # strings, and a shorter fraction would sort before a longer one at the same second.
    return (start + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _to_dynamo(value: Any) -> Any:
    """Recursively convert floats to ``Decimal`` for DynamoDB storage."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_to_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_dynamo(v) for k, v in value.items()}
    return value


def _from_dynamo(value: Any) -> Any:
    """Recursively turn DynamoDB ``Decimal`` values back into ``int`` or ``float``."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    return value


#: Redaction placeholder. A cleared field carries this rather than being deleted, so a
#: reviewer or auditor opening the review sees that evidence WAS removed instead of a
#: review that looks as though it never had any. "Nothing here" and "something was
#: erased from here" are different facts, and only one of them is true.
REDACTED_MARKER = "[redacted]"


def _redacted_identity_payload(
    review: Review, *, entity_id: str
) -> tuple[str, dict[str, Any] | None]:
    """Which payload field to rewrite, and its redacted form.

    Returns ``(field_name, new_payload)``; ``new_payload`` is ``None`` when this review
    holds nothing about *entity_id* and must be left completely alone — an erasure that
    touched unrelated reviews would be a second privacy problem dressed as a fix.

    What is removed is the **personal data**: crop keys (which point at published face
    images), the occurrence list (where in the asset this person appeared), the ranked
    matches (which name other identities), the celebrity vote and any prefilled name.
    What survives is the decision skeleton — schema version, candidate provenance, the
    asset id — because a resolved decision is an audit record, and the request is to
    erase a person, not the fact that somebody decided something.

    A NAMING review is redacted only when the erased identity actually appears in it: as
    a ranked match, or as the prefill's target. A cluster that was never linked to this
    person carries no data about them. A MERGE review is redacted when either side is
    the erased identity — both sides' evidence is about the pair, so leaving one side's
    crops would leave the erased person's face in place.
    """
    if review.purpose == ReviewPurpose.IDENTITY_NAMING and review.identity_naming is not None:
        payload = review.identity_naming
        mentions = any(match.entity_id == entity_id for match in payload.ranked_matches) or (
            payload.prefill is not None and payload.prefill.entity_id == entity_id
        )
        if not mentions:
            return "identity_naming", None
        cleared = payload.model_copy(
            update={
                "subject_occurrences": [],
                "ranked_matches": [],
                "celebrity_vote": None,
                "prefill": None,
            }
        )
        return "identity_naming", cleared.model_dump(mode="json")

    if review.purpose == ReviewPurpose.IDENTITY_MERGE and review.identity_merge is not None:
        payload = review.identity_merge
        if entity_id not in (payload.left_entity_id, payload.right_entity_id):
            return "identity_merge", None
        cleared = payload.model_copy(
            update={
                "evidence": MergeEvidence(),
                # The surviving side's id stays — it is a reference to an identity that
                # still exists — while the erased side becomes the marker, so the record
                # reads as "merged against a person since erased" rather than naming them.
                "left_entity_id": (
                    REDACTED_MARKER
                    if payload.left_entity_id == entity_id
                    else payload.left_entity_id
                ),
                "right_entity_id": (
                    REDACTED_MARKER
                    if payload.right_entity_id == entity_id
                    else payload.right_entity_id
                ),
            }
        )
        # model_copy skips validation, which matters here: the redacted form deliberately
        # violates the "two different identities" rule when both sides were the same
        # erased person, and re-validating would refuse the redaction.
        return "identity_merge", cleared.model_dump(mode="json")

    return "identity_naming", None


class ReviewRepository:
    """DynamoDB repository for reviews, assignment rows, decisions, and config."""

    def __init__(self, table_name: str, tenant_id: str, dynamodb_resource: Any = None) -> None:
        self.table_name = table_name
        self.tenant_id = tenant_id
        self._dynamodb = dynamodb_resource
        self._table = None
        self._client = None

    # ------------------------------------------------------------------ infra
    @property
    def table(self) -> Any:
        if self._table is None:
            if self._dynamodb is None:
                self._dynamodb = _dynamodb
            self._table = self._dynamodb.Table(self.table_name)
        return self._table

    @property
    def client(self) -> Any:
        """Standalone low-level client for ``transact_write_items`` (pre-marshalled)."""
        if self._client is None:
            region = None
            try:
                region = self.table.meta.client.meta.region_name
            except Exception:  # pragma: no cover - defensive
                region = None
            self._client = boto3.client("dynamodb", region_name=region)
        return self._client

    def _marshal(self, item: dict[str, Any]) -> dict[str, Any]:
        converted = _to_dynamo(item)
        return {k: _serializer.serialize(v) for k, v in converted.items()}

    @staticmethod
    def _encode_cursor(payload: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload, default=str).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    # ------------------------------------------------------------------ reviews
    def get_review(self, review_id: str) -> Review | None:
        """Fetch a review ``METADATA`` item, with its per-subject decisions hydrated."""
        pk, sk = keys.review_metadata_keys(self.tenant_id, review_id)
        # Strongly consistent: this read feeds optimistic-version writes and post-commit
        # reloads (callback payloads, events). An eventually-consistent read here produced
        # spurious 409s and stale event status. One item, so the cost is small.
        resp = self.table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True)
        item = resp.get("Item")
        if not item:
            return None
        review = Review.model_validate(item)
        if review.is_segmented:
            self.hydrate_subjects(review)
        return review

    # ---------------------------------------------------- subject decision rows
    def _subject_rows(self, review_id: str, *, projection: str | None = None) -> list[dict]:
        """Every ``SUBJECT#`` row of one review (paginated ``Query``)."""
        pk = keys.review_pk(self.tenant_id, review_id)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": keys.SUBJECT_PREFIX},
            "ConsistentRead": True,
        }
        if projection:
            kwargs["ProjectionExpression"] = projection
        rows: list[dict] = []
        while True:
            resp = self.table.query(**kwargs)
            rows.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return rows
            kwargs["ExclusiveStartKey"] = last

    @staticmethod
    def _state_of(row: dict) -> SubjectDecisionState | None:
        if not row.get("decision"):
            return None
        return SubjectDecisionState(
            decision=SubjectDecision(row["decision"]),
            decided_by=row.get("decided_by"),
            decided_at=row.get("decided_at"),
        )

    def hydrate_subjects(self, review: Review) -> Review:
        """Attach a review's subjects and decisions from its ``SUBJECT#`` rows.

        One row per subject holds its definition (ref, label, provenance, metadata) and,
        once decided, its decision. The review item keeps only the aggregate counts, so
        a review of any number of subjects stays far below DynamoDB's item-size limit.
        """
        rows = sorted(
            self._subject_rows(review.review_id),
            key=lambda r: (int(r.get("ordinal", 0)), str(r["subject_key"])),
        )
        by_asset: dict[str, list[ReviewSubject]] = {}
        states: dict[str, SubjectDecisionState] = {}
        for row in rows:
            by_asset.setdefault(str(row["asset_id"]), []).append(
                ReviewSubject.model_validate(row["subject"])
            )
            state = self._state_of(row)
            if state is not None:
                states[str(row["subject_key"])] = state
        for asset in review.assets:
            asset.subjects = by_asset.get(asset.asset_id, [])
        review.subject_states = states
        return review

    def list_subject_states(self, review_id: str) -> dict[str, SubjectDecisionState]:
        """Every decided subject's state, keyed by subject key."""
        states: dict[str, SubjectDecisionState] = {}
        for row in self._subject_rows(review_id):
            state = self._state_of(row)
            if state is not None:
                states[str(row["subject_key"])] = state
        return states

    def _subject_items(self, review: Review) -> list[dict[str, Any]]:
        pk = keys.review_pk(self.tenant_id, review.review_id)
        items: list[dict[str, Any]] = []
        ordinal = 0
        for asset in review.assets:
            for subject in asset.subjects:
                items.append(
                    {
                        "PK": pk,
                        "SK": keys.subject_sk(subject.subject_key),
                        "entity_type": "REVIEW_SUBJECT",
                        "review_id": review.review_id,
                        "tenant_id": self.tenant_id,
                        "subject_key": subject.subject_key,
                        "asset_id": asset.asset_id,
                        "ordinal": ordinal,
                        "subject": subject.model_dump(mode="json", exclude_none=True),
                    }
                )
                ordinal += 1
        return items

    def _clear_subject_decisions(self, review_id: str) -> int:
        """Return every decided subject to undecided (new revision cycle)."""
        pk = keys.review_pk(self.tenant_id, review_id)
        cleared = 0
        for row in self._subject_rows(review_id, projection="SK, decision"):
            if not row.get("decision"):
                continue
            self.table.update_item(
                Key={"PK": pk, "SK": row["SK"]},
                UpdateExpression="REMOVE decision, decided_by, decided_at",
            )
            cleared += 1
        return cleared

    def _review_item(self, review: Review) -> dict[str, Any]:
        """Build the review ``METADATA`` DynamoDB item (structural keys + GSI4)."""
        pk, sk = keys.review_metadata_keys(self.tenant_id, review.review_id)
        item: dict[str, Any] = {
            "PK": pk,
            "SK": sk,
            "entity_type": "REVIEW",
            # Subjects and their decisions live in SUBJECT# rows, never on the
            # item: the item keeps only ``subject_counts``.
            **review.model_dump(
                mode="json",
                exclude_none=True,
                exclude={"subject_states": True, "assets": {"__all__": {"subjects"}}},
            ),
        }
        # GSI4 lives on the single review item (asset-grain). the first release = 1 asset.
        if review.assets:
            asset_id = review.assets[0].asset_id
            item["GSI4PK"] = keys.asset_gsi4pk(self.tenant_id, asset_id)
            item["GSI4SK"] = keys.asset_gsi4sk(review.review_id, review.status.value)
        return item

    def create_review(self, review: Review) -> Review:
        """Persist the review + open assignment rows in one transaction.

        The review ``METADATA`` item is conditional on not-exists; each initial
        assignee/team gets an open assignment row (sparse GSI2 keys).

        Subject rows are written FIRST (batched — a review may carry more subjects than
        a transaction holds) and the item last, so a review is never readable with only
        part of its subjects. If the transaction fails they are removed again.
        """
        subject_items = self._subject_items(review)
        if subject_items:
            pk, sk = keys.review_metadata_keys(self.tenant_id, review.review_id)
            if self.table.get_item(Key={"PK": pk, "SK": sk}).get("Item"):
                raise self.client.exceptions.ConditionalCheckFailedException(
                    {"Error": {"Code": "ConditionalCheckFailedException"}}, "CreateReview"
                )
            with self.table.batch_writer() as batch:
                for item in subject_items:
                    batch.put_item(Item=_to_dynamo(item))
        transact_items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(self._review_item(review)),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
        ]
        for row in self._initial_rows(review):
            transact_items.append(
                {
                    "Put": {
                        "TableName": self.table_name,
                        "Item": self._marshal(self._assignment_item(row)),
                    }
                }
            )
        try:
            self.client.transact_write_items(TransactItems=transact_items)
        except Exception:
            if subject_items:
                with self.table.batch_writer() as batch:
                    for item in subject_items:
                        batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            raise
        return review

    def _initial_rows(self, review: Review) -> list[AssignmentRow]:
        """The queue row every review has, plus one row per named assignee."""
        rows = [
            self._new_open_row(review, review.queue_id, AssignmentType.QUEUE, review.created_by)
        ]
        rows.extend(
            self._new_open_row(review, user_id, AssignmentType.USER, review.created_by)
            for user_id in review.assignees
        )
        return rows

    def _new_open_row(
        self,
        review: Review,
        assignee_id: str,
        assignee_type: AssignmentType,
        assigned_by: str,
    ) -> AssignmentRow:
        gsi2_pk, gsi2_sk = self._gsi2_keys(review, assignee_id, assignee_type)
        return AssignmentRow(
            review_id=review.review_id,
            tenant_id=self.tenant_id,
            assignee_id=assignee_id,
            assignee_type=assignee_type,
            row_state=RowState.ACTIVE,
            revision_cycle=review.revision_cycle,
            assigned_at=review.created_at,
            assigned_by=assigned_by,
            gsi2_pk=gsi2_pk,
            gsi2_sk=gsi2_sk,
        )

    def _gsi2_keys(
        self, review: Review, assignee_id: str, assignee_type: AssignmentType
    ) -> tuple[str, str]:
        if assignee_type == AssignmentType.QUEUE:
            gsi2_pk = keys.queue_work_gsi2pk(self.tenant_id, assignee_id)
        else:
            gsi2_pk = keys.assignee_user_gsi2pk(self.tenant_id, assignee_id)
        due_at = review.due_at or "9999-12-31T23:59:59Z"
        gsi2_sk = keys.gsi2_sk(review.priority.ordinal, due_at, review.review_id)
        return gsi2_pk, gsi2_sk

    def _assignment_sk(self, row: AssignmentRow) -> str:
        return self._row_sk(row.assignee_type, row.assignee_id)

    @staticmethod
    def _row_sk(assignee_type: AssignmentType, assignee_id: str) -> str:
        if assignee_type == AssignmentType.QUEUE:
            return keys.assignment_queue_sk(assignee_id)
        return keys.assignment_user_sk(assignee_id)

    def _assignment_item(self, row: AssignmentRow) -> dict[str, Any]:
        pk = keys.review_pk(self.tenant_id, row.review_id)
        # The structural ``GSI2PK``/``GSI2SK`` are the SOLE source of sparse
        # membership — the business ``gsi2_pk``/``gsi2_sk`` copies are excluded
        # so a ``REMOVE GSI2PK, GSI2SK`` fully drops the row from the index (a
        # persisted business copy would resurrect it at read time).
        item: dict[str, Any] = {
            "PK": pk,
            "SK": self._assignment_sk(row),
            "entity_type": "ASSIGNMENT",
            **row.model_dump(mode="json", exclude_none=True, exclude={"gsi2_pk", "gsi2_sk"}),
        }
        # GSI2 keys present only while the row is open (sparse membership).
        if row.gsi2_pk is not None and row.gsi2_sk is not None:
            item["GSI2PK"] = row.gsi2_pk
            item["GSI2SK"] = row.gsi2_sk
        return item

    @staticmethod
    def _hydrate_row(item: dict[str, Any]) -> AssignmentRow:
        """Hydrate an assignment row, mapping structural GSI2 keys onto the model.

        ``gsi2_pk``/``gsi2_sk`` on the model reflect the structural
        ``GSI2PK``/``GSI2SK`` (present only while open) — never a persisted
        business copy — so ``is_open`` is driven by the actual index membership.
        """
        row = AssignmentRow.model_validate(item)
        row.gsi2_pk = item.get("GSI2PK")
        row.gsi2_sk = item.get("GSI2SK")
        return row

    # ------------------------------------------------- sparse-row lifecycle
    def open_rows(self, rows: list[AssignmentRow]) -> None:
        """Write open assignment rows (create/assign path)."""
        for row in rows:
            self.table.put_item(Item=_to_dynamo(self._assignment_item(row)))

    def open_row_for(
        self,
        review: Review,
        assignee_id: str,
        assignee_type: AssignmentType,
        assigned_by: str,
    ) -> AssignmentRow:
        """Create + persist a single open row (reassign target)."""
        row = self._new_open_row(review, assignee_id, assignee_type, assigned_by)
        self.table.put_item(Item=_to_dynamo(self._assignment_item(row)))
        return row

    def close_row(
        self,
        review_id: str,
        assignee_id: str,
        assignee_type: AssignmentType,
        new_state: RowState,
        *,
        closed_at: str,
    ) -> bool:
        """Close a row: REMOVE GSI2 keys, SET row_state (sparse drop-out).

        Monotonic + idempotent + unfenced: conditioned only on the row still
        being ``active`` so a re-run is a silent no-op. Returns True if the row
        was closed, False if it was already closed (no-op).
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        sk = self._row_sk(assignee_type, assignee_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=("SET row_state = :s, closed_at = :c REMOVE GSI2PK, GSI2SK"),
                ConditionExpression="row_state = :active",
                ExpressionAttributeValues={
                    ":s": new_state.value,
                    ":c": closed_at,
                    ":active": RowState.ACTIVE.value,
                },
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            # Already closed — monotonic no-op.
            return False

    def close_open_rows_except(
        self,
        review: Review,
        *,
        except_assignee: str | None,
        except_type: AssignmentType | None,
        new_state: RowState,
        closed_at: str,
    ) -> int:
        """Close every open row on the review except one (Streams indexer duty).

        Used by the indexer at a decision-finalizing transition to close the
        non-decider rows as ``superseded``. Each close is monotonic +
        idempotent, so partial-failure retry is safe.
        """
        closed = 0
        for row in self.list_assignment_rows(review.review_id):
            if not row.is_open:
                continue
            if (
                except_assignee is not None
                and row.assignee_id == except_assignee
                and row.assignee_type == except_type
            ):
                continue
            if self.close_row(
                review.review_id,
                row.assignee_id,
                row.assignee_type,
                new_state,
                closed_at=closed_at,
            ):
                closed += 1
        return closed

    def reopen_rows(self, review: Review) -> None:
        """Re-add GSI2 keys onto closed rows for a new revision cycle.

        The resubmit route is the SOLE re-open path. The resubmit transaction
        first bumps the review item's ``version`` + ``revision_cycle`` under a
        conditional write (that guard serializes concurrent resubmits); this
        method then re-opens each row, conditioned on the row's
        ``revision_cycle`` still being *behind* the review's new cycle so a
        re-run is idempotent (never re-opens twice for the same cycle).
        """
        current = {(AssignmentType.USER, assignee) for assignee in review.assignees}
        current.add((AssignmentType.QUEUE, review.queue_id))
        for row in self.list_assignment_rows(review.review_id):
            # Only the CURRENT assignment reopens, and only rows the decision closed. A
            # REASSIGNED row belongs to somebody the review was transferred away from, and
            # reopening it put them back in My Reviews for a review they cannot decide.
            # SKIPPED stays closed for the same reason: the reviewer declined it.
            if (row.assignee_type, row.assignee_id) not in current:
                continue
            if row.row_state not in (RowState.DONE, RowState.SUPERSEDED, RowState.ACTIVE):
                continue
            gsi2_pk, gsi2_sk = self._gsi2_keys(review, row.assignee_id, row.assignee_type)
            pk = keys.review_pk(self.tenant_id, row.review_id)
            try:
                self.table.update_item(
                    Key={"PK": pk, "SK": self._assignment_sk(row)},
                    UpdateExpression=(
                        "SET row_state = :active, GSI2PK = :gpk, GSI2SK = :gsk, "
                        "revision_cycle = :rc REMOVE closed_at"
                    ),
                    ConditionExpression="revision_cycle < :rc",
                    ExpressionAttributeValues={
                        ":active": RowState.ACTIVE.value,
                        ":gpk": gsi2_pk,
                        ":gsk": gsi2_sk,
                        ":rc": review.revision_cycle,
                    },
                )
            except self.table.meta.client.exceptions.ConditionalCheckFailedException:
                # Already re-opened for this cycle — idempotent no-op.
                continue

    def rewrite_row_gsi2(self, review: Review, row: AssignmentRow) -> bool:
        """Rewrite an open row's GSI2 SK (priority/due-date edit, anti-resurrection).

        Conditional on ``row_state = active`` — a failed condition is a silent
        no-op so an edit racing a concurrent closure can never resurrect a
        closed row. Returns True if rewritten, False on the no-op.
        """
        gsi2_pk, gsi2_sk = self._gsi2_keys(review, row.assignee_id, row.assignee_type)
        pk = keys.review_pk(self.tenant_id, row.review_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": self._assignment_sk(row)},
                UpdateExpression="SET GSI2PK = :gpk, GSI2SK = :gsk",
                ConditionExpression="row_state = :active",
                ExpressionAttributeValues={
                    ":gpk": gsi2_pk,
                    ":gsk": gsi2_sk,
                    ":active": RowState.ACTIVE.value,
                },
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def list_assignment_rows(self, review_id: str) -> list[AssignmentRow]:
        """List all assignment rows for a review (base-table query)."""
        pk = keys.review_pk(self.tenant_id, review_id)
        rows: list[AssignmentRow] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "ASSIGNMENT#"},
            # The rows decide who may act (I3): read them as the last write left them.
            "ConsistentRead": True,
        }
        while True:
            resp = self.table.query(**kwargs)
            rows.extend(self._hydrate_row(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return rows

    # ------------------------------------------------- decision transaction
    def finalize_decision(
        self,
        review: Review,
        decision: Decision,
        *,
        new_status: ReviewStatus,
        expected_version: int,
        idempotency: IdempotencyRecord,
        decider_assignee_type: AssignmentType,
        decider_assignee_id: str | None,
        routed_decision: str,
        now_iso: str,
        last_subject: tuple[str, SubjectDecision] | None = None,
    ) -> None:
        """Four-item finalizing decision transaction.

        ``last_subject``: the segmented review's final subject decision rides in
        the SAME transaction as the aggregate status, so the review can never be left with
        every subject decided and its status still open. The subject row is the first
        item; a cancellation whose first reason is ``ConditionalCheckFailed`` means that
        subject was already decided.

        Items: (1) review ``METADATA`` — conditional ``version = expected AND
        status non-terminal``, bump version, set status + GSI4SK; (2) the
        decision record; (3) the caller-bound idempotency record; (4) the
        deciding reviewer's own assignment-row closure (REMOVE GSI2 keys, SET
        ``row_state = done``). This conditional write *is* the ``any``-rule
        enforcement — losers get a cancellation the caller maps to 409.
        """
        pk = keys.review_pk(self.tenant_id, review.review_id)
        review_gsi4sk = (
            keys.asset_gsi4sk(review.review_id, new_status.value) if review.assets else None
        )

        counts_add = ""
        bucket_name: dict[str, str] = {}
        if last_subject is not None:
            counts_add = " ADD subject_counts.decided :one, subject_counts.#bucket :one"
            bucket_name = {"#bucket": _subject_bucket(last_subject[1])}
        review_update: dict[str, Any] = {
            "Update": {
                "TableName": self.table_name,
                "Key": self._marshal({"PK": pk, "SK": keys.METADATA_SK}),
                "UpdateExpression": (
                    # decided_by/decision stamp the item so detail responses and
                    # the projection can render decision provenance —
                    # without this, human decisions left both permanently null.
                    "SET #status = :s, #version = :nv, updated_at = :t, "
                    "decided_by = :db, #decision = :dv"
                    + (", GSI4SK = :g4" if review_gsi4sk else "")
                    + counts_add
                ),
                # Only an OPEN review can be finalized. Excluding just the terminal set
                # let a ``changes_requested`` review be approved before resubmission,
                # spending a task token the request_changes callback already used.
                # ``changes_requested -> *`` is illegal except resubmit.
                "ConditionExpression": (
                    f"#version = :ev AND #status IN ({_from_placeholders(new_status, 'open')})"
                ),
                "ExpressionAttributeNames": {
                    "#status": "status",
                    "#version": "version",
                    "#decision": "decision",
                    **bucket_name,
                },
                "ExpressionAttributeValues": self._marshal(
                    {
                        ":s": new_status.value,
                        ":nv": expected_version + 1,
                        ":ev": expected_version,
                        ":t": now_iso,
                        ":db": decision.decided_by,
                        ":dv": routed_decision,
                        **({":g4": review_gsi4sk} if review_gsi4sk else {}),
                        **({":one": 1} if last_subject is not None else {}),
                        **_from_values(new_status, "open"),
                    }
                ),
            }
        }

        decision_item = {
            "PK": pk,
            "SK": keys.decision_sk(decision.decided_by, decision.decided_at or now_iso),
            "entity_type": "DECISION",
            **decision.model_dump(mode="json", exclude_none=True),
        }

        # 4th item — the deciding reviewer's own OPEN assignment row. Deciders are
        # always user assignees (a claim makes the claimant one); the queue row is closed
        # with the other open rows by the indexer at the finalizing transition. Conditioned on ``row_state = active`` so the row is the authority for
        # "may act this cycle" (invariant I3): a reviewer whose row was skipped, reassigned
        # or superseded cannot decide through a stale ``review.assignees``, and the update
        # can never create a row. ``None`` (an admin with no assignment) omits the item.
        row_closure = None
        if decider_assignee_id:
            decider_sk = self._row_sk(decider_assignee_type, decider_assignee_id)
            row_closure = {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": pk, "SK": decider_sk}),
                    "UpdateExpression": (
                        "SET row_state = :done, closed_at = :t REMOVE GSI2PK, GSI2SK"
                    ),
                    "ConditionExpression": "row_state = :active",
                    "ExpressionAttributeValues": self._marshal(
                        {
                            ":done": RowState.DONE.value,
                            ":t": now_iso,
                            ":active": RowState.ACTIVE.value,
                        }
                    ),
                }
            }

        transact_items: list[dict[str, Any]] = []
        if last_subject is not None:
            transact_items.append(
                self._subject_row_update(
                    pk, last_subject[0], last_subject[1], decision.decided_by, now_iso
                )
            )
        transact_items += [
            review_update,
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(decision_item),
                }
            },
            self._idempotency_put(idempotency),
        ]
        if row_closure is not None:
            transact_items.append(row_closure)
        idem_index = len(transact_items) - (2 if row_closure is not None else 1)
        try:
            self.client.transact_write_items(TransactItems=transact_items)
        except self.client.exceptions.TransactionCanceledException as exc:
            self._raise_if_key_taken(exc.response.get("CancellationReasons") or [], idem_index, exc)
            raise

    class SubjectAlreadyDecided(Exception):
        """The subject already has a decision row (or the review moved; see subclass)."""

    class DeciderNotAssigned(Exception):
        """The decider's assignment row closed (skipped/reassigned) before the write."""

    class ReviewVersionMoved(SubjectAlreadyDecided):
        """The subject is still undecided but the review moved — retry on a fresh read.

        A subclass so a caller that does not retry still maps it to the 409 it always did.
        """

    def apply_subject_decision(
        self,
        review_id: str,
        *,
        subject_key: str,
        decision: SubjectDecision,
        decided_by: str,
        expected_version: int,
        now_iso: str,
        decision_record: Decision | None = None,
        idempotency: IdempotencyRecord | None = None,
        decider_assignee_type: AssignmentType | None = None,
        decider_assignee_id: str | None = None,
    ) -> None:
        """Per-subject decision as its own row.

        The audit decision record and the caller's idempotency record commit with the
        subject row, so a retry after a crash replays the stored response instead
        of being told its own subject was already decided.

        One transaction: the subject's ``SUBJECT#{key}`` row gets its decision, conditional
        on having none yet (first-decision-wins per subject), and the review item's ``version`` is bumped
        and its aggregate ``subject_counts`` advanced, conditional on the expected
        version. A cancelled transaction — subject already decided, or version moved —
        raises :class:`SubjectAlreadyDecided`, which the route maps to 409.
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        bucket = _subject_bucket(decision)
        extra: list[dict[str, Any]] = []
        if decider_assignee_id:
            # Item 2: the decider's own row must still be open (invariant I3), exactly as
            # in finalize_decision. A skip closes the row without moving the version.
            extra.append(
                {
                    "ConditionCheck": {
                        "TableName": self.table_name,
                        "Key": self._marshal(
                            {
                                "PK": pk,
                                "SK": self._decider_sk(decider_assignee_type, decider_assignee_id),
                            }
                        ),
                        "ConditionExpression": "row_state = :active",
                        "ExpressionAttributeValues": self._marshal(
                            {":active": RowState.ACTIVE.value}
                        ),
                    }
                }
            )
        if decision_record is not None:
            extra.append(
                {
                    "Put": {
                        "TableName": self.table_name,
                        "Item": self._marshal(
                            {
                                "PK": pk,
                                "SK": keys.decision_sk(
                                    decision_record.decided_by,
                                    decision_record.decided_at or now_iso,
                                ),
                                "entity_type": "DECISION",
                                **decision_record.model_dump(mode="json", exclude_none=True),
                            }
                        ),
                    }
                }
            )
        idem_index = None
        if idempotency is not None:
            idem_index = 2 + len(extra)
            extra.append(self._idempotency_put(idempotency))
        try:
            self.client.transact_write_items(
                TransactItems=[
                    self._subject_row_update(pk, subject_key, decision, decided_by, now_iso),
                    {
                        "Update": {
                            "TableName": self.table_name,
                            "Key": self._marshal({"PK": pk, "SK": keys.METADATA_SK}),
                            "UpdateExpression": (
                                "SET #version = :nv, updated_at = :t "
                                "ADD subject_counts.decided :one, subject_counts.#bucket :one"
                            ),
                            # Open reviews only: a subject cannot be decided on a
                            # review that is changes_requested or terminal.
                            "ConditionExpression": (
                                "#version = :ev AND #status IN (:open0, :open1)"
                            ),
                            "ExpressionAttributeNames": {
                                "#version": "version",
                                "#bucket": bucket,
                                "#status": "status",
                            },
                            "ExpressionAttributeValues": self._marshal(
                                {
                                    ":nv": expected_version + 1,
                                    ":ev": expected_version,
                                    ":t": now_iso,
                                    ":one": 1,
                                    ":open0": ReviewStatus.PENDING.value,
                                    ":open1": ReviewStatus.IN_PROGRESS.value,
                                }
                            ),
                        }
                    },
                    *extra,
                ]
            )
        except self.client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons") or []
            self._raise_if_key_taken(reasons, idem_index, exc)
            row_refused = bool(reasons) and reasons[0].get("Code") == "ConditionalCheckFailed"
            decider_refused = (
                bool(decider_assignee_id)
                and len(reasons) > 2
                and reasons[2].get("Code") == "ConditionalCheckFailed"
            )
            if decider_refused and not row_refused:
                raise self.DeciderNotAssigned(
                    f"the decider's assignment on {review_id!r} is no longer open"
                ) from exc
            if reasons and not row_refused:
                # Only the version guard failed: another subject was decided meanwhile.
                raise self.ReviewVersionMoved(
                    f"review {review_id!r} moved while deciding {subject_key!r}"
                ) from exc
            raise self.SubjectAlreadyDecided(
                f"subject {subject_key!r} was already decided"
            ) from exc

    def _decider_sk(self, assignee_type: AssignmentType | None, assignee_id: str) -> str:
        return self._row_sk(assignee_type or AssignmentType.USER, assignee_id)

    def _subject_row_update(
        self, pk: str, subject_key: str, decision: SubjectDecision, decided_by: str, now_iso: str
    ) -> dict[str, Any]:
        """The subject's own row: it must exist (a declared subject) and carry no decision
        yet — first-decision-wins per subject."""
        return {
            "Update": {
                "TableName": self.table_name,
                "Key": self._marshal({"PK": pk, "SK": keys.subject_sk(subject_key)}),
                "UpdateExpression": "SET decision = :d, decided_by = :by, decided_at = :t",
                "ConditionExpression": "attribute_exists(SK) AND attribute_not_exists(decision)",
                "ExpressionAttributeValues": self._marshal(
                    {":d": decision.value, ":by": decided_by, ":t": now_iso}
                ),
            }
        }

    @staticmethod
    def subject_already_decided(exc: Exception) -> bool:
        """Whether a cancelled subject transaction failed on the subject row (item 0)."""
        reasons = getattr(exc, "response", {}).get("CancellationReasons") or []
        return bool(reasons) and reasons[0].get("Code") == "ConditionalCheckFailed"

    def commit_deferral(
        self,
        review_id: str,
        *,
        expected_version: int,
        attrs: dict[str, Any],
        remove: tuple[str, ...],
        decision_record: Decision,
        idempotency: IdempotencyRecord,
        decider_assignee_type: AssignmentType | None,
        decider_assignee_id: str | None,
        now_iso: str,
    ) -> bool:
        """Record an identity deferral in ONE transaction.

        The metadata stamp (version-guarded), the audit decision record, the caller's
        idempotency record (unused key only) and, for an assigned decider, a check that
        their row is still open. Written separately, a second request could reuse the key
        between the stamp and the idempotency write and have its response overwritten,
        and a reviewer skipped mid-request could still move the deadline.

        Returns False when the version moved. Raises :class:`DeciderNotAssigned` or
        :class:`IdempotencyKeyTaken` for those refusals.
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        set_parts = ["#version = :nv", "updated_at = :t"]
        names: dict[str, str] = {"#version": "version"}
        values: dict[str, Any] = {
            ":nv": expected_version + 1,
            ":ev": expected_version,
            ":t": now_iso,
        }
        for i, (attr, val) in enumerate(sorted(attrs.items())):
            names[f"#u{i}"] = attr
            set_parts.append(f"#u{i} = :u{i}")
            values[f":u{i}"] = val
        removes = []
        for i, attr in enumerate(remove):
            names[f"#x{i}"] = attr
            removes.append(f"#x{i}")
        items: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": pk, "SK": keys.METADATA_SK}),
                    "UpdateExpression": "SET "
                    + ", ".join(set_parts)
                    + (" REMOVE " + ", ".join(removes) if removes else ""),
                    "ConditionExpression": "#version = :ev",
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": self._marshal(values),
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(
                        {
                            "PK": pk,
                            "SK": keys.decision_sk(
                                decision_record.decided_by, decision_record.decided_at or now_iso
                            ),
                            "entity_type": "DECISION",
                            **decision_record.model_dump(mode="json", exclude_none=True),
                        }
                    ),
                }
            },
            self._idempotency_put(idempotency),
        ]
        if decider_assignee_id:
            items.append(
                {
                    "ConditionCheck": {
                        "TableName": self.table_name,
                        "Key": self._marshal(
                            {
                                "PK": pk,
                                "SK": self._decider_sk(decider_assignee_type, decider_assignee_id),
                            }
                        ),
                        "ConditionExpression": "row_state = :active",
                        "ExpressionAttributeValues": self._marshal(
                            {":active": RowState.ACTIVE.value}
                        ),
                    }
                }
            )
        try:
            self.client.transact_write_items(TransactItems=items)
        except self.client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons") or []

            def failed(index: int) -> bool:
                return (
                    len(reasons) > index and reasons[index].get("Code") == "ConditionalCheckFailed"
                )

            if failed(0):
                return False
            self._raise_if_key_taken(reasons, 2, exc)
            if decider_assignee_id and failed(3):
                raise self.DeciderNotAssigned(
                    f"the decider's assignment on {review_id!r} is no longer open"
                ) from exc
            raise
        return True

    class IdempotencyKeyTaken(Exception):
        """Another request committed under the same idempotency key first."""

    def _idempotency_put(self, record: IdempotencyRecord) -> dict[str, Any]:
        """The idempotency record, written only if the key is still unused.

        Two requests carrying one key can both find it absent and race. Unconditioned,
        the loser overwrote the winner's stored response with its own and committed a
        second decision under the same key.
        """
        return {
            "Put": {
                "TableName": self.table_name,
                "Item": self._marshal(self._idempotency_item(record)),
                "ConditionExpression": "attribute_not_exists(SK)",
            }
        }

    def _raise_if_key_taken(self, reasons: list, idem_index: int | None, exc: Exception) -> None:
        if (
            idem_index is not None
            and len(reasons) > idem_index
            and reasons[idem_index].get("Code") == "ConditionalCheckFailed"
        ):
            raise self.IdempotencyKeyTaken("idempotency key already used") from exc

    # ------------------------------------------------------ idempotency
    def _idempotency_item(self, record: IdempotencyRecord) -> dict[str, Any]:
        pk = keys.review_pk(self.tenant_id, record.review_id)
        return {
            "PK": pk,
            "SK": keys.idempotency_sk(record.idempotency_key),
            "entity_type": "IDEMPOTENCY",
            **record.model_dump(mode="json", exclude_none=True),
        }

    def get_idempotency(self, review_id: str, key: str) -> IdempotencyRecord | None:
        """Fetch a caller-bound idempotency record."""
        pk = keys.review_pk(self.tenant_id, review_id)
        # Consistent: a concurrent winner's record must be visible to the replay that
        # follows a lost key race (IdempotencyKeyTaken).
        resp = self.table.get_item(
            Key={"PK": pk, "SK": keys.idempotency_sk(key)}, ConsistentRead=True
        )
        item = resp.get("Item")
        return IdempotencyRecord.model_validate(item) if item else None

    def put_idempotency(self, record: IdempotencyRecord) -> None:
        """Persist an idempotency record (used by non-transactional replays)."""
        self.table.put_item(Item=_to_dynamo(self._idempotency_item(record)))

    def stamp_callback_delivered(self, review_id: str, delivered_at: str) -> None:
        """Stamp ``callback_delivered_at`` on the review after a successful
        SFN callback. Called by the sfn_callback module."""
        pk = keys.review_pk(self.tenant_id, review_id)
        self.table.update_item(
            Key={"PK": pk, "SK": keys.METADATA_SK},
            UpdateExpression="SET callback_delivered_at = :d",
            ExpressionAttributeValues={":d": delivered_at},
        )

    # ------------------------------------------------- worker status writes
    def transition(
        self,
        review: Review,
        *,
        new_status: ReviewStatus,
        now_iso: str,
        extra_attrs: dict[str, Any] | None = None,
        remove_attrs: tuple[str, ...] = (),
    ):
        """The status-transition gateway.

        Conditioned on ``version == review.version AND status IN allowed_from(new_status)``,
        both taken from the state machine, so no caller can write a transition the
        machine forbids. Bumps ``version``, sets ``updated_at``
        and GSI4SK, writes ``extra_attrs`` and removes ``remove_attrs`` in the same update.

        Returns a :class:`~domain.state_machine.TransitionResult`; on a failed condition a
        consistent re-read classifies it, so a worker can retry a lost race
        and skip one that is already settled.

        Remaining open assignment rows are NOT closed here — the METADATA MODIFY this
        write emits drives the Streams indexer's closure pass.
        """
        from domain.state_machine import TransitionResult, allowed_from

        sources = sorted(s.value for s in allowed_from(new_status))
        if not sources:
            return TransitionResult.ILLEGAL_FROM
        pk = keys.review_pk(self.tenant_id, review.review_id)
        expected_version = review.version
        set_parts = ["#status = :s", "#version = :nv", "updated_at = :t"]
        names: dict[str, str] = {"#status": "status", "#version": "version"}
        values: dict[str, Any] = {
            ":s": new_status.value,
            ":nv": expected_version + 1,
            ":ev": expected_version,
            ":t": now_iso,
        }
        if review.assets:
            set_parts.append("GSI4SK = :g4")
            values[":g4"] = keys.asset_gsi4sk(review.review_id, new_status.value)
        for i, (attr, val) in enumerate(sorted((extra_attrs or {}).items())):
            nk = f"#e{i}"
            names[nk] = attr
            set_parts.append(f"{nk} = :e{i}")
            values[f":e{i}"] = val
        removes = []
        for i, attr in enumerate(remove_attrs):
            names[f"#r{i}"] = attr
            removes.append(f"#r{i}")
        for i, src in enumerate(sources):
            values[f":f{i}"] = src
        cond = (
            "#version = :ev AND #status IN ("
            + ", ".join(f":f{i}" for i in range(len(sources)))
            + ")"
        )
        update = (
            "SET " + ", ".join(set_parts) + (" REMOVE " + ", ".join(removes) if removes else "")
        )
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression=update,
                ConditionExpression=cond,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=_to_dynamo(values),
            )
            return TransitionResult.APPLIED
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            current = self.get_review(review.review_id)
            if current is None or current.status not in allowed_from(new_status):
                if current is not None and current.status == new_status:
                    return TransitionResult.ALREADY_IN_TARGET
                return TransitionResult.ILLEGAL_FROM
            return TransitionResult.VERSION_MOVED

    def transition_status(
        self,
        review: Review,
        *,
        new_status: ReviewStatus,
        now_iso: str,
        extra_attrs: dict[str, Any] | None = None,
    ) -> bool:
        """:meth:`transition`, reduced to "did this call apply it"."""
        from domain.state_machine import TransitionResult

        result = self.transition(
            review, new_status=new_status, now_iso=now_iso, extra_attrs=extra_attrs
        )
        return result is TransitionResult.APPLIED

    def transition_with_retry(
        self,
        review: Review,
        *,
        new_status: ReviewStatus,
        now_iso: str,
        extra_attrs: dict[str, Any] | None = None,
        attempts: int = 3,
    ) -> tuple[Any, Review]:
        """Apply a transition that must not be lost to an unrelated version bump.

        Starts from a consistent read (GSI-hydrated reviews lag), and re-reads and retries
        only on ``VERSION_MOVED``. Returns the final result and the review it applied to.
        """
        from domain.state_machine import TransitionResult

        current = self.get_review(review.review_id) or review
        result = TransitionResult.VERSION_MOVED
        for _ in range(attempts):
            result = self.transition(
                current, new_status=new_status, now_iso=now_iso, extra_attrs=extra_attrs
            )
            if result is not TransitionResult.VERSION_MOVED:
                break
            current = self.get_review(review.review_id) or current
        return result, current

    def set_identity_proposal_fields(self, review_id: str, **fields: Any) -> bool:
        """Set fields inside an ``identity.proposal`` item's payload (person-faces).

        Used for ``apply_error`` on a decided (terminal) item, which no status transition
        may touch. Bumps ``version`` so the projection's last-writer-wins guard re-indexes
        it. Returns ``False`` when the item or its payload is gone.
        """
        if not fields:
            return False
        pk = keys.review_pk(self.tenant_id, review_id)
        names: dict[str, str] = {"#p": "identity_proposal", "#version": "version"}
        values: dict[str, Any] = {
            ":one": 1,
            ":t": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        parts = ["#version = #version + :one", "updated_at = :t"]
        for i, (name, value) in enumerate(sorted(fields.items())):
            names[f"#f{i}"] = name
            values[f":v{i}"] = value
            parts.append(f"#p.#f{i} = :v{i}")
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression="SET " + ", ".join(parts),
                ConditionExpression="attribute_exists(#p)",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=_to_dynamo(values),
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def refresh_identity_proposal_evidence(
        self, review_id: str, *, evidence: list[dict[str, Any]], context: dict[str, Any], rev: int
    ) -> bool:
        """Replace an open ``identity.proposal`` item's evidence and context.

        The entities domain republishes ``IdentityProposalOpened`` when a ``name.variant``
        proposal gains an agreement; ``rev`` is the row's ``agreement_rev``. The write is
        conditioned on the item being open (``pending`` or ``in_progress``) and on its
        stored ``context.agreement_rev`` being older, so a redelivered or reordered event
        never replaces newer evidence and a decided item is never touched. Bumps ``version``
        so the projection re-indexes it. Returns whether the item changed.
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression=(
                    "SET #p.#e = :e, #p.#c = :c, #version = #version + :one, updated_at = :t"
                ),
                ConditionExpression=(
                    "attribute_exists(#p) AND #status IN (:pending, :ip) AND "
                    "(attribute_not_exists(#p.#c.#rev) OR #p.#c.#rev < :rev)"
                ),
                ExpressionAttributeNames={
                    "#p": "identity_proposal",
                    "#e": "evidence",
                    "#c": "context",
                    "#rev": "agreement_rev",
                    "#status": "status",
                    "#version": "version",
                },
                ExpressionAttributeValues=_to_dynamo(
                    {
                        ":e": evidence,
                        ":c": context,
                        ":rev": rev,
                        ":one": 1,
                        ":t": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        ":pending": ReviewStatus.PENDING.value,
                        ":ip": ReviewStatus.IN_PROGRESS.value,
                    }
                ),
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def put_latest_identity_snapshot(
        self, review_id: str, *, evidence: list[dict[str, Any]], context: dict[str, Any], rev: int
    ) -> bool:
        """Keep the newest evidence and context of a proposal on its root item.

        Separate from the item's own payload, so a terminal root, which no refresh may
        touch, still carries the newest snapshot for a retry item created later. Only a
        newer ``rev`` replaces it; the status is not checked.
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression="SET #snap = :s",
                ConditionExpression=(
                    "attribute_exists(identity_proposal) AND "
                    "(attribute_not_exists(#snap) OR #snap.#rev < :rev)"
                ),
                ExpressionAttributeNames={"#snap": "identity_proposal_latest", "#rev": "rev"},
                ExpressionAttributeValues=_to_dynamo(
                    {":s": {"evidence": evidence, "context": context, "rev": rev}, ":rev": rev}
                ),
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def get_latest_identity_snapshot(self, review_id: str) -> dict[str, Any] | None:
        """The root item's newest proposal snapshot (``{evidence, context, rev}``), if any."""
        pk = keys.review_pk(self.tenant_id, review_id)
        item = (
            self.table.get_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                ProjectionExpression="#snap",
                ExpressionAttributeNames={"#snap": "identity_proposal_latest"},
                ConsistentRead=True,
            ).get("Item")
            or {}
        )
        snapshot = item.get("identity_proposal_latest")
        return _from_dynamo(snapshot) if isinstance(snapshot, dict) else None

    def mark_sla_breached(self, review: Review, *, breached_at: str, needs_staffing: bool) -> bool:
        """One-time SLA-breach flag, idempotent via a conditional write.

        Conditioned on ``attribute_not_exists(sla_breached_at)`` so ``ReviewSlaBreached``
        publishes exactly once even if the SLA schedule fires more than once or the
        SFN heartbeat reconciler races it. Sets ``sla_breached_at``, ``is_overdue``,
        and ``needs_staffing``. Returns True the first time (caller publishes),
        False on the idempotent no-op. Does not bump ``version`` (a breach flag is
        display metadata; the indexer recomputes ``is_overdue`` from ``due_at``).
        """
        pk = keys.review_pk(self.tenant_id, review.review_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression=(
                    "SET sla_breached_at = :b, is_overdue = :o, "
                    "needs_staffing = :n, updated_at = :b"
                ),
                # Open reviews only: a decision that wins the race must not leave
                # a closed review flagged overdue or announce a breach for it. And only
                # for the deadline the worker observed: a deferral or due-date edit that
                # moved it meanwhile cleared the breach for a NEW deadline, which a stale
                # worker must not re-flag.
                ConditionExpression=(
                    "attribute_not_exists(sla_breached_at) AND #status IN (:p, :ip) AND "
                    + ("due_at = :due" if review.due_at else "attribute_not_exists(due_at)")
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":b": breached_at,
                    ":o": True,
                    ":n": needs_staffing,
                    ":p": ReviewStatus.PENDING.value,
                    ":ip": ReviewStatus.IN_PROGRESS.value,
                    **({":due": review.due_at} if review.due_at else {}),
                },
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def scan_review_metadata(self) -> list[Review]:
        """Scan every review ``METADATA`` item (reindex self-heal).

        Tenant-agnostic — the on-demand reindex rebuilds the whole projection, so
        it sweeps the base table (not a tenant partition). Filters on the
        ``METADATA`` SK so child rows never hydrate as reviews.
        """
        reviews: list[Review] = []
        kwargs: dict[str, Any] = {
            "FilterExpression": "SK = :m",
            "ExpressionAttributeValues": {":m": keys.METADATA_SK},
            # A reindex must not read older versions than the stream already indexed.
            "ConsistentRead": True,
        }
        while True:
            resp = self.table.scan(**kwargs)
            reviews.extend(Review.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return reviews

    def list_decisions(self, review_id: str) -> list[Decision]:
        """All DECISION# records for a review, newest first (history).

        Decision SKs are ``DECISION#{userId}#{decidedAt}``; descending SK order
        approximates newest-first (exact within a user; cycles are small).
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        decisions: list[Decision] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "DECISION#"},
            "ScanIndexForward": False,
        }
        # Every page: a long-lived review's history outgrows one 1 MB page.
        while True:
            resp = self.table.query(**kwargs)
            decisions.extend(Decision.model_validate(i) for i in resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        # Exact newest-first regardless of the user segment in the SK.
        decisions.sort(key=lambda d: d.decided_at or "", reverse=True)
        return decisions

    def latest_decision(self, review_id: str) -> Decision | None:
        """Return the most recent DECISION# record for a review, or None.

        Used by the idempotent decision-replay path to rebuild the
        workflow callback payload (verb/notes/decidedBy) and the change-request
        instructions.
        """
        decisions = self.list_decisions(review_id)
        return decisions[0] if decisions else None

    # ------------------------------------------------------ actor-loop read
    def list_actor_candidates(
        self, user_id: str, *, page_size: int = 30, cursor: str | None = None
    ) -> tuple[list[Review], str | None]:
        """My Reviews: the open reviews assigned to ``user_id``."""
        return self.list_partitions(
            [keys.assignee_user_gsi2pk(self.tenant_id, user_id)],
            page_size=page_size,
            cursor=cursor,
        )

    def list_queue_reviews(
        self,
        queue_id: str,
        *,
        page_size: int = 30,
        cursor: str | None = None,
        accept: Callable[[Review], bool] | None = None,
    ) -> tuple[list[Review], str | None]:
        """The open reviews in a queue, in priority then SLA order."""
        return self.list_partitions(
            [keys.queue_work_gsi2pk(self.tenant_id, queue_id)],
            page_size=page_size,
            cursor=cursor,
            accept=accept,
        )

    def list_partitions(
        self,
        gsi2_pks: list[str],
        *,
        page_size: int = 30,
        cursor: str | None = None,
        accept: Callable[[Review], bool] | None = None,
    ) -> tuple[list[Review], str | None]:
        """Authoritative read of one or more GSI2 partitions.

        A k-way merge over the partitions in GSI2SK order (priority, then SLA; the first
        partition wins ties). ``accept`` filters candidates after the open-status check
        (Next uses it to skip reviews the caller cannot take). Each partition is
        read lazily, one bounded page at a time: the old loop read EVERY open
        row of the user and all their teams on every request, then sliced by offset.

        Candidates are re-validated against the review items with ``BatchGetItem`` in
        windows of :data:`_ACTOR_WINDOW`, skipping non-actionable ones, until the page is
        full or :data:`_ACTOR_MAX_EXAMINED` candidates were looked at (three
        non-actionable rows used to end the search). The cursor records the last row
        consumed in each partition, so closing rows cannot shift later pages.
        """
        import heapq

        after = self._decode_actor_cursor(cursor) if cursor else {}
        partitions = [
            _GsiPartition(self, pk, is_user=(i == 0), start_key=after.get(pk))
            for i, pk in enumerate(dict.fromkeys(gsi2_pks))
        ]
        heap: list[tuple[str, int, int]] = []
        for index, part in enumerate(partitions):
            head = part.peek()
            if head is not None:
                heap.append((head["GSI2SK"], 0 if part.is_user else 1, index))
        heapq.heapify(heap)

        consumed: dict[str, dict[str, str]] = dict(after)
        served: list[Review] = []
        seen: set[str] = set()
        examined = 0
        stalled = False
        while heap and len(served) < page_size and examined < _ACTOR_MAX_EXAMINED and not stalled:
            # Sized to what is still missing (a few spare for skips), capped at the window.
            want = min(_ACTOR_WINDOW, max(page_size - len(served), _ACTOR_MIN_WINDOW))
            window: list[tuple[_GsiPartition, dict[str, Any]]] = []
            while heap and len(window) < want:
                _, _, index = heapq.heappop(heap)
                part = partitions[index]
                window.append((part, part.pop()))
                head = part.peek()
                if head is not None:
                    heapq.heappush(heap, (head["GSI2SK"], 0 if part.is_user else 1, index))
            fetched, unprocessed = self._batch_get_reviews_with_unprocessed(
                [i["review_id"] for _, i in window]
            )
            by_id = {r.review_id: r for r in fetched}
            unconsumed: list[tuple[_GsiPartition, dict[str, Any]]] = []
            for part, item in window:
                if unconsumed and not (len(served) >= page_size):
                    unconsumed.append((part, item))
                    continue
                if item["review_id"] in unprocessed:
                    # A throttled lookup is not an answer: stop here so the next page
                    # retries this candidate instead of skipping it and all after it.
                    stalled = True
                    unconsumed.append((part, item))
                    continue
                if len(served) >= page_size and item["review_id"] not in seen:
                    # Not consumed: the next page starts here. A second row of a review
                    # already served (its direct and team rows share one sort key) IS
                    # consumed, so the next page does not serve that review again.
                    unconsumed.append((part, item))
                    continue
                examined += 1
                consumed[part.gsi2_pk] = part.key_of(item)
                review = by_id.get(item["review_id"])
                if review is None or review.review_id in seen or not self._is_actionable(review):
                    continue
                if accept is not None and not accept(review):
                    continue
                seen.add(review.review_id)
                served.append(review)
            # Back into their partitions, last first, so each keeps its order (has-more).
            for part, item in reversed(unconsumed):
                part.unpop(item)

        # A review served on this page may still have its twin row (direct + team share
        # one sort key) at the head of another partition, outside the last window.
        # Consume it now, or the next page starts with a review already served.
        for part in partitions:
            while not stalled:
                head = part.peek()
                if head is None or head["review_id"] not in seen:
                    break
                consumed[part.gsi2_pk] = part.key_of(part.pop())

        more = any(part.peek() is not None for part in partitions)
        next_cursor = self._encode_cursor({"after": consumed}) if more else None
        return served, next_cursor

    @classmethod
    def _decode_actor_cursor(cls, cursor: str) -> dict[str, dict[str, str]]:
        """The per-partition resume keys, or 400 ``INVALID_CURSOR``."""
        import binascii

        from domain.errors import InvalidCursorError

        try:
            payload = cls._decode_cursor(cursor)
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise InvalidCursorError() from exc
        after = payload.get("after") if isinstance(payload, dict) else None
        if not isinstance(after, dict):
            raise InvalidCursorError()
        for pk, key in after.items():
            if not (
                isinstance(key, dict)
                and set(key) == {"PK", "SK", "GSI2PK", "GSI2SK"}
                and all(isinstance(v, str) for v in key.values())
                and key["GSI2PK"] == pk
            ):
                raise InvalidCursorError()
        return after

    def _batch_get_reviews(self, review_ids: list[str]) -> list[Review]:
        return self._batch_get_reviews_with_unprocessed(review_ids)[0]

    def _batch_get_reviews_with_unprocessed(
        self, review_ids: list[str]
    ) -> tuple[list[Review], set[str]]:
        """Fetch review items; also return the ids still unprocessed after the retries."""
        if not review_ids:
            return [], set()
        # De-dup while preserving encounter order.
        seen: set[str] = set()
        unique_ids = [rid for rid in review_ids if not (rid in seen or seen.add(rid))]
        key_list = [
            {"PK": keys.review_pk(self.tenant_id, rid), "SK": keys.METADATA_SK}
            for rid in unique_ids
        ]
        reviews: list[Review] = []
        pending = key_list
        for _ in range(_BATCH_GET_RETRIES):
            if not pending:
                break
            batch = self._dynamodb_batch_get(pending)
            reviews.extend(Review.model_validate(i) for i in batch["items"])
            pending = batch["unprocessed"]
        by_pk = {keys.review_pk(self.tenant_id, rid): rid for rid in unique_ids}
        unprocessed = {by_pk[k["PK"]] for k in pending if k["PK"] in by_pk}
        return reviews, unprocessed

    def _dynamodb_batch_get(self, key_list: list[dict[str, str]]) -> dict[str, Any]:
        """BatchGetItem via the resource, returning items + unprocessed keys."""
        resp = (self._dynamodb or _dynamodb).batch_get_item(
            RequestItems={self.table_name: {"Keys": key_list}}
        )
        items = resp.get("Responses", {}).get(self.table_name, [])
        unprocessed = resp.get("UnprocessedKeys", {}).get(self.table_name, {}).get("Keys", [])
        return {"items": items, "unprocessed": unprocessed}

    @staticmethod
    def _is_actionable(review: Review) -> bool:
        """A candidate is actionable if not in a decision-finalized/terminal state."""
        return review.status in (ReviewStatus.PENDING, ReviewStatus.IN_PROGRESS)

    # ------------------------------------------------------ GSI4 (asset)
    @staticmethod
    def _subject_id(item: dict[str, Any]) -> str | None:
        """The stored review's subject within the asset, or ``None`` for asset grain.

        Delegates to ``domain.services.subject_id_for`` — the SAME function the write path
        uses on the incoming command. The two are compared to each other, so a
        disagreement silently either blocks a legitimate review or lets a real duplicate
        through; sharing one implementation is what makes that impossible rather than
        merely unlikely. Read from the persisted payload rather than a separate column so
        there is nothing to keep in step.
        """
        naming = item.get("identity_naming") or {}
        merge = item.get("identity_merge") or {}
        return subject_id_for(
            run_id=(naming.get("candidate_ref") or {}).get("run_id"),
            cluster_id=(naming.get("candidate_ref") or {}).get("cluster_id"),
            left_entity_id=merge.get("left_entity_id"),
            right_entity_id=merge.get("right_entity_id"),
        )

    def find_active_reviews_for_asset(
        self, tenant_id: str, asset_id: str, type_id: str
    ) -> list[DuplicateMatch]:
        """Duplicate detection — GSI4 query for active same-type reviews."""
        gsi4pk = keys.asset_gsi4pk(tenant_id, asset_id)
        matches: list[DuplicateMatch] = []
        kwargs: dict[str, Any] = {
            "IndexName": keys_gsi4_index(),
            "KeyConditionExpression": "GSI4PK = :pk",
            "ExpressionAttributeValues": {":pk": gsi4pk},
        }
        while True:
            resp = self.table.query(**kwargs)
            for item in resp.get("Items", []):
                status = item.get("status", "")
                if status in _TERMINAL_VALUES:
                    continue
                if item.get("type_id") != type_id:
                    continue
                subjects = (
                    [
                        {
                            "ref": row["subject"].get("ref"),
                            "label": row["subject"].get("label"),
                            "provenance": row["subject"].get("provenance") or [],
                        }
                        for row in sorted(
                            self._subject_rows(item["review_id"]),
                            key=lambda r: int(r.get("ordinal", 0)),
                        )
                    ]
                    if (item.get("subject_counts") or {}).get("total")
                    else []
                )
                matches.append(
                    DuplicateMatch(
                        review_id=item["review_id"],
                        status=status,
                        workflow_execution_id=item.get("workflow_execution_id"),
                        step_token=item.get("step_token"),
                        subjects=subjects,
                        subject_id=self._subject_id(item),
                    )
                )
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return matches

    def find_reviews_referencing_asset(self, asset_id: str) -> list[Review]:
        """Asset-deletion fan-out — all reviews referencing the asset."""
        gsi4pk = keys.asset_gsi4pk(self.tenant_id, asset_id)
        reviews: list[Review] = []
        kwargs: dict[str, Any] = {
            "IndexName": keys_gsi4_index(),
            "KeyConditionExpression": "GSI4PK = :pk",
            "ExpressionAttributeValues": {":pk": gsi4pk},
        }
        while True:
            resp = self.table.query(**kwargs)
            reviews.extend(Review.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return reviews

    # ------------------------------------------- identity redaction
    def redact_identity_evidence(
        self,
        review: Review,
        *,
        entity_id: str,
        erasure_id: str,
        now_iso: str,
    ) -> bool:
        """Strip a person's evidence from one review's identity payload.

        The review is **not deleted**: a resolved decision is an audit record, and
        erasing the record of a decision is not what a right to erasure asks for. What
        goes is the personal data — the crop keys, the occurrences, the ranked matches
        and any name — while the decision, the actor and the timestamp remain.

        Written unconditionally rather than under a version guard. Every other write in
        this repository is optimistic-locked, and this one deliberately is not: an
        erasure must not lose a race with a concurrent decision and then report success
        to a worker that will never retry that review. The fields it clears are not
        fields a decision writes, so there is nothing for the two to fight over.

        Returns True when something was actually cleared, so the worker's count is a
        count of redactions rather than of reviews examined.
        """
        payload_field, cleared = _redacted_identity_payload(review, entity_id=entity_id)
        if not cleared:
            return False

        redactions = {
            "erasure_id": erasure_id,
            "entity_id": entity_id,
            "redacted_at": now_iso,
        }
        self.table.update_item(
            Key={
                "PK": keys.review_pk(self.tenant_id, review.review_id),
                "SK": keys.METADATA_SK,
            },
            UpdateExpression=(
                "SET #payload = :payload, updated_at = :t, "
                "identity_redactions = list_append(if_not_exists(identity_redactions, :empty), :r)"
            ),
            ExpressionAttributeNames={"#payload": payload_field},
            ExpressionAttributeValues=_to_dynamo(
                {
                    ":payload": cleared,
                    ":t": now_iso,
                    ":r": [redactions],
                    ":empty": [],
                }
            ),
        )
        return True

    # ------------------------------------------------------ types (collection)
    def get_review_type(self, tenant_id: str, type_id: str) -> ReviewType | None:
        pk = keys.review_types_pk(tenant_id)
        resp = self.table.get_item(Key={"PK": pk, "SK": keys.review_type_sk(type_id)})
        item = resp.get("Item")
        return ReviewType.model_validate(item) if item else None

    def list_review_types(self, tenant_id: str) -> list[ReviewType]:
        pk = keys.review_types_pk(tenant_id)
        types: list[ReviewType] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "TYPE#"},
        }
        while True:
            resp = self.table.query(**kwargs)
            types.extend(ReviewType.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return types

    def put_review_type(self, review_type: ReviewType) -> ReviewType:
        pk = keys.review_types_pk(review_type.tenant_id)
        item = {
            "PK": pk,
            "SK": keys.review_type_sk(review_type.type_id),
            "entity_type": "REVIEW_TYPE",
            **review_type.model_dump(mode="json", exclude_none=True),
        }
        self.table.put_item(Item=_to_dynamo(item))
        return review_type

    # ------------------------------------------------------ queues (collection)
    def get_queue(self, tenant_id: str, queue_id: str) -> Queue | None:
        pk = keys.review_queues_pk(tenant_id)
        resp = self.table.get_item(Key={"PK": pk, "SK": keys.review_queue_sk(queue_id)})
        item = resp.get("Item")
        return Queue.model_validate(item) if item else None

    def list_queues(self, tenant_id: str) -> list[Queue]:
        pk = keys.review_queues_pk(tenant_id)
        queues: list[Queue] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "QUEUE#"},
        }
        while True:
            resp = self.table.query(**kwargs)
            queues.extend(Queue.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return queues

    def _queue_item(self, queue: Queue) -> dict[str, Any]:
        return {
            "PK": keys.review_queues_pk(queue.tenant_id),
            "SK": keys.review_queue_sk(queue.queue_id),
            "entity_type": "REVIEW_QUEUE",
            **queue.model_dump(mode="json", exclude_none=True),
        }

    def create_queue(self, queue: Queue) -> bool:
        """Write a new queue; False when one with that id already exists (seeding)."""
        try:
            self.table.put_item(
                Item=_to_dynamo(self._queue_item(queue)),
                ConditionExpression="attribute_not_exists(PK)",
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def update_queue(self, queue: Queue, *, expected_version: int) -> bool:
        """Replace a queue if it is still at ``expected_version``; bumps the version."""
        updated = queue.model_copy(update={"version": expected_version + 1})
        try:
            self.table.put_item(
                Item=_to_dynamo(self._queue_item(updated)),
                ConditionExpression="attribute_exists(PK) AND #v = :ev",
                ExpressionAttributeNames={"#v": "version"},
                ExpressionAttributeValues={":ev": expected_version},
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def delete_queue(self, tenant_id: str, queue_id: str, *, expected_version: int) -> bool:
        """Delete a queue and its member rows. The caller checks it is empty and not system."""
        pk = keys.review_queues_pk(tenant_id)
        try:
            self.table.delete_item(
                Key={"PK": pk, "SK": keys.review_queue_sk(queue_id)},
                ConditionExpression="#v = :ev",
                ExpressionAttributeNames={"#v": "version"},
                ExpressionAttributeValues={":ev": expected_version},
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        for member in self.list_queue_members(tenant_id, queue_id):
            self.table.delete_item(
                Key={
                    "PK": pk,
                    "SK": keys.queue_member_sk(queue_id, member.kind.value, member.member_id),
                }
            )
        return True

    def queue_has_open_reviews(self, queue_id: str) -> bool:
        """Whether any open review row is in the queue's partition."""
        resp = self.table.query(
            IndexName=keys_gsi2_index(),
            KeyConditionExpression="GSI2PK = :pk",
            ExpressionAttributeValues={":pk": keys.queue_work_gsi2pk(self.tenant_id, queue_id)},
            Limit=1,
        )
        return bool(resp.get("Items"))

    # ------------------------------------------------- queue members
    def list_queue_members(self, tenant_id: str, queue_id: str) -> list[QueueMember]:
        pk = keys.review_queues_pk(tenant_id)
        out: list[QueueMember] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": keys.queue_members_prefix(queue_id)},
            "ConsistentRead": True,
        }
        while True:
            resp = self.table.query(**kwargs)
            out.extend(QueueMember.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return out
            kwargs["ExclusiveStartKey"] = last

    def list_all_queue_members(self, tenant_id: str) -> list[QueueMember]:
        """Every member row of every queue (one partition query; for membership checks)."""
        pk = keys.review_queues_pk(tenant_id)
        out: list[QueueMember] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": keys.QMEMBER_PREFIX},
        }
        while True:
            resp = self.table.query(**kwargs)
            out.extend(QueueMember.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return out
            kwargs["ExclusiveStartKey"] = last

    def replace_queue_members(
        self,
        queue: Queue,
        members: list[QueueMember],
        *,
        expected_version: int,
        now_iso: str,
    ) -> bool:
        """Set the queue's members to exactly ``members``, conditional on its version.

        Bumps the queue version in the same transaction, so two concurrent edits cannot
        both apply. Returns False when the queue moved on.
        """
        pk = keys.review_queues_pk(queue.tenant_id)
        current = {
            (m.kind, m.member_id): m
            for m in self.list_queue_members(queue.tenant_id, queue.queue_id)
        }
        wanted = {(m.kind, m.member_id): m for m in members}
        items: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": pk, "SK": keys.review_queue_sk(queue.queue_id)}),
                    "UpdateExpression": "SET #v = :nv, updated_at = :t",
                    "ConditionExpression": "#v = :ev",
                    "ExpressionAttributeNames": {"#v": "version"},
                    "ExpressionAttributeValues": self._marshal(
                        {":nv": expected_version + 1, ":ev": expected_version, ":t": now_iso}
                    ),
                }
            }
        ]
        for key, member in wanted.items():
            if key in current:
                continue
            items.append(
                {
                    "Put": {
                        "TableName": self.table_name,
                        "Item": self._marshal(
                            {
                                "PK": pk,
                                "SK": keys.queue_member_sk(
                                    queue.queue_id, member.kind.value, member.member_id
                                ),
                                "entity_type": "REVIEW_QUEUE_MEMBER",
                                **member.model_dump(mode="json", exclude_none=True),
                            }
                        ),
                    }
                }
            )
        for key, member in current.items():
            if key in wanted:
                continue
            items.append(
                {
                    "Delete": {
                        "TableName": self.table_name,
                        "Key": self._marshal(
                            {
                                "PK": pk,
                                "SK": keys.queue_member_sk(
                                    queue.queue_id, member.kind.value, member.member_id
                                ),
                            }
                        ),
                    }
                }
            )
        try:
            for start in range(0, len(items), _TRANSACT_MAX):
                # The version update rides in the first chunk; later chunks only add and
                # remove rows of an edit the first chunk already won.
                self.client.transact_write_items(TransactItems=items[start : start + _TRANSACT_MAX])
            return True
        except self.client.exceptions.TransactionCanceledException:
            return False

    # ------------------------------------------------- saved filters
    def _filter_item(self, flt: Filter) -> dict[str, Any]:
        return {
            "PK": keys.review_filters_pk(flt.tenant_id),
            "SK": keys.review_filter_sk(flt.filter_id),
            "entity_type": "REVIEW_FILTER",
            **flt.model_dump(mode="json", exclude_none=True),
        }

    def get_filter(self, tenant_id: str, filter_id: str) -> Filter | None:
        resp = self.table.get_item(
            Key={"PK": keys.review_filters_pk(tenant_id), "SK": keys.review_filter_sk(filter_id)}
        )
        item = resp.get("Item")
        return Filter.model_validate(item) if item else None

    def list_filters(self, tenant_id: str) -> list[Filter]:
        out: list[Filter] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {
                ":pk": keys.review_filters_pk(tenant_id),
                ":p": "FILTER#",
            },
        }
        while True:
            resp = self.table.query(**kwargs)
            out.extend(Filter.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return out
            kwargs["ExclusiveStartKey"] = last

    def create_filter(self, flt: Filter) -> bool:
        try:
            self.table.put_item(
                Item=_to_dynamo(self._filter_item(flt)),
                ConditionExpression="attribute_not_exists(PK)",
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def update_filter(self, flt: Filter, *, expected_version: int) -> bool:
        updated = flt.model_copy(update={"version": expected_version + 1})
        try:
            self.table.put_item(
                Item=_to_dynamo(self._filter_item(updated)),
                ConditionExpression="attribute_exists(PK) AND #v = :ev",
                ExpressionAttributeNames={"#v": "version"},
                ExpressionAttributeValues={":ev": expected_version},
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def delete_filter(self, tenant_id: str, filter_id: str, *, expected_version: int) -> bool:
        try:
            self.table.delete_item(
                Key={
                    "PK": keys.review_filters_pk(tenant_id),
                    "SK": keys.review_filter_sk(filter_id),
                },
                ConditionExpression="#v = :ev",
                ExpressionAttributeNames={"#v": "version"},
                ExpressionAttributeValues={":ev": expected_version},
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    # ------------------------------------------------- assignment changes (one transaction each)
    def _row_put(
        self, review: Review, assignee_id: str, kind: AssignmentType, by: str, now_iso: str
    ) -> dict[str, Any]:
        row = self._new_open_row(review, assignee_id, kind, by)
        row.assigned_at = now_iso
        return {
            "Put": {"TableName": self.table_name, "Item": self._marshal(self._assignment_item(row))}
        }

    def _row_close(
        self, review_id: str, assignee_id: str, kind: AssignmentType, state: RowState, now_iso: str
    ) -> dict[str, Any]:
        return {
            "Update": {
                "TableName": self.table_name,
                "Key": self._marshal(
                    {
                        "PK": keys.review_pk(self.tenant_id, review_id),
                        "SK": self._row_sk(kind, assignee_id),
                    }
                ),
                "UpdateExpression": "SET row_state = :s, closed_at = :t REMOVE GSI2PK, GSI2SK",
                "ExpressionAttributeValues": self._marshal({":s": state.value, ":t": now_iso}),
            }
        }

    def _item_update(
        self,
        review: Review,
        *,
        sets: dict[str, Any],
        removes: tuple[str, ...] = (),
        extra_condition: str = "",
        extra_values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The METADATA update of an assignment change: open status, expected version."""
        names = {"#version": "version", "#status": "status"}
        values: dict[str, Any] = {
            ":ev": review.version,
            ":nv": review.version + 1,
            ":pending": ReviewStatus.PENDING.value,
            ":ip": ReviewStatus.IN_PROGRESS.value,
            **(extra_values or {}),
        }
        parts = ["#version = :nv"]
        for i, (attr, value) in enumerate(sets.items()):
            names[f"#s{i}"] = attr
            values[f":s{i}"] = value
            parts.append(f"#s{i} = :s{i}")
        update = "SET " + ", ".join(parts)
        if removes:
            for i, attr in enumerate(removes):
                names[f"#r{i}"] = attr
            update += " REMOVE " + ", ".join(f"#r{i}" for i in range(len(removes)))
        condition = "#version = :ev AND #status IN (:pending, :ip)"
        if extra_condition:
            condition += f" AND ({extra_condition})"
        return {
            "Update": {
                "TableName": self.table_name,
                "Key": self._marshal(
                    dict(
                        zip(
                            ("PK", "SK"),
                            keys.review_metadata_keys(self.tenant_id, review.review_id),
                            strict=True,
                        )
                    )
                ),
                "UpdateExpression": update,
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": self._marshal(values),
            }
        }

    def _commit(self, items: list[dict[str, Any]]) -> bool:
        try:
            self.client.transact_write_items(TransactItems=items)
            return True
        except self.client.exceptions.TransactionCanceledException:
            return False

    def claim(self, review: Review, user_id: str, *, lease_minutes: int, now_iso: str) -> bool:
        """Make ``user_id`` the review's sole assignee through an expiring claim.

        Applies when the review is open, unchanged since read, and either unassigned, held
        by an expired claim, or already claimed by ``user_id`` (a renewal). One transaction:
        the item, the claimant's row, and the closure of an expired claimant's row.
        """
        expires = _plus_minutes(now_iso, lease_minutes)
        previous = review.claim_user_id
        mine = previous == user_id
        if review.assignees and not (previous and (mine or not review.claim_is_live(now_iso))):
            return False
        items = [
            self._item_update(
                review,
                sets={
                    "assignees": [user_id],
                    "claim_user_id": user_id,
                    "claim_expires_at": expires,
                    "status": ReviewStatus.IN_PROGRESS.value,
                    "updated_at": now_iso,
                    "needs_staffing": False,
                    # GSI4SK carries the status (keys.asset_gsi4sk); every status write
                    # must move it, or the asset index keeps the old one.
                    **(
                        {
                            "GSI4SK": keys.asset_gsi4sk(
                                review.review_id, ReviewStatus.IN_PROGRESS.value
                            )
                        }
                        if review.assets
                        else {}
                    ),
                },
            )
        ]
        if not mine:
            items.append(self._row_put(review, user_id, AssignmentType.USER, user_id, now_iso))
            if previous:
                items.append(
                    self._row_close(
                        review.review_id,
                        previous,
                        AssignmentType.USER,
                        RowState.REASSIGNED,
                        now_iso,
                    )
                )
        return self._commit(items)

    def renew_claim(
        self, review: Review, user_id: str, *, lease_minutes: int, now_iso: str
    ) -> bool:
        """Push a live claim's expiry out; False when ``user_id`` no longer holds it."""
        pk, sk = keys.review_metadata_keys(self.tenant_id, review.review_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression="SET claim_expires_at = :e",
                ConditionExpression="claim_user_id = :u AND claim_expires_at > :now",
                ExpressionAttributeValues={
                    ":e": _plus_minutes(now_iso, lease_minutes),
                    ":u": user_id,
                    ":now": now_iso,
                },
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def release(
        self, review: Review, user_id: str, *, now_iso: str, state: RowState = RowState.REASSIGNED
    ) -> bool:
        """Give a claimed review back to its queue (unassigned)."""
        if review.claim_user_id != user_id:
            return False
        items = [
            self._item_update(
                review,
                sets={"assignees": [], "updated_at": now_iso},
                removes=("claim_user_id", "claim_expires_at"),
                extra_condition="claim_user_id = :me",
                extra_values={":me": user_id},
            ),
            self._row_close(review.review_id, user_id, AssignmentType.USER, state, now_iso),
        ]
        return self._commit(items)

    def reassign(
        self,
        review: Review,
        assignees: list[str],
        *,
        by: str,
        now_iso: str,
        closed_state: RowState = RowState.REASSIGNED,
    ) -> bool:
        """Replace the review's assignees in one transaction (fixes the non-atomic reassign).

        Clears any claim: named assignees are producer-style (no expiry). An empty list
        returns the review to its queue.
        """
        old, new = set(review.assignees), list(dict.fromkeys(assignees))
        items = [
            self._item_update(
                review,
                sets={"assignees": new, "updated_at": now_iso},
                removes=("claim_user_id", "claim_expires_at"),
            )
        ]
        items += [
            self._row_put(review, u, AssignmentType.USER, by, now_iso) for u in new if u not in old
        ]
        items += [
            self._row_close(review.review_id, u, AssignmentType.USER, closed_state, now_iso)
            for u in old
            if u not in new
        ]
        if len(items) > _TRANSACT_MAX:
            raise ValueError("too many assignee changes for one transaction")
        return self._commit(items)

    def move(self, review: Review, queue_id: str, *, by: str, now_iso: str) -> bool:
        """Move a review to another queue, unassigned; its assignees' rows close."""
        if queue_id == review.queue_id:
            return True
        moved = review.model_copy(update={"queue_id": queue_id})
        items = [
            self._item_update(
                review,
                sets={"queue_id": queue_id, "assignees": [], "updated_at": now_iso},
                removes=("claim_user_id", "claim_expires_at"),
            ),
            self._row_put(moved, queue_id, AssignmentType.QUEUE, by, now_iso),
            self._row_close(
                review.review_id,
                review.queue_id,
                AssignmentType.QUEUE,
                RowState.REASSIGNED,
                now_iso,
            ),
        ]
        items += [
            self._row_close(review.review_id, u, AssignmentType.USER, RowState.REASSIGNED, now_iso)
            for u in review.assignees
        ]
        if len(items) > _TRANSACT_MAX:
            raise ValueError("too many assignees to move in one transaction")
        return self._commit(items)

    # ------------------------------------------------- pending → in_progress
    def bump_in_progress(self, review_id: str, expected_version: int, now_iso: str) -> bool:
        """Apply the single ``pending → in_progress`` transition.

        Conditional on ``status == pending`` (and the observed ``version``) so
        concurrent first-writes are safe; bumps ``version``. Returns True when the
        transition applied, False when the review was no longer ``pending`` (a
        benign no-op — the caller proceeds with its own write regardless).

        Moves ``GSI4SK`` with the status, as every status write does. The key depends
        only on the review id and status; on a review without assets (no ``GSI4PK``)
        the item stays out of the sparse index either way.
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression=(
                    "SET #status = :ip, #version = :nv, updated_at = :t, GSI4SK = :g4"
                ),
                ConditionExpression="#status = :pending AND #version = :ev",
                ExpressionAttributeNames={"#status": "status", "#version": "version"},
                ExpressionAttributeValues={
                    ":ip": ReviewStatus.IN_PROGRESS.value,
                    ":pending": ReviewStatus.PENDING.value,
                    ":nv": expected_version + 1,
                    ":ev": expected_version,
                    ":t": now_iso,
                    ":g4": keys.asset_gsi4sk(review_id, ReviewStatus.IN_PROGRESS.value),
                },
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    # ------------------------------------------------- metadata update (PUT)
    def update_review_metadata(
        self,
        review_id: str,
        *,
        expected_version: int,
        attrs: dict[str, Any],
        now_iso: str,
        remove: tuple[str, ...] = (),
    ) -> bool:
        """Conditional metadata update (title/instructions/priority/dueAt — FR).

        Bumps ``version`` under an optimistic-lock guard so a racing decision can
        never be clobbered. ``remove`` names attributes to drop in the same write.
        Returns True on success, False on version conflict.
        """
        pk = keys.review_pk(self.tenant_id, review_id)
        set_parts = ["#version = :nv", "updated_at = :t"]
        names: dict[str, str] = {"#version": "version"}
        values: dict[str, Any] = {
            ":nv": expected_version + 1,
            ":ev": expected_version,
            ":t": now_iso,
        }
        for i, (attr, val) in enumerate(sorted(attrs.items())):
            nk = f"#u{i}"
            names[nk] = attr
            set_parts.append(f"{nk} = :u{i}")
            values[f":u{i}"] = val
        removes = []
        for i, attr in enumerate(remove):
            names[f"#x{i}"] = attr
            removes.append(f"#x{i}")
        update = (
            "SET " + ", ".join(set_parts) + (" REMOVE " + ", ".join(removes) if removes else "")
        )
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": keys.METADATA_SK},
                UpdateExpression=update,
                ConditionExpression="#version = :ev",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=_to_dynamo(values),
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    # ------------------------------------------------- resubmit
    def resubmit_review(
        self,
        review: Review,
        *,
        expected_version: int,
        now_iso: str,
        extra_attrs: dict[str, Any] | None = None,
    ) -> Review:
        """Bump the review to a new revision cycle, version-guarded.

        Sets ``status = pending``, increments ``revision_cycle``, resets
        the per-subject decisions (segmented reviews), and applies ``extra_attrs`` (e.g.
        replaced schedule refs / dueAt / timeoutAt). Raises
        ``ConditionalCheckFailedException`` on a version conflict. The caller then
        calls :meth:`reopen_rows` to re-open closed assignment rows for the cycle.
        """
        pk = keys.review_pk(self.tenant_id, review.review_id)
        new_cycle = review.revision_cycle + 1
        set_parts = [
            "#status = :p",
            "#version = :nv",
            "revision_cycle = :rc",
            "updated_at = :t",
        ]
        # The new cycle starts undecided: clear the prior cycle's decision
        # provenance, any staffing flag, and the previous cycle's claim.
        # The previous cycle's SLA flags would otherwise stop the new cycle from ever
        # recording a breach (``mark_sla_breached`` is conditioned on the flag's absence),
        # and its overdue flag would mark a freshly-scheduled review overdue.
        remove_parts = [
            "decided_by",
            "#decision",
            "needs_staffing",
            "claim_user_id",
            "claim_expires_at",
            "sla_breached_at",
            "is_overdue",
        ]
        names: dict[str, str] = {
            "#status": "status",
            "#version": "version",
            "#decision": "decision",
        }
        values: dict[str, Any] = {
            ":p": ReviewStatus.PENDING.value,
            ":nv": expected_version + 1,
            ":ev": expected_version,
            ":rc": new_cycle,
            ":t": now_iso,
        }
        if review.is_segmented:
            # The new cycle starts with no subject decided: counts reset here and the
            # SUBJECT# rows' decisions are cleared once the version-guarded update succeeds.
            set_parts.append("subject_counts = :sc")
            values[":sc"] = {
                "total": len(review.subject_keys()),
                "decided": 0,
                "approved": 0,
                "rejected": 0,
            }
        if review.assets:
            set_parts.append("GSI4SK = :g4")
            values[":g4"] = keys.asset_gsi4sk(review.review_id, ReviewStatus.PENDING.value)
        if review.claim_user_id:
            # A claimant held the last cycle; the new one goes back to the queue unassigned.
            set_parts.append("assignees = :noone")
            values[":noone"] = []
        for i, (attr, val) in enumerate(sorted((extra_attrs or {}).items())):
            nk = f"#r{i}"
            names[nk] = attr
            set_parts.append(f"{nk} = :r{i}")
            values[f":r{i}"] = val
        # Resubmission is the single ``changes_requested -> pending`` transition.
        # Conditioning on version alone reopened approved/rejected/cancelled/timed-out
        # reviews whose workflow had already acted on the outcome.
        values.update(_from_values(ReviewStatus.PENDING, "cr"))
        self.table.update_item(
            Key={"PK": pk, "SK": keys.METADATA_SK},
            UpdateExpression="SET " + ", ".join(set_parts) + " REMOVE " + ", ".join(remove_parts),
            ConditionExpression=(
                f"#version = :ev AND #status IN ({_from_placeholders(ReviewStatus.PENDING, 'cr')})"
            ),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=_to_dynamo(values),
        )
        if review.is_segmented:
            self._clear_subject_decisions(review.review_id)
        review.status = ReviewStatus.PENDING
        review.revision_cycle = new_cycle
        review.version = expected_version + 1
        if review.claim_user_id:
            review.assignees = []
            review.claim_user_id = None
            review.claim_expires_at = None
        return review

    # ------------------------------------------------- annotations
    def get_annotation(self, review_id: str, annotation_id: str) -> Annotation | None:
        pk = keys.review_pk(self.tenant_id, review_id)
        resp = self.table.get_item(Key={"PK": pk, "SK": keys.annotation_sk(annotation_id)})
        item = resp.get("Item")
        return Annotation.model_validate(item) if item else None

    def list_annotations(self, review_id: str) -> list[Annotation]:
        pk = keys.review_pk(self.tenant_id, review_id)
        anns: list[Annotation] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "ANNOTATION#"},
        }
        while True:
            resp = self.table.query(**kwargs)
            anns.extend(Annotation.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return anns

    def count_annotations(self, review_id: str) -> int:
        """Count a review's annotations for the 1,000/review cap."""
        return len(self.list_annotations(review_id))

    # ------------------------------------------- guarded child writes
    def _open_review_check(self, review_id: str, revision_cycle: int) -> dict[str, Any]:
        """Condition the write on the review still being open in the same cycle.

        A child write that passed the route's terminal check could otherwise commit after
        a decision finalized the review, rewriting the record that justified it.
        """
        from domain.state_machine import TERMINAL_STATUSES

        names = {"#status": "status"}
        values: dict[str, Any] = {":rc": revision_cycle}
        placeholders = []
        for i, status in enumerate(sorted(s.value for s in TERMINAL_STATUSES)):
            values[f":t{i}"] = status
            placeholders.append(f":t{i}")
        return {
            "ConditionCheck": {
                "TableName": self.table_name,
                "Key": self._marshal(
                    {"PK": keys.review_pk(self.tenant_id, review_id), "SK": keys.METADATA_SK}
                ),
                "ConditionExpression": (
                    f"revision_cycle = :rc AND NOT #status IN ({', '.join(placeholders)})"
                ),
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": self._marshal(values),
            }
        }

    def _guarded(self, review_id: str, revision_cycle: int, write: dict[str, Any]) -> None:
        from domain.errors import StaleWriteError

        try:
            self.client.transact_write_items(
                TransactItems=[self._open_review_check(review_id, revision_cycle), write]
            )
        except self.client.exceptions.TransactionCanceledException as exc:
            raise StaleWriteError() from exc

    @staticmethod
    def _unchanged_since(expected_updated_at: str) -> tuple[str, dict[str, str]]:
        """The record still exists and nobody wrote it since it was read."""
        return "attribute_exists(PK) AND updated_at = :prev", {":prev": expected_updated_at}

    def save_annotation_guarded(
        self, annotation: Annotation, *, expected_updated_at: str | None, revision_cycle: int
    ) -> Annotation:
        """Create (``expected_updated_at=None``) or update an annotation without losing a
        concurrent edit, resurrecting a deleted one, or writing into a closed review."""
        item = {
            "PK": keys.review_pk(self.tenant_id, annotation.review_id),
            "SK": keys.annotation_sk(annotation.annotation_id),
            "entity_type": "ANNOTATION",
            **annotation.model_dump(mode="json", exclude_none=True),
        }
        put: dict[str, Any] = {"TableName": self.table_name, "Item": self._marshal(item)}
        if expected_updated_at is None:
            put["ConditionExpression"] = "attribute_not_exists(PK)"
        else:
            cond, values = self._unchanged_since(expected_updated_at)
            put["ConditionExpression"] = cond
            put["ExpressionAttributeValues"] = self._marshal(values)
        self._guarded(annotation.review_id, revision_cycle, {"Put": put})
        return annotation

    def delete_annotation_guarded(
        self, review_id: str, annotation_id: str, *, expected_updated_at: str, revision_cycle: int
    ) -> None:
        cond, values = self._unchanged_since(expected_updated_at)
        delete = {
            "TableName": self.table_name,
            "Key": self._marshal(
                {
                    "PK": keys.review_pk(self.tenant_id, review_id),
                    "SK": keys.annotation_sk(annotation_id),
                }
            ),
            "ConditionExpression": cond,
            "ExpressionAttributeValues": self._marshal(values),
        }
        self._guarded(review_id, revision_cycle, {"Delete": delete})

    def save_comment_guarded(
        self,
        comment: Comment,
        *,
        review_id: str,
        expected_updated_at: str | None,
        revision_cycle: int,
    ) -> Comment:
        item = {
            "PK": keys.annotation_partition_pk(self.tenant_id, comment.annotation_id),
            "SK": keys.comment_sk(comment.comment_id),
            "entity_type": "COMMENT",
            **comment.model_dump(mode="json", exclude_none=True),
        }
        put: dict[str, Any] = {"TableName": self.table_name, "Item": self._marshal(item)}
        if expected_updated_at is None:
            put["ConditionExpression"] = "attribute_not_exists(PK)"
        else:
            cond, values = self._unchanged_since(expected_updated_at)
            put["ConditionExpression"] = cond
            put["ExpressionAttributeValues"] = self._marshal(values)
        self._guarded(review_id, revision_cycle, {"Put": put})
        return comment

    def delete_comment_guarded(
        self,
        annotation_id: str,
        comment_id: str,
        *,
        review_id: str,
        expected_updated_at: str,
        revision_cycle: int,
    ) -> None:
        cond, values = self._unchanged_since(expected_updated_at)
        delete = {
            "TableName": self.table_name,
            "Key": self._marshal(
                {
                    "PK": keys.annotation_partition_pk(self.tenant_id, annotation_id),
                    "SK": keys.comment_sk(comment_id),
                }
            ),
            "ConditionExpression": cond,
            "ExpressionAttributeValues": self._marshal(values),
        }
        self._guarded(review_id, revision_cycle, {"Delete": delete})

    # ------------------------------------------------- comments
    def get_comment(self, annotation_id: str, comment_id: str) -> Comment | None:
        pk = keys.annotation_partition_pk(self.tenant_id, annotation_id)
        resp = self.table.get_item(Key={"PK": pk, "SK": keys.comment_sk(comment_id)})
        item = resp.get("Item")
        return Comment.model_validate(item) if item else None

    def list_comments(self, annotation_id: str) -> list[Comment]:
        pk = keys.annotation_partition_pk(self.tenant_id, annotation_id)
        comments: list[Comment] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "COMMENT#"},
        }
        while True:
            resp = self.table.query(**kwargs)
            comments.extend(Comment.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return comments

    def count_comments(self, annotation_id: str) -> int:
        """Count an annotation's comments for the 100/annotation cap."""
        return len(self.list_comments(annotation_id))

    def add_mentioned_users(self, review_id: str, user_ids: list[str], now_iso: str) -> None:
        """Grant review-scoped mention access by unioning ``mentioned_users``."""
        if not user_ids:
            return
        pk = keys.review_pk(self.tenant_id, review_id)
        # DynamoDB list append (dedup at the read/route layer — order preserved).
        self.table.update_item(
            Key={"PK": pk, "SK": keys.METADATA_SK},
            UpdateExpression=(
                "SET mentioned_users = list_append("
                "if_not_exists(mentioned_users, :empty), :u), updated_at = :t"
            ),
            ExpressionAttributeValues={":u": list(user_ids), ":empty": [], ":t": now_iso},
        )

    # ------------------------------------------------- change requests
    def put_change_request(self, change_request: ChangeRequest) -> ChangeRequest:
        pk = keys.review_pk(self.tenant_id, change_request.review_id)
        item = {
            "PK": pk,
            "SK": keys.change_request_sk(change_request.change_request_id),
            "entity_type": "CHANGE_REQUEST",
            **change_request.model_dump(mode="json", exclude_none=True),
        }
        self.table.put_item(Item=_to_dynamo(item))
        return change_request

    def list_change_requests(self, review_id: str) -> list[ChangeRequest]:
        pk = keys.review_pk(self.tenant_id, review_id)
        crs: list[ChangeRequest] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": pk, ":p": "CHANGE_REQUEST#"},
        }
        while True:
            resp = self.table.query(**kwargs)
            crs.extend(ChangeRequest.model_validate(i) for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return crs

    def resolve_change_requests(self, review_id: str, revision_cycle: int, now_iso: str) -> None:
        """Mark all OPEN change requests RESOLVED on resubmit."""
        for cr in self.list_change_requests(review_id):
            if cr.status != ChangeRequestStatus.OPEN:
                continue
            pk = keys.review_pk(self.tenant_id, review_id)
            self.table.update_item(
                Key={"PK": pk, "SK": keys.change_request_sk(cr.change_request_id)},
                UpdateExpression=(
                    "SET #status = :r, resolved_by_revision_cycle = :rc, updated_at = :t"
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":r": ChangeRequestStatus.RESOLVED.value,
                    ":rc": revision_cycle,
                    ":t": now_iso,
                },
            )


# GSI index names (kept as functions so infra never imports the constants layer
# at module import time — the physical names match the table construct).
def keys_gsi2_index() -> str:
    """GSI2 index name (My Reviews / Next Review)."""
    return "GSI2"


def keys_gsi4_index() -> str:
    """GSI4 index name (duplicate detection / asset fan-out)."""
    return "GSI4"
