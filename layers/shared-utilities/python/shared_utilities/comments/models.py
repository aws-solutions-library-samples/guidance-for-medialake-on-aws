"""Subject-agnostic comment model.

A comment is free-form, always-open discussion attached to a **subject** — a
platform ``Ref``: a whole asset, an asset segment (asset + extent), or an entity.
The hosting domain injects the storage partition + read/deep-link via a
``SubjectAdapter`` (see ``shared_utilities.comments.service``); the engine is
keyed by the subject's canonical ``subject_key`` throughout.

Design notes:
- **Plain-text body** — rendered escaped on the client; mention chips derive
  from the resolved ``mentions`` list, never by parsing body text.
- **Threading** — a reply carries ``parent_comment_id`` and a ``depth`` clamped
  to ``MAX_COMMENT_DEPTH``; deeper replies attach at the cap.
- **Tombstone delete** — a deleted comment keeps its item (``deleted=True``,
  body blanked) so replies are never orphaned.
- **Two caps** — per subject (a segment's thread) and per owning asset (every
  thread on the asset together), both deploy-config settings.

This module is pure model + rules — NO AWS imports — so the core stays
subject-agnostic and unit-testable without infra.
"""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, Field

from shared_utilities.refs import Ref, owning_asset_id, parse_ref, ref_key

# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------

#: A reply attaches at ``min(parent.depth + 1, MAX_COMMENT_DEPTH)``.
MAX_COMMENT_DEPTH = 3
#: Per-subject comment cap; writes beyond it are rejected. Deploy-config
#: ``max_comments_per_subject``, read from the Lambda environment.
MAX_COMMENTS_PER_SUBJECT = int(os.environ.get("MAX_COMMENTS_PER_SUBJECT", "1000"))
#: Per-OWNING-ASSET cap across every subject on it (the asset's whole thread plus
#: every segment's) — a long transcript with a comment per row must not grow the
#: asset's partition without bound. Deploy-config ``max_comments_per_asset``.
MAX_COMMENTS_PER_ASSET = int(os.environ.get("MAX_COMMENTS_PER_ASSET", "10000"))
#: Maximum comment body length in characters.
MAX_COMMENT_BODY_LEN = 10_000
#: Maximum resolved mentions carried on one comment.
MAX_MENTIONS_PER_COMMENT = 50

#: Longest retry key and author label a caller may send.
MAX_IDEMPOTENCY_KEY_LEN = 128
MAX_AUTHOR_LABEL_LEN = 120

#: Tombstone body shown for a deleted comment that still has replies.
DELETED_BODY_MARKER = "[deleted]"

#: DynamoDB ``entity_type`` discriminator for comment rows (co-located in the
#: host aggregate partition).
COMMENT_ENTITY_TYPE = "COMMENT"

MentionKind = Literal["user", "team"]  # "team" accepted in v1, surfaced in the fast-follow


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class MentionTarget(BaseModel):
    """A resolved @mention target — a stable principal id, never a name guess."""

    kind: MentionKind
    id: str


def subject_key(subject: Ref) -> str:
    """The canonical key a comment thread is keyed by (``ref_key`` of the subject)."""
    return ref_key(subject)


def subject_owner(subject: Ref) -> str | None:
    """The asset a subject belongs to (``None`` for an entity)."""
    return owning_asset_id(subject)


def parse_subject(raw: object) -> Ref:
    """Parse a subject ref, surfacing the shared parser's message."""
    return parse_ref(raw)


class Principal(BaseModel):
    """The actor who authored a comment (bare user id for now)."""

    id: str


class Comment(BaseModel):
    """A single comment (root or reply) on a subject.

    ``subject`` is the platform ref; ``subject_key`` is its canonical key, stored on
    every row so the per-subject index and the realtime frames can filter without
    re-deriving it.
    """

    comment_id: str
    subject: Ref
    subject_key: str
    tenant_id: str
    author: Principal
    #: Display label for a service author ("Pipeline: <name>"); set only by a service caller.
    author_label: str | None = None
    body: str
    parent_comment_id: str | None = None
    depth: int = 0
    mentions: list[MentionTarget] = Field(default_factory=list)
    edited: bool = False
    deleted: bool = False
    created_at: str
    updated_at: str

    def as_tombstone(self, *, now_iso: str) -> Comment:
        """Return a copy blanked for deletion, preserving position/timestamps.

        Used when a comment with replies is deleted: the item is kept so
        the thread is not orphaned, the body is replaced with the tombstone
        marker, mentions are cleared, and ``deleted`` is set.
        """
        return self.model_copy(
            update={
                "body": DELETED_BODY_MARKER,
                "mentions": [],
                "deleted": True,
                "updated_at": now_iso,
            }
        )


def clamp_depth(parent_depth: int) -> int:
    """Depth a reply attaches at: ``min(parent_depth + 1, MAX_COMMENT_DEPTH)``."""
    return min(parent_depth + 1, MAX_COMMENT_DEPTH)


def normalize_mentions(mentions: list[MentionTarget]) -> list[MentionTarget]:
    """De-duplicate mentions by ``(kind, id)`` preserving first-seen order."""
    seen: set[tuple[str, str]] = set()
    out: list[MentionTarget] = []
    for m in mentions:
        key = (m.kind, m.id)
        if key in seen:
            continue
        seen.add(key)
        out.append(m)
    return out
