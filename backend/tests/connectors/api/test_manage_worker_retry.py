"""``POST /connectors/{id}/asset-updates/retry``: the worker's retry, passed through."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared_utilities.exceptions import NotFoundError

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

CONNECTOR = {
    "connector_id": "c1",
    "tenant_id": "t1",
    "connector_type": "box",
    "status": "active",
    "lambda_function_name": "ml-dev-connector-c1-poll",
}


@pytest.fixture
def api(monkeypatch):
    for path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
        monkeypatch.syspath_prepend(path)
    from connectors.infra import worker_dispatch

    for name, module in {
        "domain": sys.modules["connectors.domain"],
        "infra": sys.modules["connectors.infra"],
        "infra.worker_dispatch": worker_dispatch,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    repository = MagicMock()
    repository.get_connector.return_value = dict(CONNECTOR)
    handler = ModuleType("handler")
    handler.app = SimpleNamespace(post=lambda _path: lambda function: function)
    handler.logger = MagicMock()
    handler.metrics = MagicMock()
    handler.repository = repository
    handler.tracer = SimpleNamespace(capture_method=lambda function: function)
    monkeypatch.setitem(sys.modules, "handler", handler)
    monkeypatch.delitem(sys.modules, "connectors.api.routes.manage_worker_retry", raising=False)
    module = importlib.import_module("connectors.api.routes.manage_worker_retry")
    monkeypatch.setattr(
        module, "get_current_context", lambda: SimpleNamespace(tenant_id="t1", user_id="u1")
    )
    invoke = MagicMock(return_value={"requeued": 3, "more": True})
    monkeypatch.setattr(module, "invoke_worker", invoke)
    return SimpleNamespace(module=module, repository=repository, invoke=invoke)


def test_the_workers_answer_is_passed_through(api) -> None:
    response = api.module.retry_asset_updates("c1")
    assert response.status_code == 200
    assert json.loads(response.body)["data"] == {"requeued": 3, "more": True}
    api.invoke.assert_called_once()
    assert api.invoke.call_args.args[1] == "asset_update_retry"


def test_a_missing_or_deleted_connector_is_a_404(api) -> None:
    api.repository.get_connector.return_value = None
    with pytest.raises(NotFoundError):
        api.module.retry_asset_updates("c1")
    api.repository.get_connector.return_value = {**CONNECTOR, "status": "deleted"}
    with pytest.raises(NotFoundError):
        api.module.retry_asset_updates("c1")
    api.invoke.assert_not_called()


def test_a_connector_still_provisioning_is_refused(api) -> None:
    api.repository.get_connector.return_value = {**CONNECTOR, "status": "provisioning"}
    response = api.module.retry_asset_updates("c1")
    assert response.status_code == 409
    assert json.loads(response.body)["error"]["code"] == "CONNECTOR_PROVISIONING"
    api.invoke.assert_not_called()


def test_a_worker_refusal_keeps_its_status_and_code(api) -> None:
    api.invoke.side_effect = api.module.WorkerCallFailed(400, "UNKNOWN_ACTION", "no")
    response = api.module.retry_asset_updates("c1")
    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == "UNKNOWN_ACTION"


def test_an_answer_that_is_not_an_object_is_a_502(api) -> None:
    api.invoke.return_value = ["x"]
    assert api.module.retry_asset_updates("c1").status_code == 502
