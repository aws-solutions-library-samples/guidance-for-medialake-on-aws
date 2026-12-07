"""/downloads routes — create, list, read, mint, restore, cancel; owner-scoped."""

import json
from unittest.mock import MagicMock

import pytest

from tests.assets.domain.download_fakes import Ctx, World


def _event(method, path, body=None, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


@pytest.fixture
def api(downloads_modules, monkeypatch):
    world = World()
    ctx = {"value": Ctx()}
    jobs = downloads_modules["jobs"]
    monkeypatch.setattr(jobs, "download_service", lambda: world.service)
    monkeypatch.setattr(jobs, "get_current_context", lambda: ctx["value"])

    def call(method, path, body=None, query=None):
        lambda_ctx = MagicMock()
        lambda_ctx.function_name = "downloads-api"
        lambda_ctx.memory_limit_in_mb = 128
        lambda_ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:t"
        lambda_ctx.aws_request_id = "req"
        result = downloads_modules["handler"].handler(_event(method, path, body, query), lambda_ctx)
        return result["statusCode"], json.loads(result.get("body") or "{}")

    call.world = world
    call.ctx = ctx
    return call


def test_full_lifecycle(api) -> None:
    w = api.world
    w.asset("a1", "A.mov")
    w.asset("a2", "B.mov")
    status, body = api(
        "POST",
        "/downloads",
        {"items": [{"assetId": "a1"}, {"assetId": "a2"}], "includeMetadata": True},
    )
    assert status == 202
    job_id = body["data"]["job"]["jobId"]

    w.queue.drain(w.worker)
    status, body = api("GET", f"/downloads/{job_id}", query={"includeFiles": "true"})
    assert status == 200 and body["data"]["state"] == "ready"
    assert {f["archivePath"] for f in body["data"]["files"]} == {"A.mov", "B.mov"}

    status, body = api("GET", "/downloads")
    assert [j["jobId"] for j in body["data"]["items"]] == [job_id]

    status, body = api("POST", f"/downloads/{job_id}/url")
    assert status == 200 and body["data"]["files"][0]["filename"].endswith(".zip")

    status, body = api("DELETE", f"/downloads/{job_id}")
    assert status == 200 and body["data"]["removed"] is True


def test_other_users_get_404(api) -> None:
    w = api.world
    w.asset("a1", "A.mov")
    w.asset("a2", "B.mov")
    _, body = api("POST", "/downloads", {"items": [{"assetId": "a1"}, {"assetId": "a2"}]})
    job_id = body["data"]["job"]["jobId"]
    api.ctx["value"] = Ctx(user_id="intruder")
    for method, path in (
        ("GET", f"/downloads/{job_id}"),
        ("POST", f"/downloads/{job_id}/url"),
        ("DELETE", f"/downloads/{job_id}"),
    ):
        status, body = api(method, path)
        assert status == 404, (method, path)


def test_an_archived_selection_answers_with_the_restore_decision(api) -> None:
    w = api.world
    w.asset("a1", "Cold.mov", storage_class="GLACIER")
    w.asset("a2", "Hot.mov")
    items = {"items": [{"assetId": "a1"}, {"assetId": "a2"}]}
    status, body = api("POST", "/downloads", items)
    assert status == 200 and body["data"]["mode"] == "restore_required"
    assert body["data"]["archivedCount"] == 1 and body["data"]["restore"]["tiers"]
    assert "job" not in body["data"] and w.jobs.jobs == {}, "nothing is created yet"
    status, body = api("POST", "/downloads", {**items, "restoreTier": "Bulk"})
    assert status == 202 and body["data"]["job"]["state"] == "restoring"


def test_restore_confirmation_on_a_legacy_job(api) -> None:
    from domain.download_jobs import SelectionItem

    from tests.assets.domain.download_fakes import legacy_restore_required_job

    w = api.world
    w.asset("a1", "Cold.mov", storage_class="GLACIER")
    job_id = legacy_restore_required_job(w, api.ctx["value"], [SelectionItem(asset_id="a1")])
    status, body = api("POST", f"/downloads/{job_id}/restore", {"tier": "Bulk"})
    assert status == 202 and body["data"]["job"]["state"] == "restoring"
    status, body = api("POST", f"/downloads/{job_id}/restore", {"tier": "Bulk"})
    assert status == 409


def test_empty_selection_is_rejected(api) -> None:
    status, _ = api("POST", "/downloads", {"items": []})
    assert status in (400, 422)


def test_a_bad_cursor_is_a_400(api, monkeypatch) -> None:
    def refuse(*_a, **_k):
        raise ValueError("cursor does not belong to this listing")

    monkeypatch.setattr(api.world.jobs, "list_by_owner", refuse)
    status, body = api("GET", "/downloads", query={"cursor": "garbage"})
    assert status == 400
    assert body["error"]["code"] == "DOWNLOAD_INVALID"


def test_a_segment_item_carries_its_extent_and_quality(api) -> None:
    w = api.world
    w.asset(
        "v1",
        "Talk.mov",
        technical={
            "video": [{"frame_rate": 25}],
            "audio": [{}],
            "general": {"duration_seconds": 30},
        },
    )
    extent = {
        "kind": "time_range",
        "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 1, "rate": 1}},
    }
    status, body = api(
        "POST",
        "/downloads",
        {"items": [{"assetId": "v1", "extent": extent}], "quality": "original"},
    )
    assert status == 202, body
    assert body["data"]["job"]["state"] == "rendering"
    assert body["data"]["files"][0]["segment"]["quality"] == "original"
    w.queue.drain(w.worker)
    status, body = api("POST", f"/downloads/{body['data']['job']['jobId']}/url")
    assert status == 200 and body["data"]["files"][0]["filename"] == (
        "Talk 00-00-02-00 to 00-00-02-24.mp4"
    )


def test_an_unknown_quality_is_a_400(api) -> None:
    status, _ = api("POST", "/downloads", {"items": [{"assetId": "a"}], "quality": "4k"})
    assert status == 400


def test_extents_round_trip_verbatim(api) -> None:
    w = api.world
    w.asset("v1", "Talk.mov", technical={"video": [{"frame_rate": 25}], "audio": [{}]})
    w.asset("a2", "Still.png", files={"a2/still.png": b"i" * 9})
    extent = {"kind": "page_range", "pageStart": 2, "pageEnd": 3}  # not a document: rejected
    status, body = api(
        "POST", "/downloads", {"items": [{"assetId": "v1", "extent": extent}, {"assetId": "a2"}]}
    )
    assert status == 200
    assert body["data"]["rejected"][0]["extent"] == extent
    ranged = {
        "kind": "time_range",
        "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 1, "rate": 1}},
    }
    status, body = api("POST", "/downloads", {"items": [{"assetId": "v1", "extent": ranged}]})
    assert body["data"]["files"][0]["segment"]["extent"] == ranged
