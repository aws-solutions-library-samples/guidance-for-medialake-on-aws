"""Authorization for the Platform Console API.

Every route is restricted to platform administrators. Mutating commands are
additionally gated behind an explicit infrastructure opt-in
(``PLATFORM_CONSOLE_ALLOW_MUTATIONS``) because the console execution role is
provisioned read-only by default (least privilege).
"""

import os

from shared_utilities import get_current_context
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext

# Scopes that grant access to the platform service console. The ``platform.``
# prefix sits deliberately outside the tenant wildcard carve-out enforced by the
# backend permission model (``permission_granted``), so an ordinary tenant
# ``*:*`` grant does NOT imply platform-console access — only an explicit
# platform scope (e.g. ``platform.*:*``, carried by the ``platform-operators``
# set, a direct grant in the default tenant) qualifies. Access is
# decided solely by ``has_any_permission`` (which routes through the matcher);
# the retired ``is_admin`` flag is NOT consulted here, so a tenant super-admin
# cannot reach the platform plane via a principal attribute (the platform carve-out).
_PLATFORM_CONSOLE_READ_SCOPES = (
    "platform.console:read",
    "platform.console:execute",
    "platform.console:*",
    "platform:*",
)

_PLATFORM_CONSOLE_WRITE_SCOPES = (
    "platform.console:execute",
    "platform.console:*",
    "platform:*",
)


def require_platform_admin() -> RequestContext:
    """Return the current request context if it is a platform admin, else raise.

    A request qualifies ONLY when the caller carries an explicit platform-console
    scope (checked via ``has_any_permission``, which routes through the
    ``permission_granted`` matcher). A tenant ``*:*`` / ``is_admin`` principal is
    NOT admitted — the platform carve-out forbids a tenant wildcard from
    reaching platform authority.

    Raises:
        ForbiddenError: If the caller is not a platform administrator.
    """
    ctx = get_current_context()
    if ctx.has_any_permission(*_PLATFORM_CONSOLE_READ_SCOPES):
        return ctx
    raise ForbiddenError(
        "Platform administrator privileges are required to use the service console"
    )


#: Scopes that admit a caller to the platform observability plane (the
#: failed-message inbox).
#:
#: Deliberately NOT the console scopes. ``require_platform_admin`` demands
#: ``platform.console:*``, and gating the inbox on that would mean nobody could be
#: given a DLQ inbox without also being given a shell for running arbitrary
#: OpenSearch and Neptune commands — which is precisely the coupling
#: ``platform.observability`` exists to break. Verified: a caller holding only
#: ``platform.observability:read`` does *not* satisfy the console gate.
#:
#: Any of the three actions admits the caller, because this gate answers "are you on
#: this plane at all", not "may you do this specific thing". The per-action scope is
#: enforced at the edge from the route table, so a caller who reaches a replay route
#: has already been checked for ``:replay``. Re-deriving that here would duplicate
#: the route table in code and drift from it.
_PLATFORM_OBSERVABILITY_SCOPES = (
    "platform.observability:read",
    "platform.observability:replay",
    "platform.observability:discard",
    "platform.observability:*",
    "platform:*",
)


def require_observability_access() -> RequestContext:
    """Return the current context if it may use the observability plane, else raise.

    The second of two authorization layers, and not redundant with the first. The
    edge enforces the per-action scope from the route table — configuration. This
    enforces plane membership — code. A route added without a table entry fails
    closed here rather than being open, which is the failure mode worth defending
    against, since the table is the easier of the two to forget.

    Raises:
        ForbiddenError: If the caller holds no platform observability scope.
    """
    ctx = get_current_context()
    if ctx.has_any_permission(*_PLATFORM_OBSERVABILITY_SCOPES):
        return ctx
    raise ForbiddenError(
        "Platform observability privileges are required to use the failed-message inbox"
    )


def can_mutate(ctx: RequestContext) -> bool:
    """Whether the caller is allowed to request state-changing commands.

    Gated solely on an explicit platform-console write scope (via the matcher);
    a tenant ``*:*`` / ``is_admin`` principal is never treated as platform
    authority.
    """
    return ctx.has_any_permission(*_PLATFORM_CONSOLE_WRITE_SCOPES)


def mutations_enabled() -> bool:
    """Whether mutating commands are permitted in this environment.

    Defaults to ``False``. Enabling it is a deliberate, reviewed change that
    must be paired with widening the console execution role's IAM/FGAC
    permissions — otherwise the upstream call fails with an opaque
    access-denied error.
    """
    return os.environ.get("PLATFORM_CONSOLE_ALLOW_MUTATIONS", "false").strip().lower() == "true"
