"""Composition, compilation and validation.

Three properties carry most of the weight here, and each is tested as a property
rather than as an example:

* **Composition is a semilattice.** Idempotent, commutative, associative — so a
  profile set compiles to a byte-identical artifact whatever order it arrives in.
* **The cache key can see a profile edit.** Every edit the old key was blind to —
  a new mount, a moved path, a narrowed enum, a new ``required``, a changed
  cardinality — is tested to change the key.
* **The compiled artifact is validated by the validator the consumers run**, so
  the closure and the stamp are checked by behaviour rather than by shape.
"""

from __future__ import annotations

import copy

import pytest
from domain.block_compiler import (
    BLOCK_STAMP,
    compile_composition,
    compute_artifact_hash,
    field_to_json_schema,
)
from domain.conflicts import (
    CAPABILITY_FLAG_NAMES,
    MountAuthoringContext,
    validate_mount_authoring,
    validate_profile_set,
)
from domain.errors import (
    DuplicateBlockMountError,
    EmptyConstraintMeetError,
    ExclusiveAxisConflictError,
    MountShapeUndeclaredError,
    OneBlockTwoMajorsError,
    PlaneTargetMismatchError,
    SchemaValidationError,
    TwoBlocksAtOnePathError,
    ZeroResolvedFieldsError,
)
from domain.identifiers import (
    AXIS_PREFIX,
    BLOCK_PREFIX,
    FIELD_PREFIX,
    MOUNT_PREFIX,
    PROFILE_PREFIX,
    mint_id,
)
from domain.instance_validator import (
    group_failures_by_block,
    read_stamp,
    stamp_block,
    validate_instance,
)
from domain.mount_table import (
    COMPILER_FORMAT_VERSION,
    canonical_digest,
    compilation_cache_key,
    effective_mount_table,
    meet_cardinality,
    meet_tightenings,
)
from domain.path_resolver import ResolvedBlockField, field_path, resolve_paths
from domain.records import (
    Axis,
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Mount,
    Presentation,
    SchemaProfile,
)
from domain.vocabulary import (
    Cardinality,
    Plane,
    Rung,
    Scope,
    VersionStatus,
)

TENANT = "t-123"

# --------------------------------------------------------------------------- #
# Builders. Ids are minted so nothing depends on a readable id.
# --------------------------------------------------------------------------- #


def _field(name_hint: str = "f", **kwargs) -> Field:
    return Field(
        field_id=kwargs.pop("field_id", mint_id(FIELD_PREFIX)),
        type=kwargs.pop("type", "string"),
        owner_tenant_id=TENANT,
        display_name=kwargs.pop("display_name", name_hint),
        **kwargs,
    )


def _block(namespace: str, plane: Plane = Plane.ASSET, **kwargs) -> Block:
    return Block(
        block_id=kwargs.pop("block_id", mint_id(BLOCK_PREFIX)),
        namespace=namespace,
        plane=plane,
        owner_tenant_id=TENANT,
        **kwargs,
    )


def _version(block: Block, major: int, refs: list[BlockFieldReference], snapshot: list[Field]):
    return BlockVersion(
        block_id=block.block_id,
        major=major,
        status=VersionStatus.ACTIVE,
        fields=refs,
        field_snapshot=snapshot,
        content_hash=f"hash-{block.block_id}-{major}",
    )


def _mount(block: Block, path: str, **kwargs) -> Mount:
    """A mount that declares its shape.

    ``cardinality`` is passed explicitly rather than left to the model default so
    ``model_fields_set`` records it — authoring validation rejects a mount that
    declared *neither* cardinality nor required (``SCHEMA-057``), and it can only
    tell "declared one" from "took the default" by what was set.
    """
    return Mount(
        mount_id=kwargs.pop("mount_id", mint_id(MOUNT_PREFIX)),
        block_id=block.block_id,
        major=kwargs.pop("major", 1),
        path=path,
        cardinality=kwargs.pop("cardinality", Cardinality.ONE),
        **kwargs,
    )


def _profile(mounts: list[Mount], **kwargs) -> SchemaProfile:
    return SchemaProfile(
        profile_id=kwargs.pop("profile_id", mint_id(PROFILE_PREFIX)),
        owner_tenant_id=TENANT,
        mounts=mounts,
        **kwargs,
    )


@pytest.fixture
def audio_world():
    """One audio block with two fields, mounted at ``technical.audio``."""
    block = _block("technical.audio")
    sample_rate = _field("Sample rate", type="number", unit="Hz")
    codec = _field("Codec", type="enum", constraints={"enum": ["aac", "mp3", "flac"]})
    version = _version(
        block,
        1,
        [
            BlockFieldReference(field_id=sample_rate.field_id, name="sampleRate", required=True),
            BlockFieldReference(field_id=codec.field_id, name="codec"),
        ],
        [sample_rate, codec],
    )
    mount = _mount(block, "technical.audio")
    return {
        "block": block,
        "version": version,
        "mount": mount,
        "fields": {"sampleRate": sample_rate, "codec": codec},
        "blocks": {block.block_id: block},
        "versions": {f"{block.block_id}@1": version},
    }


# --------------------------------------------------------------------------- #
# The semilattice
# --------------------------------------------------------------------------- #


def test_composition_is_commutative_byte_for_byte(audio_world) -> None:
    """E5: ``["video","news"]`` and ``["news","video"]`` compile identically."""
    video_mount = audio_world["mount"]
    news_block = _block("editorial.news")
    headline = _field("Headline")
    news_version = _version(
        news_block,
        1,
        [BlockFieldReference(field_id=headline.field_id, name="headline")],
        [headline],
    )
    news_mount = _mount(news_block, "editorial.news")

    video = _profile([video_mount], display_name="video")
    news = _profile([news_mount], display_name="news")

    blocks = {**audio_world["blocks"], news_block.block_id: news_block}
    versions = {**audio_world["versions"], f"{news_block.block_id}@1": news_version}

    forward = compile_composition(
        effective_mount_table([video, news]),
        blocks=blocks,
        versions=versions,
        composition_id="cmp-1",
    )
    reverse = compile_composition(
        effective_mount_table([news, video]),
        blocks=blocks,
        versions=versions,
        composition_id="cmp-1",
    )
    assert compute_artifact_hash(forward) == compute_artifact_hash(reverse)
    assert forward == reverse


def test_composition_is_idempotent(audio_world) -> None:
    """The same profile twice is the same table."""
    profile = _profile([audio_world["mount"]])
    once = effective_mount_table([profile])
    twice = effective_mount_table([profile, profile])
    assert canonical_digest(once) == canonical_digest(twice)
    assert len(twice) == 1


def test_composition_is_associative(audio_world) -> None:
    a = _profile([audio_world["mount"]])
    b_block = _block("editorial.news")
    b = _profile([_mount(b_block, "editorial.news")])
    c_block = _block("descriptive.base")
    c = _profile([_mount(c_block, "descriptive.base")])

    left = effective_mount_table([a, b])
    left_then_c = effective_mount_table([*[a, b], c])
    right = effective_mount_table([b, c])
    a_then_right = effective_mount_table([a, *[b, c]])
    assert canonical_digest(left_then_c) == canonical_digest(a_then_right)
    assert len(left) == 2 and len(right) == 2


def test_two_tightenings_of_one_mount_take_the_meet(audio_world) -> None:
    """Not last-writer-wins: that is neither commutative nor associative."""
    block = audio_world["block"]
    strict = _mount(block, "technical.audio", tightenings={"codec": {"enum": ["aac", "mp3"]}})
    stricter = _mount(
        block,
        "technical.audio",
        mount_id=strict.mount_id,
        tightenings={"codec": {"enum": ["aac", "flac"]}},
    )
    table = effective_mount_table([_profile([strict]), _profile([stricter])])
    assert len(table) == 1
    assert table.mounts()[0].tightenings["codec"]["enum"] == ["aac"]


def test_required_is_monotone_across_the_meet(audio_world) -> None:
    """Once either side requires a mount, the composed mount is required."""
    block = audio_world["block"]
    optional = _mount(block, "technical.audio", required=False)
    demanded = _mount(block, "technical.audio", mount_id=optional.mount_id, required=True)
    table = effective_mount_table([_profile([optional]), _profile([demanded])])
    assert table.mounts()[0].required is True


def test_cardinality_meet_takes_the_narrower(audio_world) -> None:
    assert meet_cardinality(Cardinality.ONE, Cardinality.MANY) is Cardinality.ONE
    assert meet_cardinality(Cardinality.MANY, Cardinality.MANY) is Cardinality.MANY
    assert meet_cardinality(Cardinality.ONE, Cardinality.ONE) is Cardinality.ONE


def test_numeric_bounds_meet_to_the_tighter_interval() -> None:
    merged = meet_tightenings(
        {"loudness": {"minimum": 0, "maximum": 10}},
        {"loudness": {"minimum": 2, "maximum": 8}},
    )
    assert merged["loudness"] == {"maximum": 8, "minimum": 2}


def test_an_unmergeable_constraint_keeps_both_sides_rather_than_picking_one() -> None:
    """Silently picking a winner turns an unmergeable constraint into an arbitrary one."""
    merged = meet_tightenings(
        {"codec": {"pattern": "^aac"}},
        {"codec": {"pattern": "^mp3"}},
    )
    assert merged["codec"]["pattern"] == {"__conflict__": ["^aac", "^mp3"]}


# --------------------------------------------------------------------------- #
# The corrected cache key
# --------------------------------------------------------------------------- #


def _key(profiles: list[SchemaProfile], hashes: dict[str, str] | None = None) -> str:
    table = effective_mount_table(profiles)
    key, _ = compilation_cache_key(
        tenant_id=TENANT,
        table=table,
        block_content_hashes=hashes or {t: f"h-{t}" for t in table.block_majors()},
    )
    return key


def test_the_cache_key_is_order_independent(audio_world) -> None:
    a = _profile([audio_world["mount"]])
    other = _block("editorial.news")
    b = _profile([_mount(other, "editorial.news")])
    assert _key([a, b]) == _key([b, a])


def test_a_new_mount_changes_the_cache_key(audio_world) -> None:
    """The old key could not see this: profile ids and majors are unchanged."""
    base = _profile([audio_world["mount"]], profile_id="prf-fixed")
    other = _block("editorial.news")
    edited = _profile(
        [audio_world["mount"], _mount(other, "editorial.news")], profile_id="prf-fixed"
    )
    assert _key([base]) != _key([edited])


def test_a_moved_path_changes_the_cache_key(audio_world) -> None:
    block = audio_world["block"]
    before = _profile([_mount(block, "technical.audio")], profile_id="prf-fixed")
    after = _profile([_mount(block, "technical.sound")], profile_id="prf-fixed")
    assert _key([before]) != _key([after])


def test_a_narrowed_enum_changes_the_cache_key(audio_world) -> None:
    block = audio_world["block"]
    before = _profile([_mount(block, "technical.audio")], profile_id="prf-fixed")
    after = _profile(
        [_mount(block, "technical.audio", tightenings={"codec": {"enum": ["aac"]}})],
        profile_id="prf-fixed",
    )
    assert _key([before]) != _key([after])


def test_a_new_required_changes_the_cache_key(audio_world) -> None:
    block = audio_world["block"]
    before = _profile([_mount(block, "technical.audio", required=False)], profile_id="prf-fixed")
    after = _profile([_mount(block, "technical.audio", required=True)], profile_id="prf-fixed")
    assert _key([before]) != _key([after])


def test_a_changed_cardinality_changes_the_cache_key(audio_world) -> None:
    block = audio_world["block"]
    before = _profile(
        [_mount(block, "technical.audio", cardinality=Cardinality.ONE)], profile_id="prf-fixed"
    )
    after = _profile(
        [_mount(block, "technical.audio", cardinality=Cardinality.MANY)], profile_id="prf-fixed"
    )
    assert _key([before]) != _key([after])


def test_a_bumped_mount_revision_changes_the_cache_key(audio_world) -> None:
    """The revision is in the digest so an edit invalidates by construction."""
    block = audio_world["block"]
    before = _profile([_mount(block, "technical.audio", revision=1)], profile_id="prf-fixed")
    after = _profile([_mount(block, "technical.audio", revision=2)], profile_id="prf-fixed")
    assert _key([before]) != _key([after])


def test_a_field_edit_inside_the_major_changes_the_cache_key(audio_world) -> None:
    """Via the block content hash — the table itself has not changed."""
    profile = _profile([audio_world["mount"]], profile_id="prf-fixed")
    token = f"{audio_world['block'].block_id}@1"
    assert _key([profile], {token: "before"}) != _key([profile], {token: "after"})


def test_the_tenant_is_in_the_cache_key(audio_world) -> None:
    """The old key omitted it, so one tenant could serve another's artifact."""
    table = effective_mount_table([_profile([audio_world["mount"]])])
    hashes = dict.fromkeys(table.block_majors(), "h")
    one, _ = compilation_cache_key(tenant_id="t-1", table=table, block_content_hashes=hashes)
    two, _ = compilation_cache_key(tenant_id="t-2", table=table, block_content_hashes=hashes)
    assert one != two


def test_the_compiler_format_version_is_in_the_cache_key(audio_world) -> None:
    """An artifact from an older compiler is not interchangeable with a new one."""
    table = effective_mount_table([_profile([audio_world["mount"]])])
    hashes = dict.fromkeys(table.block_majors(), "h")
    one, _ = compilation_cache_key(
        tenant_id=TENANT, table=table, block_content_hashes=hashes, compiler_format_version=1
    )
    two, _ = compilation_cache_key(
        tenant_id=TENANT, table=table, block_content_hashes=hashes, compiler_format_version=2
    )
    assert one != two


def test_the_mount_id_is_not_in_the_digest(audio_world) -> None:
    """Two profiles' records for one logical mount must digest identically."""
    block = audio_world["block"]
    left = _profile([_mount(block, "technical.audio", mount_id=mint_id(MOUNT_PREFIX))])
    right = _profile([_mount(block, "technical.audio", mount_id=mint_id(MOUNT_PREFIX))])
    assert canonical_digest(effective_mount_table([left])) == canonical_digest(
        effective_mount_table([right])
    )


def test_the_artifact_stores_the_inputs_it_was_built_from(audio_world) -> None:
    """So a stale cache entry is detectable rather than merely unlikely."""
    table = effective_mount_table([_profile([audio_world["mount"]])])
    _, inputs = compilation_cache_key(
        tenant_id=TENANT,
        table=table,
        block_content_hashes=dict.fromkeys(table.block_majors(), "h"),
    )
    artifact = compile_composition(
        table,
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
        cache_key_inputs=inputs,
    )
    stored = artifact["x-medialake-cache-key-inputs"]
    assert stored["tenantId"] == TENANT
    assert stored["mountTableDigest"] == canonical_digest(table)
    assert stored["compilerFormatVersion"] == COMPILER_FORMAT_VERSION


def test_the_artifact_hash_ignores_the_cache_key_inputs(audio_world) -> None:
    """The hash answers "did this edit change the output", not "did inputs change"."""
    table = effective_mount_table([_profile([audio_world["mount"]])])
    bare = compile_composition(
        table,
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    _, inputs = compilation_cache_key(
        tenant_id=TENANT, table=table, block_content_hashes=dict.fromkeys(table.block_majors(), "h")
    )
    with_inputs = compile_composition(
        table,
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
        cache_key_inputs=inputs,
    )
    assert compute_artifact_hash(bare) == compute_artifact_hash(with_inputs)


# --------------------------------------------------------------------------- #
# Path-aware resolution
# --------------------------------------------------------------------------- #


def test_two_bitrates_on_different_paths_coexist() -> None:
    """The V1 name-only dedupe discarded the second one silently."""
    video = _block("technical.video")
    audio = _block("technical.audio")
    v_bitrate = _field("Video bitrate", type="number")
    a_bitrate = _field("Audio bitrate", type="number")
    versions = {
        f"{video.block_id}@1": _version(
            video,
            1,
            [BlockFieldReference(field_id=v_bitrate.field_id, name="bitrate")],
            [v_bitrate],
        ),
        f"{audio.block_id}@1": _version(
            audio,
            1,
            [BlockFieldReference(field_id=a_bitrate.field_id, name="bitrate")],
            [a_bitrate],
        ),
    }
    table = effective_mount_table(
        [_profile([_mount(video, "technical.video"), _mount(audio, "technical.audio")])]
    )
    resolved = resolve_paths(
        table, blocks={video.block_id: video, audio.block_id: audio}, versions=versions
    )
    assert [f.path for f in resolved] == ["technical.audio.bitrate", "technical.video.bitrate"]


def test_a_genuine_path_collision_is_an_error_that_names_both_sources() -> None:
    """A silent drop is what made the V1 behaviour dangerous."""
    left = _block("a.one")
    right = _block("a.two")
    lf = _field("Left")
    rf = _field("Right")
    versions = {
        f"{left.block_id}@1": _version(
            left, 1, [BlockFieldReference(field_id=lf.field_id, name="shared")], [lf]
        ),
        f"{right.block_id}@1": _version(
            right, 1, [BlockFieldReference(field_id=rf.field_id, name="shared")], [rf]
        ),
    }
    table = effective_mount_table([_profile([_mount(left, "meta"), _mount(right, "meta")])])
    with pytest.raises(SchemaValidationError) as exc:
        resolve_paths(table, blocks={left.block_id: left, right.block_id: right}, versions=versions)
    message = str(exc.value)
    assert "meta.shared" in message
    assert lf.field_id in message and rf.field_id in message


def test_a_root_mounted_field_path_is_just_its_name() -> None:
    assert field_path("", "title") == "title"
    assert field_path("technical.audio", "codec") == "technical.audio.codec"


def test_resolution_carries_the_capability_key_consumers_join_on(audio_world) -> None:
    table = effective_mount_table([_profile([audio_world["mount"]])])
    resolved = resolve_paths(table, blocks=audio_world["blocks"], versions=audio_world["versions"])
    for field in resolved:
        assert field.capability_key == (audio_world["block"].block_id, field.field_id)


def test_the_ad9_editability_floor_survives_resolution() -> None:
    """``group`` is security-relevant, not presentational: on a representation block it
    forces the field read-only whatever the field declares."""
    block = _block(
        "technical.stream",
        scope=Scope.REPRESENTATION,
        presentation=Presentation(group="technical"),
    )
    field = _field("Codec", capability_floor=Capability(editable=True))
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="codec")], [field]
    )
    table = effective_mount_table([_profile([_mount(block, "technical.stream")])])
    resolved = resolve_paths(
        table, blocks={block.block_id: block}, versions={f"{block.block_id}@1": version}
    )
    assert resolved[0].capability.editable is False


def test_an_asset_block_does_not_trigger_the_representation_floor() -> None:
    block = _block("technical.stream", presentation=Presentation(group="technical"))
    field = _field("Codec", capability_floor=Capability(editable=True))
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="codec")], [field]
    )
    table = effective_mount_table([_profile([_mount(block, "technical.stream")])])
    resolved = resolve_paths(
        table, blocks={block.block_id: block}, versions={f"{block.block_id}@1": version}
    )
    assert resolved[0].capability.editable is True


def test_an_openmap_field_resolves_onto_the_flat_rung_with_filter_and_sort_off() -> None:
    """A range query against a flat_object compares ASCII."""
    block = _block("technical.extra")
    field = _field(
        "Extras", type="openMap", capability_floor=Capability(filterable=True, sortable=True)
    )
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="extras")], [field]
    )
    table = effective_mount_table([_profile([_mount(block, "technical.extra")])])
    resolved = resolve_paths(
        table, blocks={block.block_id: block}, versions={f"{block.block_id}@1": version}
    )
    assert resolved[0].rung is Rung.FLAT
    assert resolved[0].capability.filterable is False
    assert resolved[0].capability.sortable is False


def test_a_mount_tightening_narrows_the_resolved_constraints(audio_world) -> None:
    block = audio_world["block"]
    table = effective_mount_table(
        [_profile([_mount(block, "technical.audio", tightenings={"codec": {"enum": ["aac"]}})])]
    )
    resolved = {
        f.name: f
        for f in resolve_paths(
            table, blocks=audio_world["blocks"], versions=audio_world["versions"]
        )
    }
    assert resolved["codec"].constraints["enum"] == ["aac"]


def test_resolving_without_the_block_refuses_rather_than_omitting_fields(audio_world) -> None:
    table = effective_mount_table([_profile([audio_world["mount"]])])
    with pytest.raises(SchemaValidationError):
        resolve_paths(table, blocks={}, versions=audio_world["versions"])


# --------------------------------------------------------------------------- #
# The compiled artifact
# --------------------------------------------------------------------------- #


def test_each_block_gets_one_defs_entry_keyed_by_its_stamp_token(audio_world) -> None:
    artifact = compile_composition(
        effective_mount_table([_profile([audio_world["mount"]])]),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    assert list(artifact["$defs"]) == ["technical.audio@1"]
    entry = artifact["$defs"]["technical.audio@1"]
    assert entry["properties"][BLOCK_STAMP] == {"const": "technical.audio@1"}


def test_the_stamp_token_uses_the_namespace_not_the_display_name() -> None:
    """A stamp following a mutable label would stop matching the $defs key."""
    block = _block("technical.audio", display_name="Completely Different")
    field = _field("Codec")
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="codec")], [field]
    )
    artifact = compile_composition(
        effective_mount_table([_profile([_mount(block, "technical.audio")])]),
        blocks={block.block_id: block},
        versions={f"{block.block_id}@1": version},
        composition_id="cmp-1",
    )
    assert "technical.audio@1" in artifact["$defs"]
    assert not any("Different" in key for key in artifact["$defs"])


def test_a_cardinality_one_mount_closes_beside_the_ref(audio_world) -> None:
    artifact = compile_composition(
        effective_mount_table([_profile([audio_world["mount"]])]),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    site = artifact["properties"]["technical"]["properties"]["audio"]
    assert site["$ref"] == "#/$defs/technical.audio@1"
    assert site["unevaluatedProperties"] is False


def test_a_cardinality_many_mount_closes_inside_items(audio_world) -> None:
    """Beside ``items`` on the array it is a silent no-op — an array is not an object."""
    block = audio_world["block"]
    artifact = compile_composition(
        effective_mount_table(
            [_profile([_mount(block, "technical.audio", cardinality=Cardinality.MANY)])]
        ),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    site = artifact["properties"]["technical"]["properties"]["audio"]
    assert site["type"] == "array"
    assert site["items"]["unevaluatedProperties"] is False
    assert "unevaluatedProperties" not in site


def test_a_root_mount_compiles_to_allof_plus_root_closure() -> None:
    block = _block("descriptive.base")
    field = _field("Title")
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="title")], [field]
    )
    artifact = compile_composition(
        effective_mount_table([_profile([_mount(block, "")])]),
        blocks={block.block_id: block},
        versions={f"{block.block_id}@1": version},
        composition_id="cmp-1",
    )
    assert artifact["allOf"] == [{"$ref": "#/$defs/descriptive.base@1"}]
    assert artifact["unevaluatedProperties"] is False


def test_blocks_are_never_closed_internally(audio_world) -> None:
    """``additionalProperties: false`` cannot see $ref-introduced properties."""
    artifact = compile_composition(
        effective_mount_table([_profile([audio_world["mount"]])]),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    assert "additionalProperties" not in artifact["$defs"]["technical.audio@1"]
    assert "additionalProperties" not in artifact


def test_the_compiler_never_emits_a_dynamic_ref(audio_world) -> None:
    artifact = compile_composition(
        effective_mount_table([_profile([audio_world["mount"]])]),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    assert "$dynamicRef" not in repr(artifact)
    assert "$dynamicAnchor" not in repr(artifact)


def test_capabilities_are_keyed_by_block_and_field_so_a_double_mount_yields_one_entry() -> None:
    """Which is exactly why a mount may not tighten a capability flag."""
    block = _block("technical.audio", plane=Plane.SEGMENT)
    field = _field("Codec")
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="codec")], [field]
    )
    table = effective_mount_table(
        [
            _profile(
                [
                    _mount(block, "lane.one"),
                    _mount(block, "lane.two"),
                ]
            )
        ]
    )
    artifact = compile_composition(
        table,
        blocks={block.block_id: block},
        versions={f"{block.block_id}@1": version},
        composition_id="cmp-1",
    )
    assert len(artifact["x-medialake-capabilities"]) == 1
    assert f"{block.block_id}:{field.field_id}" in artifact["x-medialake-capabilities"]


def test_an_extension_slot_is_declared_so_the_slot_itself_is_evaluated(audio_world) -> None:
    artifact = compile_composition(
        effective_mount_table([_profile([audio_world["mount"]])]),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    assert artifact["$defs"]["technical.audio@1"]["properties"]["ext"] == {"type": "object"}


def test_a_sealed_block_declares_no_slot() -> None:
    block = _block("technical.sealed", extension_slot=None)
    field = _field("Codec")
    version = _version(
        block, 1, [BlockFieldReference(field_id=field.field_id, name="codec")], [field]
    )
    artifact = compile_composition(
        effective_mount_table([_profile([_mount(block, "technical.sealed")])]),
        blocks={block.block_id: block},
        versions={f"{block.block_id}@1": version},
        composition_id="cmp-1",
    )
    assert "ext" not in artifact["$defs"]["technical.sealed@1"]["properties"]


def test_an_empty_table_refuses_to_compile(audio_world) -> None:
    """An empty artifact validates every document, so it disables validation."""
    with pytest.raises(ZeroResolvedFieldsError):
        compile_composition(
            effective_mount_table([]),
            blocks={},
            versions={},
            composition_id="cmp-empty",
        )


def test_a_decimal_constraint_hashes_like_its_int_equivalent() -> None:
    """The V1 500-on-publish bug: json.dumps refuses Decimal outright."""
    from decimal import Decimal

    artifact = {"properties": {"rating": {"minimum": Decimal("0"), "maximum": Decimal("10")}}}
    plain = {"properties": {"rating": {"minimum": 0, "maximum": 10}}}
    assert compute_artifact_hash(artifact) == compute_artifact_hash(plain)


def test_a_fractional_decimal_hashes_like_its_float_equivalent() -> None:
    from decimal import Decimal

    assert compute_artifact_hash({"a": Decimal("0.5")}) == compute_artifact_hash({"a": 0.5})


def test_a_timerange_compiles_to_start_plus_duration_never_start_plus_end() -> None:
    """A start/end pair cannot express an open-ended range."""
    field = resolve_paths(
        effective_mount_table(
            [_profile([_mount(_tr_block := _block("temporal.span"), "temporal.span")])]
        ),
        blocks={_tr_block.block_id: _tr_block},
        versions={
            f"{_tr_block.block_id}@1": _version(
                _tr_block,
                1,
                [
                    BlockFieldReference(
                        field_id=(tr := _field("Span", type="timerange")).field_id, name="span"
                    )
                ],
                [tr],
            )
        },
    )[0]
    schema = field_to_json_schema(field)
    assert set(schema["required"]) == {"startTime", "duration"}
    assert "endTime" not in schema["properties"]


def test_a_rational_time_carries_the_exact_rational_for_ntsc() -> None:
    """24000/1001 is not representable as a float; rounding shifts every timecode."""
    block = _block("temporal.tc")
    tc = _field("Timecode", type="timecode")
    resolved = resolve_paths(
        effective_mount_table([_profile([_mount(block, "temporal.tc")])]),
        blocks={block.block_id: block},
        versions={
            f"{block.block_id}@1": _version(
                block, 1, [BlockFieldReference(field_id=tc.field_id, name="tc")], [tc]
            )
        },
    )
    schema = field_to_json_schema(resolved[0])
    assert "rateNum" in schema["properties"]
    assert "rateDen" in schema["properties"]


def test_an_enum_compiles_sorted_so_the_artifact_is_byte_stable() -> None:
    block = _block("technical.audio")
    codec = _field("Codec", type="enum", constraints={"enum": ["mp3", "aac", "flac"]})
    resolved = resolve_paths(
        effective_mount_table([_profile([_mount(block, "technical.audio")])]),
        blocks={block.block_id: block},
        versions={
            f"{block.block_id}@1": _version(
                block, 1, [BlockFieldReference(field_id=codec.field_id, name="codec")], [codec]
            )
        },
    )
    assert field_to_json_schema(resolved[0])["enum"] == ["aac", "flac", "mp3"]


# --------------------------------------------------------------------------- #
# Validation against the compiled artifact, by the consumers' validator
# --------------------------------------------------------------------------- #


@pytest.fixture
def compiled(audio_world):
    return compile_composition(
        effective_mount_table([_profile([audio_world["mount"]])]),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )


def test_a_valid_instance_passes(compiled) -> None:
    instance = {
        "technical": {"audio": {"_block": "technical.audio@1", "sampleRate": 48000, "codec": "aac"}}
    }
    assert validate_instance(instance, compiled) == []


def test_a_ref_introduced_required_field_is_actually_checked(compiled) -> None:
    """The V1 hand-rolled walk never resolved $ref, so this was unchecked."""
    instance = {"technical": {"audio": {"_block": "technical.audio@1", "codec": "aac"}}}
    failures = validate_instance(instance, compiled)
    assert any(f.rule == "required" for f in failures)


def test_the_mount_site_closure_actually_rejects_an_unknown_property(compiled) -> None:
    """0.3's whole point, asserted through the validator rather than the shape."""
    instance = {
        "technical": {
            "audio": {
                "_block": "technical.audio@1",
                "sampleRate": 48000,
                "surprise": "nope",
            }
        }
    }
    failures = validate_instance(instance, compiled)
    assert any(f.rule == "unevaluatedProperties" for f in failures)


def test_a_wrong_block_stamp_is_a_validation_failure(compiled) -> None:
    """0.4: the const makes a wrong stamp a validation error, not a convention slip."""
    instance = {"technical": {"audio": {"_block": "technical.audio@2", "sampleRate": 48000}}}
    failures = validate_instance(instance, compiled)
    assert any(f.rule == "const" for f in failures)


def test_an_enum_narrowed_by_a_tightening_is_enforced(audio_world) -> None:
    block = audio_world["block"]
    artifact = compile_composition(
        effective_mount_table(
            [_profile([_mount(block, "technical.audio", tightenings={"codec": {"enum": ["aac"]}})])]
        ),
        blocks=audio_world["blocks"],
        versions=audio_world["versions"],
        composition_id="cmp-1",
    )
    instance = {
        "technical": {"audio": {"_block": "technical.audio@1", "sampleRate": 1, "codec": "mp3"}}
    }
    assert any(f.rule == "enum" for f in validate_instance(instance, artifact))


def test_a_slot_regions_contents_stay_open(compiled) -> None:
    """The slot is declared so it is evaluated; its contents are a separate location."""
    instance = {
        "technical": {
            "audio": {
                "_block": "technical.audio@1",
                "sampleRate": 48000,
                "ext": {"anything": "goes", "nested": {"too": 1}},
            }
        }
    }
    assert validate_instance(instance, compiled) == []


def test_a_root_mount_closure_rejects_an_unknown_top_level_property() -> None:
    block = _block("descriptive.base")
    title = _field("Title")
    artifact = compile_composition(
        effective_mount_table([_profile([_mount(block, "")])]),
        blocks={block.block_id: block},
        versions={
            f"{block.block_id}@1": _version(
                block, 1, [BlockFieldReference(field_id=title.field_id, name="title")], [title]
            )
        },
        composition_id="cmp-1",
    )
    good = {"_block": "descriptive.base@1", "title": "A title"}
    assert validate_instance(good, artifact) == []
    bad = {**good, "unexpected": 1}
    assert any(f.rule == "unevaluatedProperties" for f in validate_instance(bad, artifact))


def test_failures_are_attributed_to_the_block_that_declared_the_rule(compiled) -> None:
    instance = {"technical": {"audio": {"_block": "technical.audio@1"}}}
    grouped = group_failures_by_block(validate_instance(instance, compiled))
    assert "technical.audio@1" in grouped


def test_a_root_level_failure_groups_under_the_composition_not_a_block() -> None:
    """ "The composition requires this" is fixed somewhere else than a block rule."""
    block = _block("descriptive.base")
    title = _field("Title")
    artifact = compile_composition(
        effective_mount_table([_profile([_mount(block, "descriptive.base", required=True)])]),
        blocks={block.block_id: block},
        versions={
            f"{block.block_id}@1": _version(
                block, 1, [BlockFieldReference(field_id=title.field_id, name="title")], [title]
            )
        },
        composition_id="cmp-1",
    )
    artifact["required"] = ["descriptive"]
    grouped = group_failures_by_block(validate_instance({}, artifact))
    assert "<composition>" in grouped


def test_every_failure_is_returned_not_just_the_first(compiled) -> None:
    """Fail-fast means one deploy per field for whoever is fixing the data."""
    instance = {
        "technical": {"audio": {"_block": "wrong@9", "sampleRate": "not a number", "codec": "nope"}}
    }
    failures = validate_instance(instance, compiled)
    assert len({f.rule for f in failures}) >= 3


# --------------------------------------------------------------------------- #
# The stamp is additive and load-bearing
# --------------------------------------------------------------------------- #


def test_stamping_is_additive_and_leaves_source_segment_ids_untouched() -> None:
    """G1 exact subsumption in moment_merge reads those ids and must keep working."""
    payload = {"speaker": "S1", "source_segment_ids": ["seg-1", "seg-2"]}
    stamped = stamp_block(payload, namespace="audio.transcript", major=3)
    assert stamped["source_segment_ids"] == ["seg-1", "seg-2"]
    assert stamped[BLOCK_STAMP] == "audio.transcript@3"
    assert payload == {"speaker": "S1", "source_segment_ids": ["seg-1", "seg-2"]}


def test_the_stamp_round_trips() -> None:
    stamped = stamp_block({}, namespace="audio.transcript", major=12)
    assert read_stamp(stamped) == ("audio.transcript", 12)


def test_reading_an_absent_or_malformed_stamp_returns_none_rather_than_raising() -> None:
    """A reader meeting an old row wants to know it is absent, not catch an exception."""
    assert read_stamp({}) is None
    assert read_stamp({BLOCK_STAMP: "no-at-sign"}) is None
    assert read_stamp({BLOCK_STAMP: "ns@notanumber"}) is None
    assert read_stamp({BLOCK_STAMP: 42}) is None


def test_a_namespace_containing_an_at_sign_still_parses_from_the_right() -> None:
    assert read_stamp({BLOCK_STAMP: "odd@ns@2"}) == ("odd@ns", 2)


# --------------------------------------------------------------------------- #
# The nine-class taxonomy
# --------------------------------------------------------------------------- #


def _blocks(*blocks: Block) -> dict[str, Block]:
    return {b.block_id: b for b in blocks}


def test_class_1_is_impossible_because_the_table_keys_on_block_and_path(audio_world) -> None:
    """Identical mounts from two profiles are one entry, not a conflict."""
    mount = audio_world["mount"]
    table = effective_mount_table([_profile([mount]), _profile([mount])])
    assert len(table) == 1
    validate_profile_set(
        [_profile([mount]), _profile([mount])], table, blocks=audio_world["blocks"]
    )


def test_class_4_two_different_blocks_at_one_path_rejects_before_compilation() -> None:
    left, right = _block("a.one"), _block("a.two")
    profiles = [_profile([_mount(left, "meta")]), _profile([_mount(right, "meta")])]
    table = effective_mount_table(profiles)
    with pytest.raises(TwoBlocksAtOnePathError) as exc:
        validate_profile_set(profiles, table, blocks=_blocks(left, right))
    message = str(exc.value)
    assert "meta" in message
    assert left.block_id in message and right.block_id in message
    assert exc.value.error_code == "SCHEMA-052"


def test_class_5_one_block_at_two_majors_rejects_and_names_both(audio_world) -> None:
    block = audio_world["block"]
    profiles = [
        _profile([_mount(block, "technical.audio", major=1)], display_name="video"),
        _profile([_mount(block, "technical.sound", major=2)], display_name="news"),
    ]
    table = effective_mount_table(profiles)
    with pytest.raises(OneBlockTwoMajorsError) as exc:
        validate_profile_set(profiles, table, blocks=audio_world["blocks"])
    assert "@1" in str(exc.value) and "@2" in str(exc.value)
    assert exc.value.error_code == "SCHEMA-053"


def test_class_3_an_empty_enum_meet_rejects(audio_world) -> None:
    block = audio_world["block"]
    profiles = [
        _profile([_mount(block, "technical.audio", tightenings={"codec": {"enum": ["aac"]}})]),
        _profile([_mount(block, "technical.audio", tightenings={"codec": {"enum": ["mp3"]}})]),
    ]
    table = effective_mount_table(profiles)
    with pytest.raises(EmptyConstraintMeetError) as exc:
        validate_profile_set(profiles, table, blocks=audio_world["blocks"])
    assert exc.value.error_code == "SCHEMA-054"


def test_class_3_an_inverted_bound_meet_rejects(audio_world) -> None:
    block = audio_world["block"]
    profiles = [
        _profile(
            [_mount(block, "technical.audio", tightenings={"sampleRate": {"minimum": 48000}})]
        ),
        _profile(
            [_mount(block, "technical.audio", tightenings={"sampleRate": {"maximum": 44100}})]
        ),
    ]
    table = effective_mount_table(profiles)
    with pytest.raises(EmptyConstraintMeetError):
        validate_profile_set(profiles, table, blocks=audio_world["blocks"])


def test_class_6_two_profiles_from_one_exclusive_axis_rejects() -> None:
    axis = Axis(axis_id=mint_id(AXIS_PREFIX), owner_tenant_id=TENANT, exclusive=True)
    block = _block("technical.audio")
    profiles = [
        _profile([_mount(block, "a")], axis_id=axis.axis_id, axis_value="audio"),
        _profile([_mount(block, "b")], axis_id=axis.axis_id, axis_value="video"),
    ]
    with pytest.raises(ExclusiveAxisConflictError) as exc:
        validate_profile_set(
            profiles,
            effective_mount_table(profiles),
            blocks=_blocks(block),
            axes={axis.axis_id: axis},
        )
    assert exc.value.error_code == "SCHEMA-058"


def test_two_profiles_from_one_NON_exclusive_axis_are_fine() -> None:
    axis = Axis(axis_id=mint_id(AXIS_PREFIX), owner_tenant_id=TENANT, exclusive=False)
    block_a, block_b = _block("a.one"), _block("b.one")
    profiles = [
        _profile([_mount(block_a, "a")], axis_id=axis.axis_id, axis_value="one"),
        _profile([_mount(block_b, "b")], axis_id=axis.axis_id, axis_value="two"),
    ]
    validate_profile_set(
        profiles,
        effective_mount_table(profiles),
        blocks=_blocks(block_a, block_b),
        axes={axis.axis_id: axis},
    )


def test_class_6_fires_before_the_downstream_mount_conflicts_it_causes() -> None:
    """Otherwise the caller fixes noise: the mount conflicts are consequences."""
    axis = Axis(axis_id=mint_id(AXIS_PREFIX), owner_tenant_id=TENANT, exclusive=True)
    left, right = _block("a.one"), _block("a.two")
    profiles = [
        _profile([_mount(left, "meta")], axis_id=axis.axis_id, axis_value="audio"),
        _profile([_mount(right, "meta")], axis_id=axis.axis_id, axis_value="video"),
    ]
    with pytest.raises(ExclusiveAxisConflictError):
        validate_profile_set(
            profiles,
            effective_mount_table(profiles),
            blocks=_blocks(left, right),
            axes={axis.axis_id: axis},
        )


def test_class_7_a_segment_block_carrying_purposes_rejects() -> None:
    block = _block("audio.transcript", plane=Plane.SEGMENT)
    mount = Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block.block_id,
        major=1,
        path="lane.one",
        purposes=["proxy"],
    )
    profiles = [_profile([mount])]
    with pytest.raises(PlaneTargetMismatchError) as exc:
        validate_profile_set(profiles, effective_mount_table(profiles), blocks=_blocks(block))
    assert exc.value.error_code == "SCHEMA-055"


def test_class_8_is_impossible_because_the_policy_lives_on_the_version() -> None:
    """A mount has nowhere to put a competing chunk policy."""
    assert "granularity_policy" not in Mount.model_fields
    assert "granularity" not in Mount.model_fields
    assert "granularity_policy" in BlockVersion.model_fields


def test_class_9_one_asset_block_at_two_paths_rejects() -> None:
    """Asset metadata is keyed by namespace, so both share one row."""
    block = _block("technical.audio")
    profiles = [
        _profile(
            [
                _mount(block, "technical.audio"),
                _mount(block, "editorial.audio"),
            ]
        )
    ]
    with pytest.raises(DuplicateBlockMountError) as exc:
        validate_profile_set(profiles, effective_mount_table(profiles), blocks=_blocks(block))
    assert exc.value.error_code == "SCHEMA-056"
    assert "one storage row" in str(exc.value)


def test_class_9_permits_a_representation_block_twice_for_disjoint_purposes() -> None:
    """``["master"]`` and ``["proxy"]`` never apply to one rendition, so no row is shared."""
    block = _block("embedded.audio", scope=Scope.REPRESENTATION)
    profiles = [
        _profile(
            [
                _mount(block, "master.audio", purposes=["master"]),
                _mount(block, "proxy.audio", purposes=["proxy"]),
            ]
        )
    ]
    validate_profile_set(profiles, effective_mount_table(profiles), blocks=_blocks(block))


def test_class_9_rejects_a_representation_block_twice_for_overlapping_purposes() -> None:
    """An empty purpose list means every rendition, so it overlaps any other mount."""
    block = _block("embedded.audio", scope=Scope.REPRESENTATION)
    profiles = [
        _profile(
            [
                _mount(block, "all.audio"),
                _mount(block, "proxy.audio", purposes=["proxy"]),
            ]
        )
    ]
    with pytest.raises(DuplicateBlockMountError):
        validate_profile_set(profiles, effective_mount_table(profiles), blocks=_blocks(block))


def test_class_9_permits_segment_plane_multi_lane_mounting() -> None:
    """Segment rows carry mount_path, so two lanes are two rows."""
    block = _block("audio.transcript", plane=Plane.SEGMENT)
    profiles = [
        _profile(
            [
                _mount(block, "lane.speaker"),
                _mount(block, "lane.caption"),
            ]
        )
    ]
    validate_profile_set(profiles, effective_mount_table(profiles), blocks=_blocks(block))


# --------------------------------------------------------------------------- #
# Mount authoring validation
# --------------------------------------------------------------------------- #


def _authoring(mount: Mount, block: Block, names: set[str], target: Plane | None = None):
    return MountAuthoringContext(
        mount=mount,
        block=block,
        declared_field_names=frozenset(names),
        target_plane=target or block.plane,
    )


def test_a_mount_declaring_neither_cardinality_nor_required_is_rejected() -> None:
    block = _block("technical.audio")
    mount = Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block.block_id,
        major=1,
        path="technical.audio",
    )
    with pytest.raises(MountShapeUndeclaredError) as exc:
        validate_mount_authoring(_authoring(mount, block, {"codec"}))
    assert exc.value.error_code == "SCHEMA-057"


def test_declaring_either_cardinality_or_required_satisfies_the_shape_rule() -> None:
    block = _block("technical.audio")
    for kwargs in ({"cardinality": Cardinality.ONE}, {"required": True}):
        mount = Mount(
            mount_id=mint_id(MOUNT_PREFIX),
            block_id=block.block_id,
            major=1,
            path="technical.audio",
            **kwargs,
        )
        validate_mount_authoring(_authoring(mount, block, {"codec"}))


def test_a_tightening_on_an_unknown_field_name_is_rejected_as_inert() -> None:
    block = _block("technical.audio")
    mount = _mount(block, "technical.audio", tightenings={"nosuchfield": {"enum": ["x"]}})
    with pytest.raises(SchemaValidationError) as exc:
        validate_mount_authoring(_authoring(mount, block, {"codec"}))
    assert "does not declare" in str(exc.value)


@pytest.mark.parametrize("flag", sorted(CAPABILITY_FLAG_NAMES))
def test_a_mount_cannot_tighten_a_capability_flag(flag: str) -> None:
    """Capabilities collapse across mounts, so there is one slot per answer."""
    block = _block("technical.audio")
    mount = _mount(block, "technical.audio", tightenings={flag: {"enum": [True]}})
    with pytest.raises(SchemaValidationError) as exc:
        validate_mount_authoring(_authoring(mount, block, {flag, "codec"}))
    assert "capability" in str(exc.value)


def test_a_mount_cannot_tighten_a_capability_flag_nested_in_a_constraint_map() -> None:
    block = _block("technical.audio")
    mount = _mount(block, "technical.audio", tightenings={"codec": {"filterable": False}})
    with pytest.raises(SchemaValidationError):
        validate_mount_authoring(_authoring(mount, block, {"codec"}))


def test_a_mount_cannot_add_a_constraint_key_that_has_no_meet() -> None:
    block = _block("technical.audio")
    mount = _mount(block, "technical.audio", tightenings={"codec": {"format": "uuid"}})
    with pytest.raises(SchemaValidationError) as exc:
        validate_mount_authoring(_authoring(mount, block, {"codec"}))
    assert "new major" in str(exc.value)


def test_a_narrowing_tightening_is_accepted() -> None:
    block = _block("technical.audio")
    mount = _mount(
        block,
        "technical.audio",
        tightenings={"codec": {"enum": ["aac"]}, "sampleRate": {"minimum": 44100}},
    )
    validate_mount_authoring(_authoring(mount, block, {"codec", "sampleRate"}))


def test_authoring_rejects_class_7_at_the_mount_rather_than_at_composition() -> None:
    block = _block("audio.transcript", plane=Plane.SEGMENT)
    mount = Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block.block_id,
        major=1,
        path="technical.audio",
        cardinality=Cardinality.ONE,
    )
    with pytest.raises(PlaneTargetMismatchError):
        validate_mount_authoring(_authoring(mount, block, {"text"}, target=Plane.ASSET))


def test_authoring_rejects_purposes_on_an_asset_block() -> None:
    block = _block("technical.audio")
    mount = Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block.block_id,
        major=1,
        path="technical.audio",
        cardinality=Cardinality.ONE,
        purposes=["proxy"],
    )
    with pytest.raises(SchemaValidationError) as exc:
        validate_mount_authoring(_authoring(mount, block, {"codec"}))
    assert "purposes" in str(exc.value)


def test_authoring_rejects_an_unknown_purpose_on_a_representation_block() -> None:
    block = _block("embedded.audio", scope=Scope.REPRESENTATION)
    mount = Mount(
        mount_id=mint_id(MOUNT_PREFIX),
        block_id=block.block_id,
        major=1,
        path="embedded.audio",
        cardinality=Cardinality.ONE,
        purposes=["thumbnail-ish"],
    )
    with pytest.raises(SchemaValidationError) as exc:
        validate_mount_authoring(_authoring(mount, block, {"codec"}))
    assert "unknown purposes" in str(exc.value)


def test_the_compiled_artifact_is_not_mutated_by_validation(compiled) -> None:
    """A validator that edits the artifact would corrupt a cached one."""
    before = copy.deepcopy(compiled)
    validate_instance({"technical": {"audio": {}}}, compiled)
    assert compiled == before


# ---------------------------------------------------------------------------
# Arrays of structural types
# ---------------------------------------------------------------------------


def _resolved(field_type: str, constraints: dict) -> ResolvedBlockField:
    """A ResolvedBlockField built directly.

    The other compiler tests here go through ``resolve_paths`` because they are asserting
    something about resolution. These are asserting one type mapping, so the field is built
    directly rather than staging a block, a version and a mount to reach it.
    """
    return ResolvedBlockField(
        path="occursAt",
        name="occursAt",
        field_id="fld-occurs",
        block_id="blk-mentions",
        namespace="acme.mentions",
        major=1,
        field_type=field_type,
        required=False,
        constraints=constraints,
        capability=Capability(),
    )


def test_an_array_of_timecodes_compiles_to_rational_times() -> None:
    """A relationship observed at several points in time — the case that found this.

    ``_subtype_schema`` carried its own scalar-only map (string/number/integer/boolean/
    date/dateTime) and fell through to ``{"type": "string"}`` for everything else. So an
    array of timecodes compiled to an array of STRINGS: the block published, the artifact
    looked authored, and every real payload was rejected at write time against a shape
    nobody chose. Both paths now build items with the same code that builds a top-level
    field.
    """
    schema = field_to_json_schema(_resolved("array", {"items": "timecode"}))
    assert schema["type"] == "array"
    items = schema["items"]
    assert items["type"] == "object", (
        f"an array of timecodes compiled to {items!r} — a RationalTime is an object, and a "
        "string here validates at publish and refuses every payload at write."
    )
    assert set(items["required"]) == {"value", "rate"}
    # The exact rational travels per item: 24000/1001 is not representable as a float, and
    # rounding a rate shifts every timecode derived from it.
    assert {"rateNum", "rateDen"} <= set(items["properties"])


@pytest.mark.parametrize(
    ("item_type", "expected_keys"),
    [
        ("timerange", {"startTime", "duration"}),
        ("boundingBox", {"x", "y", "w", "h"}),
        ("reference", {"targetBlockId", "targetFieldId"}),
    ],
)
def test_arrays_of_the_other_structural_types_keep_their_shape(item_type, expected_keys) -> None:
    """Timecode is the one the requirement named; it was never the only one affected."""
    items = field_to_json_schema(_resolved("array", {"items": item_type}))["items"]
    assert items["type"] == "object"
    assert expected_keys <= set(items["properties"])


def test_scalar_item_types_are_unchanged() -> None:
    """The regression check on the fix. ``dateTime`` in particular is spelled differently
    here than in the field-type vocabulary (``datetime``), so the scalar fast path is kept
    rather than folded into the general one."""
    assert field_to_json_schema(_resolved("array", {"items": "string"}))["items"] == {
        "type": "string"
    }
    assert field_to_json_schema(_resolved("array", {"items": "dateTime"}))["items"] == {
        "type": "string",
        "format": "date-time",
    }


def test_an_unrecognised_item_type_still_falls_back_to_string() -> None:
    """Deliberately preserved. Widening this to an unconstrained schema would quietly
    loosen every array that relies on the fallback today, which is a different change from
    the one being made."""
    assert field_to_json_schema(_resolved("array", {"items": "sideways"}))["items"] == {
        "type": "string"
    }


def test_an_enum_with_no_vocabulary_compiles_open_not_to_an_empty_enum() -> None:
    """An enum field that declares no values is OPEN (the catalog's ``allowed_values=None``).

    Compiling it to ``enum: []`` matched nothing, so ``storyType`` and ``sentiment`` were
    declared and mounted but every payload that set them was rejected.
    """
    from domain.block_compiler import _schema_for_type

    assert _schema_for_type("enum", {}) == {"type": "string"}
    assert _schema_for_type("enum", {"enum": None}) == {"type": "string"}
    # An explicit empty set is a tightening meet with no survivors, not an open enum -
    # conflict detection reports it, so it compiles to what it says.
    assert _schema_for_type("enum", {"enum": []}) == {"type": "string", "enum": []}
    assert _schema_for_type("enum", {"enum": ["b", "a"]}) == {"type": "string", "enum": ["a", "b"]}
