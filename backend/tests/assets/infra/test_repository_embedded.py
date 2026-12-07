"""Moto-backed tests for embedded standards-block storage."""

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


def _meta(standard, version=1, parts=1, count=2):
    return {
        "standard": standard,
        "version": version,
        "field_count": count,
        "parts": parts,
        "extracted_at": "2026-07-15T00:00:00Z",
        "created_by_run_id": "exec-1",
    }


def _part(standard, part, fields, version=1):
    return {"standard": standard, "version": version, "part": part, "fields": fields}


def test_block_round_trip_reassembles_parts_numerically(repo):
    # 11 parts so P10 vs P2 lexical ordering would corrupt reassembly
    parts = [_part("makernotes", i, [{"path": f"F{i}", "value": str(i)}]) for i in range(11)]

    committed = repo.put_embedded_block(
        "t1", "a1", "rep1", 1, _meta("makernotes", parts=11, count=11), parts
    )

    assert committed is True
    block = repo.get_embedded_block("t1", "a1", "rep1", 1, "makernotes")
    assert block["field_count"] == 11
    assert [f["path"] for f in block["fields"]] == [f"F{i}" for i in range(11)]
    assert "PK" not in block


def test_extraction_immutability_re_put_skips_and_preserves(repo):
    repo.put_embedded_block(
        "t1",
        "a1",
        "rep1",
        1,
        _meta("exif", count=1),
        [_part("exif", 0, [{"path": "A", "value": "1"}])],
    )

    committed = repo.put_embedded_block(
        "t1",
        "a1",
        "rep1",
        1,
        _meta("exif", count=1),
        [_part("exif", 0, [{"path": "A", "value": "DIFFERENT"}])],
    )

    assert committed is False
    block = repo.get_embedded_block("t1", "a1", "rep1", 1, "exif")
    # NOTE: part rows are overwritten pre-meta-check by design (identical
    # content on legit re-runs); the META row — count/provenance — is the
    # immutable commit marker.
    assert block["extracted_at"] == "2026-07-15T00:00:00Z"


def test_metas_listing_excludes_parts_and_other_versions(repo):
    repo.put_embedded_block(
        "t1", "a1", "rep1", 1, _meta("exif"), [_part("exif", 0, [{"path": "A", "value": "1"}])]
    )
    repo.put_embedded_block(
        "t1", "a1", "rep1", 1, _meta("iptc"), [_part("iptc", 0, [{"path": "B", "value": "2"}])]
    )
    repo.put_embedded_block(
        "t1",
        "a1",
        "rep1",
        2,
        _meta("exif", version=2),
        [_part("exif", 0, [{"path": "A", "value": "9"}], version=2)],
    )

    metas = repo.list_embedded_block_metas("t1", "a1", "rep1", 1)

    assert [m["standard"] for m in metas] == ["exif", "iptc"]  # sorted, v1 only
    assert all("fields" not in m for m in metas)  # meta rows never carry fields


def test_version_prefix_is_hash_terminated(repo):
    """v1 listing must not pick up v12 blocks (EMB#1# vs EMB#12#…)."""
    repo.put_embedded_block("t1", "a1", "rep1", 1, _meta("exif"), [])
    repo.put_embedded_block("t1", "a1", "rep1", 12, _meta("exif", version=12), [])

    metas = repo.list_embedded_block_metas("t1", "a1", "rep1", 1)

    assert len(metas) == 1
    assert int(metas[0]["version"]) == 1


def test_missing_meta_means_block_absent(repo):
    assert repo.get_embedded_block("t1", "a1", "rep1", 1, "exif") is None


def test_get_asset_tree_excludes_embedded_rows(repo):
    repo.put_meta_core("t1", "a1", {"asset_id": "a1", "title": "T"})
    repo.put_representation(
        "t1",
        "a1",
        {"representation_id": "rep1", "purposes": ["master"], "structure": "single_file"},
    )
    repo.put_embedded_block(
        "t1",
        "a1",
        "rep1",
        1,
        _meta("makernotes", count=1),
        [_part("makernotes", 0, [{"path": "Lens", "value": "RF50"}])],
    )

    rows = repo.get_asset_tree("t1", "a1")

    entity_types = {r.get("entity_type") for r in rows}
    assert entity_types == {"asset_core", "representation"}
    assert len(rows) == 2


# ---------------------------------------------------------------------------
# Tenant pin-set overrides
# ---------------------------------------------------------------------------


def test_pinset_overrides_round_trip_verbatim(repo):
    repo.put_embedded_pinset_overrides(
        "t1", {"exif": ["Only.This_path", "Another.ONE"], "makernotes": []}
    )

    overrides = repo.get_embedded_pinset_overrides("t1")

    # user paths stored verbatim — never case-converted
    assert overrides == {"exif": ["Only.This_path", "Another.ONE"], "makernotes": []}


def test_pinset_overrides_absent_is_none_and_tenant_isolated(repo):
    repo.put_embedded_pinset_overrides("t1", {"exif": ["A"]})

    assert repo.get_embedded_pinset_overrides("t2") is None  # other tenant sees nothing
    assert repo.get_embedded_pinset_overrides("t1") == {"exif": ["A"]}


def test_config_partition_never_rides_a_real_asset_tree(repo):
    """The reserved id is its own partition — a real asset's tree can't see it."""
    from infra import keys as _keys

    repo.put_meta_core("t1", "a1", {"asset_id": "a1", "title": "T"})
    repo.put_embedded_pinset_overrides("t1", {"exif": ["A"]})

    rows = repo.get_asset_tree("t1", "a1")
    assert {r.get("entity_type") for r in rows} == {"asset_core"}
    # and uuid-minted asset ids can never equal the reserved literal
    assert _keys.EMBEDDED_CONFIG_ASSET_ID == "__embedded_config__"
