"""Amazon Verified Permissions (AVP) gateway — non-authoritative, fail-closed.

Consolidation: the **single authorization decision point** for every
API-fronted route (pipelines included) is the custom REQUEST authorizer at the
API edge, which calls AVP's ``IsAuthorized`` (``backend/src/auth/custom_authorizer``).
Pipeline routes are already authorized there, so this in-handler gateway is
**redundant** and is NOT a second decision authority.

Historically this gateway ``return True``-d ("allowing by default") when AVP was
"enabled but not yet implemented" — a fail-open violation and a competing
decision path. That is removed: this gateway now **fails closed** (never grants
an allow-by-default). It exists only so any legacy caller cannot open access;
real authorization is the edge authorizer's job.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)


class AVPAuthorizationGateway:
    """Non-authoritative, fail-closed pipeline authorization gateway.

    The authoritative AVP decision is made at the API edge authorizer (the
    single decision point). This gateway never returns an
    allow-by-default: every path resolves to DENY (``False``). Static RBAC in
    :func:`check_permission` is the in-handler defence-in-depth layer.
    """

    def __init__(self, policy_store_id: str | None = None) -> None:
        self._policy_store_id = policy_store_id or os.environ.get("AVP_POLICY_STORE_ID", "")
        self._enabled = os.environ.get("ENABLE_AVP_AUTHORIZATION", "false").lower() == "true"

    @property
    def is_enabled(self) -> bool:
        """Check if AVP authorization is enabled."""
        return self._enabled

    def is_authorized(
        self,
        principal_type: str,  # noqa: ARG002
        principal_id: str,  # noqa: ARG002
        action: str,  # noqa: ARG002
        resource_type: str = "Pipeline",  # noqa: ARG002
        resource_id: str = "",  # noqa: ARG002
        context: dict[str, Any] | None = None,  # noqa: ARG002
    ) -> bool:
        """Fail-closed authorization check — this gateway never grants access.

        The single, authoritative authorization decision for pipeline routes is
        made by the edge authorizer (AVP ``IsAuthorized``). This in-handler
        gateway is redundant and MUST NOT allow-by-default, so
        it always returns ``False``; callers fall through to static RBAC in
        :func:`check_permission`, which is the defence-in-depth authority here.

        Returns:
            ``False`` always (fail-closed — no allow-by-default).
        """
        logger.debug(
            "In-handler AVP gateway is non-authoritative; returning DENY "
            "(edge authorizer is the single decision point)"
        )
        return False
