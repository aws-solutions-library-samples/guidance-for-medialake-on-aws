"""Integration Service domain construct.

Creates the Integrations DynamoDB table, API Lambda, Token Refresh Worker Lambda,
Rotation Reminder Worker Lambda, Token Refresh Scheduler Lambda, and IAM permissions for the centralized
credential management system.

Resources:
- DynamoDB TableV2 (PK/SK, GSI1, GSI2, GSI3, GSI4, TTL, PITR, Streams, on-demand)
- Integration API Lambda (CRUD, rotation, testing, internal resolution)
- Token Refresh Worker Lambda (SQS-triggered)
- Rotation Reminder Worker Lambda (EventBridge scheduled)
- Token Refresh Scheduler Lambda (EventBridge scheduled; queues tokens that are due)
- SSM parameters for cross-stack references

"""

import json
from dataclasses import dataclass, field

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

from constants import EnvVars
from constants import IntegrationService as IntConst

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.api_lambda import ApiLambdaConstruct, ApiLambdaProps
from ..compute.lambda_profiles import LambdaProfiles
from ..compute.python_lambda import PythonLambdaConstruct
from ..core import ManagedQueue, ManagedQueueProps, import_observability
from ..data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig


@dataclass
class IntegrationServiceProps:
    """Properties for IntegrationService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        resource_prefix: Resource prefix for naming (e.g. "mlake").
        event_bus_name: EventBridge bus name for domain events.
        rest_api: Imported API Gateway REST API.
        authorizer_id: API Gateway authorizer ID from SSM.
        integrations_domain_layer: Per-domain Lambda layer (domain-integrations).
        secret_resource_tags: Deployment tags applied to runtime-created secrets.
            Secrets are created by the API Lambda at request time, not by
            CloudFormation, so CDK's stack-level tags never reach them; this
            carries the same tag set through to ``CreateSecret``.
        cmk_arn: Optional operator-supplied KMS key for integration secrets. When
            empty, Secrets Manager uses the AWS-managed key. When set, every
            component that reads a credential is granted use of the key.
        allow_localhost_oauth_redirect: Development flag. The OAuth sign-in only
            accepts a redirect URI on this deployment's web app origin (the
            CloudFront domain); when True it also accepts http on localhost.
        removal_policy: CDK removal policy for resources.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object  # apigateway.IRestApi
    authorizer_id: str
    integrations_domain_layer: lambda_.ILayerVersion
    secret_resource_tags: dict[str, str] = field(default_factory=dict)
    cmk_arn: str = ""
    allow_localhost_oauth_redirect: bool = False
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class IntegrationService(Construct):
    """Integration Service — DynamoDB table, API Lambda, worker Lambdas.

    DynamoDB key patterns:
    - PK=TENANT#{t}#INTEGRATION#{i} / SK=METADATA — integration records
    - PK=TENANT#{t}#INTEGRATION_AUDIT#{i} / SK=AUDIT#{ts}#{auditId} — audit records

    GSI1 (GSI1PK + GSI1SK): list integrations by tenant + type
    GSI2 (GSI2PK + GSI2SK): resolve integration by name
    GSI3 (GSI3PK + GSI3SK): query audit logs by tenant
    GSI4 (GSI4PK + GSI4SK): sparse; signed-in OAuth integrations by token expiry
    (the refresh schedule, see ``domain/oauth_providers.py``)

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: IntegrationServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        # 1. DynamoDB table
        self._table_construct = self._create_table()

        # 2. Lambda factory
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        # 3. SQS queue for token refresh worker
        self._token_refresh_queue = self._create_token_refresh_queue()

        # 4. API Lambda
        self._api_fn = self._create_api_lambda(factory)

        # 5. Token Refresh Worker Lambda
        self._token_refresh_worker = self._create_token_refresh_worker(factory)

        # 6. Rotation Reminder Worker Lambda
        self._rotation_reminder_worker = self._create_rotation_reminder_worker(factory)

        # 7. Token Refresh Scheduler Lambda
        self._token_refresh_scheduler = self._create_token_refresh_scheduler(factory)

        # 8. IAM permissions
        self._grant_permissions()

        # 9. SSM parameters
        self._create_ssm_parameters()

    # ------------------------------------------------------------------
    # Encryption
    # ------------------------------------------------------------------

    def _grant_cmk_use(self, lambda_construct: object) -> None:
        """Allow ``lambda_construct`` to use the operator-supplied CMK, if any.

        Secrets Manager calls KMS on the caller's behalf, so a principal that
        creates, rotates, or reads a CMK-encrypted secret needs ``Decrypt`` +
        ``GenerateDataKey*`` on the key. Granted only when a key is configured;
        with the AWS-managed key these permissions are implicit.

        Scoped to the configured key ARN — never ``*`` — and further narrowed with
        a ``kms:ViaService`` condition so this grant cannot be used to decrypt
        anything outside Secrets Manager.
        """
        if not self._props.cmk_arn:
            return
        lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="UseIntegrationsCmkViaSecretsManager",
                actions=[
                    "kms:Decrypt",
                    "kms:DescribeKey",
                    "kms:GenerateDataKey",
                    "kms:GenerateDataKeyWithoutPlaintext",
                ],
                resources=[self._props.cmk_arn],
                conditions={
                    "StringEquals": {
                        "kms:ViaService": f"secretsmanager.{cdk.Aws.REGION}.amazonaws.com"
                    }
                },
            )
        )

    # ------------------------------------------------------------------
    # Resource creation
    # ------------------------------------------------------------------

    def _create_table(self) -> DynamoDBTable:
        """Create the Integrations DynamoDB table with GSI1, GSI2, GSI3."""
        return DynamoDBTable(
            self,
            "IntegrationsTable",
            props=DynamoDBTableProps(
                table_name=IntConst.INTEGRATIONS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="GSI1",
                        partition_key_name="GSI1PK",
                        sort_key_name="GSI1SK",
                    ),
                    GSIConfig(
                        index_name="GSI2",
                        partition_key_name="GSI2PK",
                        sort_key_name="GSI2SK",
                    ),
                    GSIConfig(
                        index_name="GSI3",
                        partition_key_name="GSI3PK",
                        sort_key_name="GSI3SK",
                    ),
                    GSIConfig(
                        index_name="GSI4",
                        partition_key_name="GSI4PK",
                        sort_key_name="GSI4SK",
                    ),
                ],
                time_to_live_attribute="ttl",
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                point_in_time_recovery=True,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/integrations"
                ),
            ),
        )

    def _create_token_refresh_queue(self) -> sqs.Queue:
        """Create SQS queue for token refresh worker."""
        observability = import_observability(
            self,
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )
        return ManagedQueue(
            self,
            "TokenRefresh",
            ManagedQueueProps(
                name="integration-token-refresh",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="integrations",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.minutes(6),  # 6x Lambda timeout (5 min)
            ),
        ).queue

    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        """Create the Integration API Lambda (512 MB, 30s timeout)."""
        # Resolve API Gateway endpoint for cross-service calls
        from constants import SSMPaths

        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            cdk.Stack.of(self),
            SSMPaths.api_gateway_rest_api_endpoint(
                self._props.resource_prefix, self._props.environment
            ),
        )

        # Create the Lambda with custom profile (512 MB, 30s)
        lambda_fn = factory.custom_function(
            "IntegrationApiLambda",
            entry="backend/src/integrations/api",
            handler="handler.handler",
            profile=LambdaProfiles.API,
            memory_size_mb=512,
            timeout=Duration.seconds(30),
            function_name="integrations-api",
            description="Integration Service API — CRUD, rotation, testing, resolution",
            domain_layer=self._props.integrations_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "INTEGRATIONS_TABLE_NAME": self._table_construct.table.table_name,
                "STACK_PREFIX": f"{self._props.resource_prefix}-{self._props.environment}",
                "TOKEN_REFRESH_QUEUE_URL": self._token_refresh_queue.queue_url,
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # Runtime-created secrets carry the deployment tag set (CDK stack
                # tags never reach them) plus tenant/integration identity tags.
                "INTEGRATION_RESOURCE_TAGS": json.dumps(
                    self._props.secret_resource_tags, sort_keys=True
                ),
                "INTEGRATIONS_CMK_ARN": self._props.cmk_arn,
                # The OAuth redirect URI is pinned to the web app's origin: the SSM
                # parameter that holds its CloudFront domain, read by the function.
                "WEB_APP_ORIGIN_SSM_PARAM": SSMPaths.cloudfront_domain(
                    self._props.resource_prefix, self._props.environment
                ),
                "OAUTH_ALLOW_LOCALHOST_REDIRECT": (
                    "true" if self._props.allow_localhost_oauth_redirect else "false"
                ),
            },
        )

        # Wrap with ApiLambdaConstruct for API Gateway integration
        api_props = ApiLambdaProps(
            resource_path="integrations",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
        )

        return ApiLambdaConstruct(
            self, "IntegrationApiFn", props=api_props, lambda_construct=lambda_fn
        )

    def _create_token_refresh_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Create the Token Refresh Worker Lambda (1024 MB, 5 min timeout)."""
        from aws_cdk import aws_lambda_event_sources as event_sources

        worker = factory.worker_function(
            "TokenRefreshWorkerFn",
            entry="backend/src/integrations/workers/token_refresh",
            function_name="integration-token-refresh-worker",
            profile=LambdaProfiles.BACKGROUND,
            description="Token Refresh Worker — refreshes OAuth tokens via SQS",
            domain_layer=self._props.integrations_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "INTEGRATIONS_TABLE_NAME": self._table_construct.table.table_name,
                "STACK_PREFIX": f"{self._props.resource_prefix}-{self._props.environment}",
                "INTEGRATIONS_CMK_ARN": self._props.cmk_arn,
            },
        )

        # SQS trigger
        worker.function.add_event_source(
            event_sources.SqsEventSource(
                self._token_refresh_queue,
                batch_size=1,
            )
        )

        return worker

    def _create_rotation_reminder_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Create the Rotation Reminder Worker Lambda (1024 MB, 5 min timeout)."""
        worker = factory.worker_function(
            "RotationReminderWorkerFn",
            entry="backend/src/integrations/workers/rotation_reminder",
            function_name="integration-rotation-reminder-worker",
            profile=LambdaProfiles.BACKGROUND,
            description="Rotation Reminder Worker — evaluates rotation schedules",
            domain_layer=self._props.integrations_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "INTEGRATIONS_TABLE_NAME": self._table_construct.table.table_name,
            },
        )

        # EventBridge scheduled rule — runs daily
        events.EventBus.from_event_bus_name(self, "AppBus", self._props.event_bus_name)

        events.Rule(
            self,
            "RotationReminderSchedule",
            schedule=events.Schedule.rate(Duration.days(1)),
            targets=[events_targets.LambdaFunction(worker.function)],
        )

        return worker

    def _create_token_refresh_scheduler(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Create the Token Refresh Scheduler Lambda, run every 5 minutes.

        It queues each integration whose token expires within the refresh lead (10
        minutes), so every token gets at least one run inside its window.
        """
        worker = factory.worker_function(
            "TokenRefreshSchedulerFn",
            entry="backend/src/integrations/workers/token_refresh_scheduler",
            function_name="integration-token-refresh-scheduler",
            profile=LambdaProfiles.BACKGROUND,
            description="Token Refresh Scheduler — queues OAuth tokens that are due for renewal",
            domain_layer=self._props.integrations_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "INTEGRATIONS_TABLE_NAME": self._table_construct.table.table_name,
                "TOKEN_REFRESH_QUEUE_URL": self._token_refresh_queue.queue_url,
            },
        )

        events.Rule(
            self,
            "TokenRefreshSchedule",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            targets=[events_targets.LambdaFunction(worker.function)],
        )

        return worker

    def _grant_permissions(self) -> None:
        """Grant least-privilege IAM permissions to all Lambdas."""
        table = self._table_construct.table
        table_arn = table.table_arn

        # --- API Lambda permissions ---
        # DynamoDB table + indexes read/write
        table.grant_read_write_data(self._api_fn.function)
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{table_arn}/index/*"],
            )
        )

        # Secrets Manager CRUD scoped to integration path prefix
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "secretsmanager:CreateSecret",
                    "secretsmanager:GetSecretValue",
                    "secretsmanager:PutSecretValue",
                    "secretsmanager:UpdateSecret",
                    "secretsmanager:DeleteSecret",
                    "secretsmanager:DescribeSecret",
                    "secretsmanager:TagResource",
                ],
                resources=[
                    f"arn:aws:secretsmanager:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:secret:{self._props.resource_prefix}-{self._props.environment}/*/{IntConst.SECRETS_PATH_PREFIX}/*"
                ],
            )
        )

        # Customer-managed key (optional, operator-supplied at deploy time). Secrets
        # Manager encrypts/decrypts the secret material with it, so every component
        # that creates, rotates, or reads a credential must be able to USE the key —
        # without these grants an operator who supplies a CMK breaks credential
        # storage entirely. With no CMK configured the AWS-managed key applies and
        # no grant is needed.
        self._grant_cmk_use(self._api_fn.lambda_construct)

        # EventBridge PutEvents
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )

        # The sign-in pins its redirect URI to the web app's origin: read that one parameter.
        from constants import SSMPaths as _SSMPaths

        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadWebAppOrigin",
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:parameter"
                    + _SSMPaths.cloudfront_domain(
                        self._props.resource_prefix, self._props.environment
                    )
                ],
            )
        )

        # SQS SendMessage for token refresh queue
        self._token_refresh_queue.grant_send_messages(self._api_fn.function)

        # execute-api:Invoke for cross-service calls (e.g., checking provider references on delete)
        from constants import SSMPaths

        stack = cdk.Stack.of(self)
        rest_api_id = ssm.StringParameter.value_for_string_parameter(
            stack,
            SSMPaths.api_gateway_rest_api_id(self._props.resource_prefix, self._props.environment),
        )
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:{rest_api_id}/v1/*"
                ],
            )
        )

        # Discovery for the admin "connect a state machine" screen: read-only, and
        # necessarily account-wide because the point is to enumerate what exists.
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListExternalStateMachines",
                actions=["states:ListStateMachines"],
                resources=["*"],
            )
        )

        # Maintain the external SFN invoker role, so registering a target no
        # longer needs an operator in the IAM console.
        #
        # This is the one privilege escalation in the feature and it is contained
        # twice over, following `IAMRoleManagement` on the pipeline provisioner role:
        #
        # 1. NAME-scoped, never `*`: every action below is limited to the one
        #    `ext-sfn-invoker*` role-name pattern.
        # 2. BOUNDARY-capped: `iam:CreateRole` additionally requires the request to
        #    carry the boundary below (the `iam:PermissionsBoundary` condition), and
        #    the boundary caps the role at the three Step Functions actions the
        #    feature needs. IAM does not restrict what an inline policy may GRANT,
        #    so without the boundary, code execution in this Lambda could write
        #    `s3:*` into the role — the name scope alone does not prevent that.
        #
        # The route itself is admin-gated (`integrations:create` at the edge,
        # `ctx.is_admin` in-handler); the boundary is defense in depth behind it.
        invoker_boundary = iam.ManagedPolicy(
            self,
            "ExtSfnInvokerBoundary",
            # No fixed name: a change to the description replaces the policy, and
            # CloudFormation cannot create the replacement under the name the old one
            # still holds. Everything that uses it reads the ARN.
            description=(
                "Permissions boundary for the runtime-created external SFN invoker "
                "role: caps it at starting and introspecting Step Functions "
                "executions, whatever its inline policy says."
            ),
            statements=[
                iam.PolicyStatement(
                    sid="CapAtStepFunctionsInvocation",
                    actions=[
                        "states:StartExecution",
                        "states:DescribeExecution",
                        "states:StopExecution",
                    ],
                    # `*` is correct FOR A BOUNDARY: it is a cap, not a grant. The
                    # effective permissions stay the intersection with the inline
                    # policy the provisioner derives from the registry, which names
                    # specific state machine ARNs and never `*`.
                    resources=["*"],
                )
            ],
        )
        self._api_fn.lambda_construct.function.add_environment(
            "EXT_SFN_INVOKER_BOUNDARY_ARN", invoker_boundary.managed_policy_arn
        )
        invoker_role_pattern = IntConst.ext_sfn_invoker_role_arn_pattern(
            cdk.Aws.ACCOUNT_ID,
            self._props.resource_prefix,
            self._props.environment,
        )
        # CreateRole is its own statement because its condition key exists only on
        # role-creation requests: putting it on the shared statement would make the
        # read/tag/policy actions unsatisfiable (an Allow whose condition never holds).
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="CreateExternalSfnInvokerRole",
                actions=["iam:CreateRole"],
                resources=[invoker_role_pattern],
                conditions={
                    "StringEquals": {"iam:PermissionsBoundary": invoker_boundary.managed_policy_arn}
                },
            )
        )
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                sid="ManageExternalSfnInvokerRole",
                actions=[
                    "iam:GetRole",
                    "iam:TagRole",
                    "iam:PutRolePolicy",
                    "iam:DeleteRolePolicy",
                    "iam:GetRolePolicy",
                ],
                resources=[invoker_role_pattern],
            )
        )

        # --- Token Refresh Worker permissions ---
        table.grant_read_write_data(self._token_refresh_worker.function)
        self._token_refresh_worker.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{table_arn}/index/*"],
            )
        )

        # Secrets Manager read/write for token refresh
        self._token_refresh_worker.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "secretsmanager:GetSecretValue",
                    "secretsmanager:PutSecretValue",
                    "secretsmanager:UpdateSecret",
                ],
                resources=[
                    f"arn:aws:secretsmanager:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:secret:{self._props.resource_prefix}-{self._props.environment}/*/{IntConst.SECRETS_PATH_PREFIX}/*"
                ],
            )
        )

        # The refresh worker rewrites secret material, so it needs the same CMK use
        # as the API Lambda when an operator supplies a key.
        self._grant_cmk_use(self._token_refresh_worker)

        # EventBridge PutEvents for token refresh worker
        self._token_refresh_worker.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )

        # --- Token Refresh Scheduler permissions ---
        # Reads only the refresh schedule index; sends only to the refresh queue.
        self._token_refresh_scheduler.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{table_arn}/index/GSI4"],
            )
        )
        self._token_refresh_queue.grant_send_messages(self._token_refresh_scheduler.function)

        # --- Rotation Reminder Worker permissions ---
        table.grant_read_data(self._rotation_reminder_worker.function)
        self._rotation_reminder_worker.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{table_arn}/index/*"],
            )
        )

        # EventBridge PutEvents for rotation reminders
        self._rotation_reminder_worker.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:event-bus/{self._props.event_bus_name}"
                ],
            )
        )

    def _create_ssm_parameters(self) -> None:
        """Create SSM parameters for cross-stack references."""
        ssm.StringParameter(
            self,
            "ApiLambdaArnParam",
            parameter_name=IntConst.SSMPaths.api_lambda_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._api_fn.function.function_arn,
            description="Integration Service API Lambda ARN",
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api(self) -> ApiLambdaConstruct:
        """The Integration API Lambda construct."""
        return self._api_fn

    @property
    def table(self) -> dynamodb.ITable:
        """The Integrations DynamoDB table."""
        return self._table_construct.table

    @property
    def table_name(self) -> str:
        """The Integrations DynamoDB table name."""
        return self._table_construct.table.table_name
