"""Shared test fixtures for audit tests."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# 1. sys.path setup — domain layer packaging
# ---------------------------------------------------------------------------

# Add backend/src/audit so Lambda-style direct imports resolve
# (e.g., ``from domain.models import ...``, ``from infra.repositories import ...``).
_audit_src = str(Path(__file__).resolve().parents[1].parent / "src" / "audit")
if _audit_src not in sys.path:
    sys.path.insert(0, _audit_src)

# Add backend/src/audit/api so bare imports in API handler resolve
# (e.g., ``from models import AuditRecordResponse``, ``from routes import ...``)
_api_src = str(Path(__file__).resolve().parents[1].parent / "src" / "audit" / "api")
if _api_src not in sys.path:
    sys.path.insert(0, _api_src)

# Ensure backend/src is also on sys.path for ``audit.*`` imports
_backend_src = str(Path(__file__).resolve().parents[1].parent / "src")
if _backend_src not in sys.path:
    sys.path.insert(0, _backend_src)

# ---------------------------------------------------------------------------
# 2. Stub opensearch_client / opensearchpy if not installable
# ---------------------------------------------------------------------------

if importlib.util.find_spec("opensearch_client") is None:
    oc = ModuleType("opensearch_client")
    oc.get_client = MagicMock()
    sys.modules["opensearch_client"] = oc

if importlib.util.find_spec("opensearchpy") is None:
    ospy = ModuleType("opensearchpy")
    ospy_exc = ModuleType("opensearchpy.exceptions")
    ospy_exc.AuthorizationException = type("AuthorizationException", (Exception,), {})
    ospy_exc.OpenSearchException = type("OpenSearchException", (Exception,), {})
    ospy.exceptions = ospy_exc
    sys.modules["opensearchpy"] = ospy
    sys.modules["opensearchpy.exceptions"] = ospy_exc

# ---------------------------------------------------------------------------
# 3. Pre-import audit subpackages and register short aliases
# ---------------------------------------------------------------------------


# Register domain/infra short aliases (domain.* → audit.domain.*).
#
# The bare and qualified spellings MUST resolve to the same module object:
# route code raises ``domain.exceptions.FgacDenialError`` (Lambda-style bare
# import) while tests import ``audit.domain.exceptions.FgacDenialError`` — as
# two module objects those are two distinct classes, so every ``except`` and
# ``pytest.raises`` across the boundary silently misses (this was 23 of the
# domain's tolerated failures). Import the qualified module FIRST (the walk
# below over already-loaded modules was a no-op — nothing had imported
# ``audit.*`` yet), then alias the bare name to that same object.
import importlib

_MODULES_TO_UNIFY = (
    "audit.domain.exceptions",
    "audit.domain.events",
    "audit.domain.models",
    "audit.domain.erasure_verification",
    "audit.infra.repositories",
    "audit.infra.search_gateway",
)

for _qualified in _MODULES_TO_UNIFY:
    try:
        _mod = importlib.import_module(_qualified)
    except Exception:  # pragma: no cover — optional until the module exists
        continue
    _short = _qualified[len("audit.") :]
    _existing = sys.modules.get(_short)
    if _existing is not None and _existing is not _mod:
        # A different module already owns the bare name — silently keeping it
        # would reintroduce the exact split-class problem this block exists to
        # fix, invisibly. Fail loudly and name both sides.
        raise RuntimeError(
            f"audit conftest: bare module name {_short!r} is already bound to "
            f"{getattr(_existing, '__file__', _existing)!r}, not {_qualified}. "
            "Run the audit domain in its own pytest process."
        )
    sys.modules.setdefault(_short, _mod)

# Alias the parent packages too, so ``import domain.x`` finds the package.
for _pkg in ("audit.domain", "audit.infra"):
    if _pkg in sys.modules:
        _short = _pkg[len("audit.") :]
        _existing = sys.modules.get(_short)
        if _existing is not None and _existing is not sys.modules[_pkg]:
            raise RuntimeError(
                f"audit conftest: bare package name {_short!r} is already bound to "
                f"{getattr(_existing, '__file__', _existing)!r}, not {_pkg}."
            )
        sys.modules.setdefault(_short, sys.modules[_pkg])

for _name in list(sys.modules):
    if _name.startswith("audit.") and _name.count(".") >= 1:
        _short = _name[len("audit.") :]
        if _short not in sys.modules:
            sys.modules[_short] = sys.modules[_name]

# ---------------------------------------------------------------------------
# 4. Pre-import handler-level modules and register aliases
# ---------------------------------------------------------------------------

# API handler modules

# Ensure bare module names from the api directory resolve to the same
# module objects as their package-qualified counterparts. This is critical
# for route files that do ``from handler import app`` — the ``app`` must
# be the same object as ``audit.api.handler.app``.
for _mod_name in ["handler", "models", "repositories", "search_gateway"]:
    _qualified = f"audit.api.{_mod_name}"
    if _qualified in sys.modules:
        sys.modules[_mod_name] = sys.modules[_qualified]

# Worker modules — import via qualified paths. Workers use bare imports
# (``import repositories``, ``from models import ...``) at Lambda runtime,
# but in tests they are accessed via qualified paths. The bare names
# (models, repositories, search_gateway) resolve to the API-level modules
# via sys.path, which is fine because worker tests use @patch on the
# qualified worker module paths.
for _worker in ["index_audit_events", "retry_index", "export_activity"]:
    for _mod_name in ["models", "repositories", "search_gateway", "logic"]:
        _full = f"audit.workers.{_worker}.{_mod_name}"
        try:
            __import__(_full)
        except (ImportError, ModuleNotFoundError):
            continue

# ``logic`` exists ONLY in index_audit_events (no API-level module of that
# name to fall back to), so the worker handler's Lambda-style ``import logic``
# has nothing to resolve against in tests without this alias. Collision-free
# today; if a second worker ever grows a logic.py, the handlers must switch to
# qualified imports instead of widening this.
if "audit.workers.index_audit_events.logic" in sys.modules:
    _logic = sys.modules["audit.workers.index_audit_events.logic"]
    _existing = sys.modules.get("logic")
    if _existing is not None and _existing is not _logic:
        raise RuntimeError(
            f"audit conftest: bare module name 'logic' is already bound to "
            f"{getattr(_existing, '__file__', _existing)!r}, not "
            "audit.workers.index_audit_events.logic."
        )
    sys.modules.setdefault("logic", _logic)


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
