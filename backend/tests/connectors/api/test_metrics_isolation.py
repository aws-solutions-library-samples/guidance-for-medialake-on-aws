"""Metrics-read tenant isolation — MANDATORY cross-tenant negative-test gate.

CloudWatch is account-wide, so isolation is enforced in-handler: the handler resolves the
caller's tenant from ``get_current_context()`` and maps it to that tenant's connectors via the
authoritative connectors table BEFORE any CloudWatch query. A tenant must never read another
tenant's connector metrics. This test is a release gate.

The route module is imported once with the connectors Lambda layout shimmed (mirrors
test_manage_toggle); each test patches only the module bindings it needs.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# sys.path bootstrap — activate the connectors Lambda layout
# ---------------------------------------------------------------------------

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

for _p in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---------------------------------------------------------------------------
# sys.modules shims required before importing the route module
# ---------------------------------------------------------------------------


class _FakeNotFoundError(Exception):
    status_code = 404

    def __init__(self, msg: str = "not found") -> None:
        super().__init__(msg)
        self.message = msg


_su_stub = MagicMock()
_su_stub.get_current_context = MagicMock()
_su_stub.json_response = lambda data: data
_su_exc_stub = MagicMock()
_su_exc_stub.NotFoundError = _FakeNotFoundError
_su_stub.exceptions = _su_exc_stub

sys.modules.setdefault("shared_utilities", _su_stub)
sys.modules.setdefault("shared_utilities.exceptions", _su_exc_stub)
sys.modules.setdefault("shared_utilities.models", MagicMock())

import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.keys as _c_keys  # noqa: E402

sys.modules.setdefault("models", _c_models)
sys.modules.setdefault("domain", _c_domain)
sys.modules.setdefault("domain.keys", _c_keys)
_c_domain.keys = _c_keys

# handler shim — manage_metrics does ``from handler import app, metrics, repository, tracer``.
_mock_handler = MagicMock()
_mock_handler.app = MagicMock()
_mock_handler.app.get = lambda path: lambda fn: fn  # no-op decorator
_mock_handler.app.current_event = MagicMock()
_mock_handler.app.current_event.get_query_string_value = lambda name, default=None: default
_mock_handler.tracer = MagicMock()
_mock_handler.tracer.capture_method = lambda f: f
_mock_handler.metrics = MagicMock()
_mock_handler.repository = MagicMock()
sys.modules["handler"] = _mock_handler

import connectors.api.routes.manage_metrics as manage_metrics  # noqa: E402

# ---------------------------------------------------------------------------
# Test data
# ---------------------------------------------------------------------------

TENANT_A = "tenant-A"
TENANT_B = "tenant-B"
CONNECTOR_A = "conn-owned-by-A"


def _ctx(tenant_id: str) -> SimpleNamespace:
    return SimpleNamespace(tenant_id=tenant_id, user_id="user-x", correlation_id="req-x")


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    manage_metrics.repository = MagicMock()
    monkeypatch.setattr(manage_metrics, "_gateway", MagicMock())
    yield


class TestCrossTenantDenied:
    def test_cross_tenant_single_connector_read_is_denied(self):
        """Tenant B requesting tenant A's connector metrics is denied; CloudWatch never runs."""
        manage_metrics.get_current_context = lambda: _ctx(TENANT_B)
        # The connectors table is keyed by (tenant, connector) — a cross-tenant lookup misses.
        manage_metrics.repository.get_connector.return_value = None

        # Assert on the NotFoundError the module actually captured (real one when the suite
        # shares shared_utilities; the fake when this file runs standalone).
        with pytest.raises(manage_metrics.NotFoundError):
            manage_metrics.get_connector_metrics(CONNECTOR_A)

        # Ownership was checked with the CALLER's tenant, and the gateway was never queried.
        manage_metrics.repository.get_connector.assert_called_once_with(CONNECTOR_A, TENANT_B)
        manage_metrics._gateway.get_connector_metrics.assert_not_called()

    def test_owned_single_connector_read_reaches_gateway(self):
        manage_metrics.get_current_context = lambda: _ctx(TENANT_A)
        item = {"connector_id": CONNECTOR_A, "tenant_id": TENANT_A, "status": "active"}
        manage_metrics.repository.get_connector.return_value = item
        manage_metrics._gateway.get_connector_metrics.return_value = {
            "connectorId": CONNECTOR_A,
            "window": "24h",
            "period": 300,
            "startTime": "t0",
            "endTime": "t1",
            "series": [],
        }

        with patch.object(
            manage_metrics,
            "ConnectorMetricsResponse",
            lambda **kw: SimpleNamespace(model_dump=lambda mode=None: kw),
        ):
            manage_metrics.get_connector_metrics(CONNECTOR_A)

        # The OWNED connector item (not a client-supplied id) is what reaches CloudWatch.
        passed_item = manage_metrics._gateway.get_connector_metrics.call_args.args[0]
        assert passed_item is item

    def test_aggregate_read_is_scoped_to_the_callers_tenant(self):
        manage_metrics.get_current_context = lambda: _ctx(TENANT_B)
        tenant_b_connectors = [
            {"connector_id": "conn-b1", "tenant_id": TENANT_B, "status": "active"},
        ]
        manage_metrics.repository.list_connectors.return_value = (tenant_b_connectors, None)
        manage_metrics._gateway.get_aggregate_metrics.return_value = {
            "window": "24h",
            "period": 300,
            "startTime": "t0",
            "endTime": "t1",
            "series": [],
            "connectors": [],
        }

        with patch.object(
            manage_metrics,
            "AggregateMetricsResponse",
            lambda **kw: SimpleNamespace(model_dump=lambda mode=None: kw),
        ):
            manage_metrics.get_aggregate_metrics()

        # The connectors table was queried for the CALLER's tenant only...
        _, kwargs = manage_metrics.repository.list_connectors.call_args
        assert kwargs.get("tenant_id") == TENANT_B
        # ...and only those tenant-owned connectors were passed to CloudWatch.
        passed = manage_metrics._gateway.get_aggregate_metrics.call_args.args[0]
        assert passed == tenant_b_connectors
