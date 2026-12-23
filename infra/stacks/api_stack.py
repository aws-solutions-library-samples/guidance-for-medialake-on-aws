"""API Gateway stack for Media Lake.

Creates the base API Gateway infrastructure with:
- REST API with WAF protection
- CORS configuration
- Cognito or custom authentication
- X-Origin-Verify secret for CloudFront integration
- SSM parameters for cross-stack references (including authorizer)

Service stacks attach their Lambda resources to this shared API Gateway
by importing it via SSM parameters (no direct stack dependency needed).

"""

import json
from dataclasses import dataclass
from typing import Any

from aws_cdk import CfnOutput, Duration, Fn, RemovalPolicy, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from constants import (
    ApiGateway,
    CollectionsService,
    DynamoDB,
    LambdaLayers,
    PermissionsService,
    PipelinesService,
    ResourceNames,
    ServiceIdentity,
    SSMPaths,
)
from constructs._cdk import Construct
from constructs.core import (
    ServiceAlarms,
    ServiceAlarmsProps,
    import_alarm_topic,
)
from constructs.core.private_access import alias_private_api_host, private_deployment
from constructs.data.eventsv2 import event_bus_env
from constructs.edge.api_deployment import ApiDeploymentProvider, ApiDeploymentTrigger
from constructs.edge.rest_api import BaseApiGateway, BaseApiGatewayProps

#: The metric the authorizer and the WebSocket subscribe check emit (EMF) each time a decision
#: is made from the Collections table because the projection has no row yet.
FALLBACK_METRIC_NAMESPACE = "MediaLake/Authorizer"
FALLBACK_METRIC_NAME = "CollectionAccessProjectionFallback"
#: Alarm: more than 5 uses in a minute, in 2 of the last 3 minutes. One create followed by a
#: burst of adds inside the usual second of lag stays under it or lasts one minute; two
#: minutes in three means the projection is behind or broken.
FALLBACK_ALARM_THRESHOLD = 5
FALLBACK_ALARM_EVALUATION_PERIODS = 3
FALLBACK_ALARM_DATAPOINTS = 2


@dataclass
class ApiStackProps:
    """Properties for ApiStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for resources (default: DESTROY)
        allowed_origins: List of allowed CORS origins
        enable_waf: Whether to enable WAF protection (default: True)
        deploy_api: Whether to deploy the API immediately (default: True)
        use_custom_authorizer: Use custom authorizer instead of Cognito (default: False)
        enable_avp: Enable Amazon Verified Permissions on the custom authorizer.
            When True, the policy store ID is resolved from SSM (published by
            AuthorizationStack) rather than passed as a direct cross-stack ref.
        authorizer_result_ttl_seconds: Must be ``0`` for the custom REQUEST
            authorizer. Authentication resolves API-key revocation/rotation, IP
            allowlists and resource scopes per request, and a cached Allow would
            bypass all of them (plus rate limiting where it is enabled). A
            non-zero value is rejected during synthesis.
        event_bus_name: Name of the shared EventBridge bus. When set, the custom
            authorizer receives it as ``EVENT_BUS_NAME`` and is granted
            ``events:PutEvents`` on that bus so it can emit authorization-decision
            audit events. When None, audit emission is
            suppressed (the authorizer degrades to log-only).
        rate_limiting_enabled: Whether the authorizer meters requests against the
            shared counter table. **Off by default** (``api.rate_limiting_
            enabled``): metering is a capacity backstop, not part of the security
            boundary, so it is opted into per environment. While off the
            authorizer receives no counter table name and is granted NO write
            access to it, so the switch is enforced by IAM as well as by code;
            every other auth check is unaffected. The table is created either
            way, so toggling the switch never creates or destroys a resource.
        authorizer_provisioned_concurrency: Pre-warmed containers on the custom
            authorizer's ``live`` alias. Set from the ``authorizer`` category of
            ``infrastructure.lambda.provisioned_concurrency`` (30 in
            ``base-config.json``); ``ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY``
            applies when no configuration is loaded.
            0, for an account whose concurrency pool cannot absorb it, drops the alias
            and the published version; the authorizer then cold-starts like any
            other on-demand function.
        authorizer_reserved_concurrency: Reserved concurrency for the custom
            authorizer, from the ``authorizer`` category of
            ``infrastructure.lambda.reserved_concurrency``. None (the default) means
            no reservation.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    allowed_origins: list[str] | None = None
    enable_waf: bool = True
    deploy_api: bool = True
    use_custom_authorizer: bool = False
    enable_avp: bool = False
    authorizer_result_ttl_seconds: int = ApiGateway.AUTHORIZER_RESULT_TTL_SECONDS
    event_bus_name: str | None = None
    rate_limiting_enabled: bool = False
    #: Services that must send a caller proof.
    caller_proof_required: tuple[str, ...] = ("*",)
    authorizer_provisioned_concurrency: int = ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY
    authorizer_reserved_concurrency: int | None = None


class ApiStack(Stack):
    """CDK Stack for Media Lake API Gateway infrastructure.

    This is a thin gateway-only stack. It creates the shared REST API,
    WAF, authorizer, and publishes SSM parameters so that service stacks
    can attach their own resources without a direct dependency.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ApiStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # Initialize authorizer state
        self._auth_table: dynamodb.Table | None = None
        self._authz_projection_table: dynamodb.Table | None = None
        self._api_keys_table: dynamodb.Table | None = None
        self._custom_authorizer_lambda: lambda_.Function | None = None
        self._custom_authorizer: apigateway.CfnAuthorizer | None = None

        # Set default allowed origins based on environment
        allowed_origins = props.allowed_origins
        if allowed_origins is None:
            if props.environment == "prod":
                cloudfront_domain = ssm.StringParameter.value_from_lookup(
                    self, SSMPaths.cloudfront_domain(props.resource_prefix, props.environment)
                )
                allowed_origins = [f"https://{cloudfront_domain}"]
            else:
                allowed_origins = ["http://localhost:5173", "http://localhost:3000"]

        # Look up Cognito User Pool from SSM (deploy-time resolution)
        user_pool_id_param = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment)
        )

        # network.private_deployment: a PRIVATE API behind the execute-api endpoint CoreStack
        # made. The endpoint id is read from SSM at deploy time, like every other
        # cross-stack value here.
        private_api = private_deployment(
            resource_prefix=props.resource_prefix, environment=props.environment
        )
        private_endpoint_id = (
            ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.private_api_vpc_endpoint_id(props.resource_prefix, props.environment),
            )
            if private_api
            else None
        )

        # Create base API Gateway (REGIONAL to avoid EDGE CloudFront double-hop
        # which strips the Authorization header)
        self._api_gateway = BaseApiGateway(
            self,
            "BaseApiGateway",
            BaseApiGatewayProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                app_name=props.resource_prefix,
                user_pool_id=user_pool_id_param,
                deploy_api=props.deploy_api,
                # A private API has no public door for a web ACL to guard: the
                # resource policy admits one VPC endpoint. Whether WAF can attach to
                # a private stage was not verified, so it is left off rather than
                # risk a failed deploy; the private UI's load balancer has its own.
                enable_waf=props.enable_waf and not private_api,
                allowed_origins=allowed_origins,
                endpoint_type=ApiGateway.PRIVATE if private_api else ApiGateway.REGIONAL,
                vpc_endpoint_id=private_endpoint_id,
            ),
        )
        if private_api:
            # The endpoint has private DNS off, so the API's own name is aliased to
            # it in a private hosted zone. Callers in the VPC keep the usual URL.
            alias_private_api_host(
                self,
                rest_api_id=self._api_gateway.rest_api.rest_api_id,
                resource_prefix=props.resource_prefix,
                environment=props.environment,
            )

        # Create custom authorizer AFTER API Gateway (needs rest_api_id)
        if props.use_custom_authorizer:
            self._create_authorizer_resources()

        # The one createDeployment provider every service stack's trigger uses (via
        # SSM). Created before the stage redeploy so that trigger finds it locally.
        ApiDeploymentProvider(
            self,
            ApiDeploymentProvider.CONSTRUCT_ID,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        self._redeploy_stage_after_update()

        # Publish authorizer SSM parameters for service stacks
        self._publish_authorizer_params()

        # Platform-wide service alarms
        self._create_service_alarms()

        # Create outputs
        self._create_outputs()

    def _redeploy_stage_after_update(self) -> None:
        """Point the stage back at a deployment of EVERY route after this stack updates it.

        The CloudFormation Stage here references this stack's own ``AWS::ApiGateway::
        Deployment``, which was taken before any service stack added its routes; the
        service stacks each publish a fresh deployment with ``ApiDeploymentTrigger``.
        So any update to the Stage resource (method settings, logging, throttling)
        re-applies that original, routeless deployment, and every request then fails
        with "Invalid key=value pair ... in Authorization header" until some service
        stack happens to deploy. Observed on a test deployment when the integrations data-trace
        settings shipped: the API served nothing until the stage was redeployed.

        A trigger that runs on every deploy of this stack, after the Stage, republishes
        the API as it stands. It needs the RestApi id directly: the SSM parameter the
        other stacks read is created by this one.
        """
        props = self._props
        if not props.deploy_api:
            return  # no stage in this stack to reset
        rest_api = self._api_gateway.rest_api
        stage = rest_api.deployment_stage
        ApiDeploymentTrigger(
            self,
            "StageRedeploy",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="ApiStack",
            rest_api_id=rest_api.rest_api_id,
            depends_on=[stage],
        )

    def _create_service_alarms(self) -> None:
        """Per-domain health alarms, plus the edge 5XX/latency alarms.

        They live here rather than in the 22 domain service stacks because the
        alarms watch metric math over a function-name prefix and need no reference
        to the functions themselves. One place means the set cannot drift, and
        ApiStack is downstream of every domain stack in the hierarchy, so it is
        already the natural home for platform-wide edge concerns.

        Until this existed there were no Lambda or API Gateway alarms in the repo at
        all, which meant the alarm topic had almost nothing publishing to it and
        every failure had to be noticed by a human looking at the right screen.
        """
        props = self._props
        # Only the alarm topic, deliberately not ``import_observability``. This stack
        # owns no managed queue, so it has no use for the escalator ARN — but
        # ``import_observability`` resolves both, and a deploy-time SSM read compiles
        # to an ``AWS::SSM::Parameter::Value<String>`` template parameter that
        # CloudFormation resolves before the first resource event. On a clean account
        # the unused escalator read alone was enough to abort this stack with "Unable
        # to fetch parameters [...] from parameter store", because the escalator lives
        # in DataPlaneStack and ApiStack does not depend on it.
        alarm_topic = import_alarm_topic(
            self,
            "PlatformObservabilityWiring",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Stripped of the "domain-" prefix: these are domain names, and
        # LambdaLayers.DOMAIN_LAYER_NAMES is the single source of truth for what the
        # set of domains is.
        domains = [name.removeprefix("domain-") for name in LambdaLayers.DOMAIN_LAYER_NAMES]
        rest_api_name = f"{props.resource_prefix}-{props.environment}-api"

        ServiceAlarms(
            self,
            "ServiceAlarms",
            props=ServiceAlarmsProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domains=domains,
                alarm_topic=alarm_topic,
                rest_api_name=rest_api_name,
            ),
        )

        # A collection's projection row arrives about a second after its create; the
        # authorizer and the subscribe check read the Collections table until it does.
        # A few of those a minute is normal. Many, minute after minute, means the
        # projection is behind or broken.
        cloudwatch.Alarm(
            self,
            "CollectionAccessProjectionFallbackAlarm",
            alarm_name=(
                f"{props.resource_prefix}-{props.environment}-collection-access-projection-fallback"
            ),
            alarm_description=(
                "Access decisions are being made from the Collections table because "
                "Auth's projection has no row for the collection (more than "
                f"{FALLBACK_ALARM_THRESHOLD} a minute, in {FALLBACK_ALARM_DATAPOINTS} of "
                f"{FALLBACK_ALARM_EVALUATION_PERIODS} minutes). The projection is behind "
                "or failing: check the auth-collection-access consumer, its queue and "
                "dead-letter queue, and the ProjectionLagMs metric."
            ),
            metric=cloudwatch.Metric(
                namespace=FALLBACK_METRIC_NAMESPACE,
                metric_name=FALLBACK_METRIC_NAME,
                statistic="Sum",
                period=Duration.minutes(1),
            ),
            threshold=FALLBACK_ALARM_THRESHOLD,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=FALLBACK_ALARM_EVALUATION_PERIODS,
            datapoints_to_alarm=FALLBACK_ALARM_DATAPOINTS,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

    def _publish_authorizer_params(self) -> None:
        """Publish authorizer configuration to SSM for service stacks."""
        if self._custom_authorizer:
            # Custom authorizer (CfnAuthorizer) — publish its ref and type
            ssm.StringParameter(
                self,
                "AuthorizerIdParam",
                parameter_name=SSMPaths.api_gateway_authorizer_id(
                    self._props.resource_prefix, self._props.environment
                ),
                string_value=self._custom_authorizer.ref,
                description="API Gateway custom authorizer ID",
            )
            ssm.StringParameter(
                self,
                "AuthorizerTypeParam",
                parameter_name=SSMPaths.api_gateway_authorizer_type(
                    self._props.resource_prefix, self._props.environment
                ),
                string_value="CUSTOM",
                description="API Gateway authorizer type (COGNITO or CUSTOM)",
            )
            # Publish Lambda ARN so service stacks can create their own authorizer
            ssm.StringParameter(
                self,
                "AuthorizerLambdaArnParam",
                parameter_name=SSMPaths.api_gateway_authorizer_lambda_arn(
                    self._props.resource_prefix, self._props.environment
                ),
                string_value=self._custom_authorizer_lambda.function_arn
                if self._custom_authorizer_lambda
                else "",
                description="Custom authorizer Lambda function ARN",
            )
        else:
            # Cognito authorizer — use CfnAuthorizer (L1) to avoid RestApi attachment validation
            user_pool_id_param = ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.cognito_user_pool_id(self._props.resource_prefix, self._props.environment),
            )
            from aws_cdk import aws_cognito as cognito

            user_pool = cognito.UserPool.from_user_pool_id(
                self, "CognitoUserPoolRef", user_pool_id_param
            )
            cfn_cognito_auth = apigateway.CfnAuthorizer(
                self,
                "CognitoCfnAuthorizer",
                rest_api_id=self._api_gateway.rest_api.rest_api_id,
                type="COGNITO_USER_POOLS",
                identity_source="method.request.header.Authorization",
                name=f"{self._props.resource_prefix.rstrip('-')}-{self._props.environment}-cognito-authorizer",
                provider_arns=[user_pool.user_pool_arn],
            )
            ssm.StringParameter(
                self,
                "AuthorizerIdParam",
                parameter_name=SSMPaths.api_gateway_authorizer_id(
                    self._props.resource_prefix, self._props.environment
                ),
                string_value=cfn_cognito_auth.ref,
                description="API Gateway Cognito authorizer ID",
            )
            ssm.StringParameter(
                self,
                "AuthorizerTypeParam",
                parameter_name=SSMPaths.api_gateway_authorizer_type(
                    self._props.resource_prefix, self._props.environment
                ),
                string_value="COGNITO",
                description="API Gateway authorizer type (COGNITO or CUSTOM)",
            )

    #: Service identities removed from the registry whose rows must be deleted.
    #: ``me-service``: the Me service makes no cross-service calls any more; the
    #: /me tenant routes moved to the Users Lambda (``users-service``).
    RETIRED_SERVICES: tuple[str, ...] = ("me-service",)

    def _pipeline_role_prefix(self) -> str:
        """``{prefix}-{env}-pipe-role-``: the head of every pipeline role's name.

        The deploy worker names them with ``build_pipeline_resource_name(...,
        "pipe-role", ...)`` and tags each ``IntegrationTenantId``.
        """
        return f"{self._props.resource_prefix}-{self._props.environment}-pipe-role-"

    def _agents_api_role_param(self) -> str:
        """The SSM parameter holding the agents API's role (its FGAC category role)."""
        return SSMPaths.opensearch_category_role_arn(
            self._props.resource_prefix, self._props.environment, "agents"
        )

    def _seed_service_registry(self) -> None:
        """Seed ``SERVICE#{id}`` / SK=IDENTITY items for internal service callers.

        The IAM auth strategy grants a service ONLY the
        ``allowedActions`` on its registry item. Each entry is least-privilege —
        scoped to exactly the cross-service read that service performs.

        The put is unconditional so this dict is the actual source of truth. It
        was previously guarded by ``attribute_not_exists(PK)``, which made the
        seed create-only: a capability added here reached new environments only,
        and every already-deployed environment kept its original grants forever
        — code and reality diverging permanently with nothing to show it. There
        is no other writer (a runtime service-identity management API is
        deferred), so converging on each deploy clobbers nothing.
        """
        if self._auth_table is None:
            raise RuntimeError(
                "_seed_service_registry requires the auth table; "
                "call _create_authorizer_resources first"
            )
        registry = {
            # UsersService → GET /teams (the create-user "available teams" picker,
            # and the /me profile's team names via ?memberId=) and the tenant display
            # routes (the /me tenant switcher chip and rows, which the Users Lambda
            # serves). ``tenants.display:read`` is ONE dotted sub-capability, not
            # ``platform.tenants:read``, which would also unlock GET /tenants
            # (every tenant in the installation) and GET /tenants/{id} (status,
            # limits, feature flags). Membership is checked first, against the
            # user's own MEMBERSHIP#TENANT# rows.
            "users-service": ["teams:list", "teams:read", "tenants.display:read"],
            # UploadsService → POST /assets (the asset-context registration-core
            # handoff: on complete, the uploads Lambda registers the landed object
            # with source=upload via a SigV4 execute-api call; the IAM strategy
            # resolves this identity from X-Source-Service). Deliberately the ONE
            # capability — the uploads service has no business reading or listing
            # assets over IAM. Plus the connector reads connector-targeted uploads
            # need (GET /connectors/{id}, GET /connectors for the target picker),
            # which used to read the connectors domain's table directly.
            "uploads-service": ["assets:create", "connectors:read", "connectors:list"],
            # TeamsService → GET /users (the add-member "available users" picker)
            "teams-service": ["users:list", "users:read"],
            # CollectionsService → GET /users, GET /teams (the share dialog's
            # people/team picker, via GET /collections/shareable-principals).
            #
            # Same principle as nodes-api below: this is what keeps principal
            # SELECTION unprivileged. Sharing is gated on
            # ``collections.grants:add``, which says nothing about the authority to
            # enumerate a tenant, so requiring the caller to hold ``users:list``
            # would leave a legitimate owner able to share and unable to see anyone
            # to share with. The service makes the read on their behalf and returns
            # only id + display name + email.
            #
            # List capabilities ONLY — no ``users:read``/``teams:read``. The picker
            # never fetches an individual principal, and the detail routes return
            # far more than a name.
            #
            # Plus ``search.saved-matches:write``: a collection rule is a Search saved
            # match, registered and removed with PUT and DELETE
            # /search/saved-matches/{ownerRef}. The one write the Collections stack makes on
            # Search, and no human role holds it.
            #
            # Plus ``teams:read``: the one route it buys is GET /teams/{id}/admin-check,
            # which Collections calls to learn the caller's role in the teams they belong to
            # (a team admin may delete and transfer a team's collections). The Teams service
            # guard scopes this identity to that route alone, so the capability opens no other
            # Teams route to it in practice.
            #
            # Plus ``schemas:read``: a collection's metadata is validated against the Schema block
            # its type binds, read with GET /schemas/blocks/by-namespace/{ns} and
            # .../{blockId}/versions/{major}/artifact. And ``assets:read``: a cover's asset is
            # checked, and a type's item rules (allowed media types) read each added asset's type,
            # with POST /assets/resolve, which also confirms that an added asset exists. All reads; the service makes them on its own identity
            # because the rule is the type's, not something the caller may skip by lacking them.
            "collections-service": [
                "users:list",
                "teams:list",
                "teams:read",
                "search.saved-matches:write",
                "schemas:read",
                "assets:read",
                # An item's entity is checked before it is added (POST /entities/batch-get,
                # up to 100 ids a call). A read, made on the service's own identity so the check
                # holds whatever the caller may read.
                "entities:read",
                # The tenant's collection settings (GET /tenants/{id}/settings): the tenant-wide
                # grants switch and the collection quota. Narrower than ``platform.tenants:read``.
                "tenants.settings:read",
                # A type's pipeline action runs as the caller: POST /pipelines/{id}/executions
                # with X-On-Behalf-Of-User, so the effective set is this ceiling ∩ the caller's.
                "pipelines:execute",
            ],
            # AssetsService → GET /users, GET /teams (the comment composer's
            # @mention picker, via GET /assets/comments/mentionable, plus the
            # server-side resolution of comment author display names).
            #
            # Identical reasoning to collections-service above, and the same
            # deliberate narrowness. Commenting is gated on
            # ``assets.comments:write``, which says nothing about the authority to
            # enumerate a tenant, so requiring the commenter to hold ``users:list``
            # would leave an ordinary participant able to comment and unable to see
            # anyone to mention — and would leave comment authors rendered as raw
            # UUIDs for every non-admin role (both observed live on a test deployment).
            #
            # List capabilities ONLY — no ``users:read``/``teams:read``. The picker
            # and the author-name lookup need id + display name + email, which the
            # list projection already returns; the detail routes return far more.
            "assets-service": ["users:list", "teams:list"],
            # The assets storage-root reconciler (deploy time and daily): lists tenants
            # (GET /tenants) and each tenant's storage-root snapshots
            # (GET /connectors/storage-roots), and writes only its own projection.
            "assets-roots-reconciler": ["platform.tenants:read", "connectors:list"],
            # NotificationsService (comment-mention bridge) → GET /teams/*/members.
            #
            # A TEAM @mention on a comment must be expanded to the team's members
            # before a bell can be minted for each of them, and that expansion
            # happens at delivery time in the bridge (not at write time), so the
            # bridge is the caller that needs the read.
            #
            # Members-list capability ONLY: the bridge needs the member ids and
            # nothing else — not team metadata, not user detail. NotificationsStack
            # also gives the bridge ``PLATFORM_API_BASE_URL`` so it can make the call.
            #
            # Also ``permissions:list``, for GET /permissions/tenant-admins: the
            # integration-authorization bridge addresses a notice to the tenant's
            # administrators and must not read the Users, Permissions or Teams tables
            # to find them. That route answers with user ids only.
            "notifications-service": ["teams.members:list", "permissions:list"],
            # PipelinesService → GET /nodes/* (catalog-driven deploy: the
            # pipelines-api + deploy worker resolve node truth from the live Nodes
            # catalog over SigV4). Scoped to the read capability the nodes routes
            # require: since the capability migration, ``route_permissions``
            # gates GET /nodes/* on ``nodes:read`` (it previously rode ``pipelines:*``).
            # Without ``nodes:read`` here the catalog reads 403 and the route surfaces
            # a 503 ``nodes-catalog``, which stalls deploy-time pipeline hydration until
            # the InstantiateCR times out.
            #
            # ``integrations.sfntargets:ensure`` lets the deploy worker materialise the
            # registration for an external state machine an author selected — the
            # implicit-registry path: the machine must already exist in THIS
            # account, the id is a slug and never an ARN, an existing registration is
            # never overwritten, and an admin revokes afterwards with DELETE. A
            # deliberately single-route capability: ``integrations:create`` would also
            # unlock POST /integrations (arbitrary credential bindings), which this
            # worker has no business doing.
            # ``integrations.credentials:resolve`` lets the deploy worker resolve a
            # node's ``integration_reference`` to its Secrets Manager ARN at deploy
            # time (POST /integrations/{id}/resolve). Also a deliberately single-route
            # capability — NOT ``integrations:read``, which would let the worker read
            # or list every tenant integration. It returns the ARN + status only,
            # never the secret value; the resolved ARN is injected into the node
            # Lambda env and the execution role is scoped to exactly that ARN.
            # ``nodes:read`` backs the design-time catalog lookups that POST/PATCH
            # /pipelines and POST /pipelines/validate make (catalog_client →
            # GET /nodes/{id}[/versions/{v}]). The nodes routes moved from the
            # ``pipelines:*`` family to ``nodes:*`` with the presets work
            # (decision 8B); this ceiling was left on the old family, so every
            # pipeline save failed closed 503 ``nodes-catalog`` and deploy-time
            # hydration timed out (found live on a fresh deploy).
            "pipelines-api": [
                # Who may run a pipeline as a team (design: pipeline-run-as): one
                # question, GET /teams/{id}/admin-check. The Teams Lambda scopes this
                # identity to that route, so teams:read opens nothing else.
                "teams:read",
                "pipelines:read",
                "nodes:read",
                "integrations.sfntargets:ensure",
                "integrations.credentials:resolve",
                # Pipeline save/validate checks every node's prompt binding through
                # the public POST /prompts/{ref}/bindings/validate (prompts:read), which
                # also writes the binding row; a delete calls .../bindings/remove.
                "prompts:read",
                # The compound-trigger reconciler backfills a lost condition by
                # reading GET /assets/{id}[?include=representations] and
                # GET /assets/{id}/metadata under this service identity (A1-6).
                "assets:read",
                # Deploy + POST /pipelines/validate read
                # GET /schemas/blocks/by-namespace/{ns}/config to warn when a trigger
                # waits on a namespace the tenant governs (A2-6, finding N3).
                "schemas:read",
            ],
            # NodesService → GET /connectors, /teams, /users (the node-config
            # option pickers make signed cross-service GETs — e.g. the
            # agent-trigger allowedTeams/allowedUsers dropdowns).
            #
            # ``integrations:list`` backs the external-sfn-step "State Machine"
            # picker via /nodes/field-options?source=sfn_targets, which reads BOTH
            # GET /integrations/sfn-targets/candidates (every state machine in this
            # account, offered by name) and GET /integrations/sfn-targets (targets
            # already registered). It is what keeps target SELECTION unprivileged:
            # the author holds only ``pipelines:read`` and this service makes the
            # reads on their behalf. Neither read hands out a role ARN, and the list
            # route redacts ARNs for every non-admin reader — unlike GET
            # /integrations/sfn-targets/{id}, which returns the full record to the
            # ``pipeline-node`` service so it can invoke.
            #
            # Note this service cannot REGISTER anything: materialising a selection
            # is the deploy worker's ``integrations.sfntargets:ensure``, so a picker
            # read can never itself provision an IAM permission.
            "nodes-api": [
                "connectors:read",
                "connectors:list",
                "integrations:list",
                # GET /reviews/queues for the review nodes' Queue picker: every queue's
                # id and name, nothing else (the Reviews route trims a service caller).
                "reviews:read",
                "teams:read",
                "teams:list",
                "users:read",
                "users:list",
            ],
            # IntegrationService → GET /models/providers (DELETE /integrations/{id}
            # refuses to delete an integration a model provider still names as its
            # credentialRef). Listing providers is ``models:read``.
            "integrations-service": ["models:read"],
            # The tenant trigger Lambda (pipelines/workers/trigger) evaluates a
            # trigger's conditions against the asset that fired it: GET
            # /assets/{id} and /assets/{id}/metadata, nothing else. Its role binds
            # to this id in its own tenant only (custom authorizer caller binding).
            "pipeline-trigger": ["assets:read"],
            # Connector Lambda + sync processor + checksum compute → the pinned
            # registration contract: POST /assets (decision rule), GET
            # /assets/by-location, PATCH /assets/{id}/locations/{locId}. A live-source
            # connector also resolves its configured integration to a secret ARN
            # through the shared capability-gated Integration Service route.
            # (Supersedes the short-lived "connector-ingest" identity — every
            # connector-side caller sends X-Source-Service: connector-worker.)
            "connector-worker": [
                "assets:create",
                "assets:read",
                "assets:update",
                "integrations.credentials:resolve",
                # A live-source Worker (its observe step) reports how far its
                # source has grown: PUT /assets/{id}/media-timeline. The route also
                # refuses any Worker that is not the asset's own connector
                # (``callerConnectorId`` from the role's ``ConnectorId`` tag).
                "assets.media-timeline:write",
                # A provider-neutral connector's renditions snapshot of a source it
                # watches: PUT /assets/{id}/source-renditions. Refused for any Worker
                # that is not the asset's own connector. (TAMS 1.0.0's worker does
                # not call it; its live-source nodes do, below.)
                "assets.source-renditions:write",
                # A connector that copied a file from another system reports what the
                # source knows about it (name, path, owner, dates, removed or
                # restored): PUT /assets/{id}/source-facts. Refused for any Worker
                # that is not the connector recorded as the asset's source.
                "assets.source-facts:write",
                # A connector whose own worker runs its sync (worker engine) reports
                # the sync's progress, failures and end:
                # POST /connectors/{id}/sync/{syncId}/report. Refused for any Worker
                # that is not the connector's own.
                "connectors.sync:write",
            ],
            # The TAMS pipeline nodes acting for a connector (live-source-renditions): a pipeline role whose body holds a node declaring
            # ``service_identity: live-source-node`` is bound to this id in its own
            # tenant. ``assets.live-sources:write`` opens the media timelines, the
            # renditions snapshot and a derived asset's own store Source attach, each
            # checked against the asset's connector by the route; the scope report
            # (PUT /connectors/{id}/sources/{ref}/scope) checks the source belongs to
            # the named connector. Store credentials come through the audited
            # integration resolve, as for the media Lambda.
            "live-source-node": [
                "assets:read",
                "assets:create",
                "assets.live-sources:write",
                "connectors:read",
                # GET /connectors/{id}/sources (connectors:list at the edge): the watched
                # source's derivation settings, writeSince and playing flows, which the
                # timeline and availability nodes read (step 1).
                "connectors:list",
                "connectors.source-scope:write",
                "integrations.credentials:resolve",
            ],
            # Media Lambda → native TAMS playback reads the store itself with the
            # asset's connector's integration (live-source-tams-playback):
            # GET /connectors/{id} names the integration, POST
            # /integrations/{id}/resolve (audited there) names the secret. A PLATFORM
            # service (bound by the MediaApiFn role's own ``medialake:service-ids``
            # tag, not the whole AssetServiceStack) that names the viewer's tenant with
            # X-Tenant-ID; the viewer is checked first with the viewer's own token
            # (GET /assets/{id}).
            "media-service": ["connectors:read", "integrations.credentials:resolve"],
            # Connectors API → read-only by-location lookups (Explorer registration
            # status + Debug Console trace asset link), and the narrow integration
            # resolve (POST /integrations/{id}/resolve) that checks an integration a
            # connector's settings name fits what its declaration asks for (provider,
            # auth method, type) before the connector is created or changed. Metadata
            # only — never the secret, never a list of integrations. Plus the
            # connection test (POST /integrations/{id}/test) a declared integration
            # check runs: it answers pass or fail, a reason and non-secret facts,
            # never a secret or an ARN, so the connectors API still reads no secret.
            # And the tenant's satellites (GET /config/settings/regions) for connector
            # placement and cross-account access, which used to read the config table.
            #
            # Webhook mode (live TAMS sources): mint, pause and revoke the connector's
            # endpoint on the hooks API (POST|PATCH|DELETE
            # /webhooks/connector-endpoints). Those routes also require a service
            # caller, and they never return or accept a key value.
            "connectors-service": [
                "assets:read",
                "config:read",
                "integrations.credentials:resolve",
                "integrations:test",
                "webhooks.connectors:create",
                "webhooks.connectors:update",
                "webhooks.connectors:delete",
            ],
            # Entity rollup worker → GET /assets/{id}/segments. It folds the identity
            # segment lane into per-entity aggregates and is
            # triggered by an Asset Service event whose payload is identifiers-only,
            # so it has to re-read the lane it was told about.
            #
            # Scoped to the single read it performs. Deliberately NOT given a grant on
            # the assets table: the segment plane's version/alias semantics live in
            # that service, and a second implementation of them in the entities domain
            # would drift the first time the plane changes.
            "entities-rollup-worker": ["assets:read"],
            # Activity ingest worker → GET /users/{id}. Names a user actor that a worker
            # or a table-stream relay could only name by id (a deploy finished by the
            # deploy worker, a collection change from the relay). The one read it makes.
            "audit-service": ["users:read"],
            # Identity Erasure Worker + retention sweeper. The two
            # governed writes an erasure makes through other services' APIs, and nothing
            # else — every other step it performs is against its own table, its own
            # buckets, or Rekognition under its own role.
            #
            # These are DEDICATED redaction capabilities, not the general update ones.
            # ``assets:update`` would let this worker rewrite any asset's metadata, and
            # ``reviews:update`` any review's title — neither of which an erasure does.
            # The routes behind them refuse to touch anything but the named field
            # (``personId``, from a closed allowlist) and the identity payload, so the
            # capability and the route agree on the blast radius.
            #
            # Without this entry the erasure contract is not merely degraded: the LANES
            # and REVIEWS steps 403 and the erasure records a failure it cannot recover
            # from, because the remedy is a deploy.
            "entities-erasure-worker": [
                "assets.segments:redact",
                "reviews.identity:redact",
            ],
            # The entities identity_review_apply worker reads a
            # decided identity.proposal review back (signed GET /reviews/{id}) before it
            # applies the decision. Read only: it never decides, comments or annotates.
            "entities-identity-review-apply": ["reviews:read"],
            # Review Service. A keep-distinct outcome is written
            # by the review, not by the pipeline: a reviewer's "these are different
            # people" must be recorded even when no run is waiting on it — a review
            # decided after its pipeline timed out would otherwise lose the suppression
            # entirely.
            #
            # Only these capabilities. The Review Service does not name or attach faces;
            # those travel back to the pipeline on the typed callback and are applied by
            # ``identity-apply`` under the pipeline's own identity, so a compromised
            # Review Service cannot rename people. It merges only to apply a reviewer's
            # decision on a review no pipeline waits for.
            #
            # Removal is the same authority run backwards: a
            # reviewer who reverses "different people" lifts the exclusion.
            # Plus the user and team LISTS, for GET /reviews/directory: requesting,
            # reassigning and naming people on review surfaces is gated on reviews:read,
            # which says nothing about the authority to enumerate a tenant, so the service
            # makes the read on the caller's behalf and returns id + name + email only
            # (same reasoning as collections-service / assets-service above). List
            # capabilities ONLY — no users:read / teams:read detail routes.
            "reviews-service": [
                "entities.match-exclusions:create",
                "entities.match-exclusions:remove",
                # Applying a reviewer's merge_into when no pipeline waits on the review
                # The merge route admits this service id only,
                # and only with the reviewId of the decision it applies.
                "entities:transition",
                "users:list",
                "teams:list",
            ],
            # Pipeline node Lambdas (medialake_node_core HttpClient / ModelsClient
            # send ``X-Source-Service: pipeline-node`` on SigV4-signed
            # service-to-service calls). Least-privilege union of every capability
            # the shipped nodes invoke:
            #   - POST /assets/*/resolve, {{assets.*}} preflight    → assets:read
            #   - representation register/reclassify + metadata writes,
            #     update-asset-metadata                             → assets:update
            #   - produced-asset registration                       → assets:create
            #   - analyze-text / generate-text / image-generation → POST
            #     /models/{invoke,embed,generate/image}             → models:invoke
            #   - async job polling (GET /models/jobs/*)            → models:read
            #   - prompt-referencing nodes (compile/execute)        → prompts:read,
            #     prompts:execute
            #   - entity nodes: create-entity → entities:create;
            #     find-match-entity (GET /entities search)          → entities:list
            #     + entity reads                                    → entities:read
            #     update-entity-metadata (PATCH /entities/*/metadata) → entities:update
            #     build-entity-relationship / build-asset-relationship
            #     (POST /entities/*/relationships,
            #      POST /entities/assets/*/relationships)            → entities:link
            #     (asset↔asset edge POST /assets/*/relationships rides assets:update)
            #   - edl-parse: identifier lookups (POST /assets/identifiers/lookup)
            #     → assets:read; the cut's DERIVED_FROM set
            #     (PUT /assets/*/relationship-sets)                 → assets:update
            #   - external-sfn-step resolves its registered SFN target via GET
            #     /integrations/sfn-targets/{id}            → integrations:read
            #   - store-embeddings resolves the tenant's vector ROUTE
            #     (GET /indexes/vector-routes, .../resolve)         → platform.indexes:read
            #     and writes/replaces its vectors
            #     (POST|DELETE /indexes/vector-routes/*/vectors)    → platform.indexes:write
            "pipeline-node": [
                # submit_async_job(callback=True): a single-use URL that resumes the
                # parked step (POST /webhooks/callbacks). Nothing else in webhooks.
                "webhooks.callbacks:create",
                "assets:create",
                "assets:read",
                "assets:update",
                # stage-media-range reads a window of a live source's media through the
                # owning connector's read route (POST /connectors/{id}/sources/{ref}/read)
                # — the one route behind every window pipeline; the same single-route
                # capability the media Lambda holds for playback.
                "connectors.sources:read-range",
                # request-download → POST /downloads ON BEHALF OF the run's initiator. The
                # ceiling is intersected with the asserted user scopes, so this lets the
                # node act for a user who holds assets:download, never more.
                "assets:download",
                # set-storage-tier → POST /assets/bulk/tier and retrieve-offline-media →
                # POST /assets/*/representations/*/retrieve, both AS THE SERVICE (a
                # scheduled run has no "who clicked this").
                "assets:tier",
                "assets:restore",
                # The collections nodes (get/list/create/update/delete-collection and
                # list/add/update/remove-collection-items) call the Collections API as
                # the pipeline's own role. A tenant-scoped runtime role cannot name an
                # actor, so the authorizer decides who the call acts as: the person who
                # started the run, the pipeline's run-as user or team, or the pipeline
                # itself (collections shared with everyone). This list is the ceiling
                # for all three. ``collections:admin`` is deliberately absent: it would
                # open every collection in the tenant to any pipeline author.
                "collections:list",
                "collections:read",
                "collections:create",
                "collections:update",
                "collections:delete",
                "collections.items:list",
                "collections.items:add",
                "collections.items:remove",
                # set-asset-state, as the service: trash and restore (POST /assets/bulk/trash,
                # POST /assets/*/restore) and the final removal of one representation
                # (POST /assets/*/representations/*/remove). ``assets:delete`` also maps
                # DELETE /assets/*/representations/*/components/*: the ceiling is
                # capability-wide, not route-wide. The service refuses source/original,
                # connector storage, a trashed or held asset, whatever this grants.
                "assets:delete",
                "assets.representations:remove",
                # add-asset-comment (POST /assets/*/comments), send-notification
                # (POST /notifications/send) and the two limits both read
                # (GET /tenants/*/settings). The settings route binds the path tenant to
                # the caller's own tenant and refuses a caller with none.
                "assets.comments:write",
                "notifications:send",
                "tenants.settings:read",
                # Phase 3 service nodes, all as the service. Each capability opens more
                # than the node's own route; that wider reach is accepted:
                # - ``assets:hold``: place-asset-hold (POST /assets/*/holds). Also the
                #   release route (POST /assets/*/holds/*/release), which the assets
                #   service refuses for a service caller, and the hold ``reason``,
                #   ``reference`` and ``history`` on GET /assets/*/holds.
                # - ``entities:delete``: set-entity-state trash (DELETE /entities/*). Also
                #   POST /entities/bulk/delete. Never ``entities:purge``.
                # - ``entities:restore``: set-entity-state restore
                #   (POST /entities/*/restore). Also GET /entities/trash (read only).
                # - ``connectors:sync``: start-connector-sync (POST /connectors/*/sync and
                #   POST /connectors/*/sources/*/sync). Also the two retry routes,
                #   POST /connectors/*/sync/*/failures/retry and
                #   POST /connectors/*/asset-updates/retry: the only widening that writes.
                # - ``teams.members:list``: resolve-team-members (GET /teams/*/members).
                #   Also GET /teams/*/member-ids (read only).
                "assets:hold",
                "entities:delete",
                "entities:restore",
                "connectors:sync",
                "teams.members:list",
                # The vector index plane (L1 routes + L2 indexes). store-embeddings
                # 2.0.0 reads a route to learn its write target and then writes
                # vectors through it; both are gated on platform.indexes:*.
                #
                # These REPLACE the retired plane's search:read / search:update for
                # this purpose. Omitting them is invisible at deploy and at synth —
                # the pipeline deploys, the routes resolve for a human caller, and
                # only the node's own SigV4 call is refused, surfacing as
                # "reading route '<alias>' failed: Access denied [FORBIDDEN]" from
                # inside store-embeddings. That is exactly how this was found: the
                # first live run of the Marengo pipeline reached the store step and
                # failed there with every route correctly seeded.
                "platform.indexes:read",
                "platform.indexes:write",
                "entities:create",
                "entities:list",
                "entities:read",
                "entities:update",
                "entities:link",
                # Identity classification. Covers
                # POST /entities/{id}/{promote,verify} — the unattended path
                # naming an identity it just minted, carrying a policyRef + run
                # id as its authorizing evidence. The route refuses
                # ``human_confirmed`` from a policyRef regardless of capability,
                # and it refuses a policyRef entirely unless the deployment set
                # ``faces.unattended_identities``.
                #
                # ``POST /entities/{id}/merge`` shares this capability and is
                # withheld at the ROUTE: merge requires a review-service or user
                # principal. A pipeline may classify what it minted; collapsing
                # two identities a human curated is not a machine decision.
                "entities:transition",
                # Attaching a face template to a NAMED identity.
                # Useful only where ``faces.enrollment_enabled`` is set — the
                # route enforces that gate independently of this grant, and where
                # it is off the route does not exist. ``entities.faces:read`` is
                # deliberately absent: a node has no reason to enumerate stored
                # templates.
                "entities.faces:attach",
                # Withdrawal mirrors attach: whoever may
                # store a face may deactivate one it stored in error.
                "entities.faces:remove",
                # ``face-suggest`` asks "who is this probe" across every searchable
                # index the tenant owns (POST /entities/identify
                # ). The Entity Service does the Rekognition search, so no pipeline
                # role needs SearchFacesByImage on a tenant collection at all.
                "entities.faces:identify",
                # Hour- and run-scoped transient face collections, created, registered
                # for teardown and deleted by the entities domain (person-faces).
                # New face nodes never call CreateCollection themselves.
                "entities.faces:resolve",
                # assign-hour-speakers resolves hour speakers against the tenant voice
                # registry and binds them to persons (POST /entities/voices/resolve and /bind). The routes also require a
                # service principal, a policyRef + runId and the tenant switch
                # `persistent`. Never granted to Editor.
                "entities.voices:resolve",
                # Attaching non-biometric evidence to a named identity
                # — the celebrity id a naming
                # decision was made from, once ``face-name`` emits it (F1).
                # The route enforces the authorization-evidence requirement
                # (policyRef + run id on the unattended path) independently of
                # this grant, and ``voice`` is additionally gated on its own
                # enrollment flag. ``entities.evidence:read`` is deliberately
                # absent: a node has no reason to enumerate stored evidence.
                "entities.evidence:attach",
                "entities.evidence:remove",
                # face-suggest consults keep-distinct decisions before proposing a
                # reuse (GET /entities/match-exclusions). Read only: a node may never
                # plant or lift one.
                "entities.match-exclusions:read",
                # Opening a review from a node — POST /reviews (the shipped
                # human-review node, and identity naming under
                # ``review_mode: required``).
                #
                # This closes a live fail-closed defect rather than enabling new
                # behaviour: human-review 1.0.0 has always POSTed /reviews, the
                # route has always mapped to reviews:create, and this list has
                # always been empty of reviews:*, so every such call was denied.
                # Nothing surfaced it because no shipped pipeline template
                # composes human-review. ``reviews:read`` is not needed (the node
                # fires and forgets, resuming on a task token) and
                # ``reviews:admin`` would let a pipeline reconfigure queues and
                # review types.
                "reviews:create",
                "integrations:read",
                "models:invoke",
                "models:read",
                "prompts:read",
                "prompts:execute",
                "search:read",
                "search:update",
                # agent-task 2.0.0 starts its task: POST /agents/tasks,
                # served by /agents/{proxy+}. The agents Lambda also requires the
                # body tenantId to equal the authorizer tenant.
                "agents.tasks:create",
            ],
            # ModelsService → POST /prompts/{id}/compile (prompt_service-referenced
            # invocations: the models-api resolves a prompt by id via SigV4 with
            # ``X-Source-Service: models-api``). Scoped to the prompt-compile
            # capability (route_permissions maps POST /prompts/*/compile →
            # prompts:execute; the read is for alias/version resolution).
            #
            # ``integrations:read`` covers GET /integrations/{id} — every
            # non-Bedrock provider (fireworks, fal, custom) stores its API key as
            # an Integration and the models-api resolves it by ``credentialRef``
            # both when onboarding the provider and on every invoke
            # (infra/integration-client.ts). route_permissions maps
            # GET integrations/* → integrations:read, so without this the call is
            # denied and provider onboarding fails with a bare 401.
            # ``assets:read`` covers POST /assets/{id}/resolve — a media part may
            # reference an asset (`ref.kind: "asset"`) and the models-api resolves
            # it to a signed URL server-side (infra/asset-resolver.ts), the same
            # capability resolver the pipeline nodes use. Read-only: the models-api
            # never registers or mutates representations.
            # ``webhooks.callbacks:create``: a single-use callback URL per queued provider
            # media job (fal-signed for fal_webhook=…, URL-only for Higgsfield's unsigned
            # hf_webhook), so a finished job wakes its worker instead of waiting for the
            # next poll.
            # assets:declare_provenance — the save of a generation declares its stamp
            # (model and provider names, the prompt, parameters, sources) for the
            # intake URI before the copy, so the connector's registration records it
            # (PUT /assets/provenance-declarations). Service-only capability.
            # ``prompts:update``: a playground run compiles the DRAFT
            # (``POST /prompts/{ref}/compile`` with ``draft: true``), whose handler checks
            # edit permission; the call carries the person (X-On-Behalf-Of-User), so the
            # effective authority is this ceiling intersected with theirs.
            # ``collections:read`` / ``collections.items:list``: a reference-library
            # media part is resolved to the collection's assets.
            "models-api": [
                "prompts:execute",
                "prompts:read",
                "prompts:update",
                "collections:read",
                "collections.items:list",
                "integrations:read",
                "assets:read",
                "webhooks.callbacks:create",
                "assets:declare_provenance",
                # The per-run generation cap reads the tenant's limits
                # (GET /tenants/*/settings).
                "tenants.settings:read",
            ],
            # AgentsService → GET /models/pricing/rates. The agents-api prices the
            # cost facts the runtime reports (POST /agents/{id}/cost-facts), and it
            # prices them by reading rates from the Models domain over SigV4 rather
            # than owning a second copy of prices — the same reason pipeline-node
            # above holds ``models:read``.
            #
            # Without this the identity is unseeded, the IAM strategy fails closed,
            # and the rates GET is a 403. That failure is invisible from outside:
            # ``RatesClient`` reports ANY failure as "no rate published", so every
            # fact was recorded PRICING_UNAVAILABLE and the whole agent cost
            # surface read $0.00 — indistinguishable from "nothing was spent".
            # ``prompts:read``: the copy made at agent and skill publish reads
            # the referenced prompt version; runs never do.
            # ``teams:list`` and ``teams.members:list``: the TeamsClient lookups
            # POST /teams/keep-existing and GET /teams/{id}/member-ids,
            # served by /teams/{proxy+}. ``teams:read``: team-admin authority for team
            # skills and team MCP servers, GET /teams/{id}/admin-check (TeamsClient),
            # in place of a Teams table read. At the authorizer teams:read also maps
            # GET /teams/{id} and GET /teams/{id}/admins; the Teams Lambda refuses this
            # identity on both (agents_service_guard.refuse_scoped_service_callers), so
            # the capability opens admin-check alone.
            # ``prompts:execute``: the ``use_prompt`` tool compiles a prompt for Apply and
            # records the applied execution (``POST /prompts/{ref}/executions``) on the chat
            # user's behalf; ``models:invoke`` for a Run.
            "agents-api": [
                "models:read",
                "models:invoke",
                "prompts:read",
                "prompts:execute",
                "teams:list",
                "teams:read",
                "teams.members:list",
            ],
            # Both AgentCore runtimes → POST /agents/runs/{runId}/context and
            # .../events. The IAM strategy takes this identity's tenant from
            # the run (GSI3), not from X-Tenant-ID, and refuses it on any other
            # route. Deliberately not ``agents-runtime``: the agents platform
            # seeder deletes that identity's registry row.
            "agents-run-contract": ["agents.runs:write"],
            # TemplatesService import engine → the destination surfaces it
            # instantiates, activates and (on rollback) deletes. Every entry is a
            # verified capability in ``route_permissions.py``; this list is the
            # service CEILING only — effective authority is this list INTERSECT
            # the on-behalf-of actor's own permissions, so an import can never
            # exceed what the submitting user could do by hand.
            #   - pipeline create / activate / delete  → pipelines:create|update|delete
            #     PLUS pipelines:execute — activation is `POST /pipelines/{id}/deploy`,
            #     which route_permissions maps to pipelines:execute. Without it every
            #     imported pipeline landed created_inactive (activation FORBIDDEN,
            #     found live; the hydration path masked it behind PIPE_003
            #     collision-skips against pipelines that already existed).
            #   - lineage + version-currency reads     → pipelines:read
            #   - prompt resources in a package        → prompts:create|delete|read
            #   - skill registration (starter pack)    → skills:create|delete —
            #     these are the capabilities route_permissions actually maps for
            #     POST/DELETE /agents/skills; `agents:create` was the intended
            #     spelling and would have been DENIED on the real route.
            #   - binding auto-match by type+provider  → integrations:read|list
            # NOTE: schema-kind resources carry no `schema:*` capability in
            # route_permissions today; add it here when that destination lands.
            "templates-service": [
                "pipelines:create",
                "pipelines:update",
                "pipelines:delete",
                "pipelines:read",
                "pipelines:execute",
                "prompts:create",
                # Prompt activation is `POST /prompts/{id}/versions` (publish
                # version 1) → prompts:publish. A created prompt is a draft
                # nothing can resolve, so its absence leaves every imported
                # prompt created_inactive.
                "prompts:publish",
                # The UPDATE path: `PUT /prompts/{id}/draft` maps to
                # prompts:update. Its absence made every prompt update fail
                # `FORBIDDEN / Access denied` at the destination — found live on
                # the first release pair whose diff actually landed on a prompt
                # (sports-review-suite 1.5.0 → 1.6.0). Create and publish were
                # granted, so the gap was invisible until something needed to
                # *change* a prompt rather than make one.
                "prompts:update",
                "prompts:delete",
                "prompts:read",
                "agents:create",
                "agents:read",
                # The UPDATE path for agents: `PATCH /agents/{id}` maps to
                # agents:edit — note the spelling, which is NOT `agents:update`
                # (the route table's own word for this verb, and the one the
                # authorizer compares). Same class of gap as prompts:update above,
                # one step behind it only because every agent in the shipped
                # catalog has so far reconciled `unchanged`.
                "agents:edit",
                # Rollback deletes what the import created — without this an
                # imported agent can never be removed (the rollback records a
                # refusal and the resource is orphaned).
                "agents:delete",
                # Creating a TENANT agent needs agents:manage in the agents domain
                # (`AgentRegistry._require_owner`), not only the route's
                # agents:create. Without it every package that ships an agent
                # (Sports Review Suite) ends partial_failed with "tenant agent needs
                # agents:manage". The on-behalf-of intersection still requires the
                # importing user to hold it.
                "agents:manage",
                "skills:create",
                # A skill's first `SkillVersion` is published
                # (`POST /agents/skills/{id}/versions` → skills:edit) and made the
                # default (`PATCH /agents/skills/{id}` → skills:edit), and an update
                # republishes through the same route. Its absence leaves every imported
                # skill created_inactive and every skill update FORBIDDEN — the same gap
                # prompts:update and agents:edit closed for their kinds.
                "skills:edit",
                "skills:delete",
                # Schema-kind resources: POST /schemas/segment-schemas maps to
                # schemas:create. Its absence made every schema import fail
                # FORBIDDEN — which is every package carrying a schema,
                # including the shipped Sports Review Suite (found live).
                "schemas:create",
                "schemas:read",
                "schemas:update",
                # Schema activation and removal. **Both need their OWN action now.** Under V1
                # they travelled as POSTs a `schemas/*/*/...` wildcard mapped to
                # `schemas:update`; deleting that wildcard revealed that the route table has
                # always named them separately — publish is `schemas:publish` and deprecate is
                # `schemas:deprecate` (a deprecated major still resolves for mounts that pin
                # it, which is the whole difference from archive). Missing either one, every
                # imported schema lands created_inactive as an unresolvable draft and rollback
                # can never remove one.
                "schemas:publish",
                "schemas:deprecate",
                # Entity-view seeds: POST /entity-views maps to
                # entity-views:create, the publish/archive lifecycle POSTs to
                # entity-views:publish, and the supersede's observe GET to
                # entity-views:read. This list is the CEILING and the installer's
                # own `_INSTALLER_PERMISSIONS` is the actor — the effective
                # authority is the intersection, so a capability missing from
                # EITHER side floors the pair to nothing and every seeded view
                # lands as an unresolvable draft.
                "entity-views:create",
                "entity-views:publish",
                "entity-views:read",
                # Node destination (custom nodes shipped in a template package).
                # These read `nodes:*` and not `pipelines:*` because the nodes and
                # preset routes moved onto the dedicated nodes capability family
                # (decision 8B). The ceiling and `_INSTALLER_PERMISSIONS` must name
                # the SAME family — the effective authority is the intersection, so
                # a stale family on either side floors the pair to nothing and every
                # node call is refused FORBIDDEN at runtime rather than at build.
                "nodes:read",
                "nodes:update",
                "nodes:delete",
                "integrations:read",
                "integrations:list",
                # The models an import needs, through `POST /models/runtime/requirements`
                # (route capability `templates:import`): a dry run for the preview and
                # the wait, and the request at the start of the job. Intersected with
                # the importing user, so `platform.models:manage` reaches the Models
                # Service only for a user who holds it; that is what lets their import
                # upgrade a model or install one that runs instances.
                "templates:import",
                "platform.models:manage",
            ],
            # Deploy-time hydration CR. Calls POST /templates/hydrate
            # (templates:admin) and polls GET /templates/imports/* (templates:read)
            # through the shared gateway with SigV4 — the identity that replaced
            # the fabricated `*:*` claims.
            "pipeline-hydration": [
                "templates:admin",
                "templates:read",
            ],
            # Deploy-time face-index seed. Lists tenants
            # through GET /tenants (platform.tenants:read) so the Entity Service can
            # bootstrap its own tenant lifecycle projection and provision every
            # active tenant's default index — WITHOUT reading the tenants table.
            # Read-only: the seed drives the entities worker for the writes.
            "entities-seed": ["platform.tenants:read"],
            # Platform observability self-test → GET /{domain}/health on every
            # domain. Without this identity the sweep resolves to an unconfigured
            # service with no capabilities and every domain reports "no health
            # endpoint" — the rollout would look complete and measure nothing.
            #
            # One capability, and it is the same one the operator needs to read the
            # result: verifying a deploy must not confer the power to change
            # anything. The IAM grant on the caller is separately scoped to
            # ``*/health``, so this identity cannot reach the rest of the API even
            # if a route were mis-mapped to ``platform.observability:read``.
            "platform-observability": ["platform.observability:read"],
            # PermissionsService → GET /schemas/blocks/by-namespace/{ns} (a
            # metadata grant naming a namespace is refused unless a block claims it).
            # Read-only and the one route; it replaced a direct read of the schema
            # table (backend rule 10).
            "permission-service": ["schemas:read"],
            # Scope owners → Schema Service namespace-config reads (GET /schemas/blocks/by-namespace/{ns}/config resolves the write-mode gate
            # on every versioned metadata write — a namespace IS a block in V2;
            # route_permissions maps it to schemas:read). The same identities make the
            # node-run verification call, which needs pipelines:read like any caller.
            # Assets → Pipelines ``GET /pipelines/node-runs/{id}/verification`` (the
            # metadata write's execution-mode check) — a public pipelines:read route.
            # agents:verify_run — the agent run a gateway write names is verified
            # before the write is stamped origin agent (shared_utilities.agent_runs).
            # ``connectors:read``: GET /connectors/{id}/storage-root. A Location naming a
            # connector root the assets projection does not hold yet is repaired from
            # the connectors API before it is refused.
            "asset-service": [
                "schemas:read",
                "pipelines:read",
                "agents:verify_run",
                "connectors:read",
                # Restore a representation version by copying its object version back
                # through the owning connector.
                "connectors:restore_object",
                # Tag, restore or copy an object for storage tiering through the owning
                # connector's Worker (the connector's Worker owns
                # bucket writes).
                "connectors:tier_object",
            ],
            # entity-service also reads the Templates catalog: the entity-views
            # management surface annotates every row with version currency
            # (``POST /templates/update-availability``) and diffs a tenant's view against the
            # release it was imported from (``GET /templates/resources/*/releases/*/
            # body``). Both routes map to ``templates:read``, and this ceiling is
            # what the IAM strategy resolves the signed service principal against —
            # without it the calls answer 403, the gateway degrades to a named
            # ``unknown``, and the Source column is permanently blank while every
            # env var and IAM grant reads as correctly wired.
            # A later change adds `models:invoke`: the entity-view wizard's AI path composes a
            # draft with a schema-constrained model call (`POST /v1/models/invoke`). Without
            # it the authorizer refuses the signed call with a 403, the gateway reports
            # `model-unavailable`, and EVERY generation silently returns the deterministic
            # fallback — indistinguishable from an unconfigured deployment while the env var,
            # the alias and the IAM statement all read as correctly wired. Invoke only: this
            # identity gains no prompt catalog, no model registry and no invocation history.
            # Entities → Pipelines node-run verification, same route as assets.
            # Entities → Agents run verification, same route as assets.
            # Entities → Assets `GET /assets/{id}/link-snapshot`: the read plane's snapshot
            # of the asset at the source end of an asset-sourced relationship. Read only.
            # Entities → Users `GET /users`: naming the PERSON who made a link on a
            # relationship row. Same reasoning as assets-service's comment authors: reading
            # an entity page says nothing about the authority to enumerate a tenant, so
            # without this every non-admin reader saw "A person" where an administrator saw
            # a name (observed on a test deployment). List only, and the route returns just
            # the names of the people on the rows it is already serving.
            "entity-service": [
                "users:list",
                "schemas:read",
                "templates:read",
                "models:invoke",
                "pipelines:read",
                "agents:verify_run",
                "assets:read",
            ],
            # PromptsService → Schema Service resolve (both the
            # output_contract.schema_ref conformance edge and schema_ref
            # segments resolve ``GET /schemas/blocks/{blockId}/versions/{major}/artifact``
            # at publish/compile time via SigV4 with
            # ``X-Source-Service: prompts-api``; route_permissions maps the
            # route to schemas:read). Without this entry the IAM strategy
            # resolves prompts-api to an unseeded service with no capabilities
            # and every schema_service-pinned prompt fails closed at publish.
            #
            # PromptsService → Config Service ``GET /config/system`` for the
            # reference-library feature flags the validator checks.
            # Archive no longer calls the Pipelines service: it reads the prompt's own
            # binding rows.
            "prompts-api": ["schemas:read", "config:read"],
            # ConfigService → Schema Service resolve, for the Search Profile field
            # catalog (plan C.2/C.3). An author needs to bind any field Schema
            # DECLARES, not only the subset a projection revision has already
            # activated, so the catalog resolves the asset schemas at CONFIG time
            # and merges Schema's declared capability ceiling with the projection's
            # binding state.
            #
            # Config time only. The search QUERY path must never make this call
            # It reads the event-fed local projection, so a Schema
            # outage degrades profile authoring, never search itself.
            #
            # Plus `platform.indexes:read` so the Semantic channels picker can list the
            # tenant's vector indexes on behalf of a tenant admin, who cannot hold that
            # platform-plane permission themselves (GET /config/settings/search/
            # vector-indexes projects the list down to what a channel is built from).
            "config-api": ["schemas:read", "platform.indexes:read"],
            # SearchService → Models Service rerank. The cross-encoder
            # pass that reorders a retrieved window is a signed service-to-service call, and
            # this ceiling is what the IAM strategy resolves `X-Source-Service:
            # search-service` against. Without the entry the identity is unseeded, every
            # rerank answers 403, and the gateway — which is deliberately fail-closed —
            # returns the fused ordering with a `rerankUnavailable` degradation forever,
            # while the profile setting, the env var and the IAM statement all read as
            # correctly wired.
            #
            # `models:invoke` submits the embedding; `models:read` polls it. Both are
            # needed because the only encoder that shares the vector corpus's space is
            # async-only — Marengo implements no `InvokeModel`, so `POST /models/embed`
            # returns a job id and the vector arrives from
            # `GET /models/jobs/{id}`, which is gated on `models:read`.
            #
            # Granting only `:invoke` fails in the least obvious way: the submit
            # succeeds, a job id comes back, and the POLL 403s — so the search reports
            # `channelErrored ... status returned 403` after having already paid for
            # the inference. `pipeline-node` holds the same pair for the same reason.
            #
            # Plus `platform.indexes:read` so a semantic channel can query the route
            # it pins. Search still reads its own OpenSearch projections and DynamoDB
            # tables directly; the vector indexes are the one store it does NOT own,
            # because the Indexes Service is the single path to them (FGAC cannot be
            # pre-granted per search Lambda for the same reason it cannot per
            # pipeline).
            #
            # `:read` on indexes and nothing more: search retrieves vectors, it never
            # writes or repoints one. Granting `:write` would let a query path mutate
            # the corpus it reads.
            #
            # Note the rerank stage this enables ships DISABLED on every seeded profile
            # — turning it on is a profile edit. The ceiling is wired in advance
            # precisely so that edit does not also need a deploy.
            #
            # Plus `collections:read` for the `collectionId` filter's readability check:
            # `GET /collections/{id}` on behalf of the searching user
            # (`search/infra/collection_access_gateway.py`), so the effective set is this
            # ceiling intersected with the caller's own `collections:read`.
            #
            # Plus `collections:admin`, which no Search code path exercises as a route: it
            # is the ceiling the relayed `X-On-Behalf-Of-Admin` flag is honored within, so a
            # tenant admin who reaches a collection only as admin can filter by it. The
            # authorizer adds it to the effective set only when Search relays that the user is a
            # tenant admin (a signed header); Search only ever sends GET.
            "search-service": [
                "models:invoke",
                "models:read",
                "platform.indexes:read",
                "collections:read",
                "collections:admin",
            ],
            # IndexService content-index reconciler → GET /schemas/mappings (the block
            # mappings it applies to each tenant's content indexes). Read-only and the one route.
            "index-service": ["schemas:read"],
            # Any platform function → POST /config/ofrep/v1/evaluate/flags (the release
            # flag read, shared_utilities.release_flags). Every role of a stack that
            # deploys after the API is bound to this identity (ServiceIdentity), so it
            # holds NO capability: the flag read asks for none, and the authorizer
            # refuses this identity on every other route, the permission-less ones
            # included (route_permissions.release_flags_reader_may_call). Keep it empty.
            # (A literal key, like the rest: ServiceIdentity.RELEASE_FLAGS_READER; an
            # infra test reads this dict as a literal and another pins the spelling.)
            "release-flags-reader": [],
        }
        for service_id, actions in registry.items():
            construct_id = f"SeedService{service_id.replace('-', ' ').title().replace(' ', '')}"
            # Which resource wrote the row. If a seed resource's logical id ever
            # changes, CloudFormation creates the replacement first and deletes the
            # old one afterwards; the delete below is conditional on this stamp, so
            # the old resource cannot remove the row its replacement just wrote.
            seeded_by = f"{self.node.path}/{construct_id}"
            item: dict[str, Any] = {
                "PK": {"S": f"SERVICE#{service_id}"},
                "SK": {"S": "IDENTITY"},
                "serviceId": {"S": service_id},
                "allowedActions": {"L": [{"S": a} for a in actions]},
                "rateLimit": {"M": {"requestsPerMinute": {"N": "1000"}}},
                # Every service call proves its caller: the authorizer redeems the
                # presigned GetCallerIdentity (X-ML-Identity-Proof) at STS and binds
                # the ROLE through its tags (constants.ServiceIdentity), never through
                # X-Source-Service. Enforced whatever the record says; stated so a
                # guardrail can hold every record to it.
                "requireSignedIdentity": {"BOOL": True},
                "seededBy": {"S": seeded_by},
            }
            if service_id in ServiceIdentity.ON_BEHALF_OF_SERVICES:
                # Only these services may name a human actor (X-On-Behalf-Of-User);
                # the authorizer refuses the header from every other caller.
                item["allowOnBehalfOf"] = {"BOOL": True}
            call = cr.AwsSdkCall(
                service="DynamoDB",
                action="putItem",
                parameters={
                    "TableName": self._auth_table.table_name,
                    "Item": item,
                    # Deliberately NOT conditional on attribute_not_exists(PK) —
                    # see the docstring. The action list is part of this custom
                    # resource's properties, so CloudFormation re-invokes on any
                    # change to it and the new grants actually propagate.
                },
                physical_resource_id=cr.PhysicalResourceId.of(f"seed-service-{service_id}"),
            )
            # Removing an entry from this dict deletes its custom resource, and with
            # this its row: otherwise the retired identity kept its grants in every
            # deployed environment. This only covers resources deployed with the
            # on_delete call; identities retired earlier are in RETIRED_SERVICES.
            delete_call = cr.AwsSdkCall(
                service="DynamoDB",
                action="deleteItem",
                parameters={
                    "TableName": self._auth_table.table_name,
                    "Key": {
                        "PK": {"S": f"SERVICE#{service_id}"},
                        "SK": {"S": "IDENTITY"},
                    },
                    "ConditionExpression": "seededBy = :me",
                    "ExpressionAttributeValues": {":me": {"S": seeded_by}},
                },
                # Another resource owns the row now (or it is gone): nothing to delete.
                ignore_error_codes_matching="ConditionalCheckFailedException",
            )
            resource = cr.AwsCustomResource(
                self,
                construct_id,
                on_create=call,
                on_update=call,
                on_delete=delete_call,
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=["dynamodb:PutItem", "dynamodb:DeleteItem"],
                            resources=[self._auth_table.table_arn],
                        )
                    ]
                ),
                install_latest_aws_sdk=False,
            )
            resource.node.add_dependency(self._auth_table)

        # Identities retired before the seed resources carried an on_delete call.
        # CloudFormation deletes a removed resource with its last deployed
        # properties, so their rows outlived the resource; delete them explicitly.
        for service_id in self.RETIRED_SERVICES:
            assert service_id not in registry, service_id
            retire = cr.AwsSdkCall(
                service="DynamoDB",
                action="deleteItem",
                parameters={
                    "TableName": self._auth_table.table_name,
                    "Key": {
                        "PK": {"S": f"SERVICE#{service_id}"},
                        "SK": {"S": "IDENTITY"},
                    },
                },
                physical_resource_id=cr.PhysicalResourceId.of(f"retire-service-{service_id}"),
            )
            retired = cr.AwsCustomResource(
                self,
                f"RetireService{service_id.replace('-', ' ').title().replace(' ', '')}",
                on_create=retire,
                on_update=retire,
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=["dynamodb:DeleteItem"],
                            resources=[self._auth_table.table_arn],
                        )
                    ]
                ),
                install_latest_aws_sdk=False,
            )
            retired.node.add_dependency(self._auth_table)

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs."""
        CfnOutput(
            self,
            "RestApiId",
            value=self._api_gateway.rest_api.rest_api_id,
            description="REST API ID",
        )

        if self._api_gateway.rest_api.url:
            CfnOutput(
                self,
                "RestApiEndpoint",
                value=self._api_gateway.rest_api.url,
                description="REST API endpoint URL",
            )

        CfnOutput(
            self,
            "XOriginVerifySecretArn",
            value=self._api_gateway.x_origin_verify_secret.secret_arn,
            description="X-Origin-Verify secret ARN for CloudFront configuration",
        )

        if self._api_gateway.waf_acl:
            CfnOutput(
                self,
                "WafAclArn",
                value=self._api_gateway.waf_acl.attr_arn,
                description="WAF Web ACL ARN",
            )

    def _create_authorizer_resources(self) -> None:
        """Create custom authorizer Lambda and supporting resources."""
        from aws_cdk import aws_apigateway as apigateway

        from constructs.compute.authorizer_deps_layer import AuthorizerDepsLayerConstruct
        from constructs.compute.lambda_profiles import LambdaProfiles
        from constructs.compute.python_lambda import PythonLambdaConstruct, PythonLambdaProps
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            GSIConfig,
            ProjectionType,
        )

        prefix = self._props.resource_prefix

        self._auth_table = DynamoDBTable(
            self,
            "AuthTable",
            props=DynamoDBTableProps(
                table_name="auth",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
            ),
        ).table

        # Auth's projection of other domains' access facts (resource rows). Written only
        # by the projection consumer in AuthApiServiceStack, which imports this table by
        # its deterministic name; the authorizer and the WebSocket subscribe check get
        # GetItem/BatchGetItem and nothing else. Durable, so no TTL and PITR stays on:
        # the rows are rebuilt only by re-emitting events, and a purged resource's
        # tombstone must never expire. Its own table rather than the ``auth`` cache
        # table, whose TTL could delete a row and whose IAM is read-write for the
        # authorizer.
        self._authz_projection_table = DynamoDBTable(
            self,
            "AuthzProjectionTable",
            props=DynamoDBTableProps(
                table_name=DynamoDB.AUTHZ_PROJECTION_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                removal_policy=self._props.removal_policy,
                global_secondary_indexes=[
                    # TenantIndex: every row of one tenant. The partition key has the
                    # tenant mid-string, so without this a tenant's rows could only be
                    # found by a scan. Keys only: the Auth tenant-erasure worker reads it
                    # and the authorizer and the WebSocket check never do. Rows carry
                    # ``tenant_id`` (the projection writer refuses one without).
                    GSIConfig(
                        index_name=DynamoDB.AUTHZ_PROJECTION_TENANT_INDEX,
                        partition_key_name="tenant_id",
                        sort_key_name="PK",
                        projection_type=ProjectionType.KEYS_ONLY,
                    )
                ],
            ),
        ).table

        # Seed the internal service registry (IAM strategy). The
        # authorizer's IAM strategy resolves a calling service from the
        # ``X-Source-Service`` header to ``SERVICE#{id}`` / SK=IDENTITY and grants
        # ONLY that item's ``allowedActions`` — an unregistered service gets []
        # and is denied. The users↔teams "available-*" dropdowns make signed
        # cross-service GETs, so each needs a registry item scoped to exactly the
        # read it performs (least privilege). Without these, those calls 401 and
        # the dropdowns come up empty (and team members save with blank names).
        self._seed_service_registry()

        api_keys_construct = DynamoDBTable(
            self,
            "ApiKeysTable",
            props=DynamoDBTableProps(
                table_name="api-keys",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    # HashIndex — tenant-independent O(1) lookup of a presented
                    # key by its SHA-256 hash (the authorizer's read path).
                    GSIConfig(
                        index_name="HashIndex",
                        partition_key_name="GSI1PK",
                        sort_key_name="GSI1SK",
                    ),
                    # TenantIndex — no-scan per-tenant listing for the management
                    # API. Each key lives in its own base-table partition
                    # (PK=TENANT#{t}#APIKEY#{id}), so listing a tenant's keys
                    # needs a shared GSI partition (GSI2PK=TENANT#{t}#APIKEYS).
                    GSIConfig(
                        index_name="TenantIndex",
                        partition_key_name="GSI2PK",
                        sort_key_name="GSI2SK",
                    ),
                ],
                removal_policy=self._props.removal_policy,
            ),
        )
        self._api_keys_table = api_keys_construct.table

        # Rate-limit window counters. Shared state is the point: Lambda gives each
        # container its own memory, so a per-container counter is reset by the very
        # burst it exists to limit — the previous in-process stub enforced nothing.
        #
        # TTL reclaims each window automatically (no sweeper). PITR is off and the
        # removal policy is DESTROY because the contents are ephemeral counters with
        # a two-minute lifetime — there is nothing here worth recovering, and paying
        # for continuous backups of it would be waste.
        rate_limit_construct = DynamoDBTable(
            self,
            "RateLimitTable",
            props=DynamoDBTableProps(
                table_name="rate-limits",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                time_to_live_attribute="ttl",
                point_in_time_recovery=False,
                deletion_protection=False,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        self._rate_limit_table = rate_limit_construct.table

        user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_id(self._props.resource_prefix, self._props.environment),
        )

        # Resolve the AVP policy store ID from SSM (published by
        # AuthorizationStack). Using SSM keeps this a cross-stack reference
        # without a CloudFormation export/import.
        avp_policy_store_id: str | None = None
        if self._props.enable_avp:
            avp_policy_store_id = ssm.StringParameter.value_for_string_parameter(
                self,
                SSMPaths.avp_policy_store_id(self._props.resource_prefix, self._props.environment),
            )

        # The authorizer resolves a resource's real owner + true
        # tenant at decision time by point-reading the resource row. Those tables
        # (assets, pipelines) are owned by their own service stacks; ApiStack is
        # gateway-only, so import them by DETERMINISTIC name (no cross-stack CFN
        # dependency, same pattern as AuthApiServiceStack imports the api-keys
        # table). Names come from infra/constants.py — never hardcoded here.
        assets_table_name = ResourceNames.table_name(
            DynamoDB.ASSETS_TABLE, self._props.environment, prefix
        )
        pipelines_table_name = ResourceNames.table_name(
            PipelinesService.PIPELINES_TABLE, self._props.environment, prefix
        )
        # A pipeline node's actor on a collections route (design: pipeline-run-as):
        # the run's record names who started it, and Teams' per-member row lists that
        # person's teams now. Deterministic names, like the tables above.
        executions_table_name = ResourceNames.table_name(
            PipelinesService.EXECUTIONS_TABLE, self._props.environment, prefix
        )
        teams_table_name = ResourceNames.table_name(
            DynamoDB.TEAMS_TABLE, self._props.environment, prefix
        )
        # Schema Service B3.2 — the authorizer resolves the principal's effective
        # metadata_grants with a scoped, FRESH (uncached) read of the permissions
        # table per authorization (new machinery — user permissions ride the JWT
        # today, so this is a new read + new IAM grant, not an extension of an
        # existing lookup). Imported by deterministic name (ApiStack is gateway-
        # only, same pattern as the assets/pipelines tables above).
        permissions_table_name = ResourceNames.table_name(
            PermissionsService.PERMISSIONS_TABLE, self._props.environment, prefix
        )
        # The Users table's membership rows hold each member's role. The authorizer
        # reads it (GetItem, fresh) so grant filters can add the role's permission
        # set: roles replaced Cognito groups and are not a token claim.
        users_table_name = ResourceNames.table_name(
            DynamoDB.USERS_TABLE, self._props.environment, prefix
        )
        # Uploads aliases/grants/ALLOWLIST table (declared-route authorization) —
        # imported by deterministic name, same pattern as the tables above.
        upload_aliases_table_name = ResourceNames.table_name(
            DynamoDB.UPLOAD_ALIASES_TABLE, self._props.environment, prefix
        )
        # Gateway delegated calls: the run lookup (agents table,
        # GSI3) and the tenant CONFIG row (config table). Deterministic names.
        agents_table_name = ResourceNames.table_name(
            DynamoDB.AGENTS_TABLE, self._props.environment, prefix
        )
        config_table_name = ResourceNames.table_name("config", self._props.environment, prefix)
        # Collections' table, imported by its deterministic name like the tables above. Read
        # only for the access-decision fallback (see ``collection_authz``).
        collections_table_name = ResourceNames.table_name(
            CollectionsService.COLLECTIONS_TABLE, self._props.environment, prefix
        )
        gateway_client_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.agents_client_id(prefix, self._props.environment, "gateway")
        )
        external_gateway_client_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.agents_client_id(prefix, self._props.environment, "external-gateway")
        )

        # API-key HMAC secret + Cognito client allowlist. Both are resolved from
        # SSM rather than passed as props, so this stack gains no cross-stack
        # dependency on AuthStack. The secret's VALUE is deliberately not placed
        # here — only its ARN; the strategy fetches and caches it at runtime.
        api_key_hmac_secret_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_key_hmac_secret_arn(self._props.resource_prefix, self._props.environment),
        )
        cognito_client_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.cognito_user_pool_client_id(
                self._props.resource_prefix, self._props.environment
            ),
        )

        env_vars = {
            "COGNITO_USER_POOL_ID": user_pool_id,
            "COGNITO_REGION": self.region,
            # Cognito access tokens carry no ``aud``, so ``client_id`` is what ties a
            # token to THIS API. Without an allowlist any token minted by the shared
            # user pool is accepted, including one issued to a different app client.
            "COGNITO_ALLOWED_CLIENT_IDS": cognito_client_id,
            "AUTH_TABLE_NAME": self._auth_table.table_name,
            "API_KEYS_TABLE_NAME": self._api_keys_table.table_name,
            "API_KEY_HMAC_SECRET_ARN": api_key_hmac_secret_arn,
            # Per-environment metering switch (api.rate_limiting_enabled). Stated
            # explicitly so a disabled limiter is distinguishable in logs and in
            # the console from an accidentally missing table name.
            "RATE_LIMITING_ENABLED": str(self._props.rate_limiting_enabled).lower(),
            # Resource tables the attribute resolver point-reads for owner/tenant.
            "ASSETS_TABLE_NAME": assets_table_name,
            "PIPELINES_TABLE_NAME": pipelines_table_name,
            # Declared-route authorization: the Connector/UploadAlias entity specs
            # read the Uploads-owned tenant-in-key UPLOAD_TARGET ALLOWLIST rows
            # Deterministic name —
            # the table is owned by UploadsServiceStack.
            "UPLOAD_ALIASES_TABLE": upload_aliases_table_name,
            # Permissions table for the B3.2 metadata-grants read.
            "PERMISSIONS_TABLE_NAME": permissions_table_name,
            # Grants are memoised in the container for at most this long (Errata B,
            # revised); the authorizer clamps it to 60 s.
            "GRANTS_MEMO_TTL_SECONDS": str(ApiGateway.AUTHORIZER_GRANTS_MEMO_TTL_SECONDS),
            "USERS_TABLE_NAME": users_table_name,
            # A collection's access level is computed from Auth's own projection (the
            # collection's row and its ancestors). The authorizer holds no read on the
            # Collections table; without this name every collection-scoped request is
            # denied with ``resource attribute unresolved (resource-table-unconfigured)``.
            "AUTHZ_PROJECTION_TABLE_NAME": self._authz_projection_table.table_name,
            # The one other table the access decision may read: the collection's own row,
            # one ``GetItem``, only while the projection has no row for a collection that
            # was just created.
            CollectionsService.TABLE_ENV_VAR: collections_table_name,
            "ENABLE_CACHING": "true",
            # Signed service identity: a verified
            # caller role must belong to THIS deployment (its media_lake_resource_prefix
            # / media_lake_env tags) and to THIS account.
            "RESOURCE_PREFIX": self._props.resource_prefix,
            "AWS_ACCOUNT_ID": self.account,
            # A caller from ANOTHER account binds only as a connector Worker in a
            # satellite account its tenant onboarded (TENANT#{t} / SATELLITE#… rows).
            "CONFIG_TABLE_NAME": ResourceNames.table_name(
                "config", self._props.environment, self._props.resource_prefix
            ),
            # GatewayClientStrategy: which client ids are gateways, the
            # run lookup and the tenant status.
            "AGENTS_GATEWAY_CLIENTS": Fn.join(
                "",
                [
                    gateway_client_id,
                    "=agents-gateway,",
                    external_gateway_client_id,
                    "=agents-external-gateway",
                ],
            ),
            "AGENTS_TABLE_NAME": agents_table_name,
            "TENANTS_TABLE_NAME": config_table_name,
            # ``pipeline_actor``: who started a run, and a person's teams.
            "EXECUTIONS_TABLE_NAME": executions_table_name,
            "TEAMS_TABLE_NAME": teams_table_name,
            # Service caller proof:
            # the SSM parameter holding the role each bound service must prove,
            # and the services that must send a proof (empty: a call with no
            # proof is still accepted and counted as UnprovenServiceCall).
            "CALLER_PROOF_ROLE_PARAMS": json.dumps(
                {"agents-api": self._agents_api_role_param()}, separators=(",", ":")
            ),
            "CALLER_PROOF_REQUIRED": ",".join(self._props.caller_proof_required),
            # A proven pipeline node's tenant is its pipeline role's tag (section 8).
            "PIPELINE_NODE_ROLE_PREFIX": self._pipeline_role_prefix(),
            # Section 9: the roles a platform-service proof may name.
            "SERVICE_CALLER_ROLE_PREFIX": (
                f"{self._props.resource_prefix}-{self._props.environment}-"
            ),
        }

        if avp_policy_store_id is not None:
            env_vars["ENABLE_AVP_AUTHORIZATION"] = "true"
            env_vars["AVP_POLICY_STORE_ID"] = avp_policy_store_id
        else:
            env_vars["ENABLE_AVP_AUTHORIZATION"] = "false"

        # Shared rate-limit counters. Only wired when metering is enabled; the
        # limiter also treats an absent table name as "disabled" so the two
        # signals cannot disagree.
        if self._props.rate_limiting_enabled:
            env_vars["RATE_LIMIT_TABLE_NAME"] = self._rate_limit_table.table_name

        # The authorizer emits authorization-decision
        # audit events to the shared EventBridge bus. Wire the bus name so the
        # self-contained emitter (audit_emitter.py) can publish; the matching
        # events:PutEvents grant (scoped to this bus) is added below.
        if self._props.event_bus_name:
            env_vars.update(
                event_bus_env(
                    self,
                    resource_prefix=self._props.resource_prefix,
                    environment=self._props.environment,
                    event_bus_name=self._props.event_bus_name,
                )
            )

        authorizer_deps_layer = AuthorizerDepsLayerConstruct.from_ssm_lookup(
            self,
            "AuthorizerDepsLayer",
            environment=self._props.environment,
            resource_prefix=self._props.resource_prefix,
            python_version="3.13",
            architecture="arm64",
        )

        authorizer_lambda = PythonLambdaConstruct(
            self,
            "CustomAuthorizerLambda",
            props=PythonLambdaProps(
                function_name="custom-authorizer",
                entry="backend/src/auth/custom_authorizer",
                environment=self._props.environment,
                metrics_namespace="MediaLake",
                resource_prefix=self._props.resource_prefix,
                description="Custom authorizer for API Gateway with multi-strategy authentication",
                profile=LambdaProfiles.API,
                handler="handler.handler",
                environment_variables=env_vars,
                additional_layers=[authorizer_deps_layer],
                # Pre-warmed, because this function is on the critical path of *every*
                # request to the platform and its cold start was measured dominating
                # them. base-config.json sets 30, the ~30-call burst of a TAMS asset
                # page load — see ``ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY`` for
                # the earlier measurements. Configurable per environment (down to 0,
                # which drops the alias); no reserved concurrency unless configured.
                provisioned_concurrent_executions=(self._props.authorizer_provisioned_concurrency),
                reserved_concurrent_executions=self._props.authorizer_reserved_concurrency,
            ),
        )

        self._custom_authorizer_lambda = authorizer_lambda.function

        self._auth_table.grant_read_write_data(authorizer_lambda.function)
        self._api_keys_table.grant_read_data(authorizer_lambda.function)
        # Read-only on the projection, and only the two reads the access check makes
        # (the resource row, then its path in one batch). No Query, no Scan, no write:
        # the consumer role is the only writer. The authorizer code is switched to read
        # it (``collection_authz``) for a collection's access level.
        # The table ARN alone: ``Table.grant`` would add ``/index/*`` too, and the authorizer
        # reads no index (the tenant index is the erasure worker's).
        iam.Grant.add_to_principal(
            grantee=authorizer_lambda.function,
            actions=["dynamodb:GetItem", "dynamodb:BatchGetItem"],
            resource_arns=[self._authz_projection_table.table_arn],
        )

        # The fallback read for a collection whose projection row has not arrived yet: one
        # strongly consistent ``GetItem`` on the Collections table. No Query, no Scan, no
        # index, no write. (``kms:Decrypt`` on the core key is granted below.)
        iam.Grant.add_to_principal(
            grantee=authorizer_lambda.function,
            actions=["dynamodb:GetItem"],
            resource_arns=[
                f"arn:aws:dynamodb:{self.region}:{self.account}:table/{collections_table_name}"
            ],
        )

        # Atomic conditional ADD is the only rate-table operation the authorizer
        # needs. Avoid grant_read_write_data(), which would also permit reads,
        # deletes, batch writes and item replacement.
        #
        # Granted only when metering is enabled for this environment, so a
        # disabled limiter cannot write counters even if the code were changed to
        # try — the switch is enforced by IAM, not by trust in the handler.
        if self._props.rate_limiting_enabled:
            authorizer_lambda.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["dynamodb:UpdateItem"],
                    resources=[self._rate_limit_table.table_arn],
                )
            )

        # Read the auto-generated API-key HMAC secret. Imported by ARN (resolved
        # from SSM above) so no cross-stack dependency on AuthStack is created.
        # GetSecretValue only, scoped to this one secret.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[api_key_hmac_secret_arn, f"{api_key_hmac_secret_arn}-??????"],
            )
        )

        # Signed service identity. STS verifies
        # the caller's presigned GetCallerIdentity (no permission needed for that);
        # the authorizer then reads the caller ROLE's tags to learn what it may act
        # as — service ids, or a pipeline/connector role's tenant. Read-only and
        # tag-only. Every role in the account rather than a name glob, because
        # CloudFormation-generated role names are not reliably prefixed; the
        # binding itself requires this deployment's media_lake_resource_prefix /
        # media_lake_env tags, so a role of another deployment binds to nothing.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["iam:ListRoleTags"],
                resources=[f"arn:aws:iam::{self.account}:role/*"],
            )
        )
        # The tenant's satellite records, for a Worker calling from a satellite
        # account (caller_binding.resolve_satellite). Query only, base table only.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/"
                    + ResourceNames.table_name(
                        "config", self._props.environment, self._props.resource_prefix
                    )
                ],
            )
        )

        # Least-privilege read of the resource rows the resolver
        # point-reads (owner + true tenant). GetItem ONLY, scoped to the specific
        # assets/pipelines table ARNs — never "*". No index access is
        # needed: the resolver reads the base table by (tenant, resource_id).
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{assets_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{pipelines_table_name}",
                    # Declared-entity ALLOWLIST point reads (Connector/UploadAlias
                    # upload targets) — GetItem only, tenant-in-key, never an index.
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{upload_aliases_table_name}",
                ],
            )
        )

        # GatewayClientStrategy: one Query on the agents table's run
        # index only (never the base table), and the tenant config reads:
        # the tenant CONFIG row and the RESOLVED_PERMISSIONS rows by BatchGet.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                # Section 8: a pipeline role's tenant tag. Section 9: a platform
                # role's MediaLakeServiceCaller tag. Both are {prefix}-{env}-...
                sid="ServiceCallerRoleTags",
                actions=["iam:ListRoleTags"],
                resources=[
                    f"arn:aws:iam::{self.account}:role/"
                    f"{self._props.resource_prefix}-{self._props.environment}-*"
                ],
            )
        )
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="CallerProofRoleParams",
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter"
                    f"{self._agents_api_role_param()}"
                ],
            )
        )
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="GatewayRunLookup",
                actions=["dynamodb:Query"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{agents_table_name}/index/GSI3"
                ],
            )
        )
        # Decided 2026-11-07 (B): the run row names the agent the call is for, so
        # an owner stamps a write origin: agent from the authorizer context. Only
        # the three agent fields (and the keys), never the rest of the run.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="GatewayRunAgent",
                actions=["dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{agents_table_name}"
                ],
                conditions={
                    "ForAllValues:StringEquals": {
                        "dynamodb:Attributes": [
                            "PK",
                            "SK",
                            "agent_id",
                            "agent_version",
                            "session_id",
                            # The pinned deployment (runtimeRoleName): a runtime caller
                            # proof must name that role (service-caller-proof).
                            "stream",
                        ]
                    },
                    "StringEqualsIfExists": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"},
                },
            )
        )
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="GatewayAccessReads",
                actions=["dynamodb:BatchGetItem", "dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{config_table_name}",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{permissions_table_name}",
                ],
            )
        )

        # Schema Service B3.2 — scoped read of the permissions table for the
        # metadata-grants resolution (Query on the base table for the principal's
        # PS_ASSIGNMENT records, GetItem for each permission set's METADATA row).
        # Least privilege: read-only, GetItem/Query only, scoped to the specific
        # permissions table ARN — never "*". No index access needed (the
        # resolver keys on the base-table PK).
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{permissions_table_name}",
                ],
            )
        )

        # ``pipeline_actor``: who a pipeline node's collections call acts as. Two point
        # reads, each limited to the attributes the decision uses: the run's record (its
        # pipeline, its status and who started it) and Teams' per-member row (the
        # person's team ids). GetItem only, base tables, never an index or a scan.
        # The pipeline's run-as is a third point read, of the pipeline's own row, on
        # every such call. It needs no statement here: the resource-row GetItem grant
        # above already covers the pipelines table.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineActorRunRecord",
                actions=["dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{executions_table_name}",
                ],
                conditions={
                    "ForAllValues:StringEquals": {
                        "dynamodb:Attributes": [
                            "PK",
                            "SK",
                            "pipeline_id",
                            "status",
                            "started_by_user_id",
                        ]
                    },
                    "StringEqualsIfExists": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"},
                },
            )
        )
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineActorTeams",
                actions=["dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{teams_table_name}",
                ],
                conditions={
                    "ForAllValues:StringEquals": {"dynamodb:Attributes": ["PK", "SK", "team_ids"]},
                    "StringEqualsIfExists": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"},
                },
            )
        )

        # The member's role (MEMBERSHIP#TENANT#{t} row) — GetItem only, base table.
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{users_table_name}",
                ],
            )
        )

        # The assets + pipelines tables are encrypted with the shared core CMK
        # (asset_service_stack / pipelines_service_stack encrypt with
        # ``SSMPaths.core_kms_key_arn``). ``dynamodb:GetItem`` alone is NOT enough
        # for a CMK-encrypted table — without ``kms:Decrypt`` the point-read fails
        # with AccessDeniedException, the resolver fails CLOSED, and EVERY
        # resource-scoped read (e.g. GET /assets/{id}) is denied 403. Grant
        # decrypt on the core key so the attribute fetch can complete.
        core_kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(prefix, self._props.environment)
        )
        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[core_kms_key_arn],
            )
        )

        if avp_policy_store_id is not None:
            authorizer_lambda.add_to_role_policy(
                iam.PolicyStatement(
                    actions=[
                        "verifiedpermissions:IsAuthorized",
                        "verifiedpermissions:IsAuthorizedWithToken",
                    ],
                    resources=[
                        f"arn:aws:verifiedpermissions::{self.account}:policy-store/{avp_policy_store_id}"
                    ],
                )
            )

        authorizer_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cognito-idp:DescribeUserPool"],
                resources=[
                    f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/{user_pool_id}"
                ],
            )
        )

        # Least-privilege grant so the authorizer can
        # emit authorization-decision audit events onto the shared bus. Scoped to
        # the specific bus ARN — not "*". Only added when a bus name is wired.
        if self._props.event_bus_name:
            authorizer_lambda.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["events:PutEvents"],
                    resources=[
                        f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
                    ],
                )
            )

        # The *qualified* target, not the bare function. ``invocable`` is the ``live``
        # alias whenever provisioned concurrency is configured, and pointing the gateway
        # at the unqualified ARN would keep it invoking ``$LATEST`` — which has no
        # pre-warmed capacity, so the provisioned concurrency above would be billed and
        # never used. Falls back to the function itself if PC is ever switched off.
        authorizer_target = authorizer_lambda.invocable

        if self._props.authorizer_result_ttl_seconds != 0:
            raise ValueError(
                "Custom-authorizer caching must remain disabled: cached policies bypass "
                "API-key revocation, IP allowlists and resource scopes"
            )

        self._custom_authorizer = apigateway.CfnAuthorizer(
            self,
            "TokenAuthorizer",
            rest_api_id=self._api_gateway.rest_api.rest_api_id,
            type="REQUEST",
            authorizer_uri=f"arn:aws:apigateway:{self.region}:lambda:path/2015-03-31/functions/{authorizer_target.function_arn}/invocations",
            # Authorization is the sole credential source for all three disjoint
            # schemes (Bearer, SigV4, ApiKey). ``x-api-key`` is deliberately not
            # accepted, avoiding dual-header precedence and cache-key aliasing.
            # Result caching is disabled so source IP, revocation, permissions
            # and resource scopes are evaluated on every request (as is rate
            # limiting, where the environment enables it).
            identity_source=",".join(
                [
                    "method.request.header.Authorization",
                    "context.httpMethod",
                    "context.path",
                ]
            ),
            authorizer_result_ttl_in_seconds=self._props.authorizer_result_ttl_seconds,
            name=f"{prefix}-{self._props.environment}-request-authorizer",
        )

        # Granted on the same qualified target the gateway invokes. A resource policy on
        # the unqualified function does not authorize an invoke of an alias ARN, so
        # attaching it to the function while pointing the gateway at the alias would
        # deploy cleanly and then 500 on every request.
        authorizer_target.add_permission(
            "ApiGatewayInvoke",
            principal=iam.ServicePrincipal("apigateway.amazonaws.com"),
            source_arn=f"arn:aws:execute-api:{self.region}:{self.account}:{self._api_gateway.rest_api.rest_api_id}/authorizers/{self._custom_authorizer.ref}",
        )
        # NOTE: the /auth/api-keys management Lambda is NOT created
        # here — ApiStack is gateway-only. It lives in AuthApiServiceStack, which
        # imports the api-keys table by deterministic name and attaches to this
        # shared REST API + authorizer via SSM (the standard service-stack
        # pattern). ApiStack owns the api-keys table + its GSIs and forces
        # zero-TTL authorizer decisions so revoke, IP and rate controls are fresh.

    @property
    def api_gateway(self) -> BaseApiGateway:
        """Returns the BaseApiGateway construct."""
        return self._api_gateway
