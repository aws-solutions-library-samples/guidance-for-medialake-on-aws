"""Cross-account connector resource provisioner.

Provisions cross-account connector infrastructure:
  - EventBridge rule in customer account (via TrustRole AssumeRole)
  - SQS queue in Media Lake account with cross-account resource policy
  - Cross-account S3 object reading via AssumeRole
  - Deletion cleanup of EventBridge rule in customer account

Zero compute runs in the customer account — only an EventBridge rule.
The ingest Lambda, SQS queue, and DLQs all live in the Media Lake account.

"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.naming import ConnectorResourceNames
from domain.route_refilter import build_s3_event_pattern

logger = Logger(child=True)

PRIMARY_REGION = os.environ.get("PRIMARY_REGION", os.environ.get("AWS_REGION", "us-east-1"))
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", os.environ.get("AWS_ACCOUNT_ID", ""))


def _boto_client(
    service: str,
    region: str,
    credentials: dict[str, str] | None = None,
) -> Any:
    """Create a boto3 client, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


def assume_role(
    role_arn: str,
    external_id: str,
    session_name: str = "cross-account-connector",
    region: str | None = None,
) -> dict[str, str]:
    """Assume an IAM role and return temporary credentials dict.

    Returns a dict suitable for passing to boto3 client constructors:
        {"aws_access_key_id": ..., "aws_secret_access_key": ..., "aws_session_token": ...}
    """
    sts = boto3.client("sts", region_name=region or PRIMARY_REGION)
    resp = sts.assume_role(
        RoleArn=role_arn,
        RoleSessionName=session_name,
        ExternalId=external_id,
    )
    creds = resp["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }


class CrossAccountConnectorProvisioner:
    """Provisions cross-account connector resources.

    Cross-account connectors route S3 events from a customer account to
    the Media Lake account without running any compute in the customer
    account:

      Customer Account:  EventBridge rule (default bus) → cross-account SQS target
      Media Lake Account: SQS queue (with resource policy) → Ingest Lambda

    The EventBridge rule is created via AssumeRole into the customer
    account's TrustRole. The SQS queue and Lambda live in the Media Lake
    account and are managed by the existing SatelliteConnectorProvisioner.
    """

    def __init__(
        self,
        customer_account_id: str,
        customer_region: str,
        media_lake_account_id: str,
        media_lake_region: str,
        trust_role_arn: str,
        external_id: str,
        execution_role_arn: str | None = None,
    ) -> None:
        self._customer_account_id = customer_account_id
        self._customer_region = customer_region
        self._ml_account_id = media_lake_account_id
        self._ml_region = media_lake_region
        self._trust_role_arn = trust_role_arn
        self._external_id = external_id
        self._execution_role_arn = execution_role_arn
        # Single source of truth for per-connector resource names. The rule is
        # created in the customer account but named with the PRIMARY deployment's
        # prefix/environment (the primary account owns/manages it).
        self._names = ConnectorResourceNames.from_env()

        # Lazy-initialised clients
        self._customer_events: Any = None
        self._ml_sqs: Any = None
        self._customer_credentials: dict[str, str] | None = None

    # -- Credential helpers ------------------------------------------------

    def _get_customer_credentials(self) -> dict[str, str]:
        """AssumeRole into the customer account TrustRole."""
        if self._customer_credentials is None:
            self._customer_credentials = assume_role(
                role_arn=self._trust_role_arn,
                external_id=self._external_id,
                session_name="ml-cross-account-connector",
                region=self._customer_region,
            )
        return self._customer_credentials

    # -- Lazy boto3 clients ------------------------------------------------

    @property
    def customer_events(self) -> Any:
        """EventBridge client in the customer account."""
        if self._customer_events is None:
            creds = self._get_customer_credentials()
            self._customer_events = _boto_client("events", self._customer_region, creds)
        return self._customer_events

    @property
    def ml_sqs(self) -> Any:
        """SQS client in the Media Lake account."""
        if self._ml_sqs is None:
            self._ml_sqs = _boto_client("sqs", self._ml_region)
        return self._ml_sqs

    # =================================================================
    # Public API — EventBridge rule in customer account
    # =================================================================

    def create_customer_eventbridge_rule(
        self,
        connector_id: str,
        bucket_name: str,
        sqs_queue_arn: str,
        prefix: str | None = None,
    ) -> dict[str, str]:
        """Create an EventBridge rule on the customer account default bus.

        The rule matches the S3 events a connector consumes (S3_CONNECTOR_DETAIL_TYPES) for
        the specified bucket and routes them to a cross-account SQS queue
        in the Media Lake account via the MediaLakeEventDeliveryRole.

        Args:
            connector_id: Unique connector identifier.
            bucket_name: Source S3 bucket in the customer account.
            sqs_queue_arn: SQS queue ARN in the Media Lake account.
            prefix: Optional S3 key prefix filter.

        Returns:
            Dict with rule_name and rule_arn.
        """
        short_id = connector_id[:8]
        rule_name = self._names.eventbridge_rule(connector_id)

        event_pattern = self._build_s3_event_pattern(bucket_name, prefix)

        event_delivery_role_arn = (
            f"arn:aws:iam::{self._customer_account_id}:role/"
            f"{self._names.resource_prefix}-{self._names.environment}-MediaLakeEventDeliveryRole"
        )

        # PutRule is idempotent
        rule_resp = self.customer_events.put_rule(
            Name=rule_name,
            EventBusName="default",
            EventPattern=event_pattern,
            State="ENABLED",
            Description=f"Cross-account S3 events for Media Lake connector {connector_id}",
        )
        rule_arn = rule_resp.get("RuleArn", "")

        # PutTargets is idempotent
        self.customer_events.put_targets(
            Rule=rule_name,
            EventBusName="default",
            Targets=[
                {
                    "Id": f"cross-account-sqs-{short_id}",
                    "Arn": sqs_queue_arn,
                    "RoleArn": event_delivery_role_arn,
                }
            ],
        )

        logger.info(
            "Cross-account EventBridge rule created in customer account",
            extra={
                "connector_id": connector_id,
                "customer_account": self._customer_account_id,
                "rule_name": rule_name,
                "sqs_target": sqs_queue_arn,
            },
        )
        return {"rule_name": rule_name, "rule_arn": rule_arn}

    # =================================================================
    # Public API — SQS resource policy
    # =================================================================

    def set_cross_account_sqs_policy(
        self,
        queue_url: str,
        queue_arn: str,
        connector_id: str,
        customer_event_rule_arn: str,
    ) -> None:
        """Set SQS resource policy allowing cross-account EventBridge delivery.

        The policy allows `sqs:SendMessage` from the customer account's
        EventBridge service principal, scoped by the rule ARN.

        Args:
            queue_url: SQS queue URL in the Media Lake account.
            queue_arn: SQS queue ARN in the Media Lake account.
            connector_id: Unique connector identifier.
            customer_event_rule_arn: ARN of the EventBridge rule in the
                customer account (used as condition).
        """
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": f"AllowCrossAccountEB-{connector_id[:8]}",
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sqs:SendMessage",
                    "Resource": queue_arn,
                    "Condition": {
                        "ArnEquals": {
                            "aws:SourceArn": customer_event_rule_arn,
                        }
                    },
                }
            ],
        }

        self.ml_sqs.set_queue_attributes(
            QueueUrl=queue_url,
            Attributes={"Policy": json.dumps(policy)},
        )

        logger.info(
            "Cross-account SQS resource policy set",
            extra={
                "connector_id": connector_id,
                "queue_arn": queue_arn,
                "source_rule_arn": customer_event_rule_arn,
            },
        )

    # =================================================================
    # Public API — Cross-account S3 read
    # =================================================================

    @staticmethod
    def get_cross_account_s3_client(
        execution_role_arn: str,
        external_id: str,
        bucket_region: str,
    ) -> Any:
        """Create an S3 client authenticated via cross-account AssumeRole.

        The ingest Lambda uses this to read S3 objects from the customer
        account by assuming the MediaLakeExecutionRole.

        Args:
            execution_role_arn: MediaLakeExecutionRole ARN in customer account.
            external_id: External ID for the AssumeRole call.
            bucket_region: Region of the customer S3 bucket.

        Returns:
            boto3 S3 client with cross-account credentials.
        """
        creds = assume_role(
            role_arn=execution_role_arn,
            external_id=external_id,
            session_name="ml-cross-account-s3-read",
            region=bucket_region,
        )
        return _boto_client("s3", bucket_region, creds)

    def read_cross_account_s3_object(
        self,
        bucket_name: str,
        object_key: str,
    ) -> dict[str, Any]:
        """Read an S3 object from the customer account via AssumeRole.

        Uses the MediaLakeExecutionRole to read the object.

        Args:
            bucket_name: S3 bucket name in the customer account.
            object_key: S3 object key.

        Returns:
            S3 GetObject response.

        Raises:
            ValueError: If execution_role_arn is not configured.
        """
        if not self._execution_role_arn:
            raise ValueError("execution_role_arn is required for cross-account S3 reads")

        s3_client = self.get_cross_account_s3_client(
            execution_role_arn=self._execution_role_arn,
            external_id=self._external_id,
            bucket_region=self._customer_region,
        )
        response = s3_client.get_object(Bucket=bucket_name, Key=object_key)

        logger.info(
            "Cross-account S3 object read",
            extra={
                "bucket": bucket_name,
                "key": object_key,
                "customer_account": self._customer_account_id,
            },
        )
        return response

    # =================================================================
    # Public API — Deletion cleanup
    # =================================================================

    def delete_customer_eventbridge_rule(
        self,
        connector_id: str,
    ) -> dict[str, Any]:
        """Delete the EventBridge rule from the customer account.

        Removes targets first (required by EventBridge API), then deletes
        the rule. Idempotent — handles ResourceNotFoundException gracefully.

        Args:
            connector_id: Unique connector identifier.

        Returns:
            Dict summarising what was deleted.
        """
        rule_name = self._names.eventbridge_rule(connector_id)
        deleted: dict[str, Any] = {"connector_id": connector_id, "deleted": []}

        try:
            # List and remove targets first
            targets_resp = self.customer_events.list_targets_by_rule(
                Rule=rule_name,
                EventBusName="default",
            )
            target_ids = [t["Id"] for t in targets_resp.get("Targets", [])]
            if target_ids:
                self.customer_events.remove_targets(
                    Rule=rule_name,
                    EventBusName="default",
                    Ids=target_ids,
                )
                deleted["deleted"].append(
                    {"type": "eventbridge_targets", "rule": rule_name, "targets": target_ids}
                )

            # Delete the rule
            self.customer_events.delete_rule(
                Name=rule_name,
                EventBusName="default",
            )
            deleted["deleted"].append({"type": "eventbridge_rule", "name": rule_name})

            logger.info(
                "Cross-account EventBridge rule deleted from customer account",
                extra={
                    "connector_id": connector_id,
                    "customer_account": self._customer_account_id,
                    "rule_name": rule_name,
                },
            )
        except Exception as e:
            error_code = self._extract_error_code(e)
            if error_code == "ResourceNotFoundException":
                logger.info(
                    "EventBridge rule already absent in customer account",
                    extra={"rule_name": rule_name},
                )
            else:
                logger.warning(
                    "Failed to delete cross-account EventBridge rule",
                    extra={"rule_name": rule_name, "error": str(e)},
                )
                raise

        return deleted

    # =================================================================
    # Utility helpers
    # =================================================================

    @staticmethod
    def _build_s3_event_pattern(bucket_name: str, prefix: str | None = None) -> str:
        """Build the EventBridge pattern for the S3 events a connector consumes."""
        return build_s3_event_pattern(bucket_name, prefix)

    @staticmethod
    def generate_sqs_resource_policy(
        queue_arn: str,
        customer_event_rule_arn: str,
        connector_id: str,
    ) -> dict[str, Any]:
        """Generate an SQS resource policy for cross-account EventBridge delivery.

        This is a pure function useful for testing policy generation
        without making AWS API calls.

        Args:
            queue_arn: SQS queue ARN in the Media Lake account.
            customer_event_rule_arn: EventBridge rule ARN in customer account.
            connector_id: Unique connector identifier.

        Returns:
            Policy document as a dict.
        """
        return {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": f"AllowCrossAccountEB-{connector_id[:8]}",
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sqs:SendMessage",
                    "Resource": queue_arn,
                    "Condition": {
                        "ArnEquals": {
                            "aws:SourceArn": customer_event_rule_arn,
                        }
                    },
                }
            ],
        }

    @staticmethod
    def _extract_error_code(exc: Exception) -> str:
        """Extract AWS error code from a botocore exception."""
        response = getattr(exc, "response", None)
        if response and isinstance(response, dict):
            return response.get("Error", {}).get("Code", "")
        return ""
