"""Shared test fixtures for asset tests."""

import importlib.util
import os
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest

# Add the assets domain root to sys.path so that absolute intra-package
# imports (e.g. `from api.handler import app`) resolve correctly in tests.
# In Lambda, the code root IS the domain root, so these imports work natively.
_ASSETS_ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "src", "assets")
_ASSETS_ROOT = os.path.normpath(_ASSETS_ROOT)
if _ASSETS_ROOT not in sys.path:
    sys.path.insert(0, _ASSETS_ROOT)

# Also add backend/src/assets/api/ so that `from routes import ...` and
# ``from handler import app`` inside route modules resolve — in Lambda the
# API root IS the handler code root, so bare imports work natively.
_ASSETS_API_ROOT = os.path.join(_ASSETS_ROOT, "api")
if _ASSETS_API_ROOT not in sys.path:
    sys.path.insert(0, _ASSETS_API_ROOT)

# Stub opensearch_client if not installable
if importlib.util.find_spec("opensearch_client") is None:
    oc = ModuleType("opensearch_client")
    oc.get_client = MagicMock()
    sys.modules["opensearch_client"] = oc

# Stub opensearchpy if not installable
if importlib.util.find_spec("opensearchpy") is None:
    ospy = ModuleType("opensearchpy")
    ospy_exc = ModuleType("opensearchpy.exceptions")
    ospy_exc.AuthorizationException = type("AuthorizationException", (Exception,), {})
    ospy_exc.OpenSearchException = type("OpenSearchException", (Exception,), {})
    ospy.exceptions = ospy_exc
    sys.modules["opensearchpy"] = ospy
    sys.modules["opensearchpy.exceptions"] = ospy_exc

# Default env vars needed by route/worker modules when they load.
os.environ.setdefault("ASSETS_TABLE_NAME", "test-assets-table")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "assets")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "assets")

# Pre-load the API handler under BOTH module names so routes register exactly once.
# api/handler.py builds an APIGatewayRestResolver `app`, then `from routes import ...`;
# each route module does `from handler import app`. Without this alias, the bare name
# `handler` (via _ASSETS_API_ROOT) and the dotted name `api.handler` (via _ASSETS_ROOT)
# load api/handler.py as two distinct module objects with two separate `app` instances —
# routes register on one while tests invoke the other, so every request 404s. Importing
# here (at conftest load, before test collection) and aliasing makes both names resolve to
# a single module/app. Repository tests still work: they reset the lazy `_dynamodb`
# resource inside their moto fixtures.
import handler as _assets_api_handler  # noqa: E402

sys.modules.setdefault("api.handler", _assets_api_handler)

# handler.py registers routes by importing them as bare `routes.*` (api/ is on the path,
# Lambda-style). Tests, however, patch them as `api.routes.*` (e.g.
# `@patch("api.routes.create_asset._repository")`). Those are distinct module objects, so
# the patch would miss the module that actually executes and the route would hit real AWS.
# Alias every imported route module under its `api.routes.*` name so both refer to one object.
import routes as _assets_routes  # noqa: E402

sys.modules.setdefault("api.routes", _assets_routes)
for _mod_name in list(sys.modules):
    if _mod_name.startswith("routes."):
        sys.modules.setdefault("api." + _mod_name, sys.modules[_mod_name])


def pytest_collection_modifyitems(config, items):
    """Alias ``handler`` and ``api.handler`` for tests that need them.

    Route modules do ``from handler import app``. Tests do ``import api.handler``.
    Without aliasing, these load twice and register routes on two different
    ``APIGatewayRestResolver`` instances.

    We trigger this alias only for tests that import ``api.handler`` or any
    ``api.routes.*`` / ``workers.*`` path — inspected at collection time via
    the test module's source. This avoids eagerly loading the module for
    tests that use ``moto`` patching in their fixtures (which must be able
    to re-import the repository inside a ``with mock_aws():`` block).
    """
    needs_handler = False
    for item in items:
        module = getattr(item, "module", None)
        if module is None:
            continue
        src = getattr(module, "__file__", "") or ""
        try:
            with open(src, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            continue
        if "import api.handler" in text or "from api.handler" in text:
            needs_handler = True
            break

    if not needs_handler:
        return
    # Trigger the alias once collection has identified at least one test
    # that needs the handler — but only if the repository module hasn't
    # been imported yet (otherwise we'd shadow moto patches).
    if "infra.repositories" in sys.modules:
        return
    try:
        import handler as _top_handler  # noqa: F401 — bare import

        sys.modules.setdefault("api.handler", _top_handler)
    except Exception:  # pragma: no cover — best-effort alias
        pass


@pytest.fixture(autouse=True)
def _reset_repository_dynamodb_resource():
    """Reset the lazy module-level DynamoDB resource before each test.

    The ``infra.repositories`` module caches ``_dynamodb`` lazily on first
    use. Without this reset, a test that uses the real boto3 client (or
    a test that ran earlier and cached a client) will leak into later
    tests that expect moto-patched behavior. Purging is cheap — it just
    forces a re-creation on the next call to ``_get_dynamodb()``.
    """
    yield
    try:
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
    except ImportError:
        pass


@pytest.fixture
def lambda_context():
    """Create a mock Lambda context for handler invocations."""
    ctx = MagicMock()
    ctx.function_name = "test-function"
    ctx.memory_limit_in_mb = 128
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000
    return ctx


@pytest.fixture(autouse=True)
def _lifecycle_fence_reads_nothing(request, monkeypatch):
    """Route tests mock each route's repository; the API-level lifecycle fence would
    otherwise make a real DynamoDB read first. By default the fence sees no core and
    lets the route run (the route answers its own 404). Tests that exercise the fence
    use the ``lifecycle_fence`` marker and wire their own reader."""
    if request.node.get_closest_marker("lifecycle_fence"):
        yield
        return
    try:
        import api.handler as handler_module
    except Exception:  # noqa: BLE001 — suites that never import the API handler
        yield
        return
    monkeypatch.setattr(handler_module, "fence_core_reader", lambda _t, _a: None)
    yield


@pytest.fixture(autouse=True)
def _synthetic_storage_roots(request, monkeypatch):
    """Every storage root a test names exists (``location_helpers.synthetic_root``).

    Route tests mock the asset repository, not the roots table, so root lookups read the
    synthetic roots and Location resolution runs for real. The connector intake gate is
    let through; tests of the gate (``root_gate`` marker) supply their own roots.

    Domain, infra and worker tests call services without a route, so a Location they
    built is resolved on first use. API route tests do not get that fallback: a route
    that forgot to resolve a Location fails its tests.
    """
    from infra.storage_root_repository import StorageRootRepository

    from tests.assets.location_helpers import resolve_synthetic, synthetic_root

    if not request.node.get_closest_marker("real_storage_roots"):
        monkeypatch.setattr(
            StorageRootRepository,
            "get",
            lambda _self, tenant_id, root_id: synthetic_root(tenant_id, root_id),
        )
    if "/assets/api/" not in str(request.node.path).replace("\\", "/"):
        from domain.register_request import StorageLocationIn
        from domain.representation_request import StorageRefIn

        # StorageLocationIn (POST /assets) also takes the source form, so it is not a
        # StorageRefIn; its object form resolves the same way.
        for model in (StorageRefIn, StorageLocationIn):
            original = model.resolved

            def _resolved(self, _original=original):
                if getattr(self, "_resolved", None) is None and not getattr(
                    self, "is_source", False
                ):
                    resolve_synthetic(self)
                return _original.fget(self)

            monkeypatch.setattr(model, "resolved", property(_resolved))
    if request.node.get_closest_marker("root_gate"):
        yield
        return
    try:
        import routes.create_asset as create_asset
    except Exception:  # noqa: BLE001 - suites that never import the route
        yield
        return
    monkeypatch.setattr(create_asset, "intake_refusal", lambda *_a, **_k: None)
    yield


#: Modules that publish a lifecycle command's events with ``publish_committed``.
_COMMITTED_PUBLISHERS = (
    "routes.update_location",
    "workers.handle_connector_deleted.handler",
)


@pytest.fixture(autouse=True)
def _committed_events_reach_publish_event(monkeypatch):
    """Route a command's recorded events through the module's ``publish_event``.

    ``publish_committed`` publishes the outbox copies, which a unit test cannot see as
    event objects. For modules that also publish other events with ``publish_event``,
    their tests patch that one name and read every event from it; this keeps that
    true. Tests of the outbox itself use ``outbox_helpers.capture_committed`` or the
    real ``publish_committed``.
    """
    import importlib

    for name in _COMMITTED_PUBLISHERS:
        try:
            module = importlib.import_module(name)
        except Exception:  # noqa: BLE001 - a suite that never loads it
            continue

        def _forward(result, _module=module):
            for event in getattr(result, "events", None) or []:
                _module.publish_event(event)
            return 0

        monkeypatch.setattr(module, "publish_committed", _forward)
    yield
