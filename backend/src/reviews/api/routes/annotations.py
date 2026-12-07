"""Annotation CRUD routes.

Authoring requires an *acting assignee* + reviews:decide; listing
requires participant + reviews:read. ``ensure_in_progress`` fires before the
first write. Out-of-segment placement warns but never blocks.
1,000/review cap; prior-cycle annotations are read-only; OPEN↔RESOLVED via PUT.
"""

from __future__ import annotations

from typing import Any

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]

import deps
import service
from aws_lambda_powertools import Logger
from domain import access
from domain.errors import (
    ForbiddenReviewError,
    LimitExceededError,
    ReviewClosedError,
    ReviewValidationError,
)
from domain.events import AnnotationCreated
from domain.models import (
    MAX_ANNOTATIONS_PER_REVIEW,
    Annotation,
    AnnotationStatus,
    CommentType,
    Principal,
)
from domain.state_machine import ensure_in_progress, is_terminal

from models import CreateAnnotationRequest, UpdateAnnotationRequest
from shared_utilities import (
    get_current_context,
    json_response,
    new_prefixed_id,
    no_content_response,
    paginated_response,
    parse_request_body,
)

logger = Logger(child=True)


def _owner_facts(ctx, review):
    return (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id)
        if review.assets
        else None
    )


def _maybe_transition(repo, ctx, review) -> None:
    """Bump pending → in_progress for acting assignees before a write."""
    effect = ensure_in_progress(ctx, review)
    if effect.should_transition:
        repo.bump_in_progress(review.review_id, review.version, deps.clock().now_iso())


@app.post("/reviews/<review_id>/annotations")
@tracer.capture_method
def create_annotation(review_id: str) -> Any:
    ctx = get_current_context()
    body = parse_request_body(app, CreateAnnotationRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot annotate a terminal review")

    owner_facts = _owner_facts(ctx, review)
    if not access.can_annotate(
        ctx, review, owner_facts=owner_facts, now_iso=deps.clock().now_iso()
    ):
        raise ForbiddenReviewError("Annotation authoring requires an assignee with reviews:decide")

    if repo.count_annotations(review_id) >= MAX_ANNOTATIONS_PER_REVIEW:
        raise LimitExceededError(
            "Annotation limit reached", details={"limit": MAX_ANNOTATIONS_PER_REVIEW}
        )

    # Subject back-ref: unknown subject warns but never blocks.
    if body.subject_key and body.subject_key not in review.subject_keys():
        logger.warning(
            "Annotation references a subject not on the review",
            extra={"review_id": review_id, "subject_key": body.subject_key},
        )
    comment_type = CommentType(body.comment_type)
    extent = _extent(body, comment_type)

    _maybe_transition(repo, ctx, review)

    now = deps.clock().now_iso()
    annotation = Annotation(
        annotation_id=new_prefixed_id("ann"),
        review_id=review_id,
        tenant_id=ctx.tenant_id,
        comment_type=comment_type,
        author=Principal(id=ctx.user_id),
        body=body.body,
        status=AnnotationStatus.OPEN,
        revision_cycle=review.revision_cycle,
        subject_key=body.subject_key,
        extent=extent,
        frame_context=_frame_context(body),
        created_at=now,
        updated_at=now,
    )
    repo.save_annotation_guarded(
        annotation, expected_updated_at=None, revision_cycle=review.revision_cycle
    )
    deps.EventPublisher().publish(
        AnnotationCreated(
            review_id=review_id,
            annotation_id=annotation.annotation_id,
            comment_type=annotation.comment_type.value,
            subject_key=annotation.subject_key,
        )
    )
    service.renew_claim_if_mine(repo, ctx, review)
    return json_response(_annotation_dto(annotation), status_code=201, preserve_keys=_PRESERVE)


@app.get("/reviews/<review_id>/annotations")
@tracer.capture_method
def list_annotations(review_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    service.require_read(ctx, review, owner_facts=_owner_facts(ctx, review), repo=repo)

    params = app.current_event.query_string_parameters or {}
    revision_cycle = params.get("revisionCycle") or params.get("revision_cycle")
    status_filter = params.get("status")

    anns = repo.list_annotations(review_id)
    if revision_cycle is not None:
        rc = int(revision_cycle)
        anns = [a for a in anns if a.revision_cycle == rc]
    if status_filter:
        anns = [a for a in anns if a.status.value == status_filter]

    items = [_annotation_dto(a) for a in anns]
    return paginated_response(items, page_size=len(items), preserve_keys=_PRESERVE)


@app.put("/reviews/<review_id>/annotations/<annotation_id>")
@tracer.capture_method
def update_annotation(review_id: str, annotation_id: str) -> Any:
    ctx = get_current_context()
    body = parse_request_body(app, UpdateAnnotationRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot edit annotations on a terminal review")

    annotation = repo.get_annotation(review_id, annotation_id)
    if annotation is None:
        raise ReviewValidationError("Annotation not found", field="annotationId")

    # Prior-cycle annotations are read-only.
    if annotation.revision_cycle != review.revision_cycle:
        raise ReviewClosedError("Prior-cycle annotations are read-only")

    # Only the author may edit the body; any acting assignee may toggle the
    # OPEN↔RESOLVED status — resolution is a review-level act, not an
    # authorship one.
    owner_facts = _owner_facts(ctx, review)
    if not access.can_annotate(
        ctx, review, owner_facts=owner_facts, now_iso=deps.clock().now_iso()
    ):
        raise ForbiddenReviewError("Annotation updates require an assignee with reviews:decide")
    if body.body is not None and annotation.author.id != ctx.user_id:
        raise ForbiddenReviewError("Only the annotation author may edit its body")

    read_at = annotation.updated_at or annotation.created_at or ""
    if body.body is not None:
        annotation.body = body.body
    if body.status is not None:
        annotation.status = AnnotationStatus(body.status)
    annotation.updated_at = deps.clock().now_iso()
    # Conditional on the row being unchanged and the review still open in this cycle, so
    # a racing edit, toggle, delete or finalization is a 409 instead of a lost update.
    repo.save_annotation_guarded(
        annotation, expected_updated_at=read_at, revision_cycle=review.revision_cycle
    )
    return json_response(_annotation_dto(annotation), preserve_keys=_PRESERVE)


@app.delete("/reviews/<review_id>/annotations/<annotation_id>")
@tracer.capture_method
def delete_annotation(review_id: str, annotation_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    # The same freezes as an edit: a decided review's annotations are its record,
    # and a prior cycle's annotations are read-only.
    if is_terminal(review.status):
        raise ReviewClosedError("Cannot delete annotations on a terminal review")
    annotation = repo.get_annotation(review_id, annotation_id)
    if annotation is None:
        raise ReviewValidationError("Annotation not found", field="annotationId")
    if annotation.revision_cycle != review.revision_cycle:
        raise ReviewClosedError("Prior-cycle annotations are read-only")

    owner_facts = _owner_facts(ctx, review)
    if annotation.author.id != ctx.user_id or not access.can_annotate(
        ctx, review, owner_facts=owner_facts, now_iso=deps.clock().now_iso()
    ):
        raise ForbiddenReviewError("Only the annotation author may delete it")

    repo.delete_annotation_guarded(
        review_id,
        annotation_id,
        expected_updated_at=annotation.updated_at or annotation.created_at or "",
        revision_cycle=review.revision_cycle,
    )
    return no_content_response()


#: OTIO's own vocabulary inside an extent stays as written through the camelCase pass.
_PRESERVE = frozenset({"timeRange"})


def _annotation_dto(annotation: Annotation) -> dict[str, Any]:
    """The wire shape: the extent keeps its ref-contract aliases (``timeRange``, ``frameTime``)."""
    return annotation.model_dump(mode="json", exclude_none=True, by_alias=True)


def _extent(body: CreateAnnotationRequest, comment_type: CommentType):
    """Parse and admit the annotation's extent for its comment type.

    ``ASSET`` carries none; ``TIMECODE`` needs a time range or point; ``REGION`` needs
    a region (a page-range extent is admitted on either positional type for documents).
    """
    from shared_utilities.refs import RefError, parse_ref

    if body.extent is None:
        if comment_type is CommentType.ASSET:
            return None
        raise ReviewValidationError(
            f"{comment_type.value} annotations need an extent", field="extent"
        )
    if comment_type is CommentType.ASSET:
        raise ReviewValidationError("ASSET annotations carry no extent", field="extent")
    try:
        # The shared parser validates extents through a segment ref; the asset id is
        # a placeholder for validation only and is not stored.
        extent = parse_ref({"kind": "asset_segment", "assetId": "_", "extent": body.extent}).extent
    except RefError as exc:
        raise ReviewValidationError(f"Invalid extent: {exc}", field="extent") from None
    allowed = {
        CommentType.TIMECODE: {"time_range", "time_point", "page_range"},
        CommentType.REGION: {"region", "page_range"},
    }[comment_type]
    if extent.kind not in allowed:
        raise ReviewValidationError(
            f"a {comment_type.value} annotation cannot carry a {extent.kind} extent",
            field="extent",
        )
    return extent


def _frame_context(body: CreateAnnotationRequest):
    from domain.models import FrameContext

    if body.frame_context is None:
        return None
    return FrameContext.model_validate(body.frame_context.model_dump())
