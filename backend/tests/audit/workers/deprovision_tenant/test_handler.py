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


class FakeSearch:
    """Records the OpenSearch calls of an erase pass; nothing matches, nothing is kept."""

    instances: list = []

    def __init__(self):
        self.deleted_from: list[str] = []
        FakeSearch.instances.append(self)

    def delete_by_query(self, index, body, **_kw):
        self.deleted_from.append(index)
        return {"deleted": 0, "version_conflicts": 0, "failures": []}

    def count(self, index, body):
        return {"count": 0}

    def search(self, index, body, **_kw):
        return {"hits": {"hits": []}}


def _handler():
    import importlib

    mod = importlib.import_module("workers.deprovision_tenant.handler")
    importlib.reload(mod)
    mod._search_client = lambda: FakeSearch()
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
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"):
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
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"):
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
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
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
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"):
        # `entities` joined the expected set with tenant-face-indexes: the tenant's
        # Rekognition face indexes are account-level biometric resources the
        # partition delete cannot reach, so they need their own subscriber and ack.
        # `agents` joined with the Agent Fabric, `templates` with its own
        # subscriber, `me` when the Me service got its own table and erasure worker,
        # `pipeline-state` with the pipeline state store's erasure worker, and `indexes`
        # with the per-tenant content indexes, and `authz-projection` with Auth's
        # projection of other domains' access facts. `assets`, `connectors` and
        # `notifications` joined with their own erasure workers (rows, runtime resources,
        # files).
        for domain in [
            "tenants",
            "users",
            "teams",
            "collections",
            "entities",
            "agents",
            "templates",
            "me",
            "pipeline-state",
            "indexes",
            "authz-projection",
            "search-saved-matches",
            "assets",
            "connectors",
            "notifications",
            "permissions",
            "config",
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

    def delete_where(self, *, column, value, keep=None):
        self.deleted.append((column, value))

    def select(self, **_kw):
        return []

    def merge_batch(self, rows):
        raise AssertionError("nothing kept, nothing to rewrite")


def test_erase_mode_also_erases_the_cold_tier(audit_env, monkeypatch):
    """Decided 2026-11-07 (D): the S3 Tables copy follows the erasure policy."""
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    mod = _handler()
    cold = _ColdEraser()
    monkeypatch.setattr(mod, "_cold_store", lambda: cold)
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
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
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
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
        patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"),
        pytest.raises(RuntimeError),
    ):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert not any(getattr(e, "detail_type", "") == "TenantDataErased" for e in published)


def _put(table, tenant, event_id, detail_type, detail):
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant}",
            "SK": f"AUDIT#{event_id}",
            "tenant_id": tenant,
            "event_id": event_id,
            "detail_type": detail_type,
            "detail": detail,
        }
    )


def _rows(table, tenant):
    return {
        r["event_id"]: r
        for r in table.query(
            KeyConditionExpression="PK = :pk", ExpressionAttributeValues={":pk": f"TENANT#{tenant}"}
        )["Items"]
    }


def test_erasure_events_are_kept_with_personal_fields_blanked(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    t = "t-doomed"
    _put(audit_env, t, "other", "UserCreated", {"email": "a@example.com", "name": "Ann"})
    _put(
        audit_env,
        t,
        "req",
        "TenantDeletionRequested",
        {
            "tenant_id": t,
            "tenant_generation": 2,
            "requested_by": "ann@example.com",
            "tenant_name": "Acme",
            "admin_email": "boss@example.com",
        },
    )
    _put(
        audit_env,
        t,
        "ack",
        "TenantDataErased",
        {
            "tenant_id": t,
            "domain": "users",
            "action": "erased",
            "performed_by": "system:users-erasure",
            "counts": {"users": 4, "note": "Ann"},
            "user_name": "Ann Lee",
        },
    )
    _put(audit_env, "t-keep", "k", "UserCreated", {"email": "keep@example.com"})
    mod = _handler()
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        mod.handler({"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": t}}, _CTX)

    rows = _rows(audit_env, t)
    assert set(rows) == {"req", "ack"}
    assert rows["req"]["detail"] == {"tenant_id": t, "tenant_generation": 2, "requested_by": ""}
    assert rows["ack"]["detail"] == {
        "tenant_id": t,
        "domain": "users",
        "action": "erased",
        "performed_by": "system:users-erasure",
        "counts": {"users": 4},
    }
    assert _rows(audit_env, "t-keep")["k"]["detail"] == {"email": "keep@example.com"}


def test_a_rerun_after_the_wipe_changes_nothing(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    _put(audit_env, "t-doomed", "req", "TenantDeletionRequested", {"requested_by": "x@y.z"})
    mod = _handler()
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        for _ in range(2):
            mod.handler(
                {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}},
                _CTX,
            )
    assert _rows(audit_env, "t-doomed")["req"]["detail"] == {"requested_by": ""}


def test_the_cold_copy_spares_and_blanks_the_erasure_events(audit_env, monkeypatch):
    import json

    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    mod = _handler()

    class _Cold:
        def __init__(self):
            self.deleted, self.merged = [], []

        def delete_where(self, **kw):
            self.deleted.append(kw)

        def select(self, **kw):
            assert kw["equals"] == {"tenant_id": "t-doomed"}
            return [
                {
                    "tenant_id": "t-doomed",
                    "event_id": "req",
                    "detail": json.dumps({"requested_by": "a@b.c", "tenant_id": "t-doomed"}),
                }
            ]

        def merge_batch(self, rows):
            self.merged += rows

    cold = _Cold()
    monkeypatch.setattr(mod, "_cold_store", lambda: cold)
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert cold.deleted == [
        {
            "column": "tenant_id",
            "value": "t-doomed",
            "keep": (
                "detail_type",
                (
                    "TenantDeleted",
                    "TenantDeletionRequested",
                    "TenantDataErased",
                    "TenantErasureVerified",
                ),
            ),
        }
    ]
    assert [json.loads(r["detail"]) for r in cold.merged] == [
        {"requested_by": "", "tenant_id": "t-doomed"}
    ]


def test_the_erasure_marker_is_written_before_anything_is_deleted(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    _seed_audit_rows(audit_env, "t-doomed", 1)
    mod = _handler()
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert audit_env.get_item(Key={"PK": "ERASURE#t-doomed", "SK": "STARTED"}).get("Item")


def test_retain_mode_writes_no_marker(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "retain")
    mod = _handler()
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-keep"}}, _CTX
        )
    assert "Item" not in audit_env.get_item(Key={"PK": "ERASURE#t-keep", "SK": "STARTED"})


def test_verification_runs_one_more_erase_pass_before_it_is_published(audit_env, monkeypatch):
    """Rows written while the domains erased are removed once every domain has acked."""
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    mod = _handler()
    cold = _ColdEraser()
    monkeypatch.setattr(mod, "_cold_store", lambda: cold)
    monkeypatch.setattr(
        mod,
        "verify_erasure",
        lambda t, a: SimpleNamespace(verified=True, acked_domains=tuple(a), missing_domains=()),
    )
    # A late hot row, as a writer that read no marker would leave it.
    audit_env.put_item(Item={"PK": "TENANT#t9", "SK": "AUDIT#late", "detail_type": "UserDeleted"})
    order = []
    with patch.object(
        mod, "publish_event", side_effect=lambda e: order.append("publish") or "evt-1"
    ):
        mod.handler(
            {"detail-type": "TenantDataErased", "detail": {"tenant_id": "t9", "domain": "audit"}},
            _CTX,
        )
    left = audit_env.query(
        KeyConditionExpression="PK = :pk", ExpressionAttributeValues={":pk": "TENANT#t9"}
    )["Items"]
    assert left == []
    assert cold.deleted == [("tenant_id", "t9")]
    assert order == ["publish"]


def test_retain_mode_does_not_erase_when_verified(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "retain")
    mod = _handler()
    monkeypatch.setattr(
        mod,
        "verify_erasure",
        lambda t, a: SimpleNamespace(verified=True, acked_domains=tuple(a), missing_domains=()),
    )
    audit_env.put_item(Item={"PK": "TENANT#t9", "SK": "AUDIT#a", "detail_type": "UserDeleted"})
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        mod.handler(
            {"detail-type": "TenantDataErased", "detail": {"tenant_id": "t9", "domain": "audit"}},
            _CTX,
        )
    assert audit_env.get_item(Key={"PK": "TENANT#t9", "SK": "AUDIT#a"}).get("Item")


def _deletion_event(tenant="t-doomed"):
    return {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": tenant}}


def test_erase_mode_erases_the_search_indexes_in_the_first_pass(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    mod = _handler()
    calls = []
    monkeypatch.setattr(
        mod, "erase_tenant_search_documents", lambda client, tenant: calls.append(tenant) or 4
    )
    published = []
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"):
        mod.handler(_deletion_event(), _CTX)
    assert calls == ["t-doomed"]
    assert published[0].records_deleted == 4


def test_retain_mode_leaves_the_search_indexes(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "retain")
    mod = _handler()
    monkeypatch.setattr(
        mod,
        "erase_tenant_search_documents",
        lambda *_a: (_ for _ in ()).throw(AssertionError("retain must not erase")),
    )
    with patch.object(mod, "publish_event", side_effect=lambda e: "evt-1"):
        mod.handler(_deletion_event(), _CTX)


def test_a_failed_search_erasure_does_not_ack(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    mod = _handler()

    def _boom(*_a):
        raise RuntimeError("opensearch down")

    monkeypatch.setattr(mod, "erase_tenant_search_documents", _boom)
    published = []
    with (
        patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"),
        pytest.raises(RuntimeError),
    ):
        mod.handler(_deletion_event(), _CTX)
    assert published == []


def test_verification_runs_the_search_erasure_again_before_it_is_published(audit_env, monkeypatch):
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    mod = _handler()
    order = []
    monkeypatch.setattr(
        mod, "erase_tenant_search_documents", lambda client, tenant: order.append("erase") or 0
    )
    from domain.erasure_verification import EXPECTED_ERASURE_DOMAINS

    with patch.object(
        mod, "publish_event", side_effect=lambda e: order.append(e.detail_type) or "evt-1"
    ):
        for domain in sorted(EXPECTED_ERASURE_DOMAINS):
            mod.handler(
                {
                    "detail-type": "TenantDataErased",
                    "detail": {"tenant_id": "t-doomed", "domain": domain},
                },
                _CTX,
            )
    assert order == ["erase", "TenantErasureVerified"]


def test_an_ack_the_bus_does_not_accept_fails_the_invocation(audit_env, monkeypatch):
    """A lost ack must raise so Lambda retries and the failure destination keeps the event."""
    from shared_utilities.tenant_erasure import AckNotPublishedError

    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    mod = _handler()

    with patch.object(mod, "publish_event", return_value=None), pytest.raises(AckNotPublishedError):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )


def test_erase_mode_also_deletes_the_tenants_export_files(audit_env, monkeypatch):
    """Export files are snapshots of the same data; the S3 lifecycle rule would
    delete them within 7 days, but the erasure contract does not wait."""
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.setenv("ACTIVITY_EXPORTS_BUCKET", "test-exports-bucket")
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="test-exports-bucket")
    s3.put_object(
        Bucket="test-exports-bucket", Key="activity-exports/t-doomed/job-1.csv", Body=b"x"
    )
    s3.put_object(
        Bucket="test-exports-bucket", Key="activity-exports/t-doomed/job-2.ndjson", Body=b"x"
    )
    s3.put_object(Bucket="test-exports-bucket", Key="activity-exports/t-keep/job-3.csv", Body=b"x")
    mod = _handler()

    with patch.object(mod, "publish_event", return_value="evt-1"):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )

    keys = {
        obj["Key"] for obj in s3.list_objects_v2(Bucket="test-exports-bucket").get("Contents", [])
    }
    assert keys == {"activity-exports/t-keep/job-3.csv"}


def test_export_erasure_is_a_noop_when_the_bucket_is_not_wired(audit_env, monkeypatch):
    """ACTIVITY_EXPORTS_BUCKET unset means no export was ever written; the pass
    must not raise (and must still ack)."""
    monkeypatch.setenv("AUDIT_ERASURE_MODE", "erase")
    monkeypatch.delenv("ACTIVITY_EXPORTS_BUCKET", raising=False)
    mod = _handler()

    published = []
    with patch.object(mod, "publish_event", side_effect=lambda e: published.append(e) or "evt-1"):
        mod.handler(
            {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "t-doomed"}}, _CTX
        )
    assert any(getattr(e, "detail_type", "") == "TenantDataErased" for e in published)
