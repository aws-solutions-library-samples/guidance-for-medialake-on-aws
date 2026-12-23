"""One test per row of the bump table, plus unclassified and no change."""

from __future__ import annotations

import pytest
from domain.bump_classifier import Bump, classify, classify_changes, next_version
from domain.errors import NoChangeError, UnclassifiedChangeError
from domain.granularity_policy import GranularityPolicy
from domain.records import (
    BlockFieldReference,
    BlockVersion,
    EndpointConstraint,
    RelationshipSpec,
)
from domain.vocabulary import VersionStatus

_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_A = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"
_B = "fld-af2504e0-4f89-41d3-9a0c-0305e82c3303"
_C = "fld-bf2504e0-4f89-41d3-9a0c-0305e82c3304"


def _ref(field_id: str, name: str, **extra) -> BlockFieldReference:
    return BlockFieldReference(field_id=field_id, name=name, **extra)


def _version(fields=None, **extra) -> BlockVersion:
    if fields is None:
        fields = [_ref(_A, "title", required=True), _ref(_B, "summary")]
    return BlockVersion(
        block_id=_BLOCK, major=1, status=VersionStatus.ACTIVE, fields=fields, **extra
    )


def _with_a(**extra) -> BlockVersion:
    return _version([_ref(_A, "title", required=True, **extra), _ref(_B, "summary")])


# -- Major rows -----------------------------------------------------------------------------


def test_remove_a_field_is_major() -> None:
    assert classify(_version(), _version([_ref(_A, "title", required=True)])) is Bump.MAJOR


def test_rename_a_field_is_major() -> None:
    draft = _version([_ref(_A, "headline", required=True), _ref(_B, "summary")])
    assert classify(_version(), draft) is Bump.MAJOR


def test_add_a_required_field_is_major() -> None:
    draft = _version([*_version().fields, _ref(_C, "extra", required=True)])
    assert classify(_version(), draft) is Bump.MAJOR


def test_optional_to_required_is_major() -> None:
    draft = _version([_ref(_A, "title", required=True), _ref(_B, "summary", required=True)])
    assert classify(_version(), draft) is Bump.MAJOR


def test_close_an_open_block_is_major() -> None:
    assert classify(_version(open=True), _version(open=False)) is Bump.MAJOR


def test_add_a_tightening_is_major() -> None:
    assert classify(_with_a(), _with_a(tightenings={"maxLength": 80})) is Bump.MAJOR


def test_remove_an_enum_value_is_major() -> None:
    base = _with_a(tightenings={"enum": ["a", "b", "c"]})
    assert classify(base, _with_a(tightenings={"enum": ["a", "b"]})) is Bump.MAJOR


def test_narrow_a_ceiling_is_major() -> None:
    base = _with_a(tightenings={"maxLength": 100})
    assert classify(base, _with_a(tightenings={"maxLength": 50})) is Bump.MAJOR


def test_raise_a_floor_is_major() -> None:
    base = _with_a(tightenings={"minimum": 1})
    assert classify(base, _with_a(tightenings={"minimum": 5})) is Bump.MAJOR


def test_change_the_key_rule_is_major() -> None:
    assert classify(_version(), _version(key_policy=["title"])) is Bump.MAJOR


def test_change_the_granularity_is_major() -> None:
    draft = _version(granularity_policy=GranularityPolicy(enabled=True, target_duration_ms=5000))
    assert classify(_version(), draft) is Bump.MAJOR


def _rel(**extra) -> RelationshipSpec:
    spec = {"source_types": ["person"], "target_types": ["org"], "cardinality": "many_to_many"}
    spec.update(extra)
    return RelationshipSpec(**spec)


def test_remove_an_endpoint_type_is_major() -> None:
    base = _version(relationship=_rel(source_types=["person", "bot"]))
    assert classify(base, _version(relationship=_rel())) is Bump.MAJOR


def test_narrow_cardinality_is_major() -> None:
    draft = _version(relationship=_rel(cardinality="one_to_one"))
    assert classify(_version(relationship=_rel()), draft) is Bump.MAJOR


def test_refuse_circular_links_is_major() -> None:
    base = _version(relationship=_rel(allow_circular=True))
    assert classify(base, _version(relationship=_rel(allow_circular=False))) is Bump.MAJOR


def test_add_an_endpoint_constraint_is_major() -> None:
    constraint = EndpointConstraint(entity_type_id="sch-person", fields={"kind": ["human"]})
    draft = _version(relationship=_rel(endpoint_constraints={"source": constraint}))
    assert classify(_version(relationship=_rel()), draft) is Bump.MAJOR


def test_narrow_an_endpoint_constraint_is_major() -> None:
    wide = EndpointConstraint(entity_type_id="sch-person", fields={"kind": ["human", "bot"]})
    tight = EndpointConstraint(entity_type_id="sch-person", fields={"kind": ["human"]})
    base = _version(relationship=_rel(endpoint_constraints={"source": wide}))
    draft = _version(relationship=_rel(endpoint_constraints={"source": tight}))
    assert classify(base, draft) is Bump.MAJOR


# -- Minor rows -----------------------------------------------------------------------------


def test_add_an_optional_field_is_minor() -> None:
    draft = _version([*_version().fields, _ref(_C, "extra")])
    assert classify(_version(), draft) is Bump.MINOR


def test_required_to_optional_is_minor() -> None:
    draft = _version([_ref(_A, "title"), _ref(_B, "summary")])
    assert classify(_version(), draft) is Bump.MINOR


def test_open_a_closed_block_is_minor() -> None:
    assert classify(_version(open=False), _version(open=True)) is Bump.MINOR


def test_remove_a_tightening_is_minor() -> None:
    assert classify(_with_a(tightenings={"maxLength": 80}), _with_a()) is Bump.MINOR


def test_add_an_enum_value_is_minor() -> None:
    base = _with_a(tightenings={"enum": ["a", "b"]})
    assert classify(base, _with_a(tightenings={"enum": ["a", "b", "c"]})) is Bump.MINOR


def test_widen_a_ceiling_is_minor() -> None:
    base = _with_a(tightenings={"maxLength": 50})
    assert classify(base, _with_a(tightenings={"maxLength": 100})) is Bump.MINOR


def test_lower_a_floor_is_minor() -> None:
    base = _with_a(tightenings={"minimum": 5})
    assert classify(base, _with_a(tightenings={"minimum": 1})) is Bump.MINOR


def test_add_an_endpoint_type_is_minor() -> None:
    draft = _version(relationship=_rel(target_types=["org", "team"]))
    assert classify(_version(relationship=_rel()), draft) is Bump.MINOR


def test_relax_cardinality_is_minor() -> None:
    base = _version(relationship=_rel(cardinality="one_to_one"))
    assert classify(base, _version(relationship=_rel(cardinality="many_to_many"))) is Bump.MINOR


def test_allow_circular_links_is_minor() -> None:
    draft = _version(relationship=_rel(allow_circular=True))
    assert classify(_version(relationship=_rel()), draft) is Bump.MINOR


def test_relax_an_endpoint_constraint_is_minor() -> None:
    wide = EndpointConstraint(entity_type_id="sch-person", fields={"kind": ["human", "bot"]})
    tight = EndpointConstraint(entity_type_id="sch-person", fields={"kind": ["human"]})
    base = _version(relationship=_rel(endpoint_constraints={"source": tight}))
    draft = _version(relationship=_rel(endpoint_constraints={"source": wide}))
    assert classify(base, draft) is Bump.MINOR


# -- Patch row ------------------------------------------------------------------------------


def test_change_a_raw_tag_path_is_patch() -> None:
    assert classify(_with_a(source_tag="XMP:Title"), _with_a(source_tag="IPTC:Headline")) is (
        Bump.PATCH
    )


def test_set_a_raw_tag_path_is_patch() -> None:
    assert classify(_with_a(), _with_a(source_tag="XMP:Title")) is Bump.PATCH


# -- Combination, no change, unclassified, first version ------------------------------------


def test_the_largest_bump_wins() -> None:
    draft = _version(
        [_ref(_A, "title", required=True, source_tag="X"), _ref(_B, "summary"), _ref(_C, "n")]
    )
    kinds = {change.kind: change.bump for change in classify_changes(_version(), draft)}
    assert kinds == {"source_tag_changed": Bump.PATCH, "optional_field_added": Bump.MINOR}
    assert classify(_version(), draft) is Bump.MINOR


def test_reordering_fields_is_no_change() -> None:
    reordered = _version(list(reversed(_version().fields)))
    with pytest.raises(NoChangeError) as caught:
        classify(_version(), reordered)
    assert caught.value.error_code == "SCHEMA-072"


def test_a_draft_equal_to_its_base_is_refused() -> None:
    with pytest.raises(NoChangeError):
        classify(_version(), _version())


def test_an_attribute_the_table_does_not_name_is_refused() -> None:
    class Extended(BlockVersion):
        flavour: str = ""

    base = Extended(block_id=_BLOCK, major=1, fields=_version().fields)
    draft = Extended(block_id=_BLOCK, major=1, fields=_version().fields, flavour="x")
    with pytest.raises(UnclassifiedChangeError) as caught:
        classify(base, draft)
    assert caught.value.error_code == "SCHEMA-071"
    assert "flavour" in str(caught.value)


def test_a_relationship_attribute_the_table_does_not_name_is_refused() -> None:
    base = _version(relationship=_rel(reverse_label="has"))
    with pytest.raises(UnclassifiedChangeError):
        classify(base, _version(relationship=_rel(reverse_label="holds")))


def test_the_first_version_is_a_major() -> None:
    assert classify(None, _version()) is Bump.MAJOR


# -- Next version ---------------------------------------------------------------------------


def test_next_version_per_bump() -> None:
    base = BlockVersion(block_id=_BLOCK, major=2, minor=3, patch=1, status=VersionStatus.ACTIVE)
    assert next_version(Bump.MAJOR, base, latest_major=4) == (5, 0, 0)
    assert next_version(Bump.MAJOR, None, latest_major=0) == (1, 0, 0)
    assert next_version(Bump.MINOR, base, latest_major=4) == (2, 4, 0)
    assert next_version(Bump.PATCH, base, latest_major=4) == (2, 3, 2)
