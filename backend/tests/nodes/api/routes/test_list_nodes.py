"""Tests for the lazy-init contract on ``nodes.api.routes.list_nodes``.

These tests pin the lazy-init behaviour:

- 4.5: ``_get_gateway()`` returns the same object reference on its
  second call (per-container singleton).
- 4.9: Importing the route module must succeed even when
  ``NodeSearchGateway.__init__`` would raise, because construction
  must happen lazily — not at import time.

Each test reloads the route module so the module-level ``_gateway``
singleton is reset between runs. This mirrors the fresh-container
behaviour of a Lambda cold start.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable

import pytest

from nodes.infra.search_gateway import NodeSearchGateway

_ROUTE_MODULE = "nodes.api.routes.list_nodes"


@pytest.fixture
def reload_list_nodes() -> Callable[[], object]:
    """Return a callable that reloads the route module with a clean state.

    The route module owns a per-container ``_gateway`` singleton. Tests
    that exercise the singleton contract need the slot to start empty,
    so the fixture imports (or reloads) the module on demand and
    returns the fresh module object.
    """

    def _reload() -> object:
        if _ROUTE_MODULE in importlib.sys.modules:
            return importlib.reload(importlib.sys.modules[_ROUTE_MODULE])
        return importlib.import_module(_ROUTE_MODULE)

    return _reload


def test_import_succeeds_when_gateway_init_raises(
    monkeypatch: pytest.MonkeyPatch, reload_list_nodes: Callable[[], object]
) -> None:
    """Importing the route module must not construct the gateway.

    Monkeypatching ``NodeSearchGateway.__init__`` to raise would trip
    any module-level ``NodeSearchGateway()`` call. If the import still
    succeeds, construction is properly deferred to ``_get_gateway()``.
    """

    def _raising_init(self, *args, **kwargs):  # noqa: ANN001 — test stub
        raise RuntimeError("NodeSearchGateway should not be constructed at import time")

    monkeypatch.setattr(NodeSearchGateway, "__init__", _raising_init)

    module = reload_list_nodes()

    # The module exposes the lazy-init contract: a None singleton slot
    # and the factory function that populates it on demand.
    assert module._gateway is None
    assert callable(module._get_gateway)


def test_get_gateway_returns_same_instance_on_second_call(
    monkeypatch: pytest.MonkeyPatch, reload_list_nodes: Callable[[], object]
) -> None:
    """Second and later calls return the cached instance."""

    monkeypatch.setattr(NodeSearchGateway, "__init__", lambda self, *a, **kw: None)

    module = reload_list_nodes()

    first = module._get_gateway()
    second = module._get_gateway()

    assert first is second, "per-container singleton must return the same reference"
    assert isinstance(first, NodeSearchGateway)


def test_get_gateway_only_calls_init_once(
    monkeypatch: pytest.MonkeyPatch, reload_list_nodes: Callable[[], object]
) -> None:
    """``NodeSearchGateway.__init__`` runs once no matter how many calls happen."""

    call_count = {"n": 0}

    def _counting_init(self, *args, **kwargs):  # noqa: ANN001 — test stub
        call_count["n"] += 1

    monkeypatch.setattr(NodeSearchGateway, "__init__", _counting_init)

    module = reload_list_nodes()

    for _ in range(5):
        module._get_gateway()

    assert call_count["n"] == 1


def test_list_nodes_handler_uses_gateway(
    monkeypatch: pytest.MonkeyPatch, reload_list_nodes: Callable[[], object]
) -> None:
    """The handler must go through ``_get_gateway()`` for every invocation.

    We prime the module-level slot with a stub that records the
    ``search_nodes`` call, then route a synthetic API Gateway event
    through the resolver and confirm the stub was used.
    """

    monkeypatch.setattr(NodeSearchGateway, "__init__", lambda self, *a, **kw: None)

    module = reload_list_nodes()

    stub = module._get_gateway()
    # Attach a search_nodes method on the stub so the handler can call it.
    search_calls: list[dict] = []

    def _search_nodes(**kwargs):
        search_calls.append(kwargs)
        return ([], None)

    stub.search_nodes = _search_nodes  # type: ignore[attr-defined]

    event = {
        "httpMethod": "GET",
        "path": "/nodes",
        "resource": "/nodes",
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": "GET",
            "path": "/nodes",
            "resourcePath": "/nodes",
        },
        "stageVariables": None,
    }

    response = module.app.resolve(event, None)

    assert response["statusCode"] == 200
    assert len(search_calls) == 1
