"""Moto-backed tests for asset-scope metadata versioning rows.

Covers MetaVersion write-once immutability, numeric ordering, alias upsert +
targeted repoint, and the get_asset_tree exclusion of META#NS# rows.
"""

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"


def _create_table(ddb):
    return ddb.create_table(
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


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


def _version(n, value=None, origin="write"):
    return {
        "version": n,
        "value": value or {"n": n},
        "origin": origin,
        "created_by": "u1",
        "created_at": f"2026-07-15T00:00:0{min(n, 9)}Z",
    }


# ---------------------------------------------------------------------------
# MetaVersion records
# ---------------------------------------------------------------------------


def test_meta_version_round_trip(repo):
    repo.put_meta_version("t1", "a1", "dc", _version(1, {"title": "x"}))

    got = repo.get_meta_version("t1", "a1", "dc", 1)
    assert got["value"] == {"title": "x"}
    assert got["entity_type"] == "meta_version"
    assert got["namespace"] == "dc"
    assert "PK" not in got and "SK" not in got


def test_meta_version_is_write_once(repo):
    repo.put_meta_version("t1", "a1", "dc", _version(1))

    with pytest.raises(ValueError, match="Conflict"):
        repo.put_meta_version("t1", "a1", "dc", _version(1, {"other": True}))

    # original record untouched
    assert repo.get_meta_version("t1", "a1", "dc", 1)["value"] == {"n": 1}


def test_meta_version_if_exists_ok_skips_silently(repo):
    """Migration re-entrancy: a repeated VERSION#1 materialization is a no-op."""
    repo.put_meta_version("t1", "a1", "dc", _version(1, {"flat": True}, origin="migration"))
    repo.put_meta_version(
        "t1", "a1", "dc", _version(1, {"different": True}, origin="migration"), if_exists_ok=True
    )

    assert repo.get_meta_version("t1", "a1", "dc", 1)["value"] == {"flat": True}


def test_list_meta_versions_sorts_numerically_past_nine(repo):
    for n in (1, 2, 10):
        repo.put_meta_version("t1", "a1", "dc", _version(n))

    versions = [int(v["version"]) for v in repo.list_meta_versions("t1", "a1", "dc")]
    assert versions == [1, 2, 10]  # lexical SK order would give 1, 10, 2


def test_list_meta_versions_scoped_to_namespace(repo):
    repo.put_meta_version("t1", "a1", "dc", _version(1))
    repo.put_meta_version("t1", "a1", "technical", _version(1))

    assert len(repo.list_meta_versions("t1", "a1", "dc")) == 1
    assert repo.list_meta_versions("t1", "a1", "dc")[0]["namespace"] == "dc"


# ---------------------------------------------------------------------------
# Alias map
# ---------------------------------------------------------------------------


def test_alias_upsert_creates_row_on_first_repoint(repo):
    assert repo.get_meta_alias("t1", "a1", "dc") is None

    repo.update_meta_alias("t1", "a1", "dc", {"production": 1, "latest": 1})

    alias = repo.get_meta_alias("t1", "a1", "dc")
    assert alias["production"] == 1
    assert alias["latest"] == 1
    assert alias["entity_type"] == "meta_alias"
    assert alias["namespace"] == "dc"


def test_alias_repoint_preserves_untouched_aliases(repo):
    repo.update_meta_alias("t1", "a1", "dc", {"production": 1, "candidate": 2, "latest": 2})

    repo.update_meta_alias("t1", "a1", "dc", {"production": 3, "latest": 3})

    alias = repo.get_meta_alias("t1", "a1", "dc")
    assert alias["production"] == 3
    assert alias["candidate"] == 2  # targeted SET — candidate survives
    assert alias["latest"] == 3


def test_list_meta_aliases_returns_only_alias_rows_across_namespaces(repo):
    repo.put_meta_version("t1", "a1", "dc", _version(1))
    repo.put_meta_version("t1", "a1", "technical", _version(1))
    repo.update_meta_alias("t1", "a1", "dc", {"production": 1, "latest": 1})
    repo.update_meta_alias("t1", "a1", "technical", {"production": 1, "latest": 1})

    aliases = repo.list_meta_aliases("t1", "a1")

    assert {a["namespace"] for a in aliases} == {"dc", "technical"}
    assert all(a["entity_type"] == "meta_alias" for a in aliases)
    assert all("PK" not in a and "SK" not in a for a in aliases)


def test_list_meta_aliases_empty_when_unversioned(repo):
    repo.put_meta_core("t1", "a1", {"asset_id": "a1", "title": "T"})
    assert repo.list_meta_aliases("t1", "a1") == []


def test_alias_none_value_removes_attribute(repo):
    repo.update_meta_alias("t1", "a1", "dc", {"production": 1, "candidate": 2, "latest": 2})

    repo.update_meta_alias("t1", "a1", "dc", {"candidate": None})

    alias = repo.get_meta_alias("t1", "a1", "dc")
    assert "candidate" not in alias
    assert alias["production"] == 1


# ---------------------------------------------------------------------------
# get_asset_tree exclusion (the GET /assets/{id} hazard)
# ---------------------------------------------------------------------------


def test_get_asset_tree_excludes_meta_version_and_alias_rows(repo):
    repo.put_meta_core("t1", "a1", {"asset_id": "a1", "title": "T"})
    repo.put_representation(
        "t1", "a1", {"representation_id": "r1", "purposes": ["master"], "structure": "single_file"}
    )
    repo.put_meta_version("t1", "a1", "dc", _version(1))
    repo.put_meta_version("t1", "a1", "dc", _version(2))
    repo.update_meta_alias("t1", "a1", "dc", {"production": 2, "latest": 2})

    rows = repo.get_asset_tree("t1", "a1")

    entity_types = {r.get("entity_type") for r in rows}
    assert "meta_version" not in entity_types
    assert "meta_alias" not in entity_types
    # the real tree rows still come back
    assert "asset_core" in entity_types
    assert "representation" in entity_types
    assert len(rows) == 2
