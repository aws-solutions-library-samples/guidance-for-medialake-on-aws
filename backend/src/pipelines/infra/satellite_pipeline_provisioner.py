"""Satellite pipeline resource provisioner.

Provisions per-pipeline infrastructure in a satellite region:
  - SQS trigger queue + DLQ
  - Trigger Lambda (receives SQS events, starts SFN execution)
  - Node Lambdas (one per non-trigger node in the pipeline configuration)
  - Step Functions state machine (orchestrates node execution)
  - EventBridge rules for execution status events

Each operation is idempotent — re-running on existing resources is a no-op
or updates in place.

Resource naming follows the project convention (prefix/environment are
constructor-injected — REQUIRED, no fallback):
  {resource_prefix}-{environment}-pipeline-{short_id}-{purpose}

This matches the satellite decommission sweeper, which removes satellite
pipeline resources by the ``{resource_prefix}-{environment}-pipeline-`` stem
(see ``config/workers/satellite_manager/decommission.py``).

"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.models import NodeConfig, PipelineConfiguration

from shared_utilities.custom_tags import merge_custom_tags
from shared_utilities.sdk_retry import with_sdk_retry_env

logger = Logger(child=True)

# ---------------------------------------------------------------------------
# Environment defaults (region/account only — naming inputs are
# constructor-injected with NO fallback)
# ---------------------------------------------------------------------------

PRIMARY_REGION = os.environ.get("PRIMARY_REGION", os.environ.get("AWS_REGION", "us-east-1"))
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", os.environ.get("AWS_ACCOUNT_ID", ""))
PRIMARY_API_URL = os.environ.get("PRIMARY_API_URL", "")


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


class SatellitePipelineProvisioner:
    """Provisions per-pipeline resources in a satellite region.

    All resources are created in the satellite region using boto3 clients
    pointed at that region. For cross-account satellites, callers pass
    assumed-role credentials.

    Each method is idempotent — safe to call multiple times.
    """

    def __init__(
        self,
        satellite_region: str,
        satellite_account_id: str,
        credentials: dict[str, str] | None = None,
        *,
        resource_prefix: str,
        environment: str,
    ) -> None:
        self._region = satellite_region
        self._account_id = satellite_account_id
        self._credentials = credentials
        # Naming inputs are REQUIRED (no fallback): every per-pipeline resource
        # is named {resource_prefix}-{environment}-pipeline-{short_id}-{purpose}
        # so the satellite decommission sweeper (which globs on the
        # "{prefix}-{env}-pipeline-" stem) can always find them.
        self._pipeline_stem = f"{resource_prefix}-{environment}-pipeline"

        # Lazy-initialised clients
        self._sqs: Any = None
        self._events: Any = None
        self._lambda: Any = None
        self._sfn: Any = None
        self._iam: Any = None

    # -- Lazy boto3 clients ------------------------------------------------

    @property
    def sqs(self) -> Any:
        if self._sqs is None:
            self._sqs = _boto_client("sqs", self._region, self._credentials)
        return self._sqs

    @property
    def events(self) -> Any:
        if self._events is None:
            self._events = _boto_client("events", self._region, self._credentials)
        return self._events

    @property
    def lambda_client(self) -> Any:
        if self._lambda is None:
            self._lambda = _boto_client("lambda", self._region, self._credentials)
        return self._lambda

    @property
    def sfn(self) -> Any:
        if self._sfn is None:
            self._sfn = _boto_client("stepfunctions", self._region, self._credentials)
        return self._sfn

    @property
    def iam(self) -> Any:
        if self._iam is None:
            self._iam = _boto_client("iam", self._region, self._credentials)
        return self._iam

    # =================================================================
    # Public API
    # =================================================================

    def provision_pipeline_resources(
        self,
        pipeline_id: str,
        tenant_id: str,
        configuration: PipelineConfiguration,
        event_bus_name: str,
        pipeline_io_bucket: str,
        node_packages: dict[str, str],
        lambda_layers: list[str] | None = None,
        lambda_role_arn: str | None = None,
        lambda_timeout_seconds: int = 300,
        max_receive_count: int = 3,
    ) -> dict[str, Any]:
        """Provision all per-pipeline resources in the satellite region.

        Creates (idempotently):
          1. DLQ (trigger dead-letter queue)
          2. SQS trigger queue (with redrive → DLQ)
          3. Per-pipeline IAM role (trusts Lambda + Step Functions)
          4. Node Lambdas (one per non-trigger node)
          5. Step Functions state machine
          6. Trigger Lambda (SQS → SFN)
          7. EventBridge rules for execution status forwarding

        Args:
            pipeline_id: Unique pipeline identifier.
            tenant_id: Owning tenant.
            configuration: Pipeline configuration with nodes and edges.
            event_bus_name: Satellite EventBridge bus name.
            pipeline_io_bucket: Satellite pipeline I/O bucket name.
            node_packages: Mapping of node_type → S3 URI for Lambda code.
            lambda_layers: Layer ARNs to attach to node Lambdas.
            lambda_role_arn: Optional pre-existing role ARN (skips role creation).
            lambda_timeout_seconds: Lambda timeout for node functions.
            max_receive_count: SQS max receive count before DLQ.

        Returns:
            Dict of provisioned resource identifiers.
        """
        short_id = pipeline_id[:8]
        visibility_timeout = 6 * lambda_timeout_seconds

        # 1. DLQ
        dlq_name = f"{self._pipeline_stem}-{short_id}-dlq"
        dlq_url, dlq_arn = self._create_queue(
            dlq_name,
            pipeline_id,
            tenant_id,
        )

        # 2. Trigger queue with redrive to DLQ
        queue_name = f"{self._pipeline_stem}-{short_id}-trigger"
        redrive_policy = json.dumps(
            {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": max_receive_count}
        )
        queue_url, queue_arn = self._create_queue(
            queue_name,
            pipeline_id,
            tenant_id,
            attributes={
                "VisibilityTimeout": str(visibility_timeout),
                "RedrivePolicy": redrive_policy,
            },
        )

        # 3. Per-pipeline IAM role
        if not lambda_role_arn:
            lambda_role_arn = self._create_pipeline_role(
                pipeline_id=pipeline_id,
                short_id=short_id,
                tenant_id=tenant_id,
                pipeline_io_bucket=pipeline_io_bucket,
                queue_arn=queue_arn,
                dlq_arn=dlq_arn,
                event_bus_name=event_bus_name,
            )

        # 4. Node Lambdas
        lambda_arns: dict[str, str] = {}
        for node in configuration.nodes:
            if node.category == "trigger":
                continue
            s3_uri = node_packages.get(node.node_type)
            if not s3_uri:
                continue
            node_lambda_arn = self._create_node_lambda(
                pipeline_id=pipeline_id,
                tenant_id=tenant_id,
                node=node,
                role_arn=lambda_role_arn,
                s3_package_uri=s3_uri,
                pipeline_io_bucket=pipeline_io_bucket,
                lambda_layers=lambda_layers or [],
                lambda_timeout_seconds=lambda_timeout_seconds,
            )
            lambda_arns[node.alias] = node_lambda_arn

        # 5. Step Functions state machine
        placeholder_asl = {
            "Comment": f"Satellite pipeline {pipeline_id}",
            "StartAt": "Placeholder",
            "States": {
                "Placeholder": {"Type": "Pass", "End": True},
            },
        }
        sfn_arn = self._create_state_machine(
            pipeline_id=pipeline_id,
            short_id=short_id,
            tenant_id=tenant_id,
            asl_definition=placeholder_asl,
            role_arn=lambda_role_arn,
        )

        # 6. Trigger Lambda (SQS → SFN)
        trigger_lambda_arn = self._create_trigger_lambda(
            pipeline_id=pipeline_id,
            short_id=short_id,
            tenant_id=tenant_id,
            role_arn=lambda_role_arn,
            sfn_arn=sfn_arn,
            queue_arn=queue_arn,
            lambda_layers=lambda_layers or [],
        )

        # 7. EventBridge rule for execution status forwarding
        rule_name = f"{self._pipeline_stem}-{short_id}-exec-status"
        self._create_execution_status_rule(
            rule_name=rule_name,
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            event_bus_name=event_bus_name,
            sfn_arn=sfn_arn,
        )

        result: dict[str, Any] = {
            "sqsQueueUrl": queue_url,
            "sqsQueueArn": queue_arn,
            "dlqUrl": dlq_url,
            "dlqArn": dlq_arn,
            "stateMachineArn": sfn_arn,
            "triggerLambdaArn": trigger_lambda_arn,
            "nodeLambdaArns": lambda_arns,
            "eventBridgeRuleName": rule_name,
            "pipelineRoleArn": lambda_role_arn,
            "satelliteRegion": self._region,
            "satelliteAccountId": self._account_id,
            "pipelineIOBucket": pipeline_io_bucket,
        }

        logger.info(
            "Satellite pipeline resources provisioned",
            extra={
                "pipeline_id": pipeline_id,
                "satellite_region": self._region,
                "satellite_account_id": self._account_id,
                "node_lambda_count": len(lambda_arns),
            },
        )
        return result

    def delete_pipeline_resources(
        self,
        pipeline_id: str,
    ) -> dict[str, Any]:
        """Delete all per-pipeline resources from the satellite region.

        Deletes (idempotently, in reverse provisioning order):
          1. EventBridge rule and its targets
          2. Trigger Lambda
          3. Step Functions state machine
          4. Node Lambdas (by naming convention)
          5. SQS trigger queue and DLQ
          6. Per-pipeline IAM role and its inline policies

        Each step handles ResourceNotFoundException gracefully.

        Args:
            pipeline_id: Unique pipeline identifier.

        Returns:
            Dict summarising which resources were deleted.
        """
        short_id = pipeline_id[:8]
        deleted: dict[str, Any] = {"pipeline_id": pipeline_id, "deleted": []}

        # 1. EventBridge rule + targets
        rule_name = f"{self._pipeline_stem}-{short_id}-exec-status"
        self._delete_eventbridge_rule(rule_name, deleted)

        # 2. Trigger Lambda
        trigger_fn_name = f"{self._pipeline_stem}-{short_id}-trigger"
        self._delete_lambda_function(trigger_fn_name, deleted)

        # 3. Step Functions state machine
        sfn_name = f"{self._pipeline_stem}-{short_id}-sfn"
        sfn_arn = f"arn:aws:states:{self._region}:{self._account_id}:stateMachine:{sfn_name}"
        self._delete_state_machine(sfn_arn, deleted)

        # 4. Node Lambdas — list and delete by prefix
        self._delete_node_lambdas(pipeline_id, short_id, deleted)

        # 5. SQS queues
        queue_names = [
            f"{self._pipeline_stem}-{short_id}-trigger",
            f"{self._pipeline_stem}-{short_id}-dlq",
        ]
        self._delete_sqs_queues(queue_names, deleted)

        # 6. IAM role + inline policies
        role_name = f"{self._pipeline_stem}-{short_id}-role"
        self._delete_iam_role(role_name, deleted)

        logger.info(
            "Satellite pipeline resources deleted",
            extra={
                "pipeline_id": pipeline_id,
                "satellite_region": self._region,
                "deleted_count": len(deleted["deleted"]),
            },
        )
        return deleted

    # -- Deletion helpers (each idempotent) ----------------------------

    def _delete_eventbridge_rule(self, rule_name: str, deleted: dict[str, Any]) -> None:
        """Delete an EventBridge rule and its targets."""
        try:
            targets_resp = self.events.list_targets_by_rule(Rule=rule_name)
            target_ids = [t["Id"] for t in targets_resp.get("Targets", [])]
            if target_ids:
                self.events.remove_targets(Rule=rule_name, Ids=target_ids)
            self.events.delete_rule(Name=rule_name)
            deleted["deleted"].append({"type": "eventbridge_rule", "name": rule_name})
            logger.info("Deleted EventBridge rule", extra={"rule": rule_name})
        except Exception as e:
            error_str = str(e)
            if "ResourceNotFoundException" in error_str:
                logger.info("EventBridge rule already absent", extra={"rule": rule_name})
            else:
                logger.warning(
                    "Failed to delete EventBridge rule",
                    extra={"rule": rule_name, "error": error_str},
                )

    def _delete_lambda_function(self, function_name: str, deleted: dict[str, Any]) -> None:
        """Delete a Lambda function, ignoring ResourceNotFoundException."""
        try:
            self.lambda_client.delete_function(FunctionName=function_name)
            deleted["deleted"].append({"type": "lambda_function", "name": function_name})
            logger.info("Deleted Lambda function", extra={"function": function_name})
        except Exception as e:
            error_str = str(e)
            if "ResourceNotFoundException" in error_str:
                logger.info("Lambda function already absent", extra={"function": function_name})
            else:
                logger.warning(
                    "Failed to delete Lambda function",
                    extra={"function": function_name, "error": error_str},
                )

    def _delete_state_machine(self, sfn_arn: str, deleted: dict[str, Any]) -> None:
        """Delete a Step Functions state machine."""
        try:
            self.sfn.delete_state_machine(stateMachineArn=sfn_arn)
            deleted["deleted"].append({"type": "state_machine", "arn": sfn_arn})
            logger.info("Deleted state machine", extra={"arn": sfn_arn})
        except Exception as e:
            error_str = str(e)
            if "StateMachineDoesNotExist" in error_str:
                logger.info("State machine already absent", extra={"arn": sfn_arn})
            else:
                logger.warning(
                    "Failed to delete state machine",
                    extra={"arn": sfn_arn, "error": error_str},
                )

    def _delete_node_lambdas(
        self, pipeline_id: str, short_id: str, deleted: dict[str, Any]
    ) -> None:
        """Delete all node Lambdas for a pipeline by listing functions with prefix."""
        prefix = f"{self._pipeline_stem}-{short_id}-node-"
        try:
            paginator = self.lambda_client.get_paginator("list_functions")
            for page in paginator.paginate():
                for fn in page.get("Functions", []):
                    fn_name = fn.get("FunctionName", "")
                    if fn_name.startswith(prefix):
                        try:
                            self.lambda_client.delete_function(FunctionName=fn_name)
                            deleted["deleted"].append({"type": "node_lambda", "name": fn_name})
                            logger.info("Deleted node Lambda", extra={"function": fn_name})
                        except Exception as inner_e:
                            logger.warning(
                                "Failed to delete node Lambda",
                                extra={"function": fn_name, "error": str(inner_e)},
                            )
        except Exception as e:
            logger.warning(
                "Failed to list node Lambdas for deletion",
                extra={"pipeline_id": pipeline_id, "error": str(e)},
            )

    def _delete_sqs_queues(self, queue_names: list[str], deleted: dict[str, Any]) -> None:
        """Delete SQS queues by name, ignoring non-existent queues."""
        for queue_name in queue_names:
            try:
                resp = self.sqs.get_queue_url(QueueName=queue_name)
                queue_url = resp["QueueUrl"]
                self.sqs.delete_queue(QueueUrl=queue_url)
                deleted["deleted"].append({"type": "sqs_queue", "name": queue_name})
                logger.info("Deleted SQS queue", extra={"queue": queue_name})
            except Exception as e:
                error_str = str(e)
                if "NonExistentQueue" in error_str or "QueueDoesNotExist" in error_str:
                    logger.info("SQS queue already absent", extra={"queue": queue_name})
                else:
                    logger.warning(
                        "Failed to delete SQS queue",
                        extra={"queue": queue_name, "error": error_str},
                    )

    def _delete_iam_role(self, role_name: str, deleted: dict[str, Any]) -> None:
        """Delete an IAM role after removing all inline policies."""
        try:
            policies_resp = self.iam.list_role_policies(RoleName=role_name)
            for policy_name in policies_resp.get("PolicyNames", []):
                self.iam.delete_role_policy(RoleName=role_name, PolicyName=policy_name)
            # Detach managed policies
            try:
                attached = self.iam.list_attached_role_policies(RoleName=role_name)
                for policy in attached.get("AttachedPolicies", []):
                    self.iam.detach_role_policy(RoleName=role_name, PolicyArn=policy["PolicyArn"])
            except Exception:
                pass
            self.iam.delete_role(RoleName=role_name)
            deleted["deleted"].append({"type": "iam_role", "name": role_name})
            logger.info("Deleted IAM role", extra={"role": role_name})
        except Exception as e:
            error_str = str(e)
            if "NoSuchEntity" in error_str:
                logger.info("IAM role already absent", extra={"role": role_name})
            else:
                logger.warning(
                    "Failed to delete IAM role",
                    extra={"role": role_name, "error": error_str},
                )

    # =================================================================
    # Private helpers — each idempotent
    # =================================================================

    def _create_queue(
        self,
        queue_name: str,
        pipeline_id: str,
        tenant_id: str,
        attributes: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        """Create an SQS queue (idempotent — returns existing if present).

        Returns:
            (queue_url, queue_arn)
        """
        attrs = {"MessageRetentionPeriod": "1209600"}  # 14 days
        if attributes:
            attrs.update(attributes)

        tags = merge_custom_tags({"PipelineId": pipeline_id, "TenantId": tenant_id})

        resp = self.sqs.create_queue(
            QueueName=queue_name,
            Attributes=attrs,
            tags=tags,
        )
        queue_url = resp["QueueUrl"]
        arn_resp = self.sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])
        queue_arn = arn_resp["Attributes"]["QueueArn"]

        logger.info(
            "SQS queue ready",
            extra={"queue_name": queue_name, "region": self._region},
        )
        return queue_url, queue_arn

    def _create_pipeline_role(
        self,
        pipeline_id: str,
        short_id: str,
        tenant_id: str,
        pipeline_io_bucket: str,
        queue_arn: str,
        dlq_arn: str,
        event_bus_name: str,
    ) -> str:
        """Create a scoped IAM role for the satellite pipeline.

        Trusts both Lambda and Step Functions services.
        Idempotent — returns existing role ARN if already created.

        Returns:
            Role ARN.

        Raises:
            ValueError: when the I/O bucket name is missing or not a plain bucket name.
                The role's only S3 grant names that one bucket; an empty or patterned
                name would turn it into ``arn:aws:s3:::/*`` or a wildcard.
        """
        if not pipeline_io_bucket or any(c in pipeline_io_bucket for c in "*?/"):
            raise ValueError(
                f"satellite pipeline role needs its I/O bucket name, got {pipeline_io_bucket!r}"
            )
        role_name = f"{self._pipeline_stem}-{short_id}-role"
        region = self._region
        account = self._account_id

        assume_role_policy = json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {
                            "Service": [
                                "lambda.amazonaws.com",
                                "states.amazonaws.com",
                            ]
                        },
                        "Action": "sts:AssumeRole",
                    }
                ],
            }
        )

        inline_policy = json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "PipelineIOBucketAccess",
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObject",
                            "s3:PutObject",
                            "s3:DeleteObject",
                            "s3:ListBucket",
                        ],
                        "Resource": [
                            f"arn:aws:s3:::{pipeline_io_bucket}",
                            f"arn:aws:s3:::{pipeline_io_bucket}/*",
                        ],
                    },
                    {
                        "Sid": "SQSAccess",
                        "Effect": "Allow",
                        "Action": [
                            "sqs:ReceiveMessage",
                            "sqs:DeleteMessage",
                            "sqs:GetQueueAttributes",
                            "sqs:SendMessage",
                        ],
                        "Resource": [queue_arn, dlq_arn],
                    },
                    {
                        "Sid": "EventBridgePublish",
                        "Effect": "Allow",
                        "Action": ["events:PutEvents"],
                        "Resource": [
                            f"arn:aws:events:{region}:{account}:event-bus/{event_bus_name}"
                        ],
                    },
                    {
                        "Sid": "StepFunctionsExecution",
                        "Effect": "Allow",
                        "Action": [
                            "states:StartExecution",
                            "states:DescribeExecution",
                            "states:StopExecution",
                        ],
                        "Resource": [
                            f"arn:aws:states:{region}:{account}:stateMachine:{self._pipeline_stem}-{short_id}-*"
                        ],
                    },
                    {
                        "Sid": "LambdaInvoke",
                        "Effect": "Allow",
                        "Action": ["lambda:InvokeFunction"],
                        "Resource": [
                            f"arn:aws:lambda:{region}:{account}:function:{self._pipeline_stem}-{short_id}-*"
                        ],
                    },
                    {
                        "Sid": "PrimaryAPIInvoke",
                        "Effect": "Allow",
                        "Action": ["execute-api:Invoke"],
                        "Resource": ["arn:aws:execute-api:*:*:*"],
                    },
                    {
                        "Sid": "CloudWatchLogs",
                        "Effect": "Allow",
                        "Action": [
                            "logs:CreateLogGroup",
                            "logs:CreateLogStream",
                            "logs:PutLogEvents",
                        ],
                        "Resource": [
                            f"arn:aws:logs:{region}:{account}:log-group:/aws/lambda/{self._pipeline_stem}-{short_id}-*:*"
                        ],
                    },
                    {
                        "Sid": "XRayTracing",
                        "Effect": "Allow",
                        "Action": [
                            "xray:PutTraceSegments",
                            "xray:PutTelemetryRecords",
                        ],
                        "Resource": ["*"],
                    },
                ],
            }
        )

        try:
            resp = self.iam.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=assume_role_policy,
                Description=f"Satellite execution role for pipeline {pipeline_id}",
                Tags=[
                    {"Key": key, "Value": value}
                    for key, value in merge_custom_tags(
                        {
                            "PipelineId": pipeline_id,
                            "TenantId": tenant_id,
                            "ManagedBy": "medialake-pipeline-service",
                            "SatelliteRegion": region,
                        }
                    ).items()
                ],
            )
            role_arn = resp["Role"]["Arn"]

            self.iam.put_role_policy(
                RoleName=role_name,
                PolicyName=f"{self._pipeline_stem}-{short_id}-policy",
                PolicyDocument=inline_policy,
            )

            # IAM role propagation delay
            logger.info("Waiting for IAM role propagation", extra={"role_name": role_name})
            time.sleep(10)

            logger.info(
                "Satellite pipeline IAM role created",
                extra={"role_name": role_name, "pipeline_id": pipeline_id},
            )
            return role_arn
        except self.iam.exceptions.EntityAlreadyExistsException:
            resp = self.iam.get_role(RoleName=role_name)
            return resp["Role"]["Arn"]

    def _create_node_lambda(
        self,
        pipeline_id: str,
        tenant_id: str,
        node: NodeConfig,
        role_arn: str,
        s3_package_uri: str,
        pipeline_io_bucket: str,
        lambda_layers: list[str],
        lambda_timeout_seconds: int,
        *,
        runtime: str = "python3.13",
    ) -> str:
        """Create a Lambda function for a pipeline node in the satellite region.

        Node Lambdas are configured with:
          - SATELLITE_MODE=true
          - PIPELINE_IO_BUCKET pointing to satellite pipeline I/O bucket
          - PIPELINE_ID, EXECUTION_REGION
          - Local satellite Lambda layers and artifacts

        Idempotent — if the function already exists, updates its configuration.

        Args:
            runtime: Lambda runtime (e.g. ``"python3.13"`` or ``"nodejs24.x"``).
                Defaults to ``"python3.13"`` for backward compatibility.
                TODO: thread runtime from the node-definition catalog when the
                satellite provisioning path has access to node_definitions.

        Returns:
            Lambda function ARN.
        """
        function_name = f"{self._pipeline_stem}-{pipeline_id[:8]}-node-{node.alias}"
        # Parse S3 URI
        bucket, key = self._parse_s3_uri(s3_package_uri)

        # The step's own time limit wins; Lambda's ceiling is 900 s.
        step_timeout = node.compute.timeout_seconds if node.compute else None
        timeout = min(int(step_timeout or lambda_timeout_seconds), 900)

        env_vars = {
            # Satellite-specific environment variables
            "SATELLITE_MODE": "true",
            "PRIMARY_API_URL": PRIMARY_API_URL,
            "DEPLOYMENT_REGION": self._region,
            "DEPLOYMENT_ACCOUNT": self._account_id,
            "PIPELINE_IO_BUCKET": pipeline_io_bucket,
            "EXECUTION_REGION": self._region,
            # Standard pipeline node environment variables
            "PIPELINE_ID": pipeline_id,
            "NODE_INSTANCE_ID": node.instance_id,
            "NODE_TYPE": node.node_type,
            "NODE_ALIAS": node.alias,
            "PRIMARY_REGION": PRIMARY_REGION,
            "PRIMARY_ACCOUNT_ID": PRIMARY_ACCOUNT_ID,
            "POWERTOOLS_SERVICE_NAME": f"pipeline-{pipeline_id[:8]}-{node.alias}",
            "POWERTOOLS_LOG_LEVEL": "INFO",
        }
        env_vars = with_sdk_retry_env(env_vars, timeout)

        try:
            create_resp = self.lambda_client.create_function(
                FunctionName=function_name,
                Runtime=runtime,
                Role=role_arn,
                Handler="handler.handler",
                Code={"S3Bucket": bucket, "S3Key": key},
                Timeout=timeout,
                MemorySize=1024,
                Environment={"Variables": env_vars},
                Architectures=["arm64"],
                Layers=lambda_layers,
                Tags=merge_custom_tags(
                    {
                        "PipelineId": pipeline_id,
                        "NodeType": node.node_type,
                        "TenantId": tenant_id,
                        "ManagedBy": "medialake-pipeline-service",
                        "SatelliteRegion": self._region,
                        "SatelliteMode": "true",
                    }
                ),
                TracingConfig={"Mode": "Active"},
            )
            function_arn = create_resp["FunctionArn"]
            logger.info(
                "Satellite node Lambda created",
                extra={
                    "function_name": function_name,
                    "node_type": node.node_type,
                    "region": self._region,
                },
            )

            if not self._wait_for_lambda_active(function_name):
                raise RuntimeError(f"Lambda {function_name} did not become Active within timeout")
            return function_arn

        except self.lambda_client.exceptions.ResourceConflictException:
            logger.info(
                "Node Lambda already exists, updating configuration",
                extra={"function_name": function_name},
            )
            self.lambda_client.update_function_configuration(
                FunctionName=function_name,
                Environment={"Variables": env_vars},
                Layers=lambda_layers,
                Timeout=timeout,
                MemorySize=1024,
            )
            resp = self.lambda_client.get_function(FunctionName=function_name)
            return resp["Configuration"]["FunctionArn"]

    def _create_state_machine(
        self,
        pipeline_id: str,
        short_id: str,
        tenant_id: str,
        asl_definition: dict[str, Any],
        role_arn: str,
    ) -> str:
        """Create a Step Functions state machine in the satellite region.

        Idempotent — if the state machine already exists, updates its definition.

        Returns:
            State machine ARN.
        """
        sfn_name = f"{self._pipeline_stem}-{short_id}-sfn"
        definition_str = json.dumps(asl_definition)

        try:
            resp = self.sfn.create_state_machine(
                name=sfn_name,
                definition=definition_str,
                roleArn=role_arn,
                type="STANDARD",
                tags=[
                    {"key": key, "value": value}
                    for key, value in merge_custom_tags(
                        {
                            "PipelineId": pipeline_id,
                            "TenantId": tenant_id,
                            "ManagedBy": "medialake-pipeline-service",
                            "SatelliteRegion": self._region,
                        }
                    ).items()
                ],
            )
            sfn_arn = resp["stateMachineArn"]
            logger.info(
                "Satellite SFN state machine created",
                extra={"sfn_name": sfn_name, "arn": sfn_arn},
            )
            return sfn_arn
        except self.sfn.exceptions.StateMachineAlreadyExists:
            existing_arn = (
                f"arn:aws:states:{self._region}:{self._account_id}:stateMachine:{sfn_name}"
            )
            self.sfn.update_state_machine(
                stateMachineArn=existing_arn,
                definition=definition_str,
                roleArn=role_arn,
            )
            logger.info(
                "Updated existing satellite SFN state machine",
                extra={"sfn_name": sfn_name, "arn": existing_arn},
            )
            return existing_arn

    def _create_trigger_lambda(
        self,
        pipeline_id: str,
        short_id: str,
        tenant_id: str,
        role_arn: str,
        sfn_arn: str,
        queue_arn: str,
        lambda_layers: list[str],
    ) -> str:
        """Create the trigger Lambda that receives SQS events and starts SFN executions.

        Idempotent — if the function already exists, updates its configuration.

        Returns:
            Lambda function ARN.
        """
        function_name = f"{self._pipeline_stem}-{short_id}-trigger"

        env_vars = {
            "SATELLITE_MODE": "true",
            "PRIMARY_API_URL": PRIMARY_API_URL,
            "DEPLOYMENT_REGION": self._region,
            "DEPLOYMENT_ACCOUNT": self._account_id,
            "STATE_MACHINE_ARN": sfn_arn,
            "PIPELINE_ID": pipeline_id,
            "PRIMARY_REGION": PRIMARY_REGION,
            "PRIMARY_ACCOUNT_ID": PRIMARY_ACCOUNT_ID,
            "POWERTOOLS_SERVICE_NAME": f"pipeline-{short_id}-trigger",
            "POWERTOOLS_LOG_LEVEL": "INFO",
        }
        env_vars = with_sdk_retry_env(env_vars, 60)

        # Use a minimal inline code for the trigger Lambda
        # In production, this would come from the artifact bucket
        try:
            create_resp = self.lambda_client.create_function(
                FunctionName=function_name,
                Runtime="python3.13",
                Role=role_arn,
                Handler="handler.handler",
                Code={"ZipFile": self._trigger_lambda_code()},
                Timeout=60,
                MemorySize=256,
                Environment={"Variables": env_vars},
                Architectures=["arm64"],
                Layers=lambda_layers,
                Tags=merge_custom_tags(
                    {
                        "PipelineId": pipeline_id,
                        "TenantId": tenant_id,
                        "ManagedBy": "medialake-pipeline-service",
                        "SatelliteRegion": self._region,
                        "SatelliteMode": "true",
                    }
                ),
                TracingConfig={"Mode": "Active"},
            )
            function_arn = create_resp["FunctionArn"]

            # Create event source mapping (SQS → trigger Lambda)
            self._create_event_source_mapping(queue_arn, function_arn)

            logger.info(
                "Satellite trigger Lambda created",
                extra={"function_name": function_name, "region": self._region},
            )

            if not self._wait_for_lambda_active(function_name):
                raise RuntimeError(f"Lambda {function_name} did not become Active within timeout")
            return function_arn

        except self.lambda_client.exceptions.ResourceConflictException:
            logger.info(
                "Trigger Lambda already exists, updating configuration",
                extra={"function_name": function_name},
            )
            self.lambda_client.update_function_configuration(
                FunctionName=function_name,
                Environment={"Variables": env_vars},
                Layers=lambda_layers,
            )
            resp = self.lambda_client.get_function(FunctionName=function_name)
            return resp["Configuration"]["FunctionArn"]

    def _create_event_source_mapping(
        self,
        queue_arn: str,
        function_arn: str,
    ) -> str | None:
        """Create Lambda event source mapping (SQS → Lambda).

        Idempotent — if a mapping already exists, returns the existing UUID.

        Returns:
            Event source mapping UUID, or None on failure.
        """
        try:
            resp = self.lambda_client.create_event_source_mapping(
                EventSourceArn=queue_arn,
                FunctionName=function_arn,
                BatchSize=10,
                Enabled=True,
                FunctionResponseTypes=["ReportBatchItemFailures"],
            )
            uuid = resp.get("UUID")
            logger.info("Event source mapping created", extra={"uuid": uuid})
            return uuid
        except self.lambda_client.exceptions.ResourceConflictException:
            logger.info("Event source mapping already exists")
            paginator = self.lambda_client.get_paginator("list_event_source_mappings")
            for page in paginator.paginate(EventSourceArn=queue_arn, FunctionName=function_arn):
                for mapping in page.get("EventSourceMappings", []):
                    return mapping["UUID"]
            return None
        except Exception as e:
            logger.error("Failed to create event source mapping", extra={"error": str(e)})
            return None

    def _create_execution_status_rule(
        self,
        rule_name: str,
        pipeline_id: str,
        tenant_id: str,
        event_bus_name: str,
        sfn_arn: str,
    ) -> None:
        """Create an EventBridge rule for Step Functions execution status changes.

        Forwards execution status events to the satellite bus for cross-region
        forwarding to the primary bus.

        PutRule and PutTargets are both idempotent AWS operations.
        """
        event_pattern = json.dumps(
            {
                "source": ["aws.states"],
                "detail-type": [
                    "Step Functions Execution Status Change",
                ],
                "detail": {
                    "stateMachineArn": [sfn_arn],
                },
            }
        )

        self.events.put_rule(
            Name=rule_name,
            EventPattern=event_pattern,
            State="ENABLED",
            Description=f"Satellite execution status for pipeline {pipeline_id}",
            Tags=[
                {"Key": key, "Value": value}
                for key, value in merge_custom_tags(
                    {
                        "PipelineId": pipeline_id,
                        "TenantId": tenant_id,
                        "SatelliteRegion": self._region,
                    }
                ).items()
            ],
        )

        # Target: satellite EventBridge bus (for forwarding to primary)
        self.events.put_targets(
            Rule=rule_name,
            Targets=[
                {
                    "Id": f"pipeline-{pipeline_id[:8]}-exec-status",
                    "Arn": f"arn:aws:events:{self._region}:{self._account_id}:event-bus/{event_bus_name}",
                }
            ],
        )

        logger.info(
            "Satellite execution status EventBridge rule created",
            extra={"rule_name": rule_name, "region": self._region},
        )

    # =================================================================
    # Utility helpers
    # =================================================================

    def _wait_for_lambda_active(
        self,
        function_name: str,
        max_attempts: int = 30,
        delay_seconds: int = 2,
    ) -> bool:
        """Poll until Lambda function state is Active.

        Returns True if Active, False if timed out or failed.
        """
        for _attempt in range(max_attempts):
            try:
                resp = self.lambda_client.get_function(FunctionName=function_name)
                state = resp.get("Configuration", {}).get("State", "")
                if state == "Active":
                    return True
                if state == "Failed":
                    logger.error(
                        "Lambda entered Failed state",
                        extra={
                            "function_name": function_name,
                            "reason": resp.get("Configuration", {}).get("StateReason", ""),
                        },
                    )
                    return False
            except Exception as e:
                logger.warning(
                    "Error polling Lambda state",
                    extra={"function_name": function_name, "error": str(e)},
                )
            time.sleep(delay_seconds)
        logger.error(
            "Timed out waiting for Lambda Active state",
            extra={"function_name": function_name, "attempts": max_attempts},
        )
        return False

    @staticmethod
    def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
        """Parse an s3://bucket/key URI into (bucket, key)."""
        if not s3_uri.startswith("s3://"):
            raise ValueError(f"Invalid S3 URI: {s3_uri}")
        path = s3_uri[5:]
        slash_idx = path.index("/")
        return path[:slash_idx], path[slash_idx + 1 :]

    @staticmethod
    def _trigger_lambda_code() -> bytes:
        """Return minimal inline code for the trigger Lambda.

        In production, this would be replaced by code from the artifact bucket.
        """
        code = (
            "import json, os, boto3\n"
            "sfn = boto3.client('stepfunctions')\n"
            "def handler(event, context):\n"
            "    sfn_arn = os.environ['STATE_MACHINE_ARN']\n"
            "    for record in event.get('Records', []):\n"
            "        body = json.loads(record['body'])\n"
            "        sfn.start_execution(\n"
            "            stateMachineArn=sfn_arn,\n"
            "            input=json.dumps(body),\n"
            "        )\n"
            "    return {'statusCode': 200}\n"
        )
        return code.encode("utf-8")
