"""Moto-backed tests for the new four-axis repository methods.

Covers editions, location listing/rollup support, versions, core/representation
updates, connector scan, relationship listing/delete, and cascade purge.
"""

import boto3
import pytest
from domain.relationship_service import new_relationship
from moto import mock_aws

from tests.assets.location_helpers import wire_loc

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


def _seed_asset(repo, asset_id="a1", connector_id="conn-1"):
    repo.put_meta_core(
        "t1",
        asset_id,
        {"asset_id": asset_id, "title": "Clip", "status": "active", "connector_id": connector_id},
    )
    repo.put_representation(
        "t1",
        asset_id,
        {
            "representation_id": "rep-1",
            "purposes": ["source"],
            "structure": "single_file",
            "version": 1,
        },
    )
    repo.put_component("t1", asset_id, "rep-1", {"component_id": "comp-1", "content_hash": "h1"})
    repo.put_location(
        "t1",
        asset_id,
        "rep-1",
        "comp-1",
        {
            "location_id": "loc-1",
            "component_id": "comp-1",
            "uri": "s3://b/x.mp4",
            "storage_class": "STANDARD",
            "storage_status": "available",
        },
    )


# ---- editions ----


def test_editions_round_trip(repo):
    _seed_asset(repo)
    assert repo.next_edition_number("t1", "a1") == 1
    repo.put_edition(
        "t1", "a1", {"edition_number": 1, "label": "v1", "representation_versions": {"rep-1": 1}}
    )
    repo.put_edition(
        "t1", "a1", {"edition_number": 2, "label": "v2", "representation_versions": {"rep-1": 1}}
    )

    assert repo.next_edition_number("t1", "a1") == 3
    editions = repo.list_editions("t1", "a1")
    assert [e["edition_number"] for e in editions] == [1, 2]
    assert repo.get_edition("t1", "a1", 2)["label"] == "v2"
    assert repo.get_edition("t1", "a1", 99) is None


# ---- locations + rollup support ----


def test_list_and_find_and_update_location(repo):
    _seed_asset(repo)
    locs = repo.list_locations("t1", "a1")
    assert len(locs) == 1 and locs[0]["location_id"] == "loc-1"

    found = repo.find_location_in_asset("t1", "a1", "loc-1")
    assert found["uri"] == "s3://b/x.mp4"
    assert repo.find_location_in_asset("t1", "a1", "missing") is None

    repo.update_location("t1", "a1", "rep-1", "comp-1", "loc-1", {"storage_class": "GLACIER"})
    assert repo.find_location_in_asset("t1", "a1", "loc-1")["storage_class"] == "GLACIER"


# ---- core / representation updates ----


def test_update_meta_core_and_representation(repo):
    _seed_asset(repo)
    repo.update_meta_core("t1", "a1", {"effective_storage_class": "GLACIER", "status": "archived"})
    core = repo.find_meta_core("t1", "a1")
    assert core["effective_storage_class"] == "GLACIER" and core["status"] == "archived"

    repo.update_representation("t1", "a1", "rep-1", {"effective_storage_class": "GLACIER"})
    assert repo.get_representation("t1", "a1", "rep-1")["effective_storage_class"] == "GLACIER"


def test_update_meta_core_optimistic_lock(repo):
    repo.put_meta_core("t1", "a1", {"asset_id": "a1", "status": "active", "updated_at": "t0"})
    with pytest.raises(ValueError):
        repo.update_meta_core("t1", "a1", {"status": "archived"}, expected_updated_at="STALE")


# ---- versions ----


def test_put_representation_version_accepts_float_technical(repo):
    """A first-version row snapshots `technical`, whose durations and rates are floats.

    The audio proxy registers `duration_seconds` as a float; the bare put raised
    "Float types are not supported", the register route answered 502, and the asset was
    left with a component-less proxy that never produced a `proxyPath`.
    """
    _seed_asset(repo)
    row = {
        "version_id": "ver-1",
        "order_key": "2026-01-01T00:00:00Z#",
        "purposes": ["proxy/viewing"],
        "technical": {"duration_seconds": 3.0, "bit_rate_kbps": 128, "sample_rate": 48000.5},
    }
    assert repo.put_representation_version("t1", "a1", "rep-1", row) is True
    assert repo.put_representation_version("t1", "a1", "rep-1", row) is False
    stored = repo.get_representation_version("t1", "a1", "rep-1", "ver-1")
    assert stored["technical"]["duration_seconds"] == 3
    assert stored["technical"]["sample_rate"] == 48000.5


def test_versions_list_and_get(repo):
    """Every version is its own row keyed by storage order and id."""
    _seed_asset(repo)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "ver-1"})
    repo.put_representation_version(
        "t1",
        "a1",
        "rep-1",
        {"version_id": "ver-1", "order_key": "2026-01-01T00:00:00Z#", "purposes": ["source"]},
    )
    repo.supersede_representation(
        "t1",
        "a1",
        "rep-1",
        prior_version_id="ver-1",
        prior_row={
            "version_id": "ver-1",
            "order_key": "2026-01-01T00:00:00Z#",
            "purposes": ["source"],
        },
        new_row={
            "version_id": "ver-2",
            "order_key": "2026-02-01T00:00:00Z#",
            "purposes": ["source"],
        },
        new_meta={
            "representation_id": "rep-1",
            "current_version_id": "ver-2",
            "purposes": ["source"],
        },
        expected_versions_rev=1,
    )
    versions = repo.list_representation_versions("t1", "a1", "rep-1")
    assert [v["version_id"] for v in versions] == ["ver-1", "ver-2"]
    assert repo.get_representation_version("t1", "a1", "rep-1", "ver-1")["purposes"] == ["source"]
    assert repo.get_representation_version("t1", "a1", "rep-1", "ver-9") is None
    assert repo.get_representation("t1", "a1", "rep-1")["current_version_id"] == "ver-2"
    # the version rows must NOT appear in the get-asset-tree read
    tree_types = {r.get("entity_type") for r in repo.get_asset_tree("t1", "a1")}
    assert "version" not in tree_types


def test_a_version_row_with_float_technical_metadata_is_stored(repo):
    """Floats in a version row's technical metadata reach DynamoDB as Decimals.

    put_representation_version wrote the row without _clean, so a float (duration,
    frame rate) raised ``TypeError: Float types are not supported`` and the assets API
    answered 502 for every new Default-Video and Default-Audio upload.
    """
    from decimal import Decimal

    _seed_asset(repo)
    written = repo.put_representation_version(
        "t1",
        "a1",
        "rep-1",
        {
            "version_id": "ver-1",
            "order_key": "2026-01-01T00:00:00Z#",
            "purposes": ["proxy"],
            "technical": {"duration": 12.5, "frame_rate": 29.97, "streams": [{"bitrate": 1.5}]},
            "size_bytes": 1024,
        },
    )
    assert written is True
    row = repo.get_representation_version("t1", "a1", "rep-1", "ver-1")
    assert row["technical"]["duration"] == Decimal("12.5")
    assert row["technical"]["frame_rate"] == Decimal("29.97")
    assert row["technical"]["streams"][0]["bitrate"] == Decimal("1.5")
    assert row["size_bytes"] == 1024


def test_supersede_refuses_a_stale_current(repo):
    """The META condition: a competing supersede loses before shared rows are rewritten."""
    from infra.repositories import WriteConflict

    _seed_asset(repo)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "ver-2"})
    with pytest.raises(WriteConflict):
        repo.supersede_representation(
            "t1",
            "a1",
            "rep-1",
            prior_version_id="ver-1",
            prior_row={"version_id": "ver-1", "order_key": "a#"},
            new_row={"version_id": "ver-3", "order_key": "c#"},
            new_meta={"representation_id": "rep-1", "current_version_id": "ver-3"},
            expected_versions_rev=0,
        )


# ---- version-set revision and summary ----


def _ver(version_id, order):
    return {"version_id": version_id, "order_key": order, "purposes": ["source"]}


def _rev(repo):
    return repo.get_representation("t1", "a1", "rep-1").get("versions_rev")


def test_each_version_row_put_moves_the_revision(repo):
    _seed_asset(repo)
    assert _rev(repo) is None
    assert repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#")) is True
    assert _rev(repo) == 1
    assert repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-2", "2#")) is True
    assert _rev(repo) == 2


def test_a_duplicate_version_row_leaves_the_revision_alone(repo):
    _seed_asset(repo)
    repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#"))
    assert repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#")) is False
    assert _rev(repo) == 1


def test_a_version_row_without_a_representation_is_refused(repo):
    _seed_asset(repo)
    with pytest.raises(ValueError, match="not found"):
        repo.put_representation_version("t1", "a1", "rep-missing", _ver("ver-1", "1#"))
    assert repo.list_representation_versions("t1", "a1", "rep-missing") == []


def test_deleting_a_version_row_moves_the_revision(repo):
    _seed_asset(repo)
    repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#"))
    repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-2", "2#"))
    repo.delete_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#"))
    assert _rev(repo) == 3
    assert [r["version_id"] for r in repo.list_representation_versions("t1", "a1", "rep-1")] == [
        "ver-2"
    ]


def _supersede_to(repo, new_id, *, expected):
    repo.supersede_representation(
        "t1",
        "a1",
        "rep-1",
        prior_version_id="ver-1",
        prior_row=_ver("ver-1", "1#"),
        new_row=_ver(new_id, "3#"),
        new_meta={"representation_id": "rep-1", "current_version_id": new_id},
        expected_versions_rev=expected,
    )


def test_supersede_moves_the_revision_it_read(repo):
    _seed_asset(repo)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "ver-1"})
    repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#"))
    _supersede_to(repo, "ver-3", expected=1)
    assert _rev(repo) == 2


def test_supersede_with_a_stale_revision_is_told_only_the_revision_moved(repo):
    from infra.repositories import VersionsRevMoved

    _seed_asset(repo)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "ver-1"})
    repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#"))
    repo.put_representation_version("t1", "a1", "rep-1", _ver("late", "0#"))
    with pytest.raises(VersionsRevMoved):
        _supersede_to(repo, "ver-3", expected=1)
    assert repo.get_representation("t1", "a1", "rep-1")["current_version_id"] == "ver-1"


def test_supersede_against_a_moved_current_is_a_plain_conflict(repo):
    from infra.repositories import VersionsRevMoved, WriteConflict

    _seed_asset(repo)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "ver-2"})
    with pytest.raises(WriteConflict) as exc:
        _supersede_to(repo, "ver-3", expected=0)
    assert not isinstance(exc.value, VersionsRevMoved)


def test_the_summary_is_stored_only_at_the_revision_and_current_it_names(repo):
    _seed_asset(repo)
    repo.update_representation("t1", "a1", "rep-1", {"current_version_id": "ver-1"})
    summary = {"rev": 0, "current_version_id": "ver-1", "current_label": "v1", "version_count": 1}
    assert (
        repo.set_version_summary(
            "t1", "a1", "rep-1", summary, expected_rev=1, expected_current_version_id="ver-1"
        )
        is False
    )
    assert (
        repo.set_version_summary(
            "t1", "a1", "rep-1", summary, expected_rev=0, expected_current_version_id="other"
        )
        is False
    )
    assert "version_summary" not in repo.get_representation("t1", "a1", "rep-1")
    assert (
        repo.set_version_summary(
            "t1", "a1", "rep-1", summary, expected_rev=0, expected_current_version_id="ver-1"
        )
        is True
    )
    repo.put_representation_version("t1", "a1", "rep-1", _ver("ver-1", "1#"))
    summary = {**summary, "rev": 1}
    assert (
        repo.set_version_summary(
            "t1", "a1", "rep-1", summary, expected_rev=1, expected_current_version_id="ver-1"
        )
        is True
    )
    assert repo.get_representation("t1", "a1", "rep-1")["version_summary"]["rev"] == 1
    assert (
        repo.set_version_summary(
            "t1", "a1", "rep-1", summary, expected_rev=1, expected_current_version_id="ver-1"
        )
        is True
    )
    assert (
        repo.set_version_summary(
            "t1", "a1", "rep-nope", summary, expected_rev=0, expected_current_version_id="ver-1"
        )
        is False
    )


def test_derivative_slots_round_trip(repo):
    _seed_asset(repo)
    repo.put_derivative_slot(
        "t1", "a1", "rep-p", {"source_version_id": "ver-1", "content_hash": "p1"}
    )
    repo.put_derivative_slot(
        "t1", "a1", "rep-p", {"source_version_id": "ver-2", "content_hash": "p2"}
    )
    repo.put_derivative_slot(
        "t1", "a1", "rep-p", {"source_version_id": "ver-2", "content_hash": "p2b"}
    )
    slots = repo.list_derivative_slots("t1", "a1", "rep-p")
    assert {s["source_version_id"]: s["content_hash"] for s in slots} == {
        "ver-1": "p1",
        "ver-2": "p2b",
    }
    repo.delete_derivative_slot("t1", "a1", "rep-p", "ver-1")
    assert [s["source_version_id"] for s in repo.list_derivative_slots("t1", "a1", "rep-p")] == [
        "ver-2"
    ]
    assert "derivative_slot" not in {r.get("entity_type") for r in repo.get_asset_tree("t1", "a1")}


def test_put_derivative_slot_accepts_float_technical(repo):
    """A slot snapshots the render's `technical`; durations and rates arrive as floats.

    The bare put raised "Float types are not supported" for any render that carried
    them, same as the version row did before it converted floats to Decimal.
    """
    _seed_asset(repo)
    repo.put_derivative_slot(
        "t1",
        "a1",
        "rep-p",
        {
            "source_version_id": "ver-1",
            "content_hash": "p1",
            "technical": {"duration_seconds": 3.0, "sample_rate": 48000.5, "channels": 2},
            "size_bytes": None,
        },
    )
    (slot,) = repo.list_derivative_slots("t1", "a1", "rep-p")
    assert slot["technical"]["duration_seconds"] == 3
    assert slot["technical"]["sample_rate"] == 48000.5
    assert slot["technical"]["channels"] == 2
    assert "size_bytes" not in slot


def test_claim_restore_request_accepts_float_fields(repo):
    """The restore-request write goes through `_clean`: floats become Decimal, Nones drop."""
    _seed_asset(repo)
    request = {
        "status": "requested",
        "version_id": "ver-1",
        "object_version_id": "ov-1",
        "connector_id": "conn-1",
        "requested_at": "2026-01-01T00:00:00Z",
        "requested_by": "u1",
        "content_hash": None,
        "progress": 0.5,
    }
    assert (
        repo.claim_restore_request(
            "t1",
            "a1",
            "rep-1",
            request,
            replace_requested_at=None,
            stale_before="2025-12-31T23:00:00Z",
        )
        is True
    )
    stored = repo.get_restore_request("t1", "a1", "rep-1")
    assert stored["progress"] == 0.5
    assert stored["version_id"] == "ver-1"
    assert "content_hash" not in stored
    # A live request still holds the slot.
    assert (
        repo.claim_restore_request(
            "t1",
            "a1",
            "rep-1",
            request,
            replace_requested_at=None,
            stale_before="2025-12-31T23:00:00Z",
        )
        is False
    )


# ---- connector scan ----


def test_find_cores_by_connector(repo):
    _seed_asset(repo, asset_id="a1", connector_id="conn-1")
    _seed_asset(repo, asset_id="a2", connector_id="conn-1")
    _seed_asset(repo, asset_id="a3", connector_id="conn-OTHER")

    hits = repo.find_cores_by_connector("t1", "conn-1")
    assert {h["asset_id"] for h in hits} == {"a1", "a2"}


# ---- relationships ----


def test_relationship_list_and_delete(repo):
    """Identity is the minted ``relationship_id``."""
    _seed_asset(repo, asset_id="a1")
    rel = new_relationship(source_asset_id="a1", target_asset_id="a2", edge_type="USES")
    repo.put_relationship("t1", rel)
    rels = repo.list_relationships("t1", "a1")
    assert len(rels) == 1 and rels[0]["target_asset_id"] == "a2"

    repo.delete_relationship("t1", "a1", rel["relationship_id"])
    assert repo.list_relationships("t1", "a1") == []


# ---- delete component (cascade) + purge ----


def test_delete_component_cascades_locations(repo):
    _seed_asset(repo)
    deleted = repo.delete_component("t1", "a1", "rep-1", "comp-1")
    assert deleted >= 2  # component + its location
    assert repo.get_component("t1", "a1", "rep-1", "comp-1") is None
    assert repo.list_locations("t1", "a1") == []


def test_permanently_delete_removes_whole_tree(repo):
    _seed_asset(repo)
    repo.put_relationship(
        "t1", new_relationship(source_asset_id="a1", target_asset_id="a2", edge_type="USES")
    )
    repo.put_representation_version(
        "t1",
        "a1",
        "rep-1",
        {"version_id": "ver-1", "order_key": "2026-01-01T00:00:00Z#", "purposes": ["source"]},
    )
    repo.replace_embedded_block(
        "t1", "a1", "rep-1", "ver-1", {"standard": "EXIF"}, [{"part": 0, "fields": [{"k": "v"}]}]
    )
    repo.put_derivative_slot(
        "t1", "a1", "rep-1", {"source_version_id": "src-1", "version_id": "ver-1"}
    )
    rows = repo.permanently_delete("t1", "a1")
    # core + rep + comp + loc + rel + REPHIST version + EMB meta and part + REPSTATE slot
    assert rows >= 9
    assert repo.find_meta_core("t1", "a1") is None
    assert repo.get_asset_tree("t1", "a1") == []
    # The REPHIST, EMB and REPSTATE partitions go with the asset.
    assert repo.list_representation_versions("t1", "a1", "rep-1") == []
    assert repo.get_embedded_block("t1", "a1", "rep-1", "ver-1", "EXIF") is None
    assert repo.list_derivative_slots("t1", "a1", "rep-1") == []


# ---- algorithm-generic hash dedup (not hardcoded CRC64NVME) ----


def test_find_components_by_hash_is_algorithm_specific(repo):
    """The dedup GSI key is HASH#{algorithm}:{value} — a non-CRC64NVME algorithm
    round-trips under its own algorithm and is NOT findable as CRC64NVME."""
    repo.put_meta_core("t1", "a1", {"asset_id": "a1", "status": "active"})
    repo.put_representation("t1", "a1", {"representation_id": "rep-1", "version": 1})
    repo.put_component(
        "t1",
        "a1",
        "rep-1",
        {"component_id": "comp-1", "content_hash": "sha-value", "checksum_algorithm": "SHA256"},
    )

    # found under the algorithm it was written with
    hits = repo.find_components_by_hash("t1", "SHA256", "sha-value")
    assert len(hits) == 1 and hits[0]["component_id"] == "comp-1"

    # NOT mislabeled as CRC64NVME (the previous hardcoding bug)
    assert repo.find_components_by_hash("t1", "CRC64NVME", "sha-value") == []


def test_register_new_asset_persists_source_tags_and_algorithm(repo):
    """register_new_asset stores object_tags as source_tags and the component's algorithm."""
    from domain.register_request import RegisterAssetRequest
    from domain.registration_service import register_new_asset

    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/x.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "checksum": {"algorithm": "CRC64NVME", "value": "crc-1"},
            "connectorId": "conn-1",
            "objectTags": {"medialake-team": "post", "dept": "vfx"},
        }
    )
    ids = register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")

    core = repo.find_meta_core("t1", ids["asset_id"])
    assert core["source_tags"] == {"medialake-team": "post", "dept": "vfx"}

    comp = repo.get_component("t1", ids["asset_id"], ids["representation_id"], ids["component_id"])
    assert comp["checksum_algorithm"] == "CRC64NVME"
    # dedup lookup resolves the freshly-registered component
    hits = repo.find_components_by_hash("t1", "CRC64NVME", "crc-1")
    assert hits and hits[0]["component_id"] == ids["component_id"]


# ---- advisory group_key (recorded, never auto-merged) ----


def test_register_new_asset_persists_advisory_group_key(repo):
    """classification.groupKey is recorded on the core + representation (advisory hint)."""
    from domain.register_request import RegisterAssetRequest
    from domain.registration_service import register_new_asset

    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/imf/pkg/v.mxf"),
            "classification": {
                "mediaType": "video",
                "format": "mxf",
                "grouping": "package_member",
                "groupKey": "s3://b/imf/pkg/",
            },
            "connectorId": "conn-1",
        }
    )
    ids = register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")

    core = repo.find_meta_core("t1", ids["asset_id"])
    assert core["group_key"] == "s3://b/imf/pkg/"
    rep = repo.get_representation("t1", ids["asset_id"], ids["representation_id"])
    assert rep["group_key"] == "s3://b/imf/pkg/"


def test_producer_group_key_object_tag_wins(repo):
    """A producer-stamped medialake-group-key object tag overrides classification.groupKey."""
    from domain.register_request import RegisterAssetRequest
    from domain.registration_service import register_new_asset

    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/x.mov"),
            "classification": {
                "mediaType": "video",
                "format": "mov",
                "grouping": "standalone",
                "groupKey": "from-classification",
            },
            "objectTags": {"medialake-group-key": "from-producer"},
            "connectorId": "conn-1",
        }
    )
    ids = register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    assert repo.find_meta_core("t1", ids["asset_id"])["group_key"] == "from-producer"


# ---- legacy rows (no data migration across the third main merge) ----


def test_a_representation_without_a_version_id_reads_without_raising(repo):
    """A representation written before version ids (an integer ``version``, no
    ``current_version_id``, no version rows) still reads: the tree carries it and its
    version list is empty rather than an error."""
    from domain.versions import version_listing

    _seed_asset(repo)
    tree = repo.get_asset_tree("t1", "a1")
    meta = next(r for r in tree if r.get("entity_type") == "representation")
    assert meta.get("current_version_id") is None
    versions = repo.list_representation_versions("t1", "a1", "rep-1")
    assert versions == []
    listing = version_listing(meta, versions, [])
    assert listing.get("current_version_id") is None
