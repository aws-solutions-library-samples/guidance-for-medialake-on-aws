# ruff: noqa: F811 — `env` and `handler_fn` are fixtures imported from the threads suite
"""RV-021, RV-032, RV-053: annotation and comment writes keep the freezes and bindings."""

from __future__ import annotations

import json

from tests.reviews.test_api_annotations_comments import (  # noqa: F401
    _event,
    _repo,
    _seed_review,
    env,
    handler_fn,
)


def _annotate(handler, ctx, review_id="rev_1"):
    resp = handler(
        _event(
            "POST",
            f"/reviews/{review_id}/annotations",
            body={"commentType": "ASSET", "body": "note"},
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 201, resp["body"]
    return json.loads(resp["body"])["data"]["annotationId"]


def _comment(handler, ctx, ann_id, review_id="rev_1"):
    resp = handler(
        _event(
            "POST",
            f"/reviews/{review_id}/annotations/{ann_id}/comments",
            body={"body": "first"},
            path_params={"review_id": review_id, "annotation_id": ann_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 201, resp["body"]
    return json.loads(resp["body"])["data"]["commentId"]


def _close(repo, review_id="rev_1"):
    """Mark the review approved directly in the table (a decided review)."""

    repo.table.update_item(
        Key={"PK": f"TENANT#tenant-A#REVIEW#{review_id}", "SK": "METADATA"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "approved"},
    )


def _comment_path(review_id, ann_id, cmt_id):
    return (
        f"/reviews/{review_id}/annotations/{ann_id}/comments/{cmt_id}",
        {"review_id": review_id, "annotation_id": ann_id, "comment_id": cmt_id},
    )


def test_a_comment_on_a_closed_review_cannot_be_edited_through_another_review(handler_fn, env):
    handler, ctx = handler_fn
    repo = _seed_review(env, "rev_1")
    _seed_review(env, "rev_2")
    ann = _annotate(handler, ctx, "rev_1")
    cmt = _comment(handler, ctx, ann, "rev_1")
    _close(repo, "rev_1")

    path, params = _comment_path("rev_2", ann, cmt)  # an open review in the path
    edit = handler(_event("PUT", path, body={"body": "rewritten"}, path_params=params), ctx)
    delete = handler(_event("DELETE", path, path_params=params), ctx)
    # The annotation is not on rev_2, so it is reported as not found.
    assert edit["statusCode"] == 422, edit["body"]
    assert delete["statusCode"] == 422, delete["body"]
    assert repo.get_comment(ann, cmt).body == "first"


def test_an_author_who_lost_access_cannot_edit_their_comment(handler_fn, env):
    handler, ctx = handler_fn
    repo = _seed_review(env, assignees=("reviewer-1", "reviewer-2"))
    ann = _annotate(handler, ctx)
    cmt = _comment(handler, ctx, ann)
    # reviewer-1 is removed from the review; they are no longer a participant.
    repo.table.update_item(
        Key={"PK": "TENANT#tenant-A#REVIEW#rev_1", "SK": "METADATA"},
        UpdateExpression="SET assignees = :a",
        ExpressionAttributeValues={":a": ["reviewer-2"]},
    )
    path, params = _comment_path("rev_1", ann, cmt)
    edit = handler(_event("PUT", path, body={"body": "rewritten"}, path_params=params), ctx)
    delete = handler(_event("DELETE", path, path_params=params), ctx)
    assert edit["statusCode"] == 403, edit["body"]
    assert delete["statusCode"] == 403, delete["body"]
    assert repo.get_comment(ann, cmt).body == "first"


def test_a_decided_review_annotation_cannot_be_deleted(handler_fn, env):
    handler, ctx = handler_fn
    repo = _seed_review(env)
    ann = _annotate(handler, ctx)
    _close(repo)
    resp = handler(
        _event(
            "DELETE",
            f"/reviews/rev_1/annotations/{ann}",
            path_params={"review_id": "rev_1", "annotation_id": ann},
        ),
        ctx,
    )
    assert resp["statusCode"] == 409, resp["body"]
    assert repo.get_annotation("rev_1", ann) is not None


def test_a_stale_annotation_edit_is_a_conflict(handler_fn, env):
    handler, ctx = handler_fn
    repo = _seed_review(env)
    ann_id = _annotate(handler, ctx)
    annotation = repo.get_annotation("rev_1", ann_id)
    stale = annotation.updated_at
    annotation.body = "edited elsewhere"
    annotation.updated_at = "2099-01-01T00:00:00Z"
    repo.save_annotation_guarded(annotation, expected_updated_at=stale, revision_cycle=0)

    import pytest
    from domain.errors import StaleWriteError

    annotation.body = "lost update"
    with pytest.raises(StaleWriteError):
        repo.save_annotation_guarded(annotation, expected_updated_at=stale, revision_cycle=0)


def test_an_edit_cannot_resurrect_a_deleted_comment(handler_fn, env):
    import pytest
    from domain.errors import StaleWriteError

    handler, ctx = handler_fn
    repo = _seed_review(env)
    ann = _annotate(handler, ctx)
    cmt_id = _comment(handler, ctx, ann)
    comment = repo.get_comment(ann, cmt_id)
    repo.delete_comment_guarded(
        ann, cmt_id, review_id="rev_1", expected_updated_at=comment.updated_at, revision_cycle=0
    )
    with pytest.raises(StaleWriteError):
        repo.save_comment_guarded(
            comment, review_id="rev_1", expected_updated_at=comment.updated_at, revision_cycle=0
        )
    assert repo.get_comment(ann, cmt_id) is None


def test_a_write_that_races_finalization_is_refused(handler_fn, env):
    import pytest
    from domain.errors import StaleWriteError

    handler, ctx = handler_fn
    repo = _seed_review(env)
    ann_id = _annotate(handler, ctx)
    annotation = repo.get_annotation("rev_1", ann_id)
    _close(repo)  # the decision lands after the route's terminal check
    annotation.body = "after the fact"
    with pytest.raises(StaleWriteError):
        repo.save_annotation_guarded(
            annotation, expected_updated_at=annotation.updated_at, revision_cycle=0
        )
