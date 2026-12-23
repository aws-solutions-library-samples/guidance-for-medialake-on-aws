"""Tests for the domain-pure compiled-schema validator."""

from domain.models import ComplianceStatus
from domain.schema_validator import (
    CAPABILITIES_KEY,
    CompiledArtifact,
    SchemaStatus,
    capabilities_by_field_name,
    capabilities_of,
    field_capability,
    validate_patch,
    validate_value,
)


def _compiled(*, required=None, extra_props=None):
    props = {
        "title": {"type": "string", "minLength": 1, "maxLength": 5},
        "count": {"type": "number", "minimum": 0, "maximum": 10},
        "kind": {"type": "string", "enum": ["a", "b"]},
    }
    if extra_props:
        props.update(extra_props)
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": props,
        CAPABILITIES_KEY: {
            "title": {"editable": True, "systemDefined": False, "sortable": True},
            "count": {"editable": False, "systemDefined": True},
        },
    }
    if required:
        schema["required"] = required
    return schema


def _artifact(status=SchemaStatus.ACTIVE, **kw):
    return CompiledArtifact(
        schema_id="dc",
        major=1,
        resolved_version="1.0.0+r",
        content_hash="h",
        compiled_schema=_compiled(**kw),
        schema_status=status,
    )


# ---------------------------------------------------------------------------
# jsonschema field-level validation
# ---------------------------------------------------------------------------


def test_valid_value_passes():
    out = validate_value(_artifact(), "dc", {"title": "ok", "count": 3})
    assert out.ok
    assert out.errors == []


def test_type_mismatch_produces_field_error():
    out = validate_value(_artifact(), "dc", {"count": "not-a-number"})
    assert not out.ok
    err = out.errors[0]
    assert err["field"] == "count"
    assert err["rule"] == "type"


def test_enum_violation_produces_field_error():
    out = validate_value(_artifact(), "dc", {"kind": "z"})
    assert [e["field"] for e in out.errors] == ["kind"]
    assert out.errors[0]["rule"] == "enum"


def test_missing_required_field_names_the_field():
    out = validate_value(_artifact(required=["title"]), "dc", {"count": 1})
    assert not out.ok
    assert out.errors[0]["field"] == "title"
    assert out.errors[0]["rule"] == "required"


def test_string_maxlength_violation():
    out = validate_value(_artifact(), "dc", {"title": "toolong"})
    assert out.errors[0]["field"] == "title"
    assert out.errors[0]["rule"] == "maxLength"


def test_capabilities_block_does_not_break_validation():
    # The x-medialake-capabilities block must be ignored by the validator.
    out = validate_value(_artifact(), "dc", {"title": "ok"})
    assert out.ok


# ---------------------------------------------------------------------------
# Schema-status semantics (SCHEMA-017)
# ---------------------------------------------------------------------------


def test_archived_schema_rejects_every_write():
    out = validate_value(_artifact(status=SchemaStatus.ARCHIVED), "dc", {"title": "ok"})
    assert not out.ok
    assert out.errors[0]["rule"] == "schema_status"
    assert "archived" in out.errors[0]["message"].lower()


def test_deprecated_schema_accepts_the_write_with_a_warning():
    out = validate_value(_artifact(status=SchemaStatus.DEPRECATED), "dc", {"title": "ok"})
    assert out.ok  # existing assignment keeps working
    assert out.warnings
    assert out.warnings[0]["rule"] == "schema_status"


def test_deprecated_existing_still_validates_payload():
    # A deprecated (existing) assignment still runs field validation.
    out = validate_value(_artifact(status=SchemaStatus.DEPRECATED), "dc", {"count": "bad"})
    assert not out.ok
    assert out.errors[0]["field"] == "count"


# ---------------------------------------------------------------------------
# Capability accessor
# ---------------------------------------------------------------------------


def test_capabilities_accessor():
    art = _artifact()
    caps = capabilities_of(art.compiled_schema)
    assert caps["title"]["editable"] is True
    assert caps["count"]["editable"] is False


def test_field_capability_accessor():
    art = _artifact()
    assert field_capability(art.compiled_schema, "count")["systemDefined"] is True
    assert field_capability(art.compiled_schema, "missing") == {}


def test_artifact_capabilities_method():
    assert _artifact().capabilities()["title"]["sortable"] is True


# ---------------------------------------------------------------------------
# Patch-level aggregation (compliance semantics)
# ---------------------------------------------------------------------------


def test_patch_compliant_when_all_valid():
    status, errors, _ = validate_patch({"dc": _artifact()}, {"dc": {"title": "ok"}})
    assert status == ComplianceStatus.COMPLIANT
    assert errors == []


def test_patch_non_compliant_on_any_error():
    status, errors, _ = validate_patch({"dc": _artifact()}, {"dc": {"count": "bad"}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert errors


def test_patch_unvalidated_when_no_artifacts():
    # Namespace with no pinned compiled schema → unvalidated, no errors.
    status, errors, _ = validate_patch({}, {"freeform": {"x": 1}})
    assert status == ComplianceStatus.UNVALIDATED
    assert errors == []


def test_patch_mixes_validated_and_unvalidated():
    status, errors, _ = validate_patch(
        {"dc": _artifact()}, {"dc": {"title": "ok"}, "freeform": {"anything": True}}
    )
    assert status == ComplianceStatus.COMPLIANT
    assert errors == []


def test_a_deprecated_only_block_accepts_a_write_with_a_warning():
    arts = {"dc": _artifact(status=SchemaStatus.DEPRECATED)}
    status, errors, warnings = validate_patch(arts, {"dc": {"title": "ok"}})
    assert status == ComplianceStatus.COMPLIANT
    assert errors == []
    assert warnings[0]["rule"] == "schema_status"


def _closed(*, required=None, open_block=False):
    schema = _compiled(required=required)
    if open_block:
        schema["additionalProperties"] = True
    else:
        schema["unevaluatedProperties"] = False
    return CompiledArtifact(
        schema_id="dc",
        major=1,
        resolved_version="1.2.0",
        content_hash="h",
        compiled_schema=schema,
    )


def test_a_closed_block_refuses_each_unknown_key_by_name():
    status, errors, _ = validate_patch({"dc": _closed()}, {"dc": {"title": "ok", "x": 1, "y": 2}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert [(e["field"], e["rule"]) for e in errors] == [
        ("x", "unevaluatedProperties"),
        ("y", "unevaluatedProperties"),
    ]


def test_an_open_block_keeps_an_unknown_key_and_still_types_a_named_one():
    arts = {"dc": _closed(open_block=True)}
    assert validate_patch(arts, {"dc": {"title": "ok", "x": 1}})[0] == ComplianceStatus.COMPLIANT
    status, errors, _ = validate_patch(arts, {"dc": {"count": "bad", "x": 1}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert [e["field"] for e in errors] == ["count"]


def test_a_required_field_the_write_did_not_send_is_not_this_writes_failure():
    arts = {"dc": _closed(required=["title"])}
    value = {"count": 3}
    assert validate_patch(arts, {"dc": value})[0] == ComplianceStatus.NON_COMPLIANT
    status, errors, _ = validate_patch(arts, {"dc": value}, sent_keys={"dc": frozenset({"count"})})
    assert status == ComplianceStatus.COMPLIANT
    assert errors == []


def test_a_stale_value_on_a_key_the_write_did_not_send_is_not_reported():
    arts = {"dc": _closed()}
    stored_and_merged = {"title": "ok", "count": "stale text"}
    status, errors, _ = validate_patch(
        arts, {"dc": stored_and_merged}, sent_keys={"dc": frozenset({"title"})}
    )
    assert status == ComplianceStatus.COMPLIANT
    # ... but a key the write DID send is checked.
    status, errors, _ = validate_patch(
        arts, {"dc": stored_and_merged}, sent_keys={"dc": frozenset({"count"})}
    )
    assert status == ComplianceStatus.NON_COMPLIANT
    assert [e["field"] for e in errors] == ["count"]


def test_capabilities_by_field_name_reads_the_name_off_a_block_artifact():
    caps = capabilities_by_field_name(
        {
            CAPABILITIES_KEY: {
                "blk:fld": {"name": "title", "editable": False},
                "plain": {"editable": True},
            }
        }
    )
    assert caps["title"]["editable"] is False
    assert caps["plain"]["editable"] is True
