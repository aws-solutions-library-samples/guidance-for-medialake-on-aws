"""Unit tests for variable management API routes."""

from __future__ import annotations

import json

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from pipelines.api.routes.manage_variables import (
    _stub_environments,
    _stub_variables,
    register_variable_routes,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_stubs():
    """Clear in-memory stub storage between tests."""
    _stub_variables.clear()
    _stub_environments.clear()
    yield
    _stub_variables.clear()
    _stub_environments.clear()


@pytest.fixture
def app() -> APIGatewayRestResolver:
    """Create a resolver with variable routes registered."""
    resolver = APIGatewayRestResolver()
    register_variable_routes(resolver)
    return resolver


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event for testing."""
    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": _extract_path_params(path),
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }
    return event


def _extract_path_params(path: str) -> dict | None:
    """Extract path parameters from a concrete path for route matching."""
    parts = path.strip("/").split("/")
    params = {}

    # /pipelines/{pipelineId}/...
    if len(parts) >= 2 and parts[0] == "pipelines":
        params["pipelineId"] = parts[1]

    # /pipelines/{pipelineId}/environments/{env}
    if len(parts) >= 4 and parts[2] == "environments":
        params["env"] = parts[3]

    return params if params else None


def _resolve(app: APIGatewayRestResolver, event: dict) -> dict:
    """Resolve an event through the app and return the parsed response."""
    response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body = response.get("body", "{}")
    parsed_body = json.loads(body) if isinstance(body, str) else body
    return {"statusCode": status_code, "body": parsed_body}


# ---------------------------------------------------------------------------
# GET /pipelines/{pipelineId}/variables
# ---------------------------------------------------------------------------


class TestGetVariables:
    def test_returns_empty_definitions_for_new_pipeline(self, app):
        event = _make_event("GET", "/pipelines/pipe-001/variables")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["pipeline_id"] == "pipe-001"
        assert result["body"]["definitions"] == []
        assert result["body"]["environments"] == {}

    def test_returns_definitions_after_update(self, app):
        # First, update variables
        put_event = _make_event(
            "PUT",
            "/pipelines/pipe-002/variables",
            body={
                "definitions": [
                    {"name": "api_url", "type": "string", "default": "https://example.com"},
                    {"name": "retries", "type": "number", "default": 3},
                ]
            },
        )
        _resolve(app, put_event)

        # Then, get them
        get_event = _make_event("GET", "/pipelines/pipe-002/variables")
        result = _resolve(app, get_event)

        assert result["statusCode"] == 200
        assert len(result["body"]["definitions"]) == 2
        assert result["body"]["definitions"][0]["name"] == "api_url"
        assert result["body"]["definitions"][0]["type"] == "string"
        assert result["body"]["definitions"][1]["name"] == "retries"
        assert result["body"]["definitions"][1]["type"] == "number"


# ---------------------------------------------------------------------------
# PUT /pipelines/{pipelineId}/variables
# ---------------------------------------------------------------------------


class TestUpdateVariables:
    def test_update_with_valid_definitions(self, app):
        event = _make_event(
            "PUT",
            "/pipelines/pipe-003/variables",
            body={
                "definitions": [
                    {
                        "name": "output_format",
                        "type": "string",
                        "default": "mp4",
                        "validations": {"enum": ["mp4", "avi", "mkv"]},
                    },
                ]
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["pipeline_id"] == "pipe-003"
        defs = result["body"]["definitions"]
        assert len(defs) == 1
        assert defs[0]["name"] == "output_format"
        assert defs[0]["validations"]["enum"] == ["mp4", "avi", "mkv"]

    def test_update_with_boolean_variable(self, app):
        event = _make_event(
            "PUT",
            "/pipelines/pipe-004/variables",
            body={
                "definitions": [
                    {"name": "verbose", "type": "boolean", "default": True},
                ]
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["definitions"][0]["default"] is True

    def test_update_replaces_existing_definitions(self, app):
        # Set initial definitions
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-005/variables",
                body={"definitions": [{"name": "old_var", "type": "string"}]},
            ),
        )

        # Replace with new definitions
        result = _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-005/variables",
                body={"definitions": [{"name": "new_var", "type": "number", "default": 42}]},
            ),
        )

        assert result["statusCode"] == 200
        assert len(result["body"]["definitions"]) == 1
        assert result["body"]["definitions"][0]["name"] == "new_var"


# ---------------------------------------------------------------------------
# GET /pipelines/{pipelineId}/environments
# ---------------------------------------------------------------------------


class TestListEnvironments:
    def test_returns_default_environments(self, app):
        event = _make_event("GET", "/pipelines/pipe-006/environments")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        envs = result["body"]["environments"]
        slugs = {e["slug"] for e in envs}
        assert {"development", "staging", "production"} == slugs

    def test_includes_overrides_when_set(self, app):
        # Set overrides for staging
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-007/environments/staging",
                body={"overrides": {"api_url": "https://staging.example.com"}},
            ),
        )

        result = _resolve(
            app,
            _make_event("GET", "/pipelines/pipe-007/environments"),
        )

        assert result["statusCode"] == 200
        staging = next(e for e in result["body"]["environments"] if e["slug"] == "staging")
        assert staging["overrides"]["api_url"] == "https://staging.example.com"


# ---------------------------------------------------------------------------
# PUT /pipelines/{pipelineId}/environments/{env}
# ---------------------------------------------------------------------------


class TestSetEnvironmentOverrides:
    def test_set_overrides_for_valid_environment(self, app):
        event = _make_event(
            "PUT",
            "/pipelines/pipe-008/environments/production",
            body={"overrides": {"api_url": "https://prod.example.com", "retries": 5}},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["environment"] == "production"
        assert result["body"]["overrides"]["api_url"] == "https://prod.example.com"

    def test_returns_404_for_unknown_environment(self, app):
        event = _make_event(
            "PUT",
            "/pipelines/pipe-009/environments/nonexistent",
            body={"overrides": {"key": "value"}},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 404
        assert result["body"]["error"] == "ENV_001"


# ---------------------------------------------------------------------------
# POST /pipelines/{pipelineId}/variables/resolve
# ---------------------------------------------------------------------------


class TestResolveVariables:
    def test_resolve_with_defaults(self, app):
        # Set up variable definitions
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-010/variables",
                body={
                    "definitions": [
                        {"name": "api_url", "type": "string", "default": "https://default.com"},
                        {"name": "retries", "type": "number", "default": 3},
                    ]
                },
            ),
        )

        # Resolve
        event = _make_event(
            "POST",
            "/pipelines/pipe-010/variables/resolve",
            body={"environment": "development"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        resolved = result["body"]["resolved"]
        assert len(resolved) == 2
        assert resolved[0]["name"] == "api_url"
        assert resolved[0]["resolved_value"] == "https://default.com"
        assert resolved[1]["name"] == "retries"
        assert resolved[1]["resolved_value"] == 3

    def test_resolve_with_runtime_overrides(self, app):
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-011/variables",
                body={
                    "definitions": [
                        {"name": "api_url", "type": "string", "default": "https://default.com"},
                    ]
                },
            ),
        )

        event = _make_event(
            "POST",
            "/pipelines/pipe-011/variables/resolve",
            body={
                "environment": "development",
                "runtime_overrides": {"api_url": "https://override.com"},
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        resolved = result["body"]["resolved"]
        assert resolved[0]["resolved_value"] == "https://override.com"

    def test_resolve_with_environment_overrides(self, app):
        # Set up definitions
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-012/variables",
                body={
                    "definitions": [
                        {"name": "api_url", "type": "string", "default": "https://default.com"},
                    ]
                },
            ),
        )

        # Set environment overrides
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-012/environments/staging",
                body={"overrides": {"api_url": "https://staging.example.com"}},
            ),
        )

        # Resolve for staging
        event = _make_event(
            "POST",
            "/pipelines/pipe-012/variables/resolve",
            body={"environment": "staging"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        resolved = result["body"]["resolved"]
        assert resolved[0]["resolved_value"] == "https://staging.example.com"

    def test_resolve_specific_variables(self, app):
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-013/variables",
                body={
                    "definitions": [
                        {"name": "var_a", "type": "string", "default": "a"},
                        {"name": "var_b", "type": "string", "default": "b"},
                        {"name": "var_c", "type": "string", "default": "c"},
                    ]
                },
            ),
        )

        event = _make_event(
            "POST",
            "/pipelines/pipe-013/variables/resolve",
            body={
                "environment": "development",
                "variable_names": ["var_a", "var_c"],
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        names = [r["name"] for r in result["body"]["resolved"]]
        assert names == ["var_a", "var_c"]

    def test_resolve_undefined_variable_returns_error(self, app):
        # No definitions set — resolve a non-existent variable
        event = _make_event(
            "POST",
            "/pipelines/pipe-014/variables/resolve",
            body={
                "environment": "development",
                "variable_names": ["missing_var"],
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert len(result["body"]["errors"]) == 1
        assert result["body"]["errors"][0]["error_code"] == "VAR_001"

    def test_resolve_runtime_override_takes_precedence(self, app):
        """Runtime override > pipeline env override > default (Req 2.3)."""
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-015/variables",
                body={
                    "definitions": [
                        {"name": "url", "type": "string", "default": "default"},
                    ]
                },
            ),
        )
        _resolve(
            app,
            _make_event(
                "PUT",
                "/pipelines/pipe-015/environments/staging",
                body={"overrides": {"url": "staging-env"}},
            ),
        )

        event = _make_event(
            "POST",
            "/pipelines/pipe-015/variables/resolve",
            body={
                "environment": "staging",
                "runtime_overrides": {"url": "runtime-value"},
            },
        )
        result = _resolve(app, event)

        assert result["body"]["resolved"][0]["resolved_value"] == "runtime-value"
