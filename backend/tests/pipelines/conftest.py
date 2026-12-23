"""Shared test fixtures for pipelines tests."""

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

# Naming inputs are REQUIRED by the runtime (no fallback — see
# shared_utilities.config_utils.get_env(required=True) call sites). Several
# worker/route modules read them at import time, so tests must provide them
# before importing handlers. The values mirror the pre-strict defaults the
# test expectations were written against.
os.environ.setdefault("RESOURCE_PREFIX", "ml")
os.environ.setdefault("ENVIRONMENT", "dev")

# Add pipelines domain root to sys.path so `domain.*`, `infra.*`, and `stubs.*`
# imports resolve — mirrors the Lambda runtime where these live in /opt/python/
_pipelines_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "pipelines")
if _pipelines_src not in sys.path:
    sys.path.insert(0, _pipelines_src)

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
    ospy_exc.ConnectionError = type("ConnectionError", (ospy_exc.OpenSearchException,), {})
    ospy.exceptions = ospy_exc
    sys.modules["opensearchpy"] = ospy
    sys.modules["opensearchpy.exceptions"] = ospy_exc


# ---------------------------------------------------------------------------
# Catalog resolution stub (Catalog-Driven Deploy)
# ---------------------------------------------------------------------------
#
# Pipeline save/validate routes resolve node truth through
# ``routes._catalog.resolve_catalog_definitions`` (fail closed when the live
# Nodes catalog is unreachable). Unit tests have no catalog to call, so by
# default every route test gets a permissive resolver: all node types are
# "known" and no handle metadata is returned (connection validation no-ops).
# Tests that exercise the fail-closed path or PIPE_014 behaviour override
# this fixture explicitly.

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _stub_catalog_resolution(request, monkeypatch):
    """Stub design-time catalog resolution for route tests.

    Opt out with ``@pytest.mark.real_catalog`` to exercise the real
    resolver (e.g. fail-closed tests).
    """
    if request.node.get_closest_marker("real_catalog"):
        yield
        return

    def _permissive(node_types, node_versions=None):
        return {}, set(node_types)

    def _no_ranges(
        nodes, **_kwargs
    ):  # R8: range resolution has its own tests (test_node_range_resolution)
        return {}

    # Patch every loadable instance of the _catalog module — route modules
    # may bind it as ``routes._catalog`` (Lambda layout) or
    # ``pipelines.api.routes._catalog`` (test layout). Proactively import
    # both so the patch lands before any route fixture imports them, and
    # also sweep sys.modules for already-imported copies.
    import importlib

    seen: set[int] = set()
    for mod_path in ("pipelines.api.routes._catalog", "routes._catalog"):
        try:
            mod = importlib.import_module(mod_path)
        except ImportError:
            continue
        if id(mod) not in seen:
            monkeypatch.setattr(mod, "resolve_catalog_definitions", _permissive, raising=False)
            monkeypatch.setattr(mod, "resolve_node_version_ranges", _no_ranges, raising=False)
            seen.add(id(mod))
    for mod_name, mod in list(sys.modules.items()):
        if (
            mod is not None
            and (mod_name == "_catalog" or mod_name.endswith("._catalog"))
            and id(mod) not in seen
        ):
            monkeypatch.setattr(mod, "resolve_catalog_definitions", _permissive, raising=False)
            monkeypatch.setattr(mod, "resolve_node_version_ranges", _no_ranges, raising=False)
            seen.add(id(mod))
    yield


# ---------------------------------------------------------------------------
# Run root stub (trigger worker)
# ---------------------------------------------------------------------------
#
# The trigger worker writes each run's root onto its executions row before the start,
# and refuses a child whose parent row has none (the per-run spend cap). Most trigger
# tests have no executions table, so by default the write is a no-op and a child's root
# is its parent. ``test_node_context_start_paths.py`` drives the real write and read and
# opts out with ``@pytest.mark.real_run_root``.


@pytest.fixture(autouse=True)
def _stub_run_root(request, monkeypatch):
    if request.node.get_closest_marker("real_run_root"):
        yield
        return
    import importlib

    # Both module names the tests import the worker by (package and Lambda layout).
    for mod_path in ("pipelines.workers.trigger.handler", "workers.trigger.handler"):
        try:
            trigger = importlib.import_module(mod_path)
        except ImportError:
            continue
        monkeypatch.setattr(trigger, "_record_run_root", lambda *_args: None)
        monkeypatch.setattr(trigger, "_root_execution_id", lambda _tenant, parent: parent)
    yield


# ---------------------------------------------------------------------------
# Prompt-binding validation stub
# ---------------------------------------------------------------------------
#
# Save/validate routes ask the Prompt Service whether each node's ``variables`` map
# fits the prompt it binds (``routes._prompt_bindings.validate_bindings`` →
# ``infra.prompts_gateway``), failing closed when the service is unreachable.
# Unit tests have no Prompt Service, so by default every binding is accepted.
# Tests that exercise PIPE_018/019/020 or the fail-closed path opt out with
# ``@pytest.mark.real_prompts`` and drive the gateway themselves.


@pytest.fixture(autouse=True)
def _stub_prompt_bindings(request, monkeypatch):
    if request.node.get_closest_marker("real_prompts"):
        yield
        return

    def _accept(tenant_id, binding, *, actor=None, context=None):
        from domain.prompt_bindings import BindingVerdict

        return BindingVerdict(found=True, declared_variables=binding.variable_names)

    class _Gateway:
        validate_binding = staticmethod(_accept)

        @staticmethod
        def remove_bindings(*_args):
            return 0

    import importlib

    for mod_path in ("pipelines.api.routes._prompt_bindings", "routes._prompt_bindings"):
        try:
            mod = importlib.import_module(mod_path)
        except ImportError:
            continue
        monkeypatch.setattr(mod, "get_prompts_gateway", lambda: _Gateway(), raising=False)
    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and (
            mod_name == "_prompt_bindings" or mod_name.endswith("._prompt_bindings")
        ):
            monkeypatch.setattr(mod, "get_prompts_gateway", lambda: _Gateway(), raising=False)
    yield


# ---------------------------------------------------------------------------
# Pipeline authorization stub (Govern Who Does What)
# ---------------------------------------------------------------------------
#
# Every pipeline surface now asks one ``authorize(action, pipeline)`` decision
# point, which loads the caller's grants live from the permissions
# table. Unit tests have no permissions table, so by default every route test
# gets a permissive grant set (``*`` actions on ``*`` pipelines) and a
# tenant-matching pipeline fetch for the execution-scoped helper. Tests that
# exercise the deny paths (tests/pipelines/test_pipeline_authorization.py)
# patch ``infra.authorization.load_pipeline_grants`` explicitly, which
# overrides this default within their scope.


@pytest.fixture(autouse=True)
def _stub_pipeline_grants(request, monkeypatch):
    """Permissive default authorization so non-authz route tests stay focused.

    Every pipeline surface now asks one ``authorize(action, pipeline)``
    decision point that loads the caller's grants live
    from the permissions table. Unit tests have no permissions table (and
    often no request context), so by default the decision functions are
    replaced with permissive stand-ins wherever routes bound them.

    Opt out with ``@pytest.mark.real_authz`` (the authorization
    suite) to exercise the real decision point.
    """
    if request.node.get_closest_marker("real_authz"):
        yield
        return

    import importlib
    from types import SimpleNamespace

    try:
        authz = importlib.import_module("infra.authorization")
    except ImportError:
        yield
        return

    def _is_real(fn, name):
        return (
            callable(fn)
            and getattr(fn, "__name__", "") == name
            and (getattr(fn, "__module__", "") or "").endswith("authorization")
        )

    def _allow(action, pipeline):  # noqa: ARG001
        return True

    def _noop(action, pipeline):  # noqa: ARG001
        return None

    def _noop_pid(action, tenant_id, pipeline_id):  # noqa: ARG001
        return SimpleNamespace(pipeline_id=pipeline_id, tenant_id=tenant_id, tags=[])

    # Replace the functions on every module that bound them by value at
    # import time (route modules do ``from infra.authorization import ...``),
    # plus the authorization module(s) themselves.
    del authz  # only needed to confirm the module is importable
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        if _is_real(getattr(mod, "authorize", None), "authorize"):
            monkeypatch.setattr(mod, "authorize", _noop)
        if _is_real(getattr(mod, "is_authorized", None), "is_authorized"):
            monkeypatch.setattr(mod, "is_authorized", _allow)
        if _is_real(getattr(mod, "authorize_pipeline_id", None), "authorize_pipeline_id"):
            monkeypatch.setattr(mod, "authorize_pipeline_id", _noop_pid)
    yield


# ---------------------------------------------------------------------------
# No real AWS from a unit test
# ---------------------------------------------------------------------------
#
# Several worker and provisioner tests exercise best-effort AWS calls
# (TriggerRejected put_events, the Step Functions history read, the SFN log
# group create) through an unmocked boto3 client and rely on the call failing
# with a ClientError that the code swallows. With network access that is the
# fast 403 AWS returns for the fake credentials; with a degraded network
# botocore retries the TCP connect for minutes per call, and the domain run
# hit its 900s ceiling with no failure reported. Answering the request here
# with the same 403 gives every run that outcome without the network. moto and
# botocore Stubber answer before the HTTP send, so they are unaffected.

_DENIED_XML = (
    b"<ErrorResponse><Error><Code>UnrecognizedClientException</Code>"
    b"<Message>unit tests do not call real AWS</Message></Error></ErrorResponse>"
)


class _DeniedBody:
    def stream(self, **_kwargs):
        yield _DENIED_XML


@pytest.fixture(autouse=True)
def _no_real_aws_http(monkeypatch):
    import botocore.httpsession
    from botocore.awsrequest import AWSResponse

    def _deny(self, request):  # noqa: ARG001
        # The XML body serves query/rest-xml parsers; JSON parsers take the
        # code from x-amzn-ErrorType. 403 is not retried.
        headers = {"x-amzn-ErrorType": "UnrecognizedClientException", "Content-Type": "text/xml"}
        return AWSResponse(request.url, 403, headers, _DeniedBody())

    monkeypatch.setattr(botocore.httpsession.URLLib3Session, "send", _deny)
    yield


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_catalog: do not stub routes._catalog.resolve_catalog_definitions",
    )
    config.addinivalue_line(
        "markers",
        "real_prompts: do not stub routes._prompt_bindings.get_prompts_gateway",
    )
    config.addinivalue_line(
        "markers",
        "real_authz: do not stub infra.authorization grant loading (authorization tests)",
    )


#: The deploy worker's S3 scope environment (PipelinesServiceStack sets it). The
#: template matches the bucket names these tests use, which carry the segment but not a
#: deployment's account; test_pipeline_role_platform_buckets.py checks a real-shaped one.
TEST_PLATFORM_BUCKET_TEMPLATE = "arn:aws:s3:::*{name}*"
TEST_DERIVED_BUCKET = "mlake-dev-derived"


@pytest.fixture(autouse=True)
def _pipeline_role_s3_scope(monkeypatch):
    """Give every provisioner the inputs it needs to scope a pipeline role's S3 access.

    Without them the role policy is refused (fail closed). A test about that refusal
    clears these variables itself.
    """
    monkeypatch.setenv("PLATFORM_BUCKET_ARN_TEMPLATE", TEST_PLATFORM_BUCKET_TEMPLATE)
    monkeypatch.setenv("DERIVED_BUCKET", TEST_DERIVED_BUCKET)
    if not os.environ.get("RUNTIME_DATA_BUCKET"):
        monkeypatch.setenv("RUNTIME_DATA_BUCKET", "mlake-dev-runtime-data")
