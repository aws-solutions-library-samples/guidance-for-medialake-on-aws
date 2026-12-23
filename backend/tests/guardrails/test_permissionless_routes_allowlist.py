"""Guardrail: lock the set of permission-less (``None``) routes.

The fail-closed change flips the edge authorizer's working default from ALLOW to DENY. The one
sanctioned place a non-capability affirmative permit is granted is a route mapped
to ``None`` in ``ROUTE_PERMISSIONS`` — a deliberately permission-less route whose
real gate lives downstream (self-service ``/me``), in-code (onboarding writes are
gated to platform admins), or at the network/IAM tier (the IAM-SigV4 internal
integration routes). ``handler.py`` grants ``decision = Decision.ALLOW`` for a
``None`` route so it keeps working when AVP is off.

That makes ``None`` the *only* remaining edge-level "allow without a capability"
path — so "map it to ``None`` to make the 403 go away" would silently re-open the
fail-open hole this story closes. This guardrail pins the EXACT set of
``None``-mapped routes: adding (or removing) one must be a conscious, reviewed
change to :data:`_PERMISSIONLESS_ROUTES_ALLOWLIST` below, not a quiet table edit.

Mirrors the explicit-allowlist + test-of-the-test style of
``test_no_unscoped_tenant_scan.py`` and the behavioral intent of
``test_no_allow_by_default_authz.py``.

## Why each ``None`` route is permission-less (and where its real gate lives)

* ``GET /me`` / ``PATCH /me`` and all ``/me/*`` sub-routes (stats, favorites,
  settings, tenants, active-tenant, account, change-password) — self-service.
  The resource IS the caller; Cedar's ``SelfAccessPolicyV2`` (when AVP is on)
  scopes to the principal's own ``UserProfile``; handlers self-scope every op to
  ``ctx.user_id`` and re-authorize where needed (e.g. ``set_active_tenant``
  checks membership; ``change-password`` validates the current password).
  No coarse capability applies. (Active-tenant binding.)
* ``GET /tenants/member-settings`` — a signed-in member reads the on/off settings of their
  OWN tenant (``tenantId`` and ``apiKeysEnabled``), so a screen can hide an entry point. It
  takes no tenant id: the handler answers for ``get_current_context().tenant_id`` (built by the
  authorizer), never for a value from the path, query or headers, and builds the body field by
  field. It is an exact key, so it does not fall through to ``tenants/*``
  (``platform.tenants:read``).
* ``POST /invitations/accept`` — the authenticated invitee accepts
  their OWN invitation via its token. They are not yet a member of the tenant, so
  no tenant capability applies; the handler validates the token + branch
  (expired/accepted/revoked) and scopes the JIT membership to ``ctx.user_id``.
* The tenant-ADMIN ``/users/*`` operations (create/update/delete/enable/disable/
  teams/batch) are capability-gated on the tenant ``users:*`` scope, NOT
  permission-less. (The legacy per-user self-service routes on
  ``/users/<id>/{profile,settings,favorites,account}`` were removed — ``/me/*`` is now the sole
  self-service surface, so those routes no longer exist and are not allowlisted.)
* ``GET /config/onboarding`` / ``PATCH /config/onboarding`` /
  ``POST /config/onboarding/reset`` — system-setup onboarding. Reads are open to
  any authenticated user (the client gates the admin walkthrough); WRITES are
  gated **in-code** to platform operators (``platform.onboarding:update``, which a
  tenant's ``*:*`` never grants). The edge check is intentionally absent: an
  operator need not hold a tenant capability in their active tenant.
* ``PATCH /config/system`` — the tenant-default feature catalog every new tenant
  inherits. Gated **in-code** on ``platform.config:update`` (platform operators).
  It used to be edge-gated on ``config:update`` with an in-code ``ctx.is_admin``
  check, both of which every tenant admin passes.
* ``POST /config/ofrep/v1/evaluate/flags`` — OFREP bulk evaluation of the release flags.
  The answer is the same for every caller and holds no tenant data (a feature name, its
  default, its owner and removal date, and an on/off value), so any signed-in user and any
  service (SigV4) may read it. The handler never looks at the caller; there is no gate to
  move downstream.
* ``GET`` / ``PATCH /config/release-flags`` — the platform admin's list and write of the
  release flags. Gated **in-code** on ``platform.config:update``, the same
  ``_require_platform_admin`` as ``PATCH /config/system``; a tenant admin's ``*:*`` is
  refused (``backend/tests/config/api/test_release_flags_routes.py`` pins both directions).
* ``GET /config/onboarding/tenant`` — the caller's OWN tenant's onboarding policy
  (whether the app greets new users). Read by every user's app shell on load to
  decide whether to show the welcome dialog and tour offers, so it cannot require
  a capability. It returns one boolean about the caller's tenant and nothing else;
  the write (``PUT``) is capability-gated with ``config:update``.
* ``GET /health`` was here as an "unauthenticated liveness probe". It has been
  REMOVED from the table. No API Gateway resource for it ever existed, so it
  granted nothing in practice — but a pre-authorized ``None`` entry for a route
  nobody serves is worse than no entry: whoever eventually adds the resource gets
  an open endpoint without touching this file or being reviewed for it. Platform
  health is served by authenticated, capability-gated routes; there is
  deliberately no open probe, because an unauthenticated health endpoint is an
  unthrottled oracle and one commit away from leaking topology.
* ``POST /media/access-session`` / ``POST /media/sign-url`` — self-service media
  session minting. Like ``/me``, the resource IS the caller's own tenant session:
  access-session mints tenant-scoped CloudFront cookies, and sign-url signs a URL
  for the caller's OWN tenant path (``/media/*/tenant/{t}/*``) only — a caller can
  never mint another tenant's bytes. No coarse capability applies; the handler
  enforces ``ctx.tenant_id``.
* The ``/notifications`` read/ack/dismiss/preferences/retry routes — per-recipient
  self-service, the same shape as ``/me/*``. A notification exists only for its
  recipient (the router persists it under ``recipient_user_id``) and every handler
  takes ``ctx.user_id`` as the first argument to its repository call, so a caller
  addresses only their own rows: ``list_notifications``, ``get_unread_count``,
  ``get_summary``, ``get_preferences``/``update_preferences``, ``mark_as_read``/
  ``mark_all_as_read``, ``dismiss``/``dismiss_all``, and ``retry_notification``
  (which looks the notification up as ``get_notification(user_id, id)`` and 404s
  when it is not the caller's). Sending to OTHERS
  (``POST /notifications/send``) and subscription management stay
  capability-gated on ``notifications:*`` and are NOT on this allowlist.

* ``GET /config/policy`` — the caller's OWN tenant's feature policy: the reference-
  library flags (voice, character, style) resolved over the platform defaults, and the
  cost-confirmation setting. A feature flag is for
  the tenant's users, and the only other home for a per-tenant flag is the Tenants
  record behind ``platform.tenants:read`` — so an ordinary user read 403 and every flag
  resolved to off. Read-only and scoped in-handler to the token's tenant; the write is
  ``PUT /config/policy`` under ``config:update``.

  ``PUT /notifications/*`` is deliberately absent. It was mapped to ``None``
  while nothing served PUT — read is ``@app.patch``, dismiss is ``@app.delete``,
  retry is ``@app.post`` — and no client called it. That made it strictly worse
  than the ``GET /health`` case below, because ``ApiLambdaConstruct``'s
  ``/{proxy+}`` resource DOES attach PUT, so the method was deployed and the
  authorizer really was granting a capability-free permit on it. The table entry
  was removed rather than allowlisted, so the lookup fails closed.
* ``POST /agents/invocations/{invocationId}/completion`` — the AgentCore runtime
  harness's callback (close out an interactive run).
  SigV4-authenticated service-to-service routes; browsers never call them and the
  handlers enforce idempotency by turn or invocation id.

  (The former permissionless ``/integrations/internal/*`` routes were removed;
  service-to-service credential resolution now uses the capability-gated
  ``POST /integrations/{id}/resolve`` → ``integrations.credentials:resolve``, so it
  is no longer on this allowlist.)
"""

from __future__ import annotations

import sys
from pathlib import Path

# The custom-authorizer bundle uses bare imports (``from route_permissions import
# ...``) and cannot import the shared layer (self-contained ``Code.from_asset()``
# bundle). Add the bundle root to sys.path to import the live table, mirroring
# ``test_no_allow_by_default_authz.py``'s bundle-root insertion.
_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import ROUTE_PERMISSIONS  # noqa: E402

# The EXACT, reviewed set of deliberately permission-less routes. Each entry is
# justified in the module docstring above. A new ``None`` route MUST be added here
# (and reviewed as an intentional open route); a route removed from ``None`` MUST
# be dropped from this set. Re-derived from the live table below — this list is
# the reviewer's checkpoint, not the source of truth.
_PERMISSIONLESS_ROUTES_ALLOWLIST: frozenset[tuple[str, str]] = frozenset(
    {
        # Self-service /me routes (resource IS the caller; Cedar SelfAccessPolicyV2
        # + handler self-scoping are the real gate)
        ("GET", "me"),
        ("PATCH", "me"),
        # The assistant's who-am-I (get_context MCP tool): a read-only projection of
        # the caller's own identity and effective permissions; reads only ctx and the
        # caller's own profile/tenant rows (users/api/routes/me_assistant_context.py).
        ("GET", "me/assistant-context"),
        ("GET", "me/favorites"),
        ("POST", "me/favorites"),
        ("DELETE", "me/favorites/*/*"),
        # Recent assets — self-service view tracking, always scoped to
        # ctx.user_id by the handler (My Recent Assets widget).
        ("GET", "me/recent-assets"),
        ("POST", "me/recent-assets"),
        ("DELETE", "me/recent-assets"),
        ("DELETE", "me/recent-assets/*"),
        ("GET", "me/settings"),
        ("PATCH", "me/settings"),
        # Per-user search state (C.8) — self-scoped to ctx.user_id by the handler.
        ("GET", "me/search/history"),
        ("POST", "me/search/history"),
        ("DELETE", "me/search/history"),
        ("DELETE", "me/search/history/*"),
        ("GET", "me/saved-searches"),
        ("POST", "me/saved-searches"),
        ("DELETE", "me/saved-searches/*"),
        # Per-user, per-Space preference items — self-scoped to ctx.tenant_id and
        # ctx.user_id by the handler (Space preferences).
        ("GET", "me/spaces/*/prefs"),
        ("GET", "me/spaces/*/prefs/*"),
        ("PUT", "me/spaces/*/prefs/*"),
        ("DELETE", "me/spaces/*/prefs/*"),
        ("GET", "me/tenants"),
        ("GET", "me/active-tenant"),
        ("PUT", "me/active-tenant"),
        ("GET", "me/account"),
        ("POST", "me/account/change-password"),
        # The member's own tenant's on/off settings. Takes no tenant id: the handler reads
        # the ACTIVE tenant from the authorizer-built context and returns two fields.
        ("GET", "tenants/member-settings"),
        # Invitation accept — the authenticated invitee acts on their
        # OWN invite via its token; they're not yet a member so no tenant
        # capability applies. The handler validates the token + branch and scopes
        # the JIT membership to ctx.user_id.
        ("POST", "invitations/accept"),
        # The legacy per-user self-service routes on /users/<id>/*
        # were REMOVED — /me/* is the sole self-service surface, so there are no
        # users/*/{profile,settings,favorites,account} permission-less routes here.
        # System-setup onboarding (in-code platform-admin gate)
        ("GET", "config/onboarding"),
        ("PATCH", "config/onboarding"),
        ("POST", "config/onboarding/reset"),
        # Tenant onboarding policy — read by every user's shell; write is gated.
        ("GET", "config/onboarding/tenant"),
        # Tenant feature policy (library flags, cost confirmation) — read by every
        # user's client to gate features; write is gated on config:update.
        ("GET", "config/policy"),
        # Tenant-default catalog write (in-code platform.config:update gate).
        ("PATCH", "config/system"),
        # Release flags: OFREP read for every caller (same answer for all, no tenant
        # data); the admin list and write are gated in-code on platform.config:update.
        ("POST", "config/ofrep/v1/evaluate/flags"),
        ("GET", "config/release-flags"),
        ("PATCH", "config/release-flags"),
        # NOTE: ("GET", "health") was removed — see the docstring. It is not an
        # omission; a None entry for a route nobody serves is a pre-authorized hole.
        # Media session minting — self-service, strictly tenant-scoped in-handler.
        # ``POST /media/access-session`` mints tenant-scoped CloudFront cookies and
        # ``POST /media/sign-url`` signs a URL for the caller's OWN tenant path
        # (``/media/*/tenant/{t}/*``) only, so a caller can never mint another
        # tenant's bytes. Like /me, the resource IS the caller's tenant session, so
        # no coarse capability applies; the handler enforces ``ctx.tenant_id``.
        ("POST", "media/access-session"),
        # Sign-out: only expires the caller's own media cookies.
        ("DELETE", "media/access-session"),
        ("POST", "media/sign-url"),
        # Notifications — per-recipient self-service, same shape as /me/*. A
        # notification exists only for its recipient and every handler passes
        # ctx.user_id as the first argument to its repository call, so a caller
        # can only ever address their own rows (retry additionally 404s when the
        # notification is not theirs). POST notifications/send and the
        # subscription routes stay capability-gated and are NOT here.
        #
        # NOTE: ("PUT", "notifications/*") is deliberately absent — the table
        # entry was REMOVED, not allowlisted. Nothing served PUT and no client
        # called it, but /{proxy+} does attach the method, so the None entry was
        # a live capability-free permit on a route nobody serves. Same reasoning
        # as ("GET", "health") above, one step worse.
        ("GET", "notifications"),
        ("GET", "notifications/unread-count"),
        ("GET", "notifications/summary"),
        ("GET", "notifications/preferences"),
        ("PATCH", "notifications/preferences"),
        ("PATCH", "notifications/*/read"),
        ("PATCH", "notifications/read-all"),
        ("DELETE", "notifications"),
        ("DELETE", "notifications/*"),
        # NOTE: no pipelines route is here. The two service-facing lookups
        # (``pipelines/node-runs/*/verification``, ``pipelines/prompt-references/*``)
        # are public ``pipelines:read`` routes; the calling service identities carry
        # the capability in their seeded ceilings. Do not re-add an ``/internal`` row.
        # NOTE: the Prompts Service's archive guard ("which pipelines bind this
        # prompt?") is deliberately NOT here. It is the public
        # ``GET pipelines/prompt-references/*`` route, gated by ``pipelines:read``
        # like every other pipelines read; the ``prompts-api`` service identity
        # carries that capability in its seeded ceiling. Do not re-add an
        # ``/internal`` row for it — there is no internal API surface.
    }
)


def _live_permissionless_routes(
    table: dict[tuple[str, str], str | None],
) -> set[tuple[str, str]]:
    """Return the set of ``(method, path)`` keys mapped to ``None`` in ``table``."""
    return {key for key, perm in table.items() if perm is None}


def test_permissionless_routes_match_reviewed_allowlist() -> None:
    """The set of ``None``-mapped routes equals the reviewed allowlist EXACTLY.

    Validates: the small set of permission-less routes is
    deliberate and locked, so the fail-open hole cannot silently return via a new
    ``None`` entry.
    """
    live = _live_permissionless_routes(ROUTE_PERMISSIONS)

    added = live - _PERMISSIONLESS_ROUTES_ALLOWLIST
    removed = _PERMISSIONLESS_ROUTES_ALLOWLIST - live

    assert not added and not removed, (
        "The set of permission-less (None-mapped) routes in ROUTE_PERMISSIONS no "
        "longer matches the reviewed allowlist.\n\n"
        f"  NEW None routes (added to the table but NOT the allowlist): {sorted(added)}\n"
        f"  MISSING None routes (in the allowlist but no longer None): {sorted(removed)}\n\n"
        "A None route grants an edge-level affirmative permit WITHOUT a capability "
        "check — the one sanctioned fail-open exception. If you added a "
        "new None route, it must be justified as an intentional open route and added "
        "to _PERMISSIONLESS_ROUTES_ALLOWLIST (with its rationale in the module "
        "docstring) so it is consciously reviewed. If you gave a formerly-open route "
        "a capability, drop it from the allowlist."
    )


def test_allowlist_has_no_stale_entries() -> None:
    """Every allowlisted route key still exists in the live table (catch renames).

    Validates: the allowlist stays honest (a renamed/removed
    route cannot leave a dead allowlist entry masking a real drift).
    """
    for key in _PERMISSIONLESS_ROUTES_ALLOWLIST:
        assert key in ROUTE_PERMISSIONS, (
            f"Allowlisted permission-less route {key!r} is not present in "
            f"ROUTE_PERMISSIONS at all. If the route was renamed or removed, update "
            f"_PERMISSIONLESS_ROUTES_ALLOWLIST to match the live table."
        )
        assert ROUTE_PERMISSIONS[key] is None, (
            f"Allowlisted route {key!r} is present but no longer maps to None "
            f"(it now requires {ROUTE_PERMISSIONS[key]!r}). Drop it from "
            f"_PERMISSIONLESS_ROUTES_ALLOWLIST."
        )


# ---------------------------------------------------------------------------
# Test-of-the-test: prove the allowlist assertion actually has teeth, so it can
# never pass vacuously (the test_tenant_from_token_only.py:195 failure mode).
# ---------------------------------------------------------------------------


def test_detector_flags_an_extra_none_route() -> None:
    """A synthetic table with an EXTRA ``None`` route is detected as drift.

    Positive control: proves the comparison would FAIL if someone slipped a new
    permission-less route in without allowlisting it.

    Validates: the guardrail has teeth.
    """
    synthetic = dict(ROUTE_PERMISSIONS)
    synthetic[("POST", "tenants/*/members")] = None  # a privileged route made open

    live = _live_permissionless_routes(synthetic)
    added = live - _PERMISSIONLESS_ROUTES_ALLOWLIST
    assert ("POST", "tenants/*/members") in added, (
        "the detector failed to flag a smuggled-in None route — the allowlist "
        "guardrail would pass vacuously"
    )


def test_detector_flags_a_missing_none_route() -> None:
    """A synthetic table that gives a formerly-open route a capability is detected.

    Negative control: proves removing a route from ``None`` (giving it a
    capability) surfaces as drift the reviewer must reconcile.
    """
    synthetic = dict(ROUTE_PERMISSIONS)
    # Must be a route that IS allowlisted, or the control proves nothing. This
    # previously used ("GET", "health"), which stopped being a live route when the
    # stale unauthenticated entry was deleted.
    synthetic[("GET", "me")] = "users:read"  # /me no longer self-service

    live = _live_permissionless_routes(synthetic)
    removed = _PERMISSIONLESS_ROUTES_ALLOWLIST - live
    assert ("GET", "me") in removed, (
        "the detector failed to notice a formerly-None route that gained a "
        "capability — the allowlist would drift silently"
    )


def test_real_table_matches_allowlist_exactly() -> None:
    """Sanity: the LIVE table matches the allowlist (the guardrail is green now).

    Complements the synthetic controls above — proves the detector is exact on the
    real table, not merely sensitive to synthetic mutations.
    """
    assert _live_permissionless_routes(ROUTE_PERMISSIONS) == set(_PERMISSIONLESS_ROUTES_ALLOWLIST)


# ---------------------------------------------------------------------------
# Tenantless routes: the even narrower set a JWT with NO custom:tenant_id may
# reach. A tenantless principal carries an empty tenant, so a route here must be
# permission-less AND self-scoped — it must never be widened by a table edit.
# ---------------------------------------------------------------------------

_TENANTLESS_ROUTES_ALLOWLIST: frozenset[tuple[str, str]] = frozenset(
    {
        # The first-tenant bootstrap: an invitee with no membership yet accepts
        # their own invite (token + verified-email match in the handler).
        ("POST", "invitations/accept"),
        # The tenant picker: a user with no active tenant lists their own
        # memberships and selects one (USER#{sub} rows only; the switch is a
        # transaction conditioned on the membership).
        ("GET", "me/tenants"),
        ("GET", "me/active-tenant"),
        ("PUT", "me/active-tenant"),
    }
)


def test_tenantless_routes_match_reviewed_allowlist() -> None:
    """The tenantless set is exactly the reviewed one."""
    from route_permissions import TENANTLESS_ROUTES

    assert set(TENANTLESS_ROUTES) == set(_TENANTLESS_ROUTES_ALLOWLIST)


def test_every_tenantless_route_is_permissionless() -> None:
    """A tenantless route can never be one that grants a tenant capability."""
    from route_permissions import TENANTLESS_ROUTES

    for key in TENANTLESS_ROUTES:
        assert key in ROUTE_PERMISSIONS and ROUTE_PERMISSIONS[key] is None, key


def test_is_tenantless_route_is_exact() -> None:
    """Only the exact route qualifies — not siblings, prefixes or other verbs."""
    from route_permissions import is_tenantless_route

    assert is_tenantless_route("POST", "invitations/accept")
    assert not is_tenantless_route("GET", "invitations/accept")
    assert not is_tenantless_route("POST", "invitations/accept/extra")
    assert not is_tenantless_route("POST", "tenants/abc/invitations")
    assert not is_tenantless_route("GET", "me")
