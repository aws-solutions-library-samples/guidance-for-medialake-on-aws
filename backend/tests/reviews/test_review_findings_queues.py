# ruff: noqa: F811 — `env` and `handler_fn` are fixtures imported from the queues suite
"""Queue visibility is enforced.

RV-035 found that a restricted queue's contents were readable by anyone who knew its id.
With review queues, visibility is membership: admins and members (directly
or through a team in ``custom:teams``) see a queue and its reviews; everyone else gets a
404 that does not disclose the queue exists. A new queue starts with no members, so only
admins see it until it is staffed (the old "open by default" no longer holds).
"""

from __future__ import annotations

import json

from tests.reviews.test_api_queues import _event, _seed, _staff, env, handler_fn  # noqa: F401

ADMIN = {"custom:permissions": "reviews:read,reviews:admin"}


def _as(event, *, teams=None, sub=None):
    claims = event["requestContext"]["authorizer"]["claims"]
    if teams:
        claims["custom:teams"] = teams
    if sub:
        claims["sub"] = sub
    return event


def _create(handler, ctx, body):
    resp = handler(_event("POST", "/reviews/queues", claims=ADMIN, body=body), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    return json.loads(resp["body"])["data"]["queueId"]


def _listed(handler, ctx, **who):
    resp = handler(_as(_event("GET", "/reviews/queues"), **who), ctx)
    return {q["queueId"] for q in json.loads(resp["body"])["data"]["items"]}


def _open(handler, ctx, queue_id, **who):
    path = f"/reviews/queues/{queue_id}/reviews"
    resp = handler(_as(_event("GET", path, path_params={"queue_id": queue_id}), **who), ctx)
    return resp["statusCode"]


def test_a_new_queue_is_seen_only_by_admins_until_staffed(handler_fn, env):
    handler, ctx = handler_fn
    qid = _create(handler, ctx, {"name": "Open"})
    assert qid not in _listed(handler, ctx)
    assert _open(handler, ctx, qid) == 404
    resp = handler(_event("GET", "/reviews/queues", claims=ADMIN), ctx)
    assert qid in {q["queueId"] for q in json.loads(resp["body"])["data"]["items"]}


def test_a_team_staffed_queue_is_hidden_from_non_members(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, "qc-desk", teams=["qc"])
    _seed(env, "r1", queue="qc-desk")
    assert "qc-desk" not in _listed(handler, ctx, teams="other")
    assert _open(handler, ctx, "qc-desk", teams="other") == 404
    assert "qc-desk" in _listed(handler, ctx, teams="qc")
    assert _open(handler, ctx, "qc-desk", teams="qc") == 200


def test_a_user_member_sees_the_queue_without_any_team(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, "qc-desk", users=["m1"])
    assert _open(handler, ctx, "qc-desk", sub="m1") == 200
    assert _open(handler, ctx, "qc-desk", sub="m2") == 404


def test_a_non_member_cannot_read_a_queued_review_by_id(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, "qc-desk", teams=["qc"])
    _seed(env, "r1", queue="qc-desk")
    path = "/reviews/r1"
    outsider = handler(_as(_event("GET", path, path_params={"review_id": "r1"}), teams="x"), ctx)
    member = handler(_as(_event("GET", path, path_params={"review_id": "r1"}), teams="qc"), ctx)
    assert outsider["statusCode"] == 403
    assert member["statusCode"] == 200, member["body"]
