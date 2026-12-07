"""The health and DLQ-summary routes read only what a connector has.

The real route module over a mock repository and gateway; the declarations are the
shipped templates (TAMS 1.0.0 declares ``sources``, S3 4.0.0 does not). A poll
connector has no queue, so its health comes from its sources' state rows, and every
connector's ``last24hFailed`` is its worker's failure metric rather than a constant.
"""

from __future__ import annotations

import importlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests._support.connector_templates import template

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

TAMS = {
    "connector_id": "87fd5f29-cfd6-4f5d-b295-c5bab86f6d17",
    "tenant_id": "t1",
    "connector_type": "tams",
    "status": "active",
    "deployed_version": "tams#1.0.0",
    "lambda_function_name": "ml-dev-connector-87fd5f29-poll",
    "health_check": {"last_check": "2026-11-03T03:10:22Z", "status": "healthy"},
}
S3 = {
    "connector_id": "abcd1234-0000-0000-0000-000000000000",
    "tenant_id": "t1",
    "connector_type": "s3",
    "status": "active",
    "deployed_version": "s3#4.0.0",
    "sqs_queue_url": "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-abcd1234-ingestion",
    "dlq_tier1_url": "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-abcd1234-dlq",
}


def _ago(seconds: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


class _FakeApp:
    @staticmethod
    def _route(_path):
        return lambda function: function

    get = put = post = delete = patch = _route


@pytest.fixture
def api(monkeypatch):
    for path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
        monkeypatch.syspath_prepend(path)
    from connectors.domain import breaker_state, declaration, naming, sources

    for name, module in {
        "domain": sys.modules["connectors.domain"],
        "domain.breaker_state": breaker_state,
        "domain.declaration": declaration,
        "domain.naming": naming,
        "domain.sources": sources,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    declarations = {
        "tams": declaration.declaration_of(template("tams", "1.0.0")),
        "s3": declaration.declaration_of(template("s3", "1.0.0")),
    }
    repository = MagicMock()
    repository.get_connector.return_value = dict(TAMS)
    repository.get_human_review_count.return_value = 0
    repository.get_breaker_state.return_value = None
    repository.list_sources.return_value = []
    handler = ModuleType("handler")
    handler.app = _FakeApp()
    handler.logger = MagicMock()
    handler.metrics = MagicMock()
    handler.repository = repository
    handler.tracer = SimpleNamespace(capture_method=lambda function: function)
    handler.declaration_for = lambda item: declarations[item["connector_type"]]
    monkeypatch.setitem(sys.modules, "handler", handler)

    monkeypatch.delitem(sys.modules, "connectors.api.routes.manage_health", raising=False)
    module = importlib.import_module("connectors.api.routes.manage_health")
    monkeypatch.setattr(module, "get_current_context", lambda: SimpleNamespace(tenant_id="t1"))
    gateway = MagicMock()
    gateway.get_realtime_error_rate.return_value = 0.0
    gateway.get_failure_count.return_value = 0
    monkeypatch.setattr(module, "_metrics_gateway", gateway)
    sqs = MagicMock()
    sqs.get_queue_attributes.return_value = {"Attributes": {}}
    monkeypatch.setattr(module.boto3, "client", lambda _service: sqs)
    return SimpleNamespace(module=module, repository=repository, gateway=gateway, sqs=sqs)


def _data(response) -> dict:
    return json.loads(response.body)["data"]


def _state(age: float, error: str | None = None) -> dict:
    return {
        "head": "10",
        "observed_at": _ago(age),
        "report_interval": 60,
        "error": {"code": error, "message": "m"} if error else None,
    }


class TestSourcesHealth:
    def test_a_failing_source_degrades_the_connector(self, api) -> None:
        api.repository.list_sources.return_value = [
            ({"source_ref": "a"}, _state(10, "STORE_UNAVAILABLE")),
            ({"source_ref": "b"}, _state(5)),
        ]

        data = _data(api.module.get_connector_health(TAMS["connector_id"]))

        assert data["band"] == "degraded"
        assert [i["type"] for i in data["issues"]] == ["source_observation_failed"]
        api.repository.list_sources.assert_called_once_with("t1", TAMS["connector_id"])

    def test_a_stalled_worker_is_an_error(self, api) -> None:
        api.repository.list_sources.return_value = [({"source_ref": "a"}, _state(600))]

        data = _data(api.module.get_connector_health(TAMS["connector_id"]))

        assert data["band"] == "error"
        assert [i["type"] for i in data["issues"]] == ["observation_stalled"]

    def test_auth_refused_on_every_source_is_an_error(self, api) -> None:
        api.repository.list_sources.return_value = [
            ({"source_ref": "a"}, _state(5, "STORE_AUTH_FAILED")),
        ]

        data = _data(api.module.get_connector_health(TAMS["connector_id"]))

        assert data["band"] == "error"
        assert [i["type"] for i in data["issues"]] == ["store_auth_failed"]

    def test_no_observation_yet_is_unknown_not_healthy(self, api) -> None:
        api.repository.list_sources.return_value = [({"source_ref": "a"}, None)]

        data = _data(api.module.get_connector_health(TAMS["connector_id"]))

        assert data["band"] == "unknown"
        assert data["lastHealthCheck"] == "2026-11-03T03:10:22Z"

    def test_healthy_sources_report_the_newest_observation_as_the_last_check(self, api) -> None:
        newest = _state(5)
        api.repository.list_sources.return_value = [
            ({"source_ref": "a"}, _state(30)),
            ({"source_ref": "b"}, newest),
        ]

        data = _data(api.module.get_connector_health(TAMS["connector_id"]))

        assert data["band"] == "healthy"
        assert data["issues"] == []
        assert data["lastHealthCheck"] == newest["observed_at"]

    def test_a_poll_connector_reads_no_queue(self, api) -> None:
        api.module.get_connector_health(TAMS["connector_id"])
        api.module.get_dlq_summary(TAMS["connector_id"])

        api.sqs.get_queue_attributes.assert_not_called()

    def test_an_s3_connector_is_not_scored_by_sources(self, api) -> None:
        api.repository.get_connector.return_value = dict(S3)

        data = _data(api.module.get_connector_health(S3["connector_id"]))

        assert data["band"] == "healthy"
        api.repository.list_sources.assert_not_called()
        assert api.sqs.get_queue_attributes.call_count == 2


class TestLast24hFailed:
    def test_a_sources_connector_counts_failed_observations_and_reads(self, api) -> None:
        api.gateway.get_failure_count.return_value = 6

        data = _data(api.module.get_dlq_summary(TAMS["connector_id"]))

        assert data["last24hFailed"] == 6
        connector_id, metrics = api.gateway.get_failure_count.call_args.args
        assert connector_id == TAMS["connector_id"]
        assert metrics == (("SourceObservations", "failed"), ("ReadRangeRequests", "failed"))

    def test_an_s3_connector_counts_processing_errors(self, api) -> None:
        api.repository.get_connector.return_value = dict(S3)
        api.gateway.get_failure_count.return_value = 3

        data = _data(api.module.get_dlq_summary(S3["connector_id"]))

        assert data["last24hFailed"] == 3
        _, metrics = api.gateway.get_failure_count.call_args.args
        assert metrics == (("ProcessingErrors", None),)
