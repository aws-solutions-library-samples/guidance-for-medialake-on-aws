"""Permissions Service domain construct.

Creates the Permissions DynamoDB table, API Lambda, Resolution Worker Lambda,
EventBridge rule, and system permission set seeding custom resource for the
hierarchical permissions system.

Resources:
- DynamoDB TableV2 (PK/SK, GSI1, GSI2, TTL, PITR, on-demand)
- Permissions API Lambda (CRUD for permission sets)
- Resolution Worker Lambda (pre-computes team permissions)
- EventBridge rule (triggers worker on permission set changes)
- Custom Resource for seeding system permission sets
- SSM parameters for cross-stack references
- Domain layer (domain-permissions) for shared domain/infra code

"""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Aws, CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constants import CloudWatch, EnvVars, Lambda, LambdaLayers, ResourceNames
from constants import DynamoDB as DynamoConst
from constants import PermissionsService as PermissionsConst
from constructs.data.app_bus import AppBusTarget, app_bus_rule

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.custom_resource_provider import CustomResourceProvider, CustomResourceProviderProps
from ..core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    import_observability,
)
from ..data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig


@dataclass
class PermissionsServiceProps:
    """Properties for PermissionsService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        event_bus_name: EventBridge bus name for domain events.
        rest_api: Imported API Gateway REST API.
        authorizer_id: API Gateway authorizer ID from SSM.
        permissions_domain_layer: Per-domain Lambda layer (domain-permissions).
        removal_policy: CDK removal policy for resources.
        default_tenant_id: Tenant ID for system permission set seeding.
        users_table_name: Users table name — the provisioning worker writes the
            first admin's membership + active-tenant items.
        cognito_user_pool_id: Cognito User Pool ID — the provisioning worker
            creates the first admin via admin_create_user.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object  # apigateway.IRestApi
    authorizer_id: str
    permissions_domain_layer: lambda_.ILayerVersion
    removal_policy: RemovalPolicy = RemovalPolicy.RETAIN
    default_tenant_id: str = "default"
    users_table_name: str = ""
    cognito_user_pool_id: str = ""


class PermissionsService(Construct):
    """Permissions Service — DynamoDB table, API Lambda, worker Lambda, EventBridge rule.

    DynamoDB key patterns:
    - PK=TENANT#{t}#PS#{id} / SK=METADATA — permission set records
    - PK=TENANT#{t}#TEAM#{name} / SK=PS_ASSIGNMENT#{id} — team assignments
    - PK=TENANT#{t}#TEAM#{name} / SK=RESOLVED_PERMISSIONS — pre-resolved permissions

    GSI1 (GSI1PK + GSI1SK): list permission sets per tenant
    GSI2 (GSI2PK + GSI2SK): query teams per permission set
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PermissionsServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        # Shared by both managed dead-letter queues below. Created once because each
        # call adds its own SSM lookup.
        self._observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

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

        # 3. API Lambda
        self._api_fn = self._create_api_lambda(factory)

        # 4. Worker Lambda
        self._worker_fn = self._create_worker_lambda(factory)

        # 5. Tenant-provisioning worker — event-driven per-tenant
        #    seeding of system sets + first admin off TenantCreated.
        self._provision_fn = self._create_provision_worker_lambda(factory)

        # 6. EventBridge rule
        self._create_eventbridge_rule()

        # 6b. Tenant erasure: TenantDeletionRequested -> queue -> worker -> ack.
        self._erasure_fn = self._create_tenant_erasure_worker(factory)

        # 7. DynamoDB grants
        self._table_construct.table.grant_read_write_data(self._api_fn.function)
        self._table_construct.table.grant_read_write_data(self._worker_fn.function)
        self._table_construct.table.grant_read_write_data(self._provision_fn.function)

        # Namespace-existence check: a signed GET of the Schema
        # service's ``/schemas/blocks/by-namespace/{ns}`` route, never a read of
        # its table (AGENTS.md backend rule 10). Scoped to that one route.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{Aws.REGION}:{Aws.ACCOUNT_ID}:"
                    f"{self._props.rest_api.rest_api_id}/v1/GET/schemas/blocks/by-namespace/*"
                ],
            )
        )

        # 7b. Publish permissions domain events (PermissionSetCreated/Updated/
        # Deleted, PrincipalPermissionSetAssigned/Unassigned, TeamPermissionSet*)
        # to the shared app event bus. Without this grant, `publish_event`
        # (fire-and-forget — it swallows the PutEvents AccessDenied) silently
        # drops EVERY permissions event, so the resolve worker never runs and no
        # principal ever gets a RESOLVED_PERMISSIONS item: user-direct
        # permission-set assignments never reach `custom:permissions` in the
        # token. (Same failure mode the teams/users/tenants constructs already
        # guard against.)
        app_event_bus = events.EventBus.from_event_bus_name(
            self, "AppEventBus", self._props.event_bus_name
        )
        app_event_bus.grant_put_events_to(self._api_fn.function)

        # 8. Least-privilege grants for the provisioning worker's cross-domain
        #    writes (users table + Cognito) + its TenantCreated trigger.
        self._grant_provision_worker_access()
        self._grant_api_last_admin_reads()
        self._create_provision_eventbridge_rule()

        # 9. Seed system permission sets via custom resource
        self._create_seed_custom_resource()

    # ------------------------------------------------------------------
    # Resource creation
    # ------------------------------------------------------------------

    def _create_table(self) -> DynamoDBTable:
        """Create the Permissions DynamoDB table with GSI1 and GSI2."""
        return DynamoDBTable(
            self,
            "PermissionsTable",
            props=DynamoDBTableProps(
                table_name="permissions",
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
                ],
                time_to_live_attribute="ttl",
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/permissions"
                ),
            ),
        )

    def _create_api_lambda(self, factory: LambdaFactory):
        """Create the Permissions API Lambda."""
        return factory.api_function(
            "PermissionsApiFn",
            entry="backend/src/permissions/api",
            handler="handler.handler",
            resource_path="permissions",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Permissions Service API — CRUD for permission sets",
            domain_layer=self._props.permissions_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PERMISSIONS_TABLE_NAME": self._table_construct.table.table_name,
                # A non-wildcard namespace on a metadata grant is
                # verified at write time by a signed call to the Schema service's
                # by-namespace route on this same REST API. Derived from the api id
                # so the stack needs no cross-stack dependency to reach it.
                EnvVars.PLATFORM_API_BASE_URL: (
                    f"https://{self._props.rest_api.rest_api_id}.execute-api."
                    f"{Stack.of(self).region}.amazonaws.com/v1"
                ),
                # Read-only: the last-admin rule counts admin from roles, teams
                # and direct grants (shared_utilities.tenant_admins).
                "USERS_TABLE_NAME": self._props.users_table_name,
                "TEAMS_TABLE_NAME": self._teams_table_name(),
            },
            provisioned_concurrent_executions=0,
        )

    def _teams_table_name(self) -> str:
        return ResourceNames.table_name(
            DynamoConst.TEAMS_TABLE, self._props.environment, self._props.resource_prefix
        )

    def _grant_api_last_admin_reads(self) -> None:
        """Read-only access the last-admin rule needs: Users (the tenant's member
        list, by index) and Teams (team status and members)."""
        region = self.stack_region
        account = self.stack_account
        users_arn = f"arn:aws:dynamodb:{region}:{account}:table/{self._props.users_table_name}"
        teams_arn = f"arn:aws:dynamodb:{region}:{account}:table/{self._teams_table_name()}"
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(actions=["dynamodb:Query"], resources=[f"{users_arn}/index/*"])
        )
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Query"], resources=[teams_arn]
            )
        )

    def _create_worker_lambda(self, factory: LambdaFactory):
        """Create the Resolution Worker Lambda."""
        return factory.worker_function(
            "PermissionsResolveWorkerFn",
            entry="backend/src/permissions/workers/resolve_team_permissions",
            handler="handler.handler",
            function_name="permissions-resolve-worker",
            description="Resolution Worker — pre-computes team permissions on PS changes",
            domain_layer=self._props.permissions_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PERMISSIONS_TABLE_NAME": self._table_construct.table.table_name,
            },
        )

    def _create_provision_worker_lambda(self, factory: LambdaFactory):
        """Create the Tenant-Provisioning Worker Lambda.

        Owned by the permissions domain (holds the permissions-table IAM). It
        also writes the users table and calls Cognito with least-privilege IAM
        (granted separately). Uses the permissions domain layer so
        ``infra.repositories.PermissionsRepository`` is importable at runtime.
        """
        return factory.worker_function(
            "PermissionsProvisionTenantWorkerFn",
            entry="backend/src/permissions/workers/provision_tenant",
            handler="handler.handler",
            function_name=PermissionsConst.PROVISION_WORKER_FUNCTION,
            description="Tenant-Provisioning Worker — seeds system sets + first admin on TenantCreated",
            domain_layer=self._props.permissions_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PERMISSIONS_TABLE_NAME": self._table_construct.table.table_name,
                "USERS_TABLE_NAME": self._props.users_table_name,
                "COGNITO_USER_POOL_ID": self._props.cognito_user_pool_id,
                # Config table — the provisioning worker seeds the new tenant's
                # CONFIG row, system collection types, and delegation postures via
                # the shared seed registry (imported by deterministic name; the
                # Config service owns this table, a CFN export would couple stacks).
                "CONFIG_TABLE_NAME": ResourceNames.table_name(
                    DynamoConst.CONFIG_TABLE,
                    self._props.environment,
                    self._props.resource_prefix,
                ),
            },
        )

    def _create_tenant_erasure_worker(self, factory: LambdaFactory):
        """Erase a deleted tenant's permission rows (``workers/tenant_erasure``).

        ``TenantDeletionRequested`` -> managed queue (DLQ + alarms) -> worker, then a
        ``TenantDataErased{domain: permissions}`` ack for audit's erasure verification. The
        worker has its own role and may touch only the permissions table (a prefix sweep with
        a checkpoint row) and publish the ack. A long erasure queues the same event again.
        """
        from ..data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps

        props = self._props
        fn = factory.worker_function(
            "PermissionsTenantErasureFn",
            entry="backend/src/permissions/workers/tenant_erasure",
            handler="handler.handler",
            function_name=PermissionsConst.TENANT_ERASURE_FUNCTION,
            description="Tenant erasure: deletes a deleted tenant's permissions rows",
            domain_layer=props.permissions_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PERMISSIONS_TABLE_NAME": self._table_construct.table.table_name,
            },
        )
        self._table_construct.table.grant_read_write_data(fn.function)
        bus = events.EventBus.from_event_bus_name(self, "ErasureAppBus", props.event_bus_name)
        bus.grant_put_events_to(fn.function)
        subscription = BufferedSubscription(
            self,
            "TenantErasureSubscription",
            BufferedSubscriptionProps(
                name="permissions-tenant-erasure",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="permissions",
                event_bus=bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.tenants"], detail_type=["TenantDeletionRequested"]
                ),
                function=fn.function,
                observability=self._observability,
                batch_size=1,
                max_concurrency=2,
                max_receive_count=20,
            ),
        )
        subscription.queue.grant_send_messages(fn.function)
        fn.function.add_environment("ERASURE_QUEUE_URL", subscription.queue.queue_url)
        return fn

    def _grant_provision_worker_access(self) -> None:
        """Least-privilege IAM for the provisioning worker's cross-domain writes.

        The permissions table is already granted (grant_read_write_data). Here we
        add: users-table read/write (membership + active-tenant items, including
        the GSI for membership lookups) and the two Cognito admin actions used to
        create the first admin.
        """
        region = self.stack_region
        account = self.stack_account

        users_table_arn = (
            f"arn:aws:dynamodb:{region}:{account}:table/{self._props.users_table_name}"
        )
        self._provision_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                    # The first admin's active-tenant pointer is set in a transaction
                    # that checks the membership (MembershipStore._transact_pointer).
                    "dynamodb:ConditionCheckItem",
                ],
                resources=[users_table_arn, f"{users_table_arn}/index/*"],
            )
        )

        self._provision_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "cognito-idp:AdminCreateUser",
                    "cognito-idp:AdminGetUser",
                ],
                resources=[
                    f"arn:aws:cognito-idp:{region}:{account}:userpool/"
                    f"{self._props.cognito_user_pool_id}"
                ],
            )
        )

        # Config-table access for the seed registry (tenant CONFIG row, system
        # collection types, delegation postures). Least-privilege: the seed
        # providers only put/update rows under the tenant's own partition and
        # read the applied-hash marker; no delete. The Config service owns this
        # table — referenced by deterministic name to avoid cross-stack coupling.
        config_table_arn = f"arn:aws:dynamodb:{region}:{account}:table/" + ResourceNames.table_name(
            DynamoConst.CONFIG_TABLE,
            self._props.environment,
            self._props.resource_prefix,
        )
        self._provision_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                ],
                resources=[config_table_arn, f"{config_table_arn}/index/*"],
            )
        )

    @property
    def stack_region(self) -> str:
        from aws_cdk import Stack

        return Stack.of(self).region

    @property
    def stack_account(self) -> str:
        from aws_cdk import Stack

        return Stack.of(self).account

    def _create_provision_eventbridge_rule(self) -> None:
        """Route ``TenantCreated`` (media-lake.tenants) to the provisioning worker.

        Mirrors the resolve-worker's durable-delivery pattern: the Lambda target
        gets retry + a dedicated DLQ so a dropped/failed provisioning invocation
        is retried and, after retries, DLQ'd for operator recovery — a tenant is
        never silently left permissionless (AC #5).
        """
        event_bus = events.EventBus.from_event_bus_name(
            self, "ProvisionAppBus", self._props.event_bus_name
        )

        provision_dlq = ManagedDeadLetterQueue(
            self,
            "PermissionsProvisionTenantWorker",
            ManagedDeadLetterQueueProps(
                name=PermissionsConst.PROVISION_WORKER_DLQ,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="permissions",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                removal_policy=self._props.removal_policy,
            ),
        ).dlq
        self._provision_dlq = provision_dlq

        app_bus_rule(
            self,
            "TenantCreatedProvisioningRule",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=[PermissionsConst.TENANTS_EVENT_SOURCE],
                detail_type=[PermissionsConst.TENANT_CREATED_DETAIL_TYPE],
            ),
            targets=[
                AppBusTarget.function(
                    self._provision_fn.function,
                    retry_attempts=PermissionsConst.PROVISION_WORKER_RETRY_ATTEMPTS,
                    dead_letter_queue=provision_dlq,
                )
            ],
        )

    def _create_eventbridge_rule(self) -> None:
        """Create EventBridge rules to trigger the worker on relevant events.

        (AC #4) — durable delivery. Each rule's Lambda target
        is configured with retry + a dead-letter queue so a dropped/failed
        worker invocation does not silently strand a principal in a stale state
        until its 1 h resolved-item TTL expires (best-effort → at-least-once,
        the delivery half of the bounded-window guarantee). The domain-side
        ``_publish_event`` remains fire-and-forget (publish half); together they
        bound "an event is lost → a principal is stale forever" to "retried,
        then DLQ'd for operator recovery". A full transactional outbox is out of
        scope for v2 (documented limitation).
        """
        event_bus = events.EventBus.from_event_bus_name(self, "AppBus", self._props.event_bus_name)

        # Shared async-invocation DLQ for the worker's EventBridge targets.
        # For EventBridge → Lambda targets the ``dead_letter_queue`` is the async
        # invoke destination (an IQueue passed directly) — NOT the SQS-source
        # ``sqs.DeadLetterQueue`` redrive-policy object used by schema/prompts
        # (those wire an SQS *source* queue). Encrypted + SSL-enforced +
        # least-privilege (CDK auto-grants EventBridge sqs:SendMessage on attach).
        worker_dlq = ManagedDeadLetterQueue(
            self,
            "PermissionsResolveWorker",
            ManagedDeadLetterQueueProps(
                name=PermissionsConst.RESOLVE_WORKER_DLQ,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="permissions",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                removal_policy=self._props.removal_policy,
            ),
        ).dlq
        self._worker_dlq = worker_dlq

        def _worker_target() -> AppBusTarget:
            """A worker target with retry + DLQ (a fresh target per rule)."""
            return AppBusTarget.function(
                self._worker_fn.function,
                retry_attempts=PermissionsConst.RESOLVE_WORKER_RETRY_ATTEMPTS,
                dead_letter_queue=worker_dlq,
            )

        # Rule 1: Permission set lifecycle events (own domain)
        app_bus_rule(
            self,
            "PermissionSetEventsRule",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.permissions"],
                detail_type=[
                    "PermissionSetCreated",
                    "PermissionSetUpdated",
                    "PermissionSetDeleted",
                    "TeamPermissionSetAssigned",
                    "TeamPermissionSetUnassigned",
                    # Subject-type-agnostic assignment events: a
                    # user- or team-assignment recomputes the affected principal's
                    # RESOLVED_PERMISSIONS (USER materializes the item the token
                    # path unions in for AC #1).
                    "PrincipalPermissionSetAssigned",
                    "PrincipalPermissionSetUnassigned",
                ],
            ),
            targets=[_worker_target()],
        )

        # Rule 2: Team membership changes → recompute resolved permissions.
        # (AC #6): kept as observability-only / inert-by-design.
        # These media-lake.teams payloads carry team_id (not the
        # principal_type/principal_id/permission_set_id the worker acts on), so
        # the worker emits an ``UnhandledRoutedEvent`` metric + warning rather
        # than silently no-op'ing. Membership-change propagation is already
        # reflected on next token refresh via the Cognito group→team union in
        # pre_token_gen; membership lifecycle is owned elsewhere. This change
        # is scoped to permission-set change propagation, so we do NOT
        # build membership recompute here. Rule retained (not deleted) so the
        # observability signal exists if these events start flowing.
        app_bus_rule(
            self,
            "TeamMembershipEventsRule",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.teams"],
                detail_type=[
                    "TeamMemberAdded",
                    "TeamMemberRemoved",
                    "TeamPermissionsUpdated",
                    "TeamDeleted",
                ],
            ),
            targets=[_worker_target()],
        )

        # Rule 3: User lifecycle events → cascade permission cleanup.
        # Same inert-by-design / observability-only status as Rule 2.
        app_bus_rule(
            self,
            "UserLifecycleEventsRule",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.users"],
                detail_type=["UserDeleted"],
            ),
            targets=[_worker_target()],
        )

    def _lookup_shared_utilities_layer(self) -> lambda_.ILayerVersion:
        """Resolve the shared-utilities layer ARN from SSM for the seed Lambda."""
        ssm_path = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=self._props.resource_prefix,
            layer_name="shared-utilities",
            python_version=Lambda.PYTHON_VERSION,
            architecture="arm64",
            environment=self._props.environment,
        )
        from aws_cdk import aws_ssm as ssm

        layer_arn = ssm.StringParameter.value_for_string_parameter(self, ssm_path)
        return lambda_.LayerVersion.from_layer_version_arn(
            self, "SeedSharedUtilitiesLayer", layer_arn
        )

    def _lookup_powertools_layer(self) -> lambda_.ILayerVersion:
        """Resolve the AWS Powertools Python managed layer for the seed Lambda.

        The shared-utilities layer carries only ``requests`` + its deps — the
        seed handler transitively imports ``aws_lambda_powertools`` (via
        ``shared_utilities.system_permission_sets``), so the Powertools managed
        layer must be attached alongside it, matching the LambdaFactory base
        (Powertools + shared-utils) convention.
        """

        layer_arn = Lambda.powertools_layer_arn(region=Aws.REGION, architecture="arm64")
        return lambda_.LayerVersion.from_layer_version_arn(self, "SeedPowertoolsLayer", layer_arn)

    def _create_seed_custom_resource(self) -> None:
        """Create custom resource to seed system permission sets on deployment.

        Seeds Viewer, Editor, Admin system permission sets and default team
        assignments if they don't already exist. Uses force=True so definition
        changes propagate on redeploy.

        A content hash of the definitions source file is passed as a CR property
        so CloudFormation detects changes and re-invokes the seed Lambda — fixing
        the silent-no-update gap where static properties caused CloudFormation to
        skip re-invocation on redeploy.

        """
        resource_prefix = self._props.resource_prefix
        log_retention = CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)

        # Resolve handler code path
        handler_path = (
            Path(__file__).parent.parent.parent / "custom_resources" / "seed_permission_sets"
        )

        # Compute a content hash of the definitions source so CloudFormation
        # re-invokes the seed Lambda whenever the definitions change.
        definitions_source = (
            Path(__file__).parent.parent.parent.parent
            / "layers"
            / "shared-utilities"
            / "python"
            / "shared_utilities"
            / "system_permission_sets.py"
        )
        import hashlib

        definitions_content_hash = hashlib.sha256(definitions_source.read_bytes()).hexdigest()[:16]

        # Log group for the seed Lambda
        seed_log_group = logs.LogGroup(
            self,
            "SeedPermissionsLogGroup",
            log_group_name=(
                f"/aws/lambda/{resource_prefix}-{self._props.environment}-permissions-seed"
            ),
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Shared-utilities layer — the seed handler imports the single source of
        # truth ``shared_utilities.system_permission_sets``.
        # Powertools managed layer is required alongside it because that module
        # transitively imports ``aws_lambda_powertools`` (not bundled in the
        # shared-utilities layer, which carries only requests + deps).
        shared_utils_layer = self._lookup_shared_utilities_layer()
        # Powertools managed layer — ``shared_utilities/__init__`` imports
        # ``aws_lambda_powertools`` (and pydantic) at module level, and the
        # shared-utilities layer bundles neither (its only runtime dep is
        # requests). Raw ``lambda_.Function``s don't get the Powertools layer
        # PythonLambdaConstruct always attaches, so attach it explicitly —
        # without it the seed Lambda fails with
        # ``ModuleNotFoundError: No module named 'aws_lambda_powertools'``.
        powertools_layer = self._lookup_powertools_layer()

        # Seed Lambda function
        seed_fn = lambda_.Function(
            self,
            "SeedPermissionsFn",
            function_name=(f"{resource_prefix}-{self._props.environment}-permissions-seed"),
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            layers=[powertools_layer, shared_utils_layer],
            timeout=Duration.minutes(5),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Seeds system permission sets on deployment",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "permissions-seed",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        # Grant DynamoDB read/write to the seed Lambda
        self._table_construct.table.grant_read_write_data(seed_fn)

        # The cross-tenant reconciliation sweep emits PermissionSetUpdated so
        # the resolution worker recomputes RESOLVED_PERMISSIONS after a
        # definitions change reaches pre-existing tenants.
        seed_bus = events.EventBus.from_event_bus_name(
            self, "SeedAppBus", self._props.event_bus_name
        )
        seed_bus.grant_put_events_to(seed_fn)

        # Provider with proper log group management
        provider = CustomResourceProvider(
            self,
            "SeedPermissionsProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Custom Resource — triggers seeding on Create and Update.
        # DefinitionsHash changes whenever the seed definitions change, forcing
        # CloudFormation to send an Update event to the provider.
        CustomResource(
            self,
            "SeedPermissionsCR",
            service_token=provider.service_token,
            properties={
                "TableName": self._table_construct.table.table_name,
                "DefaultTenantId": self._props.default_tenant_id,
                "DefinitionsHash": definitions_content_hash,
                "EventBusName": self._props.event_bus_name,
            },
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def table(self) -> dynamodb.ITable:
        """The Permissions DynamoDB table."""
        return self._table_construct.table

    @property
    def table_name(self) -> str:
        """The Permissions DynamoDB table name."""
        return self._table_construct.table.table_name
