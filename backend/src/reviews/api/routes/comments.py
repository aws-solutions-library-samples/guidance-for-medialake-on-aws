"""Threaded comment routes on annotations.

Participant + reviews:read to comment (mentioned users may reply); depth ≤ 3;
@mentions grant review-scoped access + publish an event; author-only edit/delete;
threads freeze at terminal status; 100/annotation cap.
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
from domain.errors import (
    ForbiddenReviewError,
    LimitExceededError,
    ReviewClosedError,
    ReviewValidationError,
)
from domain.events import CommentCreated
from domain.models import (
    MAX_COMMENT_DEPTH,
    MAX_COMMENTS_PER_ANNOTATION,
    Comment,
    Principal,
)
from domain.state_machine import ensure_in_progress, is_terminal

from models import CreateCommentRequest, UpdateCommentRequest
from shared_utilities import (
    get_current_context,
    json_response,
    new_prefixed_id,
    no_content_response,
    paginated_response,
    parse_request_body,
)

logger = Logger(child=True)


def _load_annotation(repo, review_id: str, annotation_id: str):
    annotation = repo.get_annotation(review_id, annotation_id)
    if annotation is None:
        raise ReviewValidationError("Annotation not found", field="annotationId")
    return annotation


def _load_own_comment(ctx, repo, review, annotation_id: str, comment_id: str, *, verb: str):
    """The caller's own comment, on an annotation of THIS review.

    Comments live in the annotation's partition, so without binding the annotation to the
    path's review an author could name any open review in the path and edit a comment on
    a terminal one. The author must also still be able to comment on the review.
    """
    _load_annotation(repo, review.review_id, annotation_id)
    service.require_comment(ctx, review, repo=repo)
    comment = repo.get_comment(annotation_id, comment_id)
    if comment is None:
        raise ReviewValidationError("Comment not found", field="commentId")
    if comment.author.id != ctx.user_id:
        raise ForbiddenReviewError(f"Only the comment author may {verb} it")
    return comment


@app.post("/reviews/<review_id>/annotations/<annotation_id>/comments")
@tracer.capture_method
def create_comment(review_id: str, annotation_id: str) -> Any:
    ctx = get_current_context()
    body = parse_request_body(app, CreateCommentRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Comment threads are frozen on a terminal review")

    service.require_comment(ctx, review, repo=repo)
    _load_annotation(repo, review_id, annotation_id)

    # A first write by an acting assignee bumps pending → in_progress.
    effect = ensure_in_progress(ctx, review)
    if effect.should_transition:
        repo.bump_in_progress(review.review_id, review.version, deps.clock().now_iso())

    if repo.count_comments(annotation_id) >= MAX_COMMENTS_PER_ANNOTATION:
        raise LimitExceededError(
            "Comment limit reached", details={"limit": MAX_COMMENTS_PER_ANNOTATION}
        )

    # Depth: a reply attaches at min(parent.depth + 1, 3).
    depth = 0
    if body.parent_comment_id:
        parent = repo.get_comment(annotation_id, body.parent_comment_id)
        if parent is None:
            raise ReviewValidationError("Parent comment not found", field="parentCommentId")
        depth = min(parent.depth + 1, MAX_COMMENT_DEPTH)

    now = deps.clock().now_iso()
    comment = Comment(
        comment_id=new_prefixed_id("cmt"),
        annotation_id=annotation_id,
        tenant_id=ctx.tenant_id,
        author=Principal(id=ctx.user_id),
        body=body.body,
        parent_comment_id=body.parent_comment_id,
        depth=depth,
        mentions=list(body.mentions),
        created_at=now,
        updated_at=now,
    )
    repo.save_comment_guarded(
        comment,
        review_id=review_id,
        expected_updated_at=None,
        revision_cycle=review.revision_cycle,
    )

    # @mentions grant review-scoped access + publish.
    if body.mentions:
        repo.add_mentioned_users(review_id, list(body.mentions), now)
    deps.EventPublisher().publish(
        CommentCreated(
            review_id=review_id,
            annotation_id=annotation_id,
            comment_id=comment.comment_id,
            mentions=list(body.mentions),
        )
    )
    service.renew_claim_if_mine(repo, ctx, review)
    return json_response(comment.model_dump(mode="json", exclude_none=True), status_code=201)


@app.get("/reviews/<review_id>/annotations/<annotation_id>/comments")
@tracer.capture_method
def list_comments(review_id: str, annotation_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    service.require_comment(ctx, review, repo=repo)
    _load_annotation(repo, review_id, annotation_id)

    comments = repo.list_comments(annotation_id)
    items = [c.model_dump(mode="json", exclude_none=True) for c in comments]
    return paginated_response(items, page_size=len(items))


@app.put("/reviews/<review_id>/annotations/<annotation_id>/comments/<comment_id>")
@tracer.capture_method
def update_comment(review_id: str, annotation_id: str, comment_id: str) -> Any:
    ctx = get_current_context()
    body = parse_request_body(app, UpdateCommentRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Comment threads are frozen on a terminal review")

    comment = _load_own_comment(ctx, repo, review, annotation_id, comment_id, verb="edit")
    read_at = comment.updated_at or comment.created_at or ""
    comment.body = body.body
    comment.updated_at = deps.clock().now_iso()
    repo.save_comment_guarded(
        comment,
        review_id=review_id,
        expected_updated_at=read_at,
        revision_cycle=review.revision_cycle,
    )
    return json_response(comment.model_dump(mode="json", exclude_none=True))


@app.delete("/reviews/<review_id>/annotations/<annotation_id>/comments/<comment_id>")
@tracer.capture_method
def delete_comment(review_id: str, annotation_id: str, comment_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)
    if is_terminal(review.status):
        raise ReviewClosedError("Comment threads are frozen on a terminal review")

    comment = _load_own_comment(ctx, repo, review, annotation_id, comment_id, verb="delete")
    repo.delete_comment_guarded(
        annotation_id,
        comment_id,
        review_id=review_id,
        expected_updated_at=comment.updated_at or comment.created_at or "",
        revision_cycle=review.revision_cycle,
    )
    return no_content_response()
