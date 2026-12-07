"""The deploy-time system installer's identity — shared, because two domains need it.

``principal_type == "service"`` answers **how a request arrived** (SigV4), not **who
sent it**. The two are not the same fact, and reading the first as the second is how a
platform-scope fence came to admit every tenant user on the deployment:

* ``iam_strategy.authenticate`` returns ``principalType=SERVICE`` *unconditionally* for
  any SigV4 caller, including one carrying ``X-On-Behalf-Of-User`` for a human. That is
  correct for the authorizer — the transport really is a service — and the on-behalf-of
  actor is resolved, intersected into the effective permissions, and carried in
  ``metadata`` beside it.
* The templates import engine SigV4-signs every destination call and attaches the
  initiating user as that actor (``Actor.for_user`` → ``headers()``). So a tenant
  editor's template import arrives at the destination domain as ``is_service == True``.

What distinguishes the installer is the **acting user id**, asserted by the **one
service allowed to assert it**. ``PolicyGenerator`` forwards the on-behalf-of user as
the context's ``userId`` (hence :attr:`RequestContext.user_id`), and hydration — which
runs in the Templates service and calls the destination domains as
``templates-service`` — is the only caller that puts :data:`SYSTEM_INSTALLER_USER_ID`
there. The id rides ``X-On-Behalf-Of-User``, which the authorizer accepts only from a
service it has VERIFIED (signed identity proof) and seeded as allowed to name an actor,
so a tenant user, an API key or another service cannot present it; the principal check
below keeps that true even if another service is later allowed to act for users. A
Cognito ``sub`` is a UUID that cannot collide with it.

This lives in the shared layer rather than in either domain because ``templates``
mints the identity and ``entities`` fences on it. Either domain owning the other's copy
is a constant that can drift while both keep passing their own tests.
"""

from __future__ import annotations

from typing import Any

__all__ = ["SYSTEM_INSTALLER_SERVICE_ID", "SYSTEM_INSTALLER_USER_ID", "is_system_installer"]

#: The only service principal that presents the installer id (template hydration).
SYSTEM_INSTALLER_SERVICE_ID = "templates-service"

#: The acting user id the deploy-time installer presents. Not a person, and not a
#: wildcard: the Templates service's hydration entry point is the only module that
#: constructs it (held by a source-scan test), and everything else borrows that
#: authority by calling ``POST /templates/hydrate`` rather than by naming this id.
SYSTEM_INSTALLER_USER_ID = "system-installer"


def is_system_installer(ctx: Any) -> bool:
    """Whether ``ctx`` is the deploy installer acting **as itself**.

    All three terms are load-bearing:

    * ``is_service`` — the call arrived over SigV4. A Cognito JWT can never set it
      (the authorizer emits ``principalType`` only from the IAM strategy).
    * ``principal_id == SYSTEM_INSTALLER_SERVICE_ID`` — the Templates service, the one
      caller hydration runs as.
    * ``user_id == SYSTEM_INSTALLER_USER_ID`` — the acting user is the installer and
      not a human the service is acting for. This is the term that distinguishes the
      deploy from a tenant-initiated template import, which is *also* a SigV4 service
      principal by design.

    Takes the context explicitly rather than reading the contextvar, so a caller can
    fence a context it already holds and a test can state the identity it means.
    """
    return (
        bool(getattr(ctx, "is_service", False))
        and str(getattr(ctx, "principal_id", "") or "") == SYSTEM_INSTALLER_SERVICE_ID
        and str(getattr(ctx, "user_id", "") or "") == SYSTEM_INSTALLER_USER_ID
    )
