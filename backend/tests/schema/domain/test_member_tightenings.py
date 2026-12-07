"""Block-member tightenings reach the compiled artifact, and only honest ones publish.

A block member narrowing an open enum (`storyType` to the values a Story lane means) was
accepted, stored and hashed — and then ignored by resolution, so the lane compiled to a
plain string and validated every value.
"""

from __future__ import annotations

import pytest
from domain.block_compiler import compile_block_major, describe_block_fields, resolve_block_major
from domain.errors import SchemaValidationError
from domain.member_tightenings import validate_member_tightenings
from domain.records import Block, BlockFieldReference, BlockVersion, Field
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_OPEN = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"
_CLOSED = "fld-af2504e0-4f89-41d3-9a0c-0305e82c3303"
_TEXT = "fld-bf2504e0-4f89-41d3-9a0c-0305e82c3304"


def _field(field_id: str, type_: str, constraints: dict | None = None, **extra) -> Field:
    return Field(
        field_id=field_id,
        type=type_,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        constraints=constraints or {},
        **extra,
    )


FIELDS = [
    _field(_OPEN, "enum", display_name="Story Type", description="The story's format."),
    _field(_CLOSED, "enum", {"enum": ["positive", "neutral", "negative", "mixed"]}),
    _field(_TEXT, "text", {"maxLength": 500}, display_name="Summary"),
]


def _published(refs: list[BlockFieldReference]) -> tuple[Block, BlockVersion]:
    block = Block(
        block_id=_BLOCK,
        namespace="acme.stories",
        scope=Scope.ASSET,
        plane=Plane.ASSET,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        status=BlockStatus.ACTIVE,
        latest_major=1,
    )
    version = BlockVersion(
        block_id=_BLOCK,
        major=1,
        status=VersionStatus.ACTIVE,
        fields=refs,
        field_snapshot=FIELDS,
        content_hash="h",
    )
    return block, version


def test_a_member_vocabulary_on_an_open_enum_compiles_to_a_hard_enum():
    block, version = _published(
        [
            BlockFieldReference(
                field_id=_OPEN, name="storyType", tightenings={"enum": ["report", "live_shot"]}
            )
        ]
    )
    artifact = compile_block_major(block, version)
    assert artifact["properties"]["storyType"] == {
        "type": "string",
        "enum": ["live_shot", "report"],
    }


def test_described_fields_carry_catalog_prose_and_the_declared_vocabulary_order():
    block, version = _published(
        [
            BlockFieldReference(field_id=_TEXT, name="summary", required=True),
            BlockFieldReference(
                field_id=_OPEN, name="storyType", tightenings={"enum": ["report", "live_shot"]}
            ),
        ]
    )
    described = describe_block_fields(resolve_block_major(block, version))
    assert [d["name"] for d in described] == ["summary", "storyType"]
    story = described[1]
    assert story["enum"] == ["report", "live_shot"]  # declared order, not the sorted artifact
    assert story["displayName"] == "Story Type"
    assert story["description"] == "The story's format."
    assert described[0]["required"] is True and described[0]["enum"] is None


def test_an_untightened_open_enum_stays_open():
    block, version = _published([BlockFieldReference(field_id=_OPEN, name="storyType")])
    assert compile_block_major(block, version)["properties"]["storyType"] == {"type": "string"}


@pytest.mark.parametrize(
    ("field_id", "tightening", "message"),
    [
        (_CLOSED, {"enum": ["positive", "ecstatic"]}, "closed vocabulary"),
        (_TEXT, {"enum": ["a"]}, "Only an enum field"),
        (_OPEN, {"enum": []}, "non-empty"),
        (_OPEN, {"enum": ["a", "a"]}, "twice"),
        (_OPEN, {"required": True}, "own `required`"),
        (_OPEN, {"description": "x"}, "may narrow"),
        (_TEXT, {"maxLength": 900}, "looser"),
    ],
)
def test_a_tightening_that_does_not_narrow_is_refused(field_id, tightening, message):
    refs = [BlockFieldReference(field_id=field_id, name="f", tightenings=tightening)]
    with pytest.raises(SchemaValidationError, match=message):
        validate_member_tightenings(refs, FIELDS)


def test_an_honest_narrowing_passes():
    refs = [
        BlockFieldReference(field_id=_CLOSED, name="sentiment", tightenings={"enum": ["positive"]}),
        BlockFieldReference(field_id=_TEXT, name="summary", tightenings={"maxLength": 300}),
        BlockFieldReference(field_id=_OPEN, name="storyType", tightenings={"enum": ["report"]}),
    ]
    validate_member_tightenings(refs, FIELDS)


def test_a_mount_cannot_re_admit_a_value_the_block_member_closed_out():
    """A mount enum is a meet with the member's vocabulary, not an overlay."""
    from domain.path_resolver import _apply_tightenings

    member = {"enum": ["report", "live_shot", "analysis"]}
    assert _apply_tightenings(member, {"enum": ["live_shot", "sports"]}) == {"enum": ["live_shot"]}
    # On an open field the mount's own list is the vocabulary.
    assert _apply_tightenings({}, {"enum": ["a", "b"]}) == {"enum": ["a", "b"]}
