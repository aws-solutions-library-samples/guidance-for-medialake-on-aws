"""Integration tests for all 9 Nodes API route endpoints.

Tests each route function directly with mocked DynamoDB/OpenSearch dependencies.
Verifies response format, status codes, error codes, and camelCase serialization.

"""

from __future__ import annotations

from unittest.mock import patch

from botocore.exceptions import ClientError

from nodes.domain.models import (
    NodeDefinition,
    NodeVersion,
    ValidationResult,
)

# ---------------------------------------------------------------------------
# Fixtures — sample domain models
# ---------------------------------------------------------------------------


def _make_node_definition(**overrides) -> NodeDefinition:
    defaults = {
        "node_id": "image-resize",
        "category": "data_transformation",
        "title": "Image Resize",
        "description": "Resizes images",
        "icon": "resize-icon",
        "latest_version": "1.0.0",
        "deprecated": False,
        "deprecation_message": None,
        "execution_pattern": "lambda",
        "tags": ["image"],
        "updated_at": "2024-01-15T10:00:00Z",
    }
    defaults.update(overrides)
    return NodeDefinition(**defaults)


def _make_node_version(**overrides) -> NodeVersion:
    defaults = {
        "node_id": "image-resize",
        "version": "1.0.0",
        "runtime": "python3.13",
        "category": "data_transformation",
        "title": "Image Resize",
        "description": "Resizes images",
        "icon": "resize-icon",
        "execution_pattern": "lambda",
        "compute": {"type": "lambda", "profile": "API", "timeout_seconds": 30},
        "max_retries": 0,
        "artifact_path": "s3://bucket/image-resize/1.0.0.zip",
        "connections": {"inputs": [], "outputs": []},
        "parameters": [
            {"name": "width", "type": "number", "label": "Width", "integer": True, "default": 800}
        ],
        "config_schema": {"type": "object", "properties": {"width": {"type": "integer"}}},
        "iam_policy": None,
        "migration_from": None,
        "deprecated": False,
        "created_at": "2024-01-15T10:00:00Z",
    }
    defaults.update(overrides)
    return NodeVersion(**defaults)


def _conditional_check_error() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "exists"}},
        "PutItem",
    )


# ---------------------------------------------------------------------------
# 1. list_nodes
# ---------------------------------------------------------------------------


class TestListNodes:
    """GET /nodes"""

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_returns_paginated_camel_case(self, mock_gw) -> None:
        node = _make_node_definition()
        mock_gw.search_nodes.return_value = ([node], None)

        from nodes.api.routes.list_nodes import app

        # Build a minimal API Gateway event
        event = _api_event("GET", "/nodes")
        resp = app.resolve(event, None)

        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        items = body["data"]["items"]
        assert len(items) == 1
        assert items[0]["nodeId"] == "image-resize"
        assert items[0]["latestVersion"] == "1.0.0"
        # camelCase — no snake_case keys
        assert "node_id" not in items[0]
        assert "latest_version" not in items[0]

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_reads_the_api_wide_cursor_and_page_size_names(self, mock_gw) -> None:
        """`cursor` / `pageSize` are what every other list and the shared
        frontend pager use. The route only read `next_cursor` / `page_size`, so a
        client paging with `cursor=` got page one back forever (seen deployed)."""
        mock_gw.search_nodes.return_value = ([], None)

        from nodes.api.routes.list_nodes import app

        resp = app.resolve(
            _api_event("GET", "/nodes", query={"cursor": "abc", "pageSize": "25"}), None
        )
        assert resp["statusCode"] == 200
        kwargs = mock_gw.search_nodes.call_args.kwargs
        assert kwargs["next_cursor"] == "abc"
        assert kwargs["page_size"] == 25

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_legacy_next_cursor_and_page_size_still_work(self, mock_gw) -> None:
        mock_gw.search_nodes.return_value = ([], None)

        from nodes.api.routes.list_nodes import app

        app.resolve(
            _api_event("GET", "/nodes", query={"next_cursor": "xyz", "page_size": "10"}), None
        )
        kwargs = mock_gw.search_nodes.call_args.kwargs
        assert kwargs["next_cursor"] == "xyz"
        assert kwargs["page_size"] == 10

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_empty_list(self, mock_gw) -> None:
        mock_gw.search_nodes.return_value = ([], None)

        from nodes.api.routes.list_nodes import app

        resp = app.resolve(_api_event("GET", "/nodes"), None)
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        assert body["data"]["items"] == []


# ---------------------------------------------------------------------------
# 2. get_node
# ---------------------------------------------------------------------------


class TestGetNode:
    """GET /nodes/{nodeId}"""

    @patch("nodes.api.routes.get_node._repo")
    def test_returns_200_with_camel_case(self, mock_repo) -> None:
        node = _make_node_definition()
        version = _make_node_version()
        mock_repo.get_node.return_value = node
        mock_repo.get_version.return_value = version

        from nodes.api.routes.get_node import app

        resp = app.resolve(_api_event("GET", "/nodes/image-resize"), None)
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        assert body["data"]["nodeId"] == "image-resize"
        assert body["data"]["version"] == "1.0.0"
        assert body["data"]["configSchema"] == {
            "type": "object",
            "properties": {"width": {"type": "integer"}},
        }
        # camelCase check
        assert "node_id" not in body["data"]
        assert "config_schema" not in body["data"]

    @patch("nodes.api.routes.get_node._repo")
    def test_returns_404_when_node_missing(self, mock_repo) -> None:
        mock_repo.get_node.return_value = None

        from nodes.api.routes.get_node import app

        resp = app.resolve(_api_event("GET", "/nodes/nonexistent"), None)
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_001_NOT_FOUND"


# ---------------------------------------------------------------------------
# 3. list_node_versions
# ---------------------------------------------------------------------------


class TestListNodeVersions:
    """GET /nodes/{nodeId}/versions"""

    @patch("nodes.api.routes.list_node_versions._repo")
    def test_returns_200_with_versions(self, mock_repo) -> None:
        node = _make_node_definition()
        v1 = _make_node_version(version="1.0.0")
        v2 = _make_node_version(version="2.0.0")
        mock_repo.get_node.return_value = node
        mock_repo.list_versions.return_value = [v2, v1]

        from nodes.api.routes.list_node_versions import app

        resp = app.resolve(_api_event("GET", "/nodes/image-resize/versions"), None)
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        items = body["data"]["items"]
        assert len(items) == 2
        assert items[0]["version"] == "2.0.0"
        assert items[1]["version"] == "1.0.0"
        # camelCase
        assert "node_id" not in items[0]

    @patch("nodes.api.routes.list_node_versions._repo")
    def test_release_provenance_is_served_for_every_version(self, mock_repo) -> None:
        """the version-history surface renders released_at / notes / change_kind,
        so the response must carry them — without this it can only show a number."""
        mock_repo.get_node.return_value = _make_node_definition()
        version = _make_node_version(version="1.2.3")
        version.released_at = "2026-07-15T00:00:00Z"
        version.release_notes = "Fixes retries."
        version.change_kind = "fix"
        version.breaking = False
        mock_repo.list_versions.return_value = [version]

        from nodes.api.routes.list_node_versions import app

        resp = app.resolve(_api_event("GET", "/nodes/image-resize/versions"), None)
        item = _parse_body(resp)["data"]["items"][0]
        assert item["releasedAt"] == "2026-07-15T00:00:00Z"
        assert item["releaseNotes"] == "Fixes retries."
        assert item["changeKind"] == "fix"
        assert item["breaking"] is False

    @patch("nodes.api.routes.list_node_versions._repo")
    def test_node_level_deprecation_shows_on_every_listed_version(self, mock_repo) -> None:
        """Range resolution reads this list; it must see the same bit GET .../{v} shows."""
        node = _make_node_definition()
        node.deprecated = True
        node.deprecation_message = "use image-resize-v2"
        mock_repo.get_node.return_value = node
        mock_repo.list_versions.return_value = [_make_node_version(version="1.0.0")]

        from nodes.api.routes.list_node_versions import app

        resp = app.resolve(_api_event("GET", "/nodes/image-resize/versions"), None)
        items = _parse_body(resp)["data"]["items"]
        assert items[0]["deprecated"] is True
        assert items[0]["deprecationMessage"] == "use image-resize-v2"

    @patch("nodes.api.routes.list_node_versions._repo")
    def test_returns_404_when_node_missing(self, mock_repo) -> None:
        mock_repo.get_node.return_value = None

        from nodes.api.routes.list_node_versions import app

        resp = app.resolve(_api_event("GET", "/nodes/nonexistent/versions"), None)
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_001_NOT_FOUND"


# ---------------------------------------------------------------------------
# 4. get_node_version
# ---------------------------------------------------------------------------


class TestGetNodeVersion:
    """GET /nodes/{nodeId}/versions/{version}"""

    @patch("nodes.api.routes.get_node_version._repo")
    def test_returns_200(self, mock_repo) -> None:
        node = _make_node_definition()
        version = _make_node_version()
        mock_repo.get_node.return_value = node
        mock_repo.get_version.return_value = version

        from nodes.api.routes.get_node_version import app

        resp = app.resolve(_api_event("GET", "/nodes/image-resize/versions/1.0.0"), None)
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        assert body["data"]["nodeId"] == "image-resize"
        assert body["data"]["version"] == "1.0.0"

    @patch("nodes.api.routes.get_node_version._repo")
    def test_returns_404_when_node_missing(self, mock_repo) -> None:
        mock_repo.get_node.return_value = None

        from nodes.api.routes.get_node_version import app

        resp = app.resolve(_api_event("GET", "/nodes/nonexistent/versions/1.0.0"), None)
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_001_NOT_FOUND"

    @patch("nodes.api.routes.get_node_version._repo")
    def test_returns_404_when_version_missing(self, mock_repo) -> None:
        node = _make_node_definition()
        mock_repo.get_node.return_value = node
        mock_repo.get_version.return_value = None

        from nodes.api.routes.get_node_version import app

        resp = app.resolve(_api_event("GET", "/nodes/image-resize/versions/9.9.9"), None)
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_002_VERSION_NOT_FOUND"


# ---------------------------------------------------------------------------
# 5. validate_node_config
# ---------------------------------------------------------------------------


class TestValidateNodeConfig:
    """POST /nodes/{nodeId}/validate"""

    @patch("nodes.api.routes.validate_node_config.validate_config_against_schema")
    @patch("nodes.api.routes.validate_node_config._repo")
    def test_returns_200_valid(self, mock_repo, mock_validate) -> None:
        node = _make_node_definition()
        version = _make_node_version()
        mock_repo.get_node.return_value = node
        mock_repo.get_version.return_value = version
        mock_validate.return_value = ValidationResult(valid=True, errors=[])

        from nodes.api.routes.validate_node_config import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/image-resize/validate",
                body={"version": "1.0.0", "configuration": {"width": 800}},
            ),
            None,
        )
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        assert body["data"]["valid"] is True
        assert body["data"]["errors"] == []

    @patch("nodes.api.routes.validate_node_config._repo")
    def test_returns_404_when_node_missing(self, mock_repo) -> None:
        mock_repo.get_node.return_value = None

        from nodes.api.routes.validate_node_config import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/nonexistent/validate",
                body={"version": "1.0.0", "configuration": {}},
            ),
            None,
        )
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_001_NOT_FOUND"

    @patch("nodes.api.routes.validate_node_config._repo")
    def test_returns_404_when_version_missing(self, mock_repo) -> None:
        node = _make_node_definition()
        mock_repo.get_node.return_value = node
        mock_repo.get_version.return_value = None

        from nodes.api.routes.validate_node_config import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/image-resize/validate",
                body={"version": "9.9.9", "configuration": {}},
            ),
            None,
        )
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_002_VERSION_NOT_FOUND"


# ---------------------------------------------------------------------------
# 6. create_node
# ---------------------------------------------------------------------------


class TestCreateNode:
    """POST /nodes"""

    @patch("nodes.api.routes.create_node.publish_event")
    @patch("nodes.api.routes.create_node._gateway")
    @patch("nodes.api.routes.create_node._repo")
    @patch("nodes.api.routes.create_node.get_current_context")
    def test_returns_201_for_admin(self, mock_ctx, mock_repo, mock_gw, mock_pub) -> None:
        mock_ctx.return_value = _admin_context()
        definition = _make_node_definition()
        mock_repo.create_node.return_value = definition

        from nodes.api.routes.create_node import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes",
                body={
                    "node_id": "image-resize",
                    "version": "1.0.0",
                    "category": "data_transformation",
                    "title": "Image Resize",
                    "execution_pattern": "lambda",
                    "parameters": [],
                },
            ),
            None,
        )
        assert resp["statusCode"] == 201
        body = _parse_body(resp)
        assert body["data"]["nodeId"] == "image-resize"
        # camelCase
        assert "node_id" not in body["data"]
        # The audit worker dead-letters an event with no tenant; the dataclass
        # default "" would block publish_event's context fill-in.
        assert mock_pub.call_args.args[0].tenant_id == "t-123"

    @patch("nodes.api.routes.create_node.get_current_context")
    def test_returns_403_for_non_admin(self, mock_ctx) -> None:
        mock_ctx.return_value = _non_admin_context()

        from nodes.api.routes.create_node import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes",
                body={
                    "node_id": "image-resize",
                    "version": "1.0.0",
                    "category": "data_transformation",
                    "title": "Image Resize",
                    "execution_pattern": "lambda",
                    "parameters": [],
                },
            ),
            None,
        )
        assert resp["statusCode"] == 403
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_009_ADMIN_REQUIRED"

    @patch("nodes.api.routes.create_node._repo")
    @patch("nodes.api.routes.create_node.get_current_context")
    def test_returns_409_when_node_exists(self, mock_ctx, mock_repo) -> None:
        mock_ctx.return_value = _admin_context()
        mock_repo.create_node.side_effect = _conditional_check_error()

        from nodes.api.routes.create_node import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes",
                body={
                    "node_id": "image-resize",
                    "version": "1.0.0",
                    "category": "data_transformation",
                    "title": "Image Resize",
                    "execution_pattern": "lambda",
                    "parameters": [],
                },
            ),
            None,
        )
        assert resp["statusCode"] == 409
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_007_ALREADY_EXISTS"


# ---------------------------------------------------------------------------
# 7. update_node
# ---------------------------------------------------------------------------


class TestUpdateNode:
    """PATCH /nodes/{nodeId}"""

    @patch("nodes.api.routes.update_node.publish_event")
    @patch("nodes.api.routes.update_node._gateway")
    @patch("nodes.api.routes.update_node._repo")
    @patch("nodes.api.routes.update_node.get_current_context")
    def test_returns_200_for_admin(self, mock_ctx, mock_repo, mock_gw, mock_pub) -> None:
        mock_ctx.return_value = _admin_context()
        updated = _make_node_definition(title="Updated Title")
        mock_repo.update_node.return_value = updated

        from nodes.api.routes.update_node import app

        resp = app.resolve(
            _api_event(
                "PATCH",
                "/nodes/image-resize",
                body={"title": "Updated Title"},
            ),
            None,
        )
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        assert body["data"]["title"] == "Updated Title"
        assert body["data"]["nodeId"] == "image-resize"
        assert mock_pub.call_args.args[0].tenant_id == "t-123"

    @patch("nodes.api.routes.update_node.get_current_context")
    def test_returns_403_for_non_admin(self, mock_ctx) -> None:
        mock_ctx.return_value = _non_admin_context()

        from nodes.api.routes.update_node import app

        resp = app.resolve(
            _api_event(
                "PATCH",
                "/nodes/image-resize",
                body={"title": "Updated"},
            ),
            None,
        )
        assert resp["statusCode"] == 403
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_009_ADMIN_REQUIRED"

    @patch("nodes.api.routes.update_node._repo")
    @patch("nodes.api.routes.update_node.get_current_context")
    def test_returns_404_when_node_missing(self, mock_ctx, mock_repo) -> None:
        mock_ctx.return_value = _admin_context()
        mock_repo.update_node.return_value = None

        from nodes.api.routes.update_node import app

        resp = app.resolve(
            _api_event(
                "PATCH",
                "/nodes/nonexistent",
                body={"title": "Updated"},
            ),
            None,
        )
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_001_NOT_FOUND"


# ---------------------------------------------------------------------------
# 8. create_node_version
# ---------------------------------------------------------------------------


class TestCreateNodeVersion:
    """POST /nodes/{nodeId}/versions"""

    @patch("nodes.api.routes.create_node_version.publish_event")
    @patch("nodes.api.routes.create_node_version._gateway")
    @patch("nodes.api.routes.create_node_version._repo")
    @patch("nodes.api.routes.create_node_version.get_current_context")
    def test_returns_201_for_admin(self, mock_ctx, mock_repo, mock_gw, mock_pub) -> None:
        mock_ctx.return_value = _admin_context()
        node = _make_node_definition()
        version = _make_node_version(version="2.0.0")
        mock_repo.get_node.return_value = node
        mock_repo.create_version.return_value = version

        from nodes.api.routes.create_node_version import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/image-resize/versions",
                body={
                    "version": "2.0.0",
                    "execution_pattern": "lambda",
                    "parameters": [],
                    "promote": False,
                },
            ),
            None,
        )
        assert resp["statusCode"] == 201
        body = _parse_body(resp)
        assert body["data"]["version"] == "2.0.0"
        assert body["data"]["nodeId"] == "image-resize"
        # camelCase
        assert "node_id" not in body["data"]
        assert mock_pub.call_args.args[0].tenant_id == "t-123"

    @patch("nodes.api.routes.create_node_version.get_current_context")
    def test_returns_403_for_non_admin(self, mock_ctx) -> None:
        mock_ctx.return_value = _non_admin_context()

        from nodes.api.routes.create_node_version import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/image-resize/versions",
                body={
                    "version": "2.0.0",
                    "execution_pattern": "lambda",
                    "parameters": [],
                },
            ),
            None,
        )
        assert resp["statusCode"] == 403
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_009_ADMIN_REQUIRED"

    @patch("nodes.api.routes.create_node_version._repo")
    @patch("nodes.api.routes.create_node_version.get_current_context")
    def test_returns_404_when_node_missing(self, mock_ctx, mock_repo) -> None:
        mock_ctx.return_value = _admin_context()
        mock_repo.get_node.return_value = None

        from nodes.api.routes.create_node_version import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/nonexistent/versions",
                body={
                    "version": "2.0.0",
                    "execution_pattern": "lambda",
                    "parameters": [],
                },
            ),
            None,
        )
        assert resp["statusCode"] == 404
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_001_NOT_FOUND"

    @patch("nodes.api.routes.create_node_version._repo")
    @patch("nodes.api.routes.create_node_version.get_current_context")
    def test_returns_409_when_version_exists(self, mock_ctx, mock_repo) -> None:
        mock_ctx.return_value = _admin_context()
        node = _make_node_definition()
        mock_repo.get_node.return_value = node
        mock_repo.create_version.side_effect = _conditional_check_error()

        from nodes.api.routes.create_node_version import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/image-resize/versions",
                body={
                    "version": "1.0.0",
                    "execution_pattern": "lambda",
                    "parameters": [],
                },
            ),
            None,
        )
        assert resp["statusCode"] == 409
        body = _parse_body(resp)
        assert body["error"]["code"] == "NODE_008_VERSION_EXISTS"


# ---------------------------------------------------------------------------
# 9. check_updates
# ---------------------------------------------------------------------------


class TestCheckUpdates:
    """POST /nodes/check-updates"""

    @patch("nodes.api.routes.check_updates._repo")
    def test_returns_outdated_nodes(self, mock_repo) -> None:
        node = _make_node_definition(latest_version="2.0.0")
        mock_repo.get_node.return_value = node

        from nodes.api.routes.check_updates import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/check-updates",
                body={"nodes": [{"node_id": "image-resize", "version": "1.0.0"}]},
            ),
            None,
        )
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        items = body["data"]["items"]
        assert len(items) == 1
        assert items[0]["nodeId"] == "image-resize"
        assert items[0]["currentVersion"] == "1.0.0"
        assert items[0]["latestVersion"] == "2.0.0"
        assert items[0]["hasBreakingChanges"] is True
        # camelCase
        assert "node_id" not in items[0]
        assert "current_version" not in items[0]

    @patch("nodes.api.routes.check_updates._repo")
    def test_returns_empty_when_up_to_date(self, mock_repo) -> None:
        node = _make_node_definition(latest_version="1.0.0")
        mock_repo.get_node.return_value = node

        from nodes.api.routes.check_updates import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/check-updates",
                body={"nodes": [{"node_id": "image-resize", "version": "1.0.0"}]},
            ),
            None,
        )
        assert resp["statusCode"] == 200
        body = _parse_body(resp)
        items = body["data"]["items"]
        assert len(items) == 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

import json


def _api_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    query: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event for the resolver."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": _extract_path_params(path),
        "queryStringParameters": query or {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _extract_path_params(path: str) -> dict | None:
    """Extract path parameters from a concrete path for the resolver."""
    parts = path.strip("/").split("/")
    params = {}
    # /nodes/{nodeId}
    if len(parts) >= 2 and parts[0] == "nodes":
        if parts[1] != "check-updates":
            params["node_id"] = parts[1]
    # /nodes/{nodeId}/versions/{version}
    if len(parts) >= 4 and parts[2] == "versions":
        params["version"] = parts[3]
    return params or None


def _parse_body(resp: dict) -> dict:
    """Parse the JSON body from a Lambda proxy response."""
    return json.loads(resp["body"])


def _admin_context():
    """Platform node manager: catalog writes gate on ``platform.nodes:manage``,
    not on the tenant ``is_admin`` summary."""
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        is_admin=True,
        tenant_id="t-123",
        user_id="u-admin",
        permissions=["platform.nodes:manage"],
    )


def _non_admin_context():
    """Create a mock non-admin RequestContext."""
    from shared_utilities.request_context import RequestContext

    return RequestContext(is_admin=False, tenant_id="t-123", user_id="u-user")
