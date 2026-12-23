"""The validation residue Lambda: H3 (deploy_start) blocks, H2 (teardown_end) reports."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from .fakes import ACCOUNT, World

HANDLER = Path(__file__).resolve().parents[2] / "src" / "validation" / "residue" / "handler.py"
HOME = "eu-west-1"
PREFIX, ENV = "m2", "dev"
CONTEXT = SimpleNamespace(invoked_function_arn=f"arn:aws:lambda:{HOME}:{ACCOUNT}:function:f")


@pytest.fixture
def mod(monkeypatch, world: World):
    spec = importlib.util.spec_from_file_location("validation_residue_handler", HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_client", world.client)
    for key, value in {
        "RESOURCE_PREFIX": PREFIX,
        "ENVIRONMENT": ENV,
        "HOME_REGION": HOME,
        "PLATFORM_BUCKET_NAMES": "uploads,logs",
        "TABLE_BUCKET_NAME": f"{PREFIX}-{ENV}-cold",
        "VECTOR_BUCKET_NAME": f"{PREFIX}-{ENV}-s3-vectors",
        "OWN_STACK_NAME": f"{PREFIX}-{ENV}-deployment-validation",
    }.items():
        monkeypatch.setenv(key, value)
    return module


def test_unknown_phase_is_rejected(mod):
    with pytest.raises(ValueError, match="Unknown phase"):
        mod.handler({"phase": "teardown_start"}, CONTEXT)


def test_clean_account_deploy_start_succeeds_without_mutating(mod, world):
    out = mod.handler({"phase": "deploy_start"}, CONTEXT)
    assert out["status"] == "success"
    assert out["removed_count"] == 0
    assert world.mutations == []


def test_deploy_start_raises_naming_resource_and_remedy(mod, world):
    bucket = f"{PREFIX}-{ENV}-uploads-{ACCOUNT[:7]}-{HOME}"
    world.buckets[bucket] = [("some/key", "v1")]

    with pytest.raises(mod.ResidueBlocked) as exc:
        mod.handler({"phase": "deploy_start"}, CONTEXT)

    message = str(exc.value)
    assert bucket in message
    assert "(" in message and len(message) <= 900
    assert PREFIX in message


def test_own_stack_is_not_a_live_deployment(mod, world):
    """The validation stack is IN_PROGRESS; it must not hide leftovers of other classes."""
    world.stacks.setdefault(HOME, {})[f"{PREFIX}-{ENV}-deployment-validation"] = {
        "status": "CREATE_IN_PROGRESS",
        "tags": {},
        "resources": {},
        "template": {},
    }
    world.aliases[f"alias/{PREFIX}-{ENV}-key"] = "key-1"
    world.keys["key-1"] = {"KeyManager": "CUSTOMER", "KeyState": "Enabled"}

    mod.handler({"phase": "deploy_start"}, CONTEXT)

    assert f"alias/{PREFIX}-{ENV}-key" not in world.aliases


def test_teardown_end_returns_summary_and_never_raises(mod, world):
    bucket = f"{PREFIX}-{ENV}-uploads-{ACCOUNT[:7]}-{HOME}"
    world.buckets[bucket] = [("some/key", "v1")]

    out = mod.handler({"phase": "teardown_end"}, CONTEXT)

    assert out["status"] == "success"
    assert out["phase"] == "teardown_end"
    assert {"removed_count", "pending_count", "blocked_count", "skipped_count"} <= set(out)


def test_teardown_end_survives_a_failing_class(mod, world):
    world.failures[("cloudformation", "list_stacks")] = RuntimeError("boom")

    out = mod.handler({"phase": "teardown_end"}, CONTEXT)

    assert out["status"] == "success"
