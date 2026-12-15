"""Teams Service domain construct.

Creates the Teams API Lambda, IAM permissions
and Teams DynamoDB table access.

Resources:
- Teams API Lambda (CRUD for teams, members, permission set assignments)
- IAM policies for Teams table access
- Domain layer (domain-teams) for shared domain/infra code

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as lambda_destinations

from constants import EnvVars, ResourceNames
from constructs.data.app_bus import AppBusTarget, app_bus_rule

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.api_lambda import ApiLambdaConstruct
from ..core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    import_observability,
)


@dataclass
class TeamsServiceProps:
    """Properties for TeamsService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix for naming.
        event_bus_name: EventBridge bus name for domain events.
        rest_api: Imported API Gateway REST API.
        authorizer_id: API Gateway authorizer ID from SSM.
        teams_table: Teams DynamoDB table.
        teams_table_name: Teams table name string.
        teams_domain_layer: Per-domain Lambda layer (domain-teams).
        removal_policy: CDK removal policy for resources.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object
    authorizer_id: str
    teams_table: dynamodb.ITable
    teams_table_name: str
    teams_domain_layer: lambda_.ILayerVersion
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    # Enables the ``agents-interceptor`` service principal on
    # ``POST /teams/keep-existing`` (branch B). The teams guard matches
    # the service id the custom authorizer emits, not this name; a non-empty
    # value only switches the mapping on, and empty keeps it off (fail-closed).
    agents_interceptor_role_name: str = ""


class TeamsService(Construct):
    """Teams Service — API Lambda with DynamoDB access."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: TeamsServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        # Lambda factory
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )

        # API Lambda
        self._api_fn = self._create_api_lambda(factory)

        # Grants
        self._grant_permissions()

        # Tenant-deprovision worker — erases the tenant's
        # teams/memberships/admin-grants on the tenant cascade.
        self._create_deprovision_worker(factory)

    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        """Create the Teams API Lambda."""
        return factory.api_function(
            "TeamsApiFn",
            entry="backend/src/teams/api",
            handler="handler.handler",
            resource_path="teams",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Teams Service API — CRUD for teams and members",
            domain_layer=self._props.teams_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                EnvVars.TEAMS_TABLE_NAME: self._props.teams_table_name,
                # Non-empty enables the agents-interceptor service principal on
                # keep-existing (branch B); empty means it is never
                # matched (fail-closed). The guard matches the authorizer's
                # service id, not this value.
                "AGENTS_INTERCEPTOR_ROLE_NAME": self._props.agents_interceptor_role_name,
                # Read-only, through the membership store: only members of a
                # tenant can be added to its teams.
                "USERS_TABLE_NAME": self._users_table_name(),
                # Read-only: the last-admin rule (shared_utilities.tenant_admins).
                "PERMISSIONS_TABLE_NAME": self._permissions_table_name(),
                # Users lives on THIS same REST API. Derived from the api id
                # rather than taken as a prop so the stack needs no cross-stack
                # dependency to reach it.
                EnvVars.PLATFORM_API_BASE_URL: (
                    f"https://{self._props.rest_api.rest_api_id}.execute-api."
                    f"{cdk.Stack.of(self).region}.amazonaws.com/v1"
                ),
            },
        )

    def _users_table_name(self) -> str:
        return ResourceNames.table_name(
            "users", self._props.environment, self._props.resource_prefix
        )

    def _permissions_table_name(self) -> str:
        return ResourceNames.table_name(
            "permissions", self._props.environment, self._props.resource_prefix
        )

    def _grant_permissions(self) -> None:
        """Grant IAM permissions for DynamoDB and the cross-service API."""
        # Users table: membership rows, read-only (a GetItem per member add,
        # and the tenant's member list for the last-admin rule).
        stack = cdk.Stack.of(self)
        users_arn = (
            f"arn:aws:dynamodb:{stack.region}:{stack.account}:table/{self._users_table_name()}"
        )
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem"],
                resources=[users_arn],
            )
        )
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{users_arn}/index/*"],
            )
        )
        # Permissions table, read-only: which sets carry *:* and who holds them.
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[
                    f"arn:aws:dynamodb:{stack.region}:{stack.account}:table/"
                    f"{self._permissions_table_name()}/index/*"
                ],
            )
        )
        # Teams table read-write
        self._props.teams_table.grant_read_write_data(self._api_fn.function)

        # GSI access on teams table
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{self._props.teams_table.table_arn}/index/*"],
            )
        )

        # Cross-service API Gateway invoke
        self._api_fn.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:*/v1/GET/users"
                ],
            )
        )

        # Publish team domain events (TeamCreated / TeamMemberAdded / ... etc.)
        # to the shared app event bus. Without this grant, `publish_event`
        # (fire-and-forget — it swallows the PutEvents AccessDenied) silently
        # drops every team event, so the Permissions resolve-team-permissions
        # worker never re-resolves on a membership/role change (stale grants).
        app_event_bus = events.EventBus.from_event_bus_name(
            self, "AppEventBus", self._props.event_bus_name
        )
        app_event_bus.grant_put_events_to(self._api_fn.function)

    # ------------------------------------------------------------------
    # Tenant-deprovision worker (erasure-contract subscriber)
    # ------------------------------------------------------------------

    def _create_deprovision_worker(self, factory: LambdaFactory) -> None:
        """Erase the teams domain's data on the tenant cascade delete.

        Subscribes to ``media-lake.tenants`` / ``TenantDeletionRequested`` and
        permanently deletes the deleted tenant's teams + memberships + per-team
        admin grants. Mirrors the users deprovision worker's
        durable-delivery pattern: retry + a dedicated DLQ.
        """
        worker = factory.worker_function(
            "TeamsDeprovisionTenantWorkerFn",
            entry="backend/src/teams/workers/deprovision_tenant",
            handler="handler.handler",
            function_name="teams-deprovision-tenant-worker",
            description="Teams Deprovision Worker — erases teams on TenantDeletionRequested",
            domain_layer=self._props.teams_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={EnvVars.TEAMS_TABLE_NAME: self._props.teams_table_name},
        )
        self._deprovision_fn = worker

        self._props.teams_table.grant_read_write_data(worker.function)

        deprovision_bus = events.EventBus.from_event_bus_name(
            self, "DeprovisionAppBus", self._props.event_bus_name
        )
        deprovision_bus.grant_put_events_to(worker.function)  # TenantDataErased ack

        observability = import_observability(
            self,
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )
        dlq = ManagedDeadLetterQueue(
            self,
            "TeamsDeprovisionTenantWorker",
            ManagedDeadLetterQueueProps(
                name="teams-deprovision-tenant-worker",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="teams",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=self._props.removal_policy,
            ),
        ).dlq
        self._deprovision_dlq = dlq
        # The target's DLQ above catches only a failure to DELIVER the event. Once Lambda has
        # accepted it, a function error is retried twice by Lambda's async queue and then
        # dropped, which left a deleted tenant half-erased with no trace and no alarm. The
        # on-failure destination sends the exhausted event to the same alarmed queue.
        worker.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(dlq),
            retry_attempts=2,
        )

        app_bus_rule(
            self,
            "TenantDeletionRequestedTeamsRule",
            event_bus=deprovision_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"],
                detail_type=["TenantDeletionRequested"],
            ),
            targets=[
                AppBusTarget.function(
                    worker.function,
                    retry_attempts=2,
                    dead_letter_queue=dlq,
                )
            ],
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api(self) -> ApiLambdaConstruct:
        """The Teams API Lambda construct."""
        return self._api_fn
