"""A representation written before version ids gets its first version, once.

Found re-running VoD assets after the third main sync: every representation registered
before opaque version ids had no ``current_version_id`` and no version rows, so the
trigger pinned ``versionId: ""`` and presign-url 2.0.0 refused the run. The backfill
adopts a first version through the domain and must leave versioned representations
alone.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"


@pytest.fixture
def table_and_repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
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
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield table, AssetRepository(TABLE)


def _legacy(table, rep_id: str = "rep-1") -> None:
    """The rows a pre-version-id registration left: META with an integer version, a
    component and its location."""
    pk = "TENANT#t1#ASSET#a1"
    table.put_item(
        Item={
            "PK": pk,
            "SK": f"REP#{rep_id}#META",
            "entity_type": "representation",
            "tenant_id": "t1",
            "asset_id": "a1",
            "representation_id": rep_id,
            "purposes": ["analysis_audio"],
            "structure": "single_file",
            "status": "active",
            "content_hash": "h-1",
            "version": 3,
        }
    )
    table.put_item(
        Item={
            "PK": pk,
            "SK": f"REP#{rep_id}#COMP#comp-1",
            "entity_type": "component",
            "component_id": "comp-1",
            "role": "primary",
            "kind": "audio",
            "format": "wav",
            "content_hash": "h-1",
        }
    )
    table.put_item(
        Item={
            "PK": pk,
            "SK": f"REP#{rep_id}#COMP#comp-1#LOC#loc-1",
            "entity_type": "location",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "provider": "s3",
            "uri": "s3://bucket/a1/audio.wav",
            "key": "a1/audio.wav",
            "storage_status": "available",
        }
    )


def test_a_legacy_representation_gets_a_current_version(table_and_repo):
    from domain.versions import adopt_unversioned_representation

    table, repo = table_and_repo
    _legacy(table)

    version_id = adopt_unversioned_representation(
        repo, tenant_id="t1", asset_id="a1", rep_id="rep-1"
    )

    assert version_id
    meta = repo.get_representation("t1", "a1", "rep-1")
    assert meta["current_version_id"] == version_id
    assert int(meta["versions_rev"]) == 1
    assert meta["version_summary"]["version_count"] == 1
    rows = repo.list_representation_versions("t1", "a1", "rep-1")
    assert [r["version_id"] for r in rows] == [version_id]
    row = rows[0]
    assert "version" not in row
    assert row["content_hash"] == "h-1"
    assert row["components"][0]["component_id"] == "comp-1"
    assert row["component_locations"][0]["uri"] == "s3://bucket/a1/audio.wav"


def test_running_it_twice_writes_one_version(table_and_repo):
    from domain.versions import adopt_unversioned_representation

    table, repo = table_and_repo
    _legacy(table)

    first = adopt_unversioned_representation(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1")
    second = adopt_unversioned_representation(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1")

    assert first and second is None
    assert len(repo.list_representation_versions("t1", "a1", "rep-1")) == 1


def test_a_version_that_lands_first_wins(table_and_repo):
    """The write is conditioned on META naming no current version."""
    table, repo = table_and_repo
    _legacy(table)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "01REGISTERED"})

    written = repo.adopt_first_version(
        "t1", "a1", "rep-1", {"version_id": "01BACKFILL", "order_key": "2026#"}
    )

    assert written is False
    assert repo.get_representation("t1", "a1", "rep-1")["current_version_id"] == "01REGISTERED"
    assert repo.list_representation_versions("t1", "a1", "rep-1") == []


def test_the_sweep_adopts_only_unversioned_metas(table_and_repo, capsys):
    from migration.backfill_representation_versions import run

    table, repo = table_and_repo
    _legacy(table, "rep-1")
    _legacy(table, "rep-2")
    repo.update_representation("t1", "a1", "rep-2", {"current_version_id": "01ALREADY"})

    assert run(TABLE, dry_run=True, region="us-east-1") == {
        "found": 1,
        "adopted": 0,
        "skipped": 0,
        "failed": 0,
    }
    assert "would adopt t1/a1/rep-1" in capsys.readouterr().out
    assert repo.get_representation("t1", "a1", "rep-1").get("current_version_id") is None

    assert run(TABLE, dry_run=False, region="us-east-1")["adopted"] == 1
    assert repo.get_representation("t1", "a1", "rep-1")["current_version_id"]
    assert repo.get_representation("t1", "a1", "rep-2")["current_version_id"] == "01ALREADY"
    assert run(TABLE, dry_run=False, region="us-east-1")["found"] == 0


def test_source_renditions_are_left_alone(table_and_repo):
    """A rendition's rows belong to the connector's snapshot writes, which keep no
    version history; a version adopted under them would be orphaned by the next one."""
    from domain.versions import adopt_unversioned_representation
    from migration.backfill_representation_versions import run

    table, repo = table_and_repo
    _legacy(table, "rep-rend-0123456789abcdef0123")
    _legacy(table, "rep-observed")
    repo.update_representation("t1", "a1", "rep-observed", {"source_rendition": {"label": "HD"}})

    assert run(TABLE, dry_run=False, region="us-east-1") == {
        "found": 1,
        "adopted": 0,
        "skipped": 1,
        "failed": 0,
    }
    assert (
        adopt_unversioned_representation(
            repo, tenant_id="t1", asset_id="a1", rep_id="rep-rend-0123456789abcdef0123"
        )
        is None
    )
    assert repo.list_representation_versions("t1", "a1", "rep-rend-0123456789abcdef0123") == []
    assert repo.list_representation_versions("t1", "a1", "rep-observed") == []


@pytest.mark.parametrize(
    ("pk", "sk", "expected"),
    [
        ("TENANT#t1#ASSET#a1", "REP#rep-1#META", ("t1", "a1", "rep-1")),
        ("TENANT#t1#ASSET#a1", "REP#rep-1#COMP#c1", None),
        ("TENANT#t1#ASSET#a1#REPHIST", "REP#rep-1#META", None),
        ("SCHEMA#x", "REP#rep-1#META", None),
    ],
)
def test_only_representation_meta_keys_parse(pk, sk, expected):
    from migration.backfill_representation_versions import parse_meta_key

    assert parse_meta_key(pk, sk) == expected
