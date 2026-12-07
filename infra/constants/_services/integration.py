"""Integration service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Integration Service Constants
# =============================================================================


class IntegrationService:
    """Integration Service constants for centralized credential management."""

    # DynamoDB table name
    INTEGRATIONS_TABLE = "integrations"

    # EventBridge event source
    EVENT_SOURCE = "media-lake.integrations"

    # Secrets Manager path prefix pattern
    # Full path: {resource_prefix}-{environment}/{tenantId}/integration/{integrationId}
    SECRETS_PATH_PREFIX = "integration"

    # External Step Functions invoker role.
    #
    # The name is load-bearing, not cosmetic. The per-pipeline role's inline grant
    # (`AssumeExternalSfnInvoker` in pipelines/infra/provisioner.py) AND its
    # permissions boundary (`AllowAssumeExternalSfnInvokerRoles` in
    # pipelines_service_stack.py) both scope `sts:AssumeRole` to
    # `{prefix}-{env}-ext-sfn-invoker*`. A role created outside that pattern
    # succeeds, registers, and then cannot be assumed — the boundary caps it away
    # and the failure surfaces only when a pipeline runs. Kept here so the three
    # references derive from one string instead of being kept in step by hand.
    EXT_SFN_INVOKER_ROLE_SUFFIX = "ext-sfn-invoker"

    #: Inline policy the provisioner rewrites from the registry on every change.
    EXT_SFN_INVOKER_POLICY_NAME = "ExternalSfnInvokerPolicy"

    @staticmethod
    def ext_sfn_invoker_role_name(resource_prefix: str, environment: str) -> str:
        """Name of the role Media Lake assumes to start an external state machine."""
        return f"{resource_prefix}-{environment}-{IntegrationService.EXT_SFN_INVOKER_ROLE_SUFFIX}"

    @staticmethod
    def ext_sfn_invoker_role_arn_pattern(
        account_id: str, resource_prefix: str, environment: str
    ) -> str:
        """ARN pattern the IAM write privilege is scoped to.

        Mirrors the shape of ``IAMRoleManagement`` on the pipeline provisioner role:
        a name prefix, never ``*``.
        """
        return (
            f"arn:aws:iam::{account_id}:role/"
            f"{resource_prefix}-{environment}-"
            f"{IntegrationService.EXT_SFN_INVOKER_ROLE_SUFFIX}*"
        )

    class SSMPaths:
        """SSM parameter paths for Integration Service resources."""

        @staticmethod
        def integrations_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for integrations table name."""
            return f"/{resource_prefix}/{environment}/integrations/table-name"

        @staticmethod
        def integrations_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for integrations table ARN."""
            return f"/{resource_prefix}/{environment}/integrations/table-arn"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for integrations API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/integrations/api-lambda-arn"
