"""Property-based tests for admin enforcement on mutation endpoints.

Admin enforcement on mutation endpoints — For any non-admin
context and any mutation endpoint, the API returns 403 with code
NODE_009_ADMIN_REQUIRED. The 403 is returned BEFORE any DynamoDB/OpenSearch
operations (those mocks are never called).

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.request_context import RequestContext

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Strategy: generate a non-admin RequestContext (is_admin always False)
_non_admin_context = st.builds(
    RequestContext,
    tenant_id=st.just("tenant-test"),
    user_id=st.text(
        min_size=1,
        max_size=20,
        alphabet="abcdefghijklmnopqrstuvwxyz0123456789",
    ),
    email=st.just("user@example.com"),
    is_admin=st.just(False),
)

# Strategy: generate a random node_id (kebab-case)
_node_id = st.from_regex(r"[a-z][a-z0-9-]{0,14}[a-z0-9]", fullmatch=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assert_403_admin_required(response):
    """Assert the response is a 403 with NODE_009_ADMIN_REQUIRED."""
    assert response.status_code == 403, f"Expected 403, got {response.status_code}"
    body = json.loads(response.body)
    assert body["error"]["code"] == "NODE_009_ADMIN_REQUIRED", (
        f"Expected error code NODE_009_ADMIN_REQUIRED, got {body['error']['code']}"
    )


# ---------------------------------------------------------------------------
# Admin enforcement on mutation endpoints
# ---------------------------------------------------------------------------


class TestAdminEnforcement:
    """For any non-admin context and any mutation endpoint (POST /nodes,
    PATCH /nodes/{nodeId}, POST /nodes/{nodeId}/versions), the API
    returns 403 with code NODE_009_ADMIN_REQUIRED BEFORE any DynamoDB or
    OpenSearch operations are performed.

    """

    @settings(max_examples=50, deadline=None)
    @given(ctx=_non_admin_context)
    def test_create_node_returns_403_for_non_admin(self, ctx: RequestContext):
        """

        POST /nodes returns 403 for non-admin users before any
        DynamoDB/OpenSearch operations.
        """
        import api.routes.create_node as route_mod

        mock_repo = MagicMock()
        mock_gateway = MagicMock()
        mock_publish = MagicMock()

        with (
            patch.object(route_mod, "get_current_context", return_value=ctx),
            patch.object(route_mod, "_repo", mock_repo),
            patch.object(route_mod, "_gateway", mock_gateway),
            patch.object(route_mod, "publish_event", mock_publish),
        ):
            response = route_mod.create_node()

        _assert_403_admin_required(response)

        # Property: DynamoDB and OpenSearch are NEVER called
        mock_repo.create_node.assert_not_called()
        mock_gateway.index_node.assert_not_called()
        mock_publish.assert_not_called()

    @settings(max_examples=50, deadline=None)
    @given(ctx=_non_admin_context, node_id=_node_id)
    def test_update_node_returns_403_for_non_admin(self, ctx: RequestContext, node_id: str):
        """

        PATCH /nodes/{nodeId} returns 403 for non-admin users before
        any DynamoDB/OpenSearch operations.
        """
        import api.routes.update_node as route_mod

        mock_repo = MagicMock()
        mock_gateway = MagicMock()
        mock_publish = MagicMock()

        with (
            patch.object(route_mod, "get_current_context", return_value=ctx),
            patch.object(route_mod, "_repo", mock_repo),
            patch.object(route_mod, "_gateway", mock_gateway),
            patch.object(route_mod, "publish_event", mock_publish),
        ):
            response = route_mod.update_node(node_id)

        _assert_403_admin_required(response)

        # Property: DynamoDB and OpenSearch are NEVER called
        mock_repo.update_node.assert_not_called()
        mock_gateway.index_node.assert_not_called()
        mock_publish.assert_not_called()

    @settings(max_examples=50, deadline=None)
    @given(ctx=_non_admin_context, node_id=_node_id)
    def test_create_node_version_returns_403_for_non_admin(self, ctx: RequestContext, node_id: str):
        """

        POST /nodes/{nodeId}/versions returns 403 for non-admin users
        before any DynamoDB/OpenSearch operations.
        """
        import api.routes.create_node_version as route_mod

        mock_repo = MagicMock()
        mock_gateway = MagicMock()
        mock_publish = MagicMock()

        with (
            patch.object(route_mod, "get_current_context", return_value=ctx),
            patch.object(route_mod, "_repo", mock_repo),
            patch.object(route_mod, "_gateway", mock_gateway),
            patch.object(route_mod, "publish_event", mock_publish),
        ):
            response = route_mod.create_node_version(node_id)

        _assert_403_admin_required(response)

        # Property: DynamoDB and OpenSearch are NEVER called
        mock_repo.get_node.assert_not_called()
        mock_repo.create_version.assert_not_called()
        mock_gateway.index_node.assert_not_called()
        mock_publish.assert_not_called()
