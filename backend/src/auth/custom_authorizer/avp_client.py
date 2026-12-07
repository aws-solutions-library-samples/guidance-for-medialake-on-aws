"""Amazon Verified Permissions (AVP) client for authorization."""

import os
import re
from datetime import datetime

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from cache.dynamodb_cache import DynamoDBCache
from cache.memory_cache import MemoryCache, build_cache_key
from models import AVPDecision, CacheEntry, Decision, Principal

logger = Logger(child=True)

# No DynamoDB caching in the authorization path. The DynamoDB (L4) decision
# cache is DISABLED by default — the decision path never reads from or writes to it. The in-memory
# (L1, 300s) decision cache remains and bounds worst-case revocation lag. The
# ``DynamoDBCache`` class is kept (file + wiring) so it can be re-enabled behind
# this flag without a code change, but the default path must stay off.
ENABLE_L4_DECISION_CACHE = os.environ.get("ENABLE_L4_DECISION_CACHE", "false").lower() == "true"


# Route nouns are plural (``assets``); the STRICT Cedar schema declares singular
# entity types. Keep this map in step with the ``entityTypes`` block in
# infra/stacks/authorization_stack.py. UserProfile is special-cased (it is not a
# simple singularization of a route noun — it is the /me/* profile resource).
_RESOURCE_ENTITY_TYPES: dict[str, str] = {
    "assets": "MediaLake::Asset",
    "asset": "MediaLake::Asset",
    "collections": "MediaLake::Collection",
    "collection": "MediaLake::Collection",
    "pipelines": "MediaLake::Pipeline",
    "pipeline": "MediaLake::Pipeline",
    "reviews": "MediaLake::Review",
    "review": "MediaLake::Review",
    "userprofile": "MediaLake::UserProfile",
    # Entity View Definitions (``/entity-views``). The FIRST hyphenated
    # route noun in the system — 30 nouns, one hyphen — and the hyphen is why this
    # entry is mandatory rather than cosmetic: Cedar entity types are identifiers, so
    # the ``capitalize()`` fallback produced ``MediaLake::Entity-views`` and AVP
    # answered ``ValidationException: Failed to parse entity ID: unexpected token
    # `-` ``. A parse error is not a deny, but the authorizer fails closed on it, so
    # **every /entity-views write returned 403 on a real deployment** while every unit
    # suite passed — they all mock the authorizer. Found by deploying.
    "entity-views": "MediaLake::EntityView",
    "entity-view": "MediaLake::EntityView",
    # Declared-route authorization entities:
    # RouteAuthSpec.resource_entity values arrive here as the
    # bare schema names. Mapped explicitly so the declared path never depends on
    # the PascalCase fallback.
    "connector": "MediaLake::Connector",
    "uploadalias": "MediaLake::UploadAlias",
    "uploadsession": "MediaLake::UploadSession",
}


def _extract_resource_tenant(resource_attributes: dict | None) -> str | None:
    """Pull a caller-supplied resource ``tenant_id`` out of ``resource_attributes``.

    ``_call_avp`` historically ignored ``resource_attributes`` entirely
    and built the resource entity's ``tenant_id`` from ``principal.tenant_id``,
    which made the ``TenantIsolationPolicyV2`` forbid dormant (the resource tenant
    could never differ from the principal tenant). This helper lets a caller that
    knows the resource's real tenant supply it, arming the mismatch forbid.

    Accepts both the AVP-typed shape ``{"tenant_id": {"string": "t"}}`` and the
    plain shape ``{"tenant_id": "t"}``. Returns the tenant string, or ``None`` when
    no usable ``tenant_id`` is present (so the caller falls back to the claim
    tenant). A blank/whitespace value is treated as absent (never becomes the
    resource tenant), so it cannot silently defeat the mismatch check.
    """
    if not resource_attributes:
        return None
    raw = resource_attributes.get("tenant_id")
    if isinstance(raw, dict):
        # Typed form: {"string": "..."} (accept "String" defensively too).
        value = raw.get("string") or raw.get("String")
    else:
        value = raw
    if isinstance(value, str) and value.strip():
        return value
    return None


def _extract_resource_owner(resource_attributes: dict | None) -> str | None:
    """Pull a caller-supplied resource ``owner`` id out of ``resource_attributes``.

    The resolver (``resource_attributes.py``) fetches the resource
    row's real owner id and passes it as ``resource_attributes["owner"]``. This
    helper reads it so ``_call_avp`` can declare a typed ``owner`` entity
    reference, arming ``OwnerFullAccessPolicyV2`` for the genuine owner.

    Accepts a plain string ``{"owner": "user-1"}`` and, defensively, an
    entity-typed shape ``{"owner": {"entityId"|"entityIdentifier": ...}}``.
    Returns the owner id string, or ``None`` when no usable owner is present — in
    which case ``owner`` is OMITTED (never defaulted to the principal), so the
    guarded ``resource has owner`` stays false and the owner policy is dormant.
    A blank/whitespace value is treated as absent.
    """
    if not resource_attributes:
        return None
    raw = resource_attributes.get("owner")
    if isinstance(raw, dict):
        ident = raw.get("entityIdentifier", raw)
        value = ident.get("entityId") if isinstance(ident, dict) else None
    else:
        value = raw
    if isinstance(value, str) and value.strip():
        return value
    return None


def _resolve_resource_entity_type(resource_type: str) -> str:
    """Map a route resource noun to its Cedar schema entity type.

    Returns the schema-declared singular type for known route nouns (so a STRICT
    policy store accepts the entity), falling back to a PascalCased form for any
    resource type not yet modelled in the schema.

    **The fallback sanitizes rather than only capitalizing.** A Cedar entity type is
    an identifier: letters, digits and underscores. The former
    ``f"MediaLake::{resource_type.capitalize()}"`` passed the route noun through
    verbatim, so the first hyphenated noun to reach it (``entity-views``) produced
    ``MediaLake::Entity-views`` and AVP refused to parse it — and because the
    authorizer fails closed on an AVP error, that surfaced as a blanket 403 on every
    write to that surface, with an unrelated-looking "Access denied" at the caller.
    An unmodelled noun should degrade to a legal-but-unknown entity type (which the
    policy store tolerates, as ``MediaLake::Templates`` already demonstrates), never
    to an unparseable one.
    """
    mapped = _RESOURCE_ENTITY_TYPES.get(resource_type.lower())
    if mapped:
        return mapped
    # Split on any non-identifier character, then PascalCase the parts:
    # ``entity-views`` -> ``EntityViews``, ``foo_bar`` -> ``FooBar``.
    parts = [part for part in re.split(r"[^0-9A-Za-z]+", resource_type) if part]
    if not parts:
        # Nothing usable at all — a noun that is entirely punctuation. Name it
        # explicitly rather than emitting ``MediaLake::``, which is also unparseable.
        return "MediaLake::Unknown"
    suffix = "".join(part[:1].upper() + part[1:] for part in parts)
    # A Cedar identifier cannot begin with a digit.
    if suffix[0].isdigit():
        suffix = f"N{suffix}"
    return f"MediaLake::{suffix}"


class AVPClient:
    """Client for Amazon Verified Permissions authorization decisions."""

    def __init__(self):
        """Initialize AVP client."""
        self.client = boto3.client("verifiedpermissions")
        self.policy_store_id = os.environ.get("AVP_POLICY_STORE_ID", "")

        # Initialize cache layers
        self.memory_cache = MemoryCache(maxsize=1000, ttl=300)  # L1: 5 min TTL
        self.dynamodb_cache = DynamoDBCache()  # L4: 1 hour TTL

        if not self.policy_store_id:
            logger.warning("AVP_POLICY_STORE_ID not set, authorization will fail")

    async def is_authorized(
        self,
        principal: Principal,
        action: str,
        resource_type: str,
        resource_id: str,
        resource_attributes: dict | None = None,
        context: dict | None = None,
    ) -> AVPDecision:
        """Check if principal is authorized to perform action on resource.

        Args:
            principal: Principal requesting authorization
            action: Action to perform (e.g., "assets:read")
            resource_type: Type of resource (e.g., "Asset")
            resource_id: Resource identifier
            resource_attributes: Optional resource attributes for ABAC
            context: Optional additional context

        Returns:
            AVPDecision with allow/deny decision and reasons

        Raises:
            Exception: If AVP call fails
        """
        # Build cache key. Include the resolved resource attributes
        # (owner / true resource tenant) so a changed owner cannot serve a stale
        # ALLOW keyed only by {principal, action, resource} until TTL.
        cache_key = build_cache_key(
            tenant_id=principal.tenant_id,
            principal_type=principal.principal_type.value,
            principal_id=principal.principal_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_attributes=resource_attributes,
        )

        # Check L1 cache (memory)
        cached = self.memory_cache.get(cache_key)
        if cached:
            logger.debug("Authorization decision from L1 cache", extra={"cache_key": cache_key})
            return AVPDecision(
                decision=cached.decision,
                reasons=cached.reasons,
                errors=[],
            )

        # Check L4 cache (DynamoDB) — DISABLED by default (Errata B: no DynamoDB
        # caching in the authorization path). Only consulted when the operator
        # explicitly re-enables it via ENABLE_L4_DECISION_CACHE.
        if ENABLE_L4_DECISION_CACHE:
            cached = self.dynamodb_cache.get(cache_key)
            if cached:
                logger.debug("Authorization decision from L4 cache", extra={"cache_key": cache_key})
                # Promote to L1
                self.memory_cache.set(cache_key, cached)
                return AVPDecision(
                    decision=cached.decision,
                    reasons=cached.reasons,
                    errors=[],
                )

        # No cache hit, call AVP
        logger.info(
            "Calling AVP for authorization decision",
            extra={
                "principal_id": principal.principal_id,
                "action": action,
                "resource": f"{resource_type}:{resource_id}",
            },
        )

        decision = await self._call_avp(
            principal, action, resource_type, resource_id, resource_attributes, context
        )

        # Only cache successful AVP calls (not errors)
        # Don't cache if there were errors (like IAM AccessDeniedException)
        if not decision.errors:
            cache_entry = CacheEntry(
                decision=decision.decision,
                reasons=decision.reasons,
                policy_ids=[],  # AVP doesn't return policy IDs in IsAuthorized
                created_at=datetime.utcnow().isoformat() + "Z",
                ttl=int(datetime.utcnow().timestamp()) + 3600,
            )

            self.memory_cache.set(cache_key, cache_entry)
            # L4 write DISABLED by default (Errata B — no DynamoDB caching in
            # the authorization path). Gated so it can be re-enabled without a
            # code change; the default path never writes DynamoDB.
            if ENABLE_L4_DECISION_CACHE:
                self.dynamodb_cache.set(cache_key, cache_entry)
        else:
            logger.warning(
                "Not caching AVP decision due to errors",
                extra={"errors": decision.errors, "cache_key": cache_key},
            )

        return decision

    async def _call_avp(
        self,
        principal: Principal,
        action: str,
        resource_type: str,
        resource_id: str,
        resource_attributes: dict | None = None,
        context: dict | None = None,
    ) -> AVPDecision:
        """Call AVP IsAuthorized API.

        Args:
            principal: Principal requesting authorization
            action: Action to perform
            resource_type: Type of resource
            resource_id: Resource identifier
            resource_attributes: Optional resource attributes
            context: Optional context

        Returns:
            AVPDecision

        Raises:
            Exception: If AVP call fails
        """
        if not self.policy_store_id:
            logger.error("AVP_POLICY_STORE_ID not configured")
            return AVPDecision(
                decision=Decision.DENY,
                reasons=["AVP not configured"],
                errors=[{"message": "Authorization service not configured"}],
            )

        try:
            # Build principal entity reference
            principal_entity_type = f"MediaLake::{principal.principal_type.value.capitalize()}"
            principal_entity = {
                "entityType": principal_entity_type,
                "entityId": principal.principal_id,
            }

            # Parse action (e.g., "me:read" -> action_id = "read")
            action_parts = action.split(":", 1)
            action_id = action_parts[1] if len(action_parts) > 1 else action

            # Build resource entity reference.
            #
            # The route layer supplies the PLURAL route noun (e.g. "assets",
            # "collections"), but the STRICT-validated Cedar schema declares
            # SINGULAR entity types (``MediaLake::Asset``) and each action's
            # ``appliesTo`` lists only those singular types. Sending a plural
            # ``MediaLake::Assets`` would fail STRICT schema validation, and
            # ``_call_avp`` turns any validation error into a fail-secure DENY —
            # which would make the ``TenantMemberGeneralAccessPolicy``
            # (and every other resource permit) impossible to satisfy. Map the
            # known route nouns to their schema entity types; anything not in the
            # schema falls back to a capitalized singular form.
            resource_entity_type = _resolve_resource_entity_type(resource_type)
            resource_entity = {
                "entityType": resource_entity_type,
                "entityId": resource_id,
            }

            # The principal's parents are its teams in the active tenant
            # (custom:teams), as MediaLake::Group entities, so team-scoped Cedar
            # policies (owner_team, shared_with_teams, upload allow-lists) can
            # match. Cognito groups are not used: they are pool-wide names.
            group_type = "MediaLake::Group"
            parent_group_names: list[str] = []
            for name in principal.teams:
                if name and name not in parent_group_names:
                    parent_group_names.append(name)

            parent_identifiers = [
                {"entityType": group_type, "entityId": name} for name in parent_group_names
            ]

            # Build entities list with attributes for policy evaluation
            entities = [
                # Principal entity with attributes + group membership (parents)
                {
                    "identifier": {
                        "entityType": principal_entity_type,
                        "entityId": principal.principal_id,
                    },
                    "attributes": {
                        "tenant_id": {"string": principal.tenant_id},
                        # PlatformOperatorFullAccessPolicy keys on this. Only the
                        # platform.*:* scope sets it; team or group names never do.
                        "platform_operator": {
                            "boolean": "platform.*:*" in (principal.permissions or [])
                        },
                    },
                    "parents": parent_identifiers,
                },
            ]

            # Declare each parent Group entity. The Cedar schema marks
            # Group.tenant_id as required, so a STRICT-validated store rejects a
            # bare group reference — every group entity must carry tenant_id.
            for name in parent_group_names:
                entities.append(
                    {
                        "identifier": {"entityType": group_type, "entityId": name},
                        "attributes": {"tenant_id": {"string": principal.tenant_id}},
                    }
                )

            # Build resource entity attributes based on resource type.
            #
            # RBAC+ABAC permit-only: tenant_id is ALWAYS present —
            # the tenant-isolation forbid and the TenantMemberGeneralAccessPolicy
            # both key off it, and the STRICT schema marks resource.tenant_id
            # ``required: True`` (authorization_stack.py) — omitting it fails
            # validation → fail-secure DENY, a silent over-deny. So it is never
            # dropped.
            #
            # Arm the dormant tenant-mismatch forbid: the resource
            # tenant is the caller-supplied ``resource_attributes["tenant_id"]``
            # WHEN the caller knows it (independent of the claim), else it falls
            # back to ``principal.tenant_id``. This is what makes
            # ``TenantIsolationPolicyV2`` (``principal.tenant_id !=
            # resource.tenant_id``) capable of firing on a genuine cross-tenant
            # request: before this, the resource tenant was defined to equal the
            # principal tenant, so the inequality was structurally unsatisfiable
            # and the forbid was dormant. The claim tenant remains only the
            # *interim* default — resolving an arbitrary resource's TRUE tenant at
            # decision time (a fetch with timeout + circuit-breaker) is done in resource_attributes;
            # this code merely honors a resource tenant the caller already has.
            resource_tenant_id = _extract_resource_tenant(resource_attributes)
            resource_attributes_typed = {
                "tenant_id": {"string": resource_tenant_id or principal.tenant_id},
            }

            # UserProfile carries user_id = principal so SelfAccessPolicyV2 can
            # fire for the caller's own /me/* profile. This is a genuine, known
            # relationship (the resource_id IS the principal id), NOT a fabricated
            # attribute — keep it.
            if resource_type.lower() == "userprofile":
                resource_attributes_typed["user_id"] = {
                    "entityIdentifier": {
                        "entityType": principal_entity_type,
                        "entityId": principal.principal_id,
                    }
                }
            # Real owner resolution at decision time. When (and ONLY
            # when) the caller resolved a concrete resource ``owner`` from the
            # resource row (resource_attributes.py's fetch), set it as a typed entity reference
            # so ``OwnerFullAccessPolicyV2`` (``resource has owner &&
            # resource.owner == principal``) can fire for the genuine owner. The
            # resolved owner id is a principal-type id, so it references the same
            # entity type as the principal (e.g. ``MediaLake::User``).
            #
            # When the caller did NOT resolve an owner (a resource type whose row
            # carries no owner column — e.g. Asset — or a route that did not
            # fetch), ``owner`` stays OMITTED. The STRICT Cedar schema marks
            # resource ``owner`` optional (required: False), so an absent owner
            # makes ``resource has owner`` evaluate false and
            # OwnerFullAccessPolicyV2 does not fire — in-tenant access is instead
            # granted by TenantMemberGeneralAccessPolicy (the coarse capability
            # having already been enforced at the edge). This preserves the Story
            # 2.3 fix: we NEVER declare ``owner = principal`` as a blanket default
            # (which would make the owner policy a universal in-tenant permit).
            resolved_owner = _extract_resource_owner(resource_attributes)
            if resolved_owner is not None:
                resource_attributes_typed["owner"] = {
                    "entityIdentifier": {
                        "entityType": principal_entity_type,
                        "entityId": resolved_owner,
                    }
                }

            # Team owner + additive sharing maps. Emitted ONLY
            # when the resolver supplied them (owner/share-aware types), so an
            # absent attribute keeps OwnerTeamFullAccessPolicy / SharedResource
            # AccessPolicy dormant (STRICT schema marks all three optional). A
            # team owner + shared teams are Group entities; shared users are the
            # principal entity type (User). Plain string values in
            # resource_attributes (from the handler); type them here.
            if resource_attributes:
                owner_team = resource_attributes.get("owner_team")
                if isinstance(owner_team, str) and owner_team:
                    resource_attributes_typed["owner_team"] = {
                        "entityIdentifier": {"entityType": group_type, "entityId": owner_team}
                    }
                shared_users = resource_attributes.get("shared_with_users")
                if isinstance(shared_users, list) and shared_users:
                    resource_attributes_typed["shared_with_users"] = {
                        "set": [
                            {
                                "entityIdentifier": {
                                    "entityType": principal_entity_type,
                                    "entityId": str(uid),
                                }
                            }
                            for uid in shared_users
                        ]
                    }
                shared_teams = resource_attributes.get("shared_with_teams")
                if isinstance(shared_teams, list) and shared_teams:
                    resource_attributes_typed["shared_with_teams"] = {
                        "set": [
                            {"entityIdentifier": {"entityType": group_type, "entityId": str(tid)}}
                            for tid in shared_teams
                        ]
                    }
                # Declared-route authorization: per-target upload allow-lists
                # (Connector / UploadAlias). Same entity-set shape as the
                # shared_with_* maps; consumed by UploadTargetAccessPolicy.
                upload_access = resource_attributes.get("upload_access")
                if isinstance(upload_access, str) and upload_access:
                    resource_attributes_typed["upload_access"] = {"string": upload_access}
                upload_users = resource_attributes.get("upload_allowed_users")
                if isinstance(upload_users, list) and upload_users:
                    resource_attributes_typed["upload_allowed_users"] = {
                        "set": [
                            {
                                "entityIdentifier": {
                                    "entityType": principal_entity_type,
                                    "entityId": str(uid),
                                }
                            }
                            for uid in upload_users
                        ]
                    }
                upload_teams = resource_attributes.get("upload_allowed_teams")
                if isinstance(upload_teams, list) and upload_teams:
                    resource_attributes_typed["upload_allowed_teams"] = {
                        "set": [
                            {"entityIdentifier": {"entityType": group_type, "entityId": str(tid)}}
                            for tid in upload_teams
                        ]
                    }

            # Add resource entity
            entities.append(
                {
                    "identifier": {
                        "entityType": resource_entity_type,
                        "entityId": resource_id,
                    },
                    "attributes": resource_attributes_typed,
                }
            )

            # Build request
            request_params = {
                "policyStoreId": self.policy_store_id,
                "principal": principal_entity,
                "action": {
                    "actionType": "MediaLake::Action",
                    "actionId": action_id,
                },
                "resource": resource_entity,
                "entities": {"entityList": entities},
            }

            # Add context if provided - values must be typed
            if context:
                typed_context = {}
                for key, value in context.items():
                    if isinstance(value, str):
                        typed_context[key] = {"string": value}
                    elif isinstance(value, bool):
                        typed_context[key] = {"boolean": value}
                    elif isinstance(value, int):
                        typed_context[key] = {"long": value}
                    elif isinstance(value, list):
                        typed_context[key] = {"set": [{"string": str(v)} for v in value]}
                    else:
                        typed_context[key] = {"string": str(value)}
                request_params["context"] = {"contextMap": typed_context}

            logger.info(
                "AVP request details",
                extra={
                    "policy_store_id": self.policy_store_id,
                    "principal": principal_entity,
                    "action": request_params["action"],
                    "resource": resource_entity,
                    "entity_count": len(entities),
                },
            )

            # Call AVP
            response = self.client.is_authorized(**request_params)

            # Parse response
            decision_str = response.get("decision", "DENY")
            decision = Decision.ALLOW if decision_str == "ALLOW" else Decision.DENY

            # Extract determining policies
            determining_policies = response.get("determiningPolicies", [])
            reasons = [
                f"Policy {p.get('policyId')} determined {decision_str}"
                for p in determining_policies
            ]

            # Extract errors
            errors = response.get("errors", [])

            logger.info(
                "AVP decision received",
                extra={
                    "decision": decision.value,
                    "reasons": reasons,
                    "error_count": len(errors),
                },
            )

            return AVPDecision(
                decision=decision,
                reasons=reasons if reasons else ["No determining policies"],
                errors=errors,
            )

        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "Unknown")
            error_msg = e.response.get("Error", {}).get("Message", str(e))

            logger.error(
                "AVP API error",
                extra={
                    "error_code": error_code,
                    "error_message": error_msg,
                    "principal_id": principal.principal_id,
                    "principal_type": principal_entity_type,
                    "action": action,
                    "action_id": action_id,
                    "resource_type": resource_entity_type,
                    "resource_id": resource_id,
                    "policy_store_id": self.policy_store_id,
                },
            )

            # Return DENY on error (fail-secure)
            return AVPDecision(
                decision=Decision.DENY,
                reasons=[f"Authorization service error: {error_code}"],
                errors=[{"code": error_code, "message": error_msg}],
            )

        except Exception as e:
            logger.error(
                "Unexpected error calling AVP",
                extra={"error": str(e), "principal_id": principal.principal_id},
            )

            # Return DENY on error (fail-secure)
            return AVPDecision(
                decision=Decision.DENY,
                reasons=["Authorization service error"],
                errors=[{"message": str(e)}],
            )

    def invalidate_cache(self, tenant_id: str | None = None, cache_key: str | None = None) -> None:
        """Invalidate authorization cache.

        Args:
            tenant_id: Invalidate all entries for tenant (optional)
            cache_key: Invalidate specific cache key (optional)
        """
        if cache_key:
            self.memory_cache.delete(cache_key)
            self.dynamodb_cache.delete(cache_key)
            logger.info("Invalidated cache entry", extra={"cache_key": cache_key})

        elif tenant_id:
            # For memory cache, we need to clear all (or implement prefix scan)
            self.memory_cache.clear()
            self.dynamodb_cache.invalidate_tenant(tenant_id)
            logger.info("Invalidated tenant cache", extra={"tenant_id": tenant_id})

        else:
            self.memory_cache.clear()
            logger.info("Cleared all memory cache")
