"""The built-in review types every tenant has, and the one way to make them exist.

They used to be written only by ``GET /reviews/types``, the first time anyone opened
that page. Every write path that names a type (``POST /reviews``, an agent's
``AgentHumanReviewNeeded`` event, ``PUT /reviews/types/<id>``) assumed they were
already there, so on a fresh tenant a review with ``general`` failed
``REVIEW_TYPE_NOT_FOUND``.

Pure domain: the caller passes the repository (anything with ``get_review_type``,
``list_review_types`` and ``put_review_type``), so both the API and the events
worker share it through the domain layer.
"""

from __future__ import annotations

from typing import Protocol

from domain.models import ReviewType

#: ``(type_id, name, default_sla_hours, default_queue_id)`` for the built-in types.
#: ``identity`` (who is this person) and ``identity_merge`` (are these two the same
#: person) go to the Identity queue; the others to General.
SYSTEM_TYPES: tuple[tuple[str, str, float, str], ...] = (
    ("general", "General", 24.0, "general"),
    ("editorial", "Editorial", 24.0, "general"),
    ("technical_qc", "Technical QC", 12.0, "general"),
    ("legal_compliance", "Legal / Compliance", 48.0, "general"),
    ("creative_feedback", "Creative Feedback", 24.0, "general"),
    ("identity", "Identity", 72.0, "identity"),
    ("identity_merge", "Identity merge", 72.0, "identity"),
)

SYSTEM_TYPE_IDS: frozenset[str] = frozenset(t[0] for t in SYSTEM_TYPES)

#: The type every identity question (``identity.proposal`` review) is created under.
IDENTITY_TYPE_ID = "identity"


class ReviewTypeStore(Protocol):
    def list_review_types(self, tenant_id: str) -> list[ReviewType]: ...

    def put_review_type(self, review_type: ReviewType) -> ReviewType: ...


def ensure_system_types(store: ReviewTypeStore, tenant_id: str, now_iso: str) -> int:
    """Write whichever built-in types the tenant is missing. Returns how many.

    Idempotent and additive: an existing row (including a deactivated built-in) is
    never rewritten, so an admin's ``is_active=False`` survives.
    """
    existing = {t.type_id for t in store.list_review_types(tenant_id)}
    written = 0
    for type_id, name, sla, queue_id in SYSTEM_TYPES:
        if type_id in existing:
            continue
        store.put_review_type(
            ReviewType(
                type_id=type_id,
                tenant_id=tenant_id,
                name=name,
                default_sla_hours=sla,
                default_queue_id=queue_id,
                is_system=True,
                is_active=True,
                created_at=now_iso,
                updated_at=now_iso,
            )
        )
        written += 1
    return written
