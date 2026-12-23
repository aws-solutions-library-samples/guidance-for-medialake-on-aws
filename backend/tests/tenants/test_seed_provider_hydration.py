"""Regression: the shared seed provider's CONFIG row hydrates into the Tenant model.

The tenant seed registry (``shared_utilities.system_config_seeds``) is the sole
writer of the ``default`` tenant's CONFIG row. ``Tenant.name`` is a REQUIRED
model field, so a seed that omits it makes ``TenantRepository.get_tenant`` raise
a validation error on every read. These tests drive the REAL provider against
moto DynamoDB and then the REAL ``TenantRepository`` to prove the seeded row is a
valid, readable tenant — for both the deploy (default) and runtime (new-tenant)
paths.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

CONFIG_TABLE = "test-seed-hydration-config"


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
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


def _seed(table, tenant_id: str, is_default: bool):
    from shared_utilities.system_config_seeds import TenantConfigSeedProvider
    from shared_utilities.system_seed_registry import SeedContext

    # Production always supplies a delegation writer on the create path (the
    # provisioning worker); a no-op stands in here because these tests concern
    # CONFIG-row hydration, not posture persistence.
    def _noop_writer(tenant_id, capability, posture, forced_value=None):
        pass

    TenantConfigSeedProvider().seed(
        SeedContext(
            tenant_id=tenant_id,
            is_default=is_default,
            force=False,
            tables={"CONFIG_TABLE_NAME": table},
            delegation_writer=_noop_writer,
        )
    )


@mock_aws
def test_seeded_default_tenant_hydrates_into_tenant_model():
    from infra.repository import TenantRepository

    table = _create_config_table()
    _seed(table, "default", is_default=True)

    repo = TenantRepository(CONFIG_TABLE)
    tenant = repo.get_tenant("default")

    assert tenant is not None, "seeded default tenant must be readable"
    assert tenant.name == "Default Organization"
    assert tenant.is_default is True
    # Tenant settings hydrate from the ``settings`` map the seed writes.
    assert tenant.settings.api_keys_enabled is True


@mock_aws
def test_seeded_new_tenant_hydrates_into_tenant_model():
    from infra.repository import TenantRepository

    table = _create_config_table()
    _seed(table, "tnt_abc123", is_default=False)

    repo = TenantRepository(CONFIG_TABLE)
    tenant = repo.get_tenant("tnt_abc123")

    assert tenant is not None
    assert tenant.name  # required, non-empty
    assert tenant.is_default is False


def test_seed_tenant_settings_catalog_matches_domain_model():
    """Guardrail: the seed's DEFAULT_TENANT_SETTINGS must equal the fields the
    tenants domain ``TenantSettings`` model declares.

    A stale flag in the seed (e.g. the removed ``ai_tagging`` /
    ``video_transcription``) would be written to every new tenant AND pushed
    onto existing tenants by a force reconcile; a missing flag would leave new
    tenants without a real capability. Locking the two together makes any
    divergence a test failure rather than silent bad data.
    """
    from domain.models import TenantSettings

    from shared_utilities.system_config_seeds import DEFAULT_TENANT_SETTINGS

    domain_fields = set(TenantSettings.model_fields)
    assert set(DEFAULT_TENANT_SETTINGS) == domain_fields, (
        f"seed catalog {sorted(DEFAULT_TENANT_SETTINGS)} != "
        f"domain TenantSettings {sorted(domain_fields)}"
    )
