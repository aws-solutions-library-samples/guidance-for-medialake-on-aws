"""Conftest for nodes API route tests.

Extends the base ``backend/tests/nodes/api/conftest.py`` with the extra
``sys.path`` entries needed by the Lambda-style route modules. The
route files use absolute imports like ``from app import app, tracer``
which resolve to ``backend/src/nodes/api/app.py`` in the deployed
Lambda — to honour that contract in-process we add the ``api``
directory to ``sys.path`` and stub the optional ``opensearch_client``
native layer.

This keeps the route-module tests isolated from the rest of the nodes
test suite: other tests keep their existing ``sys.path`` footprint
while these tests see the exact layout the Lambda runtime sees.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# sys.path — mirror the Lambda runtime layout
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[5]
_NODES_API = _REPO_ROOT / "backend" / "src" / "nodes" / "api"
_SHARED_UTILS = _REPO_ROOT / "layers" / "shared-utilities" / "python"

for _p in (_NODES_API, _SHARED_UTILS):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)

# ---------------------------------------------------------------------------
# Stub optional native layers that are only present in Lambda
# ---------------------------------------------------------------------------

if "opensearch_client" not in sys.modules:
    try:
        _found = importlib.util.find_spec("opensearch_client") is not None
    except ValueError:
        # A partially-registered stub without a __spec__ still counts as
        # present — treat it the same as a real module.
        _found = True
    if not _found:
        _oc = ModuleType("opensearch_client")
        _oc.get_client = MagicMock()
        sys.modules["opensearch_client"] = _oc
