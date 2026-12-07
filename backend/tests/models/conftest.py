"""Shared test fixtures for models tests."""

import importlib.util
import sys
from types import ModuleType
from unittest.mock import MagicMock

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


# The invocation workers are bundled from `src/models/workers` rather than from each
# worker subdirectory, because the indexer needs the projector's record mapping and a
# per-worker bundle cannot see a sibling. Their imports are package-qualified against that
# root (`from invocations_projector.handler import ...`), so the tests need the same root
# on sys.path or every one of them fails with ModuleNotFoundError naming a package that is
# plainly present on disk.
import sys as _sys
from pathlib import Path as _Path

_WORKERS = _Path(__file__).resolve().parents[2] / "src" / "models" / "workers"
if str(_WORKERS) not in _sys.path:
    _sys.path.insert(0, str(_WORKERS))
