"""Cedar policy definitions for pipeline ABAC (V1.1).

Defines Cedar policies for 8 pipeline permissions with owner, team, and admin rules.
These are stubs — actual Cedar policy evaluation requires AVP integration.

Single-decision-point verification: :func:`evaluate_cedar_policy` is
a **local Python re-implementation of Cedar** — a shadow decision engine. It is
verified to be **off every live request path**: it is referenced only by the
pipeline unit tests (``backend/tests/pipelines/test_v11_features.py``), never by
a route handler or the ``check_permission`` decorator. The single authoritative
authorization decision is AVP's ``IsAuthorized`` at the edge authorizer, not this
function. It is retained as test/reference material only and MUST NOT be wired
into a request-path authorization decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CedarPolicy:
    """A Cedar policy definition."""

    policy_id: str
    effect: str  # "permit" or "forbid"
    principal_type: str  # "User", "Role"
    action: str  # e.g. "pipeline:read"
    resource_type: str = "Pipeline"
    conditions: list[str] = field(default_factory=list)
    description: str = ""


# ---------------------------------------------------------------------------
# Policy definitions
# ---------------------------------------------------------------------------

CEDAR_POLICIES: list[CedarPolicy] = [
    CedarPolicy(
        policy_id="admin-all-access",
        effect="permit",
        principal_type="Role",
        action="*",
        description="Admins have full access to all pipeline operations",
        conditions=["principal.role == 'admin'"],
    ),
    CedarPolicy(
        policy_id="owner-full-access",
        effect="permit",
        principal_type="User",
        action="*",
        description="Pipeline owners have full access to their pipelines",
        conditions=["principal == resource.owner"],
    ),
    CedarPolicy(
        policy_id="team-read-access",
        effect="permit",
        principal_type="User",
        action="pipeline:read",
        description="Team members can read pipelines in their team",
        conditions=["principal.team_id == resource.team_id"],
    ),
    CedarPolicy(
        policy_id="editor-crud-access",
        effect="permit",
        principal_type="Role",
        action="pipeline:create",
        description="Editors can create, update, delete, and execute pipelines",
        conditions=["principal.role == 'editor'"],
    ),
    CedarPolicy(
        policy_id="viewer-read-only",
        effect="permit",
        principal_type="Role",
        action="pipeline:read",
        description="Viewers can only read pipelines",
        conditions=["principal.role == 'viewer'"],
    ),
]


def get_cedar_policies() -> list[CedarPolicy]:
    """Return all Cedar policy definitions."""
    return list(CEDAR_POLICIES)


def evaluate_cedar_policy(
    principal_role: str,
    action: str,
    resource_owner: str | None = None,
    principal_id: str | None = None,
    principal_team: str | None = None,
    resource_team: str | None = None,
) -> bool:
    """Evaluate Cedar policies locally (stub for V1.1) — NOT a request-path decision.

    In production the authoritative decision is AVP's ``IsAuthorized`` at the
    edge authorizer (the single decision point). This local re-impl is a
    shadow engine kept for tests/reference only and MUST NOT be called to
    authorize a live request. See module docstring.
    """
    # Admin: full access
    if principal_role == "admin":
        return True

    # Owner: full access to own pipelines
    if principal_id and resource_owner and principal_id == resource_owner:
        return True

    # Editor: CRUD + execute
    if principal_role == "editor" and action in (
        "pipeline:read",
        "pipeline:create",
        "pipeline:update",
        "pipeline:delete",
        "pipeline:execute",
    ):
        return True

    # Viewer: read only
    if principal_role == "viewer" and action == "pipeline:read":
        return True

    # Team member: read access
    return bool(
        principal_team
        and resource_team
        and principal_team == resource_team
        and action == "pipeline:read"
    )
