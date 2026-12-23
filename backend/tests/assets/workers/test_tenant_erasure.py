"""Assets tenant erasure: rows and Media Lake's own files go, the customer's buckets stay."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from shared_utilities import tenant_erasure

REGION = "us-east-1"
DERIVED = "ml-dev-derived"
DOWNLOADS = "ml-dev-downloads"
CONNECTOR_BUCKET = "customer-media-bucket"
ASSETS, REVIEW, JOBS = "assets", "duplicate-review", "download-jobs"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", ASSETS)
    monkeypatch.setenv("DUPLICATE_REVIEW_TABLE_NAME", REVIEW)
    monkeypatch.setenv("DOWNLOAD_JOBS_TABLE_NAME", JOBS)
    monkeypatch.setenv("DERIVED_BUCKET_NAME", DERIVED)
    monkeypatch.setenv("DOWNLOADS_BUCKET_NAME", DOWNLOADS)
    monkeypatch.setenv("ERASURE_QUEUE_URL", "https://sqs.example/assets-erasure")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


@pytest.fixture
def aws():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        for name in (ASSETS, REVIEW, JOBS):
            ddb.create_table(
                TableName=name,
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
        s3 = boto3.client("s3", region_name=REGION)
        for bucket in (DERIVED, DOWNLOADS, CONNECTOR_BUCKET):
            s3.create_bucket(Bucket=bucket)
        yield ddb, s3


@pytest.fixture
def acks(monkeypatch):
    sent: list = []
    monkeypatch.setattr(
        "shared_utilities.events.publish_event", lambda e, **_k: sent.append(e) or "id"
    )
    return sent


def _context(seconds: float = 300.0) -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "assets-tenant-erasure"
    ctx.aws_request_id = "req"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:111122223333:function:f"
    ctx.get_remaining_time_in_millis.return_value = int(seconds * 1000)
    return ctx


def _event(tenant: str, detail_type: str = "TenantDeletionRequested") -> dict:
    envelope = {
        "detail-type": detail_type,
        "source": "media-lake.tenants",
        "detail": {"tenant_id": tenant, "erasure_contract_version": "1"},
    }
    return {"Records": [{"messageId": "m-1", "body": json.dumps(envelope)}]}


def _seed(ddb, s3) -> None:
    assets, review, jobs = (ddb.Table(n) for n in (ASSETS, REVIEW, JOBS))
    for tenant in ("t-1", "t-10"):
        for i in range(3):
            pk = f"TENANT#{tenant}#ASSET#a{i}"
            for sk in ("META#CORE", "REP#rep-1", "SEQ", "REP#rep-1#LOC#1"):
                assets.put_item(Item={"PK": pk, "SK": sk})
            assets.put_item(Item={"PK": f"TENANT#{tenant}#LOCPTR#s3#s3://b/k{i}", "SK": "PTR"})
            assets.put_item(Item={"PK": f"TENANT#{tenant}#REP#{i}", "SK": "REPHIST"})
        review.put_item(Item={"PK": f"TENANT#{tenant}#REVIEW#c1", "SK": "CANDIDATE"})
        jobs.put_item(Item={"PK": f"TENANT#{tenant}#DLJOB#j1", "SK": "JOB"})
    assets.put_item(Item={"PK": "TENANT#t-1", "SK": "RESOURCE#assets#x"})
    for key in (
        "tenant/t-1/assets/a0/proxy.mp4",
        "tenant/t-1/display/a1/poster.jpg",
        "tenant/t-10/assets/a0/proxy.mp4",
    ):
        s3.put_object(Bucket=DERIVED, Key=key, Body=b"x")
    for key in ("tenants/t-1/downloads/j1/a.zip", "tenants/t-10/downloads/j1/a.zip"):
        s3.put_object(Bucket=DOWNLOADS, Key=key, Body=b"x")
    # A connector's bucket holds the customer's media, under a lookalike layout.
    s3.put_object(Bucket=CONNECTOR_BUCKET, Key="tenant/t-1/raw/clip.mov", Body=b"x")


def _is_t1(pk: str) -> bool:
    return pk == "TENANT#t-1" or pk.startswith("TENANT#t-1#")


def _pks(ddb, name: str) -> set[str]:
    return {i["PK"] for i in ddb.Table(name).scan()["Items"]}


def _keys(s3, bucket: str) -> set[str]:
    return {o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])}


def test_erases_the_tenants_rows_and_own_files_and_nothing_else(aws, acks) -> None:
    from workers.tenant_erasure.handler import handler

    ddb, s3 = aws
    _seed(ddb, s3)

    result = handler(_event("t-1"), _context())

    assert result == {"batchItemFailures": []}
    for name in (ASSETS, REVIEW, JOBS):
        assert not any(_is_t1(pk) for pk in _pks(ddb, name)), name
    # The neighbour whose id merely starts the same way keeps everything.
    assert any(pk.startswith("TENANT#t-10#ASSET#") for pk in _pks(ddb, ASSETS))
    assert "TENANT#t-10#REVIEW#c1" in _pks(ddb, REVIEW)
    assert "TENANT#t-10#DLJOB#j1" in _pks(ddb, JOBS)
    assert _keys(s3, DERIVED) == {"tenant/t-10/assets/a0/proxy.mp4"}
    assert _keys(s3, DOWNLOADS) == {"tenants/t-10/downloads/j1/a.zip"}
    # The customer's bucket is never listed, let alone deleted from.
    assert _keys(s3, CONNECTOR_BUCKET) == {"tenant/t-1/raw/clip.mov"}

    assert len(acks) == 1
    ack = acks[0]
    assert (ack.domain, ack.tenant_id) == ("assets", "t-1")
    # Per asset 4 rows, plus a pointer and a history row (3 assets), a root row, a review
    # candidate and a download job.
    assert ack.items_deleted == 3 * 6 + 1 + 1 + 1
    assert ack.objects_deleted == 3
    assert ack.erasure_contract_version == "1"
    assert (ack.source, ack.detail_type) == ("media-lake.assets", "TenantDataErased")


def test_a_lane_chunk_and_its_continuation_items_are_erased(aws, acks) -> None:
    """A dense chunk is stored as a base item plus continuation parts, and its history
    image the same way; all of them sit in the lane's own partition under the tenant."""
    from infra import keys
    from workers.tenant_erasure.handler import handler

    ddb, s3 = aws
    _seed(ddb, s3)
    assets = ddb.Table(ASSETS)
    for tenant in ("t-1", "t-10"):
        pk = keys.lane_pk(tenant, "a0", "appearances.people")
        for sk in (
            keys.sk_lane_state(),
            keys.sk_chunk(7),
            keys.sk_chunk_part(7, 1),
            keys.sk_chunk_part(7, 2),
            keys.sk_history(7, 2),
            keys.sk_history_part(7, 2, 1),
        ):
            assets.put_item(Item={"PK": pk, "SK": sk})

    assert handler(_event("t-1"), _context()) == {"batchItemFailures": []}
    left = {(i["PK"], i["SK"]) for i in assets.scan()["Items"]}
    assert not any(_is_t1(pk) for pk, _ in left)
    neighbour = keys.lane_pk("t-10", "a0", "appearances.people")
    assert (neighbour, keys.sk_chunk_part(7, 2)) in left


def test_redelivery_is_harmless(aws, acks) -> None:
    from workers.tenant_erasure.handler import handler

    ddb, s3 = aws
    _seed(ddb, s3)
    handler(_event("t-1"), _context())
    again = handler(_event("t-1"), _context())
    assert again == {"batchItemFailures": []}
    assert len(acks) == 2 and acks[1].items_deleted == 0 and acks[1].objects_deleted == 0


def test_default_tenant_and_other_events_erase_nothing(aws, acks) -> None:
    from workers.tenant_erasure.handler import handler

    ddb, s3 = aws
    _seed(ddb, s3)
    before = (_pks(ddb, ASSETS), _keys(s3, DERIVED))
    handler(_event("default"), _context())
    handler(_event("t-1", "TenantCreated"), _context())
    assert (_pks(ddb, ASSETS), _keys(s3, DERIVED)) == before
    assert acks == []


def test_a_bus_that_rejects_the_ack_fails_the_record(aws, monkeypatch) -> None:
    from workers.tenant_erasure.handler import handler

    ddb, s3 = aws
    _seed(ddb, s3)
    monkeypatch.setattr("shared_utilities.events.publish_event", lambda *_a, **_k: None)
    assert handler(_event("t-1"), _context()) == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_s3_refusing_a_delete_fails_the_record_and_withholds_the_ack(
    aws, acks, monkeypatch
) -> None:
    from workers.tenant_erasure import handler as mod

    ddb, s3 = aws
    _seed(ddb, s3)
    real = boto3.client

    class _Refusing:
        def __init__(self, client):
            self._c = client

        def __getattr__(self, name):
            return getattr(self._c, name)

        def delete_objects(self, **kwargs):
            return {"Errors": [{"Key": "tenant/t-1/assets/a0/proxy.mp4", "Code": "AccessDenied"}]}

    def _client(svc, *a, **k):
        client = real(svc, *a, **k)
        return _Refusing(client) if svc == "s3" else client

    monkeypatch.setattr(mod.boto3, "client", _client)
    assert mod.handler(_event("t-1"), _context()) == {
        "batchItemFailures": [{"itemIdentifier": "m-1"}]
    }
    assert acks == []


def test_out_of_time_continues_on_a_fresh_message_and_finishes(aws, acks, monkeypatch) -> None:
    from workers.tenant_erasure import handler as mod

    ddb, s3 = aws
    _seed(ddb, s3)
    queued: list = []
    monkeypatch.setattr(
        tenant_erasure, "requeue_message", lambda url, body, **_k: queued.append((url, body))
    )
    real = tenant_erasure.erase_tenant_rows
    monkeypatch.setattr(
        tenant_erasure, "erase_tenant_rows", lambda t, tid, **kw: real(t, tid, page_limit=4, **kw)
    )
    # Plenty of time for the files, then the clock runs short during the first table.
    ctx = _context()
    readings = iter([300.0] * 8 + [1.0] * 1000)
    ctx.get_remaining_time_in_millis.side_effect = lambda: int(next(readings) * 1000)

    assert mod.handler(_event("t-1"), ctx)["batchItemFailures"] == []
    assert acks == [] and len(queued) == 1
    assert queued[0][0] == "https://sqs.example/assets-erasure"

    # The continuation, with time to spare, finishes and acknowledges.
    mod.handler({"Records": [{"messageId": "m-2", "body": queued[0][1]}]}, _context())
    assert len(acks) == 1
    for name in (ASSETS, REVIEW, JOBS):
        assert not any(_is_t1(pk) for pk in _pks(ddb, name))
    assert _erasure_rows(ddb) == ["ERASED"]  # only the expiring tombstone


def test_the_erasing_marker_stands_from_before_the_first_delete_to_after_the_last(
    aws, acks, monkeypatch
) -> None:
    """An indexer racing the erasure reads this marker; it must outlive every row delete."""
    from infra.repositories import AssetRepository
    from workers.tenant_erasure import handler as mod

    ddb, s3 = aws
    _seed(ddb, s3)
    repo = AssetRepository(ASSETS)
    seen: list[bool] = []
    real_prefix = mod.erase_prefix
    monkeypatch.setattr(
        mod,
        "erase_prefix",
        lambda *a, **k: seen.append(repo.tenant_erasing("t-1")) or real_prefix(*a, **k),
    )
    real_rows = tenant_erasure.erase_tenant_rows

    def rows(table, tid, **kw):
        result = real_rows(table, tid, **kw)
        seen.append(repo.tenant_erasing("t-1"))  # still standing after each sweep
        return result

    monkeypatch.setattr(tenant_erasure, "erase_tenant_rows", rows)
    assert not repo.tenant_erasing("t-1")
    mod.handler(_event("t-1"), _context())
    assert seen and all(seen)
    assert not repo.tenant_erasing("t-1")  # removed once the closing pass is done
    assert not repo.tenant_erasing("t-10")  # another tenant is never marked


@pytest.mark.parametrize("bad", ["", "a/b"])
def test_refuses_a_tenant_id_that_would_reach_another_namespace(aws, bad) -> None:
    from workers.tenant_erasure.handler import _owned_prefixes

    with pytest.raises(ValueError):
        _owned_prefixes(bad)


def test_the_broad_prefix_guard() -> None:
    from workers.tenant_erasure.handler import erase_prefix

    with pytest.raises(ValueError):
        erase_prefix(MagicMock(), DERIVED, "tenant/", time_left=lambda: 300.0)
    with pytest.raises(ValueError):
        erase_prefix(MagicMock(), DERIVED, "", time_left=lambda: 300.0)


def test_a_sequence_row_written_behind_the_first_sweep_is_removed_before_the_ack(
    aws, acks, monkeypatch
) -> None:
    """An index event in flight allocates a SEQ row after the first sweep passed its asset."""
    from workers.tenant_erasure import handler as mod

    ddb, s3 = aws
    _seed(ddb, s3)
    real = mod.tenant_erasure.erase_tenant_rows
    late = {"done": False}

    def sweep(table, tenant_id, **kw):
        result = real(table, tenant_id, **kw)
        if table.name == ASSETS and result.complete and not late["done"]:
            late["done"] = True
            table.put_item(
                Item={"PK": "TENANT#t-1#ASSET#late", "SK": "SEQ", "entity_type": "asset_seq"}
            )
        return result

    monkeypatch.setattr(mod.tenant_erasure, "erase_tenant_rows", sweep)

    assert mod.handler(_event("t-1"), _context()) == {"batchItemFailures": []}

    assert late["done"]
    assert not any(_is_t1(pk) for pk in _pks(ddb, ASSETS))
    # The marker and checkpoints are gone too: nothing of the erasure is left behind.
    left = [i for i in ddb.Table(ASSETS).scan()["Items"] if i["PK"].startswith("TENANTERASURE#t-1")]
    assert [(i["SK"]) for i in left] == ["ERASED"]  # only the tombstone, which expires
    assert left[0]["purge_at"] > 0
    assert len(acks) == 1


def _erasure_rows(ddb) -> list[str]:
    return sorted(
        i["SK"] for i in ddb.Table(ASSETS).scan()["Items"] if i["PK"].startswith("TENANTERASURE#")
    )


def test_a_storage_root_written_behind_the_first_sweep_is_removed_before_the_ack(
    aws, acks, monkeypatch
) -> None:
    """A running sync's connector event writes the ROOT row after the first sweep passed."""
    from workers.tenant_erasure import handler as mod

    ddb, s3 = aws
    _seed(ddb, s3)
    real = mod.tenant_erasure.erase_tenant_rows
    late = {"done": False}

    def sweep(table, tenant_id, **kw):
        result = real(table, tenant_id, **kw)
        if table.name == ASSETS and result.complete and not late["done"]:
            late["done"] = True
            table.put_item(
                Item={"PK": "TENANT#t-1#ROOT#conn-1", "SK": "ROOT", "entity_type": "storage_root"}
            )
        return result

    monkeypatch.setattr(mod.tenant_erasure, "erase_tenant_rows", sweep)

    assert mod.handler(_event("t-1"), _context()) == {"batchItemFailures": []}

    assert late["done"]
    assert not any(_is_t1(pk) for pk in _pks(ddb, ASSETS))
    assert len(acks) == 1


def test_a_continuation_after_the_first_sweep_runs_only_the_closing_pass(
    aws, acks, monkeypatch
) -> None:
    from workers.tenant_erasure import handler as mod

    ddb, s3 = aws
    _seed(ddb, s3)
    real = mod.tenant_erasure.erase_tenant_rows
    seen: list[str] = []

    def sweep(table, tenant_id, **kw):
        seen.append(kw.get("checkpoint_sk", "SCAN") if table.name == ASSETS else table.name)
        if table.name == ASSETS and kw.get("checkpoint_sk"):
            # Out of time in the closing pass.
            kw["time_left"] = lambda: 0.0
            kw["page_limit"] = 1
        return real(table, tenant_id, **kw)

    monkeypatch.setattr(mod.tenant_erasure, "erase_tenant_rows", sweep)
    queued: list[str] = []
    monkeypatch.setattr(
        mod.tenant_erasure, "requeue_message", lambda url, body: queued.append(body)
    )
    ddb.Table(ASSETS).put_item(Item={"PK": "TENANT#t-1#ASSET#late", "SK": "SEQ"})

    mod.handler(_event("t-1"), _context())
    assert queued and acks == []

    seen.clear()
    monkeypatch.setattr(mod.tenant_erasure, "erase_tenant_rows", real)
    mod.handler(_event("t-1"), _context())
    assert len(acks) == 1
    assert _erasure_rows(ddb) == ["ERASED"]


def test_a_marker_write_that_collides_with_a_root_transaction_is_retried(monkeypatch):
    """Live, a tenant erased 1.4 s after its connector was created hit a TransactionConflict
    against the storage-root projection's transaction and waited 30 min for the SQS retry."""
    from botocore.exceptions import ClientError
    from workers.tenant_erasure import handler as mod

    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    table = MagicMock()
    conflict = ClientError({"Error": {"Code": "TransactionConflictException"}}, "PutItem")
    table.put_item.side_effect = [conflict, conflict, None]
    mod._put_marker(table, {"PK": "TENANTERASURE#t1", "SK": "ERASING"})
    assert table.put_item.call_count == 3


def test_another_marker_write_error_is_not_retried():
    from botocore.exceptions import ClientError
    from workers.tenant_erasure import handler as mod

    table = MagicMock()
    table.put_item.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException"}}, "PutItem"
    )
    with pytest.raises(ClientError):
        mod._put_marker(table, {"PK": "TENANTERASURE#t1", "SK": "ERASING"})
    assert table.put_item.call_count == 1
