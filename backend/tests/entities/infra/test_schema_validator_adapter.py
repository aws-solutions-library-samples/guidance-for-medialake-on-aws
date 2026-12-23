"""B3.5 — entity compiled-schema validator adapter.

Entity-scope mirror of the Asset adapter test. Focus: the artifact read (HTTP,
since the local SCHEMA_PTR rung was deleted with the pointer projection — spec
the schema client), field-level 422 errors, schema-status semantics,
and the capability accessor.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from domain.metadata_models import ComplianceStatus  # noqa: E402
from domain.schema_validator import CAPABILITIES_KEY  # noqa: E402
from infra.schema_validator_adapter import CompiledSchemaValidator  # noqa: E402

_TENANT = "t-1"
_SCHEMA = "person-core"


def _compiled():
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {"birthplace": {"type": "string", "maxLength": 5}},
        CAPABILITIES_KEY: {"birthplace": {"editable": True, "systemDefined": False}},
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
        }
    }
    return resp


@pytest.fixture
def ctx():
    with patch("infra.schema_validator_adapter.get_request_context") as mock_ctx:
        mock_ctx.return_value = MagicMock(tenant_id=_TENANT)
        yield mock_ctx


#: The namespace config's binding: the block and its newest live major.
_BINDINGS = {_SCHEMA: [{"schemaId": _SCHEMA, "major": 1}]}


def test_a_pinned_namespace_reads_the_artifact_over_http(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    v = CompiledSchemaValidator(http_client=http)

    status, _, _ = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})
    assert status == ComplianceStatus.COMPLIANT
    http.get.assert_called_once()


def test_invalid_payload_is_non_compliant_with_field_errors(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    v = CompiledSchemaValidator(http_client=http)

    status, errors, _ = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "waytoolong"}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert errors[0]["field"] == "birthplace"
    assert errors[0]["rule"] == "maxLength"


def test_unpinned_namespace_is_unvalidated_no_http(ctx):
    http = MagicMock()
    v = CompiledSchemaValidator(http_client=http)

    status, errors, _ = v.validate({}, {"freeform": {"x": 1}})
    assert status == ComplianceStatus.UNVALIDATED
    assert errors == []
    http.get.assert_not_called()


def test_archived_schema_rejected(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response(status="archived")
    v = CompiledSchemaValidator(http_client=http)

    status, errors, _ = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert errors[0]["rule"] == "schema_status"


def test_deprecated_existing_assignment_allowed(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response(status="deprecated")
    v = CompiledSchemaValidator(http_client=http)

    status, errors, _ = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})
    assert status == ComplianceStatus.COMPLIANT
    assert errors == []


def test_the_checked_artifact_exposes_the_capability_facts(ctx):
    http = MagicMock()
    http.get.return_value = _resolve_response()
    v = CompiledSchemaValidator(http_client=http)

    _, _, artifacts = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})
    assert artifacts[_SCHEMA].capabilities()["birthplace"]["editable"] is True
    assert artifacts[_SCHEMA].resolved_version


def test_a_closed_block_refuses_an_unknown_key_by_name(ctx):
    http = MagicMock()
    resp = _resolve_response()
    resp.json.return_value["data"]["compiledSchema"]["unevaluatedProperties"] = False
    http.get.return_value = resp
    v = CompiledSchemaValidator(http_client=http)

    status, errors, _ = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo", "extra": 1}})
    assert status == ComplianceStatus.NON_COMPLIANT
    assert [(e["field"], e["rule"]) for e in errors] == [("extra", "unevaluatedProperties")]


def test_no_client_and_no_url_refuses_a_pinned_write(ctx, monkeypatch):
    """A pinned namespace whose contract cannot be read is refused, not written
    unvalidated."""
    from shared_utilities.schema_client import SchemaUnavailableError

    monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
    _reset_service_url_cache()
    v = CompiledSchemaValidator()  # no http client
    with pytest.raises(SchemaUnavailableError) as raised:
        v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})
    assert raised.value.status_code == 503


def test_a_pinned_major_the_schema_service_does_not_know_refuses_the_write(ctx):
    from shared_utilities.http_exceptions import HttpNotFoundError
    from shared_utilities.schema_client import SchemaUnavailableError

    http = MagicMock()
    http.get.side_effect = HttpNotFoundError(message="no such major")
    with pytest.raises(SchemaUnavailableError):
        CompiledSchemaValidator(http_client=http).validate(
            _BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}}
        )


def test_an_unpinned_namespace_still_needs_no_schema_call(ctx):
    http = MagicMock()
    status, _errors, _ = CompiledSchemaValidator(http_client=http).validate(
        {}, {"freeform": {"x": 1}}
    )
    assert status == ComplianceStatus.UNVALIDATED
    http.get.assert_not_called()


# ---------------------------------------------------------------------------
# The cold-path transport
# ---------------------------------------------------------------------------


def _reset_service_url_cache() -> None:
    """Clear `service_urls`' memoized base URL so an env change takes effect."""
    from shared_utilities import service_urls

    service_urls.reset_cache()


def _spy_transport(monkeypatch, *, fail_with: Exception | None = None) -> list[dict]:
    """Replace the shared client's signer and HttpClient; record what would be sent."""
    import shared_utilities.schema_client as schema_client

    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")
    _reset_service_url_cache()
    calls: list[dict] = []

    def _default_signer(source_service):
        def sign(url, tenant_id):
            calls.append({"url": url, "source": source_service, "tenant": tenant_id})
            return {"Authorization": "signed"}

        return sign

    class _FakeHttpClient:
        def __init__(self, config):
            pass

        def get(self, path, *, headers=None, timeout=None):
            calls[-1]["path"] = path
            calls[-1]["headers"] = headers or {}
            if fail_with is not None:
                raise fail_with
            return _resolve_response()

    monkeypatch.setattr(schema_client, "_default_signer", _default_signer)
    monkeypatch.setattr(schema_client, "HttpClient", _FakeHttpClient)
    return calls


class TestTheColdPathResolveIsSigned:
    """``/v1/schemas/...`` internal routes are IAM-authorized.

    The read goes through ``shared_utilities.schema_client``, which SigV4-signs every
    request with ``X-Source-Service`` and ``X-Tenant-ID`` inside the signature. An unsigned
    read is refused by the authorizer, which is how this rung once looked configured and
    never succeeded.
    """

    def test_it_signs_the_request_and_names_the_calling_service(self, ctx, monkeypatch):
        calls = _spy_transport(monkeypatch)

        status, errors, _ = CompiledSchemaValidator().validate(
            _BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}}
        )

        assert status == ComplianceStatus.COMPLIANT
        assert errors == []
        assert len(calls) == 1
        assert calls[0]["url"].startswith("https://api.example.com/v1/schemas/blocks/")
        assert "/versions/1/artifact" in calls[0]["url"]
        assert calls[0]["source"] == "entity-service"
        # The tenant is explicit — the signed identity is the service.
        assert calls[0]["tenant"] == "t-1"
        assert calls[0]["headers"] == {"Authorization": "signed"}

    def test_a_rejected_call_refuses_the_write(self, ctx, monkeypatch):
        """A 403 from the authorizer is a 503 refusal, never a silent unvalidated write."""
        from shared_utilities.http_exceptions import HttpUnauthorizedError
        from shared_utilities.schema_client import SchemaUnavailableError

        _spy_transport(monkeypatch, fail_with=HttpUnauthorizedError(message="403"))
        with pytest.raises(SchemaUnavailableError):
            CompiledSchemaValidator().validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})

    def test_an_injected_client_is_still_honoured(self, ctx):
        """The test seam every other row in this file relies on."""
        http = MagicMock()
        http.get.return_value = _resolve_response()
        v = CompiledSchemaValidator(http_client=http)
        status, _errors, _ = v.validate(_BINDINGS, {_SCHEMA: {"birthplace": "Oslo"}})
        assert status == ComplianceStatus.COMPLIANT
        assert http.get.call_count == 1


class TestTheResolverAddressesBlocksNotSubCollections:
    """A block id is globally unique and carries its own plane, so entity and relationship
    blocks resolve through one identical call and there is no V1 sub-collection
    (``entity-types``/``relationship-types``) to get wrong."""

    def test_an_entity_artifact_resolves_as_a_block_major(self, ctx, monkeypatch):
        calls = _spy_transport(monkeypatch)
        v = CompiledSchemaValidator()
        assert v.resolve_entity_artifact("t-1", "blk-person") is not None
        assert "/v1/schemas/blocks/blk-person/versions/1/artifact" in calls[0]["url"]
        assert "entity-types" not in calls[0]["url"]

    def test_a_relationship_artifact_resolves_the_same_way(self, ctx, monkeypatch):
        calls = _spy_transport(monkeypatch)
        v = CompiledSchemaValidator()
        assert v.resolve_relationship_artifact("t-1", "blk-shot-at") is not None
        assert "/v1/schemas/blocks/blk-shot-at/versions/1/artifact" in calls[0]["url"]
        assert "relationship-types" not in calls[0]["url"]

    def test_the_named_accessors_answer_unknown_on_a_failure(self, ctx, monkeypatch):
        from shared_utilities.http_exceptions import HttpServerError

        _spy_transport(monkeypatch, fail_with=HttpServerError(message="5xx"))
        assert CompiledSchemaValidator().resolve_entity_artifact("t-1", "blk-person") is None
