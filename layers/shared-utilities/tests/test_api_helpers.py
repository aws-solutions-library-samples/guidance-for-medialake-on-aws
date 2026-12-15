"""Tests for shared_utilities.api_helpers — P2 API/Response module.

Covers: request parsing, response formatting, JWT/tenant extraction,
paginated responses, error responses, context-based helpers.
"""

import json
from unittest.mock import MagicMock, patch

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
    require_self_access,
)
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class SampleRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    age: int = Field(default=0, ge=0)


class SampleResponse(BaseModel):
    id: str
    name: str


def _make_app(
    json_body=None,
    authorizer=None,
    headers=None,
    request_id="req-123",
    source_ip="10.0.0.1",
):
    """Build a mock APIGatewayRestResolver with configurable event data."""
    app = MagicMock()
    app.current_event.json_body = json_body
    app.current_event.request_context.request_id = request_id

    # Authorizer
    if authorizer is not None:
        app.current_event.request_context.authorizer = authorizer
    else:
        app.current_event.request_context.authorizer = None

    # Headers
    def get_header_value(name):
        if headers:
            for k, v in headers.items():
                if k.lower() == name.lower():
                    return v
        return None

    app.current_event.get_header_value = get_header_value

    # Identity
    identity = MagicMock()
    identity.source_ip = source_ip
    app.current_event.request_context.identity = identity

    return app


# ---------------------------------------------------------------------------
# parse_request_body
# ---------------------------------------------------------------------------


class TestParseRequestBody:
    def test_valid_body(self):
        app = _make_app(json_body={"name": "Alice", "age": 30})
        result = parse_request_body(app, SampleRequest)
        assert result.name == "Alice"
        assert result.age == 30

    def test_valid_body_defaults(self):
        app = _make_app(json_body={"name": "Bob"})
        result = parse_request_body(app, SampleRequest)
        assert result.name == "Bob"
        assert result.age == 0

    def test_missing_required_field(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_app(json_body={"age": 5})
        with pytest.raises(BadRequestError):
            parse_request_body(app, SampleRequest)

    def test_invalid_field_value(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_app(json_body={"name": "X", "age": -1})
        with pytest.raises(BadRequestError):
            parse_request_body(app, SampleRequest)

    def test_empty_body_treated_as_empty_dict(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_app(json_body=None)
        with pytest.raises(BadRequestError):
            parse_request_body(app, SampleRequest)

    def test_empty_name_fails_min_length(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_app(json_body={"name": ""})
        with pytest.raises(BadRequestError):
            parse_request_body(app, SampleRequest)

    def test_a_single_failure_reads_as_before(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_app(json_body={"age": 5})
        with pytest.raises(BadRequestError) as exc:
            parse_request_body(app, SampleRequest)
        assert str(exc.value) == "name: Field required"

    def test_every_failing_field_is_named_in_one_error(self):
        # Found by post-deploy validation: a tenant delete missing two of its three
        # confirmations answered one field per 400, so it took three attempts.
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        app = _make_app(json_body={"age": -1})
        with pytest.raises(BadRequestError) as exc:
            parse_request_body(app, SampleRequest)
        message = str(exc.value)
        assert "name: Field required" in message
        assert message.count(";") == 1
        assert "age:" in message

    def test_a_long_list_of_failures_is_capped(self):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        class Wide(BaseModel):
            a: int
            b: int
            c: int
            d: int
            e: int
            f: int
            g: int

        app = _make_app(json_body={})
        with pytest.raises(BadRequestError) as exc:
            parse_request_body(app, Wide)
        message = str(exc.value)
        assert message.count("Field required") == 5
        assert message.endswith("and 2 more")


# ---------------------------------------------------------------------------
# json_response
# ---------------------------------------------------------------------------


class TestJsonResponse:
    @patch("shared_utilities.api_helpers._build_meta")
    def test_dict_data(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = json_response({"key": "value"})
        assert resp.status_code == 200
        body = json.loads(resp.body)
        assert body["data"] == {"key": "value"}
        assert "meta" in body

    @patch("shared_utilities.api_helpers._build_meta")
    def test_pydantic_model_data(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        model = SampleResponse(id="1", name="Test")
        resp = json_response(model)
        body = json.loads(resp.body)
        assert body["data"]["id"] == "1"
        assert body["data"]["name"] == "Test"

    @patch("shared_utilities.api_helpers._build_meta")
    def test_list_data(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = json_response([1, 2, 3])
        body = json.loads(resp.body)
        assert isinstance(body["data"], dict)
        assert body["data"]["items"] == [1, 2, 3]

    @patch("shared_utilities.api_helpers._build_meta")
    def test_custom_status_code(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = json_response({"created": True}, status_code=201)
        assert resp.status_code == 201

    @patch("shared_utilities.api_helpers._build_meta")
    def test_no_meta(self, mock_meta):
        resp = json_response({"key": "val"}, include_meta=False)
        body = json.loads(resp.body)
        assert "meta" not in body
        mock_meta.assert_not_called()

    def test_content_type_is_json(self):
        with patch("shared_utilities.api_helpers._build_meta", return_value={"timestamp": "t"}):
            resp = json_response({})
            assert resp.content_type == "application/json"


# ---------------------------------------------------------------------------
# paginated_response
# ---------------------------------------------------------------------------


class TestPaginatedResponse:
    @patch("shared_utilities.api_helpers._build_meta")
    def test_basic_pagination(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = paginated_response(items=[1, 2, 3], next_cursor="abc", page_size=20)
        body = json.loads(resp.body)
        assert isinstance(body["data"], dict)
        assert body["data"]["items"] == [1, 2, 3]
        assert body["data"]["pagination"]["nextCursor"] == "abc"
        assert body["data"]["pagination"]["hasMore"] is True
        assert body["data"]["pagination"]["pageSize"] == 20
        assert "pagination" not in body, "pagination must be nested inside data, not at top level"

    @patch("shared_utilities.api_helpers._build_meta")
    def test_no_more_pages(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = paginated_response(items=[], next_cursor=None)
        body = json.loads(resp.body)
        assert body["data"]["items"] == []
        assert body["data"]["pagination"]["nextCursor"] is None
        assert body["data"]["pagination"]["hasMore"] is False

    @patch("shared_utilities.api_helpers._build_meta")
    def test_summary_camelcased_into_meta(self, mock_meta):
        """meta.summary: camelCased when given, omitted when None."""
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = paginated_response(
            items=[], next_cursor=None, summary={"total": 3, "in_progress": 1}
        )
        body = json.loads(resp.body)
        assert body["meta"]["summary"] == {"total": 3, "inProgress": 1}

        resp = paginated_response(items=[], next_cursor=None, summary=None)
        assert "summary" not in json.loads(resp.body)["meta"]

    @patch("shared_utilities.api_helpers._build_meta")
    def test_has_more_defaults_to_cursor_presence(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = paginated_response(items=[1], next_cursor="xyz")
        body = json.loads(resp.body)
        assert body["data"]["pagination"]["hasMore"] is True

    @patch("shared_utilities.api_helpers._build_meta")
    def test_explicit_has_more_false_with_cursor(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = paginated_response(items=[1], next_cursor="xyz", has_more=False)
        body = json.loads(resp.body)
        assert body["data"]["pagination"]["hasMore"] is False

    @patch("shared_utilities.api_helpers._build_meta")
    def test_page_size_omitted(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = paginated_response(items=[])
        body = json.loads(resp.body)
        assert "pageSize" not in body["data"]["pagination"]


# ---------------------------------------------------------------------------
# error_response
# ---------------------------------------------------------------------------


class TestErrorResponse:
    @patch("shared_utilities.api_helpers._build_meta")
    def test_basic_error(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = error_response(400, "VALIDATION_ERROR", "Name is required")
        assert resp.status_code == 400
        body = json.loads(resp.body)
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["message"] == "Name is required"
        assert "meta" in body

    @patch("shared_utilities.api_helpers._build_meta")
    def test_error_with_field(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = error_response(400, "VALIDATION_ERROR", "Required", field="name")
        body = json.loads(resp.body)
        assert body["error"]["details"] == [{"field": "name", "message": "Required"}]

    @patch("shared_utilities.api_helpers._build_meta")
    def test_error_with_details(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        details = [{"field": "a", "message": "bad"}, {"field": "b", "message": "worse"}]
        resp = error_response(400, "VALIDATION_ERROR", "Multiple errors", details=details)
        body = json.loads(resp.body)
        assert body["error"]["details"] == details

    @patch("shared_utilities.api_helpers._build_meta")
    def test_server_error(self, mock_meta):
        mock_meta.return_value = {"timestamp": "2024-01-01T00:00:00Z"}
        resp = error_response(500, "INTERNAL_ERROR", "Something broke")
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# no_content_response
# ---------------------------------------------------------------------------


class TestNoContentResponse:
    def test_returns_204(self):
        resp = no_content_response()
        assert resp.status_code == 204
        assert resp.body == ""


# ---------------------------------------------------------------------------
# get_jwt_claims
# ---------------------------------------------------------------------------


class TestGetJwtClaims:
    def test_cognito_authorizer(self):
        claims = {"sub": "user-1", "custom:tenant_id": "t-1"}
        app = _make_app(authorizer={"claims": claims})
        result = get_jwt_claims(app)
        assert result == claims

    def test_custom_lambda_authorizer(self):
        authorizer = {"sub": "user-2", "custom:tenant_id": "t-2"}
        app = _make_app(authorizer=authorizer)
        result = get_jwt_claims(app)
        assert result["sub"] == "user-2"

    def test_http_api_jwt_authorizer(self):
        authorizer = {"jwt": {"claims": {"sub": "user-3"}}}
        app = _make_app(authorizer=authorizer)
        result = get_jwt_claims(app)
        assert result == {"sub": "user-3"}

    def test_no_authorizer(self):
        app = _make_app(authorizer=None)
        result = get_jwt_claims(app)
        assert result == {}

    def test_empty_authorizer(self):
        app = _make_app(authorizer={})
        result = get_jwt_claims(app)
        assert result == {}


# ---------------------------------------------------------------------------
# get_user_id / get_tenant_id
# ---------------------------------------------------------------------------


class TestGetUserId:
    def test_extracts_sub(self):
        app = _make_app(authorizer={"claims": {"sub": "user-abc"}})
        assert get_user_id(app) == "user-abc"

    def test_defaults_to_anonymous(self):
        app = _make_app(authorizer=None)
        assert get_user_id(app) == "anonymous"


class TestGetTenantId:
    def test_extracts_tenant(self):
        app = _make_app(authorizer={"claims": {"custom:tenant_id": "t-xyz"}})
        assert get_tenant_id(app) == "t-xyz"

    def test_defaults_to_default(self):
        app = _make_app(authorizer=None)
        assert get_tenant_id(app) == "default"


# ---------------------------------------------------------------------------
# get_header / get_client_ip / get_user_agent
# ---------------------------------------------------------------------------


class TestGetHeader:
    def test_existing_header(self):
        app = _make_app(headers={"X-Custom": "value"})
        assert get_header(app, "X-Custom") == "value"

    def test_missing_header_default(self):
        app = _make_app(headers={})
        assert get_header(app, "X-Missing", default="fallback") == "fallback"

    def test_missing_header_none(self):
        app = _make_app(headers={})
        assert get_header(app, "X-Missing") is None


class TestGetClientIp:
    def test_from_forwarded_for(self):
        app = _make_app(headers={"X-Forwarded-For": "1.2.3.4, 5.6.7.8"})
        assert get_client_ip(app) == "1.2.3.4"

    def test_from_source_ip(self):
        app = _make_app(headers={}, source_ip="10.0.0.5")
        assert get_client_ip(app) == "10.0.0.5"

    def test_no_ip_available(self):
        app = _make_app(headers={})
        app.current_event.request_context.identity = None
        assert get_client_ip(app) == ""


class TestGetUserAgent:
    def test_present(self):
        app = _make_app(headers={"User-Agent": "TestBot/1.0"})
        assert get_user_agent(app) == "TestBot/1.0"

    def test_absent(self):
        app = _make_app(headers={})
        assert get_user_agent(app) == ""


# ---------------------------------------------------------------------------
# require_self_access
# ---------------------------------------------------------------------------


class TestRequireSelfAccess:
    def test_same_user_allowed(self):
        app = _make_app(authorizer={"claims": {"sub": "user-1"}})
        require_self_access(app, "user-1")  # should not raise

    def test_different_user_raises(self):
        app = _make_app(authorizer={"claims": {"sub": "user-1"}})
        with pytest.raises(ForbiddenError):
            require_self_access(app, "user-2")

    def test_anonymous_user_denied_for_any_target(self):
        app = _make_app(authorizer=None)
        # Fail closed: the "anonymous" sentinel (no verified sub) never
        # matches a target user — the old carve-out let an unverified caller
        # access an arbitrary user's resources.
        with pytest.raises(ForbiddenError):
            require_self_access(app, "user-2")


# ---------------------------------------------------------------------------
# Context-based helpers
# ---------------------------------------------------------------------------


class TestContextBasedHelpers:
    def setup_method(self):
        clear_request_context()

    def teardown_method(self):
        clear_request_context()

    def test_get_user_id_from_context(self):
        set_request_context(RequestContext(user_id="ctx-user"))
        assert get_user_id_from_context() == "ctx-user"

    def test_get_user_id_from_context_default(self):
        assert get_user_id_from_context() == "anonymous"

    def test_get_tenant_id_from_context(self):
        set_request_context(RequestContext(tenant_id="ctx-tenant"))
        assert get_tenant_id_from_context() == "ctx-tenant"

    def test_get_tenant_id_from_context_default(self):
        assert get_tenant_id_from_context() == "default"


# ---------------------------------------------------------------------------
# Case conversion helpers
# ---------------------------------------------------------------------------


from shared_utilities.api_helpers import (  # noqa: E402
    _camel_to_snake_key,
    _snake_to_camel_key,
    to_camel_case_dict,
    to_snake_case_dict,
)


class TestSnakeToCamelKey:
    """Single-key conversion snake_case → camelCase."""

    def test_simple_two_words(self):
        assert _snake_to_camel_key("pipeline_id") == "pipelineId"

    def test_three_words(self):
        assert _snake_to_camel_key("state_machine_arn") == "stateMachineArn"

    def test_single_word_unchanged(self):
        assert _snake_to_camel_key("status") == "status"

    def test_empty_string_unchanged(self):
        assert _snake_to_camel_key("") == ""

    def test_already_camel_case_unchanged(self):
        # camelCase has no underscores, so the function returns it as-is.
        assert _snake_to_camel_key("pipelineId") == "pipelineId"

    def test_leading_underscore_preserved(self):
        # Reserved/internal keys survive round-trip.
        assert _snake_to_camel_key("_private") == "_private"
        assert _snake_to_camel_key("__meta") == "__meta"

    def test_trailing_underscore_handled(self):
        # Dangling underscore produces no tail, head kept.
        assert _snake_to_camel_key("trailing_") == "trailing"

    def test_consecutive_underscores_collapsed(self):
        assert _snake_to_camel_key("a__b") == "aB"


class TestCamelToSnakeKey:
    """Single-key conversion camelCase → snake_case."""

    def test_simple_two_words(self):
        assert _camel_to_snake_key("pipelineId") == "pipeline_id"

    def test_three_words(self):
        assert _camel_to_snake_key("stateMachineArn") == "state_machine_arn"

    def test_single_word_unchanged(self):
        assert _camel_to_snake_key("status") == "status"

    def test_empty_string_unchanged(self):
        assert _camel_to_snake_key("") == ""

    def test_already_snake_case_unchanged(self):
        # Fast-path: already snake_case passes through.
        assert _camel_to_snake_key("pipeline_id") == "pipeline_id"

    def test_pascal_case(self):
        assert _camel_to_snake_key("PascalCase") == "pascal_case"


class TestToCamelCaseDict:
    """Recursive snake_case → camelCase dict conversion."""

    def test_flat_dict(self):
        assert to_camel_case_dict({"pipeline_id": "abc", "status": "draft"}) == {
            "pipelineId": "abc",
            "status": "draft",
        }

    def test_nested_dict(self):
        src = {"configuration": {"execution_pattern": "lambda", "retry_policy": None}}
        expected = {"configuration": {"executionPattern": "lambda", "retryPolicy": None}}
        assert to_camel_case_dict(src) == expected

    def test_list_of_dicts(self):
        src = {"nodes": [{"instance_id": "n1"}, {"instance_id": "n2"}]}
        expected = {"nodes": [{"instanceId": "n1"}, {"instanceId": "n2"}]}
        assert to_camel_case_dict(src) == expected

    def test_deeply_nested(self):
        src = {
            "configuration": {
                "nodes": [
                    {
                        "instance_id": "n1",
                        "execution_pattern": "lambda",
                        "retry_policy": {"max_attempts": 3},
                    }
                ],
                "settings": {"auto_start": False, "max_concurrent_executions": 40},
            }
        }
        result = to_camel_case_dict(src)
        assert result["configuration"]["nodes"][0]["instanceId"] == "n1"
        assert result["configuration"]["nodes"][0]["executionPattern"] == "lambda"
        assert result["configuration"]["nodes"][0]["retryPolicy"]["maxAttempts"] == 3
        assert result["configuration"]["settings"]["autoStart"] is False
        assert result["configuration"]["settings"]["maxConcurrentExecutions"] == 40

    def test_scalar_values_preserved(self):
        # Non-dict/list scalars pass through unchanged.
        assert to_camel_case_dict("string") == "string"
        assert to_camel_case_dict(42) == 42
        assert to_camel_case_dict(None) is None
        assert to_camel_case_dict(True) is True

    def test_empty_dict_and_list(self):
        assert to_camel_case_dict({}) == {}
        assert to_camel_case_dict([]) == []

    def test_idempotent_on_camel(self):
        # Converting an already-camelCase payload twice is a no-op.
        once = to_camel_case_dict({"pipeline_id": "x"})
        twice = to_camel_case_dict(once)
        assert once == twice == {"pipelineId": "x"}

    def test_preserve_keys_subtree_untouched(self):
        # Values under a preserved key round-trip verbatim (opaque user
        # data keyed by manifest field names, e.g. node `configuration`).
        payload = {
            "pipeline_id": "p1",
            "configuration": {
                "asset_types": ["model"],
                "outputPurposes": ["thumbnail"],
                "nested_dict": {"snake_key": 1},
            },
        }
        result = to_camel_case_dict(payload, preserve_keys=frozenset({"configuration"}))
        assert result == {
            "pipelineId": "p1",
            "configuration": {
                "asset_types": ["model"],
                "outputPurposes": ["thumbnail"],
                "nested_dict": {"snake_key": 1},
            },
        }

    def test_preserve_keys_applies_at_any_depth(self):
        # `configuration` nested inside lists of nodes is also preserved,
        # while sibling envelope keys still convert.
        payload = {
            "nodes": [
                {
                    "instance_id": "n1",
                    "configuration": {"asset_types": ["audio"], "sample_rate": 48000},
                }
            ]
        }
        result = to_camel_case_dict(payload, preserve_keys=frozenset({"configuration"}))
        assert result == {
            "nodes": [
                {
                    "instanceId": "n1",
                    "configuration": {"asset_types": ["audio"], "sample_rate": 48000},
                }
            ]
        }

    def test_no_preserve_keys_converts_everything(self):
        # Without preserve_keys the behavior is unchanged (full conversion).
        payload = {"configuration": {"asset_types": ["model"]}}
        assert to_camel_case_dict(payload) == {"configuration": {"assetTypes": ["model"]}}


class TestToSnakeCaseDict:
    """Recursive camelCase → snake_case dict conversion."""

    def test_flat_dict(self):
        assert to_snake_case_dict({"pipelineId": "abc", "status": "draft"}) == {
            "pipeline_id": "abc",
            "status": "draft",
        }

    def test_nested_dict(self):
        src = {"configuration": {"executionPattern": "lambda", "retryPolicy": None}}
        expected = {"configuration": {"execution_pattern": "lambda", "retry_policy": None}}
        assert to_snake_case_dict(src) == expected

    def test_list_of_dicts(self):
        src = {"nodes": [{"instanceId": "n1"}, {"instanceId": "n2"}]}
        expected = {"nodes": [{"instance_id": "n1"}, {"instance_id": "n2"}]}
        assert to_snake_case_dict(src) == expected

    def test_round_trip_snake_camel_snake(self):
        original = {
            "pipeline_id": "p1",
            "configuration": {
                "nodes": [{"instance_id": "n1", "execution_pattern": "lambda"}],
                "settings": {"auto_start": False},
            },
        }
        camel = to_camel_case_dict(original)
        back = to_snake_case_dict(camel)
        assert back == original

    def test_idempotent_on_snake(self):
        src = {"pipeline_id": "x"}
        assert to_snake_case_dict(src) == src


class TestJsonResponseCamelConversion:
    """json_response converts snake_case dict keys to camelCase by default."""

    def test_dict_keys_converted(self):
        response = json_response({"pipeline_id": "abc", "state_machine_arn": None})
        body = json.loads(response.body)
        assert "pipelineId" in body["data"]
        assert "stateMachineArn" in body["data"]
        assert "pipeline_id" not in body["data"]

    def test_nested_dict_converted(self):
        response = json_response(
            {"configuration": {"nodes": [{"instance_id": "n1", "execution_pattern": "lambda"}]}}
        )
        body = json.loads(response.body)
        node = body["data"]["configuration"]["nodes"][0]
        assert node == {"instanceId": "n1", "executionPattern": "lambda"}

    def test_opt_out_preserves_keys(self):
        response = json_response({"pipeline_id": "abc"}, convert_case=False)
        body = json.loads(response.body)
        assert body["data"] == {"pipeline_id": "abc"}

    def test_preserve_keys_leaves_opaque_subtree(self):
        # Envelope keys convert, but the node `configuration` payload is
        # opaque user data and must round-trip verbatim.
        response = json_response(
            {
                "pipeline_id": "p1",
                "configuration": {
                    "nodes": [
                        {
                            "instance_id": "n1",
                            "configuration": {"asset_types": ["model"]},
                        }
                    ]
                },
            },
            preserve_keys=frozenset({"configuration"}),
        )
        body = json.loads(response.body)
        assert body["data"]["pipelineId"] == "p1"
        # Top-level `configuration` is preserved wholesale — including the
        # node envelope keys inside it.
        assert body["data"]["configuration"] == {
            "nodes": [{"instance_id": "n1", "configuration": {"asset_types": ["model"]}}]
        }

    def test_pydantic_model_uses_alias(self):
        # Pydantic models with alias_generator=to_camel already emit
        # camelCase via by_alias — the recursive converter must not
        # run on top of that.
        class M(BaseModel):
            pipeline_id: str = Field(..., alias="pipelineId")

            model_config = {"populate_by_name": True}

        response = json_response(M(pipelineId="p1"))
        body = json.loads(response.body)
        assert body["data"] == {"pipelineId": "p1"}


class TestPaginatedResponseCamelConversion:
    """paginated_response converts item dict keys to camelCase by default."""

    def test_items_converted(self):
        response = paginated_response(
            [{"pipeline_id": "p1", "state_machine_arn": None}],
            next_cursor="cursor",
            page_size=20,
        )
        body = json.loads(response.body)
        assert body["data"]["items"] == [{"pipelineId": "p1", "stateMachineArn": None}]

    def test_opt_out_preserves_keys(self):
        response = paginated_response([{"pipeline_id": "p1"}], page_size=20, convert_case=False)
        body = json.loads(response.body)
        assert body["data"]["items"] == [{"pipeline_id": "p1"}]
