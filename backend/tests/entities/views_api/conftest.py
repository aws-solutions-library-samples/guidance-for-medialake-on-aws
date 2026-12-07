"""Fixtures for the Entity Views API route tests.

The views_api Lambda uses the platform's standard code-root layout
(``handler.py`` + ``routes/`` + ``models.py`` with bare imports — in Lambda
the function root IS the code root). The entities test session, however, has
already bound those bare module names to the entities **api** Lambda (see
``tests/entities/conftest.py::_alias_api_modules``).

So this conftest loads the views_api modules inside a *swap window*: pop the
api Lambda's bare modules out of ``sys.modules``, put the views_api code root
first on ``sys.path``, import (which registers the views routes on the views
``app``), keep direct references, then restore the api Lambda's modules
exactly as they were. Both Lambdas stay importable in one pytest process,
each with its own resolver — mirroring the two separate function roots in
production.
"""

import importlib
import os
import sys
from unittest.mock import MagicMock

import pytest

_ENTITIES_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "src", "entities")
)
_VIEWS_API_ROOT = os.path.join(_ENTITIES_ROOT, "views_api")

#: Bare module names both Lambda code roots spell the same way.
_SHARED_BARE_NAMES = ("handler", "models", "routes", "rbac")

#: Route modules kept as direct references for targeted monkeypatching. Being absent
#: here does not unregister a route — ``handler`` imports every route module, so the
#: resolver has them all. It only means tests cannot reach into that module, and
#: ``import routes.x`` will NOT work from a test: the swap window deletes ``routes.*``
#: from ``sys.modules`` on the way out, by design.
_VIEWS_ROUTE_MODULES = (
    "archive_view",
    "create_view",
    "delete_draft",
    "definition_gate",
    "generation",
    "get_view",
    "list_overview",
    "list_views",
    "publish_view",
    "rebuild",
    "resolve_view",
    "rollback_view",
    "semantic_gate",
    "template_diff",
    "update_draft",
    "wizard",
)


def _load_views_api_modules() -> dict:
    """Import the views_api Lambda under swapped bare names; restore after."""
    swapped: dict[str, object] = {}
    for name in list(sys.modules):
        if name in _SHARED_BARE_NAMES or name.startswith("routes."):
            swapped[name] = sys.modules.pop(name)

    sys.path.insert(0, _VIEWS_API_ROOT)
    try:
        modules: dict[str, object] = {"handler": importlib.import_module("handler")}
        modules["models"] = importlib.import_module("models")
        modules["rbac"] = importlib.import_module("rbac")
        for route in _VIEWS_ROUTE_MODULES:
            modules[route] = importlib.import_module(f"routes.{route}")
        return modules
    finally:
        sys.path.remove(_VIEWS_API_ROOT)
        for name in list(sys.modules):
            if name in _SHARED_BARE_NAMES or name.startswith("routes."):
                del sys.modules[name]
        sys.modules.update(swapped)


_VIEWS_MODULES = _load_views_api_modules()


@pytest.fixture(autouse=True)
def _reset_semantic_gate_validator():
    """Drop the RESOLVER's container-scoped schema validator between tests.

    The resolver caches one ``CompiledSchemaValidator`` per container so the schema
    artifact memo actually survives a request (building one per call made the memo
    unreachable and cost 1+N synchronous Schema calls per save). Container state has to
    be reset per test or the first test to resolve an artifact hands its stub — and its
    memo — to every test after it.

    Reaches ``infra.semantic_resolution`` since the resolvers moved there for
    the revalidation worker to share. Resetting the route module instead would now be a
    no-op that silently leaks a stub validator across the whole file — so this fixture
    asserts the attribute exists rather than setting it blind.
    """
    import infra.semantic_resolution as resolution

    assert hasattr(resolution, "_validator"), "the resolver's container cache moved again"
    resolution._validator = None
    yield
    resolution._validator = None


@pytest.fixture
def views_handler():
    """The views_api Lambda handler callable (its own resolver + routes)."""
    return _VIEWS_MODULES["handler"].handler


@pytest.fixture
def views_modules():
    """The views_api module objects, for targeted monkeypatching."""
    return _VIEWS_MODULES


@pytest.fixture
def lambda_context():
    """A mock Lambda context for handler invocations."""
    ctx = MagicMock()
    ctx.function_name = "test-entity-views-api"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000
    return ctx
