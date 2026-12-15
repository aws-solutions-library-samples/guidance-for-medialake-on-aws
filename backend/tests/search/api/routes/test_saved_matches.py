"""PUT and DELETE /search/saved-matches/{ownerRef}."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from domain.saved_match import (
    SavedMatchLimitExceeded,
    SavedMatchRecord,
    SavedMatchVersionConflict,
    saved_match_id,
)
from domain.saved_match_backfill import BackfillJob

from tests.search.api.routes.test_content_search_route import _api_event

_AUTHORIZER_ROOT = Path(__file__).resolve().parents[4] / "src" / "auth" / "custom_authorizer"
_ROUTE = "routes.saved_matches"
_T = "tnt_0000000000000001"
_REF = "collection:c1:rule:r1"
_PATH = f"/search/saved-matches/{_REF}"
_RULE = {
    "schemaVersion": 1,
    "target": "asset",
    "match": {"field": "asset_type", "op": "in", "value": ["video"]},
}


def _ctx(service=True, permissions=("search.saved-matches:write",)):
    return SimpleNamespace(
        tenant_id=_T, is_service=service, has_permission=lambda p: p in permissions
    )


def _call(method, path=_PATH, body=None, ctx=None):
    from handler import app

    with patch(f"{_ROUTE}.get_current_context", return_value=ctx or _ctx()):
        resp = app.resolve(_api_event(method, path, body=body), None)
    return resp["statusCode"], json.loads(resp["body"]) if resp["body"] else None


@pytest.fixture
def store():
    with patch(f"{_ROUTE}.saved_match_store") as mocked:
        mocked.put.return_value = True
        mocked.delete.return_value = object()
        yield mocked


@pytest.fixture(autouse=True)
def backfills():
    """The job table and the queue: ``start`` echoes a running job of the record it is given."""
    with patch(f"{_ROUTE}.saved_match_backfill_store") as mocked:
        mocked.start.side_effect = lambda record, now: _job(record.saved_match_version, "bf_new")
        mocked.get.return_value = None
        yield mocked


def _job(version, backfill_id, state="running"):
    return BackfillJob(
        tenant_id=_T,
        owner_ref=_REF,
        saved_match_id=saved_match_id(_T, _REF),
        target="asset",
        saved_match_version=version,
        backfill_id=backfill_id,
        state=state,
    )


def _put(body=None, **kwargs):
    return _call("PUT", body=body or {"savedMatchVersion": 2, "rule": _RULE}, **kwargs)


def test_put_validates_stores_and_answers_202(store):
    status, body = _put()
    assert status == 202
    assert body["data"]["savedMatchId"] == saved_match_id(_T, _REF)
    assert body["data"]["ownerRef"] == _REF
    assert body["data"]["savedMatchVersion"] == 2
    record = store.put.call_args.args[0]
    assert (record.tenant_id, record.owner_ref, record.target, record.saved_match_version) == (
        _T,
        _REF,
        "asset",
        2,
    )
    assert json.loads(record.rule_json) == _RULE


def test_a_repeat_is_reported_and_still_202(store):
    store.put.return_value = False
    status, body = _put()
    assert status == 202 and body["data"]["repeated"] is True


def test_a_new_version_starts_a_backfill_and_answers_with_its_id(store, backfills):
    status, body = _put()
    assert status == 202
    assert body["data"]["backfillId"] == "bf_new" and body["data"]["repeated"] is False
    record = backfills.start.call_args.args[0]
    assert record.saved_match_version == 2 and record.owner_ref == _REF
    backfills.enqueue.assert_called_once()
    assert backfills.enqueue.call_args.args[0].backfill_id == "bf_new"


def test_a_repeat_while_the_backfill_runs_answers_with_it_and_queues_it_again(store, backfills):
    store.put.return_value = False
    backfills.get.return_value = _job(2, "bf_live")
    status, body = _put()
    assert status == 202 and body["data"]["backfillId"] == "bf_live"
    backfills.start.assert_not_called()
    assert backfills.enqueue.call_args.args[0].backfill_id == "bf_live"


def test_a_repeat_after_the_backfill_completed_starts_nothing(store, backfills):
    store.put.return_value = False
    backfills.get.return_value = _job(2, "bf_done", state="completed")
    status, body = _put()
    assert status == 202 and body["data"]["backfillId"] == "bf_done"
    backfills.start.assert_not_called()
    backfills.enqueue.assert_not_called()


@pytest.mark.parametrize("state", ["failed", "cancelled"])
def test_a_repeat_after_a_failed_backfill_starts_a_new_one(store, backfills, state):
    store.put.return_value = False
    backfills.get.return_value = _job(2, "bf_old", state=state)
    status, body = _put()
    assert status == 202 and body["data"]["backfillId"] == "bf_new"


def test_a_repeat_whose_first_call_never_started_a_job_starts_one(store, backfills):
    store.put.return_value = False
    backfills.get.return_value = None
    assert _put()[1]["data"]["backfillId"] == "bf_new"
    backfills.get.return_value = _job(1, "bf_older")  # a job of another version
    assert _put()[1]["data"]["backfillId"] == "bf_new"


def test_an_invalid_rule_starts_no_backfill(store, backfills):
    _put({"savedMatchVersion": 1, "rule": {"target": "asset"}})
    backfills.start.assert_not_called()


def test_post_backfill_starts_a_new_job_for_the_stored_version(store, backfills):
    store.get.return_value = SavedMatchRecord(_T, _REF, saved_match_id(_T, _REF), "asset", 7, "{}")
    status, body = _call("POST", f"{_PATH}/backfill")
    assert status == 202
    assert body["data"]["backfillId"] == "bf_new" and body["data"]["savedMatchVersion"] == 7
    assert body["data"]["savedMatchId"] == saved_match_id(_T, _REF)
    store.get.assert_called_once_with(_T, _REF)
    assert backfills.start.call_args.args[0].saved_match_version == 7
    backfills.enqueue.assert_called_once()


def test_post_backfill_of_an_unregistered_saved_match_is_a_404(store, backfills):
    store.get.return_value = None
    status, body = _call("POST", f"{_PATH}/backfill")
    assert status == 404
    backfills.start.assert_not_called()


def test_post_backfill_needs_the_service(store, backfills):
    assert _call("POST", f"{_PATH}/backfill", ctx=_ctx(service=False))[0] == 403
    assert _call("POST", f"{_PATH}/backfill", ctx=_ctx(permissions=()))[0] == 403
    assert _call("POST", "/search/saved-matches/nope/backfill")[0] in (400, 403)
    backfills.start.assert_not_called()


def test_an_entity_rule_is_validated_against_the_entity_catalog(store):
    rule = {
        "schemaVersion": 1,
        "target": "entity",
        "match": {"field": "entity_type_id", "op": "in", "value": ["person"]},
    }
    assert _put({"savedMatchVersion": 1, "rule": rule})[0] == 202
    assert store.put.call_args.args[0].target == "entity"


@pytest.mark.parametrize(
    "rule",
    [
        {**_RULE, "match": {"field": "access.project_ids", "op": "in", "value": ["x"]}},
        {**_RULE, "match": {"field": "nope", "op": "exists"}},
        {**_RULE, "schemaVersion": 2},
        {"target": "asset"},
    ],
)
def test_an_invalid_rule_is_a_400_listing_the_violations(store, rule):
    status, body = _put({"savedMatchVersion": 1, "rule": rule})
    assert status == 400
    assert body["error"]["code"] == "INVALID_RULE" and body["error"]["details"]
    store.put.assert_not_called()


@pytest.mark.parametrize("target", [None, "segment", 3])
def test_an_unknown_target_is_a_validation_error(store, target):
    status, body = _put({"savedMatchVersion": 1, "rule": {**_RULE, "target": target}})
    assert status == 400 and "rule.target" in json.dumps(body)


@pytest.mark.parametrize(
    "body",
    [
        {"rule": _RULE},
        {"savedMatchVersion": 0, "rule": _RULE},
        {"savedMatchVersion": 1},
        {"savedMatchVersion": 1, "rule": _RULE, "extra": 1},
    ],
)
def test_a_malformed_body_is_a_400(store, body):
    assert _put(body)[0] == 400


@pytest.mark.parametrize("ref", ["collection:c1", "x", "collection:c1:rule:r1:z"])
def test_a_malformed_owner_ref_is_a_400(store, ref):
    assert (
        _call("PUT", f"/search/saved-matches/{ref}", {"savedMatchVersion": 1, "rule": _RULE})[0]
        == 400
    )
    assert _call("DELETE", f"/search/saved-matches/{ref}")[0] == 400


def test_the_limit_is_a_typed_409(store):
    store.put.side_effect = SavedMatchLimitExceeded(500)
    status, body = _put()
    assert status == 409
    assert body["error"]["code"] == "SAVED_MATCH_LIMIT_EXCEEDED"


def test_a_version_conflict_is_a_409(store):
    store.put.side_effect = SavedMatchVersionConflict("older", 5)
    status, body = _put()
    assert status == 409 and body["error"]["code"] == "SAVED_MATCH_VERSION_CONFLICT"


def test_delete_answers_202_and_reports_whether_it_removed(store):
    status, body = _call("DELETE")
    assert status == 202 and body["data"]["removed"] is True
    store.delete.assert_called_once_with(_T, _REF)
    store.delete.return_value = None
    status, body = _call("DELETE")
    assert status == 202 and body["data"]["removed"] is False


def test_delete_also_removes_the_backfill_job_row(store, backfills):
    _call("DELETE")
    backfills.delete.assert_called_once_with(_T, _REF)
    # Also when the saved match was already gone: the job row may be all that is left.
    store.delete.return_value = None
    backfills.delete.reset_mock()
    _call("DELETE")
    backfills.delete.assert_called_once_with(_T, _REF)


@pytest.mark.parametrize(
    "ctx",
    [
        _ctx(service=False),
        _ctx(permissions=("search:read",)),
        _ctx(service=False, permissions=("search.saved-matches:write",)),
    ],
)
def test_a_caller_that_is_not_the_service_is_refused(store, backfills, ctx):
    assert _put(ctx=ctx)[0] == 403
    assert _call("DELETE", ctx=ctx)[0] == 403
    store.put.assert_not_called()
    store.delete.assert_not_called()
    backfills.delete.assert_not_called()


def test_the_tenant_is_the_callers_never_the_body(store):
    _put({"savedMatchVersion": 1, "rule": _RULE})
    assert store.put.call_args.args[0].tenant_id == _T


def test_the_routes_need_the_service_only_permission():
    sys.path.insert(0, str(_AUTHORIZER_ROOT))
    try:
        from route_permissions import get_required_permission

        for method, suffix in (("PUT", ""), ("DELETE", ""), ("POST", "/backfill")):
            assert (
                get_required_permission(method, f"search/saved-matches/{_REF}{suffix}")
                == "search.saved-matches:write"
            )
    finally:
        sys.path.remove(str(_AUTHORIZER_ROOT))


# --- POST /search/saved-matches/preview ---------------------------------------------------

_PREVIEW = "/search/saved-matches/preview"


@pytest.fixture
def counted():
    with patch(f"{_ROUTE}.saved_match_preview") as mocked:
        mocked.count.return_value = 42
        yield mocked


def test_preview_counts_the_compiled_rule_for_the_callers_tenant(store, backfills, counted):
    status, body = _call("POST", _PREVIEW, body={"rule": _RULE})
    assert status == 200
    assert body["data"] == {"target": "asset", "count": 42}
    tenant, target, query = counted.count.call_args.args
    assert (tenant, target) == (_T, "asset")
    assert query == {"term": {"asset_type": "video"}} or "asset_type" in json.dumps(query)


def test_preview_stores_nothing_and_starts_no_backfill(store, backfills, counted):
    _call("POST", _PREVIEW, body={"rule": _RULE})
    store.put.assert_not_called()
    backfills.start.assert_not_called()
    backfills.enqueue.assert_not_called()


def test_preview_needs_the_service(store, backfills, counted):
    assert _call("POST", _PREVIEW, body={"rule": _RULE}, ctx=_ctx(service=False))[0] == 403
    assert _call("POST", _PREVIEW, body={"rule": _RULE}, ctx=_ctx(permissions=()))[0] == 403
    counted.count.assert_not_called()


@pytest.mark.parametrize(
    "rule",
    [
        {**_RULE, "match": {"field": "nope", "op": "exists"}},
        {**_RULE, "schemaVersion": 2},
    ],
)
def test_preview_refuses_an_invalid_rule_like_a_registration(store, backfills, counted, rule):
    status, body = _call("POST", _PREVIEW, body={"rule": rule})
    assert status == 400
    assert body["error"]["code"] == "INVALID_RULE" and body["error"]["details"]
    counted.count.assert_not_called()


def test_preview_refuses_an_unknown_target(store, backfills, counted):
    status, _ = _call("POST", _PREVIEW, body={"rule": {**_RULE, "target": "segment"}})
    assert status == 400
    counted.count.assert_not_called()
