"""Comment service — subject-agnostic orchestration.

Enforces the rules (auth via adapter, body validation, depth clamp, per-subject
cap, author-only edit/delete + moderation, tombstone-on-reply) and fires the
side effects (domain event + realtime publish). It depends only on the injected
``SubjectAdapter`` and ``CommentRepository`` — no asset/entity import — so the
same service serves every subject.

Side effects are fire-and-forget relative to the write: the underlying
``publish_event`` / ``publish_realtime`` helpers already swallow their own
failures, so a notification/realtime hiccup never rolls back a persisted
comment.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from shared_utilities.api_helpers import to_camel_case_dict
from shared_utilities.comments.adapter import SubjectAdapter
from shared_utilities.comments.events import (
    RT_CREATED,
    RT_DELETED,
    RT_UPDATED,
    CommentCreated,
    CommentDeleted,
    CommentUpdated,
    realtime_channel,
)
from shared_utilities.comments.models import (
    MAX_AUTHOR_LABEL_LEN,
    MAX_COMMENT_BODY_LEN,
    MAX_COMMENTS_PER_ASSET,
    MAX_COMMENTS_PER_SUBJECT,
    MAX_IDEMPOTENCY_KEY_LEN,
    MAX_MENTIONS_PER_COMMENT,
    Comment,
    MentionTarget,
    Principal,
    clamp_depth,
    normalize_mentions,
    parse_subject,
    subject_key,
    subject_owner,
)
from shared_utilities.comments.repository import CommentRepository
from shared_utilities.events import publish_event, publish_realtime
from shared_utilities.exceptions import (
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
    ValidationError,
)
from shared_utilities.id_utils import new_prefixed_id
from shared_utilities.refs import Ref, RefError
from shared_utilities.time_utils import utc_iso

#: Optional host-provided hook to re-validate/prune submitted mentions to real
#: same-tenant principals before persistence + fan-out (defense in depth).
#: ``(tenant_id, mentions) -> validated_mentions``. Default: trust as-given.
MentionValidator = Callable[[str, list["MentionTarget"]], list["MentionTarget"]]


class CommentService:
    """Orchestrates comment CRUD for a single subject type via its adapter."""

    def __init__(
        self,
        adapter: SubjectAdapter,
        *,
        event_source: str,
        mention_validator: MentionValidator | None = None,
    ) -> None:
        self._adapter = adapter
        self._event_source = event_source
        self._mention_validator = mention_validator
        self._repo = CommentRepository(adapter.table_name(), adapter.partition_key)

    # ------------------------------------------------------------------ helpers
    def _subject(self, raw: object) -> Ref:
        """Parse and admit a subject ref for this adapter's owner kind."""
        try:
            subject = parse_subject(raw)
        except RefError as exc:
            raise ValidationError(f"Invalid subject: {exc}", field="subject") from None
        if subject.kind not in self._adapter.subject_kinds:
            raise ValidationError(
                f"This surface comments on {', '.join(self._adapter.subject_kinds)} subjects, "
                f"not {subject.kind}",
                field="subject",
            )
        return subject

    def _require_read(self, ctx, subject: Ref) -> None:
        """Fail closed unless the caller may read the subject."""
        if not self._adapter.can_read(ctx, subject):
            raise ForbiddenError("You do not have access to this item")

    @staticmethod
    def _validate_body(body: str) -> str:
        text = (body or "").strip()
        if not text:
            raise ValidationError("Comment body must not be empty", field="body")
        if len(text) > MAX_COMMENT_BODY_LEN:
            raise ValidationError(
                f"Comment body exceeds {MAX_COMMENT_BODY_LEN} characters", field="body"
            )
        return text

    @staticmethod
    def _validate_idempotency_key(value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text or len(text) > MAX_IDEMPOTENCY_KEY_LEN:
            raise ValidationError(
                f"idempotencyKey must be 1 to {MAX_IDEMPOTENCY_KEY_LEN} characters",
                field="idempotencyKey",
            )
        return text

    @staticmethod
    def _validate_author_label(ctx, value: str | None) -> str | None:
        # ``principal_type == "service"`` means the request arrived signed with SigV4 as a
        # platform service. It does not mean the caller is a pipeline: any signing service may
        # set a label. A person's token never can.
        if value is None:
            return None
        if getattr(ctx, "principal_type", "user") != "service":
            raise ForbiddenError("authorLabel may only be set by a service caller")
        text = value.strip()
        if not text or len(text) > MAX_AUTHOR_LABEL_LEN:
            raise ValidationError(
                f"authorLabel must be 1 to {MAX_AUTHOR_LABEL_LEN} characters",
                field="authorLabel",
            )
        return text

    @staticmethod
    def _validate_mentions(mentions: list[MentionTarget]) -> list[MentionTarget]:
        if len(mentions) > MAX_MENTIONS_PER_COMMENT:
            raise ValidationError(
                f"A comment may mention at most {MAX_MENTIONS_PER_COMMENT} targets",
                field="mentions",
            )
        return normalize_mentions(mentions)

    # ------------------------------------------------------------------ reads
    def list_comments(self, ctx, subject: object) -> list[Comment]:
        """Return a subject's comments (chronological). Caller must read the subject."""
        ref = self._subject(subject)
        self._require_read(ctx, ref)
        return self._repo.list(ctx.tenant_id, subject_key(ref))

    def list_owner_comments(self, ctx, owner_subject: object) -> list[Comment]:
        """Every comment on an OWNING aggregate — its own thread and each segment's.

        ``owner_subject`` is the owner's whole ref (an ``asset`` ref); a segment ref is
        refused because the owner thread is what the asset's Comments tab shows.
        """
        ref = self._subject(owner_subject)
        if ref.kind == "asset_segment":
            raise ValidationError("Owner comments are listed on the whole asset", field="subject")
        self._require_read(ctx, ref)
        return self._repo.list_for_owner(ctx.tenant_id, self._adapter.owner_id(ref))

    # ------------------------------------------------------------------ create
    def create_comment(
        self,
        ctx,
        subject: object,
        *,
        body: str,
        parent_comment_id: str | None = None,
        mentions: list[MentionTarget] | None = None,
        idempotency_key: str | None = None,
        author_label: str | None = None,
    ) -> Comment:
        """Create a root or reply comment.

        ``idempotency_key``: the same key on the same subject by the same author returns the
        first comment and writes no second row (safe retry). ``author_label`` is a display
        label for a service author; only a service caller may send it.
        """
        ref = self._subject(subject)
        self._require_read(ctx, ref)
        key = subject_key(ref)
        owner = self._adapter.owner_id(ref)
        idem_key = self._validate_idempotency_key(idempotency_key)
        label = self._validate_author_label(ctx, author_label)
        idem_hash = None
        if idem_key is not None:
            idem_hash = hashlib.sha256(
                "\x1f".join((key, ctx.user_id, idem_key)).encode()
            ).hexdigest()
            first = self._repo.find_idempotent(ctx.tenant_id, owner, idem_hash)
            if first is not None:
                return first
        text = self._validate_body(body)
        clean_mentions = self._validate_mentions(list(mentions or []))
        if self._mention_validator is not None and clean_mentions:
            # Re-validate submitted mention ids are real same-tenant principals
            # before persistence + notification fan-out.
            clean_mentions = self._mention_validator(ctx.tenant_id, clean_mentions)

        # Two caps: the subject's own thread, and everything on the owner.
        if self._repo.count(ctx.tenant_id, key) >= MAX_COMMENTS_PER_SUBJECT:
            raise MediaLakeError(
                "Comment limit reached for this item",
                error_code="LIMIT_EXCEEDED",
                status_code=409,
                details={"limit": MAX_COMMENTS_PER_SUBJECT, "scope": "subject"},
            )
        if self._repo.count_for_owner(ctx.tenant_id, owner) >= MAX_COMMENTS_PER_ASSET:
            raise MediaLakeError(
                "Comment limit reached for this asset",
                error_code="LIMIT_EXCEEDED",
                status_code=409,
                details={"limit": MAX_COMMENTS_PER_ASSET, "scope": "asset"},
            )

        depth = 0
        if parent_comment_id:
            parent = self._repo.find(ctx.tenant_id, key, parent_comment_id)
            if parent is None:
                raise ValidationError("Parent comment not found", field="parentCommentId")
            depth = clamp_depth(parent.depth)

        now = utc_iso()
        comment = Comment(
            comment_id=new_prefixed_id("cmt"),
            subject=ref,
            subject_key=key,
            tenant_id=ctx.tenant_id,
            author=Principal(id=ctx.user_id),
            author_label=label,
            body=text,
            parent_comment_id=parent_comment_id,
            depth=depth,
            mentions=clean_mentions,
            created_at=now,
            updated_at=now,
        )
        if idem_hash is not None:
            comment, created = self._repo.put_idempotent(
                comment, owner_id=owner, idem_hash=idem_hash
            )
            if not created:
                return comment
        else:
            self._repo.put(comment, owner_id=owner)

        self._publish_event(
            CommentCreated(
                subject=self._subject_dict(ref),
                subject_key=key,
                asset_id=subject_owner(ref) or "",
                comment_id=comment.comment_id,
                author_id=comment.author.id,
                mentions=[m.model_dump() for m in comment.mentions],
                parent_comment_id=parent_comment_id,
            )
        )
        self._publish_realtime(ref, RT_CREATED, comment)
        return comment

    # ------------------------------------------------------------------ edit
    def edit_comment(self, ctx, subject: object, comment_id: str, *, body: str) -> Comment:
        """Edit own comment body (author-only)."""
        ref = self._subject(subject)
        self._require_read(ctx, ref)
        comment = self._load(ctx, ref, comment_id)
        if comment.author.id != ctx.user_id:
            raise ForbiddenError("Only the comment author may edit it")

        comment.body = self._validate_body(body)
        comment.edited = True
        comment.updated_at = utc_iso()
        self._repo.put(comment, owner_id=self._adapter.owner_id(ref))

        self._publish_event(
            CommentUpdated(
                subject=self._subject_dict(comment.subject),
                subject_key=comment.subject_key,
                asset_id=subject_owner(comment.subject) or "",
                comment_id=comment.comment_id,
                author_id=comment.author.id,
            )
        )
        self._publish_realtime(comment.subject, RT_UPDATED, comment)
        return comment

    # ------------------------------------------------------------------ delete
    def delete_comment(self, ctx, subject: object, comment_id: str, *, can_moderate: bool) -> None:
        """Delete a comment (author, or moderator via ``can_moderate``).

        A comment with replies is tombstoned (kept, body blanked) so the thread
        is not orphaned; a leaf comment is hard-deleted.
        """
        ref = self._subject(subject)
        self._require_read(ctx, ref)
        comment = self._load(ctx, ref, comment_id)
        if comment.author.id != ctx.user_id and not can_moderate:
            raise ForbiddenError("Only the comment author or a moderator may delete it")

        key = comment.subject_key
        owner = self._adapter.owner_id(ref)
        all_comments = self._repo.list(ctx.tenant_id, key)
        has_replies = any(c.parent_comment_id == comment_id for c in all_comments)

        now = utc_iso()
        tombstoned = False
        published = comment
        if has_replies:
            # Publish the TOMBSTONE, not the original. Two reasons:
            #  - the frame must match what a refetch would return, or a live
            #    client removes the row (its delete handler keys on ``deleted``)
            #    while the server still holds a tombstone, and the row reappears
            #    on the next load;
            #  - publishing the original would fan the deleted comment's BODY out
            #    to every channel subscriber after it was deleted.
            published = self._repo.tombstone(comment, owner_id=owner, now_iso=now)
            tombstoned = True
        else:
            self._repo.delete(ctx.tenant_id, owner, comment.created_at, comment.comment_id)

        self._publish_event(
            CommentDeleted(
                subject=self._subject_dict(comment.subject),
                subject_key=key,
                asset_id=subject_owner(comment.subject) or "",
                comment_id=comment.comment_id,
                tombstoned=tombstoned,
            )
        )
        self._publish_realtime(comment.subject, RT_DELETED, published)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _subject_dict(ref: Ref) -> dict:
        return ref.model_dump(mode="json", by_alias=True)

    def _load(self, ctx, ref: Ref, comment_id: str) -> Comment:
        comment = self._repo.find(ctx.tenant_id, subject_key(ref), comment_id)
        if comment is None:
            raise NotFoundError("Comment not found")
        return comment

    def _publish_event(self, event) -> None:
        """Publish a comment domain event.

        The event's ``source`` is deliberately LEFT AT the shared
        ``media-lake.comments`` default rather than being rewritten to the
        hosting domain's source. The EventBridge rule that drives mention
        notifications matches ``source: ["media-lake.comments"]``, and one shared
        source is what keeps the engine subject-agnostic — an entity-comment host
        must not need its own rule.

        Post-deploy validation caught the earlier behaviour (overwriting the
        source with the host domain's, e.g. ``media-lake.assets``): the rule never
        matched, the bridge was never invoked, and mention notifications were
        silently lost with no error surfaced (finding QA-002).
        """
        publish_event(event)

    def _publish_realtime(self, subject: Ref, message_type: str, comment: Comment) -> None:
        """One channel per OWNER; the frame carries ``subject_key`` for client filtering."""
        owner_kind = "entity" if subject.kind == "entity" else "asset"
        publish_realtime(
            source=self._event_source,
            tenant_id=comment.tenant_id,
            channels=[realtime_channel(owner_kind, self._adapter.owner_id(subject))],
            message_type=message_type,
            # The frame is what a REST refetch would return, so it is camelCased the
            # same way ``json_response`` does — the live client patches its cache with
            # it verbatim. ``timeRange`` is OTIO's own vocabulary and stays as written.
            payload=to_camel_case_dict(
                comment.model_dump(mode="json", by_alias=True, exclude_none=True),
                preserve_keys={"timeRange"},
            ),
        )
