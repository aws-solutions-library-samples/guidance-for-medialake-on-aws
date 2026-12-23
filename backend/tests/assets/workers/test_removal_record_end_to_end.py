"""A real remove, end to end, on moto DynamoDB and S3: the record is the only proof.

The remove commits the representation's META delete, its ``RepresentationRemoved`` event and
its removal record (``REPREMOVED#<rep>#<rev>``) in one transaction. The trash purge worker
deletes only what the record of the message's ``rev`` lists, then that record. One record per
committed remove: a second remove of the same id writes its own and never overwrites one.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from tests.assets.api.routes.test_remove_representation import _MANAGED, _put_rep

TABLE = "test-assets-table"
T = "tenant-1"
BUCKET = "derived-bucket"
PREFIX = f"tenant/{T}/assets/a1/"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    monkeypatch.setenv("DERIVED_BUCKET_NAME", BUCKET)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")
    with mock_aws():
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
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        import infra.repositories as repo_mod
        import workers.trash_purge.handler as h

        repo_mod._dynamodb = None
        h._s3 = None
        from infra.repositories import AssetRepository

        repo = AssetRepository(TABLE)
        repo._table.put_item(
            Item={
                "PK": f"TENANT#{T}#ASSET#a1",
                "SK": "META#CORE",
                "entity_type": "asset_core",
                "asset_id": "a1",
                "tenant_id": T,
                "status": "active",
                "rev": 4,
            }
        )
        _put_rep(repo, "a1", "rep-src", ["source/original"], [(_MANAGED, PREFIX + "source.mxf")])
        _put_rep(
            repo,
            "a1",
            "rep-proxy",
            ["proxy/editing"],
            [(_MANAGED, PREFIX + "proxy.mp4"), (_MANAGED, PREFIX + "proxy.m4a")],
        )
        for key in ("source.mxf", "proxy.mp4", "proxy.m4a", "unregistered.mp4"):
            s3.put_object(Bucket=BUCKET, Key=PREFIX + key, Body=b"x")
        with patch.object(h, "_repository", repo):
            yield repo, s3


def _keys(s3):
    return {o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents") or []}


_REAL = object()


def _message(event, message_id="m-1", rev=_REAL):
    body = {
        "detail-type": "RepresentationRemoved",
        "source": "media-lake.assets",
        "detail": {
            "tenant_id": event.tenant_id,
            "asset_id": event.asset_id,
            "representation_id": event.representation_id,
            "rev": event.rev if rev is _REAL else rev,
        },
    }
    return {"eventSource": "aws:sqs", "messageId": message_id, "body": json.dumps(body)}


def _rev(repo):
    return int(repo.find_meta_core(T, "a1")["rev"])


def _remove(repo, conflicts=0):
    from domain.lifecycle import RevisionConflict
    from domain.representation_removal import remove_representation

    real, calls = repo.apply_lifecycle, {"n": 0}

    def _maybe_conflict(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= conflicts:
            raise RevisionConflict("a1", kwargs.get("expected_rev"))
        return real(*args, **kwargs)

    rev = _rev(repo)
    with patch.object(repo, "apply_lifecycle", side_effect=_maybe_conflict):
        for _ in range(conflicts):
            with pytest.raises(RevisionConflict):
                remove_representation(repo, T, "a1", "rep-proxy", "u1", expected_rev=rev)
        return remove_representation(repo, T, "a1", "rep-proxy", "u1", expected_rev=rev)


def _register_again(repo, s3, *names):
    """The same representation id comes back with new files (ids can repeat)."""
    _put_rep(repo, "a1", "rep-proxy", ["proxy/editing"], [(_MANAGED, PREFIX + n) for n in names])
    for n in names:
        s3.put_object(Bucket=BUCKET, Key=PREFIX + n, Body=b"x")


def _records(repo):
    rows = repo.read_asset_partition(T, "a1")
    return sorted(r["rev"] for r in rows if r.get("entity_type") == "representation_removal")


def _run(lambda_context, *messages):
    from workers.trash_purge.handler import handler

    return handler({"Records": list(messages)}, lambda_context)


@pytest.mark.parametrize("conflicts", [0, 2], ids=["first-try", "two-conflicts-first"])
def test_a_real_remove_deletes_exactly_its_files_then_its_record(env, lambda_context, conflicts):
    repo, s3 = env
    removal = _remove(repo, conflicts)
    rev = removal.events[0].rev
    assert repo.get_representation_removal(T, "a1", "rep-proxy", rev)["managed_files"] == [
        f"s3://{BUCKET}/{PREFIX}proxy.m4a",
        f"s3://{BUCKET}/{PREFIX}proxy.mp4",
    ]
    message = _message(removal.events[0])
    assert _run(lambda_context, message) == {"batchItemFailures": []}
    assert _keys(s3) == {PREFIX + "source.mxf", PREFIX + "unregistered.mp4"}
    assert _records(repo) == []

    # A second delivery after success: nothing deleted, nothing raised.
    s3.put_object(Bucket=BUCKET, Key=PREFIX + "proxy.mp4", Body=b"x")  # same key, new file
    assert _run(lambda_context, message) == {"batchItemFailures": []}
    assert PREFIX + "proxy.mp4" in _keys(s3)


@pytest.mark.parametrize("order", ["first-then-second", "second-then-first"])
def test_two_removes_of_one_id_before_any_message_delete_both_file_sets(env, lambda_context, order):
    repo, s3 = env
    first = _remove(repo).events[0]
    _register_again(repo, s3, "v2.mp4")
    second = _remove(repo).events[0]
    assert first.rev != second.rev
    assert _records(repo) == [first.rev, second.rev]  # neither overwrote the other

    messages = [_message(first, "m-1"), _message(second, "m-2")]
    if order == "second-then-first":
        messages.reverse()
    for message in messages:
        assert _run(lambda_context, message) == {"batchItemFailures": []}
    assert _keys(s3) == {PREFIX + "source.mxf", PREFIX + "unregistered.mp4"}
    assert _records(repo) == []


def test_a_first_message_while_the_id_is_live_again_dead_letters_and_keeps_its_record(
    env, lambda_context
):
    repo, s3 = env
    first = _remove(repo).events[0]
    _register_again(repo, s3, "v2.mp4")
    # The first message arrives while rep-proxy exists again: refused, record kept.
    assert _run(lambda_context, _message(first, "m-1")) == {
        "batchItemFailures": [{"itemIdentifier": "m-1"}]
    }
    assert _records(repo) == [first.rev]
    # The second remove writes its own record, and its message runs.
    second = _remove(repo).events[0]
    assert _records(repo) == [first.rev, second.rev]
    assert _run(lambda_context, _message(second, "m-2")) == {"batchItemFailures": []}
    assert PREFIX + "v2.mp4" not in _keys(s3)
    assert _records(repo) == [first.rev]
    # The redelivered first message now finishes its own files.
    assert _run(lambda_context, _message(first, "m-1")) == {"batchItemFailures": []}
    assert _keys(s3) == {PREFIX + "source.mxf", PREFIX + "unregistered.mp4"}
    assert _records(repo) == []


@pytest.mark.parametrize("rev", [1, 99, 0, -3, "5", None, True], ids=str)
def test_a_forged_rev_picks_no_record(env, lambda_context, rev):
    repo, s3 = env
    real = _remove(repo).events[0]
    result = _run(lambda_context, _message(real, "m-x", rev=rev))
    assert _keys(s3) >= {PREFIX + "proxy.mp4", PREFIX + "proxy.m4a"}  # nothing deleted
    assert _records(repo) == [real.rev]
    usable = isinstance(rev, int) and not isinstance(rev, bool) and rev >= 1
    expected = [] if usable else [{"itemIdentifier": "m-x"}]
    assert result == {"batchItemFailures": expected}


def test_the_asset_purge_sweeps_every_record(env):
    from workers.trash_purge.handler import _remove_outside_partition

    repo, s3 = env
    _remove(repo)
    _register_again(repo, s3, "v2.mp4")
    _remove(repo)
    assert len(_records(repo)) == 2
    # Neither message ran; the asset is then purged: both records' files go with it.
    _remove_outside_partition(T, "a1")
    assert _keys(s3) & {PREFIX + "proxy.mp4", PREFIX + "proxy.m4a", PREFIX + "v2.mp4"} == set()
    assert PREFIX + "unregistered.mp4" in _keys(s3)
