"""GET /pipelines/executions/{id} for an execution whose hot row has expired.

After TTL the archiver leaves a ``COLDPTR#`` row and a cold copy. These tests
prove the route returns that copy, in the hot shape, and cover the neighbouring
inputs: missing cold object, no pointer, other tenant, partial archive, cold tier
not configured, and the real fetcher's configuration.
"""

from __future__ import annotations

import sys

import pytest

from .test_execution_routes import (
    EXECUTIONS_TABLE,
    HAS_MOTO,
    TENANT_ID,
    _make_event,
    _resolve,
    _seed_execution,
)
from .test_execution_routes import (
    app as app_fixture,
)

app = app_fixture  # re-exported so pytest sees the fixture here

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


class _FakeColdStore:
    """In-memory stand-in for AthenaIcebergColdStore.select (equals filters only)."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def select(self, *, columns, equals=None, limit=50, **_):
        self.calls.append(dict(equals or {}))
        out = [r for r in self.rows if all(r.get(k) == v for k, v in (equals or {}).items())]
        return [{c: r.get(c) for c in columns} for r in out][:limit]


def _cold_rows(tenant=TENANT_ID, execution_id="exec-cold"):
    base = {"tenant_id": tenant, "execution_id": execution_id}
    return [
        {
            **base,
            "row_key": "EXEC#",
            "type": "EXECUTION",
            "pipeline_id": "pipe-001",
            "pipeline_name": "test-pipeline",
            "status": "succeeded",
            "start_time": "2023-11-14T22:13:20Z",
            "end_time": "2023-11-14T22:14:20Z",
            "duration_ms": "60000",
            "trigger_type": "manual",
            "expected_step_count": "2",
        },
        {
            **base,
            "row_key": "STEP#b#0",
            "step_name": "b",
            "epoch": "0",
            "type": "STEP_EXECUTION",
            "status": "succeeded",
            "start_time": "2023-11-14T22:13:40Z",
        },
        {
            **base,
            "row_key": "STEP#a#0",
            "step_name": "a",
            "epoch": "0",
            "type": "STEP_EXECUTION",
            "status": "succeeded",
            "start_time": "2023-11-14T22:13:21Z",
        },
    ]


def _wire(monkeypatch, rows, *, pointer=True, pointer_tenant=TENANT_ID):
    from infra.cold_store import ColdExecutionFetcher
    from infra.repositories import ExecutionRepository

    store = _FakeColdStore(rows)
    monkeypatch.setattr(
        sys.modules["infra.cold_store"], "get_cold_fetcher", lambda: ColdExecutionFetcher(store)
    )
    if pointer:
        ExecutionRepository(EXECUTIONS_TABLE).write_cold_pointer(
            pointer_tenant,
            "exec-cold",
            location={
                "tenant_id": pointer_tenant,
                "execution_id": "exec-cold",
                "row_key": "EXEC#",
            },
            expected_step_count=2,
        )
    return store


def _get(app):
    return _resolve(app, _make_event("GET", "/pipelines/executions/exec-cold"))


def test_expired_hot_row_is_returned_from_cold(app, monkeypatch):
    _wire(monkeypatch, _cold_rows())
    result = _get(app)
    assert result["statusCode"] == 200
    data = result["body"]["data"]
    assert data["executionId"] == "exec-cold"
    assert data["pipelineId"] == "pipe-001"
    assert data["status"] == "succeeded"
    assert data["durationSeconds"] == 60
    assert data["triggerSource"] == "manual"
    assert [s["stepName"] for s in data["steps"]] == ["a", "b"]  # ordered by start


def test_cold_response_has_every_key_a_hot_response_has(app, monkeypatch):
    _seed_execution(TENANT_ID, "exec-hot", "pipe-001", "succeeded")
    hot = _resolve(app, _make_event("GET", "/pipelines/executions/exec-hot"))["body"]["data"]
    _wire(monkeypatch, _cold_rows())
    cold = _get(app)["body"]["data"]
    assert set(hot) <= set(cold)


def test_pointer_without_cold_object_is_404(app, monkeypatch):
    _wire(monkeypatch, [])
    assert _get(app)["statusCode"] == 404


def test_no_pointer_is_404(app, monkeypatch):
    _wire(monkeypatch, _cold_rows(), pointer=False)
    assert _get(app)["statusCode"] == 404


def test_other_tenants_archive_is_not_readable(app, monkeypatch):
    _wire(monkeypatch, _cold_rows(tenant="other"), pointer_tenant="other")
    assert _get(app)["statusCode"] == 404


def test_query_is_scoped_to_caller_tenant_and_execution(app, monkeypatch):
    store = _wire(monkeypatch, _cold_rows() + _cold_rows(tenant="other"))
    data = _get(app)["body"]["data"]
    assert len(data["steps"]) == 2  # the other tenant's step rows are not mixed in
    assert store.calls
    assert all(c == {"tenant_id": TENANT_ID, "execution_id": "exec-cold"} for c in store.calls)


def test_partial_archive_is_signalled(app, monkeypatch):
    _wire(monkeypatch, _cold_rows()[:2])  # 1 of 2 expected step rows
    assert _get(app)["body"]["data"]["_complete"] is False


def test_cold_tier_not_configured_is_404(app, monkeypatch):
    def _unconfigured():
        raise ValueError("workgroup is required")

    _wire(monkeypatch, _cold_rows())
    monkeypatch.setattr(sys.modules["infra.cold_store"], "get_cold_fetcher", _unconfigured)
    assert _get(app)["statusCode"] == 404


def test_real_get_cold_fetcher_needs_a_workgroup(monkeypatch):
    from infra.cold_store import get_cold_fetcher

    monkeypatch.delenv("COLD_WORKGROUP", raising=False)
    monkeypatch.setenv("COLD_CATALOG", "s3tablescatalog/example-cold")
    with pytest.raises(ValueError, match="workgroup"):
        get_cold_fetcher()
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    assert get_cold_fetcher() is not None


def test_real_get_cold_fetcher_needs_a_catalog(monkeypatch):
    # The bare default "s3tablescatalog" names no table bucket, so every query
    # would fail with a misleading "database not found". Fail loud instead.
    from infra.cold_store import get_cold_fetcher

    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    monkeypatch.delenv("COLD_CATALOG", raising=False)
    with pytest.raises(ValueError, match="COLD_CATALOG"):
        get_cold_fetcher()
