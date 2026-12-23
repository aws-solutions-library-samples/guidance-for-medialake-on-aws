"""Unit tests for shared_utilities.permissions module."""

import pytest
from shared_utilities.permissions import (
    ACTIONS,
    ADMIN_ACTIONS,
    AUDIT_ACTIONS,
    COMMENT_ACTIONS,
    CONNECTOR_ACTIONS,
    CONTENT_ACTIONS,
    CRUD_ACTIONS,
    EXECUTION_ACTIONS,
    LIFECYCLE_ACTIONS,
    MEMBERSHIP_ACTIONS,
    MODEL_ACTIONS,
    NOTIFICATION_ACTIONS,
    PRIVACY_ACTIONS,
    PROVENANCE_ACTIONS,
    QUERY_ACTIONS,
    REGISTRATION_ACTIONS,
    RESOURCES,
    RETENTION_ACTIONS,
    REVIEW_ACTIONS,
    SPACE_ACTIONS,
    WILDCARD_ACTIONS,
    matches_resource,
    parse_permission,
)

# ---------------------------------------------------------------------------
# Action registry
# ---------------------------------------------------------------------------


class TestActionRegistry:
    def test_crud_actions(self) -> None:
        # ``edit`` gates in-place presentation/definition edits (assets:edit,
        # agents:edit, skills:edit) — separable from full ``update`` rights.
        assert {"create", "read", "list", "update", "delete", "edit"} == CRUD_ACTIONS

    def test_lifecycle_actions(self) -> None:
        # ``promote`` / ``rollback`` move a metadata-versioning alias — a curator
        # action distinct from write (metadata-versioning plan).
        # ``transition`` moves an identity's kind / lifecycle / verification state
        # Those fields are systemDefined, so the dedicated
        # transition routes are their only writers and ``entities:update`` must not
        # imply them.
        # action distinct from write (metadata-versioning plan). ``import``
        # materialises a template package release into the tenant.
        # ``deprecate`` is distinct from ``archive``: a deprecated schema major still
        # RESOLVES for mounts that already pin it, and that refusal to break existing pins is
        # the whole difference. It was absent until story 12.4 only because V1's route table
        # covered the deprecate route with a `schemas/*/*/deprecate` wildcard mapped to
        # ``schemas:update``.
        assert {
            "publish",
            "archive",
            "deprecate",
            "restore",
            # ``purge``: permanent deletion of what Trash kept (entities:purge).
            "purge",
            "promote",
            "rollback",
            "transition",
            "import",
        } == LIFECYCLE_ACTIONS

    def test_execution_actions(self) -> None:
        # ``deploy`` publishes an agent build/overlay to its runtime — distinct
        # from ``execute``/``invoke``, which run something already deployed.
        assert {"execute", "pause", "resume", "clone", "deploy"} == EXECUTION_ACTIONS

    def test_membership_actions(self) -> None:
        # ``link`` (entity relationships) and ``write`` (platform membership)
        # registered to make the seed/route grammar validatable.
        # ``attach`` binds a stored face template to an identity
        # (``entities.faces:attach``) — its own action because it is the only
        # capability that causes a biometric vector to persist, and a deployment
        # must be able to withhold it from principals that may edit an entity.
        assert {"add", "remove", "transfer", "link", "write", "attach"} == MEMBERSHIP_ACTIONS

    def test_admin_actions(self) -> None:
        # ``manage_metadata_grants`` is the delegable escalation-guard action for
        # mutating a permission set's ``metadata_grants``.
        assert {
            "manage",
            "configure",
            "invite",
            "suspend",
            "activate",
            "manage_metadata_grants",
        } == ADMIN_ACTIONS

    def test_content_actions(self) -> None:
        # ``tier`` moves bytes to another storage tier (assets:tier, Admin by default).
        assert {"download", "share", "transcode", "analyze", "tier"} == CONTENT_ACTIONS

    def test_connector_actions(self) -> None:
        # ``test`` / ``rotate`` (integration lifecycle).
        # ``ensure`` idempotently materialises an sfn-target registration for a
        # state machine already in-account (deploy worker path).
        # ``resolve`` exchanges an integration id for its secret ARN + status
        # (integrations.credentials:resolve) without granting ``read`` over whole
        # integration records.
        assert {
            "sync",
            "upgrade",
            "replay",
            "discard",
            "test",
            "rotate",
            "ensure",
            "resolve",
            "reveal",
            # ``read-range`` reads a span of a watched live source (service-only,
            # connectors.sources:read-range, held by media-service).
            "read-range",
            # ``restore_object`` copies an older object version back to current
            # through the connector Worker.
            "restore_object",
            # ``tier_object`` tags, restores or copies an object for storage tiering
            # through the connector Worker.
            "tier_object",
        } == CONNECTOR_ACTIONS

    def test_audit_actions(self) -> None:
        # read_logs reads raw execution log content, a distinct capability from
        # read because log lines can disclose payload detail that a status or
        # timing read never exposes. read_run_content reads another user's
        # recorded agent-run content, the same tier.
        # view_audit was retired with the activity rebuild; the activity routes
        # use read/list/export on the activity resource instead.
        assert {"export", "read_logs", "read_run_content"} == AUDIT_ACTIONS

    def test_review_actions(self) -> None:
        # Review-service verbs (NFR-S2): assign / decide / admin, and approve
        # for agent-run pauses (agents.actions:approve).
        assert {"assign", "decide", "admin", "approve"} == REVIEW_ACTIONS

    def test_comment_actions(self) -> None:
        # ``moderate`` gates deleting ANOTHER user's ad-hoc comment (asset-comments) — distinct from ``delete`` so an own-comment delete can be granted
        # without the power to remove other people's comments, and distinct from
        # ``admin``, which is the review service's verb and would over-grant.
        assert {"moderate"} == COMMENT_ACTIONS

    def test_notification_actions(self) -> None:
        # ``send`` writes into ANOTHER member's inbox; ``notifications:update`` is
        # own-inbox state every role holds, so it must not imply sending.
        assert {"send"} == NOTIFICATION_ACTIONS

    def test_wildcard_actions(self) -> None:
        assert {"*"} == WILDCARD_ACTIONS

    def test_actions_is_union_of_all_categories(self) -> None:
        expected = (
            CRUD_ACTIONS
            | LIFECYCLE_ACTIONS
            | EXECUTION_ACTIONS
            | MEMBERSHIP_ACTIONS
            | ADMIN_ACTIONS
            | CONTENT_ACTIONS
            | QUERY_ACTIONS
            | CONNECTOR_ACTIONS
            | AUDIT_ACTIONS
            | MODEL_ACTIONS
            | REVIEW_ACTIONS
            | PRIVACY_ACTIONS
            | RETENTION_ACTIONS
            | COMMENT_ACTIONS
            | NOTIFICATION_ACTIONS
            | PROVENANCE_ACTIONS
            | REGISTRATION_ACTIONS
            | SPACE_ACTIONS
            | WILDCARD_ACTIONS
        )
        assert expected == ACTIONS

    def test_registration_actions(self) -> None:
        # ``suppress_triggers`` lets an intake register an asset without starting
        # pipelines (asset versions). Its own verb so the grant is not implied
        # by ``pipelines:update``, which governs editing pipelines.
        assert {"suppress_triggers"} == REGISTRATION_ACTIONS

    def test_query_actions(self) -> None:
        # ``identify`` is its own verb: the pipeline principal
        # must be able to ask "who is this probe" without ``read`` on stored templates,
        # which would let a node ENUMERATE biometrics it has no reason to see.
        # ``scan`` (person-faces) asks for a one-off tenant-wide name-variant
        # scan; it only PROPOSES pairs for review, so it is narrower than a write.
        assert {"identify", "scan"} == QUERY_ACTIONS

    def test_privacy_actions(self) -> None:
        # ``redact`` clears a named field in place across every version of a segment
        # namespace — the one deliberate break in the segment plane's immutability
        # rule, reserved for the erasure worker. Not ``delete``:
        # no row is removed and no time range changes.
        assert {"redact"} == PRIVACY_ACTIONS

    def test_retention_actions(self) -> None:
        # ``hold`` places or releases a named hold on an asset; separate from ``delete``.
        assert {"hold"} == RETENTION_ACTIONS


# ---------------------------------------------------------------------------
# Resource hierarchy
# ---------------------------------------------------------------------------


class TestResourceHierarchy:
    def test_top_level_resources_present(self) -> None:
        top_level = {
            "assets",
            "collections",
            "teams",
            "pipelines",
            "auth",
            "connectors",
            "users",
            "permissions",
            "settings",
            "activity",
            "notifications",
            "uploads",
            "search",
            "dashboards",
            "entities",
            "schemas",
            "prompts",
            "reviews",
            "templates",
            "chat",
            "config",
        }
        assert top_level.issubset(RESOURCES)

    def test_assets_sub_resources(self) -> None:
        for sub in (
            "assets.versions",
            "assets.metadata",
            "assets.comments",
            "assets.representations",
            "assets.media-timeline",
        ):
            assert sub in RESOURCES

    def test_collections_sub_resources(self) -> None:
        for sub in (
            "collections.grants",
            "collections.items",
            "collections.rules",
            "collection-types",
        ):
            assert sub in RESOURCES

    def test_teams_sub_resources(self) -> None:
        for sub in ("teams.members", "teams.invitations", "teams.resources", "teams.quotas"):
            assert sub in RESOURCES

    def test_pipelines_sub_resources(self) -> None:
        for sub in (
            "pipelines.executions",
            "pipelines.dlq",
            "pipelines.circuits",
        ):
            assert sub in RESOURCES

    def test_auth_sub_resources(self) -> None:
        for sub in ("auth.idps", "auth.apikeys"):
            assert sub in RESOURCES

    def test_connectors_sub_resources(self) -> None:
        assert "connectors.operations" in RESOURCES
        assert "connectors.sources" in RESOURCES
        # ``connectors.dlq`` was retired with the per-connector DLQ routes: replay
        # authority now lives on ``platform.observability``, one surface for every
        # queue on the platform. A resource that authorizes no route is a lie.
        assert "connectors.dlq" not in RESOURCES

    def test_resource_count(self) -> None:
        """Verify the expected number of resources are registered."""
        # 6 top-level with subs + their subs + 15 flat = total
        assert len(RESOURCES) > 30


# ---------------------------------------------------------------------------
# parse_permission
# ---------------------------------------------------------------------------


class TestParsePermission:
    def test_simple_permission(self) -> None:
        assert parse_permission("assets:read") == ("assets", "read")

    def test_sub_resource_permission(self) -> None:
        assert parse_permission("teams.members:add") == ("teams.members", "add")

    def test_wildcard_action(self) -> None:
        assert parse_permission("assets:*") == ("assets", "*")

    def test_global_wildcard(self) -> None:
        assert parse_permission("*:*") == ("*", "*")

    def test_splits_on_first_colon_only(self) -> None:
        # Edge case: action containing a colon (shouldn't happen, but safe)
        assert parse_permission("res:act:extra") == ("res", "act:extra")

    def test_no_colon_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="missing ':' separator"):
            parse_permission("no-colon-here")

    def test_empty_string_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="missing ':' separator"):
            parse_permission("")


# ---------------------------------------------------------------------------
# matches_resource
# ---------------------------------------------------------------------------


class TestMatchesResource:
    # Exact match
    def test_exact_match(self) -> None:
        assert matches_resource("assets", "assets") is True

    def test_exact_match_sub_resource(self) -> None:
        assert matches_resource("teams.members", "teams.members") is True

    def test_exact_mismatch(self) -> None:
        assert matches_resource("assets", "teams") is False

    # Global wildcard
    def test_global_wildcard_matches_anything(self) -> None:
        assert matches_resource("*", "assets") is True
        assert matches_resource("*", "teams.members") is True
        assert matches_resource("*", "anything") is True

    # Hierarchy wildcard
    def test_hierarchy_wildcard_matches_prefix(self) -> None:
        assert matches_resource("teams.*", "teams") is True

    def test_hierarchy_wildcard_matches_sub_resource(self) -> None:
        assert matches_resource("teams.*", "teams.members") is True

    def test_hierarchy_wildcard_matches_deep_sub_resource(self) -> None:
        assert matches_resource("teams.*", "teams.members.nested") is True

    def test_hierarchy_wildcard_no_match_different_prefix(self) -> None:
        assert matches_resource("teams.*", "assets") is False

    def test_hierarchy_wildcard_no_partial_prefix_match(self) -> None:
        # "teams.*" should NOT match "teamsters"
        assert matches_resource("teams.*", "teamsters") is False

    # Non-wildcard non-match
    def test_non_wildcard_different_strings(self) -> None:
        assert matches_resource("assets", "collections") is False

    def test_sub_resource_does_not_match_parent(self) -> None:
        assert matches_resource("teams.members", "teams") is False
