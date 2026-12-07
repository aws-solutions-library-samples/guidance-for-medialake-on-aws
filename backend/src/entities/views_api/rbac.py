"""Authorization helpers for the Entity Views API.

Every route enforces the ``entity-views`` permission subject from
``get_current_context()`` via the shared matcher (``ctx.has_permission`` →
``permission_granted`` — wildcard grants like ``*:*`` and ``entity-views:*``
are honored; the editor renders effective permissions, computes none).

Named ``rbac`` after the templates domain precedent (``templates/api/rbac.py``)
so the Lambda-style bare import never collides with the ``auth`` domain
package on the test ``sys.path``.
"""

from __future__ import annotations

from domain.errors import ViewPermissionDeniedError

from shared_utilities import get_current_context
from shared_utilities.request_context import RequestContext

# The entity-views permission subject's action set. ``publish`` gates
# the lifecycle verbs — declared now so reads accept it.
PERM_CREATE = "entity-views:create"
PERM_UPDATE = "entity-views:update"
PERM_PUBLISH = "entity-views:publish"
PERM_DELETE = "entity-views:delete"

#: Resolution deliberately crosses permission subjects: consumers
#: resolving an entity page are entity READERS, not view managers — every
#: principal who can open an entity holds ``entities:read``, and none of the
#: ``entity-views:*`` management actions imply it (an editor who only manages
#: views cannot resolve pages, and vice versa). The edge mirrors this with the
#: literal ``("GET", "entity-views/resolve")`` → ``entities:read`` mapping.
PERM_RESOLVE = "entities:read"

#: Reads are any-of: anyone who can act on views at all can see them.
READ_PERMISSIONS = (PERM_CREATE, PERM_UPDATE, PERM_PUBLISH, PERM_DELETE)


def require_permission(permission: str) -> RequestContext:
    """Return the request context if it holds ``permission``; else ``ENTITYVIEW-009``.

    **Call this BEFORE anything is written.** The refusal promises the caller's
    draft is intact, and that promise is only kept while the check precedes the
    write — which is why it is the first statement in every route.
    """
    ctx = get_current_context()
    if not ctx.has_permission(permission):
        raise ViewPermissionDeniedError(permission)
    return ctx


def require_any_permission(*permissions: str) -> RequestContext:
    """Return the request context if it holds ANY of ``permissions``; else 403.

    Reports ALL of them, because "any of these four" is the actual requirement
    and naming only the first would send the caller after the wrong grant.
    """
    ctx = get_current_context()
    if not ctx.has_any_permission(*permissions):
        raise ViewPermissionDeniedError(*permissions)
    return ctx
