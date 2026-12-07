"""Tests for permission evaluation logic in the custom authorizer handler."""

from handler import _evaluate_permission, _extract_method_and_path

# ============================================================================
# _evaluate_permission tests
# ============================================================================


class TestEvaluatePermission:
    """Verify _evaluate_permission covers all wildcard and match rules."""

    # --- Exact match ---

    def test_exact_match_grants_access(self):
        perms = {"assets:read", "teams:list"}
        assert _evaluate_permission(perms, "assets:read") is True

    def test_exact_match_denies_when_missing(self):
        perms = {"assets:read"}
        assert _evaluate_permission(perms, "assets:create") is False

    # --- Admin wildcard ---

    def test_admin_wildcard_grants_any_permission(self):
        perms = {"*:*"}
        assert _evaluate_permission(perms, "teams.members:add") is True

    def test_admin_wildcard_grants_flat_resource(self):
        perms = {"*:*"}
        assert _evaluate_permission(perms, "assets:delete") is True

    # --- Action wildcard ---

    def test_action_wildcard_grants_any_action_on_resource(self):
        perms = {"assets:*"}
        assert _evaluate_permission(perms, "assets:read") is True

    def test_action_wildcard_grants_create(self):
        perms = {"assets:*"}
        assert _evaluate_permission(perms, "assets:create") is True

    def test_action_wildcard_does_not_cross_sub_resource(self):
        """assets:* should NOT match assets.versions:read."""
        perms = {"assets:*"}
        assert _evaluate_permission(perms, "assets.versions:read") is False

    def test_sub_resource_action_wildcard(self):
        perms = {"teams.members:*"}
        assert _evaluate_permission(perms, "teams.members:add") is True

    def test_sub_resource_action_wildcard_does_not_match_parent(self):
        perms = {"teams.members:*"}
        assert _evaluate_permission(perms, "teams:read") is False

    # --- Resource hierarchy wildcard ---

    def test_hierarchy_wildcard_matches_sub_resource(self):
        """teams.*:* should match teams.members:add."""
        perms = {"teams.*:*"}
        assert _evaluate_permission(perms, "teams.members:add") is True

    def test_hierarchy_wildcard_matches_parent(self):
        """teams.*:* should also match teams:read (the prefix itself)."""
        perms = {"teams.*:*"}
        assert _evaluate_permission(perms, "teams:read") is True

    def test_hierarchy_wildcard_with_specific_action(self):
        """teams.*:add should match teams.members:add but not teams.members:remove."""
        perms = {"teams.*:add"}
        assert _evaluate_permission(perms, "teams.members:add") is True
        assert _evaluate_permission(perms, "teams.members:remove") is False

    def test_hierarchy_wildcard_does_not_match_unrelated(self):
        perms = {"teams.*:*"}
        assert _evaluate_permission(perms, "assets:read") is False

    # --- Empty permissions ---

    def test_empty_permissions_denies(self):
        perms: set[str] = set()
        assert _evaluate_permission(perms, "assets:read") is False

    # --- Malformed permission in user set ---

    def test_malformed_permission_in_set_is_skipped(self):
        """A permission without a colon in the user set should not crash."""
        perms = {"badperm", "assets:read"}
        assert _evaluate_permission(perms, "assets:read") is True

    def test_only_malformed_permissions_denies(self):
        perms = {"badperm", "anotherbad"}
        assert _evaluate_permission(perms, "assets:read") is False

    # --- Combined scenarios ---

    def test_multiple_permissions_one_matches(self):
        perms = {"teams:read", "teams.members:add", "assets:list"}
        assert _evaluate_permission(perms, "teams.members:add") is True

    def test_multiple_permissions_none_match(self):
        perms = {"teams:read", "assets:list"}
        assert _evaluate_permission(perms, "teams.members:add") is False


# ============================================================================
# _extract_method_and_path tests
# ============================================================================


class TestExtractMethodAndPath:
    """Verify _extract_method_and_path parses API Gateway method ARNs."""

    def test_standard_arn(self):
        arn = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/assets/123"
        method, path = _extract_method_and_path(arn)
        assert method == "GET"
        assert path == "assets/123"

    def test_post_with_sub_resource(self):
        arn = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/POST/teams/t-1/members"
        method, path = _extract_method_and_path(arn)
        assert method == "POST"
        assert path == "teams/t-1/members"

    def test_root_resource_no_path(self):
        arn = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/"
        method, path = _extract_method_and_path(arn)
        assert method == "GET"
        # Path after the method is empty string
        assert path == ""

    def test_method_only_no_resource(self):
        arn = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET"
        method, path = _extract_method_and_path(arn)
        assert method == "GET"
        assert path == ""

    def test_invalid_arn_returns_empty(self):
        method, path = _extract_method_and_path("not-an-arn")
        assert method == ""
        assert path == ""

    def test_deep_path(self):
        arn = (
            "arn:aws:execute-api:us-east-1:123456789012"
            ":api123/prod/POST/pipelines/p-1/dlq/d-1/replay"
        )
        method, path = _extract_method_and_path(arn)
        assert method == "POST"
        assert path == "pipelines/p-1/dlq/d-1/replay"

    def test_health_endpoint(self):
        arn = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/health"
        method, path = _extract_method_and_path(arn)
        assert method == "GET"
        assert path == "health"

    def test_me_endpoint(self):
        arn = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/PUT/me"
        method, path = _extract_method_and_path(arn)
        assert method == "PUT"
        assert path == "me"
