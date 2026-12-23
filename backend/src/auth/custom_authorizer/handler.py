"""Main Lambda handler for custom authorizer.

This function runs with PROVISIONED CONCURRENCY, so it is deployed behind a
published version and a ``live`` alias rather than updated in place. Two
consequences worth knowing before editing:

* A deploy must be able to publish a NEW version. Lambda refuses to publish one
  whose extracted code is byte-identical to the previous version, so a
  configuration-only change (env vars, layers) cannot produce a version on its
  own. The Lambda constructs hash the asset by SOURCE for this reason — see
  ``infra/constructs/compute/python_lambda.py`` — which keeps a no-op rebuild
  from asking CloudFormation for a version Lambda will reject.
* Because every request to the platform passes through here, a failed deploy of
  this function rolls back the whole ApiStack, including unrelated resources in
  the same change set.
"""

import os
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from audit_emitter import emit_authorization_decision
from avp_client import AVPClient
from collection_authz import is_collection_noun, resolve_collection_access
from models import (
    AuthorizerEvent,
    Decision,
    ForbiddenError,
    InvalidAPIKeyError,
    InvalidSignatureError,
    InvalidTokenError,
    Principal,
    PrincipalType,
    RateLimitError,
)
from policy_generator import PolicyGenerator
from resource_attributes import RESOLVER, FetchStatus
from severity_policy import compute_severity, should_emit
from strategies.api_key_strategy import APIKeyStrategy, api_key_resource_allowed
from strategies.base import BaseAuthStrategy
from strategies.gateway_client_strategy import DependencyError, GatewayClientStrategy
from strategies.iam_strategy import IAMStrategy
from strategies.jwt_strategy import JWTStrategy
from tenant_setting_gates import tenant_setting_enabled

# Initialize AWS Lambda Powertools
logger = Logger()
tracer = Tracer()

# Initialize strategies (reused across invocations)
STRATEGIES: list[BaseAuthStrategy] = [
    # First: a gateway client's token is also a Bearer JWT.
    GatewayClientStrategy(),
    JWTStrategy(),
    IAMStrategy(),
    APIKeyStrategy(),
]

# Initialize AVP client (reused across invocations)
AVP_CLIENT = AVPClient()

# Configuration
ENABLE_AVP_AUTHORIZATION = os.environ.get("ENABLE_AVP_AUTHORIZATION", "false").lower() == "true"

# The audit PutEvents (~12 ms) runs on this one background thread, started as
# soon as a decision is final, so it overlaps grants resolution and policy
# generation instead of following them. Every path joins it before returning,
# because Lambda freezes the container once the handler returns and an
# unfinished call could be lost. The join is bounded so a slow EventBridge never
# holds a request for long; one worker keeps the calls in order.
_AUDIT_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="authz-audit")
AUDIT_JOIN_TIMEOUT_SECONDS = 0.25


def _actor_label(principal: Principal | None) -> str:
    """The decision's actor label: the person's display name, else their email."""
    if principal is None:
        return ""
    return (principal.display_name or principal.email or "").strip()


@logger.inject_lambda_context
# No automatic response capture: the response is the IAM policy plus the request
# context (tenant, teams, permissions, metadata grants, run ids). X-Ray gets
# _traced_decision's summary instead: the effect, the principal type and the
# context key NAMES, never their values.
@tracer.capture_lambda_handler(capture_response=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Lambda handler for custom authorizer.

    Args:
        event: API Gateway authorizer event
        context: Lambda context

    Returns:
        API Gateway authorizer response (IAM policy + context)
    """
    start_time = time.time()
    correlation_id = str(uuid.uuid4())
    # The gateway path sets runId, tenantId and traceId; a container
    # serves many callers, so no previous request's keys survive into this one.
    logger.remove_keys(["runId", "tenantId", "traceId"])

    # Hoisted so the ForbiddenError handler can audit the deny with the
    # authenticated principal (AC #3: emit an audit event on deny as well as
    # permit). Remains None if the deny happened before/at authentication.
    principal: Principal | None = None
    # The audit emission started for this request, joined before every return.
    pending_audit: Future | None = None

    logger.info(
        "Authorizer invoked",
        extra={
            "correlation_id": correlation_id,
            "request_id": context.aws_request_id,
            "method_arn": event.get("methodArn"),
        },
    )

    try:
        # Parse event
        auth_event = AuthorizerEvent(**event)

        # Extract headers (case-insensitive)
        # API Gateway can send headers in different formats:
        # - REQUEST authorizer: headers dict or multiValueHeaders
        # - TOKEN authorizer: authorizationToken field
        raw_headers = auth_event.headers or {}
        if isinstance(raw_headers, dict) and raw_headers:
            headers = {k.lower(): v for k, v in raw_headers.items()}
        elif auth_event.multi_value_headers:
            # Use first value from multiValueHeaders
            headers = {k.lower(): v[0] for k, v in auth_event.multi_value_headers.items() if v}
        else:
            headers = {}

        # Handle TOKEN authorizer format (authorizationToken in event)
        if not headers.get("authorization") and auth_event.authorization_token:
            token = auth_event.authorization_token
            # TOKEN authorizer may send raw JWT or "Bearer <token>"
            # Normalize to "Bearer <token>" for strategy matching
            if not token.lower().startswith("bearer "):
                token = f"Bearer {token}"
            headers["authorization"] = token

        logger.debug(
            "Extracted headers",
            extra={"header_keys": list(headers.keys()), "correlation_id": correlation_id},
        )

        # Extract source IP for API key validation
        source_ip = auth_event.request_context.get("identity", {}).get("sourceIp")

        # Resolve whether this route admits a token with no tenant claim BEFORE
        # authenticating, since that is where a tenantless JWT is rejected. Only
        # the exact patterns in route_permissions.TENANTLESS_ROUTES qualify.
        from route_permissions import is_tenantless_route

        _pre_method, _pre_path = _extract_method_and_path(auth_event.method_arn or "")
        allow_missing_tenant = is_tenantless_route(_pre_method, _pre_path)

        # Detect and execute authentication strategy
        for strategy in STRATEGIES:
            if strategy.can_handle(headers):
                logger.info(
                    "Using authentication strategy",
                    extra={
                        "strategy": strategy.strategy_type.value,
                        "correlation_id": correlation_id,
                    },
                )

                # Authenticate (async in sync wrapper for now)
                import asyncio

                principal = asyncio.run(
                    strategy.authenticate(
                        headers,
                        source_ip=source_ip,
                        request_context=auth_event.request_context,
                        allow_missing_tenant=allow_missing_tenant,
                        method_arn=auth_event.method_arn or "",
                    )
                )
                break

        if not principal:
            logger.warning(
                "No authentication strategy matched", extra={"headers": list(headers.keys())}
            )
            raise InvalidTokenError("No valid authentication credentials provided")

        logger.info(
            "Authentication successful",
            extra={
                "principal_id": principal.principal_id,
                "principal_type": principal.principal_type.value,
                "tenant_id": principal.tenant_id,
                "auth_strategy": principal.auth_strategy.value,
                "correlation_id": correlation_id,
            },
        )

        # Fail-closed default: after authentication the
        # working decision defaults to DENY. An affirmative permit is granted ONLY
        # where one is proven — a satisfied route capability, a sanctioned
        # permission-less (``None``) route, or (when AVP is on) an AVP ALLOW. Any
        # path that reaches policy generation without an affirmative permit yields
        # a Deny policy. (Was ``Decision.ALLOW`` — a fail-open default that only
        # mattered because AVP-on happened to be a second net.)
        decision = Decision.DENY
        avp_reasons = []

        # --- Route-level permission check (JWT custom:permissions) ---
        from route_permissions import (
            RELEASE_FLAGS_READER_SERVICE,
            get_required_permission,
            release_flags_reader_may_call,
        )

        _action, _resource_type, _resource_id = _parse_method_arn(auth_event.method_arn)
        # Build path from method ARN: arn:...:restapi-id/stage/METHOD/resource/path
        arn_parts = auth_event.method_arn.split("/")
        # arn_parts: [arn:...:restapi-id, stage, METHOD, resource, path, ...]
        http_method = arn_parts[2] if len(arn_parts) > 2 else "GET"
        resource_path = "/".join(arn_parts[3:]) if len(arn_parts) > 3 else ""

        # API-key resource scopes are a second, independent ceiling on top of
        # allowedActions. They are persisted as API path globs (for example
        # ``assets/*``). Previously they were copied into metadata and never read,
        # so a key advertised as asset-scoped could operate on every resource its
        # action list opened.
        if principal.auth_strategy.value == "api_key":
            allowed_resources = principal.metadata.get("allowed_resources") or []
            if not api_key_resource_allowed(resource_path, allowed_resources):
                logger.warning(
                    "API key resource scope denied",
                    extra={
                        "principal_id": principal.principal_id,
                        "resource_path": resource_path,
                        "correlation_id": correlation_id,
                    },
                )
                raise ForbiddenError("API key is not allowed to access this resource")

        # ``release-flags-reader`` is bound to nearly every role of the deployment, so it
        # is worth exactly one route. Decided before the route table: the permission-less
        # routes below would otherwise let it through.
        if (
            principal.principal_type == PrincipalType.SERVICE
            and principal.principal_id == RELEASE_FLAGS_READER_SERVICE
            and not release_flags_reader_may_call(http_method, resource_path)
        ):
            logger.warning(
                "Release flags reader denied outside the flag read",
                extra={
                    "principal_id": principal.principal_id,
                    "http_method": http_method,
                    "resource_path": resource_path,
                    "correlation_id": correlation_id,
                },
            )
            raise ForbiddenError("The release flags reader may only read release flags")

        required_permission = get_required_permission(http_method, resource_path)

        # Fail-closed contract for the THREE return kinds of get_required_permission
        # (this is the crux; get the two sentinels right):
        #   "NOT_FOUND" → DENY (no implicit allow): route is genuinely absent
        #                 from the table. Denied HERE, before the AVP block, so an
        #                 unmapped route is denied even when AVP is on (an unmapped
        #                 route has no meaningful Cedar action to evaluate).
        #   None        → deliberate permission-less OPEN route (locked set — see
        #                 guardrail test_permissionless_routes_allowlist.py). This is
        #                 the ONE place a non-capability affirmative permit is
        #                 granted: set decision = ALLOW so the route still works when
        #                 AVP is off. When AVP is on, the AVP block below remains
        #                 authoritative and may still DENY.
        #   capability  → RBAC check: grant ALLOW on pass, ForbiddenError on miss.
        if required_permission == "NOT_FOUND":
            logger.warning(
                "Unmapped route denied (fail-closed default)",
                extra={
                    "principal_id": principal.principal_id,
                    "principal_type": principal.principal_type.value,
                    "http_method": http_method,
                    "resource_path": resource_path,
                    "correlation_id": correlation_id,
                },
            )
            raise ForbiddenError(f"Unmapped route: {http_method} {resource_path}")

        if required_permission is None:
            # Sanctioned permission-less route (self-service /me, onboarding reads,
            # IAM-SigV4 internal routes). Its real gate lives downstream /
            # at the network-IAM tier; the edge grants the affirmative permit that
            # the flipped default would otherwise deny. Bounded by the
            # allowlist guardrail — a NEW None route cannot be added without a
            # reviewed allowlist change.
            decision = Decision.ALLOW
            logger.info(
                "Permission-less route permitted (sanctioned None route)",
                extra={
                    "http_method": http_method,
                    "resource_path": resource_path,
                    "principal_type": principal.principal_type.value,
                    "correlation_id": correlation_id,
                },
            )
        else:
            # Route requires a capability. This is enforced for BOTH humans
            # (JWT custom:permissions) and services (IAM — the ServiceIdentity's
            # configured allowed_actions). For services, execute-api:Invoke is the
            # network gate; capability scoping is enforced on TOP of it, not
            # bypassed — so an unconfigured service (allowed_actions=[]) is denied.
            granted_permissions = set(principal.permissions) if principal.permissions else set()

            # A few service-only routes are also opened by one other narrow
            # capability (route_permissions.ROUTE_ALTERNATIVE_PERMISSIONS); the
            # handler behind them checks that caller against what it acts on.
            from route_permissions import get_alternative_permissions, get_required_tenant_setting

            satisfied = _evaluate_permission(granted_permissions, required_permission) or any(
                _evaluate_permission(granted_permissions, alternative)
                for alternative in get_alternative_permissions(http_method, resource_path)
            )
            if not satisfied:
                logger.warning(
                    "Permission denied",
                    extra={
                        "principal_id": principal.principal_id,
                        "principal_type": principal.principal_type.value,
                        "required": required_permission,
                        "granted_permissions_count": len(granted_permissions),
                        "correlation_id": correlation_id,
                    },
                )
                raise ForbiddenError(f"Missing required permission: {required_permission}")

            # Tenant setting gate: a few routes (creating and rotating an API key) also need
            # a tenant setting to be ON for the caller's tenant. Checked only after the
            # permission check passed, and only for the routes in
            # ``route_permissions.ROUTE_TENANT_SETTING_GATES``. Fails closed: a setting that
            # cannot be read refuses.
            required_setting = get_required_tenant_setting(http_method, resource_path)
            if required_setting is not None and not tenant_setting_enabled(
                required_setting, principal.tenant_id
            ):
                logger.warning(
                    "Tenant setting is off or unreadable — route refused",
                    extra={
                        "principal_id": principal.principal_id,
                        "tenant_id": principal.tenant_id,
                        "setting": required_setting,
                        "correlation_id": correlation_id,
                    },
                )
                raise ForbiddenError(f"Tenant setting is turned off: {required_setting}")

            # Affirmative permit: the satisfied coarse capability grants ALLOW for
            # the edge RBAC tier. AVP (when on) may still overwrite it.
            decision = Decision.ALLOW
            logger.info(
                "Permission check passed",
                extra={
                    "required": required_permission,
                    "principal_type": principal.principal_type.value,
                    "correlation_id": correlation_id,
                },
            )

        if ENABLE_AVP_AUTHORIZATION:
            # Extract action and resource from method ARN
            action, resource_type, resource_id = _parse_method_arn(auth_event.method_arn)

            # Self-profile routes (every /me route, notification self-service and the
            # tenantless invitation bootstrap) act on the caller's own state, so Cedar
            # decides them against the caller's UserProfile (SelfAccessPolicyV2). The
            # action is read for GET and update for every write: the STRICT schema
            # declares UserProfile only for those two, so a create/delete request is
            # rejected outright (see route_permissions.self_profile_action).
            from route_permissions import is_self_profile_route, self_profile_action

            if is_self_profile_route(http_method, resource_path):
                resource_type = "UserProfile"
                resource_id = principal.principal_id
                action = f"userprofile:{self_profile_action(http_method)}"

            # Declared-route authorization: when the matched route DECLARES its Cedar
            # resource, the entity type, instance id (bound from the declared
            # pattern wildcard), and actionId come from the declaration — the
            # first-segment inference above is overridden. Attribute resolution
            # for declared entities runs through the entity-keyed specs (no
            # collection_literals guessing) and stays fail-closed.
            from route_permissions import get_route_auth

            declared = get_route_auth(http_method, resource_path)
            if declared is not None:
                route_spec, declared_id = declared
                resource_type = route_spec.resource_entity
                resource_id = declared_id
                if route_spec.cedar_action:
                    action = f"{route_spec.resource_entity.lower()}:{route_spec.cedar_action}"

            # Resolve the resource's REAL owner + true tenant at
            # decision time, bounded by a timeout + circuit breaker, and fail
            # CLOSED on every fetch failure. For list/create ("*"), /me
            # (UserProfile), and unmodelled types the resolver returns NO_FETCH
            # and we call AVP exactly as before. On a resolved outcome we pass
            # ``resource_attributes`` so TenantIsolationPolicyV2 sees the true
            # tenant and OwnerFullAccessPolicyV2 sees the real owner. On any
            # fetch failure (timeout / breaker-open / not-found / error /
            # missing required attribute) we raise ForbiddenError BEFORE any AVP
            # round-trip — never proceeding with a claim-tenant fallback or an
            # omitted owner that could yield a spurious in-tenant ALLOW.
            resource_attributes: dict[str, Any] | None = None
            if is_collection_noun(resource_type):
                # Collections: the caller's level comes from Auth's own projection of
                # the access facts (the collection's row and its ancestors), never from
                # the Collections table. Fail-closed like every other fetch. A declared
                # Collection entity takes the same path.
                attr_outcome = resolve_collection_access(principal, resource_id)
            elif declared is not None:
                from resource_attributes import resolve_declared_entity

                attr_outcome = resolve_declared_entity(
                    entity_type=resource_type,
                    resource_id=resource_id,
                    claim_tenant_id=principal.tenant_id,
                )
            else:
                attr_outcome = RESOLVER.resolve(
                    resource_type=resource_type,
                    resource_id=resource_id,
                    claim_tenant_id=principal.tenant_id,
                )
            if attr_outcome.is_deny:
                logger.warning(
                    "Resource-attribute fetch failed — denying (fail-closed)",
                    extra={
                        "reason": attr_outcome.reason,
                        "status": attr_outcome.status.value,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "correlation_id": correlation_id,
                    },
                )
                raise ForbiddenError(
                    f"Access denied: resource attribute unresolved ({attr_outcome.reason})"
                )
            if is_collection_noun(resource_type) and attr_outcome.status == FetchStatus.NO_FETCH:
                # No collection instance (list, create, literal sub-path): mark the route so
                # the Cedar no-access forbid does not read the missing level as "none".
                resource_attributes = {"collection_route": True}
            if attr_outcome.is_resolved:
                resource_attributes = {"tenant_id": attr_outcome.tenant_id}
                if attr_outcome.owner:
                    resource_attributes["owner"] = attr_outcome.owner
                # A collection carries one computed attribute: the caller's access
                # level. Cedar tests it; it never sees owners, teams or grants. The
                # fingerprint (ids, versions and path versions of the rows used) goes
                # into the decision-cache key and is not sent to Cedar.
                if attr_outcome.access_level:
                    resource_attributes["access_level"] = attr_outcome.access_level
                if attr_outcome.access_fingerprint:
                    resource_attributes["access_fingerprint"] = attr_outcome.access_fingerprint
                if attr_outcome.access_uncacheable:
                    resource_attributes["access_uncacheable"] = True
                # Declared-route authorization: the target's upload access mode
                # and allow-lists, consumed by UploadTargetAccessPolicy.
                if attr_outcome.upload_access:
                    resource_attributes["upload_access"] = attr_outcome.upload_access
                if attr_outcome.upload_allowed_users:
                    resource_attributes["upload_allowed_users"] = attr_outcome.upload_allowed_users
                if attr_outcome.upload_allowed_teams:
                    resource_attributes["upload_allowed_teams"] = attr_outcome.upload_allowed_teams

            logger.info(
                "Calling AVP for authorization",
                extra={
                    "action": action,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "correlation_id": correlation_id,
                },
            )

            import asyncio

            avp_decision = asyncio.run(
                AVP_CLIENT.is_authorized(
                    principal=principal,
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    resource_attributes=resource_attributes,
                    context={"correlation_id": correlation_id},
                )
            )

            decision = avp_decision.decision
            avp_reasons = avp_decision.reasons

            if decision == Decision.DENY:
                logger.warning(
                    "Authorization denied by AVP",
                    extra={
                        "principal_id": principal.principal_id,
                        "reasons": avp_reasons,
                        "correlation_id": correlation_id,
                    },
                )
                raise ForbiddenError(f"Access denied: {', '.join(avp_reasons)}")

        # The decision is final here: grants resolution and policy generation
        # never raise (both fall back to an empty grant set), so the audit is
        # started now and overlaps them. ``duration_ms`` is the time to decision.
        duration_ms = int((time.time() - start_time) * 1000)
        pending_audit = _log_audit_event(
            principal=principal,
            action=_parse_method_arn(auth_event.method_arn)[0],
            resource=auth_event.method_arn,
            decision=decision,
            reasons=avp_reasons,
            correlation_id=correlation_id,
            request_id=context.aws_request_id,
            duration_ms=duration_ms,
        )

        # Resolve the principal's effective metadata grants (Schema Service
        # / B3.2). NEW machinery: a scoped permissions-table read, memoised
        # in this container for at most 60 s (Errata B, revised) — user permissions ride the
        # JWT today, so the authorizer has never read the permissions store for
        # users. Only resolved on an affirmative permit (a Deny carries no
        # context downstream). Bounded by a 4 KB budget; on overflow the field
        # is the empty string and scope owners fall back to a permissions-store
        # read (B3.4's wiring). Failure yields "[]"/"" — never breaks auth.
        metadata_grants_field = "[]"
        if decision == Decision.ALLOW:
            from grants_resolver import resolve_grants_context_field, resolve_member_role

            # The member's role carries their baseline permission set (a ROLE
            # assignment). Read for users, and for the human behind a gateway
            # agent call (whose teams already ride along); never for a service
            # acting as itself or on the explicit on-behalf-of contract, which
            # carry no membership.
            role_holder = _membership_holder(principal)
            if role_holder and not principal.member_role:
                principal.member_role = resolve_member_role(principal.tenant_id, role_holder)
            metadata_grants_field = resolve_grants_context_field(
                tenant_id=principal.tenant_id,
                principal_id=principal.principal_id,
                teams=list(getattr(principal, "teams", []) or []),
                role=principal.member_role,
            )

        # Generate IAM policy
        response = PolicyGenerator.generate(
            principal=principal,
            method_arn=auth_event.method_arn,
            decision=decision,
            correlation_id=correlation_id,
            metadata_grants=metadata_grants_field,
            tenantless_route=allow_missing_tenant,
        )

        _join_audit(pending_audit, correlation_id)

        logger.info(
            "Authorization successful",
            extra={
                "principal_id": principal.principal_id,
                "decision": decision.value,
                "duration_ms": duration_ms,
                "correlation_id": correlation_id,
            },
        )

        return _traced_decision(response.model_dump(by_alias=True, exclude_none=True))

    except (InvalidTokenError, InvalidAPIKeyError, InvalidSignatureError) as e:
        # Authentication errors - return 401
        logger.warning(
            "Authentication failed",
            extra={
                "error_code": e.code,
                "error_message": e.message,
                "correlation_id": correlation_id,
            },
        )

        # Log audit event for failed authentication
        pending_audit = _log_audit_event(
            principal=None,
            action="authenticate",
            resource=event.get("methodArn", ""),
            decision=Decision.DENY,
            reasons=[e.message],
            correlation_id=correlation_id,
            request_id=context.aws_request_id,
            duration_ms=int((time.time() - start_time) * 1000),
        )
        _join_audit(pending_audit, correlation_id)

        # Raise "Unauthorized" to trigger API Gateway's UNAUTHORIZED response
        # The message after "Unauthorized" is logged but not exposed to client
        raise Exception("Unauthorized")

    except ForbiddenError as e:
        # Authorization errors - return 403
        logger.warning(
            "Authorization failed",
            extra={
                "error_code": e.code,
                "error_message": e.message,
                "correlation_id": correlation_id,
            },
        )

        # Audit the DENY (AC #3: emit on deny as well as permit). The principal
        # is the authenticated caller when authorization (not authentication)
        # failed; it is None only if the deny preceded authentication.
        pending_audit = _log_audit_event(
            principal=principal,
            action=_parse_method_arn(event.get("methodArn", ""))[0],
            resource=event.get("methodArn", ""),
            decision=Decision.DENY,
            reasons=[e.message],
            correlation_id=correlation_id,
            request_id=context.aws_request_id,
            duration_ms=int((time.time() - start_time) * 1000),
        )

        # For authorization failures, we return a Deny policy
        # This allows API Gateway to return 403 Forbidden via ACCESS_DENIED response
        response = PolicyGenerator.generate_deny(
            principal_id="unauthorized",
            method_arn=event.get("methodArn", ""),
            reason=e.message,
        )
        _join_audit(pending_audit, correlation_id)

        return _traced_decision(response.model_dump(by_alias=True, exclude_none=True))

    except RateLimitError as e:
        # Metering, not authorization: the caller authenticated fine and simply
        # sent too much. Handled separately from ForbiddenError so the audit trail
        # says "throttled" rather than "insufficient permissions" — otherwise a
        # runaway client is indistinguishable from a genuine permission problem,
        # which is the wrong thing to page on.
        #
        # This surfaces to the client as 403, NOT 429. A Lambda authorizer can only
        # yield 401 (by raising) or 403 (via a Deny policy); API Gateway's
        # THROTTLED / QUOTA_EXCEEDED 429 responses fire on usage-plan enforcement,
        # which an authorizer cannot trigger. A real 429 requires an API Gateway
        # usage plan at the edge. The distinction is kept in the logs and the audit
        # event so it stays diagnosable.
        logger.warning(
            "Rate limited",
            extra={
                "error_code": e.code,
                "error_message": e.message,
                "retry_after": e.retry_after,
                "correlation_id": correlation_id,
            },
        )

        pending_audit = _log_audit_event(
            principal=principal,
            action=_parse_method_arn(event.get("methodArn", ""))[0],
            resource=event.get("methodArn", ""),
            decision=Decision.DENY,
            reasons=[f"RATE_LIMITED: {e.message}"],
            correlation_id=correlation_id,
            request_id=context.aws_request_id,
            duration_ms=int((time.time() - start_time) * 1000),
        )

        response = PolicyGenerator.generate_deny(
            principal_id=principal.principal_id if principal else "rate-limited",
            method_arn=event.get("methodArn", ""),
            reason=e.message,
        )
        _join_audit(pending_audit, correlation_id)

        return _traced_decision(response.model_dump(by_alias=True, exclude_none=True))

    except DependencyError as e:
        # A lookup miss or a DynamoDB fault on a gateway delegated
        # call is not a caller fault. Escaping with any message other than
        # "Unauthorized" makes API Gateway answer AUTHORIZER_FAILURE, which the
        # API's gateway responses remap to 503 with Retry-After.
        logger.warning(
            "Authorizer dependency failure",
            extra={"error": str(e), "correlation_id": correlation_id},
        )
        raise Exception("AuthorizerDependencyFailure") from None

    except Exception as e:
        # Unexpected errors
        logger.error(
            "Unexpected error in authorizer",
            extra={
                "error": str(e),
                "correlation_id": correlation_id,
            },
            exc_info=True,
        )
        # A permit audit may already be in flight; finish it before the freeze.
        _join_audit(pending_audit, correlation_id)

        # Raise "Unauthorized" for fail-secure behavior
        # Details are logged but not exposed to client
        raise Exception("Unauthorized")


def _traced_decision(response: dict[str, Any]) -> dict[str, Any]:
    """Put a value-free summary of the authorizer decision on the trace; return ``response``.

    Self-contained on purpose: the authorizer bundle does not ship the
    ``shared_utilities`` layer, so it cannot use ``trace_capture``. A trace is
    never worth a failed authorization, so any error here is swallowed.
    """
    try:
        if tracer.disabled is not True:
            statements = (response.get("policyDocument") or {}).get("Statement") or []
            effects = sorted(
                {
                    str(s.get("Effect"))
                    for s in statements
                    if isinstance(s, dict) and s.get("Effect")
                }
            )
            context = response.get("context") or {}
            tracer.put_metadata(
                key="authorizer_decision",
                value={
                    "effect": effects[0] if len(effects) == 1 else effects,
                    "principal_type": context.get("principalType"),
                    "context_keys": sorted(str(k) for k in context),
                },
            )
    except Exception:  # noqa: BLE001, S110 - a trace never fails a request
        pass
    return response


def _membership_holder(principal: Principal) -> str | None:
    """The user whose tenant membership (role) this request carries, or None.

    A user principal is its own member. A service carries a member only when the
    AgentCore gateway propagated the human (``gateway_actor``); that human's
    teams already reach ``principal.teams``, and the role completes the same
    baseline they hold in the browser.
    """
    if principal.principal_type == PrincipalType.USER:
        return principal.principal_id or None
    if principal.principal_type == PrincipalType.SERVICE and principal.metadata.get(
        "gateway_actor"
    ):
        actor = principal.metadata.get("on_behalf_of") or {}
        if isinstance(actor, dict):
            return str(actor.get("user_id") or "").strip() or None
    return None


def _evaluate_permission(user_permissions: set[str], required: str) -> bool:
    """Check if user's permission set satisfies the required permission.

    Delegates to the single ``permission_granted`` matcher, which encodes
    exact / action-wildcard / resource-hierarchy matching **plus** the platform
    carve-out: a tenant wildcard (``*:*`` / global ``*``) never grants a
    ``platform.*`` scope.

    Args:
        user_permissions: Set of permission strings from JWT custom:permissions.
        required: Required permission string (e.g., ``"teams.members:add"``).

    Returns:
        ``True`` if access should be granted, ``False`` otherwise.
    """
    from permissions import permission_granted

    return permission_granted(user_permissions, required)


def _extract_method_and_path(method_arn: str) -> tuple[str, str]:
    """Extract HTTP method and resource path from an API Gateway method ARN.

    Args:
        method_arn: API Gateway method ARN of the form
            ``arn:aws:execute-api:region:account:api-id/stage/METHOD/path``

    Returns:
        ``(method, path)`` tuple. Returns ``("", "")`` on parse failure.
    """
    try:
        parts = method_arn.split(":")
        if len(parts) >= 6:
            api_path = parts[5]  # api-id/stage/METHOD/path
            path_parts = api_path.split("/", 3)
            if len(path_parts) >= 3:
                method = path_parts[2]
                path = path_parts[3] if len(path_parts) > 3 else ""
                return method, path
    except Exception:
        pass
    return "", ""


def _parse_method_arn(method_arn: str) -> tuple[str, str, str]:
    """Parse method ARN to extract action, resource type, and resource ID.

    Args:
        method_arn: API Gateway method ARN

    Returns:
        Tuple of (action, resource_type, resource_id)
    """
    # Format: arn:aws:execute-api:region:account:api-id/stage/METHOD/resource/path
    try:
        parts = method_arn.split(":")
        if len(parts) >= 6:
            api_path = parts[5]  # api-id/stage/METHOD/resource/path
            path_parts = api_path.split("/", 3)  # [api-id, stage, method, path]

            if len(path_parts) >= 4:
                method = path_parts[2]  # GET, POST, etc.
                resource_path = path_parts[3]  # resource/path

                # Parse resource path (e.g., "assets/123" -> type="assets", id="123")
                resource_parts = resource_path.split("/", 1)
                resource_type = resource_parts[0] if resource_parts else "unknown"
                resource_id = resource_parts[1] if len(resource_parts) > 1 else "*"

                # Map HTTP method to action
                action_map = {
                    "GET": "read",
                    "POST": "create",
                    "PUT": "update",
                    "PATCH": "update",
                    "DELETE": "delete",
                }
                action_verb = action_map.get(method, "execute")
                action = f"{resource_type}:{action_verb}"

                return action, resource_type, resource_id

    except Exception as e:
        logger.warning(
            "Failed to parse method ARN", extra={"method_arn": method_arn, "error": str(e)}
        )

    # Fallback
    return "unknown:execute", "unknown", "*"


def _decision_severity(decision: Decision, action: str) -> str:
    """Return the CONFIGURABLE audit severity for a decision.

    Delegates to ``severity_policy.compute_severity`` which honors the
    ``AUDIT_SEVERITY_OVERRIDES`` env knob (per-verb overrides) on top of the
    defaults (DENY ≥ warning; sensitive-verb permit → warning; else
    info). The companion ``AUDIT_MIN_SEVERITY`` knob gates EMISSION (see the call
    site) so operators tune retention/surfacing without a code change (AC #2).
    """
    return compute_severity(decision == Decision.DENY, action)


def _log_audit_event(
    principal: Principal | None,
    action: str,
    resource: str,
    decision: Decision,
    reasons: list[str],
    correlation_id: str,
    request_id: str,
    duration_ms: int,
) -> Future | None:
    """Log audit event for authentication/authorization, and start its emission.

    The structured log is written here, synchronously. The EventBridge emission
    runs on ``_AUDIT_EXECUTOR``; the caller passes the returned future to
    ``_join_audit`` before it returns. ``None`` means nothing was emitted.

    Args:
        principal: Principal (or None if authentication failed)
        action: Action attempted
        resource: Resource ARN
        decision: Authorization decision
        reasons: Reasons for decision
        correlation_id: Correlation ID
        request_id: Lambda request ID
        duration_ms: Duration in milliseconds
    """
    event_type = "AUTHORIZATION_DECISION" if principal else "AUTHENTICATION_FAILURE"
    event_id = str(uuid.uuid4())
    timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    tenant_id = principal.tenant_id if principal else "unknown"
    principal_id = principal.principal_id if principal else "unknown"
    principal_type = principal.principal_type.value if principal else "unknown"
    severity = _decision_severity(decision, action)

    audit_log = {
        "eventId": event_id,
        "eventType": event_type,
        "timestamp": timestamp,
        "tenantId": tenant_id,
        "correlationId": correlation_id,
        "requestId": request_id,
        "principal": {
            "type": principal_type,
            "id": principal_id,
            "authStrategy": principal.auth_strategy.value if principal else "unknown",
        },
        "action": action,
        "resource": {"arn": resource},
        "decision": decision.value,
        "reasons": reasons,
        "severity": severity,
        "duration_ms": duration_ms,
    }

    # Log as structured JSON (retained — CloudWatch Logs Insights still works).
    # The structured log is ALWAYS written regardless of the emission threshold,
    # so CloudWatch remains a complete record; only the EventBridge→audit-store
    # emission below is gated by AUDIT_MIN_SEVERITY.
    logger.info("Audit event", extra={"audit": audit_log})

    # The configured minimum severity gates which
    # decisions are EMITTED to the audit store. Below-threshold decisions (e.g.
    # routine read permits when the floor is raised to ``warning``) are skipped —
    # this is the "which decisions are retained/surfaced adjusts" knob.
    if not should_emit(severity):
        return None

    # Emit the decision onto the standard
    # EventBridge audit bus so audit service ingests it. The envelope
    # carries the canonical required fields (event_id, tenant_id, correlation_id,
    # timestamp, performed_by) plus the decision detail. This never raises:
    # emit_authorization_decision swallows any failure internally, _emit_audit
    # catches anything else, and a failed submit is logged here, so an audit
    # error can never change the decision.
    try:
        return _AUDIT_EXECUTOR.submit(
            _emit_audit,
            {
                "event_id": event_id,
                "tenant_id": tenant_id,
                "correlation_id": correlation_id,
                "timestamp": timestamp,
                # Attribution: who the decision was about (the principal). For a
                # failed authentication there is no principal, so attribute to the
                # anonymous caller so the envelope still validates.
                "performed_by": f"{principal_type}:{principal_id}",
                "request_id": request_id,
                "event_type": event_type,
                "decision": decision.value,
                "reasons": reasons,
                "principal_id": principal_id,
                "principal_type": principal_type,
                "action": action,
                "resource": resource,
                "severity": severity,
                "duration_ms": duration_ms,
                # The semantic activity block (shared_utilities.activity contract;
                # built by hand here because the authorizer bundle imports no layer).
                # The actor is omitted for a failed authentication — an unknown
                # caller must not masquerade as a "system" action.
                "activity": {
                    **(
                        {
                            "actor": {
                                "id": f"{principal_type}:{principal_id}",
                                "type": principal_type,
                                "label": _actor_label(principal),
                            }
                        }
                        if principal and principal_type in ("user", "service", "api_key")
                        else {}
                    ),
                    "action": "denied" if decision == Decision.DENY else "permitted",
                    "resource": {"type": "route", "id": action, "label": action},
                    "severity": severity,
                },
            },
            correlation_id,
        )
    except Exception:  # noqa: BLE001 — audit emission must never break the request path
        logger.warning(
            "Audit emission could not be started (swallowed)",
            extra={"correlation_id": correlation_id},
        )
        return None


def _emit_audit(detail: dict[str, Any], correlation_id: str) -> None:
    """Publish one decision on the audit thread; never raises."""
    try:
        emit_authorization_decision(detail)
    except Exception:  # noqa: BLE001 — audit emission must never break the request path
        logger.warning(
            "Audit emission raised unexpectedly (swallowed)",
            extra={"correlation_id": correlation_id},
        )


def _join_audit(pending: Future | None, correlation_id: str) -> None:
    """Wait for a started audit emission, at most ``AUDIT_JOIN_TIMEOUT_SECONDS``.

    Called just before the handler returns. A slower emission keeps running on
    the audit thread and is logged; the request is not held for it.
    """
    if pending is None:
        return
    try:
        pending.result(timeout=AUDIT_JOIN_TIMEOUT_SECONDS)
    except FutureTimeoutError:
        logger.warning(
            "Audit emission still running at the join bound; returning without it",
            extra={
                "correlation_id": correlation_id,
                "timeout_seconds": AUDIT_JOIN_TIMEOUT_SECONDS,
            },
        )
    except Exception:  # noqa: BLE001 — _emit_audit swallows; this is belt-and-braces
        logger.warning(
            "Audit emission failed (swallowed)",
            extra={"correlation_id": correlation_id},
        )
