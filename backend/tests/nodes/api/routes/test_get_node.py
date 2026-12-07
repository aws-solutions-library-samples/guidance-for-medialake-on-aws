"""Tests for the lazy-init contract on ``nodes.api.routes.get_node``.

These tests pin the lazy-init behaviour:

- 4.6: ``_get_repo()`` returns the same object reference on its second
  call (per-container singleton).
- 4.9: Importing the route module must succeed even when
  ``NodeRepository.__init__`` would raise, because construction must
  happen lazily — not at import time.

Each test reloads the route module so the module-level ``_repo``
singleton is reset between runs. This mirrors the fresh-container
behaviour of a Lambda cold start.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable

import pytest

from nodes.infra.repositories import NodeRepository

_ROUTE_MODULE = "nodes.api.routes.get_node"


@pytest.fixture
def reload_get_node() -> Callable[[], object]:
    """Return a callable that reloads the route module with a clean state.

    The route module owns a per-container ``_repo`` singleton. Tests
    that exercise the singleton contract need the slot to start empty,
    so the fixture imports (or reloads) the module on demand and
    returns the fresh module object.
    """

    def _reload() -> object:
        if _ROUTE_MODULE in importlib.sys.modules:
            return importlib.reload(importlib.sys.modules[_ROUTE_MODULE])
        return importlib.import_module(_ROUTE_MODULE)

    return _reload


def test_import_succeeds_when_repo_init_raises(
    monkeypatch: pytest.MonkeyPatch, reload_get_node: Callable[[], object]
) -> None:
    """Importing the route module must not construct the repo.

    Monkeypatching ``NodeRepository.__init__`` to raise would trip any
    module-level ``NodeRepository()`` call. If the import still
    succeeds, construction is properly deferred to ``_get_repo()``.
    """

    def _raising_init(self, *args, **kwargs):  # noqa: ANN001 — test stub
        raise RuntimeError("NodeRepository should not be constructed at import time")

    monkeypatch.setattr(NodeRepository, "__init__", _raising_init)

    module = reload_get_node()

    # The module exposes the lazy-init contract: a None singleton slot
    # and the factory function that populates it on demand.
    assert module._repo is None
    assert callable(module._get_repo)


def test_get_repo_returns_same_instance_on_second_call(
    monkeypatch: pytest.MonkeyPatch, reload_get_node: Callable[[], object]
) -> None:
    """Second and later calls return the cached instance."""

    monkeypatch.setattr(NodeRepository, "__init__", lambda self, *a, **kw: None)

    module = reload_get_node()

    first = module._get_repo()
    second = module._get_repo()

    assert first is second, "per-container singleton must return the same reference"
    assert isinstance(first, NodeRepository)


def test_get_repo_only_calls_init_once(
    monkeypatch: pytest.MonkeyPatch, reload_get_node: Callable[[], object]
) -> None:
    """``NodeRepository.__init__`` runs once no matter how many calls happen."""

    call_count = {"n": 0}

    def _counting_init(self, *args, **kwargs):  # noqa: ANN001 — test stub
        call_count["n"] += 1

    monkeypatch.setattr(NodeRepository, "__init__", _counting_init)

    module = reload_get_node()

    for _ in range(5):
        module._get_repo()

    assert call_count["n"] == 1


def test_get_node_handler_uses_repo(
    monkeypatch: pytest.MonkeyPatch, reload_get_node: Callable[[], object]
) -> None:
    """The handler must go through ``_get_repo()`` for every invocation.

    We prime the module-level slot with a stub that records which node
    was fetched, then route a synthetic API Gateway event through the
    resolver and confirm the stub was used.
    """

    monkeypatch.setattr(NodeRepository, "__init__", lambda self, *a, **kw: None)

    module = reload_get_node()

    stub = module._get_repo()
    get_node_calls: list[str] = []

    def _get_node(node_id: str):
        get_node_calls.append(node_id)
        return None  # triggers the 404 branch without needing a full domain model

    stub.get_node = _get_node  # type: ignore[attr-defined]

    event = {
        "httpMethod": "GET",
        "path": "/nodes/some-node",
        "resource": "/nodes/{node_id}",
        "pathParameters": {"node_id": "some-node"},
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": "GET",
            "path": "/nodes/some-node",
            "resourcePath": "/nodes/{node_id}",
        },
        "stageVariables": None,
    }

    response = module.app.resolve(event, None)

    # The stub returned None, so the handler short-circuits to 404.
    # The important assertion is that the stub was called — proving
    # the handler went through the lazy getter.
    assert response["statusCode"] == 404
    assert get_node_calls == ["some-node"]
