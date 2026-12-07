"""Shared pytest configuration for Platform Console (platform_ops) tests.

Adds ``backend/src/platform_ops`` and ``backend/src/platform_ops/api`` to
``sys.path`` so the bare-name imports used inside the domain code (mirroring the
Lambda runtime layout where the api directory IS the bundle root) resolve during
test collection — e.g. ``from services.command_guard import ...``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PLATFORM_OPS_SRC = _REPO_ROOT / "backend" / "src" / "platform_ops"
_PLATFORM_OPS_API = _PLATFORM_OPS_SRC / "api"

#: The real ``neptune-client`` layer, not a stub. ``handler.py`` imports every route
#: module, so importing the handler — which is the only way to exercise a route through
#: the resolver instead of calling the function directly — pulls in ``routes/neptune.py``
#: and therefore ``neptune_client``. Pointing at the layer source means the import graph
#: under test is the one that runs in Lambda; a ``MagicMock`` for the whole client would
#: let a genuinely broken import pass.
_NEPTUNE_CLIENT_LAYER = _REPO_ROOT / "layers" / "neptune-client" / "python"

for path in (str(_PLATFORM_OPS_SRC), str(_PLATFORM_OPS_API), str(_NEPTUNE_CLIENT_LAYER)):
    if path not in sys.path:
        sys.path.insert(0, path)

# ``neptune_client`` imports ``httpx``, which the layer installs at build time and the
# backend test venv does not have. Stubbed rather than added as a test dependency: the
# stub's only job is to let the import graph resolve so the resolver can be tested, and
# nothing under test makes an HTTP call through it. Follows the same conditional pattern
# the root conftest uses for ``opensearch_client`` — stub only when genuinely absent, so
# a real install always wins.
if "httpx" not in sys.modules and importlib.util.find_spec("httpx") is None:
    _httpx = ModuleType("httpx")
    _httpx.__spec__ = ModuleSpec("httpx", loader=None)
    _httpx.AsyncClient = MagicMock()
    _httpx.Client = MagicMock()
    _httpx.Limits = MagicMock()
    _httpx.Timeout = MagicMock()
    _httpx.HTTPStatusError = type("HTTPStatusError", (Exception,), {})
    _httpx.RequestError = type("RequestError", (Exception,), {})
    _httpx.TimeoutException = type("TimeoutException", (Exception,), {})
    _httpx.Response = MagicMock()
    sys.modules["httpx"] = _httpx

# Default env vars some route/service modules read at import time.
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://test-os.us-east-1.es.amazonaws.com")
os.environ.setdefault("OPENSEARCH_REGION", "us-east-1")
os.environ.setdefault(
    "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-ro-test.us-east-1.neptune.amazonaws.com"
)
os.environ.setdefault("NEPTUNE_PORT", "8182")


@pytest.fixture(autouse=True)
def _clear_function_discovery_cache():
    """The tag inventory is cached per process; one test's must not leak into the next."""
    from infra.function_discovery import FunctionDiscovery

    FunctionDiscovery.clear_cache()
    yield
    FunctionDiscovery.clear_cache()


os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "platform-ops-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
