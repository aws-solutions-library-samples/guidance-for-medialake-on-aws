"""IAM policy generator for API Gateway authorizer responses."""

from aws_lambda_powertools import Logger

from models import (
    AuthorizerContext,
    AuthorizerResponse,
    Decision,
    PolicyDocument,
    Principal,
    Statement,
)

logger = Logger(child=True)


class PolicyGenerator:
    """Generate IAM policies for API Gateway authorizer."""

    @staticmethod
    def _acting_user_id(principal: Principal) -> str | None:
        """The human this request is acting for, or ``None`` when there is not one.

        Three cases. A ``user`` principal is its own actor. A ``service`` principal
        acting **as itself** has no human. A ``service`` principal acting **on behalf
        of** a user does, and that user's id must reach the receiving service so
        ``createdBy`` and audit records name them.

        ``principalId`` and ``principalType`` are untouched: they say, for example,
        ``templates-service`` and ``service``. "Who acted" and "what carried it" are
        separate facts and both are reported, which is what lets a guard distinguish an
        on-behalf-of call from an end user (see ``agents.api.service_guard`` — the
        discriminator is the principal *type*, never the absence of a user id).
        """
        if principal.principal_type.value == "user":
            return principal.principal_id
        on_behalf_of = principal.metadata.get("on_behalf_of") or {}
        if not isinstance(on_behalf_of, dict):
            return None
        return (on_behalf_of.get("user_id") or "").strip() or None

    @staticmethod
    def _actor_kind(principal: Principal) -> str:
        """``user``, ``team`` or ``service`` for a pipeline node's collections call, else ""."""
        if principal.principal_type.value != "service":
            return ""
        actor = (principal.metadata or {}).get("pipeline_actor")
        kind = str(actor.get("kind") or "") if isinstance(actor, dict) else ""
        return kind if kind in ("user", "team", "service") else ""

    @staticmethod
    def generate(
        principal: Principal,
        method_arn: str,
        decision: Decision,
        correlation_id: str | None = None,
        metadata_grants: str = "[]",
        tenantless_route: bool = False,
    ) -> AuthorizerResponse:
        """Generate API Gateway authorizer response.

        Args:
            principal: Principal object
            method_arn: Method ARN from API Gateway event
            decision: Authorization decision (Allow/Deny)
            correlation_id: Optional correlation ID for tracing
            metadata_grants: Serialized (JSON-string) effective metadata grants
                for the principal, injected into
                the downstream context as the ``metadataGrants`` field so scope
                owners run the shared matcher locally. ``"[]"`` when the
                principal holds no grants; ``""`` when the budget guard
                truncated it (scope owners then fall back to a permissions-store
                read).

        Returns:
            AuthorizerResponse with policy and context
        """
        logger.info(
            "Generating authorizer response",
            extra={
                "principal_id": principal.principal_id,
                "decision": decision.value,
                "method_arn": method_arn,
            },
        )

        # Generate resource ARN pattern
        # method_arn format: arn:aws:execute-api:region:account:api-id/stage/method/resource
        # We generate wildcard for all methods under this API
        resource_arn = PolicyGenerator._build_resource_arn(method_arn, decision)

        # Create policy statement
        statement = Statement(
            Effect=decision,
            Resource=resource_arn,
        )

        # Create policy document
        policy_document = PolicyDocument(Statement=[statement])

        # Build context for downstream services
        context = AuthorizerContext(
            user_id=PolicyGenerator._acting_user_id(principal),
            principal_id=principal.principal_id,
            tenant_id=principal.tenant_id,
            email=principal.email,
            display_name=principal.display_name or "",
            # Forward team memberships (custom:teams) so downstream services can
            # resolve team-scoped pipeline grants.
            teams=",".join(getattr(principal, "teams", []) or []),
            member_role=getattr(principal, "member_role", None) or "",
            permissions=",".join(principal.permissions),
            # Serialized effective metadata grants (/ B3.2). Resolved in the
            # handler from the permissions table through grants_resolver's
            # in-container memo (kept at most GRANTS_MEMO_MAX_TTL_SECONDS = 60 s;
            # GRANTS_MEMO_TTL_SECONDS sets it, 0 turns it off) and passed through
            # here; to_dict forwards it as the ``metadataGrants`` context field.
            metadata_grants=metadata_grants,
            principal_type=principal.principal_type.value,
            auth_strategy=principal.auth_strategy.value,
            correlation_id=correlation_id,
            run_id=principal.metadata.get("run_id"),
            acting_service=principal.metadata.get("acting_service"),
            agent_id=principal.metadata.get("agent_id"),
            agent_version=principal.metadata.get("agent_version"),
            agent_session_id=principal.metadata.get("agent_session_id"),
            run_kind=principal.metadata.get("run_kind"),
            # Stamped only when the principal really is tenantless, so a tenanted
            # caller on the same route carries no exemption downstream.
            tenantless_route="true" if tenantless_route and not principal.tenant_id else "",
            # The pipeline a provisioned pipeline role belongs to, from the role's
            # own tags (IAM strategy, signed identity). A route that acts on one
            # pipeline can compare it with the path.
            caller_pipeline_id=str((principal.metadata or {}).get("caller_pipeline_id") or ""),
            # Likewise the connector a provisioned connector Worker role belongs
            # to (its ``ConnectorId`` tag): the assets service compares it with
            # the asset's owning connector.
            caller_connector_id=str((principal.metadata or {}).get("caller_connector_id") or ""),
            caller_connector_type=str(
                (principal.metadata or {}).get("caller_connector_type") or ""
            ),
            actor_kind=PolicyGenerator._actor_kind(principal),
        )

        logger.debug(
            "Generated authorizer response",
            extra={
                "policy_effect": decision.value,
                "resource_arn": resource_arn,
                "context_keys": list(context.model_dump().keys()),
            },
        )

        return AuthorizerResponse(
            principal_id=principal.principal_id,
            policy_document=policy_document,
            context=context.to_dict(),
        )

    @staticmethod
    def _build_resource_arn(method_arn: str, decision: Decision) -> str | list[str]:
        """Build resource ARN pattern for policy.

        Args:
            method_arn: Method ARN from API Gateway
            decision: Authorization decision

        Returns:
            Resource ARN pattern(s)
        """
        # Parse method ARN
        # Format: arn:aws:execute-api:region:account:api-id/stage/method/resource/path
        parts = method_arn.split(":")
        if len(parts) < 6:
            logger.warning("Invalid method ARN format", extra={"method_arn": method_arn})
            return method_arn

        api_gateway_arn = ":".join(parts[:5])  # arn:aws:execute-api:region:account
        api_path = parts[5]  # api-id/stage/method/resource/path

        path_parts = api_path.split("/", 2)  # Split into [api-id, stage, rest]
        if len(path_parts) < 2:
            logger.warning("Invalid API path format", extra={"api_path": api_path})
            return method_arn

        api_id = path_parts[0]
        stage = path_parts[1]

        if decision == Decision.ALLOW:
            # Allow access to all resources under this API/stage
            # This allows the principal to access any endpoint
            # Fine-grained authorization is handled by AVP in individual endpoints
            resource_arn = f"{api_gateway_arn}:{api_id}/{stage}/*/*"
        else:
            # Deny access to specific resource
            resource_arn = method_arn

        return resource_arn

    @staticmethod
    def generate_deny(
        principal_id: str,
        method_arn: str,
        reason: str = "Unauthorized",
    ) -> AuthorizerResponse:
        """Generate deny response for unauthorized access.

        Args:
            principal_id: Principal identifier
            method_arn: Method ARN from API Gateway event
            reason: Reason for denial

        Returns:
            AuthorizerResponse with Deny policy
        """
        logger.info(
            "Generating deny response",
            extra={"principal_id": principal_id, "reason": reason},
        )

        statement = Statement(
            Effect=Decision.DENY,
            Resource=method_arn,
        )

        policy_document = PolicyDocument(Statement=[statement])

        return AuthorizerResponse(
            principal_id=principal_id,
            policy_document=policy_document,
            context={"reason": reason},
        )
