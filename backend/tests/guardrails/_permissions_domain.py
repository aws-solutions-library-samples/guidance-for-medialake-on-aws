"""File-path loaders for the permissions-domain modules used by guardrails.

The guardrails suite imports from TWO different Lambda bundles that each ship
their own top-level ``domain`` package: the permissions domain (the validation
grammar these registry guardrails check against) and the pipelines domain
(whose fail-closed authz contract ``test_no_allow_by_default_authz`` locks,
via ``sys.path`` + bare ``from domain.permissions import ...``). Binding the
bare ``domain`` name to either one in this process breaks the other — the
loser fails at import with ``ModuleNotFoundError`` depending on test order.

So the permissions-domain modules are loaded by FILE PATH under unique module
names instead (the same technique the guardrails already use for
``route_permissions.py`` and the seed handler). The three modules loaded here
are self-contained: they import only stdlib / pydantic / ``shared_utilities``,
never their sibling ``domain.*`` modules, so no package context is needed.
"""

from __future__ import annotations

import importlib.util
import pathlib
from types import ModuleType

# parents[3] is the repository root (backend/tests/guardrails/<file>).
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_PERMISSIONS_DOMAIN = _REPO_ROOT / "backend/src/permissions/domain"

_cache: dict[str, ModuleType] = {}


def _load(unique_name: str, filename: str) -> ModuleType:
    if unique_name not in _cache:
        path = _PERMISSIONS_DOMAIN / filename
        spec = importlib.util.spec_from_file_location(unique_name, path)
        assert spec is not None and spec.loader is not None, f"cannot load {path}"
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _cache[unique_name] = module
    return _cache[unique_name]


def load_validation() -> ModuleType:
    """``backend/src/permissions/domain/validation.py`` under a unique name."""
    return _load("guardrails_permissions_validation", "validation.py")


def load_models() -> ModuleType:
    """``backend/src/permissions/domain/models.py`` under a unique name."""
    return _load("guardrails_permissions_models", "models.py")


def load_events() -> ModuleType:
    """``backend/src/permissions/domain/events.py`` under a unique name."""
    return _load("guardrails_permissions_events", "events.py")
