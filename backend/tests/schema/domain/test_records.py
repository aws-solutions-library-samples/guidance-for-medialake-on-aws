"""The six V2 records.

These assert the invariants the records exist to carry, not their field lists: a
test that only checks "``Block`` has a ``namespace`` attribute" passes on a model
that lets you rename it, which is the one thing the design forbids.
"""

from __future__ import annotations

import pytest
from domain.errors import (
    DuplicateFieldNameError,
    OpaqueIdRequiredError,
    SchemaValidationError,
)
from domain.identifiers import (
    BLOCK_PREFIX,
    FIELD_PREFIX,
    ID_PREFIXES,
    mint_id,
    resolve_supplied_id,
    validate_supplied_id,
)
from domain.records import (
    SEMANTIC_FIELD_ATTRIBUTES,
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Capability,
    CapabilityEntry,
    Field,
    Presentation,
    block_major_token,
)
from domain.vocabulary import (
    GOVERNED_PLANE_SCOPES,
    BlockStatus,
    Origin,
    Plane,
    Rung,
    Scope,
    VersionStatus,
)

# ---------------------------------------------------------------------------
# Plane and scope
# ---------------------------------------------------------------------------


def test_plane_has_exactly_two_values() -> None:
    """Two planes where V1 had three grains.

    ``observation`` was never a storage shape (it became ``is_output_contract``)
    and ``representation`` is a block *scope*, not a plane. If a third plane
    value ever appears, the grain conflation has come back.
    """
    assert {p.value for p in Plane} == {"asset", "segment"}


def test_governed_plane_scopes_is_keyed_by_plane_not_grain() -> None:
    """The (scope, plane) pairs replace V1's (scope, grain) triples."""
    for scope, plane in GOVERNED_PLANE_SCOPES:
        assert isinstance(scope, Scope)
        assert isinstance(plane, Plane)
    assert (Scope.ASSET, Plane.SEGMENT) in GOVERNED_PLANE_SCOPES
    assert (Scope.ENTITY, Plane.ASSET) in GOVERNED_PLANE_SCOPES


def _block(scope: Scope) -> Block:
    return Block(
        block_id=mint_id(BLOCK_PREFIX), namespace="acme.tech", plane=Plane.ASSET, scope=scope
    )


# ---------------------------------------------------------------------------
# Field references are bare ids
# ---------------------------------------------------------------------------


def test_a_field_reference_has_no_major_and_no_field_version() -> None:
    """``@major`` named an entity that does not exist."""
    ref = BlockFieldReference(field_id=mint_id(FIELD_PREFIX), name="sampleRate")
    assert not hasattr(ref, "major")
    assert not hasattr(ref, "field_major")
    assert "@" not in ref.field_id


def test_the_wire_name_lives_on_the_reference_not_on_the_field() -> None:
    """One field, two blocks, two names."""
    field = Field(field_id=mint_id(FIELD_PREFIX), type="number", owner_tenant_id="t-1")
    assert not hasattr(field, "name")
    first = BlockFieldReference(field_id=field.field_id, name="sampleRate")
    second = BlockFieldReference(field_id=field.field_id, name="samplingFrequency")
    assert first.field_id == second.field_id
    assert first.name != second.name


def test_semantic_attributes_exclude_presentation() -> None:
    """The freeze has to be narrow enough to be acceptable in practice."""
    assert "type" in SEMANTIC_FIELD_ATTRIBUTES
    assert "constraints" in SEMANTIC_FIELD_ATTRIBUTES
    assert "capability_floor" in SEMANTIC_FIELD_ATTRIBUTES
    assert "display_name" not in SEMANTIC_FIELD_ATTRIBUTES
    assert "description" not in SEMANTIC_FIELD_ATTRIBUTES


def test_a_field_pinned_by_a_published_major_is_immutable_by_derivation() -> None:
    """``immutable`` cannot disagree with the evidence for it."""
    field = Field(
        field_id=mint_id(FIELD_PREFIX),
        type="string",
        owner_tenant_id="t-1",
        immutable=False,
        referenced_by_published_majors=["blk-x@1"],
    )
    assert field.immutable is True


def test_semantic_attributes_returns_the_hashable_subset() -> None:
    field = Field(
        field_id=mint_id(FIELD_PREFIX),
        type="enum",
        owner_tenant_id="t-1",
        constraints={"enum": ["a", "b"]},
        unit="Hz",
        display_name="Sample rate",
    )
    semantic = field.semantic_attributes()
    assert set(semantic) == set(SEMANTIC_FIELD_ATTRIBUTES)
    assert semantic["constraints"] == {"enum": ["a", "b"]}
    assert "display_name" not in semantic


# ---------------------------------------------------------------------------
# Origin is an attribute, never inferred
# ---------------------------------------------------------------------------


def test_a_tenant_field_must_name_its_owner() -> None:
    with pytest.raises(SchemaValidationError) as exc:
        Field(field_id=mint_id(FIELD_PREFIX), type="string", origin=Origin.TENANT)
    assert "ownerTenantId" in str(exc.value)


def test_a_system_field_must_not_name_an_owner() -> None:
    with pytest.raises(SchemaValidationError):
        Field(
            field_id=mint_id(FIELD_PREFIX),
            type="string",
            origin=Origin.SYSTEM,
            owner_tenant_id="t-1",
        )


def test_a_system_field_needs_no_owner() -> None:
    field = Field(field_id=mint_id(FIELD_PREFIX), type="string", origin=Origin.SYSTEM)
    assert field.owner_tenant_id is None


# ---------------------------------------------------------------------------
# Namespace and plane are identity
# ---------------------------------------------------------------------------


def test_a_block_carries_three_distinct_name_ish_attributes() -> None:
    block = Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace="audio.technical",
        plane=Plane.ASSET,
        owner_tenant_id="t-1",
        display_name="Audio technical",
    )
    assert block.block_id.startswith(BLOCK_PREFIX)
    assert block.namespace == "audio.technical"
    assert block.display_name == "Audio technical"


def test_the_block_stamp_is_built_from_the_namespace_never_the_display_name() -> None:
    """The stamp is joined on, so it must not follow a mutable label."""
    block = Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace="audio.technical",
        plane=Plane.ASSET,
        owner_tenant_id="t-1",
        display_name="Something Else Entirely",
    )
    assert block.major_token(2) == "audio.technical@2"
    assert block_major_token("audio.technical", 2) == "audio.technical@2"


def test_presentation_is_accepted_on_every_scope() -> None:
    """SCHEMA-026's presentation branch is removed, not extended."""
    for scope in ("asset", "entity", "collection", "relationship"):
        block = Block(
            block_id=mint_id(BLOCK_PREFIX),
            namespace=f"ns.{scope}",
            plane=Plane.ASSET,
            owner_tenant_id="t-1",
            scope=scope,
            presentation=Presentation(group="Technical", icon="waveform"),
        )
        assert block.presentation.group == "Technical"


# ---------------------------------------------------------------------------
# The BlockVersion snapshot and its lifecycle
# ---------------------------------------------------------------------------


def test_two_field_references_cannot_share_a_wire_name() -> None:
    """SCHEMA-045, checked on the item itself and not against a GSI."""
    with pytest.raises(DuplicateFieldNameError) as exc:
        BlockVersion(
            block_id="blk-x",
            major=1,
            fields=[
                BlockFieldReference(field_id=mint_id(FIELD_PREFIX), name="bitrate"),
                BlockFieldReference(field_id=mint_id(FIELD_PREFIX), name="bitrate"),
            ],
        )
    assert exc.value.error_code == "SCHEMA-045"


def test_the_same_field_id_twice_under_one_name_is_not_a_collision() -> None:
    """Idempotent restatement of one reference is not two fields."""
    field_id = mint_id(FIELD_PREFIX)
    version = BlockVersion(
        block_id="blk-x",
        major=1,
        fields=[
            BlockFieldReference(field_id=field_id, name="bitrate"),
            BlockFieldReference(field_id=field_id, name="bitrate"),
        ],
    )
    assert len(version.fields) == 2


def test_a_draft_cannot_carry_a_field_snapshot() -> None:
    """The snapshot is taken at draft->active; earlier it would pin live edits."""
    field = Field(field_id=mint_id(FIELD_PREFIX), type="string", owner_tenant_id="t-1")
    with pytest.raises(SchemaValidationError) as exc:
        BlockVersion(block_id="blk-x", major=1, status=VersionStatus.DRAFT, field_snapshot=[field])
    assert "draft" in str(exc.value)


def test_an_active_major_carries_the_snapshot_that_makes_it_reproducible() -> None:
    field = Field(field_id=mint_id(FIELD_PREFIX), type="string", owner_tenant_id="t-1")
    version = BlockVersion(
        block_id="blk-x",
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[BlockFieldReference(field_id=field.field_id, name="title")],
        field_snapshot=[field],
        content_hash="deadbeef",
    )
    assert version.field_snapshot[0].field_id == field.field_id
    assert version.content_hash == "deadbeef"


@pytest.mark.parametrize(
    ("status", "pinnable", "resolvable"),
    [
        (VersionStatus.DRAFT, False, False),
        (VersionStatus.ACTIVE, True, True),
        (VersionStatus.DEPRECATED, False, True),
        (VersionStatus.ARCHIVED, False, False),
    ],
)
def test_only_active_is_newly_pinnable_while_deprecated_still_resolves(
    status: VersionStatus, pinnable: bool, resolvable: bool
) -> None:
    """That gap IS the difference between deprecate and archive."""
    version = BlockVersion(block_id="blk-x", major=1, status=status)
    assert version.is_pinnable is pinnable
    assert version.is_resolvable is resolvable


def test_superseded_marks_an_older_row_of_a_live_major() -> None:
    """A minor or patch supersedes the previous row of its major; a new major supersedes
    nothing."""
    assert {s.value for s in VersionStatus} == {
        "draft",
        "active",
        "superseded",
        "deprecated",
        "archived",
    }


def test_block_status_is_the_lineage_status_and_has_no_draft() -> None:
    """A lineage is never a draft — its first major is."""
    assert {s.value for s in BlockStatus} == {"active", "deprecated", "archived"}


# ---------------------------------------------------------------------------
# Revisions
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Applies to
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------


def test_a_capability_entry_is_keyed_by_block_and_field_not_by_path() -> None:
    """One entry however many times the block is mounted."""
    entry = CapabilityEntry(block_id="blk-x", field_id="fld-y", name="bitrate", field_type="number")
    assert (entry.block_id, entry.field_id) == ("blk-x", "fld-y")
    assert not hasattr(entry, "path")
    assert not hasattr(entry, "mount_id")


def test_the_flat_rung_forces_filter_and_sort_off_whatever_was_declared() -> None:
    """A range query against a flat_object compares ASCII."""
    entry = CapabilityEntry(
        block_id="blk-x",
        field_id="fld-y",
        name="loudness",
        field_type="number",
        rung=Rung.FLAT,
        filterable=True,
        sortable=True,
    )
    assert entry.filterable is False
    assert entry.sortable is False


def test_the_bound_rung_keeps_declared_capabilities() -> None:
    entry = CapabilityEntry(
        block_id="blk-x",
        field_id="fld-y",
        name="loudness",
        field_type="number",
        rung=Rung.BOUND,
        filterable=True,
        sortable=True,
    )
    assert entry.filterable is True
    assert entry.sortable is True


def test_a_capability_floor_defaults_to_editable_and_searchable() -> None:
    assert Capability().editable is True
    assert Capability().searchable is True
    assert Capability().filterable is False


# ---------------------------------------------------------------------------
# Block config governs the instance plane only
# ---------------------------------------------------------------------------


def test_block_config_governs_the_instance_plane_and_names_no_major() -> None:
    config = BlockConfig()
    assert config.versioning_enabled is True
    assert config.promotion_policy.write_mode == "direct"
    assert not hasattr(config, "major")
    assert not hasattr(config, "status")


def test_alias_policy_is_carried_as_a_decision_owed_not_as_behaviour() -> None:
    """AC: it gains a reader or it is deleted. Nothing reads it yet."""
    assert BlockConfig().alias_policy is None


# ---------------------------------------------------------------------------
# Supplied-or-minted opaque ids
# ---------------------------------------------------------------------------


def test_a_minted_id_carries_its_prefix_and_a_uuid_body() -> None:
    for prefix in sorted(ID_PREFIXES):
        minted = mint_id(prefix)
        assert minted.startswith(prefix)
        assert validate_supplied_id(minted, expected_prefix=prefix, origin=Origin.TENANT)


def test_minting_rejects_an_unknown_prefix() -> None:
    with pytest.raises(ValueError):
        mint_id("zzz-")


def test_a_readable_slug_id_is_rejected_as_not_opaque() -> None:
    """The exact V1 seeder shape. Format alone would have accepted it."""
    with pytest.raises(OpaqueIdRequiredError) as exc:
        validate_supplied_id("fld-system-asset-base-title", expected_prefix=FIELD_PREFIX)
    assert exc.value.error_code == "SCHEMA-040"


def test_a_supplied_id_with_the_wrong_prefix_is_rejected() -> None:
    supplied = mint_id(BLOCK_PREFIX)
    with pytest.raises(OpaqueIdRequiredError):
        validate_supplied_id(supplied, expected_prefix=FIELD_PREFIX)


def test_a_supplied_id_with_no_prefix_is_rejected() -> None:
    with pytest.raises(OpaqueIdRequiredError):
        validate_supplied_id("2f1c8b3e-1f3a-4b6d-9a2e-5c7f1d2b3a4e", expected_prefix=FIELD_PREFIX)


def test_a_tenant_cannot_supply_an_id_in_the_system_partition() -> None:
    """Otherwise a tenant mints an id that impersonates a system field."""
    supplied = mint_id(FIELD_PREFIX)
    with pytest.raises(OpaqueIdRequiredError) as exc:
        validate_supplied_id(
            supplied,
            expected_prefix=FIELD_PREFIX,
            origin=Origin.SYSTEM,
            has_platform_authority=False,
        )
    assert "platform plane" in str(exc.value)


def test_the_platform_plane_may_supply_an_id_in_the_system_partition() -> None:
    """This is what makes the seeded catalog's ids stable across redeploys."""
    supplied = mint_id(FIELD_PREFIX)
    assert (
        validate_supplied_id(
            supplied,
            expected_prefix=FIELD_PREFIX,
            origin=Origin.SYSTEM,
            has_platform_authority=True,
        )
        == supplied
    )


def test_resolve_mints_when_absent_and_returns_verbatim_when_supplied() -> None:
    minted = resolve_supplied_id(None, expected_prefix=FIELD_PREFIX)
    assert minted.startswith(FIELD_PREFIX)
    supplied = mint_id(FIELD_PREFIX)
    assert resolve_supplied_id(supplied, expected_prefix=FIELD_PREFIX) == supplied
    assert resolve_supplied_id("", expected_prefix=FIELD_PREFIX).startswith(FIELD_PREFIX)


def test_nothing_in_this_module_parses_or_composes_an_id_from_a_name() -> None:
    """The absence of an inverse is the guarantee.

    If a ``field_id_for(block, name)`` or a ``name_from_id`` ever appears, the
    derivable-id convention has returned and a rename is breaking again.
    """
    import domain.identifiers as identifiers

    exported = set(identifiers.__all__)
    for banned in ("parse_id", "id_body", "name_from_id", "field_id_for", "compose_id"):
        assert banned not in exported


def test_a_block_config_defaults_applies_to_to_empty() -> None:
    assert BlockConfig().applies_to == []


def test_a_block_version_is_closed_unless_it_says_otherwise() -> None:
    assert BlockVersion(block_id="blk-x", major=1).open is False
    assert BlockVersion(block_id="blk-x", major=1, open=True).open is True


def test_a_block_has_no_extension_slot() -> None:
    block = Block(block_id=mint_id(BLOCK_PREFIX), namespace="acme.tech", plane=Plane.ASSET)
    assert not hasattr(block, "extension_slot")


def test_a_field_reference_carries_an_optional_source_tag() -> None:
    plain = BlockFieldReference(field_id="fld-x", name="make")
    tagged = BlockFieldReference(field_id="fld-x", name="make", source_tag="Exif.Image.Make")
    assert plain.source_tag is None
    assert tagged.source_tag == "Exif.Image.Make"
