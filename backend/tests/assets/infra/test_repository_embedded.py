"""Moto-backed tests for embedded standards-block storage."""

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from infra import keys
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

    repo.replace_embedded_block(
        "t1", "a1", "rep1", 1, _meta("makernotes", parts=11, count=11), parts
    )

    block = repo.get_embedded_block("t1", "a1", "rep1", 1, "makernotes")
    assert block["field_count"] == 11
    assert [f["path"] for f in block["fields"]] == [f"F{i}" for i in range(11)]
    assert "PK" not in block


def test_a_re_run_replaces_the_block(repo):
    repo.replace_embedded_block(
        "t1",
        "a1",
        "rep1",
        1,
        _meta("exif", count=1),
        [_part("exif", 0, [{"path": "A", "value": "1"}])],
    )

    repo.replace_embedded_block(
        "t1",
        "a1",
        "rep1",
        1,
        {**_meta("exif", count=1), "extracted_at": "2026-08-01T00:00:00Z"},
        [_part("exif", 0, [{"path": "A", "value": "DIFFERENT"}])],
    )

    block = repo.get_embedded_block("t1", "a1", "rep1", 1, "exif")
    assert block["extracted_at"] == "2026-08-01T00:00:00Z"
    assert block["fields"] == [{"path": "A", "value": "DIFFERENT"}]


def test_a_re_run_with_fewer_parts_leaves_no_stale_part(repo):
    many = [_part("exif", i, [{"path": f"F{i}", "value": "x"}]) for i in range(4)]
    repo.replace_embedded_block("t1", "a1", "rep1", 1, _meta("exif", parts=4), many)

    repo.replace_embedded_block("t1", "a1", "rep1", 1, _meta("exif", parts=1), many[:1])

    block = repo.get_embedded_block("t1", "a1", "rep1", 1, "exif")
    assert [f["path"] for f in block["fields"]] == ["F0"]
    rows = repo._query_all(
        KeyConditionExpression=Key("PK").eq(keys.emb_pk("t1", "a1"))
        & Key("SK").begins_with(keys.sk_emb_part_prefix("rep1", 1, "exif"))
    )
    assert len(rows) == 1


def test_a_re_run_with_no_parts_removes_every_old_part(repo):
    repo.replace_embedded_block(
        "t1", "a1", "rep1", 1, _meta("exif"), [_part("exif", 0, [{"path": "A", "value": "1"}])]
    )

    repo.replace_embedded_block("t1", "a1", "rep1", 1, _meta("exif", parts=0, count=0), [])

    assert repo.get_embedded_block("t1", "a1", "rep1", 1, "exif")["fields"] == []


def test_a_failed_part_write_leaves_the_old_meta(repo):
    repo.replace_embedded_block(
        "t1", "a1", "rep1", 1, _meta("exif"), [_part("exif", 0, [{"path": "A", "value": "1"}])]
    )
    real_put = repo._table.put_item
    calls = {"n": 0}

    class _Table:
        def __getattr__(self, name):
            return getattr(repo._table_real, name)

        def put_item(self, **kwargs):
            calls["n"] += 1
            if kwargs["Item"].get("entity_type") == "embedded_block_part":
                raise RuntimeError("dynamo down")
            return real_put(**kwargs)

    repo._table_real = repo._table
    repo._table = _Table()
    with pytest.raises(RuntimeError):
        repo.replace_embedded_block(
            "t1",
            "a1",
            "rep1",
            1,
            {**_meta("exif"), "extracted_at": "2026-08-01T00:00:00Z"},
            [_part("exif", 0, [{"path": "A", "value": "NEW"}])],
        )
    repo._table = repo._table_real

    assert repo.get_embedded_block("t1", "a1", "rep1", 1, "exif")["extracted_at"] == (
        "2026-07-15T00:00:00Z"
    )


def test_the_named_values_and_block_versions_ride_on_the_meta_row(repo):
    repo.replace_embedded_block(
        "t1",
        "a1",
        "rep1",
        1,
        _meta("mediainfo"),
        [_part("mediainfo", 0, [{"path": "video.width", "value": "1920"}])],
        named={"technical.video": {"width": 1920, "frameRate": 29.97}},
        block_versions={"technical.video": "1.2.0"},
    )

    meta = repo.list_embedded_block_metas("t1", "a1", "rep1", 1)[0]
    assert meta["named"]["technical.video"]["width"] == 1920
    assert float(meta["named"]["technical.video"]["frameRate"]) == 29.97
    assert meta["block_versions"] == {"technical.video": "1.2.0"}
    assert "fields" not in meta


def test_a_row_without_named_values_has_none(repo):
    repo.replace_embedded_block("t1", "a1", "rep1", 1, _meta("exif"), [])

    meta = repo.list_embedded_block_metas("t1", "a1", "rep1", 1)[0]
    assert "named" not in meta and "block_versions" not in meta


def test_copy_embedded_blocks_carries_every_standard_to_the_new_version(repo):
    repo.replace_embedded_block(
        "t1",
        "a1",
        "rep1",
        "v1",
        _meta("mediainfo", parts=2),
        [
            _part("mediainfo", 0, [{"path": "A", "value": "1"}]),
            _part("mediainfo", 1, [{"path": "B", "value": "2"}]),
        ],
        named={"technical.video": {"width": 1920}},
        block_versions={"technical.video": "1.0.0"},
    )
    repo.replace_embedded_block(
        "t1", "a1", "rep1", "v1", _meta("exif"), [_part("exif", 0, [{"path": "M", "value": "x"}])]
    )

    copied = repo.copy_embedded_blocks("t1", "a1", "rep1", "v1", "a2", "rep9", "v7")

    assert copied == 2
    metas = repo.list_embedded_block_metas("t1", "a2", "rep9", "v7")
    assert [m["standard"] for m in metas] == ["exif", "mediainfo"]
    media = repo.get_embedded_block("t1", "a2", "rep9", "v7", "mediainfo")
    assert [f["path"] for f in media["fields"]] == ["A", "B"]
    assert media["named"]["technical.video"]["width"] == 1920
    assert media["representation_id"] == "rep9"
    assert repo.get_embedded_block("t1", "a1", "rep1", "v1", "mediainfo") is not None


def test_copying_nothing_is_fine(repo):
    assert repo.copy_embedded_blocks("t1", "a1", "rep1", "v1", "a2", "rep9", "v7") == 0


def test_metas_listing_excludes_parts_and_other_versions(repo):
    repo.replace_embedded_block(
        "t1", "a1", "rep1", 1, _meta("exif"), [_part("exif", 0, [{"path": "A", "value": "1"}])]
    )
    repo.replace_embedded_block(
        "t1", "a1", "rep1", 1, _meta("iptc"), [_part("iptc", 0, [{"path": "B", "value": "2"}])]
    )
    repo.replace_embedded_block(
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
    repo.replace_embedded_block("t1", "a1", "rep1", 1, _meta("exif"), [])
    repo.replace_embedded_block("t1", "a1", "rep1", 12, _meta("exif", version=12), [])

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
    repo.replace_embedded_block(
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
