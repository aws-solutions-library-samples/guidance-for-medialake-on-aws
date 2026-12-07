"""Bulk trash route: ``POST /assets/bulk/trash``.

Each item runs the single trash command with its own ``expectedRev``, so these tests pin
per-asset outcomes, revision conflicts, tenant scoping, and refusal of malformed or
oversized requests before touching the repository.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.services import AssetNotDeletable

from tests.assets.api.test_handler import _ctx, _event
from tests.assets.outbox_helpers import capture_committed

_ROUTE = "api.routes.delete_asset"


def _core(asset_id: str, status: str = "active") -> dict:
    return {"asset_id": asset_id, "status": status, "rev": 3}


@pytest.fixture
def repo():
    with (
        patch(f"{_ROUTE}._repository") as mock_repo,
        capture_committed(f"{_ROUTE}.publish_committed") as mock_publish,
        patch(f"{_ROUTE}.get_current_context") as mock_ctx,
    ):
        mock_ctx.return_value = _ctx()
        cores = {
            "a1": _core("a1"),
            "a2": _core("a2"),
            "gone": _core("gone", "trashed"),
        }
        mock_repo.find_meta_core.side_effect = lambda _tenant, asset_id: cores.get(asset_id)
        mock_repo.apply_lifecycle.side_effect = lambda _t, asset_id, **kw: {
            **cores.get(asset_id, {"asset_id": asset_id}),
            **{k: v for k, v in kw["updates"].items() if v is not None},
            "rev": kw["expected_rev"] + 1,
        }
        yield mock_repo, mock_publish


def _bulk(body, lambda_context):
    from api.handler import handler

    return handler(_event("POST", "/assets/bulk/trash", body=body), lambda_context)


def _items(*ids, rev=3):
    return [{"assetId": i, "expectedRev": rev} for i in ids]


def _data(resp) -> dict:
    return json.loads(resp["body"])["data"]


class TestBulkDelete:
    def test_deletes_every_id_and_reports_totals(self, repo, lambda_context):
        mock_repo, _publish = repo
        resp = _bulk({"items": _items("a1", "a2")}, lambda_context)
        assert resp["statusCode"] == 200
        data = _data(resp)
        assert data["deleted"] == 2 and data["failed"] == 0
        assert [r["assetId"] for r in data["results"]] == ["a1", "a2"]
        assert all(r["result"] == "deleted" for r in data["results"])

    def test_partial_success_reports_each_failure(self, repo, lambda_context):
        from domain.services import move_to_trash as real

        def trash(repo_, tenant, asset_id, user, **kw):
            if asset_id == "a2":
                raise AssetNotDeletable(asset_id, "quarantined")
            return real(repo_, tenant, asset_id, user, **kw)

        with patch(f"{_ROUTE}.move_to_trash", side_effect=trash):
            resp = _bulk({"items": _items("a1", "nope", "a2")}, lambda_context)
        assert resp["statusCode"] == 200
        data = _data(resp)
        assert data["deleted"] == 1 and data["failed"] == 2
        by_id = {r["assetId"]: r for r in data["results"]}
        assert by_id["a1"]["result"] == "deleted"
        assert by_id["nope"]["result"] == "notFound"
        assert by_id["a2"]["result"] == "rejected"
        assert by_id["a2"]["code"] == "INVALID_STATE"
        assert by_id["a2"]["status"] == "quarantined"
        assert "quarantined" in by_id["a2"]["message"]
        assert by_id["nope"]["code"] == "NOT_FOUND"

    def test_already_deleted_is_idempotent_and_publishes_nothing(self, repo, lambda_context):
        mock_repo, mock_publish = repo
        data = _data(_bulk({"items": _items("gone")}, lambda_context))
        assert data["deleted"] == 1
        mock_repo.apply_lifecycle.assert_not_called()
        mock_publish.assert_not_called()

    def test_duplicate_ids_are_deleted_and_reported_once(self, repo, lambda_context):
        mock_repo, _publish = repo
        data = _data(_bulk({"items": _items("a1", "a1", " a1 ")}, lambda_context))
        assert len(data["results"]) == 1
        assert mock_repo.apply_lifecycle.call_count == 1

    def test_every_read_is_scoped_to_the_caller_tenant(self, repo, lambda_context):
        mock_repo, _publish = repo
        _bulk({"items": _items("a1", "a2")}, lambda_context)
        tenants = {call.args[0] for call in mock_repo.find_meta_core.call_args_list}
        assert tenants == {"tenant-1"}

    def test_one_infra_failure_does_not_hide_the_rest(self, repo, lambda_context):
        mock_repo, _publish = repo
        original = mock_repo.find_meta_core.side_effect

        def flaky(tenant, asset_id):
            if asset_id == "a1":
                raise RuntimeError("dynamo down")
            return original(tenant, asset_id)

        mock_repo.find_meta_core.side_effect = flaky
        data = _data(_bulk({"items": _items("a1", "a2")}, lambda_context))
        by_id = {r["assetId"]: r for r in data["results"]}
        assert by_id["a1"] == {
            "assetId": "a1",
            "result": "rejected",
            "code": "INTERNAL_ERROR",
            "message": "internal error",
        }
        assert by_id["a2"]["result"] == "deleted"

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"assetIds": ["a1"]},
            {"items": []},
            {"items": "a1"},
            {"items": _items("")},
            {"items": [{"assetId": "a1"}]},
            {"items": [{"assetId": "x" * 129, "expectedRev": 0}]},
            {"items": _items(*[f"a{i}" for i in range(501)])},
        ],
    )
    def test_malformed_requests_are_refused_before_any_delete(self, repo, lambda_context, body):
        mock_repo, _publish = repo
        resp = _bulk(body, lambda_context)
        assert resp["statusCode"] in (400, 422)
        mock_repo.find_meta_core.assert_not_called()

    def test_reason_is_forwarded(self, repo, lambda_context):
        with patch(f"{_ROUTE}.move_to_trash") as trash:
            trash.return_value = MagicMock(core={"status": "trashed"}, events=[])
            _bulk({"items": _items("a1"), "reason": "cleanup"}, lambda_context)
        assert trash.call_args.kwargs["reason"] == "cleanup"

    def test_a_stale_rev_is_reported_and_writes_nothing(self, repo, lambda_context):
        mock_repo, mock_publish = repo
        data = _data(_bulk({"items": _items("a1", rev=2)}, lambda_context))
        assert data["results"][0]["code"] == "REVISION_CONFLICT"
        mock_repo.apply_lifecycle.assert_not_called()
        mock_publish.assert_not_called()

    def test_the_old_routes_are_gone(self, repo, lambda_context):
        from api.handler import handler

        old_bulk = handler(
            _event("POST", "/assets/bulk/delete", body={"assetIds": ["a1"]}), lambda_context
        )
        old_single = handler(
            _event("DELETE", "/assets/a1", path_params={"asset_id": "a1"}), lambda_context
        )
        assert old_bulk["statusCode"] in (404, 405)
        assert old_single["statusCode"] in (404, 405)


class TestBulkScaleAndBudget:
    def test_accepts_500_ids_and_keeps_request_order(self, repo, lambda_context):
        mock_repo, _publish = repo
        mock_repo.find_meta_core.side_effect = lambda _t, asset_id: _core(asset_id)
        ids = [f"x{i}" for i in range(500)]
        data = _data(_bulk({"items": _items(*ids)}, lambda_context))
        assert data["deleted"] == 500 and data["failed"] == 0 and data["notAttempted"] == 0
        # Parallel execution must not reorder the report.
        assert [r["assetId"] for r in data["results"]] == ids

    def test_ids_not_started_within_the_budget_are_reported_not_attempted(
        self, repo, lambda_context
    ):
        mock_repo, _publish = repo
        mock_repo.find_meta_core.side_effect = lambda _t, asset_id: _core(asset_id)
        with patch(f"{_ROUTE}._BULK_TIME_BUDGET_SECONDS", -1.0):
            data = _data(_bulk({"items": _items("a1", "a2")}, lambda_context))
        assert data["deleted"] == 0 and data["failed"] == 0 and data["notAttempted"] == 2
        assert {r["code"] for r in data["results"]} == {"NOT_ATTEMPTED"}
        # Untouched: safe to resubmit.
        mock_repo.find_meta_core.assert_not_called()

    def test_worker_threads_see_the_request_context(self, repo, lambda_context):
        """`publish_event` stamps correlation id and actor from contextvars; a worker
        thread that did not inherit them would publish events with no audit trail."""
        import contextvars

        marker = contextvars.ContextVar("marker", default="unset")
        seen: list[str] = []

        def trash(repo_, tenant, asset_id, user, **kw):
            seen.append(marker.get())
            return MagicMock(core={"status": "trashed"}, events=[])

        marker.set("request")
        with patch(f"{_ROUTE}.move_to_trash", side_effect=trash):
            _bulk({"items": _items("a1", "a2", "a3")}, lambda_context)
        assert seen == ["request"] * 3
