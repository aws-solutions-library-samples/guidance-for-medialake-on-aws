"""Tests — the SigV4 seam the Prompt Service's outbound gateways share.

Two failure modes here are silent and identical-looking from the outside (the
gateway reports its dependency as unavailable), so they are pinned:

1. **Missing ``X-Source-Service``.** With a REQUEST authorizer there is no
   ``identity.userArn``, so that header is the only signal for *which* service is
   calling. The authorizer's IAM strategy fails CLOSED without it (401), never
   defaulting to an identity. It must also be present BEFORE signing, or the
   signature won't cover it.
2. **Double stage prefix.** ``*_SERVICE_ENDPOINT`` is wired to the API's stage
   URL, which already ends in ``/v1/``. Callers append ``/v1/...``, so a naive
   ``rstrip('/')`` yields ``/v1/v1/...`` — a 403 on a path matching no resource.

"""

from __future__ import annotations

import pytest

from prompts.infra.sigv4 import service_base_url


class TestServiceBaseUrl:
    """The endpoint normalization both gateways route through."""

    @pytest.mark.parametrize(
        "raw",
        [
            "https://api.example.com/v1/",
            "https://api.example.com/v1",
            "https://api.example.com/",
            "https://api.example.com",
            "  https://api.example.com/v1/  ",
        ],
    )
    def test_normalizes_to_a_stageless_base(self, raw):
        assert service_base_url(raw) == "https://api.example.com"

    def test_empty_endpoint_stays_falsy_for_the_configured_guard(self):
        """The gateways treat "" as 'not configured' and fail closed on it."""
        assert service_base_url("") == ""
        assert service_base_url(None) == ""

    def test_a_v1_path_segment_that_is_not_the_suffix_is_preserved(self):
        """Only a TRAILING stage is stripped, never a mid-path segment."""
        assert service_base_url("https://api.example.com/v1/inner") == (
            "https://api.example.com/v1/inner"
        )

    def test_composed_url_has_exactly_one_stage_prefix(self):
        """The bug this guards: /v1/v1/... 403s and reads as 'dependency down'."""
        base = service_base_url("https://api.example.com/v1/")
        url = f"{base}/v1/pipelines/prompt-references/p-1"
        assert url == "https://api.example.com/v1/pipelines/prompt-references/p-1"
        assert "/v1/v1/" not in url


class TestSignedRequestSourceService:
    """``X-Source-Service`` must be set, and signed."""

    def _capture(self, monkeypatch):
        """Patch signing + transport, returning the headers actually sent."""
        sent: dict[str, dict[str, str]] = {}

        class _Creds:
            access_key = "AKIATEST"
            secret_key = "secret"
            token = None

        class _Session:
            def get_credentials(self):
                return _Creds()

        signed_at_sign_time: dict[str, dict[str, str]] = {}

        def _sign(request, *, credentials=None, region=None):
            # Snapshot what the signature (and the identity proof) would cover.
            signed_at_sign_time["headers"] = dict(request.headers)
            request.headers["X-ML-Identity-Proof"] = "Action=GetCallerIdentity&X-Amz-Signature=t"
            request.headers["Authorization"] = "AWS4-HMAC-SHA256 Credential=..."
            return request

        class _Response:
            status_code = 200
            text = "{}"

        def _request(method, url, headers=None, data=None, timeout=None):
            sent["headers"] = dict(headers or {})
            sent["url"] = url
            return _Response()

        import prompts.infra.sigv4 as sigv4

        monkeypatch.setattr(sigv4.botocore.session, "Session", _Session)
        monkeypatch.setattr(sigv4, "sign_platform_request", _sign)
        monkeypatch.setattr(sigv4.requests, "request", _request)
        return sent, signed_at_sign_time

    def test_source_service_header_is_sent(self, monkeypatch):
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        signed_request("GET", "https://api.example.com/v1/pipelines")
        assert sent["headers"].get("X-Source-Service") == "prompts-api"

    def test_source_service_is_present_before_signing(self, monkeypatch):
        """If added after signing, the signature wouldn't cover it."""
        from prompts.infra.sigv4 import signed_request

        _, at_sign_time = self._capture(monkeypatch)
        signed_request("GET", "https://api.example.com/v1/pipelines")
        assert at_sign_time["headers"].get("X-Source-Service") == "prompts-api"

    def test_caller_supplied_headers_are_preserved(self, monkeypatch):
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        signed_request(
            "GET", "https://api.example.com/v1/pipelines", headers={"X-Tenant-ID": "t-1"}
        )
        assert sent["headers"].get("X-Tenant-ID") == "t-1"
        assert sent["headers"].get("X-Source-Service") == "prompts-api"

    def test_an_explicit_source_service_is_not_overwritten(self, monkeypatch):
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        signed_request(
            "GET",
            "https://api.example.com/v1/pipelines",
            headers={"x-source-service": "other-caller"},
        )
        # Case-insensitive check, so no duplicate/conflicting header is added.
        values = {k.lower(): v for k, v in sent["headers"].items()}
        assert values["x-source-service"] == "other-caller"


class TestSignedRequestTenant:
    """``X-Tenant-ID`` must be sent, and signed.

    The authorizer's IAM strategy (``_resolve_service_tenant``) **requires** this
    header on a service call and raises ``InvalidSignatureError`` — a 401 — when it
    is absent; it deliberately no longer defaults an omitted tenant to the reserved
    ``system`` partition. A fail-closed gateway then reports that 401 as its
    dependency refusing to resolve, so the symptom points at the Schema Service
    rather than at a header this side never sent.

    Symptom: a schema-pinned prompt imports as ``created_inactive`` with
    ``PROMPTS-018 · Schema 'sch-…' major 1 did not resolve (HTTP 401)``. The
    Pipelines gateway passes the tenant explicitly; the Schema gateway sits
    several frames below the handler and has no tenant to pass, so the default is
    resolved here from the in-flight request context.
    """

    def _capture(self, monkeypatch):
        return TestSignedRequestSourceService()._capture(monkeypatch)

    @staticmethod
    def _in_request(tenant_id: str):
        from shared_utilities.request_context import RequestContext, set_request_context

        set_request_context(RequestContext(tenant_id=tenant_id))

    @staticmethod
    def _no_request():
        from shared_utilities.request_context import clear_request_context

        clear_request_context()

    def test_tenant_comes_from_the_in_flight_request_context(self, monkeypatch):
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        self._in_request("t-42")
        try:
            signed_request("GET", "https://api.example.com/v1/schemas/asset-schemas/s/resolve")
        finally:
            self._no_request()
        assert sent["headers"].get("X-Tenant-ID") == "t-42"

    def test_tenant_is_present_before_signing(self, monkeypatch):
        """Outside the signed set the authorizer treats it as absent."""
        from prompts.infra.sigv4 import signed_request

        _, at_sign_time = self._capture(monkeypatch)
        self._in_request("t-42")
        try:
            signed_request("GET", "https://api.example.com/v1/schemas")
        finally:
            self._no_request()
        assert at_sign_time["headers"].get("X-Tenant-ID") == "t-42"

    def test_an_explicit_tenant_argument_wins_over_the_context(self, monkeypatch):
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        self._in_request("t-context")
        try:
            signed_request("GET", "https://api.example.com/v1/schemas", tenant_id="t-explicit")
        finally:
            self._no_request()
        assert sent["headers"].get("X-Tenant-ID") == "t-explicit"

    def test_a_caller_supplied_header_is_not_overwritten(self, monkeypatch):
        """The Pipelines gateway already passes its own; don't fight it."""
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        self._in_request("t-context")
        try:
            signed_request(
                "GET", "https://api.example.com/v1/pipelines", headers={"x-tenant-id": "t-header"}
            )
        finally:
            self._no_request()
        values = {k.lower(): v for k, v in sent["headers"].items()}
        assert values["x-tenant-id"] == "t-header"
        # Case-insensitive, so no second conflicting header is added.
        assert sum(1 for k in sent["headers"] if k.lower() == "x-tenant-id") == 1

    def test_no_context_and_no_argument_omits_the_header(self, monkeypatch):
        """Worker code has no request context. Sending an empty tenant would be a
        lie; omitting it lets the authorizer fail closed, which is correct."""
        from prompts.infra.sigv4 import signed_request

        sent, _ = self._capture(monkeypatch)
        self._no_request()
        signed_request("GET", "https://api.example.com/v1/schemas")
        assert not any(k.lower() == "x-tenant-id" for k in sent["headers"])

    def test_a_context_lookup_failure_does_not_break_the_call(self, monkeypatch):
        """This seam is reachable from workers where the context may not resolve at
        all; that is not an error here — the authorizer is what decides, and it
        fails closed. Swallowing keeps a context fault from masquerading as a
        Schema Service outage."""
        import prompts.infra.sigv4 as sigv4
        import shared_utilities

        sent, _ = self._capture(monkeypatch)

        def _boom():
            raise RuntimeError("no context")

        monkeypatch.setattr(shared_utilities, "get_current_context", _boom)
        assert sigv4._current_tenant_id() == ""

        sigv4.signed_request("GET", "https://api.example.com/v1/schemas")
        assert sent["headers"].get("X-Source-Service") == "prompts-api"
        assert not any(k.lower() == "x-tenant-id" for k in sent["headers"])


class TestSchemaGatewaySendsTheTenant:
    """The Schema gateway sends the tenant, end to end through the real seam."""

    def test_resolve_carries_the_tenant_header(self, monkeypatch):
        import json as _json

        import prompts.infra.schema_gateway as sg
        from shared_utilities.request_context import (
            RequestContext,
            clear_request_context,
            set_request_context,
        )

        captured: dict = {}

        class _Response:
            status_code = 200
            text = _json.dumps({"data": {"compiledSchema": {"type": "object"}}})

        def _request(method, url, headers=None, data=None, timeout=None):
            captured["headers"] = dict(headers or {})
            return _Response()

        class _Creds:
            access_key = "AKIATEST"
            secret_key = "secret"
            token = None

        class _Session:
            def get_credentials(self):
                return _Creds()

        def _sign(request, *, credentials=None, region=None):
            request.headers["Authorization"] = "AWS4-HMAC-SHA256 Credential=..."
            return request

        import prompts.infra.sigv4 as sigv4

        monkeypatch.setattr(sigv4.botocore.session, "Session", _Session)
        monkeypatch.setattr(sigv4, "sign_platform_request", _sign)
        monkeypatch.setattr(sigv4.requests, "request", _request)

        set_request_context(RequestContext(tenant_id="default"))
        try:
            sg.SchemaGateway(endpoint="https://api.example.com/v1/").resolve(
                block_id="sch-1", major=1
            )
        finally:
            clear_request_context()

        values = {k.lower(): v for k, v in captured["headers"].items()}
        assert values["x-tenant-id"] == "default"
        assert values["x-source-service"] == "prompts-api"


class TestPipelinesGatewayUrl:
    """The gateway composes the public route off the normalized base."""

    def test_endpoint_with_stage_suffix_yields_a_single_v1(self, monkeypatch):
        from prompts.infra.pipelines_gateway import PipelinesGateway

        gw = PipelinesGateway(endpoint="https://api.example.com/v1/")
        # The base URL now KEEPS its ``/v1`` stage and route paths are bare, so
        # there is no strip-then-re-append round trip to get wrong. Only the
        # trailing slash is trimmed.
        assert gw._endpoint == "https://api.example.com/v1"

    def test_unconfigured_endpoint_fails_closed(self):
        from prompts.infra.pipelines_gateway import PipelinesGateway
        from shared_utilities.exceptions import CircuitBreakerOpenError

        gw = PipelinesGateway(endpoint="")
        with pytest.raises(CircuitBreakerOpenError):
            gw.references_prompt("t-1", "p-1")

    def test_calls_the_public_prompt_references_route(self, monkeypatch):
        """No internal API: the lookup is the public ``pipelines:read`` route, not a
        filter bolted onto ``GET /pipelines`` and not an ``/internal`` path."""
        import prompts.infra.pipelines_gateway as pg

        captured: dict[str, str] = {}

        class _Response:
            status_code = 200
            text = '{"data": {"items": []}}'

        def _signed(method, url, **kwargs):
            captured["url"] = url
            captured["method"] = method
            return _Response()

        monkeypatch.setattr(pg, "signed_request", _signed)
        gw = pg.PipelinesGateway(endpoint="https://api.example.com/v1/")
        assert gw.references_prompt("t-1", "p-1") == []
        assert captured["url"] == "https://api.example.com/v1/pipelines/prompt-references/p-1"
        assert "referencesPrompt" not in captured["url"]
        assert "/internal/" not in captured["url"]
        assert "/v1/v1/" not in captured["url"]


class TestSchemaGatewayResolve:
    """The gateway unwraps the resolve envelope, honors SCHEMA-017 status
    semantics, and serves from a bounded-TTL cache."""

    @staticmethod
    def _response(body: dict) -> object:
        import json as _json

        class _Response:
            status_code = 200
            text = _json.dumps(body)

        return _Response()

    def _gateway(self, monkeypatch, body: dict, counter: dict | None = None):
        import prompts.infra.schema_gateway as sg

        def _signed(method, url, **kwargs):
            if counter is not None:
                counter["calls"] = counter.get("calls", 0) + 1
                counter["url"] = url
            return self._response(body)

        monkeypatch.setattr(sg, "signed_request", _signed)
        return sg.SchemaGateway(endpoint="https://api.example.com/v1/")

    @staticmethod
    def _envelope(schema: dict, status: str = "active") -> dict:
        return {
            "data": {
                "compiledSchema": schema,
                "contentHash": "abc123",
                "schemaId": "sch-1",
                "major": 2,
                "schemaStatus": status,
            },
            "meta": {"timestamp": "2026-07-31T00:00:00Z"},
        }

    def test_unwraps_compiled_schema_from_the_resolve_envelope(self, monkeypatch):
        """The wrapper {compiledSchema, contentHash, …} is NOT a JSON Schema —
        returning it made every schema_service output contract vacuous."""
        schema = {"type": "object", "required": ["topics"], "properties": {"topics": {}}}
        counter: dict = {}
        gw = self._gateway(monkeypatch, self._envelope(schema), counter)

        resolved = gw.resolve(block_id="sch-1", major=2)

        assert resolved == schema
        assert "compiledSchema" not in resolved
        assert counter["url"] == (
            "https://api.example.com/v1/schemas/blocks/sch-1/versions/2/artifact"
        )

    def test_folds_catalog_titles_and_descriptions_into_the_resolved_schema(self, monkeypatch):
        """A schema_ref rendered as prose used to describe fields by name and type only."""
        schema = {
            "type": "object",
            "properties": {"headline": {"type": "string"}, "kept": {"description": "own"}},
        }
        envelope = self._envelope(schema)
        envelope["data"]["fields"] = [
            {"name": "headline", "displayName": "Headline", "description": "A ticker line."},
            {"name": "kept", "displayName": "Kept", "description": "catalog"},
            {"name": "absent", "displayName": "Absent"},
        ]
        resolved = self._gateway(monkeypatch, envelope).resolve(block_id="sch-1", major=2)
        assert resolved["properties"]["headline"] == {
            "type": "string",
            "title": "Headline",
            "description": "A ticker line.",
        }
        # An existing description is never overwritten, and no property is invented.
        assert resolved["properties"]["kept"]["description"] == "own"
        assert "absent" not in resolved["properties"]

    def test_block_fields_pin_the_newest_active_major(self, monkeypatch):
        import json as _json

        import prompts.infra.schema_gateway as sg

        def _signed(method, url, **kwargs):
            class _R:
                status_code = 200

            r = _R()
            if "by-namespace" in url:
                r.text = _json.dumps({"data": {"blockId": "blk-1", "latestMajor": 3}})
            elif "/versions/3/" in url:
                r.status_code = 422  # a draft has no artifact
                r.text = "{}"
            elif "/versions/2/" in url:
                r.text = _json.dumps(
                    {"data": {"schemaStatus": "deprecated", "fields": [{"name": "x"}]}}
                )
            else:
                r.text = _json.dumps(
                    {"data": {"schemaStatus": "active", "fields": [{"name": "y"}]}}
                )
            return r

        monkeypatch.setattr(sg, "signed_request", _signed)
        gateway = sg.SchemaGateway(endpoint="https://api.example.com/v1")
        assert gateway.resolve_block_fields(namespace="editorial.stories") == (
            "blk-1",
            1,
            [{"name": "y"}],
        )

    def test_tolerates_a_bare_schema_response(self, monkeypatch):
        schema = {"type": "object"}
        gw = self._gateway(monkeypatch, {"data": schema})
        assert gw.resolve(block_id="s", major=1) == schema

    def test_archived_schema_is_rejected(self, monkeypatch):
        from domain.errors import OutputContractError

        gw = self._gateway(monkeypatch, self._envelope({"type": "object"}, status="archived"))
        with pytest.raises(OutputContractError, match="archived"):
            gw.resolve(block_id="sch-1", major=2)

    def test_deprecated_schema_rejected_for_new_bindings_only(self, monkeypatch):
        """SCHEMA-017 reject-new: publish (allow_deprecated=False) rejects,
        compile of an existing pin (default) keeps working."""
        from domain.errors import OutputContractError

        schema = {"type": "object"}
        gw = self._gateway(monkeypatch, self._envelope(schema, status="deprecated"))

        assert gw.resolve(block_id="sch-1", major=2) == schema
        with pytest.raises(OutputContractError, match="deprecated"):
            gw.resolve(block_id="sch-1", major=2, allow_deprecated=False)

    def test_cache_serves_within_ttl_and_refetches_after(self, monkeypatch):
        """The TTL bounds staleness of the major's STATUS.

        A V2 major is immutable once published, so the compiled document under a key cannot
        change the way a V1 MINOR publish changed it. Its status can — a deprecate or archive
        must start being enforced without waiting for the container to recycle.
        """
        import prompts.infra.schema_gateway as sg

        schema = {"type": "object"}
        counter: dict = {}
        gw = self._gateway(monkeypatch, self._envelope(schema), counter)

        now = {"t": 1000.0}
        monkeypatch.setattr(sg.time, "monotonic", lambda: now["t"])

        gw.resolve(block_id="sch-1", major=2)
        gw.resolve(block_id="sch-1", major=2)
        assert counter["calls"] == 1  # served from cache

        now["t"] += sg._CACHE_TTL_SECONDS + 1
        gw.resolve(block_id="sch-1", major=2)
        assert counter["calls"] == 2  # TTL expired → refetched

    def test_status_is_enforced_even_on_cache_hits(self, monkeypatch):
        """A publish must not slip a deprecated pin through a warm cache."""
        from domain.errors import OutputContractError

        gw = self._gateway(monkeypatch, self._envelope({"type": "object"}, status="deprecated"))
        gw.resolve(block_id="sch-1", major=2)  # warm (allowed)
        with pytest.raises(OutputContractError, match="deprecated"):
            gw.resolve(block_id="sch-1", major=2, allow_deprecated=False)
