"""Users Service stack for Media Lake.

Self-contained service stack that owns:
- Users DynamoDB table (identity, membership, display name)
- Me DynamoDB table (preferences: settings, favorites, recents, searches)
- Users API Lambda (/users, and the /me profile, account and tenant routes)
- Me API Lambda (the rest of /me: the person's preferences)
- Me erasure worker (deletes a person's preferences when they or their access go)
- All IAM permissions for these resources

Cross-stack table references use deterministic ResourceNames.table_name()
instead of SSM lookups. Non-table SSM references (API Gateway, authorizer,
Cognito) still use SSM Parameter Store.

"""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Aws, CfnOutput, CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as lambda_destinations
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import CloudWatch, EnvVars, Lambda, LambdaLayers, ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    import_observability,
)
from constructs.core.domain_tags import DomainTagAspect
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class UsersServiceStackProps:
    """Properties for UsersServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    deploy_users_api: bool = True
    deploy_me_api: bool = True
    #: CloudWatch retention for this stack's Lambda log groups, from the deploy
    #: config. ``None`` keeps the platform default.
    log_retention: logs.RetentionDays | None = None


class UsersServiceStack(Stack):
    """Users Service stack — owns /users and /me API resources.

    Fully self-contained. Looks up the shared API Gateway, authorizer Lambda,
    and Cognito config from SSM Parameter Store. Creates its own
    RequestAuthorizer, DynamoDB table, Lambda functions, and triggers an
    API Gateway deployment at the end.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: UsersServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Look up everything from SSM (no cross-stack refs) ---

        # Shared REST API (deploy-time resolution for fresh deploy support)
        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        # Shared authorizer ID from SSM (created once in ApiStack)
        # Only look up if we're deploying at least one API
        self._authorizer_id: str | None = None
        if props.deploy_users_api or props.deploy_me_api:
            self._authorizer_id = self._create_authorizer()

        # Cognito User Pool ID (for Lambda env vars)
        self._cognito_user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment),
        )

        # --- Create service-owned resources ---

        self._users_table = self._create_users_table()
        self._me_table = self._create_me_table()

        # Seed initial user tenant records if AuthStack created an initial user
        self._seed_initial_user_tenant()

        # --- Domain layer lookup ---
        users_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="users",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._users_domain_layer = users_domain_layer

        me_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="me",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._me_domain_layer = me_domain_layer

        # Instantiate LambdaFactory for API Lambda creation
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                log_retention=self._log_retention,
            ),
        )

        self._users_api: ApiLambdaConstruct | None = None
        self._me_api: ApiLambdaConstruct | None = None

        if props.deploy_users_api:
            self._create_users_api()
        if props.deploy_me_api:
            self._create_me_api()
        if props.deploy_users_api:
            self._mount_identity_routes_on_me()
        self._create_me_erasure_worker()

        # Tenant-deprovision worker — erases the users domain's
        # memberships on the TenantDeletionRequested cascade.
        self._deprovision_fn: ApiLambdaConstruct | None = None
        self._create_deprovision_worker()

        # Trigger a new API Gateway deployment so the new resources go live
        self._create_api_deployment()

        self._create_outputs()

    # -----------------------------------------------------------------
    # SSM-based lookups
    # -----------------------------------------------------------------

    def _create_authorizer(self) -> str:
        """Look up the shared authorizer ID from SSM.

        The authorizer is created once in ApiStack and its ID is published
        to SSM. Service stacks reference this single authorizer via L1
        CfnMethod overrides to avoid creating duplicate authorizer resources.

        Returns:
            Authorizer ID string for use with ApiLambdaProps.authorizer_id.
        """
        return ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(
                self._props.resource_prefix, self._props.environment
            ),
        )

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_users_table(self) -> dynamodb.ITable:
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            GSIConfig,
        )

        table_construct = DynamoDBTable(
            self,
            "UsersTable",
            props=DynamoDBTableProps(
                table_name="users",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[GSIConfig(index_name="GSI1")],
                # No row here sets `ttl` since search history moved to the Me
                # table; the attribute stays enabled so a future expiring row type
                # needs no table change.
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=f"/{self._props.resource_prefix}/{self._props.environment}/users",
            ),
        )
        return table_construct.table

    def _create_me_table(self) -> dynamodb.ITable:
        """The Me service's own table: what a person chose about using the product.

        Kept apart from the users table so the Me Lambda can hold read-write on its
        data and nothing else; it used to have read-write on the whole users table,
        membership rows included. Search history rows carry a ``ttl`` so query text
        expires server-side.
        """
        from constructs.data.tables import DynamoDBTable, DynamoDBTableProps

        return DynamoDBTable(
            self,
            "MeTable",
            props=DynamoDBTableProps(
                table_name="me",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=f"/{self._props.resource_prefix}/{self._props.environment}/me",
            ),
        ).table

    def _seed_initial_user_tenant(self) -> None:
        """Seed DynamoDB Users table with ACTIVE_TENANT and MEMBERSHIP records.

        Reads the initial user email from SSM (written by InitialUserStack) and
        hands it to a dedicated custom-resource Lambda that resolves the user's
        Cognito sub by attribute NAME and seeds the tenant records keyed by sub.

        Why a Lambda: the previous AwsCustomResource
        seed read the sub via the flattened path ``UserAttributes.0.Value`` —
        but AdminGetUser returns attributes in NO guaranteed order, and in the
        deployed pool index 0 is the *email*. The seed therefore wrote
        ``USER#{email}`` rows the pre-token Lambda (which reads ``USER#{sub}``)
        never finds, so the initial user got no ``custom:tenant_id`` claim and
        was locked out of the default tenant. The handler also runs on Update
        (the old seed was Create-only, so fixes never re-executed).

        This runs in UsersServiceStack because it owns the Users table.
        InitialUserStack handles Cognito user creation and stores the email in SSM.
        """
        initial_user_email = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.initial_user_email(self._props.resource_prefix, self._props.environment),
        )

        resource_prefix = self._props.resource_prefix
        environment = self._props.environment
        handler_path = (
            Path(__file__).parent.parent / "custom_resources" / "seed_initial_user_tenant"
        )

        seed_log_group = logs.LogGroup(
            self,
            "SeedInitialUserTenantLogGroup",
            log_group_name=f"/aws/lambda/{resource_prefix}-{environment}-users-tenant-seed",
            retention=self._log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        seed_fn = lambda_.Function(
            self,
            "SeedInitialUserTenantFn",
            function_name=f"{resource_prefix}-{environment}-users-tenant-seed",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            code=lambda_.Code.from_asset(str(handler_path)),
            handler="handler.handler",
            # Shared utilities for the membership store (the one writer of
            # membership rows); it imports Powertools, which a bare Function
            # does not get automatically.
            layers=[
                lambda_.LayerVersion.from_layer_version_arn(
                    self,
                    "SeedInitialUserTenantPowertoolsLayer",
                    Lambda.powertools_layer_arn(region=Aws.REGION, architecture="arm64"),
                ),
                lambda_.LayerVersion.from_layer_version_arn(
                    self,
                    "SeedInitialUserTenantSharedUtilsLayer",
                    ssm.StringParameter.value_for_string_parameter(
                        self,
                        LambdaLayers.SSMPaths.layer_arn(
                            resource_prefix=resource_prefix,
                            layer_name="shared-utilities",
                            python_version=Lambda.PYTHON_VERSION,
                            architecture="arm64",
                            environment=environment,
                        ),
                    ),
                ),
            ],
            timeout=Duration.minutes(2),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Seeds the initial admin's tenant records (sub-keyed) on deployment",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "users-tenant-seed",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        # Seed rows through the membership store.
        seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                # The membership store reads before writing (GetItem, Query) and
                # sets the pointer in a transaction (ConditionCheck + Put).
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:Query",
                    "dynamodb:PutItem",
                    "dynamodb:ConditionCheckItem",
                ],
                resources=[self._users_table.table_arn],
            )
        )
        # The initial user's direct platform-operators grant (assignment +
        # resolved row; conditional puts, so GetItem is not needed).
        seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:PutItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/"
                    f"{self._permissions_table_name()}"
                ],
            )
        )
        # Resolve the initial user's sub from the pool.
        seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cognito-idp:AdminGetUser"],
                resources=[
                    f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/"
                    f"{self._cognito_user_pool_id}"
                ],
            )
        )

        provider = CustomResourceProvider(
            self,
            "SeedInitialUserTenantProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
                log_retention=self._log_retention,
            ),
        )

        CustomResource(
            self,
            "SeedInitialUserTenantCR",
            service_token=provider.service_token,
            properties={
                "TableName": self._users_table.table_name,
                "UserPoolId": self._cognito_user_pool_id,
                "InitialUserEmail": initial_user_email,
                "DefaultTenantId": "default",
                # The initial user's direct platform-operators grant.
                "PermissionsTableName": self._permissions_table_name(),
                # Bump to force a re-run (Update event) in already-deployed
                # environments; the handler's writes are conditional no-ops on
                # correctly-seeded data.
                #
                # v3: environments whose configured initial-user email changed
                # before InitialUserStack learned to provision on Update saw
                # this seed skip gracefully (the user did not exist in Cognito
                # yet). InitialUserEmail has not changed since, so without a
                # bump there is no property diff and no Update event — the newly
                # provisioned admin would get no ACTIVE_TENANT/MEMBERSHIP rows
                # and would land in the lobby with no tenant.
                #
                # v4: the platform plane became a direct grant
                # (platform-operators); re-run so existing environments' initial
                # user gets it.
                "SeedVersion": "4",
            },
        )

    def _create_users_api(self) -> None:
        assert self._authorizer_id is not None

        # Deterministic cross-stack table name (no SSM lookup needed)
        config_table_name = self._config_table_name()

        # Resolve Teams API URL from SSM for cross-service calls
        teams_api_url = ssm.StringParameter.value_for_string_parameter(
            self,
            f"/{self._props.resource_prefix}/{self._props.environment}/api-gateway/rest-api-endpoint",
        )

        self._users_api = self._factory.api_function(
            "UsersApi",
            entry="backend/src/users/api",
            handler="handler.handler",
            resource_path="users",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Users Service API",
            domain_layer=self._users_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "USERS_TABLE_NAME": self._users_table.table_name,
                "COGNITO_USER_POOL_ID": self._cognito_user_pool_id,
                "TENANTS_TABLE_NAME": config_table_name,
                EnvVars.PLATFORM_API_BASE_URL: teams_api_url,
            },
            provisioned_concurrent_executions=0,
        )
        self._users_table.grant_read_write_data(self._users_api.function)
        self._users_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "cognito-idp:AdminCreateUser",
                    "cognito-idp:AdminGetUser",
                    "cognito-idp:AdminDeleteUser",
                    "cognito-idp:AdminEnableUser",
                    "cognito-idp:AdminDisableUser",
                    "cognito-idp:AdminUpdateUserAttributes",
                    "cognito-idp:AdminResetUserPassword",
                    "cognito-idp:ListUsers",
                ],
                resources=[
                    f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/"
                    f"{self._cognito_user_pool_id}"
                ],
            )
        )
        # Grant read access to the config table for tenant lookups
        self._users_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Scan"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{config_table_name}"
                ],
            )
        )
        # Cross-service reads over the signed API (network reachability; the
        # ``users-service`` registry entry in api_stack.py is the authority):
        # GET /teams (the create-user picker, and the profile's team names via
        # ?memberId=) and the tenant display routes the /me tenant switcher uses.
        self._users_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/v1/GET/teams",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/v1/GET/tenants/displays",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/v1/GET/tenants/*/display",
                ],
            )
        )
        # Publish user domain events (UserCreated / UserDeleted / ...) to the
        # shared app event bus. Without this grant, `publish_event`
        # (fire-and-forget — it swallows the PutEvents AccessDenied) silently
        # drops every user event, so the Permissions resolve-team-permissions
        # worker never re-resolves on a team-membership change (stale grants).
        self._grant_put_events("Users", self._users_api.function)

    def _config_table_name(self) -> str:
        """The shared config table's name — the ONE derivation in this stack.

        Read by `/users` for its tenant lookups (`TENANTS_TABLE_NAME`). `/me` deliberately
        does NOT read this table: the tenant CONFIG item belongs to the tenants domain, so
        `/me` resolves the display name over the signed API instead (see
        `_create_me_api`).

        The prefix is `self._props.resource_prefix` — the value this stack was actually
        constructed with. `_create_users_api` previously re-read it from ConfigManager
        instead, which is a second, independent source that can disagree with what the
        stack was told: a stack given one prefix would then point its Lambda AND its IAM
        grants at a different deployment's config table. `app.py:1487` sets the prop from
        `config.deployment.resource_prefix`, so the two agree in every real deployment and
        reading the prop is behaviour-identical there — it just cannot diverge.
        """
        return ResourceNames.table_name(
            "config", self._props.environment, self._props.resource_prefix
        )

    def _permissions_table_name(self) -> str:
        return ResourceNames.table_name(
            "permissions", self._props.environment, self._props.resource_prefix
        )

    def _create_me_api(self) -> None:
        """The Me (preferences) API: settings, favorites, recent assets, searches.

        Least privilege by construction: read-write on the Me table and PutEvents,
        nothing else. No users table, no Cognito, no cross-service calls. The /me
        profile, account and tenant routes are the Users Lambda's
        (``_mount_identity_routes_on_me``), so the root ``/me`` resource carries no
        methods from this function.
        """
        assert self._authorizer_id is not None

        self._me_api = self._factory.api_function(
            "MeApi",
            entry="backend/src/me/api",
            handler="handler.handler",
            resource_path="me",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Me Service API (the person's preferences)",
            domain_layer=self._me_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={"ME_TABLE_NAME": self._me_table.table_name},
            provisioned_concurrent_executions=0,
            root_methods=(),
        )
        DomainTagAspect.tag(self._me_api, "me")
        self._me_table.grant_read_write_data(self._me_api.function)
        # FavoriteAdded / SettingsUpdated / ... reach the audit trail.
        self._grant_put_events("Me", self._me_api.function)

    #: The /me routes the Users Lambda serves: identity, account and membership.
    IDENTITY_ROUTES_ON_ME: dict[str, tuple[str, ...]] = {
        "": ("GET", "PATCH"),
        "account": ("GET",),
        "account/change-password": ("POST",),
        "tenants": ("GET",),
        "active-tenant": ("GET", "PUT"),
        "assistant-context": ("GET",),
    }

    def _mount_identity_routes_on_me(self) -> None:
        """Route the /me profile, account and tenant paths to the Users Lambda.

        Explicit resources under ``/me`` win over the Me function's ``/me/{proxy+}``,
        so only these paths change hands. The authorizer decides them exactly as
        before (``route_permissions`` is keyed by path, not by Lambda).
        """
        assert self._users_api is not None
        if self._me_api is not None and self._me_api.root_resource is not None:
            me_root = self._me_api.root_resource
        else:
            me_root = self._rest_api.root.add_resource("me")
        self._users_api.mount_routes(me_root, self.IDENTITY_ROUTES_ON_ME)

    def _observability(self):
        """The platform alarm topic and escalator (imported once per stack)."""
        if getattr(self, "_observability_import", None) is None:
            self._observability_import = import_observability(
                self,
                resource_prefix=self._props.resource_prefix,
                environment=self._props.environment,
            )
        return self._observability_import

    def _create_me_erasure_worker(self) -> None:
        """Delete a person's preferences when they, their membership or the tenant go.

        Subscribes to ``TenantDeletionRequested`` and ``MemberRemoved``
        (``media-lake.tenants``) and ``UserDeleted`` (``media-lake.users``) through a
        buffered queue with a dead-letter queue, and acknowledges tenant erasure with
        ``TenantDataErased`` (domain ``me``) for the erasure verification.
        """
        worker = self._factory.worker_function(
            "MeEraseUserDataWorkerFn",
            entry="backend/src/me/workers/erase_user_data",
            handler="handler.handler",
            function_name="me-erase-user-data-worker",
            description="Me erasure worker — deletes a person's preferences",
            domain_layer=self._me_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={"ME_TABLE_NAME": self._me_table.table_name},
        )
        self._me_erasure_fn = worker
        self._me_table.grant_read_write_data(worker.function)
        self._grant_put_events("MeErasure", worker.function)

        # Durable handoff (rule → managed queue → Lambda): an erasure must not be
        # lost, so both an undeliverable event and a failed record land in the
        # queue's DLQ, which replays.
        from constructs.data.buffered_subscription import (
            BufferedSubscription,
            BufferedSubscriptionProps,
        )

        BufferedSubscription(
            self,
            "MeEraseUserDataSubscription",
            BufferedSubscriptionProps(
                name="me-erase-user-data",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="me",
                event_bus=events.EventBus.from_event_bus_name(
                    self, "MeErasureAppBus", self._props.event_bus_name
                ),
                event_pattern=events.EventPattern(
                    source=["media-lake.tenants", "media-lake.users"],
                    detail_type=["TenantDeletionRequested", "MemberRemoved", "UserDeleted"],
                ),
                function=worker.function,
                observability=self._observability(),
                max_concurrency=5,
            ),
        )

    def _grant_put_events(self, label: str, fn) -> None:
        """Grant a function permission to publish to the shared app event bus.

        Without this, ``publish_event`` (fire-and-forget — it swallows the
        PutEvents AccessDenied) silently drops every domain event the function
        emits, so downstream consumers (e.g. the Permissions resolve-team
        worker) never run. The grant is invisible at runtime, so a stack test
        guards it. ``label`` keeps the imported-bus construct id unique per
        function within the stack.
        """
        app_event_bus = events.EventBus.from_event_bus_name(
            self, f"AppEventBus{label}", self._props.event_bus_name
        )
        app_event_bus.grant_put_events_to(fn)

    # -----------------------------------------------------------------
    # Tenant-deprovision worker (the erasure-contract subscriber)
    # -----------------------------------------------------------------

    def _create_deprovision_worker(self) -> None:
        """Erase the users domain's data on the tenant cascade delete.

        Subscribes to ``media-lake.tenants`` / ``TenantDeletionRequested`` and
        deletes the deleted tenant's memberships + orphaned principals' external
        identities. Mirrors the provision-worker durable-delivery
        pattern: retry + a dedicated DLQ so a failed erasure is retried and then
        DLQ'd for operator recovery — a deleted tenant's data is never silently
        left stranded.
        """
        worker = self._factory.worker_function(
            "UsersDeprovisionTenantWorkerFn",
            entry="backend/src/users/workers/deprovision_tenant",
            handler="handler.handler",
            function_name="users-deprovision-tenant-worker",
            description="Users Deprovision Worker — erases memberships on TenantDeletionRequested",
            domain_layer=self._users_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "USERS_TABLE_NAME": self._users_table.table_name,
                "COGNITO_USER_POOL_ID": self._cognito_user_pool_id,
            },
        )
        self._deprovision_fn = worker

        # Erase membership rows (read/write the users table).
        self._users_table.grant_read_write_data(worker.function)

        # Clean up orphaned external identities.
        worker.function.add_to_role_policy(
            iam.PolicyStatement(
                # Delete, plus ListUsers to find a federated user's username from
                # their sub (an SSO username is not the sub).
                actions=["cognito-idp:AdminDeleteUser", "cognito-idp:ListUsers"],
                resources=[
                    f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/"
                    f"{self._cognito_user_pool_id}"
                ],
            )
        )

        # Publish the TenantDataErased ack (8.5 verification).
        self._grant_put_events("Deprovision", worker.function)

        # EventBridge rule: TenantDeletionRequested → worker, with retry + DLQ.
        event_bus = events.EventBus.from_event_bus_name(
            self, "DeprovisionAppBus", self._props.event_bus_name
        )
        observability = self._observability()
        deprovision_dlq = ManagedDeadLetterQueue(
            self,
            "UsersDeprovisionTenantWorker",
            ManagedDeadLetterQueueProps(
                name="users-deprovision-tenant-worker",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="users",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=self._props.removal_policy,
            ),
        ).dlq
        self._deprovision_dlq = deprovision_dlq

        # The rule's DLQ catches only failures to DELIVER the event. Once Lambda
        # accepts it, function errors (a throttled Cognito delete, a DynamoDB
        # fault) are retried twice by Lambda's async queue and then dropped,
        # which left the tenant's users data unerased with no trace. Send those
        # to the same queue so they alarm and can be inspected.
        worker.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(deprovision_dlq),
            retry_attempts=2,
        )

        app_bus_rule(
            self,
            "TenantDeletionRequestedDeprovisionRule",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"],
                detail_type=["TenantDeletionRequested"],
            ),
            targets=[
                AppBusTarget.function(
                    worker.function,
                    retry_attempts=2,
                    dead_letter_queue=deprovision_dlq,
                )
            ],
        )

    @property
    def _log_retention(self) -> logs.RetentionDays:
        return self._props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

    # -----------------------------------------------------------------
    # API Gateway deployment
    # -----------------------------------------------------------------

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        deps = [x for x in [self._users_api, self._me_api] if x is not None]
        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="UsersServiceStack",
            depends_on=deps,
        )

    # -----------------------------------------------------------------
    # Outputs
    # -----------------------------------------------------------------

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "UsersTableName",
            value=self._users_table.table_name,
            description="Users DynamoDB table name",
        )
        if self._users_api:
            CfnOutput(
                self,
                "UsersApiFunctionArn",
                value=self._users_api.function.function_arn,
                description="Users API Lambda function ARN",
            )
        if self._me_api:
            CfnOutput(
                self,
                "MeApiFunctionArn",
                value=self._me_api.function.function_arn,
                description="Me API Lambda function ARN",
            )

    @property
    def users_table(self) -> dynamodb.ITable:
        return self._users_table

    @property
    def users_api(self) -> ApiLambdaConstruct | None:
        return self._users_api

    @property
    def me_api(self) -> ApiLambdaConstruct | None:
        return self._me_api
