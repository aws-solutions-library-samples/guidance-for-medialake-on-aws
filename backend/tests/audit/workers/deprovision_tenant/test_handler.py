"""Audit deprovision + erasure-verification worker.

Exercises the worker's two branches against a moto DynamoDB audit table:
* TenantDeletionRequested → erase (or retain) the tenant's audit rows + ack;
* TenantDataErased accumulation → TenantErasureVerified once all domains acked;
* default tenant is never erased.

"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

# Minimal Lambda context — the Powertools metrics decorator in
# background_middleware reads .function_name / cold-start attributes.
_CTX = SimpleNamespace(
    function_name="test-audit-deprovision",
    function_version="$LATEST",
    invoked_function_arn="arn:aws:lambda:us-east-1:0:function:test-audit-deprovision",
    memory_limit_in_mb=128,
    aws_request_id="req-1",
    get_remaining_time_in_millis=lambda: 30000,
)

_src = str(Path(__file__).resolve().parents[4] / "src" / "audit")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE = "test-audit-deprovision"


@pytest.fixture()
def audit_env(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AUDIT_TABLE_NAME", TABLE)
        monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        yield ddb.Table(TABLE)


def _handler():
    import importlib

    mod = importlib.import_module("workers.deprovision_tenant.handler")
    importlib.reload(mod)
    return mod


def _seed_audit_rows(table, tenant, n):
    for i in range(n):
        table.put_item(Item={"PK": f"TENANT#{tenant}", "SK": f"AUDIT#e{i}", "tenant_id": tenant})


def test_deletion_requested_erases_rows_and_acks(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    _seed_audit_rows(audit_env, "t-doomed", 3)
    _seed_audit_rows(audit_env, "t-keep", 2)
    mod = _handler()

    published = []
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e)):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )

    # t-doomed rows gone; t-keep untouched
    remaining = audit_env.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": "TENANT#t-doomed"},
    )["Items"]
    assert remaining == []
    kept = audit_env.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": "TENANT#t-keep"},
    )["Items"]
    assert len(kept) == 2
    # acked
    assert any(getattr(e, "detail_type", "") == "TenantDataErased" for e in published)
    ack = next(e for e in published if getattr(e, "detail_type", "") == "TenantDataErased")
    assert ack.action == "erased" and ack.records_deleted == 3


def test_retain_mode_keeps_rows_but_still_acks(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "retain")
    _seed_audit_rows(audit_env, "t-legal-hold", 2)
    mod = _handler()

    published = []
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e)):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-legal-hold"}},
            _CTX,
        )

    rows = audit_env.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": "TENANT#t-legal-hold"},
    )["Items"]
    assert len(rows) == 2  # retained
    ack = next(e for e in published if getattr(e, "detail_type", "") == "TenantDataErased")
    assert ack.action == "retained"


def test_default_tenant_never_erased(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    _seed_audit_rows(audit_env, "default", 2)
    mod = _handler()
    with patch.object(mod, "publish_event", side_effect=lambda e: None):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "default"}}, _CTX
        )
    rows = audit_env.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": "TENANT#default"},
    )["Items"]
    assert len(rows) == 2  # untouched


def test_verification_emitted_once_all_domains_ack(audit_env):
    mod = _handler()
    published = []
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e)):
        # `entities` joined the expected set with tenant-face-indexes: the tenant's
        # Rekognition face indexes are account-level biometric resources the
        # partition delete cannot reach, so they need their own subscriber and ack.
        # `agents` joined with the Agent Fabric, `templates` with its own
        # subscriber, `me` when the Me service got its own table and erasure worker,
        # `pipeline-state` with the pipeline state store's erasure worker, and `indexes`
        # with the per-tenant content indexes.
        for domain in [
            "tenants",
            "users",
            "teams",
            "resources",
            "entities",
            "agents",
            "templates",
            "me",
            "pipeline-state",
            "indexes",
        ]:
            mod.handler(
                {
                    "detail-type": "TenantDataErased",
                    "detail": {"tenant_id": "t9", "domain": domain},
                },
                _CTX,
            )
        # not yet verified (audit itself hasn't acked)
        assert not any(getattr(e, "detail_type", "") == "TenantErasureVerified" for e in published)
        # final domain acks → verification fires
        mod.handler(
            {"detail-type": "TenantDataErased", "detail": {"tenant_id": "t9", "domain": "audit"}},
            _CTX,
        )

    verified = [e for e in published if getattr(e, "detail_type", "") == "TenantErasureVerified"]
    assert len(verified) == 1
    assert verified[0].verified is True
    assert verified[0].missing_domains == ()


class _ColdEraser:
    def __init__(self):
        self.deleted = []

    def delete_where(self, *, column, value):
        self.deleted.append((column, value))


def test_erase_mode_also_erases_the_cold_tier(audit_env, monkeypatch):
    """Decided 2026-11-07 (D): the S3 Tables copy follows the erasure policy."""
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    mod = _handler()
    cold = _ColdEraser()
    monkeypatch.setattr(mod, "_cold_store", lambda: cold)
    with patch.object(mod, "publish_event", side_effect=lambda e: None):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert cold.deleted == [("tenant_id", "t-doomed")]


def test_retain_mode_keeps_the_cold_tier(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "retain")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    mod = _handler()
    cold = _ColdEraser()
    monkeypatch.setattr(mod, "_cold_store", lambda: cold)
    with patch.object(mod, "publish_event", side_effect=lambda e: None):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert cold.deleted == []


def test_a_failed_cold_erasure_does_not_ack(audit_env, monkeypatch):
    """A tenant's rows that survive in S3 Tables must not be reported erased."""
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    mod = _handler()

    class _Down:
        def delete_where(self, **_kw):
            raise RuntimeError("athena down")

    monkeypatch.setattr(mod, "_cold_store", lambda: _Down())
    published = []
    with (
        patch.object(mod, "publish_event", side_effect=lambda e: published.append(e)),
        pytest.raises(RuntimeError),
    ):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert not any(getattr(e, "detail_type", "") == "TenantDataErased" for e in published)
