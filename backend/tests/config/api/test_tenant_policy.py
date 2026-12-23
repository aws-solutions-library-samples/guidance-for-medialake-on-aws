"""Tenant policy repository.

Pinned here: a tenant with no record inherits the platform defaults; a tenant's own
flag overrides the default in either direction; a partial update leaves the other
fields alone; the cost-confirmation setting merges field-by-field.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws
except ImportError:  # pragma: no cover
    from moto import mock_dynamodb as mock_aws

_CONFIG_SRC = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _CONFIG_SRC in sys.path:
    sys.path.remove(_CONFIG_SRC)
sys.path.insert(0, _CONFIG_SRC)
for _mod in [m for m in list(sys.modules) if m == "domain" or m.startswith("domain.")]:
    sys.modules.pop(_mod, None)

from config.api.models import TenantPolicyResponse  # noqa: E402
from config.api.repository import ConfigRepository  # noqa: E402
from config.domain.models import TenantDefaultSettings, TenantPolicy  # noqa: E402

CONFIG_TABLE = "test-config-tenant-policy"


def _create_config_table():
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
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


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        _create_config_table()
        yield ConfigRepository(CONFIG_TABLE)


class TestEffectivePolicy:
    def test_inherits_the_platform_defaults_when_nothing_is_set(self):
        effective = TenantPolicy().effective(TenantDefaultSettings(voice_library=True))
        assert effective.voice_library is True
        assert effective.character_library is False
        assert effective.cost_confirmation.enabled is True
        assert effective.cost_confirmation.threshold_usd == 1.0

    def test_a_tenant_flag_overrides_the_default_in_either_direction(self):
        policy = TenantPolicy(voice_library=False, style_library=True)
        effective = policy.effective(TenantDefaultSettings(voice_library=True, style_library=False))
        assert effective.voice_library is False
        assert effective.style_library is True


class TestRepository:
    def test_absent_record_reads_as_inherit_everything(self, repo):
        policy = repo.get_tenant_policy("t-1")
        assert policy.voice_library is None
        assert policy.updated_at is None

    def test_partial_update_merges_and_records_the_actor(self, repo):
        repo.update_tenant_policy("t-1", {"voice_library": True}, actor="alice")
        repo.update_tenant_policy(
            "t-1", {"cost_confirmation": {"threshold_usd": 5.0, "enabled": None}}, actor="bob"
        )
        policy = repo.get_tenant_policy("t-1")
        assert policy.voice_library is True
        assert policy.character_library is None
        assert policy.cost_confirmation.enabled is True
        assert policy.cost_confirmation.threshold_usd == 5.0
        assert policy.updated_by == "bob"
        assert policy.updated_at is not None
        # Another tenant is untouched.
        assert repo.get_tenant_policy("t-2").voice_library is None

    def test_response_shape_is_camel_case_and_total(self, repo):
        repo.update_tenant_policy("t-1", {"style_library": True}, actor="alice")
        effective = repo.get_tenant_policy("t-1").effective(TenantDefaultSettings())
        body = TenantPolicyResponse.from_domain(effective).model_dump(mode="json", by_alias=True)
        assert body["featureFlags"] == {
            "voiceLibrary": False,
            "characterLibrary": False,
            "styleLibrary": True,
        }
        assert body["costConfirmation"] == {"enabled": True, "thresholdUsd": 1.0}
        assert body["updatedBy"] == "alice"
