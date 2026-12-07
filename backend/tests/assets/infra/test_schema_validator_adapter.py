"""Tests for the compiled-schema validator adapter.

Focus: the artifact read (HTTP, since the local SCHEMA_PTR rung was deleted with
the pointer projection), field-level 422 errors,
schema-status semantics and the capability accessors.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from domain.models import ComplianceStatus  # noqa: E402
from domain.schema_validator import CAPABILITIES_KEY  # noqa: E402
from infra.schema_validator_adapter import CompiledSchemaValidator  # noqa: E402

_TENANT = "t-1"
_SCHEMA = "dc"


def _compiled():
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {"title": {"type": "string", "maxLength": 5}},
        CAPABILITIES_KEY: {"title": {"editable": True, "systemDefined": False}},
    }


def _resolve_response(status="active"):
    resp = MagicMock()
    resp.json.return_value = {
        "data": {
            "compiledSchema": _compiled(),
            "contentHash": "hash-1",
            "schemaId": _SCHEMA,
            "major": 1,
            "schemaStatus": status,
            "resolvedVersion": "1.0.0",
            "fields": [
                {
                    "name": "title",
                    "displayName": "Editorial title",
                    "type": "text",
                    "required": True,
                    "constraints": {"maxLength": 5},
                }
            ],
        }
    }
    return resp


@pytest.fixture
def ctx():
    with patch("infra.schema_validator_adapter.get_request_context") as mock_ctx:
        mock_ctx.return_value = MagicMock(tenant_id=_TENANT)
        yield mock_ctx


_APPLIED = [{"schema_id": _SCHEMA, "major": 1}]


# ---------------------------------------------------------------------------
# A pinned namespace reads its block major's artifact
# ---------------------------------------------------------------------------


def test_a_pinned_namespace_reads_the_artifact_over_http(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    v = CompiledSchemaValidator(http_client=http)

    status, _ = v.validate(_APPLIED, {_SCHEMA: {"title": "ok"}})
    assert status == ComplianceStatus.COMPLIANT
    http.get.assert_called_once()


# ---------------------------------------------------------------------------
# 422 field-level errors
# ---------------------------------------------------------------------------


def test_invalid_payload_is_non_compliant_with_field_errors(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    v = CompiledSchemaValidator(http_client=http)

    status, errors = v.validate(_APPLIED, {_SCHEMA: {"title": "waytoolong"}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert errors[0]["field"] == "title"
    assert errors[0]["rule"] == "maxLength"


# ---------------------------------------------------------------------------
# Unpinned namespace → unvalidated, no Schema call
# ---------------------------------------------------------------------------


def test_unpinned_namespace_is_unvalidated_no_http(ctx):
    http = MagicMock()
    v = CompiledSchemaValidator(http_client=http)

    status, errors = v.validate([], {"freeform": {"x": 1}})
    assert status == ComplianceStatus.UNVALIDATED
    assert errors == []
    http.get.assert_not_called()


# ---------------------------------------------------------------------------
# Schema-status semantics via the adapter
# ---------------------------------------------------------------------------


def test_archived_schema_rejected(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response(status="archived")
    v = CompiledSchemaValidator(http_client=http)

    status, errors = v.validate(_APPLIED, {_SCHEMA: {"title": "ok"}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert errors[0]["rule"] == "schema_status"


def test_deprecated_existing_assignment_allowed(ctx):
    # The schema is already pinned on the asset (in applied_schemas) → existing
    # assignment → deprecated warns, does not reject.
    http = MagicMock()
    http.get.return_value = _resolve_response(status="deprecated")
    v = CompiledSchemaValidator(http_client=http)

    status, errors = v.validate(_APPLIED, {_SCHEMA: {"title": "ok"}})
    assert status == ComplianceStatus.COMPLIANT
    assert errors == []


# ---------------------------------------------------------------------------
# Capability accessor
# ---------------------------------------------------------------------------


def test_capabilities_for_exposes_editable(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    v = CompiledSchemaValidator(http_client=http)

    caps = v.capabilities_for(_APPLIED, _SCHEMA)
    assert caps["title"]["editable"] is True


def test_capabilities_for_unpinned_returns_empty(ctx):
    v = CompiledSchemaValidator(http_client=MagicMock())
    assert v.capabilities_for([], "freeform") == {}


def test_editable_descriptors_use_declared_authoring_metadata(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    validator = CompiledSchemaValidator(http_client=http)
    artifact = validator.artifact_for_bindings([{"schemaId": _SCHEMA, "major": 1}])

    assert validator.editable_field_descriptors_of(artifact) == [
        {
            "name": "title",
            "displayName": "Editorial title",
            "type": "text",
            "required": True,
            "multiline": True,
            "constraints": {"maxLength": 5},
            "supported": True,
            "readOnly": False,
        }
    ]


def test_unsupported_editable_field_stays_visible_but_read_only():
    artifact = _block_artifact(
        {"location": {"name": "location", "editable": True, "fieldType": "geo"}}
    )
    [descriptor] = CompiledSchemaValidator().editable_field_descriptors_of(artifact)
    assert descriptor["name"] == "location"
    assert descriptor["supported"] is False
    assert descriptor["readOnly"] is True


def test_nullable_string_descriptor_uses_the_single_non_null_type():
    artifact = _block_artifact(
        {"label": {"name": "label", "editable": True}},
        properties={"label": {"type": ["null", "string"]}},
    )

    [descriptor] = CompiledSchemaValidator().editable_field_descriptors_of(artifact)

    assert descriptor["type"] == "string"
    assert descriptor["supported"] is True
    assert descriptor["readOnly"] is False


def test_multi_type_descriptor_is_unsupported_unless_enum_overrides_it():
    capabilities = {"value": {"name": "value", "editable": True}}
    validator = CompiledSchemaValidator()
    union_artifact = _block_artifact(
        capabilities,
        properties={"value": {"type": ["string", "number", "null"]}},
    )
    enum_artifact = _block_artifact(
        capabilities,
        properties={
            "value": {
                "type": ["string", "number", "null"],
                "enum": ["one", 2],
            }
        },
    )

    [union_descriptor] = validator.editable_field_descriptors_of(union_artifact)
    [enum_descriptor] = validator.editable_field_descriptors_of(enum_artifact)

    assert union_descriptor["type"] == "unknown"
    assert union_descriptor["supported"] is False
    assert union_descriptor["readOnly"] is True
    assert enum_descriptor["type"] == "enum"
    assert enum_descriptor["enum"] == ["one", 2]
    assert enum_descriptor["supported"] is True
    assert enum_descriptor["readOnly"] is False


# ---------------------------------------------------------------------------
# No SCHEMA_SERVICE_URL and no client → unresolvable → unvalidated (no crash)
# ---------------------------------------------------------------------------


def test_no_client_and_no_url_is_unvalidated(ctx, monkeypatch):
    monkeypatch.delenv("SCHEMA_SERVICE_URL", raising=False)
    v = CompiledSchemaValidator()  # no http client
    status, errors = v.validate(_APPLIED, {_SCHEMA: {"title": "ok"}})
    # Artifact unresolvable → namespace contributes nothing → unvalidated.
    assert status == ComplianceStatus.UNVALIDATED
    assert errors == []


# ---------------------------------------------------------------------------
# reference_fields_of (reference fields off the capability facts)
# ---------------------------------------------------------------------------


def test_reference_fields_read_off_the_capability_facts():
    from domain.schema_validator import CompiledArtifact

    artifact = CompiledArtifact(
        schema_id="sch-1",
        major=1,
        resolved_version="1.0.0",
        content_hash="h",
        compiled_schema={
            "type": "object",
            "x-medialake-capabilities": {
                "parentId": {"editable": True, "fieldType": "reference"},
                "label": {"editable": True, "fieldType": "string"},
                "storyRef": {"fieldType": "reference"},
            },
        },
        schema_status="active",
    )
    assert sorted(CompiledSchemaValidator.reference_fields_of(artifact)) == [
        "parentId",
        "storyRef",
    ]


def test_reference_fields_absent_facts_report_none():
    """Artifacts compiled before the fieldType fact existed skip the checks."""
    from domain.schema_validator import CompiledArtifact

    artifact = CompiledArtifact(
        schema_id="sch-1",
        major=1,
        resolved_version="1.0.0",
        content_hash="h",
        compiled_schema={"type": "object", "x-medialake-capabilities": {"label": {}}},
        schema_status="active",
    )
    assert CompiledSchemaValidator.reference_fields_of(artifact) == []


# ---------------------------------------------------------------------------
# The cold-start resolve fallback is SigV4-signed (service identity)
# ---------------------------------------------------------------------------


def test_http_fallback_is_sigv4_signed_with_the_service_identity(monkeypatch):
    """The plain shared HttpClient sends no credential and the gateway 401s
    it — observed live on a dev environment, where every cold-container resolve failed
    and governed writes degraded to unvalidated (asset-whole) or
    schema_unresolvable 422 (segment plane, strict). The read goes through the shared
    ``schema_client``, which signs every request with the service identity."""
    from infra import schema_validator_adapter as adapter_module

    import shared_utilities.schema_client as schema_client
    from shared_utilities import service_urls

    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://gw.test/v1")
    # The base URL is cached per container after first resolution, so a test that
    # sets the variable afterwards must clear it.
    service_urls.reset_cache()
    calls: dict = {}

    def fake_default_signer(source_service):
        calls["source"] = source_service

        def sign(url, tenant_id):
            calls["url"] = url
            calls["tenant"] = tenant_id
            return {"Authorization": "signed", "X-Source-Service": source_service}

        return sign

    class _Resp:
        @staticmethod
        def json():
            return {"data": {"compiledSchema": {"type": "object"}, "contentHash": "h"}}

    class _FakeHttpClient:
        def __init__(self, config):
            calls["base_url"] = config.base_url

        def get(self, path, *, headers=None, timeout=None):
            calls["path"] = path
            calls["headers"] = headers or {}
            return _Resp()

    monkeypatch.setattr(schema_client, "_default_signer", fake_default_signer)
    monkeypatch.setattr(schema_client, "HttpClient", _FakeHttpClient)

    class _Ctx:
        tenant_id = "t-42"

    monkeypatch.setattr(adapter_module, "get_request_context", lambda: _Ctx())

    validator = CompiledSchemaValidator()
    artifact = validator._resolve_artifact("t-42", "blk-system-segment-transcript", 1)

    assert artifact is not None
    assert (
        calls["url"]
        == "https://gw.test/v1/schemas/blocks/blk-system-segment-transcript/versions/1/artifact"
    )
    # The authorizer's IAM strategy resolves this identity to schemas:read.
    assert calls["source"] == "asset-service"
    assert calls["tenant"] == "t-42"
    assert calls["headers"]["Authorization"] == "signed"
    service_urls.reset_cache()


def test_editable_fields_read_off_the_capability_facts():
    """The marker-bar affordance's schema half.

    Same no-second-call channel as ``reference_fields_of``: the compiled
    capability block, not a second Schema call.
    """
    from domain.schema_validator import CompiledArtifact

    artifact = CompiledArtifact(
        schema_id="sch-1",
        major=1,
        resolved_version="1.0.0",
        content_hash="h",
        compiled_schema={
            "type": "object",
            "x-medialake-capabilities": {
                "notes": {"editable": True, "systemDefined": False},
                "label": {"editable": True, "systemDefined": False},
                "confidence": {"editable": False, "systemDefined": True},
                "timerange": {"editable": False, "systemDefined": True},
            },
        },
        schema_status="active",
    )
    # Sorted: the marker-bar projection must be byte-identical across requests.
    assert CompiledSchemaValidator.editable_fields_of(artifact) == ["label", "notes"]


def test_editable_fields_does_not_second_guess_system_defined():
    """``systemDefined`` is the compiler's INPUT, ``editable`` is its output.

    Re-checking both here would encode the same rule in two places and let them
    drift. A field the compiler emitted as editable is editable, whatever else it
    says about itself.
    """
    from domain.schema_validator import CompiledArtifact

    artifact = CompiledArtifact(
        schema_id="sch-1",
        major=1,
        resolved_version="1.0.0",
        content_hash="h",
        compiled_schema={
            "type": "object",
            "x-medialake-capabilities": {
                # Contradictory on purpose — the schema is authoritative.
                "odd": {"editable": True, "systemDefined": True},
            },
        },
        schema_status="active",
    )
    assert CompiledSchemaValidator.editable_fields_of(artifact) == ["odd"]


def test_editable_fields_absent_facts_withhold_the_affordance():
    """An artifact compiled before the fact existed reports nothing editable.

    Withholding is the safe direction: the alternative offers an edit the write
    path would then reject.
    """
    from domain.schema_validator import CompiledArtifact

    for compiled in (
        {"type": "object"},
        {"type": "object", "x-medialake-capabilities": {}},
        {"type": "object", "x-medialake-capabilities": {"label": "not-a-dict"}},
        {"type": "object", "x-medialake-capabilities": {"label": {"editable": "true"}}},
    ):
        artifact = CompiledArtifact(
            schema_id="sch-1",
            major=1,
            resolved_version="1.0.0",
            content_hash="h",
            compiled_schema=compiled,
            schema_status="active",
        )
        assert CompiledSchemaValidator.editable_fields_of(artifact) == [], compiled


def _block_artifact(entries: dict, *, properties: dict | None = None) -> "object":
    from domain.schema_validator import CompiledArtifact

    compiled_schema = {"type": "object", "x-medialake-capabilities": entries}
    if properties is not None:
        compiled_schema["properties"] = properties
    return CompiledArtifact(
        schema_id="blk-1",
        major=1,
        resolved_version="1",
        content_hash="h",
        compiled_schema=compiled_schema,
        schema_status="active",
    )


def test_block_artifacts_report_payload_names_not_capability_keys():
    """Schema-v2 blocks key capabilities ``blockId:fieldId`` and carry ``name``.

    Reporting the key made the marker editor label inputs ``blk-…:fld-…``, read no
    value under it, and save the edit under that key instead of the property.
    """
    artifact = _block_artifact(
        {
            "blk-1:fld-a": {
                "blockId": "blk-1",
                "fieldId": "fld-a",
                "name": "notes",
                "editable": True,
            },
            "blk-1:fld-b": {
                "blockId": "blk-1",
                "fieldId": "fld-b",
                "name": "summary",
                "editable": True,
            },
            "blk-1:fld-c": {
                "blockId": "blk-1",
                "fieldId": "fld-c",
                "name": "confidence",
                "editable": False,
            },
            "blk-1:fld-d": {
                "blockId": "blk-1",
                "fieldId": "fld-d",
                "name": "storyRef",
                "fieldType": "reference",
                "editable": False,
            },
        }
    )
    assert CompiledSchemaValidator.editable_fields_of(artifact) == ["notes", "summary"]
    assert CompiledSchemaValidator.reference_fields_of(artifact) == ["storyRef"]
