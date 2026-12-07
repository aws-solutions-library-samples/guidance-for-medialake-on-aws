"""Test bootstrap for the OpenSearch provisioner modules.

The provisioner's runtime modules use flat sibling imports (``from diffing import
...``, ``from templates import ...``) because Lambda unpacks them at
``/var/task`` with no package nesting. These tests import them through the
``constructs.data.opensearch.provisioner`` package path, so those flat names have
to resolve while the modules are being imported.

Doing that naively is what made this suite unrunnable. Two of the flat names
collide with real packages elsewhere on the path — most importantly
``templates``, which is also the ``templates`` backend domain package. Leaving
either a ``sys.path`` entry or a ``sys.modules`` alias in place is
process-global, so it silently redirected ``from templates.domain.lineage import
...`` in unrelated stack tests to the provisioner's ``templates.py`` (a module,
not a package) in whichever xdist worker happened to run this directory.

So the aliasing is *bounded*: the provisioner directory goes on ``sys.path``,
every provisioner module is imported eagerly here, and then both the path entry
and the bare module names are removed. The imported modules keep working —
``from templates import create_or_update_index_template`` has already bound the
function into the importing module's namespace — and the rest of the session
sees an unpolluted ``sys.modules``.
"""

import importlib
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

_PKG = "constructs.data.opensearch.provisioner"

# infra/tests/constructs/data/opensearch/provisioner -> infra/constructs/data/opensearch/provisioner
_INFRA_ROOT = Path(__file__).resolve().parents[5]
_PROVISIONER_DIR = str(_INFRA_ROOT / "constructs" / "data" / "opensearch" / "provisioner")

# Imported in dependency order: the leaves first, then the modules whose flat
# imports depend on them, then the handler.
_FLAT_MODULES = (
    "diffing",
    "resilience",
    "indices",
    "ism_policies",
    "roles",
    "templates",
)


def _stub_lambda_only_dependencies() -> None:
    """Register stubs for packages that only exist in the Lambda layer.

    ``crhelper`` and ``requests_aws4auth`` are not test dependencies, but
    ``handler`` imports both at module scope. ``opensearchpy`` deliberately is a
    real dependency (see infra/pyproject.toml): the provisioner imports
    ``opensearchpy.exceptions``, and a ModuleType stub is not a package, so
    stubbing it broke every later test in the same worker.
    """
    if "crhelper" not in sys.modules:
        crhelper = ModuleType("crhelper")

        class _FakeCfnResource:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def _decorator(self, fn):
                return fn

            create = property(lambda self: self._decorator)
            update = property(lambda self: self._decorator)
            delete = property(lambda self: self._decorator)

            def __call__(self, event, context) -> None:
                pass

        crhelper.CfnResource = _FakeCfnResource
        sys.modules["crhelper"] = crhelper

    if "requests_aws4auth" not in sys.modules:
        aws4auth = ModuleType("requests_aws4auth")
        aws4auth.AWS4Auth = MagicMock
        sys.modules["requests_aws4auth"] = aws4auth


def _import_provisioner_modules() -> None:
    """Import every provisioner module, then undo the aliasing it needed."""
    _stub_lambda_only_dependencies()

    added_path = _PROVISIONER_DIR not in sys.path
    if added_path:
        sys.path.insert(0, _PROVISIONER_DIR)

    # Bare names this import pass creates, so they can be removed afterwards.
    # Anything already present belongs to someone else and is left alone.
    preexisting = {name for name in _FLAT_MODULES if name in sys.modules}

    try:
        for name in _FLAT_MODULES:
            importlib.import_module(f"{_PKG}.{name}")
        importlib.import_module(f"{_PKG}.handler")
    finally:
        if added_path:
            try:
                sys.path.remove(_PROVISIONER_DIR)
            except ValueError:
                pass
        for name in _FLAT_MODULES:
            if name not in preexisting:
                sys.modules.pop(name, None)


_import_provisioner_modules()
