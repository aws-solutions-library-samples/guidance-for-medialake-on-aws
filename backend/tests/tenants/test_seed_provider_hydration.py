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

import os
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
    # Feature flags hydrate through the ``feature_flags`` validation alias.
    assert tenant.features.semantic_search is True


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


@mock_aws
def test_config_repository_initialize_defaults_matches_registry():
    """The config repository's runtime seed path uses the same provider data."""
    os.environ["CONFIG_TABLE_NAME"] = CONFIG_TABLE
    table = _create_config_table()

    from shared_utilities.system_config_seeds import (
        SYSTEM_COLLECTION_TYPES,
        CollectionTypesSeedProvider,
    )
    from shared_utilities.system_seed_registry import SeedContext

    CollectionTypesSeedProvider().seed(
        SeedContext(
            tenant_id="default",
            is_default=True,
            force=False,
            tables={"CONFIG_TABLE_NAME": table},
        )
    )

    for ct in SYSTEM_COLLECTION_TYPES:
        item = table.get_item(
            Key={"PK": "TENANT#default#SYSTEM", "SK": f"COLLTYPE#{ct['id']}"}
        ).get("Item")
        assert item is not None, f"{ct['id']} not seeded"
        assert item["is_system"] is True


def test_seed_feature_flag_catalog_matches_domain_model():
    """Guardrail: the seed's DEFAULT_FEATURE_FLAGS must equal the fields the
    tenants domain ``TenantFeatures`` model declares.

    A stale flag in the seed (e.g. the removed ``ai_tagging`` /
    ``video_transcription``) would be written to every new tenant AND pushed
    onto existing tenants by a force reconcile; a missing flag would leave new
    tenants without a real capability. Locking the two together makes any
    divergence a test failure rather than silent bad data.
    """
    from domain.models import TenantFeatures

    from shared_utilities.system_config_seeds import DEFAULT_FEATURE_FLAGS

    domain_fields = set(TenantFeatures.model_fields)
    assert set(DEFAULT_FEATURE_FLAGS) == domain_fields, (
        f"seed catalog {sorted(DEFAULT_FEATURE_FLAGS)} != "
        f"domain TenantFeatures {sorted(domain_fields)}"
    )
