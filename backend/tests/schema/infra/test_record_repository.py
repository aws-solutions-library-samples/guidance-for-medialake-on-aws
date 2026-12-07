"""Moto tests for the V2 record repository.

The assertions that matter here are about the **key model**, not about round
tripping: a repository that stores and returns a model passes a round-trip test
while resolving a block by id in three GetItems, listing majors in the wrong
order, and letting two concurrent creates claim one namespace.
"""

from __future__ import annotations

import boto3
import pytest
from domain.errors import BlockNamespaceCollisionError, FieldIdCollisionError
from domain.identifiers import (
    AXIS_PREFIX,
    BLOCK_PREFIX,
    FIELD_PREFIX,
    MOUNT_PREFIX,
    PROFILE_PREFIX,
    mint_id,
)
from domain.records import (
    Axis,
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Field,
    Mount,
    Presentation,
    PromotionPolicy,
    SchemaProfile,
    VariantOf,
)
from domain.vocabulary import (
    BlockStatus,
    Cardinality,
    MountKind,
    Origin,
    Plane,
    VersionStatus,
    WriteMode,
)
from infra.record_repository import RecordRepository, mount_sort_key
from moto import mock_aws

TABLE_NAME = "test-schema-table"
TENANT = "t-123"
OTHER_TENANT = "t-456"


def _create_table(dynamodb) -> None:
    """The CDK table shape: PK/SK plus GSI1 and GSI2. Deliberately no GSI3."""
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        yield RecordRepository(table_name=TABLE_NAME, dynamodb_resource=dynamodb)


def _field(**kwargs) -> Field:
    return Field(
        field_id=kwargs.pop("field_id", mint_id(FIELD_PREFIX)),
        type=kwargs.pop("type", "string"),
        owner_tenant_id=kwargs.pop("owner_tenant_id", TENANT),
        **kwargs,
    )


def _block(**kwargs) -> Block:
    return Block(
        block_id=kwargs.pop("block_id", mint_id(BLOCK_PREFIX)),
        namespace=kwargs.pop("namespace", "audio.technical"),
        plane=kwargs.pop("plane", Plane.ASSET),
        owner_tenant_id=kwargs.pop("owner_tenant_id", TENANT),
        **kwargs,
    )


def _mount(**kwargs) -> Mount:
    return Mount(
        mount_id=kwargs.pop("mount_id", mint_id(MOUNT_PREFIX)),
        block_id=kwargs.pop("block_id", mint_id(BLOCK_PREFIX)),
        major=kwargs.pop("major", 1),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# The id IS the key
# ---------------------------------------------------------------------------


def test_a_field_resolves_by_id_in_one_get(repo) -> None:
    field = _field(display_name="Title")
    repo.put_field(TENANT, field)
    fetched = repo.get_field(TENANT, field.field_id)
    assert fetched is not None
    assert fetched.field_id == field.field_id
    assert fetched.display_name == "Title"


def test_a_block_resolves_by_id_with_no_lookup_row(repo) -> None:
    """V1 needed a ``SCHEMAID#{id}`` row and two-to-three GetItems for this."""
    block = _block(display_name="Audio technical")
    repo.put_block(TENANT, block)
    assert repo.get_block(TENANT, block.block_id).namespace == "audio.technical"

    rows = repo.table.scan()["Items"]
    assert not [r for r in rows if str(r["SK"]).startswith("SCHEMAID#")], (
        "An id→addressing lookup row exists, which is the indirection the design "
        "removes: the id is the key, so there is nothing to look up."
    )


def test_a_profile_and_an_axis_each_resolve_by_id(repo) -> None:
    profile = SchemaProfile(profile_id=mint_id(PROFILE_PREFIX), owner_tenant_id=TENANT)
    axis = Axis(axis_id=mint_id(AXIS_PREFIX), owner_tenant_id=TENANT)
    repo.put_profile(TENANT, profile)
    repo.put_axis(TENANT, axis)
    assert repo.get_profile(TENANT, profile.profile_id).profile_id == profile.profile_id
    assert repo.get_axis(TENANT, axis.axis_id).axis_id == axis.axis_id


def test_a_block_version_keys_on_block_id_and_major(repo) -> None:
    block = _block()
    version = BlockVersion(block_id=block.block_id, major=3)
    repo.put_block_version(TENANT, version)
    assert repo.get_block_version(TENANT, block.block_id, 3).major == 3
    assert repo.get_block_version(TENANT, block.block_id, 2) is None


def test_majors_list_in_numeric_order_past_ten(repo) -> None:
    """The padding is load-bearing: unpadded, ``MAJOR#10`` sorts before ``MAJOR#2``."""
    block = _block()
    for major in (1, 2, 9, 10, 11):
        repo.put_block_version(TENANT, BlockVersion(block_id=block.block_id, major=major))
    assert [v.major for v in repo.list_block_versions(TENANT, block.block_id)] == [
        1,
        2,
        9,
        10,
        11,
    ]


def test_listing_majors_excludes_the_block_and_its_config(repo) -> None:
    """Config sorts beneath the block but outside the ``#MAJOR#`` prefix."""
    block = _block()
    repo.put_block(TENANT, block)
    repo.put_block_config(TENANT, block.block_id, BlockConfig())
    repo.put_block_version(TENANT, BlockVersion(block_id=block.block_id, major=1))
    versions = repo.list_block_versions(TENANT, block.block_id)
    assert [v.major for v in versions] == [1]


# ---------------------------------------------------------------------------
# GSI shape corrections
# ---------------------------------------------------------------------------


def test_gsi1sk_carries_the_status_and_no_grain_prefix(repo) -> None:
    """Status stays (the coupling is deliberate); ``GRAIN#`` goes."""
    block = _block(status=BlockStatus.DEPRECATED)
    repo.put_block(TENANT, block)
    item = repo.table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": f"BLOCK#{block.block_id}"})[
        "Item"
    ]
    assert item["GSI1SK"].startswith("STATUS#deprecated#")
    assert "GRAIN#" not in item["GSI1SK"]


def test_gsi2pk_carries_no_scope_segment(repo) -> None:
    """A namespace is unique per tenant on its own."""
    block = _block(namespace="audio.technical")
    repo.put_block(TENANT, block)
    item = repo.table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": f"BLOCK#{block.block_id}"})[
        "Item"
    ]
    assert item["GSI2PK"] == f"TENANT#{TENANT}#NS#audio.technical"
    assert "#asset#" not in item["GSI2PK"]


def test_a_status_change_rewrites_the_listing_key_in_the_same_write(repo) -> None:
    """Otherwise the block stays listed under its old status forever."""
    block = _block(status=BlockStatus.ACTIVE)
    repo.put_block(TENANT, block)
    repo.set_block_status(TENANT, block, BlockStatus.DEPRECATED, "2026-08-25T00:00:00Z")

    item = repo.table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": f"BLOCK#{block.block_id}"})[
        "Item"
    ]
    assert item["status"] == "deprecated"
    assert item["GSI1SK"].startswith("STATUS#deprecated#")
    assert [b.block_id for b in repo.list_blocks(TENANT, status="active")] == []
    assert [b.block_id for b in repo.list_blocks(TENANT, status="deprecated")] == [block.block_id]


def test_a_block_resolves_by_namespace_through_gsi2(repo) -> None:
    block = _block(namespace="video.technical")
    repo.put_block(TENANT, block)
    repo.put_block_version(TENANT, BlockVersion(block_id=block.block_id, major=1))
    found = repo.get_block_by_namespace(TENANT, "video.technical")
    assert found is not None
    assert found.block_id == block.block_id


# ---------------------------------------------------------------------------
# Uniqueness is a conditional put, never a read-then-write
# ---------------------------------------------------------------------------


def test_a_supplied_field_id_cannot_be_claimed_twice(repo) -> None:
    field = _field()
    repo.put_field(TENANT, field)
    with pytest.raises(FieldIdCollisionError) as exc:
        repo.put_field(TENANT, _field(field_id=field.field_id, type="number"))
    assert exc.value.error_code == "SCHEMA-042"


def test_an_unconditional_write_can_still_overwrite_deliberately(repo) -> None:
    """The seeder re-runs on every deploy; a refusal there would fail a redeploy."""
    field = _field(display_name="First")
    repo.put_field(TENANT, field)
    repo.put_field(TENANT, _field(field_id=field.field_id, display_name="Second"), expect_new=False)
    assert repo.get_field(TENANT, field.field_id).display_name == "Second"


def test_a_namespace_can_be_claimed_once(repo) -> None:
    first = _block(namespace="audio.transcript")
    second = _block(namespace="audio.transcript")
    repo.claim_namespace(TENANT, "audio.transcript", first.block_id)
    with pytest.raises(BlockNamespaceCollisionError) as exc:
        repo.claim_namespace(TENANT, "audio.transcript", second.block_id)
    assert exc.value.error_code == "SCHEMA-043"


def test_reclaiming_a_namespace_for_the_same_block_is_idempotent(repo) -> None:
    """A retried create is not a collision — and the seeder retries by design."""
    block = _block(namespace="audio.transcript")
    repo.claim_namespace(TENANT, "audio.transcript", block.block_id)
    repo.claim_namespace(TENANT, "audio.transcript", block.block_id)
    assert repo.get_namespace_claim(TENANT, "audio.transcript") == block.block_id


def test_the_same_namespace_is_claimable_in_a_different_tenant(repo) -> None:
    """Uniqueness is per tenant: the claim row lives in the tenant partition."""
    one = _block(namespace="audio.transcript")
    two = _block(namespace="audio.transcript", owner_tenant_id=OTHER_TENANT)
    repo.claim_namespace(TENANT, "audio.transcript", one.block_id)
    repo.claim_namespace(OTHER_TENANT, "audio.transcript", two.block_id)
    assert repo.get_namespace_claim(TENANT, "audio.transcript") == one.block_id
    assert repo.get_namespace_claim(OTHER_TENANT, "audio.transcript") == two.block_id


# ---------------------------------------------------------------------------
# Mounts, including the slot key
# ---------------------------------------------------------------------------


def test_a_mount_keys_on_profile_and_path_not_on_the_block(repo) -> None:
    """Two blocks at one path is conflict class 4 — the key must not permit it."""
    profile_id = mint_id(PROFILE_PREFIX)
    first = _mount(path="technical.audio")
    second = _mount(path="technical.audio")
    assert mount_sort_key(profile_id, first) == mount_sort_key(profile_id, second)


def test_a_slot_mount_keys_on_its_binding_tuple_and_not_on_a_path(repo) -> None:
    """Its absolute path is derived per parent mount, so it stores none."""
    profile_id = mint_id(PROFILE_PREFIX)
    slot = _mount(
        kind=MountKind.SLOT,
        parent_block_id="blk-parent",
        slot_name="ext",
    )
    key = mount_sort_key(profile_id, slot)
    assert key.startswith(f"PROFILE#{profile_id}#SLOT#blk-parent#ext#")
    assert "#MOUNT#" not in key


def test_a_profile_read_carries_its_mounts(repo) -> None:
    """A profile without its mounts composes to nothing, which is not a partial answer."""
    profile = SchemaProfile(profile_id=mint_id(PROFILE_PREFIX), owner_tenant_id=TENANT)
    repo.put_profile(TENANT, profile)
    repo.put_mount(TENANT, profile.profile_id, _mount(path="technical.audio"))
    repo.put_mount(
        TENANT,
        profile.profile_id,
        _mount(kind=MountKind.SLOT, parent_block_id="blk-parent", slot_name="ext"),
    )
    fetched = repo.get_profile(TENANT, profile.profile_id)
    assert len(fetched.mounts) == 2
    assert {m.kind for m in fetched.mounts} == {MountKind.PATH, MountKind.SLOT}


def test_listing_mounts_does_not_return_the_profile_row(repo) -> None:
    """A ``PROFILE#{id}#`` prefix would sweep the profile in; two prefixes do not."""
    profile = SchemaProfile(profile_id=mint_id(PROFILE_PREFIX), owner_tenant_id=TENANT)
    repo.put_profile(TENANT, profile)
    repo.put_mount(TENANT, profile.profile_id, _mount(path="a"))
    mounts = repo.list_mounts(TENANT, profile.profile_id)
    assert len(mounts) == 1
    assert mounts[0].path == "a"


def test_the_root_mount_is_addressable_at_the_empty_path(repo) -> None:
    profile_id = mint_id(PROFILE_PREFIX)
    root = _mount(path="")
    repo.put_mount(TENANT, profile_id, root)
    fetched = repo.get_mount(TENANT, profile_id, "")
    assert fetched is not None
    assert fetched.is_root is True


def test_a_mount_can_be_deleted_by_its_key(repo) -> None:
    profile_id = mint_id(PROFILE_PREFIX)
    mount = _mount(path="technical.audio")
    repo.put_mount(TENANT, profile_id, mount)
    repo.delete_mount(TENANT, profile_id, mount)
    assert repo.get_mount(TENANT, profile_id, "technical.audio") is None


# ---------------------------------------------------------------------------
# Block config (the instance plane)
# ---------------------------------------------------------------------------


def test_block_config_round_trips_with_its_promotion_policy(repo) -> None:
    block = _block()
    config = BlockConfig(
        versioning_enabled=False,
        promotion_policy=PromotionPolicy(write_mode=WriteMode.GATED, confidence_threshold=0.8),
    )
    repo.put_block_config(TENANT, block.block_id, config)
    fetched = repo.get_block_config(TENANT, block.block_id)
    assert fetched.versioning_enabled is False
    assert fetched.promotion_policy.write_mode is WriteMode.GATED
    assert float(fetched.promotion_policy.confidence_threshold) == pytest.approx(0.8)


def test_a_fractional_threshold_survives_the_float_to_decimal_conversion(repo) -> None:
    """boto3 raises on the first float it meets, arbitrarily deep in the item."""
    block = _block()
    repo.put_block_config(
        TENANT,
        block.block_id,
        BlockConfig(promotion_policy=PromotionPolicy(confidence_threshold=0.55)),
    )
    fetched = repo.get_block_config(TENANT, block.block_id)
    assert float(fetched.promotion_policy.confidence_threshold) == pytest.approx(0.55)


def test_a_numeric_field_constraint_survives_the_same_conversion(repo) -> None:
    field = _field(type="number", constraints={"minimum": 0.5, "maximum": 1.5})
    repo.put_field(TENANT, field)
    fetched = repo.get_field(TENANT, field.field_id)
    assert float(fetched.constraints["minimum"]) == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


def test_records_are_invisible_across_tenants(repo) -> None:
    field = _field()
    block = _block()
    repo.put_field(TENANT, field)
    repo.put_block(TENANT, block)
    assert repo.get_field(OTHER_TENANT, field.field_id) is None
    assert repo.get_block(OTHER_TENANT, block.block_id) is None
    assert repo.list_blocks(OTHER_TENANT) == []
    assert repo.get_block_by_namespace(OTHER_TENANT, block.namespace) is None


# ---------------------------------------------------------------------------
# The reverse-dependency index (semantics owned by 7.3)
# ---------------------------------------------------------------------------


def test_dependents_are_listable_by_target(repo) -> None:
    repo.put_dependent(TENANT, "blk-a@1", "prf-one", {"kind": "mount"})
    repo.put_dependent(TENANT, "blk-a@1", "prf-two", {"kind": "mount"})
    repo.put_dependent(TENANT, "blk-b@1", "prf-three", {"kind": "mount"})
    dependents = {row["dependent"] for row in repo.list_dependents(TENANT, "blk-a@1")}
    assert dependents == {"prf-one", "prf-two"}


def test_a_dependent_can_be_withdrawn(repo) -> None:
    repo.put_dependent(TENANT, "blk-a@1", "prf-one")
    repo.delete_dependent(TENANT, "blk-a@1", "prf-one")
    assert repo.list_dependents(TENANT, "blk-a@1") == []


# ---------------------------------------------------------------------------
# Round trips that carry a real payload
# ---------------------------------------------------------------------------


def test_a_published_major_round_trips_with_its_snapshot(repo) -> None:
    """The snapshot is what makes the major reproducible, so it must persist."""
    field = _field(type="number", unit="Hz")
    version = BlockVersion(
        block_id=mint_id(BLOCK_PREFIX),
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[BlockFieldReference(field_id=field.field_id, name="sampleRate", required=True)],
        field_snapshot=[field],
        content_hash="abc123",
        published_at="2026-08-25T00:00:00Z",
    )
    repo.put_block_version(TENANT, version)
    fetched = repo.get_block_version(TENANT, version.block_id, 1)
    assert fetched.field_snapshot[0].unit == "Hz"
    assert fetched.fields[0].name == "sampleRate"
    assert fetched.fields[0].required is True
    assert fetched.content_hash == "abc123"
    assert fetched.is_pinnable is True


def test_a_block_round_trips_with_its_presentation(repo) -> None:
    block = _block(
        presentation=Presentation(group="Technical", group_order=2, icon="waveform", order=1)
    )
    repo.put_block(TENANT, block)
    fetched = repo.get_block(TENANT, block.block_id)
    assert fetched.presentation.group == "Technical"
    assert fetched.presentation.group_order == 2


def test_a_mount_round_trips_with_its_cardinality_and_revision(repo) -> None:
    profile_id = mint_id(PROFILE_PREFIX)
    mount = _mount(
        path="technical.audio",
        cardinality=Cardinality.MANY,
        purposes=["proxy", "still"],
        required=True,
        revision=7,
        tightenings={"codec": {"enum": ["aac"]}},
    )
    repo.put_mount(TENANT, profile_id, mount)
    fetched = repo.get_mount(TENANT, profile_id, "technical.audio")
    assert fetched.cardinality is Cardinality.MANY
    assert fetched.purposes == ["proxy", "still"]
    assert fetched.revision == 7
    assert fetched.tightenings == {"codec": {"enum": ["aac"]}}


def test_an_axis_round_trips_with_its_values_and_fallback(repo) -> None:
    axis = Axis(
        axis_id=mint_id(AXIS_PREFIX),
        owner_tenant_id=TENANT,
        exclusive=True,
        values=["mov", "mxf", "unknown"],
        fallback_value="unknown",
    )
    repo.put_axis(TENANT, axis)
    fetched = repo.get_axis(TENANT, axis.axis_id)
    assert fetched.exclusive is True
    assert fetched.fallback_value == "unknown"


def test_a_system_field_round_trips_without_an_owner_tenant(repo) -> None:
    field = Field(field_id=mint_id(FIELD_PREFIX), type="string", origin=Origin.SYSTEM)
    repo.put_field(TENANT, field)
    fetched = repo.get_field(TENANT, field.field_id)
    assert fetched.origin is Origin.SYSTEM
    assert fetched.owner_tenant_id is None


# ---------------------------------------------------------------------------
# The (blockId, fieldName) lookup the authoring UI needs
# ---------------------------------------------------------------------------


def test_a_field_name_resolves_to_its_id_from_the_version_item(repo) -> None:
    """Read off the item, not a GSI: the item is where uniqueness is enforced."""
    block_id = mint_id(BLOCK_PREFIX)
    title = mint_id(FIELD_PREFIX)
    caption = mint_id(FIELD_PREFIX)
    repo.put_block_version(
        TENANT,
        BlockVersion(
            block_id=block_id,
            major=1,
            fields=[
                BlockFieldReference(field_id=title, name="title"),
                BlockFieldReference(field_id=caption, name="caption"),
            ],
        ),
    )
    assert repo.resolve_field_id_by_name(TENANT, block_id, 1, "title") == title
    assert repo.resolve_field_id_by_name(TENANT, block_id, 1, "caption") == caption
    assert repo.resolve_field_id_by_name(TENANT, block_id, 1, "nope") is None


def test_the_same_name_resolves_differently_across_majors(repo) -> None:
    """A rename mints a new major, so "latest" would answer the wrong question."""
    block_id = mint_id(BLOCK_PREFIX)
    old_id = mint_id(FIELD_PREFIX)
    new_id = mint_id(FIELD_PREFIX)
    repo.put_block_version(
        TENANT,
        BlockVersion(
            block_id=block_id,
            major=1,
            fields=[BlockFieldReference(field_id=old_id, name="bitrate")],
        ),
    )
    repo.put_block_version(
        TENANT,
        BlockVersion(
            block_id=block_id,
            major=2,
            fields=[BlockFieldReference(field_id=new_id, name="bitrate")],
        ),
    )
    assert repo.resolve_field_id_by_name(TENANT, block_id, 1, "bitrate") == old_id
    assert repo.resolve_field_id_by_name(TENANT, block_id, 2, "bitrate") == new_id


def test_resolving_a_name_on_a_missing_major_is_none_not_an_error(repo) -> None:
    assert repo.resolve_field_id_by_name(TENANT, mint_id(BLOCK_PREFIX), 9, "title") is None


# ---------------------------------------------------------------------------
# The seeded catalog is visible to a tenant through EVERY read, not just some
# ---------------------------------------------------------------------------
#
# The V2 catalog lives once in the SYSTEM partition, and each read has to opt into seeing it. Four
# reads did not, and each answered "nothing here" — indistinguishable from an empty catalog, so all
# four were found by using the product rather than by the suite. These pin the ones that were
# missing; `test_record_repository_keys.py` pins that a fifth cannot be added silently.

SYSTEM = "SYSTEM"


def _system_block(repo, namespace: str, *, block_id: str | None = None) -> Block:
    block = Block(
        block_id=block_id or mint_id(BLOCK_PREFIX),
        namespace=namespace,
        plane=Plane.ASSET,
        origin=Origin.SYSTEM,
        status=BlockStatus.ACTIVE,
        latest_major=1,
    )
    repo.put_block(SYSTEM, block)
    repo.claim_namespace(SYSTEM, namespace, block.block_id)
    return block


class TestASystemBlocksMajorsAreVisibleToATenant:
    """``GET /schemas/blocks/{id}/versions`` answered 0 for all fourteen catalog blocks while
    their fourteen ACTIVE majors sat in the system partition. An author choosing which major to
    mount saw none, and a UI could only conclude the block had never been published."""

    def test_a_tenant_sees_a_system_blocks_versions(self, repo) -> None:
        block = _system_block(repo, "technical.video")
        repo.put_block_version(
            SYSTEM,
            BlockVersion(block_id=block.block_id, major=1, status=VersionStatus.ACTIVE),
        )

        versions = repo.list_block_versions(TENANT, block.block_id)
        assert [v.major for v in versions] == [1]

    def test_majors_come_back_ascending(self, repo) -> None:
        block = _system_block(repo, "technical.audio")
        for major in (2, 1, 3):
            repo.put_block_version(
                SYSTEM,
                BlockVersion(block_id=block.block_id, major=major, status=VersionStatus.ACTIVE),
            )

        assert [v.major for v in repo.list_block_versions(TENANT, block.block_id)] == [1, 2, 3]

    def test_a_tenants_own_versions_are_not_mixed_with_the_platforms(self, repo) -> None:
        """Fallback, not merge. Two field sets claiming one pinnable token is not a shadowing
        question with a good answer, so the owner's set answers whole."""
        block = _system_block(repo, "technical.image")
        repo.put_block_version(
            SYSTEM,
            BlockVersion(block_id=block.block_id, major=1, status=VersionStatus.ACTIVE),
        )
        own = Block(
            block_id=mint_id(BLOCK_PREFIX),
            namespace="acme.editorial",
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
            status=BlockStatus.ACTIVE,
        )
        repo.put_block(TENANT, own)
        repo.put_block_version(
            TENANT, BlockVersion(block_id=own.block_id, major=7, status=VersionStatus.DRAFT)
        )

        assert [v.major for v in repo.list_block_versions(TENANT, own.block_id)] == [7]
        assert [v.major for v in repo.list_block_versions(TENANT, block.block_id)] == [1]

    def test_a_tenant_block_with_no_majors_reads_empty_not_the_catalogs(self, repo) -> None:
        own = Block(
            block_id=mint_id(BLOCK_PREFIX),
            namespace="acme.fresh",
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
            status=BlockStatus.ACTIVE,
        )
        repo.put_block(TENANT, own)
        assert repo.list_block_versions(TENANT, own.block_id) == []


class TestASystemBlocksConfigIsVisibleToATenant:
    """The quietest of the four, precisely because every caller substitutes a default
    ``BlockConfig()`` for ``None`` — so a seeded block reported platform defaults CONFIDENTLY, and
    nothing looked wrong until a promotion policy failed to apply."""

    def test_a_tenant_reads_a_system_blocks_stored_config(self, repo) -> None:
        block = _system_block(repo, "technical.general")
        repo.put_block_config(SYSTEM, block.block_id, BlockConfig(versioning_enabled=False))

        config = repo.get_block_config(TENANT, block.block_id)
        assert config is not None
        assert config.versioning_enabled is False

    def test_a_tenants_own_config_shadows_the_platforms(self, repo) -> None:
        block = _system_block(repo, "provenance.probe")
        repo.put_block_config(SYSTEM, block.block_id, BlockConfig(versioning_enabled=False))
        repo.put_block_config(TENANT, block.block_id, BlockConfig(versioning_enabled=True))

        config = repo.get_block_config(TENANT, block.block_id)
        assert config is not None
        assert config.versioning_enabled is True


class TestASystemBlockResolvesByNamespaceForATenant:
    """``GSI2PK`` embeds the tenant, so the tenant-only form answered ``None`` for every seeded
    lane. That stopped being cosmetic when ``namespaces.py`` started resolving a V2 segment
    block's ``granularityPolicy`` through this method: a platform-authored lane with no V1
    binding surfaced no policy, which the config route cannot tell apart from "declares none"
    — so the lane indexes at source grain with its target and padding inert.

    The exemption in ``test_record_repository_keys.py`` said "no production caller; GSI2
    coverage only". It was true when written, which is exactly how an allowlist rots.
    """

    def test_a_tenant_resolves_a_system_block_by_namespace(self, repo) -> None:
        block = _system_block(repo, "audio.transcript")
        found = repo.get_block_by_namespace(TENANT, "audio.transcript")
        assert found is not None
        assert found.block_id == block.block_id

    def test_a_tenants_own_block_wins(self, repo) -> None:
        """Tenant-first, so the catalog can never mask a tenant's own record — and if a tenant
        does hold a block at a namespace, that is the one its instances validate against."""
        _system_block(repo, "scenes.beat", block_id=mint_id(BLOCK_PREFIX))
        own = Block(
            block_id=mint_id(BLOCK_PREFIX),
            namespace="scenes.beat",
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
            status=BlockStatus.ACTIVE,
        )
        repo.put_block(TENANT, own)

        found = repo.get_block_by_namespace(TENANT, "scenes.beat")
        assert found is not None
        assert found.block_id == own.block_id

    def test_an_unknown_namespace_is_still_none(self, repo) -> None:
        assert repo.get_block_by_namespace(TENANT, "nobody.owns.this") is None


class TestATenantMayNotClaimAPlatformNamespace:
    """The claim row's key includes the tenant, so its conditional put constrains one partition:
    a tenant claiming ``technical.video`` wrote to its own key while the platform's sat under
    SYSTEM, and both succeeded. Not a cosmetic duplicate — a namespace IS the identity and
    the generated mapping path, so two blocks at one namespace write into the same
    ``metadata.{namespace}.*`` path in a shared index."""

    def test_a_platform_owned_namespace_is_refused(self, repo) -> None:
        _system_block(repo, "technical.video")
        with pytest.raises(BlockNamespaceCollisionError) as exc:
            repo.claim_namespace(TENANT, "technical.video", mint_id(BLOCK_PREFIX))
        assert "platform catalog" in str(exc.value)

    def test_the_refusal_names_the_owning_block_and_the_way_forward(self, repo) -> None:
        """ "Already claimed" leaves an author with nowhere to go. The message names the platform
        block and the two supported routes: mount it, or extend it through its slot."""
        block = _system_block(repo, "technical.audio")
        with pytest.raises(BlockNamespaceCollisionError) as exc:
            repo.claim_namespace(TENANT, "technical.audio", mint_id(BLOCK_PREFIX))
        message = str(exc.value)
        assert block.block_id in message
        assert "Mount" in message

    def test_an_unclaimed_namespace_is_still_available(self, repo) -> None:
        block_id = mint_id(BLOCK_PREFIX)
        repo.claim_namespace(TENANT, "acme.editorial", block_id)
        assert repo.get_namespace_claim(TENANT, "acme.editorial") == block_id

    def test_the_platform_may_still_claim_its_own(self, repo) -> None:
        """The guard is about tenants. The seeder re-runs on every deploy and must stay
        idempotent, so a re-claim by the same block from SYSTEM is a no-op, not a collision."""
        block_id = mint_id(BLOCK_PREFIX)
        repo.claim_namespace(SYSTEM, "technical.video", block_id)
        repo.claim_namespace(SYSTEM, "technical.video", block_id)
        assert repo.get_namespace_claim(SYSTEM, "technical.video") == block_id

    def test_the_same_tenant_block_may_reclaim_its_own_namespace(self, repo) -> None:
        block_id = mint_id(BLOCK_PREFIX)
        repo.claim_namespace(TENANT, "acme.editorial", block_id)
        repo.claim_namespace(TENANT, "acme.editorial", block_id)

    def test_two_tenant_blocks_at_one_namespace_are_still_refused(self, repo) -> None:
        repo.claim_namespace(TENANT, "acme.editorial", mint_id(BLOCK_PREFIX))
        with pytest.raises(BlockNamespaceCollisionError):
            repo.claim_namespace(TENANT, "acme.editorial", mint_id(BLOCK_PREFIX))

    def test_two_tenants_may_each_claim_the_same_private_namespace(self, repo) -> None:
        """Tenant namespaces are per-tenant vocabulary; only the platform's are shared."""
        repo.claim_namespace(TENANT, "acme.editorial", mint_id(BLOCK_PREFIX))
        repo.claim_namespace(OTHER_TENANT, "acme.editorial", mint_id(BLOCK_PREFIX))

    def test_a_tenant_asking_who_owns_a_platform_namespace_is_told(self, repo) -> None:
        """ "Nobody" is an invitation to claim it, which `claim_namespace` then refuses — so the
        reader must answer with the platform block rather than with None."""
        block = _system_block(repo, "descriptive.base")
        assert repo.get_namespace_claim(TENANT, "descriptive.base") == block.block_id


class TestABlockListingIsTheSameSetHoweverItIsFiltered:
    """``GET /schemas/blocks`` answered 14 and ``?status=active`` answered 0, on a catalog whose
    every block is active. The merge was skipped whenever ANY status was supplied — the narrower
    question got the emptier answer."""

    def test_a_status_filter_still_sees_the_catalog(self, repo) -> None:
        _system_block(repo, "technical.video")
        _system_block(repo, "technical.audio")

        unfiltered = repo.list_blocks(TENANT)
        active = repo.list_blocks(TENANT, status=str(BlockStatus.ACTIVE))
        assert len(unfiltered) == 2
        assert {b.namespace for b in active} == {"technical.video", "technical.audio"}

    def test_a_status_the_catalog_does_not_hold_excludes_it(self, repo) -> None:
        """Correct answer, not a hole: every seeded block is ACTIVE, so filtering for
        `archived` legitimately excludes the whole catalog."""
        _system_block(repo, "technical.video")
        assert repo.list_blocks(TENANT, status=str(BlockStatus.ARCHIVED)) == []


class TestABlocksDisplayNameHasATimeline:
    """``namespace`` is identity and never changes; ``display_name`` is a label with a
    history. Create and rename write the ``NAMEREV#`` row in the same transaction."""

    def test_create_writes_revision_one_with_the_namespace_as_coordinate(self, repo) -> None:
        block = repo.create_block(
            TENANT, _block(namespace="editorial.stories", display_name="Stories", created_by="u1")
        )
        assert block.name_revision == 1
        [first] = repo.list_block_name_history(TENANT, block.block_id)
        assert first["resource"] == {"kind": "block", "id": block.block_id}
        assert (first["revision"], first["name"], first["previousName"], first["reason"]) == (
            1,
            "Stories",
            None,
            "created",
        )
        assert first["coordinate"] == "editorial.stories" and first["changedBy"] == "u1"

    def test_rename_appends_and_conditions_on_the_revision(self, repo) -> None:
        block = repo.create_block(TENANT, _block(display_name="Stories"))
        renamed = repo.rename_block(TENANT, block, "Story segments", changed_by="u2")
        assert (renamed.display_name, renamed.name_revision) == ("Story segments", 2)
        assert repo.get_block(TENANT, block.block_id).display_name == "Story segments"
        history = repo.list_block_name_history(TENANT, block.block_id)
        assert [(h["revision"], h["name"], h["previousName"]) for h in history] == [
            (1, "Stories", None),
            (2, "Story segments", "Stories"),
        ]
        # The caller still holding revision 1 loses, and records nothing.
        with pytest.raises(repo._conflict_exc):
            repo.rename_block(TENANT, block, "Another", changed_by="u3")
        assert len(repo.list_block_name_history(TENANT, block.block_id)) == 2

    def test_superseded_revision_keeps_the_name_and_points_at_the_copy(self, repo) -> None:
        block = repo.create_block(TENANT, _block(namespace="editorial.stories.pegasus"))
        retired = repo.record_block_superseded(
            TENANT, block, superseded_by="blk-new", changed_by="u"
        )
        assert retired.superseded_by == "blk-new" and retired.name_revision == 2
        last = repo.list_block_name_history(TENANT, block.block_id)[-1]
        assert last["reason"] == "superseded" and last["name"] == block.display_name
        assert repo.get_block(TENANT, block.block_id).superseded_by == "blk-new"

    def test_a_system_blocks_timeline_is_visible_to_a_tenant(self, repo) -> None:
        block = repo.create_block(
            SYSTEM, _block(owner_tenant_id=None, origin=Origin.SYSTEM, display_name="Technical")
        )
        assert [h["name"] for h in repo.list_block_name_history(TENANT, block.block_id)] == [
            "Technical"
        ]

    def test_variant_of_round_trips(self, repo) -> None:
        canonical = repo.create_block(TENANT, _block(namespace="editorial.stories"))
        variant = repo.create_block(
            TENANT,
            _block(
                namespace="editorial.stories.pegasus",
                variant_of=VariantOf(block_id=canonical.block_id, method="pegasus"),
            ),
        )
        stored = repo.get_block(TENANT, variant.block_id)
        assert stored.variant_of == VariantOf(block_id=canonical.block_id, method="pegasus")
