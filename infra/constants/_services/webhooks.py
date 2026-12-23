"""Webhooks Service constants."""

from __future__ import annotations


class WebhooksService:
    """Inbound webhooks: the hooks API, endpoint table and claim-check bodies."""

    #: Logical DynamoDB table name (physical: ``{prefix}-{env}-webhooks``).
    TABLE = "webhooks"
    #: Key prefix of the claim-check bodies in the runtime-data bucket
    #: (``webhooks/{tenant}/{endpoint}/...``). Must match ``S3BodyStore`` in
    #: ``backend/src/webhooks/infra/aws_adapters.py``.
    BODY_PREFIX = "webhooks/"
    #: EventBridge source of ``WebhookReceived`` and endpoint change events.
    EVENT_SOURCE = "media-lake.webhooks"
    WEBHOOK_RECEIVED = "WebhookReceived"
    #: ``trigger_source`` the trigger worker records for webhook-started runs.
    TRIGGER_SOURCE = "media-lake.webhooks/WebhookReceived"
    #: Inbound route on the hooks API.
    HOOKS_PATH = "hooks"
    #: Secrets Manager path segment: ``{prefix}-{env}/{tenantId}/webhook/{endpointId}/{ref}``.
    SECRETS_PATH_SEGMENT = "webhook"
    #: Days raw bodies are kept when no tenant setting is shorter (bucket lifecycle).
    BODY_RETENTION_DAYS = 30
    #: The ingress function's execution role, named explicitly (not CDK-generated): a
    #: connector's key secret carries a resource policy that denies GetSecretValue to
    #: every principal but the connector's worker role and THIS role, matched by ARN
    #: string. A stable name keeps that match valid if CloudFormation ever re-creates
    #: the role. ``ConnectorServiceStack`` passes the same name to the connectors API.
    INGRESS_ROLE = "webhooks-ingress"
    #: Request headers whose values the hooks WAF never logs (keys and bearer tokens).
    #: ``x-medialake-key`` is the Azure Blob Storage connector's event key
    #: (``webhooks/domain/azure_notification.py``, ``AZURE_KEY_HEADER``).
    WAF_REDACTED_HEADERS = ("x-api-key", "authorization", "x-medialake-key")
    #: The header every Azure Event Grid delivery carries (``SubscriptionValidation``,
    #: ``Notification``). Event Grid sends no ``User-Agent``, so the hooks WAF lets a
    #: request with this header past its no-User-Agent block (seen on a real deployment).
    EVENT_GRID_HEADER = "aeg-event-type"

    @staticmethod
    def ingress_role_name(resource_prefix: str, environment: str) -> str:
        """``{prefix}-{env}-webhooks-ingress``."""
        return f"{resource_prefix}-{environment}-{WebhooksService.INGRESS_ROLE}"

    class SSMPaths:
        @staticmethod
        def base_url(resource_prefix: str, environment: str) -> str:
            """Public base URL of the hooks API (custom domain or execute-api)."""
            return f"/{resource_prefix}/{environment}/webhooks/base-url"

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            return f"/{resource_prefix}/{environment}/webhooks/table-name"
