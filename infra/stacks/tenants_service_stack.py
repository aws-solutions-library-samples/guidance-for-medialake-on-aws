"""Tenants Service stack for Media Lake.

Self-contained service stack that owns:
- Tenants API Lambda (/tenants)

The Tenants Service reads/writes to the Config table (for tenant records)
and the Users table (for member management). Both table names are resolved
via deterministic ResourceNames.table_name() convention.

Non-table SSM references (API Gateway, authorizer) still use SSM Parameter Store.

"""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm

from config import ConfigManager
from constants import ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class TenantsServiceStackProps:
    """Properties for TenantsServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class TenantsServiceStack(Stack):
    """Tenants Service stack — owns /tenants API resource.

    Fully self-contained. Looks up the shared API Gateway, authorizer,
    Config table, and Users table from SSM Parameter Store. Creates its
    own Lambda function and triggers an API Gateway deployment.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: TenantsServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Look up everything from SSM (no cross-stack refs) ---

        # Shared REST API (deploy-time resolution)
        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        # Shared authorizer ID from SSM
        self._authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(props.resource_prefix, props.environment),
        )

        # Cognito user pool id: adding a member reads their identity for the
        # users-list row (tenants/infra/identity_directory.py).
        self._cognito_user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment),
        )

        # Deterministic cross-stack table names (no SSM lookup needed)
        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _cfg = _cm.get_config(props.environment)
        _rp = _cfg.deployment.resource_prefix

        self._config_table_name = ResourceNames.table_name("config", props.environment, _rp)
        self._users_table_name = ResourceNames.table_name("users", props.environment, _rp)
        self._teams_table_name = ResourceNames.table_name("teams", props.environment, _rp)
        self._permissions_table_name = ResourceNames.table_name(
            "permissions", props.environment, _rp
        )

        # --- Create service-owned resources ---

        # Domain layer lookup
        self._tenants_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="tenants",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        self._tenants_api: ApiLambdaConstruct | None = None
        self._create_tenants_api()
        self._create_activate_tenant_worker()

        # Trigger a new API Gateway deployment so the new resource goes live
        self._create_api_deployment()

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_tenants_api(self) -> None:
        """Create the Tenants API Lambda at /tenants."""
        self._tenants_api = self._factory.api_function(
            "TenantsApi",
            entry="backend/src/tenants/api",
            handler="handler.handler",
            resource_path="tenants",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Tenants Service API",
            domain_layer=self._tenants_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "TENANTS_TABLE_NAME": self._config_table_name,
                "USERS_TABLE_NAME": self._users_table_name,
                "TEAMS_TABLE_NAME": self._teams_table_name,
                # The last-admin rule counts admin from roles, teams and direct
                # grants (shared_utilities.tenant_admins), read-only.
                "PERMISSIONS_TABLE_NAME": self._permissions_table_name,
                "COGNITO_USER_POOL_ID": self._cognito_user_pool_id,
            },
        )

        # POST /invitations/accept lives in this handler but is deliberately
        # top-level (the caller is not yet a member of any tenant). Without its
        # own resource API Gateway answered it with a SigV4 "Missing
        # Authentication Token"-style 403 before any code ran, so no invitation
        # could ever be accepted. POST only — the only verb that route defines.
        self._tenants_api.add_resource_alias("invitations", methods=["POST"])

        # Grant read/write to Config table (tenant records)
        self._tenants_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                    "dynamodb:Scan",
                    # Metadata only, no item access. Needed by the domain's
                    # ``GET /tenants/health`` probe, which uses ``describe_table`` to
                    # prove the table exists and the role reaches it without reading a
                    # row. Its absence made the domain report ``error`` on a healthy
                    # deployment — found by the post-deploy smoke check. Most stacks
                    # already grant this; these hand-written action lists had drifted.
                    "dynamodb:DescribeTable",
                ],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._config_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._config_table_name}/index/*",
                ],
            )
        )

        # Grant read/write to Users table (member management)
        self._tenants_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                    # Adding a member (and accepting an invitation) sets the user's
                    # active-tenant pointer in a transaction that first checks the
                    # membership is active (MembershipStore._transact_pointer). Without
                    # this, POST /tenants/{t}/members answered 403 after writing the
                    # membership, and the pointer was never set.
                    "dynamodb:ConditionCheckItem",
                ],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._users_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._users_table_name}/index/*",
                ],
            )
        )

        # Read-only Permissions table: which sets carry *:* and who holds them
        # (the last-admin rule).
        self._tenants_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._permissions_table_name}/index/*",
                ],
            )
        )

        # Read-only Teams table: team count for the tenant summary, and team
        # status and members for the last-admin rule.
        self._tenants_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query", "dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._teams_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._teams_table_name}/index/*",
                ],
            )
        )

        # Read-only Cognito: adding a member or accepting an invitation reads the
        # member's identity so the users-list row is complete in the same write
        # (a row without an email is hidden from the list). AdminGetUser, then
        # ListUsers by sub for a federated user. No create, update or delete.
        self._tenants_api.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cognito-idp:AdminGetUser", "cognito-idp:ListUsers"],
                resources=[
                    f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/"
                    f"{self._cognito_user_pool_id}"
                ],
            )
        )

        # Publish tenant domain events (TenantCreated / TenantUpdated /
        # TenantDeactivated / TenantReactivated / TenantDeletionRequested /
        # TenantDeleted / Member*) to the shared app event bus. Without this
        # grant, `publish_event` (fire-and-forget — it swallows the PutEvents
        # AccessDenied) silently drops every tenant event, so the Story-4.2
        # provisioning worker never runs (a new tenant is left permissionless)
        # and the cross-domain erasure contract never dispatches.
        app_event_bus = events.EventBus.from_event_bus_name(
            self, "AppEventBus", self._props.event_bus_name
        )
        app_event_bus.grant_put_events_to(self._tenants_api.function)

    def _create_activate_tenant_worker(self) -> None:
        """Activate a provisioning tenant once its three content indexes exist.

        Consumes ``ContentIndexReconciled`` from the indexes service through a durable
        handoff (rule -> managed queue -> Lambda): a lost announcement would leave the
        tenant ``provisioning`` until the next sweep re-announces it, so the queue's
        DLQ keeps a failed record instead.
        """
        from constructs.core import import_observability
        from constructs.data.buffered_subscription import (
            BufferedSubscription,
            BufferedSubscriptionProps,
        )

        worker = self._factory.worker_function(
            "ActivateTenantFn",
            entry="backend/src/tenants/workers/activate_tenant",
            function_name="activate-tenant",
            description="Activates a provisioning tenant once its content indexes are reconciled",
            domain_layer=self._tenants_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={"TENANTS_TABLE_NAME": self._config_table_name},
        )
        table_arn = f"arn:aws:dynamodb:{self.region}:{self.account}:table/{self._config_table_name}"
        # Two conditional UpdateItems on the tenant CONFIG row, nothing else.
        worker.function.add_to_role_policy(
            iam.PolicyStatement(actions=["dynamodb:UpdateItem"], resources=[table_arn])
        )
        bus = events.EventBus.from_event_bus_name(self, "ActivationBus", self._props.event_bus_name)
        bus.grant_put_events_to(worker.function)
        BufferedSubscription(
            self,
            "ActivateTenantSubscription",
            BufferedSubscriptionProps(
                name="tenants-activate",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="tenants",
                event_bus=bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.indexes"],
                    detail_type=["ContentIndexReconciled"],
                ),
                function=worker.function,
                observability=import_observability(
                    self,
                    resource_prefix=self._props.resource_prefix,
                    environment=self._props.environment,
                ),
                max_concurrency=5,
            ),
        )

    # -----------------------------------------------------------------
    # API Gateway deployment
    # -----------------------------------------------------------------

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        deps = [self._tenants_api] if self._tenants_api else []
        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="TenantsServiceStack",
            depends_on=deps,
        )

    # -----------------------------------------------------------------
    # Outputs
    # -----------------------------------------------------------------

    def _create_outputs(self) -> None:
        if self._tenants_api:
            CfnOutput(
                self,
                "TenantsApiFunctionArn",
                value=self._tenants_api.function.function_arn,
                description="Tenants API Lambda function ARN",
            )

    @property
    def tenants_api(self) -> ApiLambdaConstruct | None:
        return self._tenants_api
