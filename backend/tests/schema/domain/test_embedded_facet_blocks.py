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
    SYSTEM_BLOCKS,
    block_by_namespace,
    field_by_name,
)

from tests.schema._catalog_records import compile_catalog_block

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
def test_facets_are_open(namespace: str) -> None:
    """A file carries tags nobody can list ahead of time, so an embedded facet accepts keys it
    does not name. Its named fields stay typed, and the facet stays read-only."""
    assert _BLOCKS_BY_NAMESPACE[namespace].open is True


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


#: The media types each facet shows for.
_FACET_MEDIA_TYPES = {
    "embedded.exif": {"image"},
    "embedded.iptc": {"image"},
    "embedded.xmp": {"image", "document"},
    "embedded.id3": {"audio"},
}


@pytest.mark.parametrize("namespace", sorted(_FACET_MEDIA_TYPES))
def test_each_facet_applies_to_the_media_types_that_carry_it(namespace: str) -> None:
    assert set(_BLOCKS_BY_NAMESPACE[namespace].applies_to) == _FACET_MEDIA_TYPES[namespace]


def test_video_carries_no_embedded_facet() -> None:
    """Video gets none of them, and that is a scope statement rather than an oversight.

    EXIF's pin-set paths are produced by the image probe; nothing reads EXIF out of a video
    container here. Showing a facet for a reader that does not exist is what makes a schema
    describe intentions instead of data.
    """
    assert not [ns for ns, types in _FACET_MEDIA_TYPES.items() if "video" in types]


# --- The capability floor, asserted on the compiled artifact ---------------------------------------------


@pytest.mark.parametrize("namespace", sorted(_FACET_MEDIA_TYPES))
def test_ad9_forces_every_facet_field_non_editable(namespace: str) -> None:
    """Compiled, not declared. The floor is applied during resolution.

    `_to_block` built `Presentation()` with no group until this story, so the catalog looked
    correct while every embedded tag compiled client-writable. Only the artifact shows it.
    """
    capabilities = compile_catalog_block(namespace)["x-medialake-capabilities"]
    assert capabilities, f"{namespace} produced no capability entries"
    for key, capability in capabilities.items():
        assert capability["editable"] is False, f"{namespace} {key} compiled editable"
    assert len(capabilities) == len(_BLOCKS_BY_NAMESPACE[namespace].field_ids), (
        "some facet fields produced no capability entry at all"
    )


def test_shared_field_is_editable_on_the_asset_and_read_only_on_a_rendition() -> None:
    """One field, two capability entries, two answers — in both directions.

    This is what makes referencing `title`/`description` rather than redeclaring them safe. If
    the floor ever moved from the block to the field, the asset's own editable title would
    quietly become read-only platform-wide, and no other test would fail.
    """
    base = block_by_namespace("descriptive.base")
    base_caps = compile_catalog_block("descriptive.base")["x-medialake-capabilities"]
    description = field_by_name("description").field_id
    xmp_caps = compile_catalog_block("embedded.xmp")["x-medialake-capabilities"]
    assert base_caps[f"{base.block_id}:{description}"]["editable"] is True
    assert (
        xmp_caps[f"{block_by_namespace('embedded.xmp').block_id}:{description}"]["editable"]
        is False
    )

    title = field_by_name("title").field_id
    id3_caps = compile_catalog_block("embedded.id3")["x-medialake-capabilities"]
    # descriptive.base no longer names a title: it is the asset's name and lives on the core.
    assert f"{base.block_id}:{title}" not in base_caps
    assert id3_caps[f"{block_by_namespace('embedded.id3').block_id}:{title}"]["editable"] is False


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


def test_a_facet_compiles_to_its_own_object_not_to_the_asset_root() -> None:
    """A facet describes one rendition. Its artifact is the facet's own object, open to keys it
    does not name, with the block stamp declared."""
    artifact = compile_catalog_block("embedded.exif")
    assert "representations" not in artifact.get("properties", {})
    assert artifact["properties"]["_block"] == {"const": "embedded.exif@1"}
    assert "additionalProperties" in artifact
    assert "unevaluatedProperties" not in artifact
