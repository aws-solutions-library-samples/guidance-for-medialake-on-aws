"""API tests for saved filters.

A filter is a saved search: private to its owner or shared (admins write shared ones).
My Reviews reads the caller's assignment rows; every other filter reads the projection
bounded by the caller's visibility (their queues, assignments, requests and mentions).
"""

from __future__ import annotations

import json

from tests.reviews import test_api_queues as _queues
from tests.reviews.test_api_queues import _event, _seed, _staff

# The queue tests' fixtures (moto table, handler, stubbed search and directory).
env = _queues.env
handler_fn = _queues.handler_fn

_ADMIN = {"custom:permissions": "reviews:read,reviews:admin"}
_ALICE = {"sub": "alice", "custom:permissions": "reviews:read"}
_BOB = {"sub": "bob", "custom:permissions": "reviews:read"}


def _data(resp):
    return json.loads(resp["body"])["data"]


def _list(handler, ctx, claims):
    resp = handler(_event("GET", "/reviews/filters", claims=claims), ctx)
    assert resp["statusCode"] == 200, resp["body"]
    return {f["filterId"]: f for f in _data(resp)["items"]}


def _create(handler, ctx, claims, **body):
    body = {"name": "Mine", **body}
    return handler(_event("POST", "/reviews/filters", claims=claims, body=body), ctx)


def _put(handler, ctx, claims, filter_id, **body):
    return handler(
        _event(
            "PUT",
            f"/reviews/filters/{filter_id}",
            claims=claims,
            body={"name": "x", **body},
            path_params={"filter_id": filter_id},
        ),
        ctx,
    )


def _delete(handler, ctx, claims, filter_id):
    return handler(
        _event(
            "DELETE",
            f"/reviews/filters/{filter_id}",
            claims=claims,
            path_params={"filter_id": filter_id},
        ),
        ctx,
    )


def test_everyone_gets_my_reviews_and_only_admins_get_all_reviews(handler_fn):
    handler, ctx = handler_fn
    assert set(_list(handler, ctx, _ALICE)) == {"my-reviews"}
    admin = _list(handler, ctx, _ADMIN)
    assert {"my-reviews", "all-reviews"} <= set(admin)
    assert admin["my-reviews"]["editable"] is False


def test_a_private_filter_is_seen_only_by_its_owner(handler_fn):
    handler, ctx = handler_fn
    created = _create(
        handler, ctx, _ALICE, criteria={"queueIds": ["identity"], "assignee": "unassigned"}
    )
    assert created["statusCode"] == 201, created["body"]
    flt = _data(created)
    assert (flt["visibility"], flt["ownerId"]) == ("private", "alice")
    assert flt["criteria"]["queueIds"] == ["identity"]
    assert _list(handler, ctx, _ALICE)[flt["filterId"]]["editable"] is True
    assert flt["filterId"] not in _list(handler, ctx, _BOB)
    # Bob cannot read, change or delete it: it does not exist for him.
    reviews = handler(
        _event(
            "GET",
            f"/reviews/filters/{flt['filterId']}/reviews",
            claims=_BOB,
            path_params={"filter_id": flt["filterId"]},
        ),
        ctx,
    )
    assert reviews["statusCode"] == 404
    assert _put(handler, ctx, _BOB, flt["filterId"])["statusCode"] == 404
    assert _delete(handler, ctx, _BOB, flt["filterId"])["statusCode"] == 404


def test_only_an_admin_shares_a_filter_and_everyone_sees_it(handler_fn):
    handler, ctx = handler_fn
    assert _create(handler, ctx, _ALICE, visibility="shared")["statusCode"] == 403
    shared = _data(
        _create(
            handler,
            ctx,
            _ADMIN,
            name="Urgent",
            visibility="shared",
            criteria={"priorities": ["urgent"]},
        )
    )
    seen = _list(handler, ctx, _ALICE)[shared["filterId"]]
    assert seen["editable"] is False
    assert _put(handler, ctx, _ALICE, shared["filterId"])["statusCode"] == 403
    assert _delete(handler, ctx, _ALICE, shared["filterId"])["statusCode"] == 403
    assert _delete(handler, ctx, _ADMIN, shared["filterId"])["statusCode"] == 204


def test_an_owner_cannot_share_their_filter_without_admin(handler_fn):
    handler, ctx = handler_fn
    flt = _data(_create(handler, ctx, _ALICE))
    assert _put(handler, ctx, _ALICE, flt["filterId"], visibility="shared")["statusCode"] == 403


def test_a_filter_edit_is_version_guarded(handler_fn):
    handler, ctx = handler_fn
    flt = _data(_create(handler, ctx, _ALICE))
    first = _put(handler, ctx, _ALICE, flt["filterId"], name="Renamed", expectedVersion=0)
    assert first["statusCode"] == 200, first["body"]
    assert _data(first)["name"] == "Renamed"
    stale = _put(handler, ctx, _ALICE, flt["filterId"], name="Lost", expectedVersion=0)
    assert stale["statusCode"] == 409


def test_system_filters_cannot_be_changed_or_deleted(handler_fn):
    handler, ctx = handler_fn
    _list(handler, ctx, _ADMIN)
    assert _put(handler, ctx, _ADMIN, "my-reviews")["statusCode"] == 409
    assert _delete(handler, ctx, _ADMIN, "all-reviews")["statusCode"] == 409


def test_unknown_criteria_values_are_refused(handler_fn):
    handler, ctx = handler_fn
    resp = _create(handler, ctx, _ALICE, criteria={"statuses": ["nonsense"]})
    assert resp["statusCode"] == 422


def test_my_reviews_lists_the_callers_open_assignments(handler_fn, env):
    handler, ctx = handler_fn
    _seed(env, "r_mine", assignees=["alice"])
    _seed(env, "r_other", assignees=["bob"])
    _seed(env, "r_waiting")
    resp = handler(
        _event(
            "GET",
            "/reviews/filters/my-reviews/reviews",
            claims=_ALICE,
            path_params={"filter_id": "my-reviews"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert [r["reviewId"] for r in _data(resp)["items"]] == ["r_mine"]


def test_a_filter_search_is_bounded_by_the_callers_queues(handler_fn, env, monkeypatch):
    handler, ctx = handler_fn
    _staff(env, "identity", users=["alice"])
    from infra import search_gateway

    seen = {}

    def _search(flt, ctx_arg, *, member_queue_ids, **_):
        seen["member_queue_ids"] = member_queue_ids
        return {"items": [], "next_cursor": None}

    monkeypatch.setattr(search_gateway, "search_filter", _search)
    flt = _data(_create(handler, ctx, _ALICE))
    resp = handler(
        _event(
            "GET",
            f"/reviews/filters/{flt['filterId']}/reviews",
            claims=_ALICE,
            path_params={"filter_id": flt["filterId"]},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert seen["member_queue_ids"] == ["identity"]
