"""Unit tests for GET /entities/search/semantic route.

Tests cover:
- Missing ``q`` query parameter returns 400
- Invalid ``k`` parameter returns 400
- Happy path: embedding generated, gateway called, paginated response (Req 5.1, 5.3)
- Default k=10 when not provided
- Bedrock returns malformed response -> 500 InternalServerError
- Tenant isolation via ``get_current_context``
"""

import io
import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — registers routes with the resolver
import pytest

# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Ensure required env vars are set before each test."""
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


@pytest.fixture(autouse=True)
def _reset_lazy_singletons():
    """Reset lazy-cached client/gateway between tests to avoid state leakage."""
    import api.routes.search_entities_semantic as route_mod

    route_mod._bedrock_client = None
    route_mod._gateway = None
    yield
    route_mod._bedrock_client = None
    route_mod._gateway = None


def _make_apigw_event(
    query_params: dict | None = None,
    *,
    tenant_id: str = "tenant-1",
    user_id: str = "user-123",
) -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities/search/semantic",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {
                "claims": {
                    "custom:tenant_id": tenant_id,
                    "sub": user_id,
                }
            },
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _make_bedrock_response(embedding: list[float] | None = None) -> dict:
    """Build a fake Bedrock invoke_model response with a body stream."""
    if embedding is None:
        embedding = [0.1] * 1024
    payload = json.dumps({"embedding": embedding}).encode("utf-8")
    return {"body": io.BytesIO(payload)}


def _make_scored_entity(entity_id: str, name: str, score: float):
    """Build a ScoredEntity domain model."""
    from domain.graph_models import ScoredEntity

    return ScoredEntity(
        entity_id=entity_id,
        name=name,
        entity_type="person",
        score=score,
    )


# ===========================================================================
# Validation: missing or invalid query parameters
# ===========================================================================


class TestQueryParameterValidation:
    """Input validation."""

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_missing_q_returns_400(self, mock_ctx, mock_bedrock, mock_gateway, lambda_context):
        """Missing 'q' query parameter must return 400."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        # No query parameters at all
        event = _make_apigw_event(query_params=None)
        response = handler(event, lambda_context)
        assert response["statusCode"] == 400

        # Empty string for q
        event = _make_apigw_event(query_params={"q": ""})
        response = handler(event, lambda_context)
        assert response["statusCode"] == 400

        # Whitespace-only q
        event = _make_apigw_event(query_params={"q": "   "})
        response = handler(event, lambda_context)
        assert response["statusCode"] == 400

        # Bedrock + gateway must NOT be called when validation fails
        mock_bedrock.assert_not_called()
        mock_gateway.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_non_integer_k_returns_400(self, mock_ctx, mock_bedrock, mock_gateway, lambda_context):
        """k that is not an integer must return 400."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        event = _make_apigw_event(query_params={"q": "search me", "k": "not-a-number"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 400
        mock_bedrock.assert_not_called()
        mock_gateway.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_k_below_lower_bound_returns_400(
        self, mock_ctx, mock_bedrock, mock_gateway, lambda_context
    ):
        """k < 1 must return 400."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        for invalid in ("0", "-1", "-100"):
            event = _make_apigw_event(query_params={"q": "search me", "k": invalid})
            response = handler(event, lambda_context)
            assert response["statusCode"] == 400, f"k={invalid} should be rejected"

        mock_bedrock.assert_not_called()
        mock_gateway.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_k_above_upper_bound_returns_400(
        self, mock_ctx, mock_bedrock, mock_gateway, lambda_context
    ):
        """k > 1000 must return 400."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        for invalid in ("1001", "5000", "100000"):
            event = _make_apigw_event(query_params={"q": "search me", "k": invalid})
            response = handler(event, lambda_context)
            assert response["statusCode"] == 400, f"k={invalid} should be rejected"

        mock_bedrock.assert_not_called()
        mock_gateway.assert_not_called()


# ===========================================================================
# Happy path: embedding generated, gateway called, paginated response
# ===========================================================================


class TestSemanticSearchHappyPath:
    """Embedding + gateway + paginated response."""

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_returns_200_with_paginated_results(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """Happy path returns 200 with paginated items ordered by descending score."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        embedding = [0.5] * 1024
        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response(embedding)
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = [
            _make_scored_entity("ent-1", "Acme Corp", 0.95),
            _make_scored_entity("ent-2", "Beta Inc", 0.80),
        ]
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        data = body["data"]

        # Paginated response shape
        assert "items" in data
        assert "pagination" in data
        items = data["items"]

        # Default k=10 so pageSize is 10
        assert data["pagination"]["pageSize"] == 10
        assert data["pagination"]["hasMore"] is False
        assert data["pagination"]["nextCursor"] is None

        assert len(items) == 2
        assert items[0]["entityId"] == "ent-1"
        assert items[0]["name"] == "Acme Corp"
        assert items[0]["score"] == 0.95
        assert items[1]["entityId"] == "ent-2"
        assert items[1]["score"] == 0.80

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_invokes_bedrock_titan_with_query_text(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """Embedding is generated via Bedrock Titan with the query text."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "find acme corp"})
        response = handler(event, lambda_context)
        assert response["statusCode"] == 200

        # Bedrock Titan Embed v2 was invoked with the query text in the body
        bedrock_client.invoke_model.assert_called_once()
        kwargs = bedrock_client.invoke_model.call_args.kwargs
        assert kwargs["modelId"] == "amazon.titan-embed-text-v2:0"
        body_payload = json.loads(kwargs["body"])
        assert body_payload["inputText"] == "find acme corp"
        # Same width and normalization the EmbeddingWorker requests, so the query
        # and the indexed vectors live in one space.
        assert body_payload["dimensions"] == 1024
        assert body_payload["normalize"] is True

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_passes_k_through_to_gateway(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """The k query parameter is forwarded to the gateway and used as pageSize."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme", "k": "25"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        gateway.semantic_search.assert_called_once()
        kwargs = gateway.semantic_search.call_args.kwargs
        assert kwargs["k"] == 25

        body = json.loads(response["body"])
        assert body["data"]["pagination"]["pageSize"] == 25

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_k_at_lower_bound_accepted(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """k=1 (lower bound) is accepted."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme", "k": "1"})
        response = handler(event, lambda_context)
        assert response["statusCode"] == 200

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_k_at_upper_bound_accepted(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """k=1000 (upper bound) is accepted."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme", "k": "1000"})
        response = handler(event, lambda_context)
        assert response["statusCode"] == 200


# ===========================================================================
# Tenant isolation
# ===========================================================================


class TestTenantIsolation:
    """Tenant_id from context flows to gateway."""

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_tenant_id_from_context_passed_to_gateway(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """tenant_id from get_current_context() is forwarded to semantic_search."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-xyz", user_id="user-456")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme"}, tenant_id="tenant-xyz")
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        gateway.semantic_search.assert_called_once()
        kwargs = gateway.semantic_search.call_args.kwargs
        assert kwargs["tenant_id"] == "tenant-xyz"
        # Embedding is also forwarded, with the expected dimensionality
        assert isinstance(kwargs["embedding"], list)
        assert len(kwargs["embedding"]) == 1024


# ===========================================================================
# Default k = 10 when omitted
# ===========================================================================


class TestDefaultK:
    """Default k is 10 when not supplied."""

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_default_k_is_10(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """When k is omitted, the gateway is called with k=10."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        # No k query parameter
        event = _make_apigw_event(query_params={"q": "acme"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        gateway.semantic_search.assert_called_once()
        kwargs = gateway.semantic_search.call_args.kwargs
        assert kwargs["k"] == 10

        body = json.loads(response["body"])
        assert body["data"]["pagination"]["pageSize"] == 10


# ===========================================================================
# Bedrock returns malformed response -> 500 InternalServerError
# ===========================================================================


class TestBedrockMalformedResponse:
    """Invalid embedding response causes 500."""

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_missing_embedding_field_returns_500(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """Bedrock response without an 'embedding' field returns 500."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        # Body is valid JSON but lacks the 'embedding' key
        bedrock_client.invoke_model.return_value = {
            "body": io.BytesIO(json.dumps({"unexpected": "shape"}).encode("utf-8"))
        }
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 500
        # The gateway must NOT be called when embedding generation fails
        gateway.semantic_search.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_empty_embedding_list_returns_500(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """Bedrock response with an empty embedding list returns 500."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response(embedding=[])
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 500
        gateway.semantic_search.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_non_list_embedding_returns_500(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """Bedrock response with a non-list embedding value returns 500."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = {
            "body": io.BytesIO(json.dumps({"embedding": "not-a-list"}).encode("utf-8"))
        }
        mock_bedrock_factory.return_value = bedrock_client

        gateway = MagicMock()
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "acme"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 500
        gateway.semantic_search.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_wrong_width_embedding_returns_500(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        """A vector of another width can never match the index; fail before searching."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response([0.1] * 1536)
        mock_bedrock_factory.return_value = bedrock_client
        gateway = MagicMock()
        mock_gateway_factory.return_value = gateway

        response = handler(_make_apigw_event(query_params={"q": "acme"}), lambda_context)

        assert response["statusCode"] == 500
        gateway.semantic_search.assert_not_called()


# ===========================================================================
# entityType filter
# ===========================================================================


class TestEntityTypeFilter:
    """``entityType`` narrows the search to one type; an invalid one is a 400."""

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_invalid_entity_type_returns_400(
        self, mock_ctx, mock_bedrock, mock_gateway, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")

        for invalid in ("Story", "1story", "story type", "story*", "a" * 65, "-story"):
            event = _make_apigw_event(query_params={"q": "acme", "entityType": invalid})
            response = handler(event, lambda_context)
            assert response["statusCode"] == 400, f"entityType={invalid!r} should be rejected"

        mock_bedrock.assert_not_called()
        mock_gateway.assert_not_called()

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_valid_entity_type_is_forwarded(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        bedrock_client = MagicMock()
        bedrock_client.invoke_model.return_value = _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client
        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        event = _make_apigw_event(query_params={"q": "nvidia", "entityType": "story"})
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        kwargs = gateway.semantic_search.call_args.kwargs
        assert kwargs["entity_type"] == "story"
        assert kwargs["tenant_id"] == "tenant-1"

    @patch("api.routes.search_entities_semantic._get_gateway")
    @patch("api.routes.search_entities_semantic._get_bedrock_client")
    @patch("api.routes.search_entities_semantic.get_current_context")
    def test_missing_or_empty_entity_type_searches_every_type(
        self, mock_ctx, mock_bedrock_factory, mock_gateway_factory, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        bedrock_client = MagicMock()
        bedrock_client.invoke_model.side_effect = lambda **_: _make_bedrock_response()
        mock_bedrock_factory.return_value = bedrock_client
        gateway = MagicMock()
        gateway.semantic_search.return_value = []
        mock_gateway_factory.return_value = gateway

        for params in ({"q": "acme"}, {"q": "acme", "entityType": ""}):
            response = handler(_make_apigw_event(query_params=params), lambda_context)
            assert response["statusCode"] == 200
            assert gateway.semantic_search.call_args.kwargs["entity_type"] is None
