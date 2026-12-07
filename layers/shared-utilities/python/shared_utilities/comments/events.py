"""Comment domain events + realtime constants.

``CommentCreated`` drives the mention→notification fan-out worker;
``CommentUpdated``/``CommentDeleted`` are audit events. The realtime helpers
build the shared-transport channel + wire ``type`` so ANY subject publishes live
updates without notifications-side code.

Events are ``@dataclass`` with ``source`` + ``detail_type`` per
``shared_utilities.events.publish_event`` (which injects the envelope). The
``source`` is supplied by the hosting domain (e.g. ``EventSources.ASSETS``) so
the same event type carries the right provenance per subject.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SCHEMA_VERSION = "2"

# ---------------------------------------------------------------------------
# Realtime (shared WebSocket transport)
# ---------------------------------------------------------------------------

#: Realtime channel domain segment (subscribe-authorizer registers this key).
REALTIME_DOMAIN = "comments"

#: Wire message types fanned out on the channel.
RT_CREATED = "comment.created"
RT_UPDATED = "comment.updated"
RT_DELETED = "comment.deleted"


def realtime_channel(owner_kind: str, owner_id: str) -> str:
    """Per-OWNER channel ``comments:{ownerKind}:{ownerId}``.

    One channel per owning aggregate — ``comments:asset:{assetId}`` — carries every
    thread on it, asset and segments alike; frames carry ``subject_key`` so a client
    subscribed to the asset filters by subject. No per-segment channel is minted.
    """
    return f"{REALTIME_DOMAIN}:{owner_kind}:{owner_id}"


# ---------------------------------------------------------------------------
# Domain events
# ---------------------------------------------------------------------------


@dataclass
class CommentCreated:
    """Published when a comment is added; drives mention notifications."""

    #: The subject as a platform ref (``{"kind": ..., "assetId"|"entityId", "extent"?}``).
    subject: dict
    #: Its canonical key — what consumers filter and group by.
    subject_key: str
    #: The owning asset (empty for an entity subject): the mention bridge deep-links here.
    asset_id: str
    comment_id: str
    author_id: str = ""
    # [{"kind": "user"|"team", "id": "..."}]
    mentions: list[dict] = field(default_factory=list)
    parent_comment_id: str | None = None
    schema_version: str = SCHEMA_VERSION
    source: str = "media-lake.comments"
    detail_type: str = field(default="CommentCreated", init=False)


@dataclass
class CommentUpdated:
    """Published when a comment body is edited (audit)."""

    #: The subject as a platform ref (``{"kind": ..., "assetId"|"entityId", "extent"?}``).
    subject: dict
    #: Its canonical key — what consumers filter and group by.
    subject_key: str
    #: The owning asset (empty for an entity subject): the mention bridge deep-links here.
    asset_id: str
    comment_id: str
    author_id: str = ""
    schema_version: str = SCHEMA_VERSION
    source: str = "media-lake.comments"
    detail_type: str = field(default="CommentUpdated", init=False)


@dataclass
class CommentDeleted:
    """Published when a comment is deleted/tombstoned (audit)."""

    #: The subject as a platform ref (``{"kind": ..., "assetId"|"entityId", "extent"?}``).
    subject: dict
    #: Its canonical key — what consumers filter and group by.
    subject_key: str
    #: The owning asset (empty for an entity subject): the mention bridge deep-links here.
    asset_id: str
    comment_id: str
    tombstoned: bool = False
    schema_version: str = SCHEMA_VERSION
    source: str = "media-lake.comments"
    detail_type: str = field(default="CommentDeleted", init=False)
