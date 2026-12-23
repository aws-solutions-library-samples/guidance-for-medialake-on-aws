"""Tests for route_permissions module."""

import pytest

from route_permissions import ROUTE_PERMISSIONS, get_required_permission


class TestRoutePermissionsTable:
    """Verify the ROUTE_PERMISSIONS table is well-formed."""

    def test_all_keys_are_method_path_tuples(self):
        for key in ROUTE_PERMISSIONS:
            assert isinstance(key, tuple)
            assert len(key) == 2
            method, path = key
            assert method in ("GET", "POST", "PUT", "DELETE", "PATCH")
            assert isinstance(path, str)

    def test_all_values_are_string_or_none(self):
        for key, value in ROUTE_PERMISSIONS.items():
            assert value is None or isinstance(value, str), f"Bad value for {key}: {value!r}"

    def test_none_routes_are_self_service_or_health(self):
        none_routes = {k for k, v in ROUTE_PERMISSIONS.items() if v is None}
        expected_none = {
            # Self-service /me routes — the resource IS the caller. Cedar
            # SelfAccessPolicyV2 scopes to the principal's own resource and the
            # handlers self-scope via ctx.user_id; no coarse capability applies.
            # (Kept in sync with the test_permissionless_routes_allowlist guardrail.)
            ("GET", "me"),
            ("PATCH", "me"),
            ("GET", "me/assistant-context"),  # the assistant's who-am-I; reads only the caller
            ("GET", "me/favorites"),
            ("POST", "me/favorites"),
            ("DELETE", "me/favorites/*/*"),
            ("GET", "me/recent-assets"),
            ("POST", "me/recent-assets"),
            ("DELETE", "me/recent-assets"),
            ("DELETE", "me/recent-assets/*"),
            ("GET", "me/settings"),
            ("PATCH", "me/settings"),
            ("GET", "me/tenants"),
            ("GET", "me/active-tenant"),
            ("PUT", "me/active-tenant"),
            ("GET", "me/account"),
            ("POST", "me/account/change-password"),
            # The member's own tenant's on/off settings: no tenant id in the route, the
            # handler answers for the ACTIVE tenant from the authorizer-built context.
            ("GET", "tenants/member-settings"),
            # Self-service search state (saved searches, history, preferences)
            # — same SelfAccessPolicyV2 shape; handlers scope to ctx.user_id.
            # Per-user, per-Space preference items; handlers scope to ctx.tenant_id and user.
            ("GET", "me/spaces/*/prefs"),
            ("GET", "me/spaces/*/prefs/*"),
            ("PUT", "me/spaces/*/prefs/*"),
            ("DELETE", "me/spaces/*/prefs/*"),
            ("GET", "me/saved-searches"),
            ("POST", "me/saved-searches"),
            ("DELETE", "me/saved-searches/*"),
            ("GET", "me/search/history"),
            ("POST", "me/search/history"),
            ("DELETE", "me/search/history"),
            ("DELETE", "me/search/history/*"),
            # Invitation accept — self-service via token; invitee is
            # not yet a member, handler validates the token + scopes to ctx.user_id.
            ("POST", "invitations/accept"),
            # The legacy per-user self-service /users/<id>/* routes
            # were REMOVED — /me/* is the sole self-service surface. The
            # tenant-ADMIN /users/* ops are capability-gated (users:*), not None.
            # Config onboarding — reads open to any authed user; writes gated
            # in-code to platform admins (see route table comment).
            ("GET", "config/onboarding"),
            ("PATCH", "config/onboarding"),
            ("POST", "config/onboarding/reset"),
            # Caller-tenant onboarding policy: read by every shell on load.
            ("GET", "config/onboarding/tenant"),
            # Caller-tenant feature policy (library flags, cost confirmation; R9.2):
            # a flag is for the tenant's users, so every user may read it.
            ("GET", "config/policy"),
            # Tenant-default catalog write — gated in-code on
            # platform.config:update; config:update (every tenant admin) is not enough.
            ("PATCH", "config/system"),
            # Release flags: OFREP read for every caller; the admin list and write
            # are gated in-code on platform.config:update.
            ("POST", "config/ofrep/v1/evaluate/flags"),
            ("GET", "config/release-flags"),
            ("PATCH", "config/release-flags"),
            # Media session — self-service, strictly tenant-scoped in-handler
            # (mints the caller's OWN tenant CloudFront cookies / signed URL only).
            ("POST", "media/access-session"),
            # Sign-out: expires the caller's own media cookies; carries no grant.
            ("DELETE", "media/access-session"),
            ("POST", "media/sign-url"),
            # Notifications — per-recipient self-service. Delivered only to the
            # recipient (router persists to recipient_user_id) and every handler
            # self-scopes to ctx.user_id, so seeing / acking / dismissing your
            # OWN notifications needs no capability (same shape as /me/*).
            # POST notifications/send (send to OTHERS) + subscription management
            # stay capability-gated. There is deliberately no ("PUT",
            # "notifications/*") — nothing serves PUT (read is @app.patch,
            # dismiss is @app.delete) and no client calls it,
            # so a None entry would pre-authorize a route nobody serves. See
            # test_put_notifications_is_not_a_route_at_all below.
            ("GET", "notifications"),
            ("GET", "notifications/unread-count"),
            ("GET", "notifications/summary"),
            ("GET", "notifications/preferences"),
            ("PATCH", "notifications/preferences"),
            ("PATCH", "notifications/*/read"),
            ("PATCH", "notifications/read-all"),
            ("DELETE", "notifications"),
            ("DELETE", "notifications/*"),
        }
        assert none_routes == expected_none
        # No pipelines route is permissionless any more: every service-facing
        # lookup is a public, capability-gated route.
        assert not {r for r in none_routes if r[1].startswith("pipelines/")}

    def test_node_run_verification_is_a_public_pipelines_read(self):
        assert (
            get_required_permission("GET", "pipelines/node-runs/nr-1/verification")
            == "pipelines:read"
        )
        assert (
            get_required_permission("GET", "pipelines/internal/node-runs/nr-1/verification")
            == "NOT_FOUND"
        )

    def test_prompt_reference_lookup_is_a_public_pipelines_read(self):
        """No internal API surface: the Prompt Service's archive check reaches the
        pipelines domain through the same ``pipelines:read`` gate as a user."""
        assert (
            get_required_permission("GET", "pipelines/prompt-references/01HXYZ") == "pipelines:read"
        )
        assert (
            get_required_permission("GET", "pipelines/internal/prompt-references/x") == "NOT_FOUND"
        )

    def test_table_has_expected_route_count(self):
        # Sanity check — the table should have a reasonable number of routes
        assert len(ROUTE_PERMISSIONS) > 60

    def test_agents_routes_have_permissions(self):
        """Every agents route the authorizer evaluates has a
        permission (the three AWS_IAM routes are the only permission-less
        ones). Spot-check the permission groups."""
        assert get_required_permission("GET", "agents") == "agents:read"
        assert get_required_permission("POST", "agents") == "agents:create"
        assert get_required_permission("PATCH", "agents/a1") == "agents:edit"
        assert get_required_permission("DELETE", "agents/a1") == "agents:delete"
        assert get_required_permission("POST", "agents/a1/versions") == "agents:edit"
        assert get_required_permission("PUT", "agents/a1/default-version") == "agents:edit"
        # Chat / sessions / runs / interrupts / decisions → agents:invoke.
        assert get_required_permission("POST", "agents/sessions") == "agents:invoke"
        assert get_required_permission("GET", "agents/sessions/s1/messages") == "agents:invoke"
        assert get_required_permission("PUT", "agents/sessions/s1/model") == "agents:invoke"
        assert get_required_permission("POST", "agents/runs") == "agents:invoke"
        assert get_required_permission("GET", "agents/runs") == "agents:invoke"
        assert get_required_permission("POST", "agents/runs/r1/input") == "agents:invoke"
        assert get_required_permission("POST", "agents/runs/r1/cancel") == "agents:invoke"
        assert (
            get_required_permission("GET", "agents/runs/r1/steps/s1/documents") == "agents:invoke"
        )
        assert get_required_permission("POST", "agents/runs/r1/client-timings") == "agents:invoke"
        assert get_required_permission("GET", "agents/interrupts/i1") == "agents:invoke"
        assert get_required_permission("POST", "agents/actions/a1/decision") == "agents:invoke"
        # Skills and model profiles.
        assert get_required_permission("POST", "agents/skills") == "skills:create"
        assert get_required_permission("POST", "agents/skills/sk1/versions") == "skills:edit"
        assert get_required_permission("POST", "agents/models") == "platform.agents:manage"
        # Cost reads.
        assert get_required_permission("GET", "agents/cost") == "agents:read"
        assert get_required_permission("GET", "agents/a1/cost") == "agents:read"
        # The service routes carry dedicated service-only capabilities.
        assert get_required_permission("POST", "agents/runs/r1/context") == "agents.runs:write"
        assert get_required_permission("POST", "agents/runs/r1/events") == "agents.runs:write"
        assert get_required_permission("POST", "agents/tasks") == "agents.tasks:create"
        # The browser's own run reads are unchanged.
        assert get_required_permission("GET", "agents/runs/r1/events") == "agents:invoke"

    def test_removed_routes_absent(self):
        """The routes this change removes have no table entry, so they
        resolve to NOT_FOUND.

        Two-segment reads such as ``agents/selectable`` and ``agents/invocations/{id}``
        still match the ``agents/*`` agent-read wildcard by shape; nothing serves
        them, so the route-table coverage guardrail does not require them and the
        wildcard match is harmless. They are asserted separately below."""
        removed = [
            ("GET", "agents/sessions/s1/history"),
            ("POST", "agents/a1/actions"),
            ("POST", "agents/a1/invoke"),
            ("POST", "agents/invocations/i1/completion"),
            ("POST", "agents/tasks/t1/completion"),
            ("POST", "agents/a1/cost-facts"),
        ]
        for method, path in removed:
            assert get_required_permission(method, path) == "NOT_FOUND", f"{method} {path}"

    def test_the_invocation_reads_are_agents_read_decision_a(self):
        """Main's tiered invocation reads stay, backed by Fabric runs (2026-11-07)."""
        for path in ("agents/invocations/recent", "agents/a1/invocations", "agents/invocations/r1"):
            assert get_required_permission("GET", path) == "agents:read", path
        assert get_required_permission("GET", "agents/invocations/r1/verification") != (
            "agents:verify_run"
        )

    def test_removed_selectable_has_no_dedicated_entry(self):
        """``agents/selectable`` and the invocation reads no longer carry their
        own ``agents:read`` entry; they fall through to the ``agents/*`` wildcard.
        The absence of the dedicated keys is what this change removes."""
        assert ("GET", "agents/selectable") not in ROUTE_PERMISSIONS
        assert ("POST", "agents/*/actions") not in ROUTE_PERMISSIONS
        assert ("POST", "agents/*/invoke") not in ROUTE_PERMISSIONS
        assert ("POST", "agents/*/cost-facts") not in ROUTE_PERMISSIONS
        assert ("GET", "agents/sessions/*/history") not in ROUTE_PERMISSIONS


class TestGetRequiredPermission:
    """Verify the lookup helper."""

    # --- Exact matches ---

    def test_exact_match_collections_list(self):
        assert get_required_permission("GET", "collections") == "collections:list"

    def test_assets_are_not_listed_through_the_assets_api(self):
        """Listing goes through POST /search."""
        assert get_required_permission("GET", "assets") == "NOT_FOUND"

    def test_health_is_not_a_route_at_all(self):
        """``GET /health`` used to map to ``None`` — an affirmative permit with no
        capability check. No such API Gateway resource ever existed, so the entry
        granted nothing; it was a pre-authorized hole waiting for somebody to add
        the resource. Removed, so the lookup now fails closed.

        Platform health is served by authenticated, capability-gated routes under
        the observability surface. There is deliberately no open probe: an
        unauthenticated health endpoint is an unthrottled oracle, and one commit
        away from leaking topology.
        """
        assert get_required_permission("GET", "health") == "NOT_FOUND"

    def test_put_notifications_is_not_a_route_at_all(self):
        """``PUT /notifications/{id}`` used to map to ``None`` for the same reason
        ``GET /health`` did, and was worse: the notifications API is wired with
        ``ApiLambdaConstruct``'s ``/{proxy+}`` resource, which DOES attach PUT, so
        unlike ``/health`` the method really is deployed and the authorizer really
        was granting a capability-free permit on it.

        Nothing serves it — the service registers ``@app.patch`` for read,
        ``@app.delete`` for dismiss — and no client
        calls PUT, so the entry only ever pre-authorized a handler somebody might
        add later without passing back through this file. Removed, so the lookup
        fails closed.
        """
        assert get_required_permission("PUT", "notifications/abc-123") == "NOT_FOUND"

    def test_exact_match_me(self):
        assert get_required_permission("GET", "me") is None

    def test_exact_match_search_post(self):
        assert get_required_permission("POST", "search") == "search:read"

    # --- Single wildcard matches ---

    def test_single_wildcard_asset_read(self):
        assert get_required_permission("GET", "assets/abc-123") == "assets:read"

    def test_single_wildcard_asset_update(self):
        assert get_required_permission("PUT", "assets/some-id") == "assets:update"

    def test_single_wildcard_asset_trash(self):
        assert get_required_permission("POST", "assets/xyz/trash") == "assets:delete"

    # --- Asset identifiers and producer-owned sets ---

    def test_asset_identifiers_read_and_replace(self):
        assert get_required_permission("GET", "assets/a-1/identifiers") == "assets:read"
        assert get_required_permission("PUT", "assets/a-1/identifiers") == "assets:update"

    def test_identifier_lookup_is_a_read(self):
        # Literal middle segment: never mistaken for an asset id.
        assert get_required_permission("POST", "assets/identifiers/lookup") == "assets:read"

    def test_a_relationship_set_is_an_update_not_a_delete(self):
        assert get_required_permission("PUT", "assets/cut-1/relationship-sets") == "assets:update"
        # Nothing else rides it: a DELETE on the set path is unmapped and fails closed.
        assert get_required_permission("DELETE", "assets/cut-1/relationship-sets") == "NOT_FOUND"

    def test_single_wildcard_user_read(self):
        assert get_required_permission("GET", "users/user-42") == "users:read"

    # --- Sub-resource matches ---

    def test_sub_resource_team_members_list(self):
        assert get_required_permission("GET", "teams/t-1/members") == "teams.members:list"

    def test_sub_resource_team_members_add(self):
        assert get_required_permission("POST", "teams/t-1/members") == "teams.members:add"

    def test_sub_resource_team_members_remove(self):
        result = get_required_permission("DELETE", "teams/t-1/members/m-2")
        assert result == "teams.members:remove"

    def test_sub_resource_collection_items_list(self):
        result = get_required_permission("GET", "collections/c-1/items")
        assert result == "collections.items:list"

    def test_sub_resource_collection_item_commands(self):
        # Reorder and range replacement are PATCHes of one item; restore is a POST under it.
        assert get_required_permission("PATCH", "collections/c-1/items/ASSET%23a") == (
            "collections.items:add"
        )
        assert get_required_permission("POST", "collections/c-1/items/ASSET%23a/restore") == (
            "collections.items:add"
        )
        assert get_required_permission("POST", "collections/c-1/items") == "collections.items:add"
        assert get_required_permission("POST", "collections/c-1/items/remove") == (
            "collections.items:remove"
        )
        assert get_required_permission("GET", "collections/c-1/items/excluded") == (
            "collections.items:list"
        )

    def test_cover_routes(self):
        assert get_required_permission("PUT", "collections/c-1/cover/poster") == (
            "collections:update"
        )
        assert get_required_permission("DELETE", "collections/c-1/cover/banner") == (
            "collections:update"
        )
        assert get_required_permission("GET", "collections/c-1/cover/credits") == (
            "collections:read"
        )
        assert get_required_permission("GET", "collections/c-1/cover/square/image") == (
            "collections:read"
        )
        assert get_required_permission("GET", "collections/c-1/cover/square/image-url") == (
            "collections:read"
        )

    def test_favorites_routes(self):
        assert get_required_permission("GET", "collections/favorites") == "collections:list"
        assert get_required_permission("PUT", "collections/c-1/favorite") == "collections:read"
        assert get_required_permission("DELETE", "collections/c-1/favorite") == ("collections:read")

    def test_collections_by_item_is_a_literal_list_route(self):
        assert get_required_permission("GET", "collections/by-item") == "collections:list"

    def test_sub_resource_collection_grants_remove(self):
        result = get_required_permission("DELETE", "collections/c-1/grants/team/t-1")
        assert result == "collections.grants:remove"

    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "collections/c-1/grants", "collections.grants:list"),
            ("PUT", "collections/c-1/grants/user/u-1", "collections.grants:add"),
            ("DELETE", "collections/c-1/grants/team/t-1", "collections.grants:remove"),
            ("PUT", "collections/c-1/inheritance", "collections.grants:add"),
            ("PUT", "collections/c-1/owner", "collections:update"),
            ("GET", "collections/c-1/move-preview", "collections:update"),
            ("GET", "collections/shareable-principals", "collections.grants:add"),
            ("GET", "teams/t-1/admin-check", "teams:read"),
        ],
    )
    def test_grants_routes(self, method, path, permission):
        assert get_required_permission(method, path) == permission

    # --- Deep wildcard matches ---

    def test_deep_wildcard_prompt_label_write(self):
        result = get_required_permission("PUT", "prompts/p-1/labels/production")
        assert result == "prompts:publish"

    def test_version_deprecate_is_gone(self):
        """Prompts v3 removed deprecation."""
        assert get_required_permission("POST", "prompts/p-1/versions/3/deprecate") == "NOT_FOUND"

    # --- Not found ---

    def test_unknown_route_returns_not_found(self):
        assert get_required_permission("GET", "nonexistent") == "NOT_FOUND"

    def test_wrong_method_returns_not_found(self):
        assert get_required_permission("DELETE", "assets") == "NOT_FOUND"

    # --- Edge cases ---

    def test_leading_slash_stripped(self):
        assert get_required_permission("GET", "/collections") == "collections:list"

    def test_trailing_slash_stripped(self):
        assert get_required_permission("GET", "collections/") == "collections:list"

    def test_method_case_insensitive(self):
        assert get_required_permission("get", "collections") == "collections:list"

    def test_pipeline_execute(self):
        result = get_required_permission("POST", "pipelines/p-1/execute")
        assert result == "pipelines:execute"

    def test_pipeline_executions_list(self):
        result = get_required_permission("GET", "pipelines/p-1/executions")
        assert result == "pipelines.executions:list"

    def test_connector_sync(self):
        result = get_required_permission("POST", "connectors/c-1/sync")
        assert result == "connectors:sync"

    def test_connector_operations_list(self):
        result = get_required_permission("GET", "connectors/c-1/operations")
        assert result == "connectors.operations:list"

    def test_auth_idps_list(self):
        assert get_required_permission("GET", "auth/idps") == "auth.idps:list"

    def test_auth_idps_delete(self):
        result = get_required_permission("DELETE", "auth/idps/idp-1")
        assert result == "auth.idps:delete"

    def test_auth_api_keys_create(self):
        assert get_required_permission("POST", "auth/api-keys") == "auth.apikeys:create"

    def test_permissions_restore(self):
        result = get_required_permission("PUT", "permissions/ps-1/restore")
        assert result == "permissions:restore"

    def test_notifications_retry_is_not_a_route_at_all(self):
        """The retry route is gone and must stay gone.

        It republished a notification's stored ``event`` to the bus under the
        clicking user's identity with no allowlist — a confused deputy that let
        any bus publisher plant an arbitrary platform event for a victim to
        emit. The route, its table entry
        and the ``retry`` action kind were deleted. The lookup must fail CLOSED,
        so a future handler cannot be pre-authorized by a stale entry here.
        """
        assert get_required_permission("POST", "notifications/n-1/retry") == "NOT_FOUND"

    def test_notifications_dismiss_one(self):
        # Per-id dismiss — self-service.
        assert get_required_permission("DELETE", "notifications/n-1") is None

    def test_notifications_clear_all(self):
        # Collection-level Clear All (dismiss all) — self-service.
        assert get_required_permission("DELETE", "notifications") is None

    def test_notifications_list_and_read_are_self_service(self):
        # Any authenticated user can see and manage their OWN notifications.
        assert get_required_permission("GET", "notifications") is None
        assert get_required_permission("GET", "notifications/unread-count") is None
        assert get_required_permission("PATCH", "notifications/n-1/read") is None
        assert get_required_permission("PATCH", "notifications/read-all") is None

    def test_notifications_send_stays_gated(self):
        # Sending a notification to OTHERS is NOT self-service.
        assert get_required_permission("POST", "notifications/send") == "notifications:send"

    def test_activity_list(self):
        assert get_required_permission("GET", "activity") == "activity:list"

    def test_activity_read(self):
        assert get_required_permission("GET", "activity/evt-1") == "activity:read"

    def test_activity_facets_is_a_list_capability(self):
        # Exact row: must not fall through to the `activity/*` read wildcard.
        assert get_required_permission("GET", "activity/facets") == "activity:list"

    def test_activity_export_is_its_own_verb(self):
        # Handing someone the list is not the same decision as handing them a
        # 50k-row file of it.
        assert get_required_permission("POST", "activity/export") == "activity:export"
        assert get_required_permission("GET", "activity/export/job-1") == "activity:export"

    def test_the_old_audit_mount_is_gone(self):
        assert get_required_permission("GET", "audit") == "NOT_FOUND"

    def test_config_read(self):
        assert get_required_permission("GET", "config") == "config:read"

    def test_config_update(self):
        assert get_required_permission("PUT", "config") == "config:update"

    def test_theme_policy_read_is_capability_gated(self):
        assert get_required_permission("GET", "config/theme-policy") == "config:read"

    def test_theme_policy_update_is_capability_gated(self):
        assert get_required_permission("PUT", "config/theme-policy") == "config:update"

    def test_theme_runtime_uses_dedicated_broadly_granted_capability(self):
        """The user-facing resolved theme read has its OWN capability.

        It is deliberately NOT permission-less (no fail-open exception) and
        deliberately NOT plain ``config:read`` (that stays admin-only): every
        role holds ``config.themes:read`` because the app shell resolves a
        theme on every page load, and it can still be revoked per role.
        """
        assert get_required_permission("GET", "config/theme-runtime") == "config.themes:read"

    def test_theme_runtime_capability_is_not_the_admin_config_capability(self):
        admin = get_required_permission("GET", "config/theme-policy")
        user = get_required_permission("GET", "config/theme-runtime")
        assert admin == "config:read"
        assert user != admin

    def test_theme_admin_routes_are_not_open(self):
        """Guard the admin/user split: no theme admin route may be None."""
        for method, path in (
            ("GET", "config/theme-policy"),
            ("PUT", "config/theme-policy"),
        ):
            assert get_required_permission(method, path) is not None, (
                f"{method} {path} must stay capability-gated — theme administration "
                "is not an open read."
            )

    def test_uploads_create(self):
        assert get_required_permission("POST", "uploads") == "uploads:create"

    def test_team_invitations_create(self):
        result = get_required_permission("POST", "teams/t-1/invitations")
        assert result == "teams.invitations:create"

    def test_team_quotas_read(self):
        result = get_required_permission("GET", "teams/t-1/quotas")
        assert result == "teams.quotas:read"

    def test_team_quotas_update(self):
        result = get_required_permission("PUT", "teams/t-1/quotas")
        assert result == "teams.quotas:update"


class TestTenantPlatformRoutes:
    """Tenant routes are gated on dotted platform.* scopes."""

    def test_list_tenants(self):
        assert get_required_permission("GET", "tenants") == "platform.tenants:read"

    def test_create_tenant(self):
        assert get_required_permission("POST", "tenants") == "platform.tenants:create"

    def test_get_tenant(self):
        assert get_required_permission("GET", "tenants/acme") == "platform.tenants:read"

    def test_get_tenant_summary(self):
        # The summary route was previously unmapped → the
        # fail-closed gate returned NOT_FOUND (DENY). It must resolve to the
        # tenant read scope so platform admins can reach it.
        result = get_required_permission("GET", "tenants/acme/summary")
        assert result == "platform.tenants:read"

    def test_get_tenant_display_is_not_on_the_platform_plane(self):
        # The display route (name + default flag + branding) is read by the ``/me``
        # switcher through the ``users-service`` identity. Mapping it to
        # ``platform.tenants:read`` — the obvious thing, since it is a tenant read —
        # would mean granting that service the authority to enumerate every tenant in
        # the installation and read each one's status, limits and feature flags, so a
        # chip could render a name. The dotted sub-capability reaches this route only.
        result = get_required_permission("GET", "tenants/acme/display")
        assert result == "tenants.display:read"

    def test_get_tenant_settings_has_its_own_narrow_capability(self):
        # Collections reads the tenant's settings through this route; it must not need
        # ``platform.tenants:read`` (status, limits, delegation) to do so.
        assert get_required_permission("GET", "tenants/acme/settings") == "tenants.settings:read"

    def test_the_batch_display_route_does_not_inherit_the_wildcard(self):
        # ``tenants/displays`` is two segments, exactly like ``tenants/{id}``. If the
        # matcher preferred the wildcard the batch route would silently sit on
        # ``platform.tenants:read`` — and the users-service, holding only the display
        # capability, would 403 on the batch and fall back to N per-id calls: correct
        # output, N times the latency, and nothing failing to explain it.
        result = get_required_permission("GET", "tenants/displays")
        assert result == "tenants.display:read"

    def test_member_settings_is_its_own_permissionless_entry_not_the_tenant_wildcard(self):
        # ``tenants/member-settings`` is two segments, exactly like ``tenants/{id}``. It must
        # resolve to its own ``None`` entry; falling through to ``tenants/*`` would put every
        # member's call on ``platform.tenants:read`` and 403 it.
        assert get_required_permission("GET", "tenants/member-settings") is None
        assert get_required_permission("GET", "tenants/acme") == "platform.tenants:read"
        # Only GET is open: no other method resolves to the permission-less entry.
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert get_required_permission(method, "tenants/member-settings") is not None

    def test_the_display_capability_reaches_nothing_else(self):
        # The other half of the narrowing: no OTHER tenants route may resolve to the
        # display capability, or the scoping above would be decorative.
        for method, path in (
            ("GET", "tenants"),
            ("GET", "tenants/acme"),
            ("GET", "tenants/acme/summary"),
            ("PATCH", "tenants/acme"),
            ("PATCH", "tenants/acme/branding"),
            ("DELETE", "tenants/acme"),
        ):
            assert get_required_permission(method, path) != "tenants.display:read", (
                f"{method} {path} resolves to the display capability; it must be "
                "reachable only by the display route"
            )

    def test_the_display_route_does_not_shadow_the_tenant_record(self):
        # `tenants/*/display` and `tenants/*` differ only in segment count, and a
        # matcher that preferred the wildcard would silently put the display route on
        # the platform plane (or the record on the display capability).
        assert get_required_permission("GET", "tenants/acme") == "platform.tenants:read"
        assert get_required_permission("GET", "tenants/display") == "platform.tenants:read"

    def test_update_tenant(self):
        assert get_required_permission("PATCH", "tenants/acme") == "platform.tenants:update"

    def test_delete_tenant(self):
        assert get_required_permission("DELETE", "tenants/acme") == "platform.tenants:delete"

    def test_redrive_tenant_erasure_needs_the_platform_delete_permission(self):
        result = get_required_permission("POST", "tenants/acme/erasure/redrive")
        assert result == "platform.tenants:delete"

    def test_deactivate_tenant(self):
        result = get_required_permission("POST", "tenants/acme/deactivate")
        assert result == "platform.tenants:update"

    def test_reactivate_tenant(self):
        result = get_required_permission("POST", "tenants/acme/reactivate")
        assert result == "platform.tenants:update"

    def test_update_limits(self):
        assert get_required_permission("PATCH", "tenants/acme/limits") == "platform.tenants:update"
        # The settings write (renamed from ``features``); the old path is no route at all.
        assert (
            get_required_permission("PATCH", "tenants/acme/settings") == "platform.tenants:update"
        )
        assert get_required_permission("PATCH", "tenants/acme/features") == "NOT_FOUND"

    def test_list_members(self):
        # Dual-path: membership is TENANT-scoped at the edge (a tenant
        # admin's *:* passes) + fenced to the caller's tenant in-handler.
        result = get_required_permission("GET", "tenants/acme/members")
        assert result == "members:read"

    def test_add_member_is_tenant_scoped_dual_path(self):
        # The edge maps the TENANT ``members:write`` scope so
        # both a platform admin (holds *:*) and a tenant admin (holds *:*) pass;
        # the handler's require_platform_or_tenant_admin fences a tenant admin to
        # their own tenant while letting a platform actor manage any tenant.
        # (Previously platform.members:write — platform-only.)
        result = get_required_permission("POST", "tenants/acme/members")
        assert result == "members:write"

    def test_update_member_role(self):
        result = get_required_permission("PATCH", "tenants/acme/members/u-1/role")
        assert result == "members:write"

    def test_remove_member(self):
        result = get_required_permission("DELETE", "tenants/acme/members/u-1")
        assert result == "members:write"

    def test_tenant_routes_not_found_before_were_now_mapped(self):
        # Regression: every tenant route now resolves to a concrete scope, not NOT_FOUND.
        for method, path in [
            ("POST", "tenants"),
            ("POST", "tenants/acme/members"),
            ("DELETE", "tenants/acme"),
            ("DELETE", "tenants/acme/members/u-1"),
            # The summary route is now mapped (was fail-closed DENY).
            ("GET", "tenants/acme/summary"),
        ]:
            assert get_required_permission(method, path) != "NOT_FOUND"

    def test_every_tenant_route_maps_to_platform_or_membership_scope(self):
        # AC #3: the /tenants/* config/lifecycle surface lives on the
        # platform plane. There is ONE deliberate exception — the
        # membership routes (/tenants/*/members*) are TENANT-scoped (``members:*``)
        # at the edge for the dual-path, with the in-handler
        # require_platform_or_tenant_admin fence providing the platform/own-tenant
        # split. No tenant route may map to None (all require SOME capability).
        #
        # The display route is the SECOND deliberate exception, and it is enumerated
        # here by exact path rather than by a pattern: the whole point of
        # ``tenants.display:read`` is that it reaches one route returning four
        # presentational fields, so a NEW route quietly adopting it — which a
        # ``startswith`` allowance would permit — is the failure this guards against.
        # Adding one must be a decision made here, in the invariant.
        display_exceptions = {
            ("GET", "tenants/*/display"): "tenants.display:read",
            ("GET", "tenants/displays"): "tenants.display:read",
            # The third, and enumerated the same way: the tenant's per-domain settings, read
            # by ``collections-service`` instead of the config table.
            ("GET", "tenants/*/settings"): "tenants.settings:read",
        }
        # The fourth, enumerated the same way and the only permission-less tenant route: the
        # signed-in member's read of their OWN tenant's on/off settings (no id in the route).
        permissionless_exceptions = {("GET", "tenants/member-settings")}

        tenant_routes = {
            (m, p): scope for (m, p), scope in ROUTE_PERMISSIONS.items() if p.startswith("tenants")
        }
        assert tenant_routes, "expected tenant routes in the table"
        for (method, path), scope in tenant_routes.items():
            if (method, path) in permissionless_exceptions:
                assert scope is None
                continue
            assert scope is not None, f"{method} {path} must require a permission"
            if (method, path) in display_exceptions:
                assert scope == display_exceptions[(method, path)], (
                    f"{method} {path} maps to {scope!r}, expected "
                    f"{display_exceptions[(method, path)]!r}"
                )
                continue
            # Membership (5.2) + invitations (5.9) are the deliberate TENANT-scoped
            # dual-path exceptions to the platform-plane rule.
            is_membership = "/members" in f"/{path}" or "/invitations" in f"/{path}"
            if is_membership:
                assert scope in ("members:read", "members:write"), (
                    f"{method} {path} maps to {scope!r}, expected a tenant members:* "
                    f"scope (member dual-path)"
                )
            else:
                assert scope.startswith("platform."), (
                    f"{method} {path} maps to {scope!r}, expected a platform.* scope. "
                    "If this is a new display-only surface, add it to "
                    "display_exceptions above deliberately rather than widening this."
                )


class TestEntityRelationshipRoutes:
    """Entity relationship routes resolve to the right scopes (entity-relationships)."""

    def test_create_relationship_requires_link(self):
        assert get_required_permission("POST", "entities/e-1/relationships") == "entities:link"

    def test_delete_relationship_requires_link(self):
        result = get_required_permission("DELETE", "entities/e-1/relationships/rel-1")
        assert result == "entities:link"

    def test_set_primary_asset_requires_update(self):
        result = get_required_permission("PUT", "entities/e-1/primary-asset")
        assert result == "entities:update"

    def test_list_relationships_requires_read(self):
        assert get_required_permission("GET", "entities/e-1/relationships") == "entities:read"

    def test_list_relationship_types_requires_read(self):
        # Explicit entry (also covered by the entities/* read wildcard).
        assert get_required_permission("GET", "entities/relationship-types") == "entities:read"

    def test_create_entity_still_requires_create(self):
        # Inline relationships[] ride on the create permission.
        assert get_required_permission("POST", "entities") == "entities:create"


class TestDelegationRouteMatching:
    """Regression for the delegation-capability route-matching bug.

    ``PUT tenants/<id>/delegation/<capability>`` must resolve to
    ``platform.tenants:update`` for EVERY capability value — including
    capability names that collide with a literal route segment used elsewhere
    in the table (``branding``, ``features``, ``limits``, ``connectors`` all
    appear as literals in other routes, e.g. ``tenants/*/branding``).

    The original heuristic matcher kept such a segment literal (because its
    value appeared somewhere in the table) and so failed to match the
    ``tenants/*/delegation/*`` pattern → NOT_FOUND → fail-closed DENY. The
    delegation console could therefore not set the posture for exactly the
    most important delegatable knobs. These tests would have caught that.
    """

    # The 12 tenant-configuration capabilities the delegation model knows
    # (mirrors backend/src/tenants/domain/delegation.py). The first four
    # collide with a literal route segment elsewhere in the table.
    ALL_CAPABILITIES = [
        "branding",  # collides with tenants/*/branding
        "features",  # the delegation capability name; no tenant route uses it since the rename
        "limits",  # collides with tenants/*/limits
        "connectors",  # collides with the connectors resource root
        "bucket_infrastructure",
        "capability_registry",
        "default_tenant_setting",
        "delegation_control",
        "onboarding_experience",
        "regions_satellites",
        "system_setup_walkthrough",
        "tenant_lifecycle",
    ]

    def test_put_delegation_resolves_for_every_capability(self):
        for cap in self.ALL_CAPABILITIES:
            result = get_required_permission("PUT", f"tenants/acme/delegation/{cap}")
            assert result == "platform.tenants:update", (
                f"PUT delegation/{cap} resolved to {result!r}; the two-wildcard "
                f"pattern tenants/*/delegation/* must match regardless of the "
                f"capability value."
            )

    def test_colliding_capability_names_are_not_denied(self):
        # The specific bug: these four returned NOT_FOUND before the fix.
        for cap in ("branding", "features", "limits", "connectors"):
            result = get_required_permission("PUT", f"tenants/acme/delegation/{cap}")
            assert result != "NOT_FOUND", (
                f"PUT delegation/{cap} must not fail-closed DENY just because "
                f"{cap!r} is a literal route segment elsewhere."
            )

    def test_get_delegation_list_still_reads(self):
        assert get_required_permission("GET", "tenants/acme/delegation") == "platform.tenants:read"

    def test_colliding_literal_route_still_works(self):
        # The fix must not break the literal routes whose segments collide.
        assert (
            get_required_permission("PATCH", "tenants/acme/branding") == "platform.tenants:update"
        )


class TestWildcardMatcher:
    """The segment-wise matcher: multi-wildcard support + specificity rules."""

    def test_two_wildcards_deep_route(self):
        # pipelines/*/executions/*/steps/*/logs needs wildcards in non-adjacent slots.
        assert get_required_permission("GET", "prompts/p-1/executions/e-9") == "prompts:read"
        assert get_required_permission("GET", "prompts/p-1/versions/1.2.0") == "prompts:read"

    def test_literal_beats_wildcard_at_same_length(self):
        # entities/types (0 wildcards) must beat entities/* (1 wildcard).
        assert get_required_permission("GET", "entities/types") == "entities:read"
        # And a genuine id still hits the wildcard.
        assert get_required_permission("GET", "entities/e-123") == "entities:read"

    def test_more_specific_subpath_beats_shallower_wildcard(self):
        # permissions/*/effective (specific) vs permissions/* (general) — same
        # method GET, different lengths, both plausible; the exact-length
        # /effective match wins and reads.
        assert get_required_permission("GET", "permissions/ps-1/effective") == "permissions:read"

    def test_assignment_remove_two_wildcards(self):
        assert (
            get_required_permission("DELETE", "permissions/ps-1/users/u-9")
            == "permissions.assignments:remove"
        )

    def test_me_subroutes_resolve_to_none_not_missing(self):
        # None (permission-less, self-scoped) must be distinguishable from
        # NOT_FOUND. The multi-segment /me routes must resolve to None.
        for path in ("me/tenants", "me/active-tenant", "me/settings", "me/favorites"):
            assert get_required_permission("GET", path) is None, path
        assert get_required_permission("DELETE", "me/favorites/a/b") is None

    def test_unknown_route_is_fail_closed_not_found(self):
        assert get_required_permission("GET", "totally/unknown/route") == "NOT_FOUND"
        assert get_required_permission("PUT", "assets") == "NOT_FOUND"  # no PUT assets

    def test_wrong_method_does_not_match_other_method_pattern(self):
        # PATCH permissions/* exists (update) but there is NO PUT permissions/*;
        # a PUT must not borrow the PATCH mapping.
        assert get_required_permission("PATCH", "permissions/ps-1") == "permissions:update"
        assert get_required_permission("PUT", "permissions/ps-1") == "NOT_FOUND"


class TestNoShadowedRoutes:
    """Table-wide invariant: no route pattern is silently shadowed.

    Every declared route pattern, when its wildcards are filled with a
    placeholder id, must resolve back to ITS OWN mapping — never get captured
    by a different same-length pattern. This guards against a future edit
    reintroducing a collision like the delegation bug.
    """

    def test_every_pattern_resolves_to_itself(self):
        placeholder = "PLACEHOLDER_ID_XYZ"
        failures = []
        for (method, pattern), expected in ROUTE_PERMISSIONS.items():
            # Fill wildcards with a value that cannot collide with any literal.
            concrete = "/".join(placeholder if seg == "*" else seg for seg in pattern.split("/"))
            resolved = get_required_permission(method, concrete)
            if resolved != expected:
                failures.append(
                    f"{method} {pattern} (as {concrete}) resolved to {resolved!r}, "
                    f"expected {expected!r}"
                )
        assert not failures, "shadowed/mis-resolved routes:\n" + "\n".join(failures)


class TestUserAdministrationRoutes:
    """User-administration route mappings.

    Global (cross-tenant) admin is on the PLATFORM plane (platform.users),
    so a tenant *:* can never reach it (carve-out enforced by permission_granted
    at the edge decision, mirrored in-handler). Tenant-scoped admin uses the
    flat ``users`` capability. Self-service ``/users/*`` sub-routes are None
    (resource IS the caller). Most of these were previously UNMAPPED (fail-closed
    DENY) — this locks the restored surface.
    """

    def test_global_list_is_platform_scoped(self):
        # 5.1: the literal /users/global must beat the /users/* id wildcard.
        assert get_required_permission("GET", "users/global") == "platform.users:list"

    def test_global_route_is_platform_plane(self):
        # The global surface must require a platform.* scope (a tenant *:*
        # is denied by the carve-out in permission_granted, tested in the matcher).
        assert get_required_permission("GET", "users/global").startswith("platform.")

    def test_available_tenants_is_platform_plane(self):
        """It lists every active tenant, so a tenant admin must be denied at the edge."""
        required = get_required_permission("GET", "users/available-tenants")
        assert required == "platform.users:create"

    def test_tenant_scoped_admin_ops_use_tenant_users_capability(self):
        assert get_required_permission("GET", "users") == "users:list"
        assert get_required_permission("POST", "users") == "users:create"
        assert get_required_permission("PATCH", "users/u-1") == "users:update"
        assert get_required_permission("DELETE", "users/u-1") == "users:delete"
        assert get_required_permission("POST", "users/u-1/enable") == "users:update"
        assert get_required_permission("POST", "users/u-1/disable") == "users:update"
        assert get_required_permission("POST", "users/u-1/reset-password") == "users:update"

    def test_tenant_admin_ops_are_not_platform_and_not_none(self):
        # A tenant admin (tenant *:*) reaches these; they must NOT require a
        # platform scope, and must NOT be permission-less.
        for method, path in [
            ("POST", "users"),
            ("PATCH", "users/u-1"),
            ("DELETE", "users/u-1"),
            ("POST", "users/u-1/enable"),
            ("POST", "users/batch/delete"),
        ]:
            cap = get_required_permission(method, path)
            assert cap not in (None, "NOT_FOUND"), f"{method} {path} must be mapped"
            assert not cap.startswith("platform."), f"{method} {path} must be tenant-scoped"

    def test_static_admin_collections_beat_id_wildcard(self):
        assert get_required_permission("GET", "users/available-tenants") == "platform.users:create"
        assert get_required_permission("POST", "users/batch/enable") == "users:update"

    def test_user_team_routes_are_gone(self):
        """Team membership is managed through /teams (Teams owns it). The old
        /users/{id}/teams routes wrote Cognito groups and are removed, so they
        fail closed rather than falling through to a broader mapping."""
        for method, path in [
            ("GET", "users/u-1/teams"),
            ("POST", "users/u-1/teams"),
            ("DELETE", "users/u-1/teams/t-1"),
        ]:
            assert get_required_permission(method, path) == "NOT_FOUND", f"{method} {path}"

    def test_legacy_self_service_subroutes_removed(self):
        # The per-user self-service routes on /users/<id>/* were
        # REMOVED (/me/* is the sole self-service surface). They must now
        # resolve to NOT_FOUND (fail-closed DENY) — NOT None (permission-less).
        for method, path in [
            ("GET", "users/u-1/profile"),
            ("PATCH", "users/u-1/profile"),
            ("GET", "users/u-1/settings"),
            ("PATCH", "users/u-1/settings"),
            ("DELETE", "users/u-1/settings"),
            ("GET", "users/u-1/favorites"),
            ("POST", "users/u-1/favorites"),
            ("DELETE", "users/u-1/favorites/asset/a-1"),
            ("POST", "users/u-1/account/change-password"),
        ]:
            assert get_required_permission(method, path) == "NOT_FOUND", f"{method} {path}"

    def test_admin_ops_were_previously_unmapped_now_resolve(self):
        # Regression: these all returned NOT_FOUND (fail-closed DENY) before 5.1/5.2.
        for method, path in [
            ("POST", "users"),
            ("PATCH", "users/u-1"),
            ("POST", "users/u-1/enable"),
            ("POST", "users/u-1/reset-password"),
            ("POST", "users/batch/delete"),
            ("GET", "users/global"),
        ]:
            assert get_required_permission(method, path) != "NOT_FOUND", f"{method} {path}"


class TestEntityMapProxyRoutes:
    """Entity-view basemap proxy.

    Literal ``maps`` segment must rank above the ``entities/*`` id wildcard so
    the proxy paths resolve to ``entities:read`` rather than being treated as an
    entity id lookup — and be MAPPED at all, since the authorizer fail-closes on
    unmapped routes.
    """

    def test_style_descriptor_maps_to_entities_read(self):
        assert get_required_permission("GET", "entities/maps/style-descriptor") == "entities:read"

    def test_tiles_map_to_entities_read(self):
        assert get_required_permission("GET", "entities/maps/tiles/14/2620/6333") == "entities:read"

    def test_sprites_map_to_entities_read(self):
        assert (
            get_required_permission("GET", "entities/maps/sprites/sprite.json") == "entities:read"
        )

    def test_glyphs_map_to_entities_read(self):
        assert (
            get_required_permission("GET", "entities/maps/glyphs/Arial/0-255.pbf")
            == "entities:read"
        )

    def test_static_map_maps_to_entities_read(self):
        """Entity-card map art rides the same grant as the tile routes: the
        rendered map is the entity's own display art."""
        assert get_required_permission("GET", "entities/maps/static") == "entities:read"


class TestEntityLocationRoutes:
    """
    the Lambda and 403'd at the edge because this fail-closed catalog did not
    name them. Lookup + parse are reads (they persist nothing); the write is the
    governed metadata patch's capability, because it IS one."""

    @pytest.mark.parametrize(
        "path",
        [
            "entities/geo/suggest",
            "entities/geo/geocode",
            "entities/geo/reverse",
            "entities/geo/places/AQAAAHgA-opaque-place-id",
        ],
    )
    def test_lookup_routes_are_entity_reads(self, path):
        assert get_required_permission("GET", path) == "entities:read"

    def test_parse_is_an_entity_read(self):
        assert get_required_permission("POST", "entities/geo/parse") == "entities:read"

    def test_location_write_is_an_entity_update(self):
        assert get_required_permission("PUT", "entities/e-1/location") == "entities:update"

    def test_geo_literal_is_never_read_as_an_entity_id(self):
        """``entities/geo/suggest`` must not fall through to ("GET", "entities/*/…")."""
        assert get_required_permission("GET", "entities/geo/suggest") != get_required_permission(
            "GET", "entities/some-entity-id/evidence"
        )


class TestFaceIndexRoutes:
    """
    entities root (API Gateway mounts each service at /{root}/{proxy+}) but gate on a
    PLATFORM capability — that is what the carve-out keys on, so a tenant ``*:*`` is
    refused at the edge before the handler's own re-assertion."""

    BASE = "entities/platform/tenants/tnt_x/face-indexes"

    def test_list_and_status_are_platform_reads(self):
        assert get_required_permission("GET", self.BASE) == "platform.faces:read"
        assert (
            get_required_permission("GET", f"{self.BASE}/newsroom/erasure") == "platform.faces:read"
        )

    def test_writes_are_platform_manage(self):
        assert get_required_permission("POST", self.BASE) == "platform.faces:manage"
        assert get_required_permission("PATCH", f"{self.BASE}/newsroom") == "platform.faces:manage"
        assert (
            get_required_permission("POST", f"{self.BASE}/newsroom/erasure")
            == "platform.faces:manage"
        )

    def test_platform_literal_never_reads_as_an_entity_id(self):
        """``entities/platform/…`` must not fall through to ("GET", "entities/*")."""
        assert get_required_permission("GET", self.BASE) != get_required_permission(
            "GET", "entities/some-entity-id"
        )

    def test_identify_has_its_own_capability(self):
        """The pipeline principal holds ``identify`` without ``read`` — it may ask
        "who is this" but never enumerate stored templates."""
        assert get_required_permission("POST", "entities/identify") == "entities.faces:identify"
        assert get_required_permission("GET", "entities/e-1/faces") == "entities.faces:read"

    def test_face_resolve_is_an_attachment_not_an_entity_read(self):
        """``POST /entities/faces/resolve`` ends every writing outcome in an enrollment,
        so it is ``attach``. It must NOT fall through to an entity-id wildcard: the
        literal ``faces`` segment is not an entity id."""
        assert get_required_permission("POST", "entities/faces/resolve") == "entities.faces:attach"
        assert get_required_permission("POST", "entities/e-1/faces") == "entities.faces:attach"


class TestBlockRoutes:
    """Blocks are gated like presets: read on the catalog tier, write on update.

    The list route is two segments and already matched ``nodes/*``; the
    read-by-id and delete are THREE and were unmapped, which the edge answers
    with 403 — found live, as "You don't have access to this resource".
    """

    def test_list_and_read_by_id_are_the_read_tier(self):
        assert get_required_permission("GET", "nodes/blocks") == "nodes:read"
        assert get_required_permission("GET", "nodes/blocks/async-align-words") == "nodes:read"

    def test_save_and_delete_are_the_update_tier(self):
        assert get_required_permission("POST", "nodes/blocks") == "nodes:update"
        assert get_required_permission("DELETE", "nodes/blocks/some-id") == "nodes:update"


class TestLiveSourceRoutes:
    """Live-source connectors: sources API, read range, media timeline, playlists."""

    def test_sources_list_is_the_list_tier(self):
        assert get_required_permission("GET", "connectors/c-1/sources") == "connectors:list"

    def test_watching_and_unwatching_are_the_update_tier(self):
        ref = "9f1c3b0e-1a2b-4c3d-8e9f-0a1b2c3d4e5f"
        assert get_required_permission("PUT", f"connectors/c-1/sources/{ref}") == (
            "connectors:update"
        )
        assert get_required_permission("DELETE", f"connectors/c-1/sources/{ref}") == (
            "connectors:update"
        )

    def test_available_is_matched_by_its_literal_route(self):
        """``sources/available`` out-ranks any ``sources/*`` pattern."""
        from route_permissions import _match_route

        assert _match_route("GET", "connectors/c-1/sources/available") == (
            "GET",
            "connectors/*/sources/available",
        )
        assert get_required_permission("GET", "connectors/c-1/sources/available") == (
            "connectors:update"
        )

    def test_a_source_has_no_get_by_ref_route(self):
        assert get_required_permission("GET", "connectors/c-1/sources/s-1") == "NOT_FOUND"

    def test_read_range_is_service_only(self):
        assert get_required_permission("POST", "connectors/c-1/sources/s-1/read") == (
            "connectors.sources:read-range"
        )

    def test_media_timeline_write_is_service_only(self):
        assert get_required_permission("PUT", "assets/a-1/media-timeline") == (
            "assets.media-timeline:write"
        )

    def test_source_facts_write_is_service_only_and_has_no_alternative(self):
        from route_permissions import ROUTE_ALTERNATIVE_PERMISSIONS

        assert get_required_permission("PUT", "assets/a-1/source-facts") == (
            "assets.source-facts:write"
        )
        # No other identity (a live-source node included) opens it at the edge.
        assert ("PUT", "assets/*/source-facts") not in ROUTE_ALTERNATIVE_PERMISSIONS
        from permissions import RESOURCES

        assert "assets.source-facts" in RESOURCES

    def test_removing_a_representation_has_its_own_capability(self):
        from permissions import ACTIONS, RESOURCES

        assert get_required_permission("POST", "assets/a-1/representations/r-1/remove") == (
            "assets.representations:remove"
        )
        assert "assets.representations" in RESOURCES
        assert "remove" in ACTIONS
        # Not the ordinary update route a representation write rides.
        assert get_required_permission("POST", "assets/a-1/representations/r-1/components") == (
            "assets:update"
        )

    def test_a_worker_sync_report_is_service_only_and_a_source_sync_is_a_sync(self):
        from permissions import RESOURCES
        from route_permissions import ROUTE_ALTERNATIVE_PERMISSIONS

        assert get_required_permission("POST", "connectors/c-1/sync/s-1/report") == (
            "connectors.sync:write"
        )
        assert ("POST", "connectors/*/sync/*/report") not in ROUTE_ALTERNATIVE_PERMISSIONS
        assert "connectors.sync" in RESOURCES
        assert get_required_permission("POST", "connectors/c-1/sources/folder-1/sync") == (
            "connectors:sync"
        )

    def test_source_renditions_write_is_service_only(self):
        from route_permissions import ROUTE_PERMISSIONS, get_alternative_permissions

        assert get_required_permission("PUT", "assets/a-1/source-renditions") == (
            "assets.source-renditions:write"
        )
        # A live-source node opens the renditions and media-timeline routes, and no
        # other: every alternative names a route of the table.
        for path in ("assets/a-1/source-renditions", "assets/a-1/media-timeline"):
            assert get_alternative_permissions("PUT", path) == ("assets.live-sources:write",)
        assert get_alternative_permissions("PUT", "assets/a-1") == ()
        assert get_alternative_permissions("GET", "nowhere/x") == ()
        from route_permissions import ROUTE_ALTERNATIVE_PERMISSIONS

        assert set(ROUTE_ALTERNATIVE_PERMISSIONS) <= set(ROUTE_PERMISSIONS)

    @pytest.mark.parametrize(
        "path",
        [
            "media/tams/a-1/sources/0b8f6a2e-1111-4222-8333-944445555666",
            "media/tams/a-1/flows",
            "media/tams/a-1/flows/5c1d2e3f-aaaa-4bbb-8ccc-0123456789ab",
            "media/tams/a-1/flows/5c1d2e3f-aaaa-4bbb-8ccc-0123456789ab/segments",
        ],
    )
    def test_tams_playback_reads_are_asset_reads(self, path):
        from route_permissions import get_route_auth

        assert get_required_permission("GET", path) == "assets:read"
        declared = get_route_auth("GET", path)
        assert declared is not None
        spec, resource_id = declared
        assert (spec.resource_entity, spec.cedar_action, resource_id) == ("Asset", "read", "a-1")

    @pytest.mark.parametrize(
        "path",
        [
            "media/tams/a-1",
            "media/tams/a-1/sources",
            "media/tams/a-1/sources/s-1/x",
            "media/sources/a-1/live/master.m3u8",
        ],
    )
    def test_only_the_player_tams_reads_are_routed(self, path):
        assert get_required_permission("GET", path) == "NOT_FOUND"

    def test_service_capabilities_are_registered(self):
        from permissions import ACTIONS, RESOURCES

        assert "connectors.sources" in RESOURCES
        assert "assets.media-timeline" in RESOURCES
        assert {"assets.source-renditions", "assets.live-sources", "connectors.source-scope"} <= (
            RESOURCES
        )
        assert {"read-range", "write"} <= ACTIONS


def test_run_reads_need_agents_read():
    """Decided 2026-11-02: reading a run and its children is scoped by agents:read
    (Viewer, Editor and Admin hold it), tenant-scoped in the handler."""
    from route_permissions import get_required_permission

    assert get_required_permission("GET", "agents/runs/run_abc") == "agents:read"
    assert get_required_permission("GET", "agents/runs/run_abc/children") == "agents:read"
    # Starting and steering runs stays agents:invoke.
    assert get_required_permission("POST", "agents/runs") == "agents:invoke"
    assert get_required_permission("POST", "agents/runs/run_abc/cancel") == "agents:invoke"


def test_a_servers_activity_needs_agents_read():
    """GET /agents/mcp-servers/{serverId}/activity."""
    from route_permissions import get_required_permission

    assert get_required_permission("GET", "agents/mcp-servers/srv-1/activity") == "agents:read"


class TestSyncLiveViewRoutes:
    def test_a_syncs_live_view_and_logs_are_connector_reads(self):
        assert (
            get_required_permission("GET", "connectors/c-1/sync/j-1/pipeline") == "connectors:read"
        )
        assert get_required_permission("GET", "connectors/c-1/sync/j-1/logs") == "connectors:read"

    def test_the_shared_consumer_is_read_by_connector_readers(self):
        assert get_required_permission("GET", "connectors/sync-consumer") == "connectors:read"

    def test_changing_the_shared_consumer_is_a_platform_operation(self):
        """It sets the pace of every tenant's syncs, so a tenant admin's *:* must not
        reach it (the platform carve-out)."""
        assert (
            get_required_permission("PUT", "connectors/sync-consumer") == "platform.console:execute"
        )


class TestSyncFailureRoutes:
    def test_listing_a_syncs_failures_is_a_connector_read(self):
        assert get_required_permission("GET", "connectors/c/sync/j/failures") == "connectors:read"

    def test_retrying_them_needs_the_sync_permission(self):
        assert (
            get_required_permission("POST", "connectors/c/sync/j/failures/retry")
            == "connectors:sync"
        )


class TestConnectorSetupRoutes:
    def test_reading_the_setup_is_a_connector_read(self):
        assert get_required_permission("GET", "connectors/c/setup") == "connectors:read"

    def test_checking_the_setup_is_a_connector_update(self):
        assert get_required_permission("POST", "connectors/c/setup/check") == "connectors:update"

    def test_the_setup_template_download_is_a_connector_read(self):
        assert get_required_permission("GET", "connectors/c/setup/template") == "connectors:read"

    def test_the_setup_template_has_no_write_route(self):
        assert get_required_permission("POST", "connectors/c/setup/template") == "NOT_FOUND"
        assert get_required_permission("PUT", "connectors/c/setup/template") == "NOT_FOUND"

    def test_a_write_method_on_the_setup_view_is_not_a_route(self):
        assert get_required_permission("POST", "connectors/c/setup") == "NOT_FOUND"
        assert get_required_permission("PUT", "connectors/c/setup/check") == "NOT_FOUND"

    def test_the_check_is_not_a_read_permission(self):
        assert get_required_permission("POST", "connectors/c/setup/check") != "connectors:read"

    def test_making_a_setup_key_is_a_connector_update(self):
        assert get_required_permission("POST", "connectors/c/setup/secret") == "connectors:update"

    def test_making_a_setup_key_is_not_a_read_or_a_sync(self):
        required = get_required_permission("POST", "connectors/c/setup/secret")
        assert required not in ("connectors:read", "connectors:sync", None)

    def test_the_setup_secret_has_no_other_method(self):
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            found = get_required_permission(method, "connectors/c/setup/secret")
            assert found == "NOT_FOUND", method

    def test_a_deeper_path_below_the_secret_is_not_a_route(self):
        assert get_required_permission("POST", "connectors/c/setup/secret/x") == "NOT_FOUND"

    def test_a_caller_with_connectors_update_is_allowed_to_make_a_setup_key(self):
        from permissions import permission_granted

        required = get_required_permission("POST", "connectors/c/setup/secret")
        assert permission_granted({"connectors:update"}, required)
        assert permission_granted({"connectors:*"}, required)

    def test_a_caller_with_only_read_or_sync_is_denied_a_setup_key(self):
        from permissions import permission_granted

        required = get_required_permission("POST", "connectors/c/setup/secret")
        assert not permission_granted({"connectors:read"}, required)
        assert not permission_granted({"connectors:sync", "connectors:read"}, required)
        assert not permission_granted({"assets:update"}, required)
        assert not permission_granted(set(), required)


def test_retrying_given_up_asset_updates_needs_the_sync_permission():
    assert get_required_permission("POST", "connectors/c/asset-updates/retry") == "connectors:sync"


def test_the_failure_summary_is_a_connector_read():
    assert (
        get_required_permission("GET", "connectors/c/sync/j/failures/summary") == "connectors:read"
    )


def test_a_connectors_stats_read_is_a_connectors_read() -> None:
    assert get_required_permission("GET", "connectors/c-1/stats") == "connectors:read"
