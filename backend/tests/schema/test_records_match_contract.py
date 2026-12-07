"""The V2 domain records must agree with the frozen contract.

``docs/api/schema.yaml`` is frozen as the normative source and the
records are built against it. Nothing else makes those two agree: the wire
shape is camelCase and the storage shape is snake_case, so a field that exists on
only one side is invisible to both a schema validator and a type checker.

This suite is deliberately one-directional on properties — every property the
contract declares must exist on the model — because the model legitimately holds
storage-only attributes (``created_by``, ``owner_tenant_id`` on records where the
wire shape carries it implicitly) that the wire shape does not. The **enums**, by
contrast, are checked for exact equality: an extra value on either side is a
value one of the two will reject.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from domain.records import (
    Axis,
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Mount,
    Presentation,
    SchemaProfile,
)
from domain.vocabulary import (
    Assignment,
    BlockStatus,
    Cardinality,
    MountKind,
    Origin,
    Plane,
    Rung,
    Scope,
    VersionStatus,
)
from pydantic import BaseModel

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SPEC_PATH = _REPO_ROOT / "docs" / "api" / "schema.yaml"

#: Contract component → domain model. The six records plus the value objects
#: they embed, because a record agreeing on its own properties while embedding a
#: divergent sub-object is not agreement.
_RECORD_MAP: dict[str, type[BaseModel]] = {
    "Field": Field,
    "BlockFieldReference": BlockFieldReference,
    "Block": Block,
    "BlockVersion": BlockVersion,
    "Mount": Mount,
    "SchemaProfile": SchemaProfile,
    "Axis": Axis,
    "Presentation": Presentation,
    "BlockConfig": BlockConfig,
    "Capability": Capability,
}

#: Contract enum component → domain ``StrEnum``.
_ENUM_MAP: dict[str, type[Any]] = {
    "Plane": Plane,
    "Scope": Scope,
    "Cardinality": Cardinality,
    "Origin": Origin,
    "BlockStatus": BlockStatus,
    "VersionStatus": VersionStatus,
}

#: Properties the contract declares that the domain record deliberately does not
#: carry as a stored attribute, each with the reason. An entry here is a claim
#: under review, not a waiver — which is why the reason is required and why the
#: dict is asserted to be exhaustively used.
#:
#: One entry: ``resolvableMajor`` is derived per read from the block's majors (highest
#: active, else highest deprecated). Storing it on the block would be a second answer that a
#: publish or a deprecate could leave stale.
_DERIVED_NOT_STORED: dict[tuple[str, str], str] = {
    ("Block", "resolvableMajor"): "derived from the block's majors on every read",
}


def _snake(name: str) -> str:
    """camelCase → snake_case, matching the platform's wire↔storage convention."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return yaml.safe_load(_SPEC_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def components(spec: dict[str, Any]) -> dict[str, Any]:
    return spec["components"]["schemas"]


@pytest.mark.parametrize("component", sorted(_RECORD_MAP))
def test_every_contract_property_exists_on_the_domain_record(
    components: dict[str, Any], component: str
) -> None:
    model = _RECORD_MAP[component]
    declared = components[component].get("properties", {})
    model_fields = set(model.model_fields)
    missing = [
        wire
        for wire in declared
        if _snake(wire) not in model_fields and (component, wire) not in _DERIVED_NOT_STORED
    ]
    assert not missing, (
        f"{component} declares {missing} in docs/api/schema.yaml but "
        f"domain.records.{model.__name__} has no such attribute. The contract is "
        "the source of truth — add the attribute or change the "
        "contract deliberately."
    )


@pytest.mark.parametrize("component", sorted(_RECORD_MAP))
def test_every_required_contract_property_is_required_or_defaulted(
    components: dict[str, Any], component: str
) -> None:
    """A contract-required property must not be silently optional-and-absent.

    Pydantic lets a field be optional with a default, which is fine — what is
    not fine is the attribute not existing, because then a caller supplying it
    gets a 200 and no stored value.
    """
    model = _RECORD_MAP[component]
    for wire in components[component].get("required", []):
        assert _snake(wire) in model.model_fields, (
            f"{component}.{wire} is required by the contract but is absent from "
            f"domain.records.{model.__name__}."
        )


@pytest.mark.parametrize("component", sorted(_ENUM_MAP))
def test_enum_values_match_the_contract_exactly(components: dict[str, Any], component: str) -> None:
    contract_values = set(components[component]["enum"])
    domain_values = {member.value for member in _ENUM_MAP[component]}
    assert contract_values == domain_values, (
        f"{component}: contract has {sorted(contract_values)}, domain has "
        f"{sorted(domain_values)}. An extra value on either side is a value the "
        "other will reject at runtime."
    )


def test_mount_kind_matches_the_inline_enum_on_mount_kind(
    components: dict[str, Any],
) -> None:
    """``Mount.kind`` is inline in the contract rather than a named component."""
    contract_values = set(components["Mount"]["properties"]["kind"]["enum"])
    assert contract_values == {member.value for member in MountKind}


def test_assignment_matches_the_inline_enums_on_axis_and_profile(
    components: dict[str, Any],
) -> None:
    domain_values = {member.value for member in Assignment}
    for component in ("Axis", "SchemaProfile"):
        contract_values = set(components[component]["properties"]["assignment"]["enum"])
        assert contract_values == domain_values, component


def test_rung_matches_the_capability_key_component(components: dict[str, Any]) -> None:
    """The rung decides whether filter/sort are physically possible."""
    capability_key = components["CapabilityKey"]["allOf"][1]["properties"]
    contract_values = set(capability_key["rung"]["enum"])
    assert contract_values == {member.value for member in Rung}


def test_the_field_reference_component_is_closed_and_carries_no_major(
    components: dict[str, Any],
) -> None:
    """The wire side, asserted here so the two halves cannot drift.

    ``additionalProperties: false`` is what makes an ``@major``-carrying
    reference a 400 rather than a silently-ignored field — the hole the
    negative fixture found.
    """
    component = components["BlockFieldReference"]
    assert component["additionalProperties"] is False
    assert "major" not in component["properties"]
    assert set(component["required"]) == {"fieldId", "name"}


def test_the_field_component_carries_no_name(components: dict[str, Any]) -> None:
    """The wire name is per-block, so it cannot live on the field."""
    assert "name" not in components["Field"]["properties"]
    assert "name" not in Field.model_fields


def test_the_block_version_component_carries_the_snapshot(
    components: dict[str, Any],
) -> None:
    """F1: without the snapshot, a published major is not reproducible."""
    snapshot = components["BlockVersion"]["properties"]["fieldSnapshot"]
    assert snapshot["items"]["$ref"].endswith("/Field")
    assert "field_snapshot" in BlockVersion.model_fields


def test_the_profile_and_mount_components_both_carry_a_revision(
    components: dict[str, Any],
) -> None:
    """The cache key is built from these, so they are not optional."""
    assert "revision" in components["SchemaProfile"]["properties"]
    assert "revision" in components["Mount"]["properties"]
    assert "revision" in components["SchemaProfile"]["required"]
    assert "revision" in SchemaProfile.model_fields
    assert "revision" in Mount.model_fields


def test_the_cache_key_inputs_component_requires_the_mount_table_digest(
    components: dict[str, Any],
) -> None:
    """The single correction that makes a profile edit take effect."""
    assert "mountTableDigest" in components["CacheKeyInputs"]["required"]


def test_the_derived_not_stored_waivers_are_all_still_in_use(
    components: dict[str, Any],
) -> None:
    """A waiver for a property the contract no longer declares hides a change."""
    for component, wire in _DERIVED_NOT_STORED:
        assert wire in components[component].get("properties", {}), (
            f"_DERIVED_NOT_STORED waives {component}.{wire}, which the contract no "
            "longer declares. Remove the waiver."
        )
