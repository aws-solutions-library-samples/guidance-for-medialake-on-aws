"""``GET /connectors/{id}/stats``: the worker's own summary, passed through."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared_utilities.exceptions import NotFoundError
from tests._support.connector_templates import template

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

CONNECTOR = {
    "connector_id": "c1",
    "tenant_id": "t1",
    "connector_type": "box",
    "status": "active",
    "deployed_version": "box#1.0.0",
    "lambda_function_name": "ml-dev-connector-c1-poll",
}


@pytest.fixture
def api(monkeypatch):
    for path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
        monkeypatch.syspath_prepend(path)
    from connectors.domain import declaration
    from connectors.infra import worker_dispatch

    for name, module in {
        "domain": sys.modules["connectors.domain"],
        "domain.declaration": declaration,
        "infra": sys.modules["connectors.infra"],
        "infra.worker_dispatch": worker_dispatch,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    declarations = {
        "box": declaration.declaration_of(template("box", "1.0.0")),
        "s3": declaration.declaration_of(template("s3", "1.0.0")),
        "tams": declaration.declaration_of(template("tams", "1.0.0")),
    }
    repository = MagicMock()
    repository.get_connector.return_value = dict(CONNECTOR)
    handler = ModuleType("handler")
    handler.app = SimpleNamespace(get=lambda _path: lambda function: function)
    handler.metrics = MagicMock()
    handler.repository = repository
    handler.tracer = SimpleNamespace(capture_method=lambda function: function)
    handler.declaration_for = lambda item: declarations[item["connector_type"]]
    monkeypatch.setitem(sys.modules, "handler", handler)
    monkeypatch.delitem(sys.modules, "connectors.api.routes.manage_stats", raising=False)
    module = importlib.import_module("connectors.api.routes.manage_stats")
    monkeypatch.setattr(
        module, "get_current_context", lambda: SimpleNamespace(tenant_id="t1", user_id="u1")
    )
    invoke = MagicMock(return_value={"files": {"tracked": 3}})
    monkeypatch.setattr(module, "invoke_worker", invoke)
    monkeypatch.setattr(module, "_stats_client", lambda: "short-client")
    return SimpleNamespace(module=module, repository=repository, invoke=invoke)


def test_the_workers_answer_is_passed_through(api) -> None:
    response = api.module.get_connector_stats("c1")
    assert response.status_code == 200
    assert json.loads(response.body)["data"] == {"files": {"tracked": 3}}
    api.invoke.assert_called_once()
    assert api.invoke.call_args.args[1] == "stats"
    assert api.invoke.call_args.kwargs == {"lambda_client": "short-client"}


@pytest.mark.parametrize("connector_type", ["s3", "tams"])
def test_a_type_that_does_not_declare_stats_is_refused(api, connector_type) -> None:
    api.repository.get_connector.return_value = {
        **CONNECTOR,
        "connector_type": connector_type,
        "deployed_version": f"{connector_type}#1.0.0",
    }
    response = api.module.get_connector_stats("c1")
    assert response.status_code == 409
    assert json.loads(response.body)["error"]["code"] == "CAPABILITY_NOT_DECLARED"
    api.invoke.assert_not_called()


def test_a_missing_or_deleted_connector_is_a_404(api) -> None:
    api.repository.get_connector.return_value = None
    with pytest.raises(NotFoundError):
        api.module.get_connector_stats("c1")
    api.repository.get_connector.return_value = {**CONNECTOR, "status": "deleted"}
    with pytest.raises(NotFoundError):
        api.module.get_connector_stats("c1")


@pytest.mark.parametrize(
    ("raised", "status", "code"),
    [
        (504, 504, "WORKER_TIMEOUT"),
        (502, 502, "WORKER_FAILED"),
        (500, 502, "INTERNAL_ERROR"),
        (409, 409, "CONNECTOR_NOT_PROVISIONED"),
    ],
)
def test_a_worker_that_fails_is_a_clear_error(api, raised, status, code) -> None:
    api.invoke.side_effect = api.module.WorkerCallFailed(raised, code, "no")
    response = api.module.get_connector_stats("c1")
    assert response.status_code == status
    assert json.loads(response.body)["error"]["code"] == code


def test_an_answer_that_is_not_an_object_is_a_502(api) -> None:
    api.invoke.return_value = ["x"]
    assert api.module.get_connector_stats("c1").status_code == 502
