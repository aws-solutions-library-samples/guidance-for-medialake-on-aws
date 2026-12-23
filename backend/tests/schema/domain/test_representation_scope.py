"""The publish rule that keeps a path's type stable across majors (SCHEMA-065).

A major re-typing a path an earlier major published is refused, because documents already in the
index hold the old type.
"""

from __future__ import annotations

import pytest
from domain.errors import PathTypeChangedError
from domain.identifiers import BLOCK_PREFIX, FIELD_PREFIX, mint_id
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Field,
)
from domain.vocabulary import Plane, Scope, VersionStatus

TENANT = "t-rep"


def _block(namespace: str, scope: Scope = Scope.ASSET) -> Block:
    return Block(
        block_id=mint_id(BLOCK_PREFIX),
        namespace=namespace,
        plane=Plane.ASSET,
        scope=scope,
        owner_tenant_id=TENANT,
    )


def _field(field_type: str = "string", **kwargs) -> Field:
    return Field(field_id=mint_id(FIELD_PREFIX), type=field_type, owner_tenant_id=TENANT, **kwargs)


def _version(block: Block, major: int, name: str, field: Field, status=VersionStatus.ACTIVE):
    return BlockVersion(
        block_id=block.block_id,
        major=major,
        status=status,
        fields=[BlockFieldReference(field_id=field.field_id, name=name)],
        field_snapshot=[field],
        content_hash=f"h-{block.block_id}-{major}",
    )


# --------------------------------------------------------------------------- #
# SCHEMA-065 — a published path keeps its type
# --------------------------------------------------------------------------- #


def _assert_stable(block: Block, major: int, name: str, field: Field, earlier: list[BlockVersion]):
    """Run the publish check for one incoming ``name -> field`` against ``earlier`` rows."""
    from api.routes import block_versions

    block_versions._assert_path_types_stable(
        block,
        (major, 0, 0),
        [BlockFieldReference(field_id=field.field_id, name=name)],
        [field],
        earlier,
    )


def test_a_major_that_retypes_a_published_path_is_schema_065() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("string"))
    with pytest.raises(PathTypeChangedError) as exc:
        _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])
    assert exc.value.error_code == "SCHEMA-065"
    assert "bitrate" in str(exc.value)


def test_an_archived_major_still_pins_the_type() -> None:
    """Its documents are still in the index under the old type."""
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("string"), VersionStatus.ARCHIVED)
    with pytest.raises(PathTypeChangedError):
        _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])


def test_an_array_item_type_change_is_a_type_change() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "tags", _field("array", constraints={"items": {"type": "string"}}))
    incoming = _field("array", constraints={"items": {"type": "integer"}})
    with pytest.raises(PathTypeChangedError):
        _assert_stable(block, 2, "tags", incoming, [earlier])


@pytest.mark.parametrize(
    ("earlier_items", "incoming_items"),
    [
        ("timecode", "timecode"),
        ("timecode", {"type": "timecode"}),
        ({"type": "timecode"}, "timecode"),
        ({"type": "timecode"}, {"type": "timecode"}),
    ],
)
def test_an_item_type_given_as_a_name_or_a_schema_publishes(earlier_items, incoming_items) -> None:
    """The catalog stores ``items`` as a type name; an author may write a schema. Same type."""
    block = _block("acme.tech")
    earlier = _version(block, 1, "occursAt", _field("array", constraints={"items": earlier_items}))
    _assert_stable(
        block, 2, "occursAt", _field("array", constraints={"items": incoming_items}), [earlier]
    )


def test_an_item_type_name_change_is_a_type_change() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "tags", _field("array", constraints={"items": "string"}))
    with pytest.raises(PathTypeChangedError):
        _assert_stable(
            block, 2, "tags", _field("array", constraints={"items": {"type": "number"}}), [earlier]
        )


def test_both_item_spellings_have_one_path_signature() -> None:
    from api.routes.block_versions import _path_signature

    named = _path_signature(_field("array", constraints={"items": "timecode"}))
    schema = _path_signature(_field("array", constraints={"items": {"type": "timecode"}}))
    assert named == schema == "array<timecode>"
    assert _path_signature(_field("array")) == "array<?>"


def test_a_minor_cannot_retype_a_path_of_its_own_major() -> None:
    """Every earlier row counts, the same major's included: an index only grows."""
    block = _block("acme.tech")
    earlier = _version(block, 2, "bitrate", _field("string"))
    with pytest.raises(PathTypeChangedError):
        _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])


def test_a_superseded_row_still_pins_the_type() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("string"), VersionStatus.SUPERSEDED)
    with pytest.raises(PathTypeChangedError):
        _assert_stable(block, 1, "bitrate", _field("integer"), [earlier])


def test_the_same_type_or_a_new_path_publishes() -> None:
    block = _block("acme.tech")
    earlier = _version(block, 1, "bitrate", _field("integer"))
    _assert_stable(block, 2, "bitrate", _field("integer"), [earlier])
    _assert_stable(block, 2, "bitrate_text", _field("string"), [earlier])
