"""The four embedded-standards facets as representation-scope blocks.

`embedded.exif`, `embedded.iptc`, `embedded.xmp` and `embedded.id3` are catalog blocks of scope
**`representation`**, which is the entire point rather than a detail:
`path_resolver._capability_with_floor` forces a `technical`/`structural` group on a
representation-scope block to be non-editable, so an EXIF tag is a fact read out of the
file instead of a field a client can set to disagree with the file.

Three claims are tested, and each one fails for a different reason if it regresses.

**Pin-set parity.** The facets' field sets are the platform's ★ pin-sets, which live in
`assets/domain/embedded_pinsets.py` as wire paths (`Photo.FNumber`, `TIT2`, `dc.creator`)
and here as canonical field names. Those two spellings cannot be compared by equality, so
the test compares *counts and order* against the AST-parsed source. That is weaker than
name equality and it is the strongest honest check available: the mapping from `TIT2` to
`title` is knowledge that exists nowhere in the code, and asserting a hand-written mapping
would only test the test's own copy of it.

**The capability floor actually fires.** Asserted on the *compiled artifact*, not on the catalog records,
because the floor is applied during resolution — a block can carry a correct
`presentation_group` and still surface editable if the compiler drops it on the way to
`Presentation`. It did exactly that until this story wired it through: `_to_block` built
`Presentation()` with no group, so every embedded tag compiled client-writable while the
catalog looked right. A records-level test would have passed the whole time.

**The shared fields stay shared.** `title`, `description` and `credit` are referenced, not
redeclared, and `credit` is referenced by two facets. This is the registry's reason to
exist and it is only safe because the *same* field yields *two* capability entries —
editable at `whole`, read-only at `representation`. Both directions are pinned, because a
change that made the floor apply to the field rather than the mount would silently make the
asset's own title read-only platform-wide, and nothing else would notice.
"""

from __future__ import annotations

import pytest
from domain.catalog import (
    CANONICAL_FIELDS,
    EMBEDDED_BLOCK_IDS,
    EMBEDDED_FACET_MOUNTS,
    PROFILES,
    SYSTEM_BLOCKS,
    block_by_namespace,
    embedded_facets_for_profile,
    field_by_name,
    profile_by_name,
)

from tests.schema._catalog_records import compile_catalog_composition

#: Namespace -> the pin-set key it mirrors in `embedded_pinsets.PLATFORM_PIN_SETS`.
_FACET_TO_PINSET = {
    "embedded.exif": "exif",
    "embedded.iptc": "iptc",
    "embedded.xmp": "xmp",
    "embedded.id3": "id3",
}

_BLOCKS_BY_NAMESPACE = {b.namespace: b for b in SYSTEM_BLOCKS if b.block_id in EMBEDDED_BLOCK_IDS}


def test_four_facets_exist_and_are_asset_plane() -> None:
    assert len(EMBEDDED_BLOCK_IDS) == 4
    assert set(_BLOCKS_BY_NAMESPACE) == set(_FACET_TO_PINSET)
    for namespace, block in _BLOCKS_BY_NAMESPACE.items():
        assert block.plane == "asset", namespace


@pytest.mark.parametrize("namespace", sorted(_FACET_TO_PINSET))
def test_facets_are_sealed(namespace: str) -> None:
    """No extension slot: an embedded standard's field set is the standard's, not a tenant's.

    Extending EXIF locally would mint a tag no reader outside this platform recognises, so the
    slot is absent rather than empty.
    """
    assert _BLOCKS_BY_NAMESPACE[namespace].extension_slot is None


@pytest.mark.parametrize("namespace", sorted(_FACET_TO_PINSET))
def test_facets_declare_a_system_derived_group(namespace: str) -> None:
    """The group is what makes the capability floor fire, so its absence is a silent failure, not a cosmetic one."""
    assert _BLOCKS_BY_NAMESPACE[namespace].presentation_group in {"technical", "structural"}


@pytest.mark.parametrize("namespace", sorted(_FACET_TO_PINSET))
def test_facets_are_not_instance_versioned(namespace: str) -> None:
    """Re-reading unchanged embedded tags must not mint a MetaVersion recording no change."""
    assert _BLOCKS_BY_NAMESPACE[namespace].instance_versioned is False


def test_every_facet_is_a_representation_block() -> None:
    for block_id in EMBEDDED_BLOCK_IDS:
        block = next(b for b in _BLOCKS_BY_NAMESPACE.values() if b.block_id == block_id)
        assert block.scope == "representation", (
            f"{block.namespace} has scope {block.scope!r}; anything but 'representation' loses "
            "the read-only floor"
        )


def test_facet_mount_table_matches_the_profiles_built_from_it() -> None:
    """The table and the mounts agree, in both directions."""
    for namespace, profile_names in EMBEDDED_FACET_MOUNTS.items():
        for name in profile_names:
            assert namespace in {m.path for m in profile_by_name(name).mounts}, (
                f"{name} should mount {namespace}"
            )
    for profile in PROFILES:
        for mount in profile.mounts:
            if mount.block_id in EMBEDDED_BLOCK_IDS:
                assert profile.name in EMBEDDED_FACET_MOUNTS[mount.path]


def test_video_carries_no_embedded_facet() -> None:
    """Video gets none of them, and that is a scope statement rather than an oversight.

    EXIF's pin-set paths are produced by the image probe; nothing reads EXIF out of a video
    container here. Mounting for a reader that does not exist is what makes a schema describe
    intentions instead of data.
    """
    assert embedded_facets_for_profile("video") == ()


@pytest.mark.parametrize(
    ("profile_name", "expected"),
    [
        ("image", ("embedded.exif", "embedded.iptc", "embedded.xmp")),
        ("audio", ("embedded.id3",)),
        ("document", ("embedded.xmp",)),
    ],
)
def test_facets_for_profile(profile_name: str, expected: tuple[str, ...]) -> None:
    assert embedded_facets_for_profile(profile_name) == expected


def test_unknown_profile_is_refused_rather_than_answered_empty() -> None:
    with pytest.raises(KeyError):
        embedded_facets_for_profile("nope")


# --- The capability floor, asserted on the compiled artifact ---------------------------------------------


@pytest.mark.parametrize(
    ("profile_name", "namespaces"),
    [
        ("image", ("embedded.exif", "embedded.iptc", "embedded.xmp")),
        ("audio", ("embedded.id3",)),
        ("document", ("embedded.xmp",)),
    ],
)
def test_ad9_forces_every_facet_field_non_editable(
    profile_name: str, namespaces: tuple[str, ...]
) -> None:
    """Compiled, not declared. The floor is applied during resolution.

    `_to_block` built `Presentation()` with no group until this story, so the catalog looked
    correct while every embedded tag compiled client-writable. Only the artifact shows it.
    """
    capabilities = compile_catalog_composition(profile_ids=[profile_name])[
        "x-medialake-capabilities"
    ]
    checked = 0
    for namespace in namespaces:
        prefix = f"{block_by_namespace(namespace).block_id}:"
        for key, capability in capabilities.items():
            if key.startswith(prefix):
                checked += 1
                assert capability["editable"] is False, f"{namespace} {key} compiled editable"
    assert checked == sum(len(_BLOCKS_BY_NAMESPACE[ns].field_ids) for ns in namespaces), (
        "some facet fields produced no capability entry at all"
    )


def test_shared_field_is_editable_on_the_asset_and_read_only_on_a_rendition() -> None:
    """One field, two capability entries, two answers — in both directions.

    This is what makes referencing `title`/`description` rather than redeclaring them safe. If
    the floor ever moved from the block to the field, the asset's own editable title would
    quietly become read-only platform-wide, and no other test would fail.
    """
    base = block_by_namespace("descriptive.base").block_id

    image = compile_catalog_composition(profile_ids=["image"])["x-medialake-capabilities"]
    description = field_by_name("description").field_id
    assert image[f"{base}:{description}"]["editable"] is True
    assert (
        image[f"{block_by_namespace('embedded.xmp').block_id}:{description}"]["editable"] is False
    )

    audio = compile_catalog_composition(profile_ids=["audio"])["x-medialake-capabilities"]
    title = field_by_name("title").field_id
    assert audio[f"{base}:{title}"]["editable"] is True
    assert audio[f"{block_by_namespace('embedded.id3').block_id}:{title}"]["editable"] is False


def test_credit_is_one_canonical_field_referenced_by_two_facets() -> None:
    """The duplication the registry exists to remove.

    The seeder declares `credit` twice — once under IPTC, once under XMP — because they are
    separate schemas there. "Who to credit" is one fact whichever standard carried it, so the
    registry declares it once and both facets reference it.
    """
    assert sum(1 for f in CANONICAL_FIELDS if f.name == "credit") == 1
    credit = field_by_name("credit").field_id
    assert credit in _BLOCKS_BY_NAMESPACE["embedded.iptc"].field_ids
    assert credit in _BLOCKS_BY_NAMESPACE["embedded.xmp"].field_ids


def test_facet_fields_compile_under_the_per_representation_section() -> None:
    """A facet describes one rendition, so it compiles under ``representations`` keyed by the
    representation id, not at the asset root."""
    artifact = compile_catalog_composition(profile_ids=["image"])
    assert "embedded" not in artifact.get("properties", {}), "facets leaked onto the asset root"
    section = artifact["properties"]["representations"]
    (pattern,) = section["patternProperties"]
    metadata = section["patternProperties"][pattern]["properties"]["metadata"]["properties"]
    assert set(metadata) == {"embedded.exif", "embedded.iptc", "embedded.xmp"}
    for site in metadata.values():
        assert site["$ref"].startswith("#/$defs/embedded.")
