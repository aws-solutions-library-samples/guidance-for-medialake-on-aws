"""Tests for shared_utilities.api_helpers module.

Covers parse_request_body, json_response, error_response, paginated_response,
no_content_response, JWT claim extraction, and context-based helpers.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel, Field
from shared_utilities.api_helpers import (
    error_response,
    get_client_ip,
    get_header,
    get_jwt_claims,
    get_tenant_id,
    get_tenant_id_from_context,
    get_user_agent,
    get_user_id,
    get_user_id_from_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Test models
# ---------------------------------------------------------------------------


class CreateItemRequest(BaseModel):
    """Test Pydantic model for parsing tests."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="")


class ItemResponse(BaseModel):
    """Test Pydantic model for response serialization."""

    id: str
    name: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_mock_app(
    *,
    json_body: dict | None = None,
    claims: dict | None = None,
    request_id: str = "req-123",
    headers: dict | None = None,
    source_ip: str = "10.0.0.1",
) -> MagicMock:
    """Create a mock APIGatewayRestResolver with configured current_event."""
    app = MagicMock()

    # json_body
    app.current_event.json_body = json_body

    # authorizer claims
    if claims is not None:
        app.current_event.request_context.authorizer = {"claims": claims}
    else:
        app.current_event.request_context.authorizer = {}

    # request_id
    app.current_event.request_context.request_id = request_id

    # headers
    _headers = headers or {}

    def get_header_value(name: str) -> str | None:
        # Case-insensitive lookup
        for k, v in _headers.items():
            if k.lower() == name.lower():
                return v
        return None

    app.current_event.get_header_value = get_header_value

    # identity / source_ip
    identity = MagicMock()
    identity.source_ip = source_ip
    app.current_event.request_context.identity = identity

    return app


# ---------------------------------------------------------------------------
# Tests: parse_request_body
# ---------------------------------------------------------------------------


class TestParseRequestBody:
    """Test parse_request_body with Pydantic validation."""

    def test_valid_body_returns_model(self) -> None:
        """Valid JSON body returns a validated Pydantic model."""
        app = _make_mock_app(json_body={"name": "Test Item", "description": "A desc"})
        result = parse_request_body(app, CreateItemRequest)
        assert isinstance(result, CreateItemRequest)
        assert result.name == "Test Item"
        assert result.description == "A desc"

    def test_valid_body_with_defaults(self) -> None:
        """Missing optional fields use Pydantic defaults."""
        app = _make_mock_app(json_body={"name": "Test Item"})
        result = parse_request_body(app, CreateItemRequest)
        assert result.name == "Test Item"
        assert result.description == ""

    def test_invalid_body_raises_bad_request(self) -> None:
        """Invalid body raises BadRequestError with field info."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_mock_app(json_body={"name": ""})  # min_length=1 violation
        with pytest.raises(BadRequestError):
            parse_request_body(app, CreateItemRequest)

    def test_empty_body_raises_bad_request(self) -> None:
        """Empty body (None → {}) with required fields raises BadRequestError."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_mock_app(json_body=None)
        with pytest.raises(BadRequestError):
            parse_request_body(app, CreateItemRequest)

    def test_missing_required_field_raises_bad_request(self) -> None:
        """Missing required field raises BadRequestError."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_mock_app(json_body={"description": "no name"})
        with pytest.raises(BadRequestError):
            parse_request_body(app, CreateItemRequest)


# ---------------------------------------------------------------------------
# Tests: json_response
# ---------------------------------------------------------------------------


class TestJsonResponse:
    """Test json_response envelope formatting."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_default_status_code_200(self) -> None:
        """Default status code is 200."""
        resp = json_response({"key": "value"})
        assert resp.status_code == 200

    def test_custom_status_code(self) -> None:
        """Custom status code is respected."""
        resp = json_response({"id": "123"}, status_code=201)
        assert resp.status_code == 201

    def test_envelope_structure(self) -> None:
        """Response body follows the standard envelope."""
        resp = json_response({"key": "value"})
        body = json.loads(resp.body)
        assert "success" not in body
        assert body["data"] == {"key": "value"}
        assert "meta" in body
        assert "timestamp" in body["meta"]

    def test_pydantic_model_serialization(self) -> None:
        """Pydantic model is serialized to dict in data field."""
        item = ItemResponse(id="item-1", name="Test")
        resp = json_response(item)
        body = json.loads(resp.body)
        assert body["data"]["id"] == "item-1"
        assert body["data"]["name"] == "Test"

    def test_list_data(self) -> None:
        """List data is passed through."""
        resp = json_response([{"id": "1"}, {"id": "2"}])
        body = json.loads(resp.body)
        # A bare list is wrapped as {"items": [...]} — data is always an object.
        assert body["data"]["items"] == [{"id": "1"}, {"id": "2"}]
        assert len(body["data"]["items"]) == 2

    def test_meta_from_request_context(self) -> None:
        """Meta auto-populates from RequestContext when available."""
        set_request_context(
            RequestContext(
                request_id="req-abc",
                correlation_id="corr-xyz",
            )
        )
        resp = json_response({"ok": True})
        body = json.loads(resp.body)
        assert body["meta"]["requestId"] == "req-abc"
        assert body["meta"]["correlationId"] == "corr-xyz"

    def test_custom_meta_merges(self) -> None:
        """Custom meta fields are merged with auto-populated meta."""
        resp = json_response({"ok": True}, meta={"custom": "field"})
        body = json.loads(resp.body)
        assert body["meta"]["custom"] == "field"
        assert "timestamp" in body["meta"]

    def test_meta_fallback_to_app(self) -> None:
        """When RequestContext is not set, meta falls back to app."""
        app = _make_mock_app(request_id="app-req-id")
        resp = json_response({"ok": True}, app=app)
        body = json.loads(resp.body)
        assert body["meta"]["requestId"] == "app-req-id"


# ---------------------------------------------------------------------------
# Tests: error_response
# ---------------------------------------------------------------------------


class TestErrorResponse:
    """Test error_response envelope formatting."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_error_envelope_structure(self) -> None:
        """Error response follows the standard error envelope."""
        resp = error_response(400, "VALIDATION_ERROR", "Name is required")
        body = json.loads(resp.body)
        assert "success" not in body
        assert "data" not in body
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["message"] == "Name is required"
        assert "meta" in body

    def test_error_with_details(self) -> None:
        """Error response includes details list when provided."""
        details = [{"field": "name", "message": "Required"}]
        resp = error_response(400, "VALIDATION_ERROR", "Validation failed", details=details)
        body = json.loads(resp.body)
        assert body["error"]["details"] == details

    def test_error_details_default_absent(self) -> None:
        """Details key is absent when not provided and no field."""
        resp = error_response(500, "INTERNAL_ERROR", "Something went wrong")
        body = json.loads(resp.body)
        assert "details" not in body["error"]

    def test_error_with_field_shorthand(self) -> None:
        """Field shorthand generates a single-entry details list."""
        resp = error_response(400, "VALIDATION_ERROR", "Required", field="name")
        body = json.loads(resp.body)
        assert body["error"]["details"] == [{"field": "name", "message": "Required"}]

    def test_error_status_code(self) -> None:
        """Error response uses the provided HTTP status code."""
        resp = error_response(404, "NOT_FOUND", "Asset not found")
        assert resp.status_code == 404

    def test_error_meta_from_context(self) -> None:
        """Error meta includes requestId and correlationId from context."""
        set_request_context(RequestContext(request_id="req-err", correlation_id="corr-err"))
        resp = error_response(400, "BAD_REQUEST", "Bad")
        body = json.loads(resp.body)
        assert body["meta"]["requestId"] == "req-err"
        assert body["meta"]["correlationId"] == "corr-err"


# ---------------------------------------------------------------------------
# Tests: paginated_response
# ---------------------------------------------------------------------------


class TestPaginatedResponse:
    """Test paginated_response envelope formatting."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_paginated_envelope_structure(self) -> None:
        """Paginated response follows the standard envelope."""
        items = [{"id": "1"}, {"id": "2"}]
        resp = paginated_response(items, next_cursor="cursor-abc", page_size=20)
        body = json.loads(resp.body)
        assert "success" not in body
        assert body["data"]["items"] == items
        assert body["data"]["pagination"]["nextCursor"] == "cursor-abc"
        assert body["data"]["pagination"]["hasMore"] is True
        assert body["data"]["pagination"]["pageSize"] == 20
        assert "meta" in body

    def test_paginated_null_cursor(self) -> None:
        """Null cursor when no more pages."""
        resp = paginated_response([{"id": "1"}], next_cursor=None, page_size=20)
        body = json.loads(resp.body)
        assert body["data"]["pagination"]["nextCursor"] is None
        assert body["data"]["pagination"]["hasMore"] is False

    def test_paginated_has_more_auto(self) -> None:
        """has_more defaults to True when next_cursor is provided."""
        resp = paginated_response([], next_cursor="abc")
        body = json.loads(resp.body)
        assert body["data"]["pagination"]["hasMore"] is True

    def test_paginated_has_more_override(self) -> None:
        """has_more can be explicitly overridden."""
        resp = paginated_response([], next_cursor="abc", has_more=False)
        body = json.loads(resp.body)
        assert body["data"]["pagination"]["hasMore"] is False

    def test_paginated_status_code_200(self) -> None:
        """Paginated responses always return 200."""
        resp = paginated_response([])
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Tests: no_content_response
# ---------------------------------------------------------------------------


class TestNoContentResponse:
    """Test no_content_response."""

    def test_status_code_204(self) -> None:
        """Returns 204 status code."""
        resp = no_content_response()
        assert resp.status_code == 204

    def test_empty_body(self) -> None:
        """Returns empty body."""
        resp = no_content_response()
        assert resp.body == ""


# ---------------------------------------------------------------------------
# Tests: JWT claim extraction
# ---------------------------------------------------------------------------


class TestGetJwtClaims:
    """Test get_jwt_claims extraction logic."""

    def test_cognito_authorizer_claims(self) -> None:
        """Extracts claims from Cognito authorizer."""
        app = _make_mock_app(claims={"sub": "user-1", "custom:tenant_id": "t-1"})
        claims = get_jwt_claims(app)
        assert claims["sub"] == "user-1"
        assert claims["custom:tenant_id"] == "t-1"

    def test_no_authorizer(self) -> None:
        """Returns empty dict when no authorizer present."""
        app = _make_mock_app()
        app.current_event.request_context.authorizer = None
        claims = get_jwt_claims(app)
        assert claims == {}

    def test_empty_authorizer(self) -> None:
        """Returns empty dict when authorizer is empty."""
        app = _make_mock_app()
        app.current_event.request_context.authorizer = {}
        claims = get_jwt_claims(app)
        assert claims == {}

    def test_jwt_authorizer_format(self) -> None:
        """Extracts claims from HTTP API JWT authorizer format."""
        app = _make_mock_app()
        app.current_event.request_context.authorizer = {"jwt": {"claims": {"sub": "jwt-user"}}}
        claims = get_jwt_claims(app)
        assert claims["sub"] == "jwt-user"

    def test_lambda_authorizer_format(self) -> None:
        """Falls through to raw authorizer dict for Lambda authorizer."""
        app = _make_mock_app()
        app.current_event.request_context.authorizer = {
            "sub": "lambda-user",
            "custom:tenant_id": "t-lambda",
        }
        claims = get_jwt_claims(app)
        assert claims["sub"] == "lambda-user"


class TestGetUserId:
    """Test get_user_id from app."""

    def test_extracts_sub_claim(self) -> None:
        """Extracts user ID from sub claim."""
        app = _make_mock_app(claims={"sub": "user-42"})
        assert get_user_id(app) == "user-42"

    def test_fallback_to_anonymous(self) -> None:
        """Falls back to 'anonymous' when sub claim is missing."""
        app = _make_mock_app(claims={})
        assert get_user_id(app) == "anonymous"


class TestGetTenantId:
    """Test get_tenant_id from app."""

    def test_extracts_tenant_claim(self) -> None:
        """Extracts tenant ID from custom:tenant_id claim."""
        app = _make_mock_app(claims={"custom:tenant_id": "tenant-99"})
        assert get_tenant_id(app) == "tenant-99"

    def test_fallback_to_default(self) -> None:
        """Falls back to 'default' when claim is missing."""
        app = _make_mock_app(claims={})
        assert get_tenant_id(app) == "default"


# ---------------------------------------------------------------------------
# Tests: context-based extraction
# ---------------------------------------------------------------------------


class TestContextBasedExtraction:
    """Test get_user_id_from_context and get_tenant_id_from_context."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_user_id_from_context(self) -> None:
        """Returns user_id from RequestContext."""
        set_request_context(RequestContext(user_id="ctx-user"))
        assert get_user_id_from_context() == "ctx-user"

    def test_user_id_from_context_fallback(self) -> None:
        """Falls back to 'anonymous' when context has no user_id."""
        assert get_user_id_from_context() == "anonymous"

    def test_tenant_id_from_context(self) -> None:
        """Returns tenant_id from RequestContext."""
        set_request_context(RequestContext(tenant_id="ctx-tenant"))
        assert get_tenant_id_from_context() == "ctx-tenant"

    def test_tenant_id_from_context_fallback(self) -> None:
        """Falls back to 'default' when context has no tenant_id."""
        assert get_tenant_id_from_context() == "default"


# ---------------------------------------------------------------------------
# Tests: header helpers
# ---------------------------------------------------------------------------


class TestHeaderHelpers:
    """Test get_header, get_client_ip, get_user_agent."""

    def test_get_header_found(self) -> None:
        """get_header returns value when header exists."""
        app = _make_mock_app(headers={"X-Custom": "val"})
        assert get_header(app, "X-Custom") == "val"

    def test_get_header_not_found_default(self) -> None:
        """get_header returns default when header missing."""
        app = _make_mock_app(headers={})
        assert get_header(app, "X-Missing", default="fallback") == "fallback"

    def test_get_client_ip_from_forwarded(self) -> None:
        """get_client_ip extracts first IP from X-Forwarded-For."""
        app = _make_mock_app(headers={"X-Forwarded-For": "1.2.3.4, 5.6.7.8"})
        assert get_client_ip(app) == "1.2.3.4"

    def test_get_client_ip_from_identity(self) -> None:
        """get_client_ip falls back to identity source IP."""
        app = _make_mock_app(headers={}, source_ip="10.0.0.1")
        assert get_client_ip(app) == "10.0.0.1"

    def test_get_user_agent(self) -> None:
        """get_user_agent extracts User-Agent header."""
        app = _make_mock_app(headers={"User-Agent": "TestBot/1.0"})
        assert get_user_agent(app) == "TestBot/1.0"

    def test_get_user_agent_missing(self) -> None:
        """get_user_agent returns empty string when header missing."""
        app = _make_mock_app(headers={})
        assert get_user_agent(app) == ""
