"""Reviews DynamoDB key helpers — every key starts ``TENANT#{t}#``.

Built on the ``shared_utilities.tenant_keys`` convention (tenant_id first, PK
begins ``TENANT#``). Adds reviews-specific base + GSI key builders per the PRD
§Data Model exact key shapes.

Key-integrity rules (security-critical, §Data Model):
- The ``USER``/``QUEUE`` discriminator is its own key segment, never embedded in
  a free-form id.
- Principal IDs (and any id) containing ``#`` are rejected at every write —
  :func:`_reject_hash` guards each id used in a key.
- Priority is a sort ordinal ``P0``..``P3`` in the GSI2 SK (words sort wrong).

Structural keys are UPPERCASE; the base table keys are ``PK``/``SK``, GSI2 is
``GSI2PK``/``GSI2SK`` and GSI4 is ``GSI4PK``/``GSI4SK`` (matches the table
construct's generated attribute names).
"""

from __future__ import annotations

from shared_utilities.exceptions import ValidationError
from shared_utilities.tenant_keys import TENANT_PREFIX

METADATA_SK = "METADATA"
SUBJECT_PREFIX = "SUBJECT#"

_REVIEW_PREFIX = "REVIEW#"
_ASSIGNMENT_USER_PREFIX = "ASSIGNMENT#USER#"
_ASSIGNMENT_QUEUE_PREFIX = "ASSIGNMENT#QUEUE#"
_DECISION_PREFIX = "DECISION#"
_ANNOTATION_PREFIX = "ANNOTATION#"
_COMMENT_PREFIX = "COMMENT#"
_CHANGE_REQUEST_PREFIX = "CHANGE_REQUEST#"
_IDEMPOTENCY_PREFIX = "IDEMPOTENCY#"

_ASSIGNEE_USER_PREFIX = "ASSIGNEE#USER#"
_QUEUE_WORK_PREFIX = "QUEUE#"
_ASSET_PREFIX = "ASSET#"

_REVIEW_TYPES_PARTITION = "REVIEW_TYPES"
_REVIEW_QUEUES_PARTITION = "REVIEW_QUEUES"
_REVIEW_FILTERS_PARTITION = "REVIEW_FILTERS"
_TYPE_PREFIX = "TYPE#"
_QUEUE_PREFIX = "QUEUE#"
_FILTER_PREFIX = "FILTER#"
#: Member rows share the queue collection partition. Deliberately not ``QUEUE#``: a
#: ``begins_with(SK, "QUEUE#")`` listing must never hydrate a member row as a queue.
QMEMBER_PREFIX = "QMEMBER#"


def _reject_hash(value: str, *, name: str) -> str:
    """Reject ids containing ``#`` (key-integrity rule, §Data Model)."""
    if "#" in value:
        raise ValidationError(f"{name} must not contain '#'", field=name)
    if not value:
        raise ValidationError(f"{name} is required", field=name)
    return value


def _tenant_prefix(tenant_id: str) -> str:
    _reject_hash(tenant_id, name="tenantId")
    return f"{TENANT_PREFIX}{tenant_id}"


# ── Base table keys ────────────────────────────────────────────────────────


def review_pk(tenant_id: str, review_id: str) -> str:
    """Base PK for a review + its child rows: ``TENANT#{t}#REVIEW#{r}``."""
    _reject_hash(review_id, name="reviewId")
    return f"{_tenant_prefix(tenant_id)}#{_REVIEW_PREFIX}{review_id}"


def review_metadata_keys(tenant_id: str, review_id: str) -> tuple[str, str]:
    """PK/SK for the review ``METADATA`` item."""
    return review_pk(tenant_id, review_id), METADATA_SK


def assignment_user_sk(user_id: str) -> str:
    """SK for a user assignment row: ``ASSIGNMENT#USER#{userId}``."""
    _reject_hash(user_id, name="userId")
    return f"{_ASSIGNMENT_USER_PREFIX}{user_id}"


def assignment_queue_sk(queue_id: str) -> str:
    """SK for a review's queue row: ``ASSIGNMENT#QUEUE#{queueId}`` (one per review)."""
    _reject_hash(queue_id, name="queueId")
    return f"{_ASSIGNMENT_QUEUE_PREFIX}{queue_id}"


def decision_sk(user_id: str, decided_at: str) -> str:
    """SK for an immutable decision record: ``DECISION#{userId}#{decidedAt}#{nonce}``.

    The nonce makes every record its own item: two decisions by one user at the
    same timestamp (two subjects in one request burst) no longer overwrite each other.
    """
    import uuid

    _reject_hash(user_id, name="userId")
    return f"{_DECISION_PREFIX}{user_id}#{decided_at}#{uuid.uuid4().hex[:12]}"


def subject_sk(subject_key: str) -> str:
    """SK for a per-subject decision row: ``SUBJECT#{subjectKey}``.

    ``subject_key`` is the subject's canonical ref key (``ASEG#…``); it already carries
    ``#`` separators, which is fine for a sort key but is why the prefix is matched with
    ``begins_with`` and never split on ``#``.
    """
    return f"{SUBJECT_PREFIX}{subject_key}"


def annotation_sk(annotation_id: str) -> str:
    """SK for an annotation: ``ANNOTATION#{annId}``."""
    _reject_hash(annotation_id, name="annotationId")
    return f"{_ANNOTATION_PREFIX}{annotation_id}"


def annotation_partition_pk(tenant_id: str, annotation_id: str) -> str:
    """Comment thread partition PK: ``TENANT#{t}#ANNOTATION#{annId}``."""
    _reject_hash(annotation_id, name="annotationId")
    return f"{_tenant_prefix(tenant_id)}#ANNOTATION#{annotation_id}"


def comment_sk(comment_id: str) -> str:
    """SK for a comment: ``COMMENT#{commentId}``."""
    _reject_hash(comment_id, name="commentId")
    return f"{_COMMENT_PREFIX}{comment_id}"


def change_request_sk(cr_id: str) -> str:
    """SK for a change request: ``CHANGE_REQUEST#{crId}``."""
    _reject_hash(cr_id, name="changeRequestId")
    return f"{_CHANGE_REQUEST_PREFIX}{cr_id}"


def idempotency_sk(key: str) -> str:
    """SK for an idempotency record: ``IDEMPOTENCY#{key}``."""
    _reject_hash(key, name="idempotencyKey")
    return f"{_IDEMPOTENCY_PREFIX}{key}"


# ── GSI2 (assignee) keys ───────────────────────────────────────────────────


def assignee_user_gsi2pk(tenant_id: str, user_id: str) -> str:
    """GSI2 PK for a user's queue partition: ``TENANT#{t}#ASSIGNEE#USER#{userId}``."""
    _reject_hash(user_id, name="userId")
    return f"{_tenant_prefix(tenant_id)}#{_ASSIGNEE_USER_PREFIX}{user_id}"


def queue_work_gsi2pk(tenant_id: str, queue_id: str) -> str:
    """GSI2 PK for the reviews in a queue: ``TENANT#{t}#QUEUE#{queueId}``.

    Every open review has one row here, assigned or not; Next and the queue view read it.
    """
    _reject_hash(queue_id, name="queueId")
    return f"{_tenant_prefix(tenant_id)}#{_QUEUE_WORK_PREFIX}{queue_id}"


def gsi2_sk(priority_ordinal: str, due_at_iso: str, review_id: str) -> str:
    """GSI2 SK: ``P{ordinal}#DUE#{dueAtISO}#REVIEW#{reviewId}`` (no status).

    Priority leads as ``P0``..``P3`` for native queue sort, then fixed-width
    UTC ISO-8601 due date for SLA proximity, then the review id as a tiebreak.
    """
    _reject_hash(review_id, name="reviewId")
    return f"{priority_ordinal}#DUE#{due_at_iso}#{_REVIEW_PREFIX}{review_id}"


# ── GSI4 (asset) keys ──────────────────────────────────────────────────────


def asset_gsi4pk(tenant_id: str, asset_id: str) -> str:
    """GSI4 PK for an asset's reviews: ``TENANT#{t}#ASSET#{assetId}``."""
    _reject_hash(asset_id, name="assetId")
    return f"{_tenant_prefix(tenant_id)}#{_ASSET_PREFIX}{asset_id}"


def asset_gsi4sk(review_id: str, status: str) -> str:
    """GSI4 SK: ``REVIEW#{reviewId}#STATUS#{status}`` (status lives here, §Data Model)."""
    _reject_hash(review_id, name="reviewId")
    return f"{_REVIEW_PREFIX}{review_id}#STATUS#{status}"


# ── Collection partitions (types / queues) ─────────────────────────────────


def review_types_pk(tenant_id: str) -> str:
    """Collection-partition PK for review types: ``TENANT#{t}#REVIEW_TYPES``."""
    return f"{_tenant_prefix(tenant_id)}#{_REVIEW_TYPES_PARTITION}"


def review_type_sk(type_id: str) -> str:
    """SK for a review type: ``TYPE#{typeId}``."""
    _reject_hash(type_id, name="typeId")
    return f"{_TYPE_PREFIX}{type_id}"


def review_queues_pk(tenant_id: str) -> str:
    """Collection-partition PK for queues: ``TENANT#{t}#REVIEW_QUEUES``."""
    return f"{_tenant_prefix(tenant_id)}#{_REVIEW_QUEUES_PARTITION}"


def review_queue_sk(queue_id: str) -> str:
    """SK for a queue: ``QUEUE#{queueId}``."""
    _reject_hash(queue_id, name="queueId")
    return f"{_QUEUE_PREFIX}{queue_id}"


def queue_member_sk(queue_id: str, kind: str, member_id: str) -> str:
    """SK for a queue member row: ``QMEMBER#{queueId}#{USER|TEAM}#{memberId}``."""
    _reject_hash(queue_id, name="queueId")
    _reject_hash(member_id, name="memberId")
    discriminator = kind.upper()
    if discriminator not in ("USER", "TEAM"):
        raise ValidationError("member kind must be user or team", field="kind")
    return f"{QMEMBER_PREFIX}{queue_id}#{discriminator}#{member_id}"


def queue_members_prefix(queue_id: str) -> str:
    """``begins_with`` prefix for one queue's member rows."""
    _reject_hash(queue_id, name="queueId")
    return f"{QMEMBER_PREFIX}{queue_id}#"


def review_filters_pk(tenant_id: str) -> str:
    """Collection-partition PK for saved filters: ``TENANT#{t}#REVIEW_FILTERS``."""
    return f"{_tenant_prefix(tenant_id)}#{_REVIEW_FILTERS_PARTITION}"


def review_filter_sk(filter_id: str) -> str:
    """SK for a saved filter: ``FILTER#{filterId}``."""
    _reject_hash(filter_id, name="filterId")
    return f"{_FILTER_PREFIX}{filter_id}"
