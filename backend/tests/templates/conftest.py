"""Shared test bootstrap for templates tests.

Mirrors the nodes conftest: puts ``backend/src/templates`` and ``backend/src``
on ``sys.path`` so both Lambda-style bare imports (``from domain.semver import
...``) and qualified imports (``from templates.domain.semver import ...``)
resolve to the *same* module objects, sets safe env defaults for
module-evaluation-time access, and stubs optional native deps.
"""

import importlib
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# 1. sys.path setup
# ---------------------------------------------------------------------------

# backend/src/templates — so bare ``from domain.X import`` / ``from infra.X
# import`` resolve to the templates domain (matches the Lambda runtime where
# the domain layer is unpacked at /opt/python/).
_templates_src = str(Path(__file__).resolve().parents[1].parent / "src" / "templates")
if _templates_src not in sys.path:
    sys.path.insert(0, _templates_src)

# backend/src — so ``templates.*`` qualified imports resolve.
_backend_src = str(Path(__file__).resolve().parents[1].parent / "src")
if _backend_src not in sys.path:
    sys.path.insert(0, _backend_src)

# ---------------------------------------------------------------------------
# 2. Env defaults (modules may read these at import time)
# ---------------------------------------------------------------------------

os.environ.setdefault("TEMPLATES_TABLE_NAME", "test-templates-table")
os.environ.setdefault("TEMPLATES_ARTIFACTS_BUCKET", "test-templates-artifacts")
os.environ.setdefault("TEMPLATES_SEARCH_INDEX", "ml-templates")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

# ---------------------------------------------------------------------------
# 3. Stub optional native dependencies before importing infra modules
# ---------------------------------------------------------------------------

if importlib.util.find_spec("opensearch_client") is None:
    _oc = ModuleType("opensearch_client")
    _oc.get_client = MagicMock()
    sys.modules["opensearch_client"] = _oc

if importlib.util.find_spec("opensearchpy") is None:
    _ospy = ModuleType("opensearchpy")
    _ospy_exc = ModuleType("opensearchpy.exceptions")
    _ospy_exc.OpenSearchException = type("OpenSearchException", (Exception,), {})
    # Mirror the real hierarchy: both are OpenSearchException subclasses, so an
    # `except OpenSearchException` after a narrower clause behaves as it will
    # against the real library.
    _ospy_exc.NotFoundError = type("NotFoundError", (_ospy_exc.OpenSearchException,), {})
    _ospy_exc.RequestError = type("RequestError", (_ospy_exc.OpenSearchException,), {})
    _ospy.exceptions = _ospy_exc
    sys.modules["opensearchpy"] = _ospy
    sys.modules["opensearchpy.exceptions"] = _ospy_exc

# ---------------------------------------------------------------------------
# 4. Unify ``templates.*`` and bare ``domain.*`` / ``infra.*`` module objects
# ---------------------------------------------------------------------------
# Templates code uses Lambda-style bare imports (``from domain.models import
# X``) while tests import the qualified path (``from templates.domain.models
# import X``). Import the qualified module (dependency order) and alias it under
# the bare name so both styles share one class object (``isinstance`` / raises
# work across the boundary). Missing modules are skipped until implemented.

_MODULES_TO_UNIFY = (
    "templates.domain.errors",
    "templates.domain.semver",
    "templates.domain.dependency_graph",
    "templates.domain.manifests",
    "templates.domain.models",
    "templates.domain.availability",
    "templates.domain.validation",
    "templates.domain.events",
    "templates.domain.import_state",
    "templates.domain.import_job",
    "templates.domain.import_plan",
    "templates.domain.bindings",
    "templates.domain.lineage",
    "templates.domain.rollback",
    "templates.domain.substitution",
    "templates.infra.repositories",
    "templates.infra.plan_loader",
    "templates.infra.imports_repository",
    "templates.infra.destinations",
    "templates.infra.orchestrator",
    "templates.infra.artifact_store",
    "templates.infra.search_gateway",
    "templates.infra.events",
    "templates.api.models",
)

for _qualified in _MODULES_TO_UNIFY:
    try:
        _mod = importlib.import_module(_qualified)
    except Exception:  # pragma: no cover — optional until the module exists
        continue
    _short = _qualified[len("templates.") :]
    sys.modules.setdefault(_short, _mod)
