"""Shared test bootstrap for schema tests.

Mirrors the templates conftest: puts ``backend/src/schema`` and ``backend/src``
on ``sys.path`` so both Lambda-style bare imports (``from domain.semver import
...``) and qualified imports (``from schema.domain.semver import ...``)
resolve to the *same* module objects.
"""

import importlib
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 1. sys.path setup
# ---------------------------------------------------------------------------

# backend/src/schema — so bare ``from domain.X import`` / ``from infra.X
# import`` resolve to the schema domain (matches the Lambda runtime where
# the domain layer is unpacked at /opt/python/).
_schema_src = str(Path(__file__).resolve().parents[1].parent / "src" / "schema")
if _schema_src not in sys.path:
    sys.path.insert(0, _schema_src)

# backend/src/schema/api — so bare ``from app import`` / ``from models import``
# / ``from routes import`` resolve (matches the Lambda runtime where the
# handler code root is backend/src/schema/api/).
_schema_api_src = str(Path(__file__).resolve().parents[1].parent / "src" / "schema" / "api")
if _schema_api_src not in sys.path:
    sys.path.insert(0, _schema_api_src)

# backend/src — so ``schema.*`` qualified imports resolve.
_backend_src = str(Path(__file__).resolve().parents[1].parent / "src")
if _backend_src not in sys.path:
    sys.path.insert(0, _backend_src)

# ---------------------------------------------------------------------------
# 2. Env defaults (modules may read these at import time)
# ---------------------------------------------------------------------------

os.environ.setdefault("SCHEMA_TABLE_NAME", "test-schema-table")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

# ---------------------------------------------------------------------------
# 3. Unify ``schema.*`` and bare ``domain.*`` / ``infra.*`` module objects
# ---------------------------------------------------------------------------

_MODULES_TO_UNIFY = (
    "schema.domain.errors",
    "schema.domain.events",
    "schema.domain.semver",
    "schema.domain.field_types",
    "schema.domain.capability",
    "schema.domain.capabilities",
    "schema.api.models",
    "schema.api.app",
)

for _qualified in _MODULES_TO_UNIFY:
    try:
        _mod = importlib.import_module(_qualified)
    except Exception:  # pragma: no cover — optional until the module exists
        continue
    _short = _qualified[len("schema.") :]
    # Force-alias the short (bare-import) module to the qualified module so
    # ``from domain.errors import X`` and ``from schema.domain.errors import X``
    # yield the SAME class object. ``setdefault`` alone is insufficient because
    # a prior code path may have populated the bare name with a different
    # module before this conftest ran (test collection order under xdist).
    sys.modules[_short] = _mod

# ---------------------------------------------------------------------------
# 4. Unify bare ``app`` / ``models`` with ``api.app`` / ``api.models``
# ---------------------------------------------------------------------------
# At Lambda runtime, the code root is backend/src/schema/api/ so bare
# ``from app import ...`` resolves directly. In tests, the route modules are
# imported via ``api.routes.*`` which also triggers ``from app import ...``.
# Ensure both import paths resolve to the same module object.

try:
    _api_app_mod = importlib.import_module("api.app")
    sys.modules.setdefault("app", _api_app_mod)
except Exception:  # pragma: no cover
    pass

try:
    _api_models_mod = importlib.import_module("api.models")
    sys.modules.setdefault("models", _api_models_mod)
except Exception:  # pragma: no cover
    pass

try:
    _api_routes_mod = importlib.import_module("api.routes")
    sys.modules.setdefault("routes", _api_routes_mod)
except Exception:  # pragma: no cover
    pass

# ---------------------------------------------------------------------------
# 5. Deterministically register API routes in the Lambda handler's order
# ---------------------------------------------------------------------------
# Route modules register their handlers on the shared ``app`` as an import side effect. Tests
# reach ``app`` without importing ``handler``, and under pytest-xdist the per-worker import
# order is otherwise non-deterministic — so they are imported here, in the handler's order.
#
# **The V1 wildcard is gone, and with it the hazard this list was mostly guarding.** Every note
# that used to be here was about ``/schemas/<typedSchema>/<id>``, a two-segment DYNAMIC route
# that matched any two-segment ``schemas`` path: registered after it, a read of
# ``/schemas/fields/<id>`` answered ``404 Unknown sub-collection: fields``. ``typed_schemas`` is
# deleted, so no module needs to outrank another here.
#
# The list is KEPT rather than replaced by a loop over the package, because determinism across
# xdist workers is still the point, and one real ordering constraint survives — inside
# ``blocks``, where the literal ``by-namespace`` routes are declared before the dynamic
# ``<block_id>`` ones.
for _route_mod in (
    "api.routes.capabilities",
    "api.routes.fields",
    "api.routes.blocks",
    "api.routes.block_versions",
    "api.routes.profiles",
    "api.routes.compositions",
):
    try:
        importlib.import_module(_route_mod)
    except Exception:  # pragma: no cover — module may not exist yet
        continue
