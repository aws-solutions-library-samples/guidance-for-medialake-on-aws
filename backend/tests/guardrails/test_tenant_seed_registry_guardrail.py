"""Guardrail: the tenant seed registry is the SINGLE source of truth for what a
tenant is seeded with, and it never drifts from its consumers.

Two independent regressions this closes:

1. Deploy-time (``infra/custom_resources/seed_tenant_resources``) and runtime
   (``backend/src/permissions/workers/provision_tenant``) must seed IDENTICAL
   resource data. Both now drive ``shared_utilities.system_seed_registry`` — this
   test proves neither carries its own divergent copy of the collection-type /
   tenant-config definitions (the pre-refactor state, where the CDK stack and the
   config repository had already drifted).

2. Every delegation capability a provider seeds a posture for MUST be a
   capability the tenants delegation model (``tenants.domain.delegation``)
   actually knows — otherwise the platform admin's governance gate can never
   evaluate it and the seeded posture is dead data.

Producers live in different trees, so each is loaded directly from its path.
"""

from __future__ import annotations

import importlib.util
import pathlib
from types import ModuleType

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_SHARED_UTILS = REPO_ROOT / "layers/shared-utilities/python"
_CONFIG_SEEDS = _SHARED_UTILS / "shared_utilities/system_config_seeds.py"
_DELEGATION = REPO_ROOT / "backend/src/tenants/domain/delegation.py"
_DEPLOY_HANDLER = REPO_ROOT / "infra/custom_resources/seed_tenant_resources/handler.py"
_WORKER_HANDLER = REPO_ROOT / "backend/src/permissions/workers/provision_tenant/handler.py"


def _load(name: str, path: pathlib.Path) -> ModuleType:
    # Make the shared-utilities layer importable for modules that import it.
    import sys

    if str(_SHARED_UTILS) not in sys.path:
        sys.path.insert(0, str(_SHARED_UTILS))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    # Register BEFORE exec so dataclasses defined in the module can resolve their
    # own module via sys.modules[cls.__module__] during class creation (Py3.14).
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def registry():
    """The registry with all built-in providers registered."""
    import sys

    if str(_SHARED_UTILS) not in sys.path:
        sys.path.insert(0, str(_SHARED_UTILS))
    # Importing the providers module registers every built-in provider as a
    # side effect. Import normally (not via spec_from_file_location) so the
    # frozen dataclasses resolve their own module in sys.modules.
    import shared_utilities.system_config_seeds  # noqa: F401
    import shared_utilities.system_seed_registry as reg_mod

    return reg_mod


def test_registry_is_populated(registry):
    assert "tenant-config" in registry.registered_seed_resources()
    assert "collection-types" in registry.registered_seed_resources()


def test_delegation_capabilities_are_known_to_the_model(registry):
    """Every posture a provider seeds must be a real delegation capability."""
    delegation = _load("_delegation_guardrail", _DELEGATION)
    known = set(delegation.known_capabilities())

    for provider in registry.iter_seed_providers():
        cap = provider.delegation_capability
        if cap is None:
            continue
        assert cap in known, (
            f"provider '{provider.resource}' seeds posture for unknown "
            f"delegation capability '{cap}'"
        )


def test_seed_posture_values_are_valid(registry):
    """Providers only ever declare postures the delegation model accepts."""
    delegation = _load("_delegation_guardrail2", _DELEGATION)
    valid = {
        delegation.DelegationPosture.DELEGATED.value,
        delegation.DelegationPosture.RESERVED.value,
    }

    for provider in registry.iter_seed_providers():
        fp = provider.definition_fingerprint()
        if isinstance(fp, dict) and "default_posture" in fp:
            assert fp["default_posture"] in valid


def test_both_paths_drive_the_same_registry():
    """Neither the deploy CR nor the runtime worker carries its own seed data.

    We assert both handlers import the shared registry's ``seed_tenant`` and the
    provider-registration module, so the collection-type / tenant-config
    definitions exist in exactly one place.
    """
    deploy_src = _DEPLOY_HANDLER.read_text()
    worker_src = _WORKER_HANDLER.read_text()

    for src, who in ((deploy_src, "deploy CR"), (worker_src, "runtime worker")):
        assert "system_seed_registry" in src, f"{who} does not use the seed registry"
        assert "system_config_seeds" in src, f"{who} does not register providers"

    # The deploy CR and worker must NOT hand-roll collection-type ids inline
    # (the drift class this refactor removed). The ids live only in the registry.
    assert "ct-system-general" not in deploy_src, "deploy CR still inlines collection-type data"
    assert "ct-system-general" not in worker_src, "worker still inlines collection-type data"
