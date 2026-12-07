"""Shared test fixtures for nodes tests."""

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

# Add backend/src/nodes so Lambda-style direct imports resolve
# (e.g., ``from domain.models import ...``).
_nodes_src = str(Path(__file__).resolve().parents[1].parent / "src" / "nodes")
if _nodes_src not in sys.path:
    sys.path.insert(0, _nodes_src)

# Ensure backend/src is also on sys.path for ``nodes.*`` imports
_backend_src = str(Path(__file__).resolve().parents[1].parent / "src")
if _backend_src not in sys.path:
    sys.path.insert(0, _backend_src)

# Domain repository modules expect env vars that are only set in the Lambda
# runtime. Provide safe defaults here so importing ``nodes.infra.repositories``
# does not blow up at module-evaluation time.
os.environ.setdefault("NODES_TABLE_NAME", "test-nodes-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

# ---------------------------------------------------------------------------
# 2. Stub optional native dependencies BEFORE importing infra modules
# ---------------------------------------------------------------------------

if importlib.util.find_spec("opensearch_client") is None:
    oc = ModuleType("opensearch_client")
    oc.get_client = MagicMock()
    sys.modules["opensearch_client"] = oc

if importlib.util.find_spec("opensearchpy") is None:
    ospy = ModuleType("opensearchpy")
    ospy_exc = ModuleType("opensearchpy.exceptions")
    ospy_exc.NotFoundError = type("NotFoundError", (Exception,), {})
    ospy_exc.OpenSearchException = type("OpenSearchException", (Exception,), {})
    ospy.exceptions = ospy_exc
    sys.modules["opensearchpy"] = ospy
    sys.modules["opensearchpy.exceptions"] = ospy_exc

# ---------------------------------------------------------------------------
# 3. Pre-import nodes subpackages under BOTH import paths and unify them
# ---------------------------------------------------------------------------
# The nodes code uses Lambda-style bare imports (``from domain.models import
# NodeDefinition``) while tests typically import through the fully-qualified
# package path (``from nodes.domain.models import NodeDefinition``). Without
# explicit unification both styles would load the file twice and end up with
# two *distinct* class objects — ``isinstance`` checks across the boundary
# then fail. We pre-import the qualified path first and register each module
# under its short bare name so subsequent Lambda-style imports find the same
# module object.

_MODULES_TO_UNIFY = (
    "nodes.domain.events",
    "nodes.domain.models",
    "nodes.domain.presets",
    "nodes.domain.validation",
    "nodes.domain.version_ranges",
    "nodes.infra.preset_repository",
    "nodes.infra.repositories",
    "nodes.infra.search_gateway",
    "nodes.api.models",
)

for _qualified in _MODULES_TO_UNIFY:
    try:
        _mod = importlib.import_module(_qualified)
    except Exception:  # pragma: no cover — optional imports may fail in isolation
        continue
    _short = _qualified[len("nodes.") :]
    sys.modules.setdefault(_short, _mod)

# Also alias any nodes.* modules that other conftests imported previously —
# this keeps ``from domain.models import X`` and ``from nodes.domain.models
# import X`` pointing at the exact same module object.
for _name in list(sys.modules):
    if _name.startswith("nodes.") and _name.count(".") >= 1:
        _short = _name[len("nodes.") :]
        if _short not in sys.modules:
            sys.modules[_short] = sys.modules[_name]
