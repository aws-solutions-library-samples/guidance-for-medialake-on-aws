"""Bulk placement through the real routes, worker and sweep on moto."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from api.routes import storage_tiering
from infra import tiering_executor
from workers.storage_tier_sweep import handler as sweep
from workers.tier_bulk import handler as bulk_worker

from shared_utilities.exceptions import MediaLakeError
from tests.assets.api.routes.test_overwrite_versioning import _register
from tests.assets.api.routes.test_overwrite_versioning import repo as _repo_fixture
from tests.assets.api.routes.test_storage_tiering import USER, _root, _set_location

repo = _repo_fixture


def _wire(repo, *, root=None, answer=(202, {})):
    roots = MagicMock()
    roots.get.return_value = _root() if root is None else root
    patches = [
        patch.object(storage_tiering, "_repository", repo),
        patch.object(storage_tiering, "_roots", roots),
        patch.object(tiering_executor, "_repository", repo),
        patch.object(tiering_executor, "_roots", roots),
        patch.object(bulk_worker, "_repository", repo),
        patch.object(sweep, "_repository", repo),
        patch.object(storage_tiering, "get_current_context", return_value=USER),
        patch.object(storage_tiering, "publish_event"),
        patch.object(tiering_executor, "publish_event"),
        patch.object(tiering_executor.tier_commands, "request_tier_object", return_value=answer),
        patch.object(storage_tiering.tier_bulk_queue, "fan_out"),
    ]
    return patches


def _run(patches, fn, *args, body=None, query=None):
    started = {}
    for p in patches:
        started[p.attribute] = p.start()
    try:
        if body is not None:
            with patch.object(
                storage_tiering,
                "parse_request_body",
                return_value=storage_tiering.BulkTierRequest.model_validate(body),
            ):
                response = fn.__wrapped__(*args)  # type: ignore[attr-defined]
        else:
            app = storage_tiering.app
            had = "current_event" in app.__dict__
            before = app.__dict__.get("current_event")
            app.current_event = SimpleNamespace(query_string_parameters=query or {})
            try:
                response = fn.__wrapped__(*args)  # type: ignore[attr-defined]
            finally:
                if had:
                    app.current_event = before
                else:
                    del app.__dict__["current_event"]
    finally:
        for p in patches:
            p.stop()
    return json.loads(response.body)["data"], response.status_code, started


def _drain(repo, patches, fan_out):
    """Run the worker for every fan-out message."""
    for p in patches:
        p.start()
    try:
        for call in fan_out.call_args_list:
            tenant_id, bulk_id, count = call.args
            bulk_worker.handler(
                {
                    "Records": [
                        {
                            "messageId": "m",
                            "body": json.dumps(
                                {
                                    "tenant_id": tenant_id,
                                    "bulk_id": bulk_id,
                                    "indexes": list(range(count)),
                                    "user_id": "usr-1",
                                }
                            ),
                        }
                    ]
                },
                MagicMock(),
            )
    finally:
        for p in patches:
            p.stop()


def test_a_bulk_is_accepted_fanned_out_and_decided_by_the_worker(repo):
    _register(size=10, checksum="h", object_version_id="ov-1")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")
    patches = _wire(repo)
    body = {
        "requestId": "req-1",
        "items": [{"assetId": asset_id}, {"assetId": "a-missing"}],
        "tier": "offline",
    }

    data, status, started = _run(patches, storage_tiering.bulk_tier, body=body)

    assert status == 202 and data["reused"] is False
    assert data["summary"]["total"] == 2 and data["summary"]["pending"] == 2
    started["fan_out"].assert_called_once_with("t1", data["bulkId"], 2, user_id="usr-1")

    _drain(repo, patches, started["fan_out"])

    view, _, started = _run(patches, storage_tiering.get_bulk_tier, data["bulkId"])
    assert view["summary"]["queued"] == 1 and view["summary"]["refused"] == 1
    by_asset = {i["assetId"]: i for i in view["items"]}
    assert by_asset[asset_id]["status"] == "queued"
    assert by_asset[asset_id]["requestIds"]
    assert by_asset["a-missing"]["reason"] == "ASSET_NOT_FOUND"
    row = repo.get_placement_request("t1", asset_id, rep_id)
    assert row["bulk_id"] == data["bulkId"] and row["target_class"] == "DEEP_ARCHIVE"


def test_the_same_request_id_returns_the_existing_bulk(repo):
    _register(size=10, checksum="h")
    asset_id, _ = _set_location(repo, storage_class="STANDARD")
    patches = _wire(repo)
    body = {"requestId": "req-dup", "items": [{"assetId": asset_id}], "storageClass": "GLACIER"}

    first, _, started1 = _run(patches, storage_tiering.bulk_tier, body=body)
    second, status, started2 = _run(patches, storage_tiering.bulk_tier, body=body)

    assert status == 202 and second["bulkId"] == first["bulkId"] and second["reused"] is True
    started2["fan_out"].assert_not_called()


def test_dry_run_decides_in_place_and_writes_nothing(repo):
    _register(size=10, checksum="h")
    asset_id, rep_id = _set_location(repo, storage_class="STANDARD")
    patches = _wire(repo)

    data, status, started = _run(
        patches,
        storage_tiering.bulk_tier,
        body={
            "requestId": "req-dry",
            "items": [{"assetId": asset_id, "representationId": rep_id}],
            "tier": "nearline",
            "dryRun": True,
        },
    )

    assert status == 200 and data["dryRun"] is True
    assert (
        data["items"][0]["outcome"] == "queued"
        and data["items"][0]["targetStorageClass"] == "GLACIER_IR"
    )
    started["fan_out"].assert_not_called()
    started["request_tier_object"].assert_not_called()
    assert repo.get_placement_request("t1", asset_id, rep_id) is None


def test_the_sweep_completes_the_bulk_when_every_item_is_terminal(repo):
    _register(size=10, checksum="h")
    asset_id, _ = _set_location(repo, storage_class="STANDARD")
    patches = _wire(repo)
    data, _, started = _run(
        patches,
        storage_tiering.bulk_tier,
        body={"requestId": "req-s", "items": [{"assetId": asset_id}], "tier": "offline"},
    )
    _drain(repo, patches, started["fan_out"])

    # Not yet: the lifecycle rule has not landed.
    with (
        patch.object(sweep, "_repository", repo),
        patch.object(sweep, "publish_event") as published,
    ):
        assert sweep.handler({}, MagicMock())["open"] == 1
    published.assert_not_called()

    _set_location(repo, storage_class="DEEP_ARCHIVE")
    with (
        patch.object(sweep, "_repository", repo),
        patch.object(sweep, "_storage", MagicMock()),
        patch.object(sweep, "publish_event") as published,
    ):
        result = sweep.handler({}, MagicMock())
    assert result["bulk_completed"] == 1
    events = {type(c.args[0]).__name__: c.args[0] for c in published.call_args_list}
    bulk_event = events["StorageTierBulkCompleted"]
    assert (bulk_event.total, bulk_event.completed, bulk_event.requested_by) == (1, 1, "usr-1")
    meta = repo.get_tier_bulk("t1", data["bulkId"])
    assert meta["status"] == "completed" and meta["completed"] == 1
    assert repo.list_open_tier_bulks() == []


def test_bad_bulk_requests_are_400(repo):
    _register(size=10, checksum="h")
    patches = _wire(repo)
    with pytest.raises(ValueError):
        storage_tiering.BulkTierRequest.model_validate(
            {"requestId": "r", "items": [], "tier": "offline"}
        )
    with pytest.raises(MediaLakeError) as info:
        _run(
            patches,
            storage_tiering.bulk_tier,
            body={
                "requestId": "r",
                "items": [{"assetId": "a"}],
                "storageClass": "REDUCED_REDUNDANCY",
            },
        )
    assert info.value.status_code == 400
