"""Route-level tests for GET /v1/schemas/capabilities.

Covers:
- The built document is served with ``ETag`` = its content hash.
- ``If-None-Match`` match → 304 with no body.
- Permissions map registers ``schemas:read`` on the new route.
- Tenant-scoped ETag — a different tenant with an identical (all-empty)
  registry still gets a different ETag.

These tests stub the per-request build so they run without any AWS clients.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

from api.app import app


def _build_event(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    query_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    return {
        "httpMethod": method.upper(),
        "path": path,
        "resource": path,
        "headers": hdrs,
        "queryStringParameters": query_params,
        "pathParameters": None,
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method.upper(),
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _resolve(event: dict) -> tuple[int, dict, dict]:
    result = app.resolve(event, MagicMock())
    status_code = result.get("statusCode", 200)
    body_str = result.get("body", "")
    body = json.loads(body_str) if body_str else {}
    headers = result.get("headers", {}) or {}
    # Multi-value headers are surfaced separately by Powertools; merge in.
    mv = result.get("multiValueHeaders") or {}
    for k, values in mv.items():
        if k not in headers and values:
            headers[k] = values[0]
    return status_code, body, headers


class _BuiltDocument(MagicMock):
    """Stands in for ``build_document``: ``serve(record)`` sets what the build returns.

    The route builds the document on every read, so these tests pin what it does with a
    built document (ETag, 304, the effective intersection); what the build produces is
    pinned by ``test_capabilities_on_read.py``.
    """

    def serve(self, record: dict) -> None:
        self.return_value = (record["document"], record["content_hash"])


def _ctx(tenant_id: str = "tenant-001", *, grants_json: str = ""):
    from shared_utilities.metadata_grants import MetadataGrant

    ctx = MagicMock()
    ctx.tenant_id = tenant_id
    ctx.user_id = "user-001"
    ctx.correlation_id = "corr-1"
    # Effective-variant inputs (B3.2). ``metadata_grants_json`` is the verbatim
    # authorizer-context string (ETag input); ``metadata_grants`` is its parsed
    # list[MetadataGrant]. Kept coherent so tests exercise the real intersection.
    ctx.metadata_grants_json = grants_json
    parsed = []
    if grants_json:
        import json as _json

        for entry in _json.loads(grants_json):
            parsed.append(MetadataGrant.model_validate(entry))
    ctx.metadata_grants = parsed
    return ctx


class TestTheBuiltDocumentIsServed:
    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_built_document_served_with_etag(self, mock_ctx, built):
        """The built document is served with its content-hash ETag."""
        mock_ctx.return_value = _ctx("tenant-001")
        built.serve(
            {
                "content_hash": "abc123",
                "document": {
                    "resolvableTypes": {},
                    "grammar": {"sigil": "#"},
                },
                "updated_at": "2026-07-24T00:00:00Z",
            }
        )

        event = _build_event("GET", "/schemas/capabilities")
        status, body, headers = _resolve(event)
        assert status == 200
        assert body["data"]["grammar"]["sigil"] == "#"
        assert body["meta"]["contentHash"] == "abc123"
        assert headers.get("ETag") == '"abc123"'
        assert headers.get("Cache-Control") == "private, max-age=60"
        assert headers.get("Vary") == "Authorization"

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_if_none_match_matches_returns_304(self, mock_ctx, built):
        """Matching ``If-None-Match`` short-circuits to 304 with no body."""
        mock_ctx.return_value = _ctx("tenant-001")
        built.serve(
            {
                "content_hash": "abc123",
                "document": {"resolvableTypes": {}, "grammar": {}},
            }
        )
        event = _build_event(
            "GET",
            "/schemas/capabilities",
            headers={"If-None-Match": '"abc123"'},
        )
        status, body, headers = _resolve(event)
        assert status == 304
        assert body == {}  # no body
        assert headers.get("ETag") == '"abc123"'
        assert headers.get("Vary") == "Authorization"

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_if_none_match_weak_form_matches(self, mock_ctx, built):
        """``W/"..."`` weak-ETag form also matches."""
        mock_ctx.return_value = _ctx("tenant-001")
        built.serve(
            {
                "content_hash": "abc123",
                "document": {"resolvableTypes": {}, "grammar": {}},
            }
        )
        event = _build_event(
            "GET",
            "/schemas/capabilities",
            headers={"If-None-Match": 'W/"abc123"'},
        )
        status, _, _ = _resolve(event)
        assert status == 304

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_if_none_match_mismatch_returns_200(self, mock_ctx, built):
        """A non-matching header returns the full body + fresh ETag."""
        mock_ctx.return_value = _ctx("tenant-001")
        built.serve(
            {
                "content_hash": "abc123",
                "document": {"resolvableTypes": {}, "grammar": {}},
            }
        )
        event = _build_event(
            "GET",
            "/schemas/capabilities",
            headers={"If-None-Match": '"stale"'},
        )
        status, body, headers = _resolve(event)
        assert status == 200
        assert body["meta"]["contentHash"] == "abc123"
        assert headers.get("ETag") == '"abc123"'


class TestPermissions:
    def test_route_registers_schemas_read(self):
        """The capabilities route requires ``schemas:read``."""
        from api.permissions import get_permission_for_route

        assert get_permission_for_route("GET", "/v1/schemas/capabilities") == "schemas:read"


class TestTenantScopedEtag:
    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_two_tenants_receive_different_etags(self, mock_ctx, built):
        """Even byte-identical documents must yield different
        ETags across tenants — tenant identity is baked into the hash input.

        We prove this by building the document for each tenant
        against the same in-memory registry, and asserting the two served
        ETags differ.
        """
        from domain.capabilities import (
            build_capabilities_document,
            compute_document_hash,
        )

        # Empty registry → each tenant's doc is the built-in {asset,
        # collection} pair. The DOCUMENT is identical byte-for-byte across
        # tenants; only the hash-input tenant id differs.
        class _EmptyPort:
            def list_active_entity_types(self, tenant_id):
                return []

            def resolve_fields(self, schema_id, major, tenant_id):
                return []

        doc = build_capabilities_document("tenant-x", _EmptyPort())

        hash_a = compute_document_hash(doc, "tenant-a")
        hash_b = compute_document_hash(doc, "tenant-b")
        assert hash_a != hash_b

        # And the route surfaces these distinct hashes as ETags.
        for tenant, expected_hash in (("tenant-a", hash_a), ("tenant-b", hash_b)):
            mock_ctx.return_value = _ctx(tenant)
            built.serve(
                {
                    "content_hash": expected_hash,
                    "document": doc,
                }
            )
            event = _build_event("GET", "/schemas/capabilities")
            status, _, headers = _resolve(event)
            assert status == 200
            assert headers.get("ETag") == f'"{expected_hash}"'


def _document_with_editables() -> dict:
    """A document with editable keys on an entity type + the asset family.

    Every ``editable: true`` key here should be gated by the caller's grants in
    the effective variant; ``editable: false`` keys must never be lifted.
    """
    return {
        "resolvableTypes": {
            "person": {
                "kind": "entityType",
                "displayName": "Person",
                "keys": {
                    "id": {"editable": False, "type": "string"},
                    "name": {"editable": True, "type": "string"},
                },
            },
            "asset": {
                "kind": "resourceFamily",
                "displayName": "Asset",
                "keys": {
                    "id": {"editable": False, "type": "string"},
                    "title": {"editable": True, "type": "string"},
                },
            },
        },
        "grammar": {"sigil": "#"},
    }


class TestEffectiveVariant:
    """``?effective=true`` intersects ``editable`` with caller grants."""

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_no_grants_makes_everything_read_only(self, mock_ctx, built):
        mock_ctx.return_value = _ctx("tenant-001", grants_json="[]")
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        status, body, headers = _resolve(event)

        assert status == 200
        assert body["meta"]["effective"] is True
        rt = body["data"]["resolvableTypes"]
        # Deny-by-default: no write grant → every editable is now false.
        assert rt["person"]["keys"]["name"]["editable"] is False
        assert rt["asset"]["keys"]["title"]["editable"] is False
        # intrinsically non-editable stays false.
        assert rt["person"]["keys"]["id"]["editable"] is False

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_entity_write_grant_keeps_entity_editable_only(self, mock_ctx, built):
        # A write grant scoped to ``entity`` lifts entity-type editables but NOT
        # the asset family.
        grants = '[{"actions":["write"],"namespaces":["*"],"scopes":["entity"]}]'
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        status, body, _ = _resolve(event)

        rt = body["data"]["resolvableTypes"]
        assert rt["person"]["keys"]["name"]["editable"] is True
        assert rt["asset"]["keys"]["title"]["editable"] is False
        # intrinsic non-editable never lifted.
        assert rt["person"]["keys"]["id"]["editable"] is False

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_all_scopes_grant_keeps_both_editable(self, mock_ctx, built):
        # A write grant with no ``scopes`` (absent = all scopes) + wildcard
        # namespace lifts both entity and asset editables (launch semantics: any
        # namespace for the scope suffices — the doc is not namespace-grained).
        grants = '[{"actions":["write"],"namespaces":["*"]}]'
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, body, _ = _resolve(event)

        rt = body["data"]["resolvableTypes"]
        assert rt["person"]["keys"]["name"]["editable"] is True
        assert rt["asset"]["keys"]["title"]["editable"] is True

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_non_write_grant_does_not_lift_editable(self, mock_ctx, built):
        # Only ``write`` gates editability — a promote/rollback-only grant does
        # not make anything editable.
        grants = '[{"actions":["promote","rollback"],"namespaces":["*"]}]'
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, body, _ = _resolve(event)

        rt = body["data"]["resolvableTypes"]
        assert rt["person"]["keys"]["name"]["editable"] is False
        assert rt["asset"]["keys"]["title"]["editable"] is False

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_metadata_namespaces_absent_from_intrinsic(self, mock_ctx, built):
        # The per-namespace grants section is EFFECTIVE-ONLY — the intrinsic
        # (default) document must never carry it.
        mock_ctx.return_value = _ctx(
            "tenant-001",
            grants_json='[{"actions":["write"],"namespaces":["ns-a"]}]',
        )
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")  # no ?effective
        _, body, _ = _resolve(event)
        assert "metadataNamespaces" not in body["data"]

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_metadata_namespaces_empty_for_grantless(self, mock_ctx, built):
        # Grant-less principal → deny-by-default empty section.
        mock_ctx.return_value = _ctx("tenant-001", grants_json="[]")
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, body, _ = _resolve(event)
        assert body["data"]["metadataNamespaces"] == {}

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_metadata_namespaces_renders_per_namespace_booleans(self, mock_ctx, built):
        # One entry per namespace pattern; booleans union the caller's actions.
        grants = (
            '[{"actions":["write"],"namespaces":["ns-a"]},'
            '{"actions":["promote","rollback"],"namespaces":["ns-b"]}]'
        )
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, body, _ = _resolve(event)

        ns = body["data"]["metadataNamespaces"]
        assert ns["ns-a"] == {"write": True, "promote": False, "rollback": False}
        assert ns["ns-b"] == {"write": False, "promote": True, "rollback": True}

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_metadata_namespaces_renders_wildcard_entry(self, mock_ctx, built):
        # A wildcard grant renders a "*" entry.
        grants = '[{"actions":["write","promote"],"namespaces":["*"]}]'
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, body, _ = _resolve(event)

        ns = body["data"]["metadataNamespaces"]
        assert ns["*"] == {"write": True, "promote": True, "rollback": False}

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_metadata_namespaces_unions_actions_across_grants(self, mock_ctx, built):
        # Two grants naming the same namespace OR their actions into one entry.
        grants = (
            '[{"actions":["write"],"namespaces":["ns-a"]},'
            '{"actions":["rollback"],"namespaces":["ns-a"]}]'
        )
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": _document_with_editables(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, body, _ = _resolve(event)

        ns = body["data"]["metadataNamespaces"]
        assert ns["ns-a"] == {"write": True, "promote": False, "rollback": True}

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_intrinsic_document_object_not_mutated(self, mock_ctx, built):
        # The effective intersection must build a copy — the cached/loaded
        # intrinsic document object must be left intact.
        doc = _document_with_editables()
        grants = '[{"actions":["write"],"namespaces":["*"]}]'
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
        built.serve(
            {
                "content_hash": "h1",
                "document": doc,
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _resolve(event)
        # Original doc untouched.
        assert doc["resolvableTypes"]["person"]["keys"]["name"]["editable"] is True
        assert doc["resolvableTypes"]["asset"]["keys"]["title"]["editable"] is True


class TestGeoClassificationSurvivesBothVariants:
    """The geo classification is a PIN.

    The map-binding validator and the wizard's location signal key on
    ``keys.{field}.type == "geoPoint"``. The effective variant rewrites only
    ``editable``, so the classification must survive ``?effective=true``
    byte-for-byte — including for a grantless caller, whose keys all go
    read-only.
    """

    @staticmethod
    def _geo_document() -> dict:
        return {
            "resolvableTypes": {
                "person": {
                    "kind": "entityType",
                    "displayName": "Person",
                    "keys": {
                        "id": {"editable": False, "type": "string"},
                        "name": {"editable": True, "type": "string"},
                        "shootLocation": {
                            "match": [],
                            "editable": True,
                            "searchable": True,
                            "filterable": True,
                            "sortable": False,
                            "type": "geoPoint",
                        },
                    },
                },
            },
            "grammar": {"sigil": "#"},
        }

    def _serve(self, mock_ctx, built, *, grants_json: str, effective: bool):
        mock_ctx.return_value = _ctx("tenant-001", grants_json=grants_json)
        built.serve(
            {
                "content_hash": "h1",
                "document": self._geo_document(),
            }
        )
        event = _build_event("GET", "/schemas/capabilities")
        if effective:
            event["queryStringParameters"] = {"effective": "true"}
        return _resolve(event)

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_intrinsic_exposes_geo_point_type(self, mock_ctx, built):
        _, body, _ = self._serve(mock_ctx, built, grants_json="[]", effective=False)
        keys = body["data"]["resolvableTypes"]["person"]["keys"]
        assert keys["shootLocation"]["type"] == "geoPoint"

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_effective_does_not_strip_or_rewrite_geo_point_type(self, mock_ctx, built):
        grants = '[{"actions":["write"],"namespaces":["*"],"scopes":["entity"]}]'
        _, body, _ = self._serve(mock_ctx, built, grants_json=grants, effective=True)
        assert body["meta"]["effective"] is True
        geo = body["data"]["resolvableTypes"]["person"]["keys"]["shootLocation"]
        assert geo["type"] == "geoPoint"
        # Only ``editable`` is intersected; every other slot is copied verbatim.
        assert geo["filterable"] is True
        assert geo["searchable"] is True
        assert geo["sortable"] is False
        assert geo["match"] == []

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_grantless_effective_keeps_geo_point_type(self, mock_ctx, built):
        _, body, _ = self._serve(mock_ctx, built, grants_json="[]", effective=True)
        geo = body["data"]["resolvableTypes"]["person"]["keys"]["shootLocation"]
        # Read-only, still geo-classified — losing the type here would silently
        # disable every map binding for a read-only caller.
        assert geo["editable"] is False
        assert geo["type"] == "geoPoint"


class TestEffectiveVariantCacheSafety:
    """Effective ETag headers + per-grant ETag variance."""

    def _record(self):
        return {
            "content_hash": "h-shared",
            "document": _document_with_editables(),
        }

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_effective_sets_private_and_vary_authorization(self, mock_ctx, built):
        mock_ctx.return_value = _ctx("tenant-001", grants_json="[]")
        built.serve(self._record())
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, _, headers = _resolve(event)
        assert headers.get("Cache-Control") == "private"
        assert headers.get("Vary") == "Authorization"

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_different_grants_yield_different_etags(self, mock_ctx, built):
        built.serve(self._record())
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}

        etags = []
        for grants in (
            "[]",
            '[{"actions":["write"],"namespaces":["*"]}]',
            '[{"actions":["write"],"namespaces":["*"],"scopes":["entity"]}]',
        ):
            mock_ctx.return_value = _ctx("tenant-001", grants_json=grants)
            _, _, headers = _resolve(event)
            etags.append(headers.get("ETag"))
        # All three grant strings produce distinct ETags.
        assert len(set(etags)) == 3

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_grants_change_invalidates_etag(self, mock_ctx, built):
        built.serve(self._record())
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}

        mock_ctx.return_value = _ctx(
            "tenant-001", grants_json='[{"actions":["write"],"namespaces":["*"]}]'
        )
        _, _, headers_before = _resolve(event)

        # A grants change (different verbatim context string) → different ETag.
        mock_ctx.return_value = _ctx(
            "tenant-001", grants_json='[{"actions":["write"],"namespaces":["ns-a"]}]'
        )
        _, _, headers_after = _resolve(event)
        assert headers_before.get("ETag") != headers_after.get("ETag")

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_differing_grants_differ_in_etag_and_metadata_namespaces(self, mock_ctx, built):
        # The effective ETag derives from the verbatim serialized grants string,
        # and ``metadataNamespaces`` derives from the same input — so a differing
        # grant set must differ in BOTH the ETag and the rendered section.
        built.serve(self._record())
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}

        mock_ctx.return_value = _ctx(
            "tenant-001", grants_json='[{"actions":["write"],"namespaces":["ns-a"]}]'
        )
        _, body_a, headers_a = _resolve(event)

        mock_ctx.return_value = _ctx(
            "tenant-001", grants_json='[{"actions":["write"],"namespaces":["ns-b"]}]'
        )
        _, body_b, headers_b = _resolve(event)

        assert headers_a.get("ETag") != headers_b.get("ETag")
        assert body_a["data"]["metadataNamespaces"] != body_b["data"]["metadataNamespaces"]
        assert "ns-a" in body_a["data"]["metadataNamespaces"]
        assert "ns-b" in body_b["data"]["metadataNamespaces"]

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_effective_never_returns_intrinsic_etag(self, mock_ctx, built):
        record = self._record()
        built.serve(record)

        # Intrinsic ETag = the bare content hash.
        mock_ctx.return_value = _ctx("tenant-001", grants_json="[]")
        intrinsic_event = _build_event("GET", "/schemas/capabilities")
        _, _, intrinsic_headers = _resolve(intrinsic_event)
        assert intrinsic_headers.get("ETag") == '"h-shared"'

        # Effective ETag must differ from the shared intrinsic ETag, even with
        # empty grants.
        effective_event = _build_event("GET", "/schemas/capabilities")
        effective_event["queryStringParameters"] = {"effective": "true"}
        _, _, effective_headers = _resolve(effective_event)
        assert effective_headers.get("ETag") != '"h-shared"'

    @patch("api.routes.capabilities.build_document", new_callable=_BuiltDocument)
    @patch("api.routes.capabilities.get_current_context")
    def test_matching_if_none_match_returns_304(self, mock_ctx, built):
        mock_ctx.return_value = _ctx(
            "tenant-001", grants_json='[{"actions":["write"],"namespaces":["*"]}]'
        )
        built.serve(self._record())

        # First fetch to learn the effective ETag.
        event = _build_event("GET", "/schemas/capabilities")
        event["queryStringParameters"] = {"effective": "true"}
        _, _, headers = _resolve(event)
        etag = headers.get("ETag")

        # Re-request with matching If-None-Match → 304.
        event2 = _build_event("GET", "/schemas/capabilities", headers={"If-None-Match": etag})
        event2["queryStringParameters"] = {"effective": "true"}
        status, body, _ = _resolve(event2)
        assert status == 304
        assert body == {}
