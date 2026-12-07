"""Unit tests for the per-tenant theme policy.

Covers ConfigRepository.get/update_theme_policy persistence (Moto), the
ThemePolicyResponse.from_domain camelCase mapping, and tenant isolation.

The critical behavior under test is **merge, not replace**: the admin UI saves
org defaults and branding in two independent requests, so a save that omits
``branding`` must not wipe it (and vice versa).

Import bootstrap mirrors ``test_onboarding.py``: the Config Lambda uses
Lambda-style bare imports, so we prepend ``src/config`` and clear cached bare
``domain`` modules before importing.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)
else:
    sys.path.remove(_config_src)
    sys.path.insert(0, _config_src)
for _mod_name in list(sys.modules):
    if _mod_name == "domain" or _mod_name.startswith("domain."):
        del sys.modules[_mod_name]

from config.api.models import ThemePolicyResponse  # noqa: E402
from config.api.repository import ConfigRepository, theme_policy_key  # noqa: E402
from config.domain.models import ThemePolicy  # noqa: E402

CONFIG_TABLE = "test-config-theme-policy"


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=CONFIG_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _repo():
    return ConfigRepository(CONFIG_TABLE)


class TestThemePolicyKey:
    def test_key_shape(self):
        assert theme_policy_key("acme") == {"PK": "TENANT#acme", "SK": "THEME_POLICY"}

    def test_empty_tenant_rejected(self):
        with pytest.raises(ValueError):
            theme_policy_key("")


class TestGetThemePolicy:
    @mock_aws
    def test_absent_record_returns_defaults_not_none(self):
        """Reads must never 404 — the client bootstraps from this every load."""
        _create_config_table()
        policy = _repo().get_theme_policy("default")

        # NB: no isinstance check — the Lambda-style bare import in
        # api/repository.py binds ``domain.models.ThemePolicy`` while this test
        # imports ``config.domain.models.ThemePolicy``, so the two class objects
        # differ by identity. Field assertions pin the contract instead.
        assert policy is not None
        assert policy.default_theme_id == "slate"
        assert policy.default_color_mode == "dark"
        assert policy.default_reduce_effects is False
        assert policy.locked_primary_color is None
        assert policy.hidden_built_in_themes == []
        assert policy.branding.favicon_url is None
        assert policy.branding.logo_alt_text == ""

    @mock_aws
    def test_round_trip(self):
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy(
            "default",
            {"default_theme_id": "nord", "hidden_built_in_themes": ["neon", "brutalist"]},
            actor="u-1",
        )

        policy = repo.get_theme_policy("default")
        assert policy.default_theme_id == "nord"
        assert policy.hidden_built_in_themes == ["neon", "brutalist"]
        assert policy.updated_by == "u-1"
        assert policy.updated_at is not None

    @mock_aws
    def test_no_dynamo_keys_leak_into_the_model(self):
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy("default", {"default_theme_id": "frost"})

        policy = repo.get_theme_policy("default")
        dumped = policy.model_dump()
        assert "PK" not in dumped and "SK" not in dumped
        assert "entity_type" not in dumped


class TestUpdateIsMergeNotReplace:
    @mock_aws
    def test_settings_save_without_branding_preserves_branding(self):
        """The real failure mode: org-defaults save omits branding entirely."""
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy(
            "default",
            {
                "branding": {
                    "favicon_url": "https://cdn/fav.ico",
                    "small_logo_url": None,
                    "full_logo_url": None,
                    "logo_alt_text": "Acme",
                    "org_display_name": "Acme Corp",
                }
            },
        )

        # Now save org defaults only — no branding key at all.
        merged = repo.update_theme_policy(
            "default", {"default_theme_id": "dracula", "default_reduce_effects": True}
        )

        assert merged.default_theme_id == "dracula"
        assert merged.default_reduce_effects is True
        assert merged.branding.favicon_url == "https://cdn/fav.ico"
        assert merged.branding.org_display_name == "Acme Corp"

    @mock_aws
    def test_branding_save_preserves_org_defaults(self):
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy("default", {"default_theme_id": "tokyo-night"})

        merged = repo.update_theme_policy(
            "default",
            {
                "branding": {
                    "favicon_url": None,
                    "small_logo_url": None,
                    "full_logo_url": None,
                    "logo_alt_text": "",
                    "org_display_name": "Beta",
                }
            },
        )

        assert merged.default_theme_id == "tokyo-night"
        assert merged.branding.org_display_name == "Beta"

    @mock_aws
    def test_explicit_null_clears_locked_primary_color(self):
        """An explicitly-supplied null must be applied, not treated as absent."""
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy("default", {"locked_primary_color": "#6366f1"})
        assert repo.get_theme_policy("default").locked_primary_color == "#6366f1"

        merged = repo.update_theme_policy("default", {"locked_primary_color": None})
        assert merged.locked_primary_color is None

    @mock_aws
    def test_empty_changes_only_stamps_metadata(self):
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy("default", {"default_theme_id": "mist"})
        merged = repo.update_theme_policy("default", {}, actor="u-2")

        assert merged.default_theme_id == "mist"
        assert merged.updated_by == "u-2"


class TestTenantIsolation:
    @mock_aws
    def test_policies_are_partitioned_per_tenant(self):
        _create_config_table()
        repo = _repo()
        repo.update_theme_policy("tenant-a", {"default_theme_id": "nord"})
        repo.update_theme_policy("tenant-b", {"default_theme_id": "neon"})

        assert repo.get_theme_policy("tenant-a").default_theme_id == "nord"
        assert repo.get_theme_policy("tenant-b").default_theme_id == "neon"
        # A tenant with no record still gets defaults, not another tenant's data.
        assert repo.get_theme_policy("tenant-c").default_theme_id == "slate"


class TestResponseMapping:
    def test_camel_case_and_all_keys_present(self):
        """The frontend types treat every field as required."""
        policy = ThemePolicy(
            default_theme_id="aurora",
            default_color_mode="light",
            default_reduce_effects=True,
            locked_primary_color="#ff0000",
            hidden_built_in_themes=["neon"],
        )
        payload = ThemePolicyResponse.from_domain(policy, "acme").model_dump(
            mode="json", by_alias=True
        )

        assert payload["tenantId"] == "acme"
        assert payload["defaultThemeId"] == "aurora"
        assert payload["defaultColorMode"] == "light"
        assert payload["defaultReduceEffects"] is True
        assert payload["lockedPrimaryColor"] == "#ff0000"
        assert payload["hiddenBuiltInThemes"] == ["neon"]
        # branding is a required object with every key emitted
        assert payload["branding"] == {
            "faviconUrl": None,
            "smallLogoUrl": None,
            "fullLogoUrl": None,
            "logoAltText": "",
            "orgDisplayName": "",
        }
        # internal audit fields must not surface on the API
        assert "updatedBy" not in payload
        assert "updated_by" not in payload
