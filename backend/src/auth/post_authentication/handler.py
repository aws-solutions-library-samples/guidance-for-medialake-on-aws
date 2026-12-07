"""JIT-provisioning Lambda for enterprise-federated users.

This handler is wired to BOTH the Cognito ``PostConfirmation`` and
``PostAuthentication`` triggers (see ``infra/stacks/auth_stack.py`` —
``_create_jit_provisioning_lambda``):

- ``PostConfirmation_ConfirmSignUp`` fires on a federated user's **first** sign-in
  (when the pool ``sub`` first exists). Cognito's ``PostAuthentication`` trigger does
  **not** fire on first federated login, so PostConfirmation is what provisions
  first-time federated users.
- ``PostAuthentication_Authentication`` fires on **subsequent** sign-ins, for
  idempotent re-sync.

What it does, for a **federated** user only (detected via
``request.userAttributes.identities``):

1. Resolve the IdP config for the asserting provider (from ``IDP_CONFIG_JSON``).
2. If no ``USER#{sub}`` membership exists yet, create a ``MEMBERSHIP#TENANT#{idpTenant}``
   for the tenant the IdP config names (the explicit provisioning contract:
   reconciliation; never a ``default`` fabrication), byte-matching the snake_case
   shape ``MeRepository.add_membership`` writes.
3. Stamp ``custom:idp_source`` (informational provenance, AC #3d) — never an authz input.

The new member's access is their role (viewer). IdP group mapping to roles and
teams is not applied yet: the old mapping wrote Cognito
groups, which no longer grant anything (groups are pool-wide names), so it was
removed rather than left as a no-op.

Security posture (AC #3 — never trust raw IdP claims):
- No IdP-asserted data influences authority.
- ``custom:permissions`` is **never** read from an IdP claim — it is computed
  exclusively by the pre-token Lambda. This handler does not touch it.
- ``custom:idp_source`` is provenance only; nothing branches authz on it.

Fail-closed (matches the pre-token Lambda's distinction):
- An **infrastructure fault** (DynamoDB/Cognito read/write error) **re-raises** so the
  trigger fails — never silently elevate or half-provision.
- A non-federated user is a no-op.

Read-only-by-omission: this is the only write-capable auth Lambda; the pre-token
Lambda stays read-only.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger()

# Lazy-loaded clients/resources (module-level SDK construction is banned by the
# `test_no_module_level_aws_sdk.py` guardrail — use getters).
_dynamodb_resource = None
_users_table = None
_cognito_client = None

# Cached parsed IdP config (from the IDP_CONFIG_JSON env var).
_idp_config: dict[str, dict[str, Any]] | None = None

# Cognito trigger sources this handler expects.
_TRIGGER_POST_CONFIRMATION = "PostConfirmation_ConfirmSignUp"
_TRIGGER_POST_AUTHENTICATION = "PostAuthentication_Authentication"


def _get_dynamodb():
    """Get the DynamoDB resource (lazy-loaded, shared)."""
    global _dynamodb_resource
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource


def _get_users_table():
    """Get the Users DynamoDB table (lazy-loaded)."""
    global _users_table
    if _users_table is None:
        table_name = os.environ.get("USERS_TABLE_NAME", "")
        if table_name:
            _users_table = _get_dynamodb().Table(table_name)
    return _users_table


def _get_cognito():
    """Get the Cognito IDP client (lazy-loaded)."""
    global _cognito_client
    if _cognito_client is None:
        _cognito_client = boto3.client("cognito-idp")
    return _cognito_client


def _get_idp_config() -> dict[str, dict[str, Any]]:
    """Parse and cache the deploy-time IdP config (keyed by provider name).

    ``IDP_CONFIG_JSON`` holds only provisioning metadata (tenant_id,
    jit_provisioning) — never secrets. A malformed value is a
    misconfiguration: log and treat as empty (federated users then get no JIT,
    which is fail-closed — no team, no elevation).
    """
    global _idp_config
    if _idp_config is None:
        raw = os.environ.get("IDP_CONFIG_JSON", "{}")
        try:
            parsed = json.loads(raw)
            _idp_config = parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            logger.error("IDP_CONFIG_JSON is not valid JSON; treating as empty (fail-closed)")
            _idp_config = {}
    return _idp_config


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle PostConfirmation / PostAuthentication triggers for federated users.

    Always returns the event unchanged (Cognito requires the event echoed back).
    Provisioning is a side effect. Non-federated users and users whose IdP has no
    config / JIT disabled are no-ops.
    """
    request = event.get("request", {}) or {}
    user_attributes = request.get("userAttributes", {}) or {}
    user_pool_id = event.get("userPoolId", "")
    user_name = event.get("userName", "")
    user_sub = user_attributes.get("sub", "")

    # Federated-user detection: Cognito sets the `identities` attribute on users
    # created via external IdP federation. A native (username/password / invited)
    # user has no `identities` — this handler must be a no-op for them.
    identities_raw = user_attributes.get("identities")
    provider_name = _extract_provider_name(identities_raw)
    if not provider_name:
        # Not a federated user (or no identities) — nothing to provision.
        return event

    idp_config = _get_idp_config().get(provider_name)
    if not idp_config:
        # A federated user from a provider we have no config for. We cannot know
        # which tenant they belong to — do NOT fabricate one. No-op.
        logger.warning(
            "Federated user from unconfigured provider; skipping JIT (fail-closed)",
            extra={"provider": provider_name, "user_sub": user_sub},
        )
        return event

    if not idp_config.get("jit_provisioning", True):
        logger.info(
            "JIT provisioning disabled for provider; skipping",
            extra={"provider": provider_name},
        )
        return event

    if not user_sub:
        # No sub → we cannot key the membership. Treat as an infra/contract fault.
        logger.error(
            "Federated event missing user sub; cannot provision (fail-closed)",
            extra={"provider": provider_name, "trigger": event.get("triggerSource")},
        )
        raise ValueError("Federated JIT event missing user sub")

    tenant_id = idp_config.get("tenant_id")
    if not tenant_id:
        # Config error — a configured IdP must name a tenant (makes it
        # required). Fail closed rather than bucket into anything.
        logger.error(
            "IdP config missing tenant_id; cannot provision (fail-closed)",
            extra={"provider": provider_name},
        )
        raise ValueError(f"IdP config for '{provider_name}' missing tenant_id")

    # 1. Idempotent membership write (the source of truth for a returning user).
    created = _ensure_membership(
        user_sub, tenant_id, provider_name, projection=_list_row(user_attributes)
    )

    # 2. Stamp informational provenance (never an authz input, AC #3d).
    if user_pool_id and user_name:
        _stamp_idp_source(user_pool_id, user_name, provider_name)

    logger.info(
        "JIT provisioning complete",
        extra={
            "provider": provider_name,
            "user_sub": user_sub,
            "tenant_id": tenant_id,
            "membership_created": created,
            "trigger": event.get("triggerSource"),
        },
    )

    return event


def _extract_provider_name(identities_raw: Any) -> str | None:
    """Extract the external provider name from the Cognito ``identities`` attribute.

    Cognito stores ``identities`` as a JSON string (in trigger events) or, defensively,
    a list. Each entry looks like
    ``{"providerName": "okta-corp", "providerType": "SAML", ...}``. Returns the first
    provider name, or ``None`` when the user is not federated.
    """
    if not identities_raw:
        return None

    identities = identities_raw
    if isinstance(identities_raw, str):
        try:
            identities = json.loads(identities_raw)
        except (ValueError, TypeError):
            logger.warning("Could not parse identities attribute; treating as non-federated")
            return None

    if isinstance(identities, list) and identities:
        first = identities[0]
        if isinstance(first, dict):
            name = first.get("providerName")
            return name if isinstance(name, str) and name else None
    return None


def _list_row(user_attributes: dict[str, Any]) -> dict[str, Any]:
    """The users-list row for the new membership, from the trigger's own attributes.

    No Cognito call on the sign-in path. JIT runs at the federated user's first
    sign-in, which is when Cognito creates them, so ``created_at`` is now. A
    user without an email gets no row (the list's read-repair covers them).
    """
    from shared_utilities.membership_projection import new_membership_projection

    email = user_attributes.get("email")
    if not email:
        return {}
    return new_membership_projection(
        email=email,
        given_name=user_attributes.get("given_name"),
        family_name=user_attributes.get("family_name"),
        enabled=True,
        user_status=user_attributes.get("cognito:user_status") or "EXTERNAL_PROVIDER",
    )


def _ensure_membership(
    user_sub: str,
    tenant_id: str,
    provider_name: str,
    projection: dict[str, Any] | None = None,
) -> bool:
    """Create the tenant membership if it does not already exist (idempotent).

    ``projection`` is the users-list row, stored in the same write so the user
    is listed at once.

    Written through the shared membership store, the one writer of membership
    rows, so the row has the canonical shape the pre-token reader and the
    tenants API expect. A returning federated user is never re-provisioned:
    an existing membership, in any status, is left alone. In particular a
    membership a tenant admin suspended is not reactivated by signing in.

    Returns ``True`` if a membership was created, ``False`` if it already existed.
    Any DynamoDB fault other than "already exists" re-raises (fail-closed).
    """
    table = _get_users_table()
    if not table:
        logger.error("USERS_TABLE_NAME not configured; cannot provision (fail-closed)")
        raise RuntimeError("USERS_TABLE_NAME not configured")

    from shared_utilities.membership import MemberRole, MembershipStore

    created = MembershipStore(table).ensure(
        user_sub,
        tenant_id,
        role=MemberRole.VIEWER,
        invited_by=f"federation:{provider_name}",
        projection=projection or {},
    )
    if not created:
        logger.info(
            "Membership already exists; JIT is a no-op (idempotent)",
            extra={"user_sub": user_sub, "tenant_id": tenant_id},
        )
    return created


def _stamp_idp_source(user_pool_id: str, user_name: str, provider_name: str) -> None:
    """Stamp ``custom:idp_source`` with the federation provenance (AC #3d).

    Informational only — never read as an authorization input. A failure here must
    not silently elevate; it re-raises (fail-closed), consistent with the other
    write paths. Stamping keeps the pre-token Lambda completely untouched.
    """
    client = _get_cognito()
    try:
        client.admin_update_user_attributes(
            UserPoolId=user_pool_id,
            Username=user_name,
            UserAttributes=[{"Name": "custom:idp_source", "Value": provider_name}],
        )
    except Exception as e:  # noqa: BLE001
        logger.error(
            "Failed to stamp custom:idp_source (fail-closed)",
            extra={"provider": provider_name, "user_name": user_name, "error": str(e)},
        )
        raise
