import boto3
import pytest
from domain.relationship_service import new_relationship
from infra import keys
from moto import mock_aws

from tests.assets.location_helpers import wire_loc

TABLE = "test-assets-table"


def _create_table(ddb):
    """Create the four-axis assets table with PK/SK + GSI1."""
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
    """Moto-backed AssetRepository with _dynamodb reset so mock is picked up."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        # Reset the module-level lazy DynamoDB resource so the repository
        # picks up the moto-patched client, even if an earlier non-moto test
        # already initialised it.
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


# ---- legacy fixture kept for the existing round-trip test ----


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        yield ddb.Table(TABLE)


# ---------------------------------------------------------------------------
# Existing round-trip test
# ---------------------------------------------------------------------------


def test_put_representation_and_location_round_trip(table):
    from infra.repositories import AssetRepository

    repo = AssetRepository(TABLE)
    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep1",
            "asset_id": "a1",
            "purposes": ["master"],
            "structure": "single_file",
        },
    )
    repo.put_location(
        "t1",
        "a1",
        "rep1",
        "c1",
        {
            "location_id": "l1",
            "component_id": "c1",
            "provider": "s3",
            "uri": "s3://b/k.mp4",
            "storage_class": "STANDARD",
        },
    )

    item = table.get_item(
        Key={"PK": keys.asset_pk("t1", "a1"), "SK": keys.sk_location("rep1", "c1", "l1")}
    )["Item"]
    # Location rows no longer project GSI1 LOC# — identity is the base-table LOCPTR.
    assert "GSI1PK" not in item
    assert item["entity_type"] == "location"


# ---------------------------------------------------------------------------
# New write-path GSI tests
# ---------------------------------------------------------------------------


def test_put_component_with_hash_sets_gsi1(repo):
    """Component with content_hash gets GSI1PK/GSI1SK set for dedup lookup."""
    import boto3

    tbl = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)

    repo.put_component(
        "t1",
        "a1",
        "rep1",
        {
            "component_id": "c1",
            "content_hash": "deadbeef",
            "media_type": "video/mp4",
        },
    )

    item = tbl.get_item(
        Key={
            "PK": keys.asset_pk("t1", "a1"),
            "SK": keys.sk_component("rep1", "c1"),
        }
    )["Item"]
    assert item["GSI1PK"] == keys.gsi1_hash("t1", "CRC64NVME", "deadbeef")
    assert item["GSI1SK"] == "COMP#c1"


def test_put_component_without_hash_is_sparse(repo):
    """Component without content_hash must not have GSI1PK in the stored item."""
    import boto3

    tbl = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)

    repo.put_component(
        "t1",
        "a1",
        "rep1",
        {
            "component_id": "c2",
            "media_type": "video/mp4",
        },
    )

    item = tbl.get_item(
        Key={
            "PK": keys.asset_pk("t1", "a1"),
            "SK": keys.sk_component("rep1", "c2"),
        }
    )["Item"]
    assert "GSI1PK" not in item


def test_put_relationship_sets_refasset_gsi1(repo):
    """Relationship record gets GSI1PK/GSI1SK pointing at the target asset."""
    import boto3

    tbl = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)

    rel = new_relationship(source_asset_id="src1", target_asset_id="tgt1", edge_type="derived_from")
    repo.put_relationship("t1", rel)

    item = tbl.get_item(
        Key={
            "PK": keys.asset_pk("t1", "src1"),
            "SK": keys.sk_relationship("derived_from", rel["relationship_id"]),
        }
    )["Item"]
    assert item["GSI1PK"] == keys.gsi1_refasset("t1", "tgt1")
    # The relationship id is in the index sort key too, so two
    # multi_instance edges from one source to one target are two distinct index
    # entries rather than one overwriting the other on the reverse lookup.
    assert item["GSI1SK"] == f"derived_from#src1#{rel['relationship_id']}"


def test_structural_keys_not_clobbered_by_input(repo):
    """Caller-supplied PK/entity_type/tenant_id in the input dict are overwritten
    by the structural values — proving Fix 1 (input spread first)."""
    import boto3

    tbl = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)

    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep1",
            "asset_id": "a1",
            # Evil values that must be overwritten by structural keys:
            "PK": "EVIL",
            "entity_type": "EVIL",
            "tenant_id": "EVIL",
        },
    )

    item = tbl.get_item(
        Key={
            "PK": keys.asset_pk("t1", "a1"),
            "SK": keys.sk_representation("rep1"),
        }
    )["Item"]
    assert item["PK"] == keys.asset_pk("t1", "a1")
    assert item["entity_type"] == "representation"
    assert item["tenant_id"] == "t1"


def test_put_meta_core_structural_keys_not_clobbered(repo):
    """Caller-supplied PK/entity_type/tenant_id in the input dict are overwritten
    by the structural values for put_meta_core."""
    import boto3

    tbl = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)

    repo.put_meta_core(
        "t1",
        "a1",
        {
            "asset_id": "a1",
            # Evil values that must be overwritten by structural keys:
            "tenant_id": "EVIL",
            "PK": "EVIL",
            "SK": "EVIL",
            "entity_type": "EVIL",
            "asset_type": "video",
            "status": "active",
        },
    )

    item = tbl.get_item(
        Key={
            "PK": keys.asset_pk("t1", "a1"),
            "SK": keys.sk_meta_core(),
        }
    )["Item"]
    assert item["PK"] == keys.asset_pk("t1", "a1")
    assert item["SK"] == keys.sk_meta_core()
    assert item["entity_type"] == "asset_core"
    assert item["tenant_id"] == "t1"


# ---------------------------------------------------------------------------
# get_asset_tree + put_meta_core
# ---------------------------------------------------------------------------


def test_get_asset_tree_returns_rows_excluding_versions(repo):
    repo.put_meta_core(
        "t1",
        "a1",
        {
            "asset_id": "a1",
            "tenant_id": "t1",
            "asset_type": "video",
            "title": "x",
            "status": "active",
        },
    )
    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep1",
            "asset_id": "a1",
            "purposes": ["master"],
            "structure": "single_file",
        },
    )
    repo.put_component("t1", "a1", "rep1", {"component_id": "c1", "kind": "video"})
    repo.put_location(
        "t1", "a1", "rep1", "c1", {"location_id": "l1", "component_id": "c1", "uri": "s3://b/k.mp4"}
    )
    # a version row on REPHIST, a restore request on REPSTATE and a lane directory row:
    # none of them is in the tree read.
    repo._table.put_item(
        Item={
            "PK": keys.rephist_pk("t1", "a1"),
            "SK": keys.sk_rephist("rep1", "2026-01-01T00:00:00Z#", "ver-1"),
            "entity_type": "version",
        }
    )
    repo._table.put_item(
        Item={
            "PK": keys.repstate_pk("t1", "a1"),
            "SK": keys.sk_restore_request("rep1"),
            "entity_type": "restore_request",
        }
    )
    repo._table.put_item(
        Item={"PK": keys.asset_pk("t1", "a1"), "SK": "LANE#transcript", "entity_type": "lane"}
    )
    # a raw EDITION# row that MUST be excluded from the tree read:
    repo._table.put_item(
        Item={"PK": keys.asset_pk("t1", "a1"), "SK": "EDITION#1", "entity_type": "edition"}
    )

    rows = repo.get_asset_tree("t1", "a1")
    kinds = sorted(r["entity_type"] for r in rows)
    assert kinds == ["asset_core", "component", "location", "representation"]


# ---------------------------------------------------------------------------
# GSI1 reverse-lookup methods
# ---------------------------------------------------------------------------


def test_find_by_location_reverse_lookup(repo):
    # find_by_location resolves via the base-table LOCPTR; mint writes the pointer
    # and the Location row atomically, so the reverse lookup returns the live Location row.
    repo.mint_asset_atomic(
        "t1",
        "a1",
        core={"asset_id": "a1", "asset_type": "video", "title": "x", "status": "active"},
        representation={
            "representation_id": "rep1",
            "asset_id": "a1",
            "purposes": ["source/original"],
        },
        component={"component_id": "c1", "kind": "video"},
        location={
            "location_id": "l1",
            "component_id": "c1",
            "provider": "s3",
            "uri": "s3://b/k.mp4",
        },
        provider="s3",
        uri="s3://b/k.mp4",
    )
    hit = repo.find_by_location("t1", "s3", "s3://b/k.mp4")
    assert hit is not None
    assert hit["SK"] == keys.sk_location("rep1", "c1", "l1")
    assert repo.find_by_location("t1", "s3", "s3://nope") is None


def test_mint_asset_atomic_guards_the_locptr_all_or_nothing(repo):
    """A second mint at the same storage_uri loses the LOCPTR race and writes nothing."""
    from infra.repositories import LocptrConflict

    args = {
        "core": {"asset_id": "a1", "asset_type": "video", "title": "x", "status": "active"},
        "representation": {
            "representation_id": "rep1",
            "asset_id": "a1",
            "purposes": ["source/original"],
        },
        "component": {
            "component_id": "c1",
            "kind": "video",
            "content_hash": "h1",
            "checksum_algorithm": "CRC64NVME",
        },
        "location": {
            "location_id": "l1",
            "component_id": "c1",
            "provider": "s3",
            "uri": "s3://b/k.mp4",
            "content_hash": "h1",
        },
        "provider": "s3",
        "uri": "s3://b/k.mp4",
    }
    repo.mint_asset_atomic("t1", "a1", **args)
    assert repo.find_locptr("t1", "s3", "s3://b/k.mp4") is not None
    assert repo.find_meta_core("t1", "a1") is not None

    # A concurrent mint of a DIFFERENT asset at the SAME storage_uri must lose the race.
    with pytest.raises(LocptrConflict):
        repo.mint_asset_atomic("t1", "a2", **{**args, "core": {**args["core"], "asset_id": "a2"}})
    # All-or-nothing: nothing from the failed transaction was persisted.
    assert repo.find_meta_core("t1", "a2") is None


def _mint_args(asset_id, uri, connector_id, content_hash):
    return {
        "core": {"asset_id": asset_id, "asset_type": "video", "title": "x", "status": "active"},
        "representation": {
            "representation_id": f"rep-{asset_id}",
            "asset_id": asset_id,
            "purposes": ["source/original"],
        },
        "component": {
            "component_id": f"c-{asset_id}",
            "kind": "video",
            "content_hash": content_hash,
            "checksum_algorithm": "CRC64NVME",
        },
        "location": {
            "location_id": f"l-{asset_id}",
            "component_id": f"c-{asset_id}",
            "provider": "s3",
            "uri": uri,
            "content_hash": content_hash,
            "connector_id": connector_id,
        },
        "provider": "s3",
        "uri": uri,
    }


def test_mint_asset_atomic_claims_content_within_connector(repo):
    """A first-of-content mint writes the per-connector HASHCLAIM; a concurrent
    same-content, different-key mint in the SAME connector loses and writes nothing."""
    from infra.repositories import HashclaimConflict

    repo.mint_asset_atomic("t1", "a1", **_mint_args("a1", "s3://b/one.mp4", "conn-1", "h1"))
    # the content claim exists for the connector
    claim = repo._table.get_item(
        Key={"PK": keys.hashclaim_pk("t1", "conn-1", "h1"), "SK": keys.sk_hashclaim()}
    ).get("Item")
    assert claim is not None and claim["asset_id"] == "a1"

    # a concurrent first-of-content mint of the SAME content (different key) in the SAME
    # connector loses the HASHCLAIM race — no second accidental independent asset.
    with pytest.raises(HashclaimConflict):
        repo.mint_asset_atomic("t1", "a2", **_mint_args("a2", "s3://b/two.mp4", "conn-1", "h1"))
    assert repo.find_meta_core("t1", "a2") is None


def test_mint_asset_atomic_claim_content_false_is_not_blocked(repo):
    """An intentional duplicate (claim_content=False) is NOT blocked by an existing
    HASHCLAIM — it mints even though the content is already claimed for the connector."""
    repo.mint_asset_atomic("t1", "a1", **_mint_args("a1", "s3://b/one.mp4", "conn-1", "h1"))
    # intentional duplicate: same connector + same content, different key, claim_content=False
    repo.mint_asset_atomic(
        "t1", "a2", claim_content=False, **_mint_args("a2", "s3://b/two.mp4", "conn-1", "h1")
    )
    assert repo.find_meta_core("t1", "a2") is not None


def test_mint_asset_atomic_no_claim_when_connector_absent(repo):
    """The content guard is per-connector: a hashless/connectorless mint skips the claim."""
    repo.mint_asset_atomic("t1", "a1", **_mint_args("a1", "s3://b/one.mp4", None, "h1"))
    assert (
        repo._table.get_item(
            Key={"PK": keys.hashclaim_pk("t1", "None", "h1"), "SK": keys.sk_hashclaim()}
        ).get("Item")
        is None
    )
    # a second connectorless mint of the same content (different key) is allowed
    repo.mint_asset_atomic("t1", "a2", **_mint_args("a2", "s3://b/two.mp4", None, "h1"))
    assert repo.find_meta_core("t1", "a2") is not None


def test_quarantine_hold_holds_guards_and_blocks_duplicate_candidates(repo):
    """Quarantine_hold writes a pending-review pointer + content claim; a same-uri or
    same-content re-hold loses so no second candidate is created."""
    from infra.repositories import HashclaimConflict, LocptrConflict

    repo.quarantine_hold(
        "t1",
        "s3",
        "s3://b/dup.mp4",
        candidate_id="drc-1",
        connector_id="conn-1",
        content_hash="h1",
        checksum_algorithm="CRC64NVME",
    )
    ptr = repo.find_locptr("t1", "s3", "s3://b/dup.mp4")
    assert ptr and ptr.get("pending_review") is True and ptr["candidate_id"] == "drc-1"
    # find_by_location surfaces the pending pointer (there is no Location row yet)
    assert repo.find_by_location("t1", "s3", "s3://b/dup.mp4").get("pending_review") is True

    # a second hold at the SAME uri loses the pointer race
    with pytest.raises(LocptrConflict):
        repo.quarantine_hold(
            "t1",
            "s3",
            "s3://b/dup.mp4",
            candidate_id="drc-2",
            connector_id="conn-1",
            content_hash="h1",
        )
    # a second hold at a DIFFERENT uri but SAME connector + content loses the content race
    with pytest.raises(HashclaimConflict):
        repo.quarantine_hold(
            "t1",
            "s3",
            "s3://b/other.mp4",
            candidate_id="drc-3",
            connector_id="conn-1",
            content_hash="h1",
        )


def test_quarantine_hold_succeeds_when_content_claim_is_held_by_a_minted_asset(repo):
    """Regression (found live on a dev environment): the canonical Asset's mint already owns the
    per-connector HASHCLAIM, so the FIRST same-connector link_and_review duplicate always
    conflicted and silently no_op'd — no review candidate was ever created. A claim held by a
    MINTED asset (not pending_review) must NOT block the quarantine: the candidate is created
    holding only its own uri pointer."""
    from infra.repositories import HashclaimConflict

    # The canonical mints first-of-content (claims HASHCLAIM for conn-1/h1).
    repo.mint_asset_atomic("t1", "a1", **_mint_args("a1", "s3://b/one.mp4", "conn-1", "h1"))

    # A same-connector duplicate at a different key quarantines successfully.
    repo.quarantine_hold(
        "t1",
        "s3",
        "s3://b/dup-of-one.mp4",
        candidate_id="drc-9",
        connector_id="conn-1",
        content_hash="h1",
        checksum_algorithm="CRC64NVME",
    )
    ptr = repo.find_locptr("t1", "s3", "s3://b/dup-of-one.mp4")
    assert ptr and ptr.get("pending_review") is True and ptr["candidate_id"] == "drc-9"
    # The canonical's minted claim is untouched (still owned by a1, not pending).
    claim = repo._table.get_item(
        Key={"PK": keys.hashclaim_pk("t1", "conn-1", "h1"), "SK": keys.sk_hashclaim()}
    ).get("Item")
    assert claim is not None and claim["asset_id"] == "a1"
    assert not claim.get("pending_review")

    # A PENDING claim still blocks a second same-content candidate:
    # different connector so the pending candidate (not the minted asset) owns the claim.
    repo.quarantine_hold(
        "t1",
        "s3",
        "s3://b/p1.mp4",
        candidate_id="drc-10",
        connector_id="conn-2",
        content_hash="h2",
    )
    with pytest.raises(HashclaimConflict):
        repo.quarantine_hold(
            "t1",
            "s3",
            "s3://b/p2.mp4",
            candidate_id="drc-11",
            connector_id="conn-2",
            content_hash="h2",
        )


def test_find_components_by_hash_returns_matches(repo):
    repo.put_component("t1", "a1", "rep1", {"component_id": "c1", "content_hash": "deadbeef"})
    hits = repo.find_components_by_hash("t1", "CRC64NVME", "deadbeef")
    assert len(hits) == 1
    assert hits[0]["component_id"] == "c1"
    assert repo.find_components_by_hash("t1", "CRC64NVME", "nomatch") == []


def test_find_relationships_to_returns_matches(repo):
    repo.put_relationship(
        "t1", new_relationship(source_asset_id="a1", target_asset_id="a2", edge_type="USES")
    )
    hits = repo.find_relationships_to("t1", "a2")
    assert len(hits) == 1
    assert hits[0]["source_asset_id"] == "a1"
    assert hits[0]["edge_type"] == "USES"
    assert repo.find_relationships_to("t1", "a-none") == []


def test_find_meta_core_returns_core_or_none(table):
    from infra.repositories import AssetRepository

    repo = AssetRepository(TABLE)
    assert repo.find_meta_core("t1", "missing") is None
    repo.put_meta_core(
        "t1",
        "a1",
        {
            "asset_id": "a1",
            "tenant_id": "t1",
            "asset_type": "video",
            "title": "x",
            "status": "active",
        },
    )
    core = repo.find_meta_core("t1", "a1")
    assert core is not None
    assert core["asset_id"] == "a1"
    assert core["entity_type"] == "asset_core"


@pytest.fixture
def _real_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        yield ddb.Table(TABLE)


def test_put_location_persists_content_hash_for_version_detection(_real_table):
    """find_by_location must surface content_hash so the NEW_VERSION decision can fire."""
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    from infra.repositories import AssetRepository

    repo = AssetRepository(TABLE)
    repo.mint_asset_atomic(
        "t1",
        "a1",
        core={"asset_id": "a1", "asset_type": "video", "title": "x", "status": "active"},
        representation={
            "representation_id": "rep-1",
            "asset_id": "a1",
            "purposes": ["source/original"],
        },
        component={
            "component_id": "comp-1",
            "kind": "video",
            "content_hash": "abc123",
            "checksum_algorithm": "CRC64NVME",
        },
        location={
            "location_id": "loc-1",
            "component_id": "comp-1",
            "provider": "s3",
            "uri": "s3://b/k.mp4",
            "content_hash": "abc123",
        },
        provider="s3",
        uri="s3://b/k.mp4",
    )
    hit = repo.find_by_location("t1", "s3", "s3://b/k.mp4")
    assert hit is not None and hit["content_hash"] == "abc123"


def test_get_representation_reads_current_meta(_real_table):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    from infra.repositories import AssetRepository

    repo = AssetRepository(TABLE)
    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep-1",
            "asset_id": "a1",
            "purposes": ["source"],
            "structure": "single_file",
            "version": 1,
            "status": "active",
        },
    )
    rep = repo.get_representation("t1", "a1", "rep-1")
    assert rep is not None and rep["representation_id"] == "rep-1" and int(rep["version"]) == 1
    assert repo.get_representation("t1", "a1", "missing") is None


def test_list_representations_returns_only_meta_rows(repo):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = repo  # Use the fixture's repo

    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep-1",
            "asset_id": "a1",
            "purposes": ["master"],
            "structure": "single_file",
            "version": 1,
        },
    )
    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep-2",
            "asset_id": "a1",
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "version": 1,
        },
    )
    repo.put_component("t1", "a1", "rep-1", {"component_id": "comp-1", "kind": "video"})

    reps = repo.list_representations("t1", "a1")
    ids = sorted(r["representation_id"] for r in reps)
    assert ids == ["rep-1", "rep-2"]
    assert all(r["entity_type"] == "representation" for r in reps)


def test_get_representation_subtree_returns_comp_and_loc_rows(repo):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = repo  # Use the fixture's repo

    repo.put_representation(
        "t1",
        "a1",
        {
            "representation_id": "rep-1",
            "asset_id": "a1",
            "purposes": ["master"],
            "structure": "single_file",
            "version": 1,
        },
    )
    repo.put_component(
        "t1", "a1", "rep-1", {"component_id": "comp-1", "kind": "video", "format": "mp4"}
    )
    repo.put_location(
        "t1",
        "a1",
        "rep-1",
        "comp-1",
        {
            "location_id": "loc-1",
            "component_id": "comp-1",
            "provider": "s3",
            "uri": "s3://b/k.mp4",
            "storage_status": "available",
        },
    )
    repo.put_component("t1", "a1", "rep-2", {"component_id": "comp-9", "kind": "video"})

    rows = repo.get_representation_subtree("t1", "a1", "rep-1")
    kinds = {r["entity_type"] for r in rows}
    assert kinds == {"component", "location"}
    assert {r["component_id"] for r in rows if r["entity_type"] == "component"} == {"comp-1"}
    assert {r["uri"] for r in rows if r["entity_type"] == "location"} == {"s3://b/k.mp4"}


def test_a_changed_re_registration_versions_against_a_real_table(_real_table):
    """End to end on real storage: re-register changed bytes, get v2 plus a v1 snapshot.

    The mock-based tests prove the decision branches; this proves the rows actually land —
    that the version snapshot is written under its own sort key rather than overwriting the
    representation, and that the prior version's location survives the component upsert that
    repoints the live row at the new render.
    """
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    from domain.representation_request import RegisterRepresentationRequest
    from domain.representation_service import register_representation
    from infra.repositories import AssetRepository

    repo = AssetRepository(TABLE)
    repo.mint_asset_atomic(
        "t1",
        "a1",
        core={"asset_id": "a1", "asset_type": "audio", "title": "x", "status": "active"},
        representation={
            "representation_id": "rep-source",
            "asset_id": "a1",
            "purposes": ["source/original"],
        },
        component={
            "component_id": "comp-source",
            "kind": "audio",
            "content_hash": "src",
            "checksum_algorithm": "SHA256",
        },
        location={
            "location_id": "loc-source",
            "component_id": "comp-source",
            "provider": "s3",
            "uri": "s3://b/original.flac",
            "content_hash": "src",
        },
        provider="s3",
        uri="s3://b/original.flac",
    )

    def _register(content_hash: str, uri: str) -> dict:
        return register_representation(
            repo,
            tenant_id="t1",
            asset_id="a1",
            req=RegisterRepresentationRequest.model_validate(
                {
                    "representationId": "rep-master",
                    "purposes": ["proxy/editing"],
                    "structure": "single_file",
                    "size_bytes": 100,
                    "components": [
                        {
                            "kind": "audio",
                            "contentHash": content_hash,
                            "checksumAlgorithm": "SHA256",
                            "locations": [wire_loc(uri, "managed:derived")],
                        }
                    ],
                }
            ),
            user_id="u1",
        )

    first = _register("a" * 64, "s3://derived/tenant/t1/rep-master/sha256-" + "a" * 16 + "/m.wav")
    v1 = first["version_id"]
    assert v1 and first["created"] is True

    # Same bytes again: nothing moves.
    unchanged = _register(
        "a" * 64, "s3://derived/tenant/t1/rep-master/sha256-" + "a" * 16 + "/m.wav"
    )
    assert unchanged["version_id"] == v1
    assert unchanged["superseded_from"] is None
    assert [
        v["version_id"] for v in repo.list_representation_versions("t1", "a1", "rep-master")
    ] == [v1]

    # Different bytes: a new version, and the first is kept with its own bytes.
    changed = _register("b" * 64, "s3://derived/tenant/t1/rep-master/sha256-" + "b" * 16 + "/m.wav")
    v2 = changed["version_id"]
    assert v2 != v1
    assert changed["superseded_from"] == v1

    live = repo.get_representation("t1", "a1", "rep-master")
    assert live["current_version_id"] == v2

    versions = repo.list_representation_versions("t1", "a1", "rep-master")
    assert [v["version_id"] for v in versions] == [v1, v2]

    # The first version's row still names its bytes, even though the live location row
    # has been repointed at the new render's object; the current row names the new ones.
    assert versions[0]["component_locations"][0]["uri"].endswith("sha256-" + "a" * 16 + "/m.wav")
    assert versions[1]["component_locations"][0]["uri"].endswith("sha256-" + "b" * 16 + "/m.wav")
    live_locations = [
        row
        for row in repo.get_representation_subtree("t1", "a1", "rep-master")
        if row.get("entity_type") == "location"
    ]
    assert len(live_locations) == 1, "the location is updated in place, not accumulated"
    assert live_locations[0]["uri"].endswith("sha256-" + "b" * 16 + "/m.wav")


def test_a_re_render_from_another_source_describes_its_own_bytes(_real_table):
    """A new version records the producer's technical facts and lineage; purposes stay.

    The analysis WAV is one identity-addressed representation per asset. When it is re-made
    from a better source at another sample rate, version 2 must say so: carrying version 1's
    ``technical`` and ``derived_from`` forward left the record claiming the old source and the
    old rate. Purposes are the opposite case — a relabel has to survive the producer's next
    run, so the request's purposes are still ignored.
    """
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    from domain.representation_request import RegisterRepresentationRequest
    from domain.representation_service import reclassify_representation, register_representation
    from infra.repositories import AssetRepository

    repo = AssetRepository(TABLE)
    repo.mint_asset_atomic(
        "t1",
        "a1",
        core={"asset_id": "a1", "asset_type": "video", "title": "x", "status": "active"},
        representation={
            "representation_id": "rep-source",
            "asset_id": "a1",
            "purposes": ["source/original"],
        },
        component={
            "component_id": "comp-source",
            "kind": "video",
            "content_hash": "src",
            "checksum_algorithm": "SHA256",
        },
        location={
            "location_id": "loc-source",
            "component_id": "comp-source",
            "provider": "s3",
            "uri": "s3://b/original.mp4",
            "content_hash": "src",
        },
        provider="s3",
        uri="s3://b/original.mp4",
    )

    def _register(content_hash: str, *, technical: dict, derived_from: str, purposes: list[str]):
        return register_representation(
            repo,
            tenant_id="t1",
            asset_id="a1",
            req=RegisterRepresentationRequest.model_validate(
                {
                    "representationId": "rep-wav",
                    "purposes": purposes,
                    "structure": "single_file",
                    "technical": technical,
                    "derivedFrom": {"representation_id": derived_from},
                    "components": [
                        {
                            "kind": "audio",
                            "contentHash": content_hash,
                            "checksumAlgorithm": "SHA256",
                            "locations": [
                                wire_loc(
                                    f"s3://derived/tenant/t1/rep-wav/sha256-{content_hash[:16]}/n.wav",
                                    "managed:derived",
                                )
                            ],
                        }
                    ],
                }
            ),
            user_id="u1",
        )

    _register(
        "a" * 64,
        technical={"codec": "pcm_s16le", "sample_rate": 44100, "channels": 2},
        derived_from="rep-mp3",
        purposes=["master/mezzanine"],
    )
    # Enrichment written after registration, and a relabel: both must survive the re-render.
    reclassify_representation(
        "a1",
        "rep-wav",
        add_purposes=["analysis/audio"],
        remove_purposes=["master/mezzanine"],
        technical={"peak_dbfs": -1},
        tenant_id="t1",
        repo=repo,
    )

    changed = _register(
        "b" * 64,
        technical={"codec": "pcm_s16le", "sample_rate": 48000, "channels": 2},
        derived_from="rep-source",
        purposes=["analysis/audio"],
    )
    assert changed["superseded_from"]

    live = repo.get_representation("t1", "a1", "rep-wav")
    assert live["technical"]["sample_rate"] == 48000
    assert live["technical"]["peak_dbfs"] == -1
    assert live["derived_from"] == {"representation_id": "rep-source"}
    assert live["purposes"] == ["analysis/audio"]

    v1, v2 = repo.list_representation_versions("t1", "a1", "rep-wav")
    assert v1["version_id"] == changed["superseded_from"]
    assert v1["technical"]["sample_rate"] == 44100
    assert v1["derived_from"] == {"representation_id": "rep-mp3"}
    assert v2["version_id"] == live["current_version_id"]
