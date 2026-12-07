"""Tests for the domain-pure compiled-schema validator."""

from domain.models import ComplianceStatus
from domain.schema_validator import (
    CAPABILITIES_KEY,
    CompiledArtifact,
    SchemaStatus,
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
    out = validate_value(_artifact(), "dc", {"title": "ok", "count": 3}, is_new_assignment=True)
    assert out.ok
    assert out.errors == []


def test_type_mismatch_produces_field_error():
    out = validate_value(_artifact(), "dc", {"count": "not-a-number"}, is_new_assignment=True)
    assert not out.ok
    err = out.errors[0]
    assert err["field"] == "count"
    assert err["rule"] == "type"


def test_enum_violation_produces_field_error():
    out = validate_value(_artifact(), "dc", {"kind": "z"}, is_new_assignment=True)
    assert [e["field"] for e in out.errors] == ["kind"]
    assert out.errors[0]["rule"] == "enum"


def test_missing_required_field_names_the_field():
    out = validate_value(_artifact(required=["title"]), "dc", {"count": 1}, is_new_assignment=True)
    assert not out.ok
    assert out.errors[0]["field"] == "title"
    assert out.errors[0]["rule"] == "required"


def test_string_maxlength_violation():
    out = validate_value(_artifact(), "dc", {"title": "toolong"}, is_new_assignment=True)
    assert out.errors[0]["field"] == "title"
    assert out.errors[0]["rule"] == "maxLength"


def test_capabilities_block_does_not_break_validation():
    # The x-medialake-capabilities block must be ignored by the validator.
    out = validate_value(_artifact(), "dc", {"title": "ok"}, is_new_assignment=True)
    assert out.ok


# ---------------------------------------------------------------------------
# Schema-status semantics (SCHEMA-017)
# ---------------------------------------------------------------------------


def test_archived_schema_rejects_every_write():
    out = validate_value(
        _artifact(status=SchemaStatus.ARCHIVED), "dc", {"title": "ok"}, is_new_assignment=False
    )
    assert not out.ok
    assert out.errors[0]["rule"] == "schema_status"
    assert "archived" in out.errors[0]["message"].lower()


def test_deprecated_schema_rejects_new_assignment():
    out = validate_value(
        _artifact(status=SchemaStatus.DEPRECATED), "dc", {"title": "ok"}, is_new_assignment=True
    )
    assert not out.ok
    assert out.errors[0]["rule"] == "schema_status"


def test_deprecated_schema_allows_existing_with_warning():
    out = validate_value(
        _artifact(status=SchemaStatus.DEPRECATED), "dc", {"title": "ok"}, is_new_assignment=False
    )
    assert out.ok  # existing assignment keeps working
    assert out.warnings
    assert out.warnings[0]["rule"] == "schema_status"


def test_deprecated_existing_still_validates_payload():
    # A deprecated (existing) assignment still runs field validation.
    out = validate_value(
        _artifact(status=SchemaStatus.DEPRECATED), "dc", {"count": "bad"}, is_new_assignment=False
    )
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


def test_patch_new_vs_existing_deprecated():
    arts = {"dc": _artifact(status=SchemaStatus.DEPRECATED)}
    # New assignment (dc not in existing) → rejected.
    status, errors, _ = validate_patch(arts, {"dc": {"title": "ok"}}, existing_namespaces=set())
    assert status == ComplianceStatus.NON_COMPLIANT
    # Existing assignment → compliant with warning.
    status, errors, warnings = validate_patch(
        arts, {"dc": {"title": "ok"}}, existing_namespaces={"dc"}
    )
    assert status == ComplianceStatus.COMPLIANT
    assert warnings
