"""A tenant created at runtime gets the default Search Profile.

The deploy-time custom resource seeds only ``default``, so a runtime tenant came up with
no profile and every search answered ``503 PROFILE_UNAVAILABLE``. ``tenant_created_handler``
runs the same idempotent ``seed`` on ``TenantCreated``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

_HANDLER = (
    Path(__file__).resolve().parents[1] / "custom_resources" / "seed_search_profile" / "handler.py"
)


@pytest.fixture(scope="module")
def seed_module():
    spec = importlib.util.spec_from_file_location("seed_search_profile_handler", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_seeds_the_new_tenant(seed_module):
    with patch.object(seed_module, "seed", return_value={"profile": "ok"}) as seed:
        result = seed_module.tenant_created_handler(
            {"detail-type": "TenantCreated", "detail": {"tenant_id": "tnt_abc"}}, None
        )
    seed.assert_called_once_with("tnt_abc")
    assert result == {"seeded": True, "tenantId": "tnt_abc"}


@pytest.mark.parametrize("detail", [{}, {"tenant_id": ""}, {"tenant_id": "default"}])
def test_skips_missing_and_default_tenants(seed_module, detail):
    with patch.object(seed_module, "seed") as seed:
        result = seed_module.tenant_created_handler({"detail": detail}, None)
    seed.assert_not_called()
    assert result == {"seeded": False}


def test_a_failed_seed_raises_so_eventbridge_retries(seed_module):
    with patch.object(seed_module, "seed", side_effect=RuntimeError("table missing")):
        with pytest.raises(RuntimeError):
            seed_module.tenant_created_handler({"detail": {"tenant_id": "tnt_abc"}}, None)
