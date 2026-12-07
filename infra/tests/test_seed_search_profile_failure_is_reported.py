"""The deploy-time search-profile seed must fail the deploy when it fails.

a test deployment, Oct 31 2026: on a fresh install the seed ran before the Config table
existed (the two stacks had no ordering), raised ResourceNotFoundException, and
returned ``{"Status": "FAILED"}``. Under the CDK Provider framework a normal return
is SUCCESS, so the stack went CREATE_COMPLETE and the environment came up with no
default profile in Config — invisible until the nightly visual suite photographed
Settings > Search.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

_INFRA = Path(__file__).resolve().parents[1]
_HANDLER = _INFRA / "custom_resources" / "seed_search_profile" / "handler.py"


@pytest.fixture(scope="module")
def seed_module():
    spec = importlib.util.spec_from_file_location("seed_search_profile_failure", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_provider_framework_path_raises_on_failure(seed_module):
    # No ResponseURL = invoked by the Provider framework.
    with patch.object(seed_module, "seed", side_effect=RuntimeError("table not found")):
        with pytest.raises(RuntimeError, match="table not found"):
            seed_module.handler({"RequestType": "Create", "ResourceProperties": {}}, None)


def test_provider_framework_path_returns_on_success(seed_module):
    with patch.object(seed_module, "seed", return_value={"search_profile": "created"}):
        out = seed_module.handler({"RequestType": "Create", "ResourceProperties": {}}, None)
    assert out == {"Status": "SUCCESS", "Data": {"search_profile": "created"}}


def test_delete_is_still_a_no_op(seed_module):
    with patch.object(seed_module, "seed") as seed:
        out = seed_module.handler({"RequestType": "Delete", "ResourceProperties": {}}, None)
    seed.assert_not_called()
    assert out["Status"] == "SUCCESS"


def test_search_stack_deploys_after_the_config_stack():
    """The seed writes the Config table by name, so the stacks need an explicit edge."""
    tree = ast.parse((_INFRA / "app.py").read_text())
    edges = {
        (call.func.value.id, call.args[0].id)
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "add_dependency"
        and isinstance(call.func.value, ast.Name)
        and call.args
        and isinstance(call.args[0], ast.Name)
    }
    assert ("search_service_stack", "config_service_stack") in edges
