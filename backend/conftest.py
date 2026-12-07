"""Root conftest — adds backend/src to sys.path and stubs Lambda layer modules."""

import importlib.util
import os
import sys
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

# Disable X-Ray tracing
os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
# Set default metrics namespace to prevent SchemaValidationError during tests
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")

# Pin the AWS region for the whole test session — UNCONDITIONALLY, not
# ``setdefault``.
#
# Suites create their moto tables with an explicit ``region_name="us-east-1"``
# while the code under test resolves its region from the environment. They tried
# to line the two up with ``os.environ.setdefault("AWS_DEFAULT_REGION", ...)``,
# which is a no-op whenever the shell already exports a region — so on any
# machine with, say, ``AWS_REGION=us-west-2`` the table was created in us-east-1
# and the repository looked for it in us-west-2. Every DynamoDB call then failed
# with ``ResourceNotFoundException``, which reads as a broken domain rather than
# a misconfigured region: 41 failures in ``tenants`` and 24 in ``users``, all of
# them passing the moment the region agreed.
#
# BOTH names are set because botocore reads ``AWS_REGION`` first and falls back
# to ``AWS_DEFAULT_REGION``; setting only the latter leaves an exported
# ``AWS_REGION`` winning.
os.environ["AWS_REGION"] = "us-east-1"
os.environ["AWS_DEFAULT_REGION"] = "us-east-1"

# Add src to path so `audit.*` package imports resolve
_src = str(Path(__file__).resolve().parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# Stub aws_xray_sdk only if it cannot be imported
if importlib.util.find_spec("aws_xray_sdk") is None:
    xray = MagicMock()
    xray_core = MagicMock()
    sys.modules["aws_xray_sdk"] = xray
    sys.modules["aws_xray_sdk.core"] = xray_core

# Stub the OpenSearch Lambda-layer modules ONCE, centrally, with a valid
# ``__spec__``. They are not pip-installed for tests (``opensearch_client`` is
# provided by the opensearch-client layer at runtime). The per-domain conftests
# also stub them, but as ``ModuleType`` objects with ``__spec__ = None`` — so
# collecting two OpenSearch-backed domains in a single pytest run made the
# second domain's ``find_spec("opensearch_client")`` raise
# ``ValueError: opensearch_client.__spec__ is None``. Stubbing here first (with
# a real spec) makes those per-domain ``find_spec`` calls return this spec and
# skip re-stubbing, so multi-domain collection works.
if "opensearch_client" not in sys.modules and importlib.util.find_spec("opensearch_client") is None:
    _oc = ModuleType("opensearch_client")
    _oc.__spec__ = ModuleSpec("opensearch_client", loader=None)
    _oc.get_client = MagicMock()
    sys.modules["opensearch_client"] = _oc

if "opensearchpy" not in sys.modules and importlib.util.find_spec("opensearchpy") is None:
    _ospy = ModuleType("opensearchpy")
    _ospy.__spec__ = ModuleSpec("opensearchpy", loader=None)
    _ospy_exc = ModuleType("opensearchpy.exceptions")
    _ospy_exc.__spec__ = ModuleSpec("opensearchpy.exceptions", loader=None)
    _ospy_exc.OpenSearchException = type("OpenSearchException", (Exception,), {})
    # Subclasses mirror the real hierarchy so an `except OpenSearchException`
    # after a narrower clause behaves as it does against the real library.
    _ospy_exc.AuthorizationException = type(
        "AuthorizationException", (_ospy_exc.OpenSearchException,), {}
    )
    _ospy_exc.NotFoundError = type("NotFoundError", (_ospy_exc.OpenSearchException,), {})
    _ospy_exc.RequestError = type("RequestError", (_ospy_exc.OpenSearchException,), {})
    # A TransportError in opensearch-py, so an OpenSearchException.
    _ospy_exc.ConnectionTimeout = type("ConnectionTimeout", (_ospy_exc.OpenSearchException,), {})
    _ospy.exceptions = _ospy_exc
    sys.modules["opensearchpy"] = _ospy
    sys.modules["opensearchpy.exceptions"] = _ospy_exc

# Ensure shared_utilities resolves from THIS worktree's layer source rather than
# a system-installed copy. On some dev machines a pyenv `.pth` injects another
# checkout's layer onto sys.path; prepending this worktree's path keeps local
# layer edits — including newly added modules — authoritative for tests. In CI
# and at deploy the layer is built from this repo, so this is a no-op there.
_layer = str(Path(__file__).resolve().parent.parent / "layers" / "shared-utilities" / "python")
if Path(_layer).is_dir():
    if _layer in sys.path:
        sys.path.remove(_layer)
    sys.path.insert(0, _layer)
    # If a copy was already imported from a different path, drop it (and its
    # submodules) so the prepended worktree path wins on re-import.
    _existing = sys.modules.get("shared_utilities")
    if _existing is not None and not (getattr(_existing, "__file__", "") or "").startswith(_layer):
        for _mod in [
            m
            for m in list(sys.modules)
            if m == "shared_utilities" or m.startswith("shared_utilities.")
        ]:
            del sys.modules[_mod]

import shared_utilities  # noqa: E402

if not hasattr(shared_utilities, "background_middleware"):
    from shared_utilities.middleware import background_middleware

    shared_utilities.background_middleware = background_middleware

# Worktree dev-only shim: force shared_utilities.enums to resolve from THIS
# worktree's layer rather than the system-installed copy (e.g. the main-v2
# checkout injected via pyenv .pth).  Without this shim, tests would miss
# worktree edits to the layer (e.g. the STAGED enum value added in).
# This shim becomes a no-op / redundant once the branch is merged to main
# and should be removed in a post-merge cleanup.
_worktree_enums_file = (
    Path(__file__).resolve().parent.parent
    / "layers"
    / "shared-utilities"
    / "python"
    / "shared_utilities"
    / "enums.py"
)
if _worktree_enums_file.exists():
    _spec = importlib.util.spec_from_file_location("shared_utilities.enums", _worktree_enums_file)
    if _spec and _spec.loader:
        _worktree_enums = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_worktree_enums)
        sys.modules["shared_utilities.enums"] = _worktree_enums
        # Keep the package-level re-export in sync so that
        # `from shared_utilities import AssetStatus` (package form) yields
        # the same class as `from shared_utilities.enums import AssetStatus`.
        _pkg = sys.modules.get("shared_utilities")
        if _pkg is not None and hasattr(_pkg, "AssetStatus"):
            _pkg.AssetStatus = _worktree_enums.AssetStatus
