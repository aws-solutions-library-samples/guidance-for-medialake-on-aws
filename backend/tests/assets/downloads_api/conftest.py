"""Load the downloads_api Lambda inside a swap window.

The assets test session binds the bare module names ``handler`` / ``routes`` to the
Assets API Lambda (``tests/assets/conftest.py``). The Downloads API is a second code
root with the same names, so — as ``tests/entities/views_api/conftest.py`` does — its
modules are imported with the Assets API's bare modules popped out, then the Assets
API's modules are put back exactly as they were.
"""

import importlib
import os
import sys

import pytest

_ASSETS_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "src", "assets")
)
_DOWNLOADS_API_ROOT = os.path.join(_ASSETS_ROOT, "downloads_api")
_SHARED_BARE_NAMES = ("handler", "routes")


def _load() -> dict:
    swapped: dict[str, object] = {}
    for name in list(sys.modules):
        if name in _SHARED_BARE_NAMES or name.startswith("routes."):
            swapped[name] = sys.modules.pop(name)
    sys.path.insert(0, _DOWNLOADS_API_ROOT)
    try:
        modules = {"handler": importlib.import_module("handler")}
        modules["jobs"] = importlib.import_module("routes.jobs")
        return modules
    finally:
        sys.path.remove(_DOWNLOADS_API_ROOT)
        for name in list(sys.modules):
            if name in _SHARED_BARE_NAMES or name.startswith("routes."):
                del sys.modules[name]
        sys.modules.update(swapped)


_MODULES = _load()


@pytest.fixture
def downloads_modules():
    return _MODULES
