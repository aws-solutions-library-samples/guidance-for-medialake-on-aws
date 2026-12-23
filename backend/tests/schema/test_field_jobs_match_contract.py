"""The job set, the unit set and the job rules in the service equal the ones the contract names.

``docs/api/schema.yaml`` documents `FieldJob` (with its `x-job-rules` table), `FieldUnit` and the
error codes. The screens hold the same sets as typed constants and a test on their side compares
them to this file, so this test is the other half: service equals contract, contract equals
screens.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from domain.field_types import UNIT_FIELD_TYPES, FieldUnit
from domain.presentation import JOB_RULES, FieldJob

_SPEC_PATH = Path(__file__).resolve().parents[3] / "docs" / "api" / "schema.yaml"
_SPEC_TEXT = _SPEC_PATH.read_text(encoding="utf-8")
_COMPONENTS = yaml.safe_load(_SPEC_TEXT)["components"]["schemas"]


def test_the_job_enum_equals_the_contract() -> None:
    assert [j.value for j in FieldJob] == _COMPONENTS["FieldJob"]["enum"]


def test_the_unit_enum_equals_the_contract() -> None:
    assert [u.value for u in FieldUnit] == _COMPONENTS["FieldUnit"]["enum"]


def test_the_job_rules_equal_the_contract_table() -> None:
    table = _COMPONENTS["FieldJob"]["x-job-rules"]
    assert set(table) == {j.value for j in FieldJob}
    for job, rule in JOB_RULES.items():
        documented = table[job.value]
        assert set(documented["scopes"]) == set(rule.scopes), job
        assert documented["segmentPlane"] is rule.segment_plane, job
        assert set(documented["types"]) == set(rule.types), job


def test_the_job_is_a_member_of_the_display_entry_and_the_pointer_keys_are_gone() -> None:
    entry = _COMPONENTS["FieldDisplayEntry"]["properties"]
    assert "job" in entry
    presentation = _COMPONENTS["Presentation"]["properties"]
    for removed in (
        "titleField",
        "subtitleField",
        "thumbnailField",
        "geoField",
        "colorBy",
        "confidenceField",
    ):
        assert removed not in presentation, removed


def test_the_field_shapes_carry_the_unit_and_the_names() -> None:
    for name in ("Field", "CreateFieldRequest"):
        props = _COMPONENTS[name]["properties"]
        assert "displayNames" in props, name
        assert "valueNames" in props, name
        assert "FieldUnit" in str(props["unit"]), name
    update = _COMPONENTS["UpdateFieldPresentationRequest"]["properties"]
    assert "displayNames" in update
    assert "valueNames" in update


def test_the_three_new_codes_are_documented() -> None:
    for code in ("SCHEMA-082", "SCHEMA-083", "SCHEMA-084"):
        assert code in _SPEC_TEXT, code


def test_only_number_types_hold_a_unit() -> None:
    assert sorted(UNIT_FIELD_TYPES) == ["integer", "number"]
