"""CDK stack for the Platform Console / Service Health Service.

Deploys the ``/platform`` API Lambda backing the platform-administration
"Service Health & Console" area:

- Aggregated health for OpenSearch and the Neptune graph
- Read-only preset diagnostic tools (indexes, doc counts, cluster/storage stats,
  graph summary)
- Free-form OpenSearch (Dev Tools style) and Neptune openCypher consoles

The Lambda runs inside the VPC so it can reach the VPC-private OpenSearch domain
and the Neptune graph cluster (port 8182). It reuses the DataPlane-owned
``PlatformConsoleRole`` as its execution role — that role is FGAC-mapped to the
broad read-only ``console`` OpenSearch category and granted read-only Neptune
Analytics access. Mutating commands are disabled by default (the role has no
write permissions); enabling them requires widening IAM/FGAC and setting
``PLATFORM_CONSOLE_ALLOW_MUTATIONS=true``.

"""

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_ssm as ssm

from constants import (
    ApiGateway,
    ColdTier,
    LambdaLayers,
    NeptuneGraph,
    PlatformConsole,
    PlatformCost,
    PlatformObservability,
    ResourceNames,
    SSMPaths,
)
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.layer_lookup import LayerLookupConstruct
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.compute.service_caller_tags import SERVICE_CALLER_TAG
from constructs.core import core_vpc_subnet_attributes
from constructs.core.managed_queue import import_observability
from constructs.core.role_import import import_same_account_role
from constructs.data.cost_analytics import CostAnalytics, CostAnalyticsProps
from constructs.data.platform_dlq_events_table import PlatformDlqEventsTable
from constructs.data.platform_health_snapshot_table import PlatformHealthSnapshotTable
from constructs.edge.rest_api import BaseApiGateway

#: The tenant the post-deploy check signs its calls with; the role is pinned to it.
#: Equal to ``DEFAULT_TENANT_ID`` in ``scripts/post-deploy-health-check.py``.
POST_DEPLOY_CHECK_TENANT_ID = "deploy-health-check"


@dataclass
class PlatformConsoleServiceStackProps:
    """Properties for PlatformConsoleServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PlatformConsoleServiceStack(Stack):
    """Platform Console / Service Health stack — owns the ``/platform`` API."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PlatformConsoleServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        resource_prefix = props.resource_prefix
        environment = props.environment

        # ── Conformed cross-domain cost views ─────────────────────────
        # The one place allowed to look across every domain's cost data, and
        # it looks only at PUBLISHED Iceberg namespaces — never at another
        # domain's operational store. Read-only, materialises nothing, so the
        # query is the merge and removing this later is a database drop.
        #
        # Owned by platform_console because this is internal observation. If
        # tenant-facing chargeback lands, move it to its own analytics domain:
        # that becomes a product surface with its own permissions model and
        # should not live inside the ops console.
        cold_table_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self, ColdTier.SSMPaths.table_bucket_arn(resource_prefix, environment)
        )
        agents_cost_namespace = ColdTier.namespace(resource_prefix, environment, "agents", "cost")
        self._cost_analytics = CostAnalytics(
            self,
            "CostAnalytics",
            props=CostAnalyticsProps(
                environment=environment,
                resource_prefix=resource_prefix,
                # Each participating domain publishes into its own namespace.
                # A domain missing from this list is silently absent from every
                # cross-domain total, so it is listed explicitly rather than
                # discovered.
                publisher_databases=[agents_cost_namespace],
                # Federated S3 Tables catalog. Load-bearing for the reader role's
                # Glue ARNs — see CostAnalytics._create_reader_role.
                catalog_id=ColdTier.catalog_id(resource_prefix, environment),
                table_bucket_arn=cold_table_bucket_arn,
            ),
        )

        # ── SSM lookups ──────────────────────────────────────────────
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(resource_prefix, environment)
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(resource_prefix, environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        )

        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )

        # The console only reads, so it queries the read endpoint (the reader
        # endpoint when the sizing routes reads there).
        neptune_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, NeptuneGraph.SSMPaths.read_endpoint(resource_prefix, environment)
        )
        neptune_port = ssm.StringParameter.value_for_string_parameter(
            self, NeptuneGraph.SSMPaths.port(resource_prefix, environment)
        )

        # The S3 Vectors bucket backing the ``vec-s3-*`` indexes, published by
        # ``constructs/data/s3_vector_store.py`` at deploy time. Read from SSM rather
        # than reconstructed from a naming rule so the console addresses the bucket the
        # deployment actually created, and passed to the Lambda as configuration so the
        # console can never take a bucket name from a caller.
        s3_vector_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.s3_vector_bucket_name(resource_prefix, environment)
        )
        s3_vector_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.s3_vector_bucket_arn(resource_prefix, environment)
        )
        self._s3_vector_bucket_arn = s3_vector_bucket_arn

        # Console execution role — FGAC-mapped to the read-only ``console``
        # OpenSearch category and granted read-only Neptune access
        # by DataPlaneStack. Imported mutable so we can add the EventBridge
        # PutEvents permission needed for command auditing.
        console_role_arn = ssm.StringParameter.value_for_string_parameter(
            self, PlatformConsole.SSMPaths.console_role_arn(resource_prefix, environment)
        )
        console_role = import_same_account_role(
            self, "PlatformConsoleRole", console_role_arn, mutable=True
        )
        console_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:{self.partition}:events:{self.region}:{self.account}:"
                    f"event-bus/{props.event_bus_name}"
                ],
            )
        )

        # ── Reconstruct VPC + Lambda SG ──────────────────────────────
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=resource_prefix, environment=environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)

        # ── Layer lookups (shared client layers; no domain layer) ─────
        neptune_client_layer = LayerLookupConstruct.from_config(
            scope=self,
            construct_id="NeptuneClientLayer",
            layer_name="neptune-client",
            environment=environment,
            resource_prefix=resource_prefix,
        )
        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self, "OsClientLayer", environment=environment, resource_prefix=resource_prefix
        )

        # ── Shared API Gateway ───────────────────────────────────────
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=resource_prefix,
            environment=environment,
            deploy_time=True,
        )

        # ── LambdaFactory ────────────────────────────────────────────
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

        # One lookup for the whole stack. Both Lambdas here run the same domain
        # code, and a second lookup collides on the construct id.
        domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            # Underscore: the layer name must match the directory under
            # ``backend/src``, because the build derives one from the other.
            domain_name="platform_ops",
            resource_prefix=resource_prefix,
            environment=environment,
        )

        # ── Platform Console API Lambda ──────────────────────────────
        self._api_fn = factory.api_function(
            "PlatformConsoleApiFn",
            entry="backend/src/platform_ops/api",
            handler="handler.handler",
            resource_path=PlatformConsole.RESOURCE_PATH,
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Platform Console API — service health, presets, and read-only consoles",
            layers_extra=[neptune_client_layer, opensearch_layer],
            execution_role=console_role,
            vpc=True,
            # The observability reads fan out across threads — parallel
            # GetMetricData batches, per-stack DescribeStackEvents, per-domain
            # pending counts, per-queue depth reads — and Lambda allocates CPU
            # with memory, so on the light API profile's fraction of a vCPU the
            # fan-out ran nearly serially and the timeline took tens of seconds.
            profile=LambdaProfiles.API_PARALLEL,
            environment_variables={
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                NeptuneGraph.ENV_ENDPOINT: neptune_endpoint,
                NeptuneGraph.ENV_PORT: neptune_port,
                # The S3 Vectors console addresses this bucket and only this bucket.
                # The IAM grant below is scoped to the same ARN, so a caller cannot
                # reach another bucket even if this value were wrong.
                "S3_VECTOR_BUCKET_NAME": s3_vector_bucket_name,
                # Mutations are disabled by default (read-only execution role).
                PlatformConsole.ENV_ALLOW_MUTATIONS: "false",
                # The failed-message inbox reads and acts on this table.
                "DLQ_EVENTS_TABLE": ResourceNames.table_name(
                    PlatformObservability.DLQ_EVENTS_TABLE, environment, resource_prefix
                ),
                # The cross-container cache for composed payloads. The read path treats
                # this as optional and degrades to composing per request without it, so
                # the cache can never be what takes the page down.
                PlatformObservability.ENV_HEALTH_SNAPSHOT_TABLE: ResourceNames.table_name(
                    PlatformObservability.HEALTH_SNAPSHOT_TABLE, environment, resource_prefix
                ),
                # ── Observability read path ──────────────────────────
                # The domain list travels as configuration so the backend never
                # holds a second copy of it.
                #
                # OBSERVABLE_DOMAIN_NAMES, not DOMAIN_LAYER_NAMES: the layer list
                # covers only domains that ship a Python layer, so deriving from it
                # silently omitted the Node.js `models` domain and everything it owns
                # — its API, its queues and its async-jobs DLQ were absent from the
                # health page, which read as healthy because nothing reported on them.
                PlatformObservability.ENV_DOMAINS: ",".join(LambdaLayers.OBSERVABLE_DOMAIN_NAMES),
                PlatformObservability.ENV_RESOURCE_PREFIX: resource_prefix,
                # Must match the ``ApiName`` dimension AWS/ApiGateway publishes,
                # which is the REST API's name as BaseApiGateway creates it.
                PlatformObservability.ENV_REST_API_NAME: f"{resource_prefix}-{environment}-api",
                PlatformObservability.ENV_API_BASE_URL: (
                    f"https://{rest_api.rest_api_id}.execute-api.{self.region}."
                    f"{self.url_suffix}/{ApiGateway.DEFAULT_STAGE_NAME}"
                ),
                # Only the domains whose REST path is not their domain name travel
                # here; the self-test defaults to the domain name for the rest.
                PlatformObservability.ENV_DOMAIN_API_PATHS: ",".join(
                    f"{domain}={path}"
                    for domain, path in sorted(PlatformObservability.DOMAIN_API_PATHS.items())
                ),
                # Domain tag values that are build plumbing, not services; the
                # composer neither queries nor draws them.
                "OBSERVABILITY_EXCLUDED_DOMAINS": PlatformObservability.DOMAIN_UNATTRIBUTED,
                # ── Cross-domain cost reads ──────────────────────────
                # The same publisher list the conformed saved query is generated
                # from, so the API and the saved query cannot disagree about which
                # namespaces count as spend.
                **self._cost_analytics.reader_environment(
                    databases=self._cost_analytics.publisher_databases,
                    table=ColdTier.COST_FACTS_TABLE,
                ),
                # Must match what the reconciler publishes, or the drift read finds
                # no metric — the same trap the alarms hit.
                "COST_METRIC_NAMESPACE": PlatformCost.METRIC_NAMESPACE,
                "COST_RECONCILER_SERVICE": PlatformCost.FUNCTION_NAME,
                # Target of the on-demand "run reconciliation now" action. Built
                # from the same {prefix}-{environment}-{suffix} rule the factory
                # applies to the reconciler below, rather than referencing the
                # function object — the reconciler is declared AFTER this API, and
                # a forward reference would only reorder the file to no benefit.
                "COST_RECONCILER_FUNCTION": (
                    f"{resource_prefix}-{environment}-{PlatformCost.FUNCTION_NAME}"
                ),
            },
            domain_layer=domain_layer,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                # Provided by the domain layer at /opt/python, so packaging them in
                # the function ZIP as well would shadow the layer with a stale copy.
                "domain/**",
                "infra/**",
            ],
        )

        self._grant_inbox_permissions()
        self._grant_observability_read_permissions()
        self._grant_s3_vectors_read_permissions()
        # The /platform/cost routes run on this role, not on the reader role the
        # reconciler uses, so they need the same read grants — applied from one
        # definition rather than hand-copied, because the federated Glue ARN shape
        # is easy to get subtly wrong and fails as TABLE_NOT_FOUND.
        self._cost_analytics.grant_cost_read(console_role)

        # ── Cost reconciliation ──────────────────────────────────────
        self._create_cost_reconciler(factory, domain_layer)

        # ── Post-deploy health check identity ────────────────────────
        self._create_post_deploy_check_role(props)

        # ── API Gateway deployment ───────────────────────────────────
        self._create_api_deployment()

    # -----------------------------------------------------------------
    # Post-deploy health check
    # -----------------------------------------------------------------

    def _create_post_deploy_check_role(self, props: PlatformConsoleServiceStackProps) -> None:
        """The role ``scripts/post-deploy-health-check.py`` signs its self-tests as.

        The authorizer identifies a service caller from its SIGNED identity (a
        presigned ``sts:GetCallerIdentity``) and binds the verified role by its
        ``medialake:service-ids`` tag — this stack's roles carry
        ``platform-observability``. An operator's own deploy credentials bind to
        nothing, so the script assumes this role first. Assumable by principals of
        this account that may ``sts:AssumeRole`` it (the deploying operator); it
        holds no permission beyond calling the self-test route.

        The caller proof (``X-ML-Caller-Proof``, required of every service by
        default) accepts a role only by its ``MediaLakeServiceCaller`` tag, and the
        Lambda-role aspect does not reach this role. The tag names only
        ``platform-observability``, so ``TenantId`` must match the call's tenant and
        the role cannot act as any other service.
        """
        role = iam.Role(
            self,
            "PostDeployCheckRole",
            role_name=f"{props.resource_prefix}-{props.environment}-post-deploy-check",
            assumed_by=iam.AccountRootPrincipal(),
            description=(
                "Signs scripts/post-deploy-health-check.py's platform self-test calls "
                "as platform-observability"
            ),
            max_session_duration=Duration.hours(1),
        )
        Tags.of(role).add(SERVICE_CALLER_TAG, "platform-observability")
        Tags.of(role).add("TenantId", POST_DEPLOY_CHECK_TENANT_ID)
        role.add_to_policy(
            iam.PolicyStatement(
                sid="InvokePlatformSelfTests",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:{self.partition}:execute-api:{self.region}:{self.account}:"
                    "*/*/POST/platform/observability/selftest/*"
                ],
            )
        )

    # -----------------------------------------------------------------
    # Cost reconciliation
    # -----------------------------------------------------------------

    def _create_cost_reconciler(
        self,
        factory: LambdaFactory,
        domain_layer: lambda_.ILayerVersion,
    ) -> None:
        """Daily comparison of computed spend against the AWS bill, plus alarms.

        Runs on the ``CostAnalytics`` reader role, which is the point: that role is
        built to read every publisher namespace and write nothing, so the
        reconciler physically cannot alter the cost data it is checking. A drift
        detector that could edit its own evidence would be worthless.

        Sums the same publisher list the conformed saved query unions, applying the
        same ``(fact_id, dimension)`` deduplication, so the two surfaces cannot
        answer "what did we spend" differently.
        """
        props = self._props
        resource_prefix = props.resource_prefix
        environment = props.environment

        observability = import_observability(
            self,
            resource_prefix=resource_prefix,
            environment=environment,
        )

        reconciler = factory.worker_function(
            "CostReconciler",
            # Bare suffix: the factory applies the {prefix}-{environment}- prefix,
            # so passing the full name here yields <prefix>-<environment>-<prefix>-<environment>-...
            # Also the value Powertools publishes as the ``service`` dimension,
            # which both alarms below must match exactly.
            function_name=PlatformCost.FUNCTION_NAME,
            # BACKGROUND, not API: an Athena query plus a Cost Explorer call is
            # minutes of mostly-waiting, and nothing is on a request path.
            profile=LambdaProfiles.BACKGROUND,
            entry="backend/src/platform_ops",
            handler="workers.cost_reconciler.handler.handler",
            description=(
                "Reconciles computed cost facts against AWS-billed spend for a "
                "settled window and publishes the drift"
            ),
            execution_role=self._cost_analytics.reader_role,
            environment_variables={
                **self._cost_analytics.reader_environment(
                    # The construct's own publisher list, so the reconciler sums
                    # exactly what the conformed saved query unions.
                    databases=self._cost_analytics.publisher_databases,
                    table=ColdTier.COST_FACTS_TABLE,
                ),
                # Set explicitly, and the same constant the alarms below watch.
                # The factory would otherwise inject the account-wide default, and
                # an alarm pointed at a namespace nothing writes can never fire —
                # which looks exactly like "no drift".
                "POWERTOOLS_METRICS_NAMESPACE": PlatformCost.METRIC_NAMESPACE,
                # Policy, not code: an account's settlement behaviour and an
                # operator's tolerance for noise are deployment facts.
                "COST_SETTLEMENT_DAYS": str(PlatformCost.SETTLEMENT_DAYS),
                "COST_DRIFT_TOLERANCE": PlatformCost.DRIFT_TOLERANCE,
                "COST_WINDOW_DAYS": str(PlatformCost.WINDOW_DAYS),
                "BILLED_SERVICE": PlatformCost.BILLED_SERVICE,
                # Optional. Without it the billed figure is the whole account's
                # spend and the reconciler narrows what it alarms on; activating
                # the tag is an account action, not a deploy.
                "COST_ALLOCATION_TAG": PlatformCost.COST_ALLOCATION_TAG,
            },
            domain_layer=domain_layer,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "api/**",
                # Provided by the domain layer at /opt/python.
                "domain/**",
                "infra/**",
            ],
        )

        # Every SCHEDULE_INTERVAL_HOURS, anchored on SCHEDULE_HOUR_UTC. An
        # explicit hour list rather than a rate() so the times are deterministic
        # and do not drift with each deployment.
        _reconcile_hours = ",".join(
            str((PlatformCost.SCHEDULE_HOUR_UTC + offset) % 24)
            for offset in range(0, 24, PlatformCost.SCHEDULE_INTERVAL_HOURS)
        )
        events.Rule(
            self,
            "CostReconcilerSchedule",
            rule_name=f"{resource_prefix}-{environment}-cost-reconciler",
            description=(
                "Cost reconciliation over the most recently settled window, every "
                f"{PlatformCost.SCHEDULE_INTERVAL_HOURS}h"
            ),
            schedule=events.Schedule.cron(
                minute="0", hour=_reconcile_hours, day="*", month="*", year="*"
            ),
            targets=[events_targets.LambdaFunction(reconciler.function)],
        )

        # The API's "run reconciliation now" action invokes this function. Granted
        # here, where the reconciler exists, and narrowed to invoke only it — the
        # API gets no general lambda:InvokeFunction.
        reconciler.function.grant_invoke(self._api_fn.function)

        namespace = PlatformCost.METRIC_NAMESPACE
        # Powertools attaches ``service`` as a default dimension, and a CloudWatch
        # alarm matches an EXACT dimension set — a dimensionless alarm never
        # receives a dimensioned datapoint. Both alarms therefore name it, and the
        # handler deliberately keeps Service/Scope OFF these three metrics so the
        # set stays this one pair. Observed live: without this the metrics existed
        # and both alarms sat in INSUFFICIENT_DATA.
        alarm_dimensions = {"service": PlatformCost.FUNCTION_NAME}

        # Drift beyond tolerance, in the direction the reconciler judged
        # actionable. The scope asymmetry is already applied upstream, so this
        # alarm does not have to know whether a cost allocation tag exists.
        drift_alarm = cloudwatch.Alarm(
            self,
            "CostDriftAlarm",
            alarm_name=f"{resource_prefix}-{environment}-cost-drift",
            alarm_description=(
                "Computed cost facts disagree with the AWS bill beyond tolerance. "
                "Either a rate is wrong or facts are missing; the reconciler's log "
                "reports which side and how many facts were unpriced."
            ),
            metric=cloudwatch.Metric(
                namespace=namespace,
                metric_name="ActionableDrift",
                dimensions_map=alarm_dimensions,
                statistic="Maximum",
                period=Duration.hours(PlatformCost.ALARM_PERIOD_HOURS),
            ),
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=PlatformCost.DRIFT_EVALUATION_PERIODS,
            # A day with no run is NOT breaching here: that is the staleness
            # alarm's job below, and folding the two together would make one
            # alarm mean two things with two different fixes.
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        drift_alarm.add_alarm_action(cw_actions.SnsAction(observability.alarm_topic))

        # The reconciler going silent is the failure mode that hides every other
        # one: no runs means no drift datapoints, and an absent metric reads as
        # health. ReconciliationRuns is emitted before anything in the handler can
        # fail, so its absence means the schedule or the function is broken —
        # which is why BREACHING is correct here and NOT_BREACHING is correct
        # above.
        staleness_alarm = cloudwatch.Alarm(
            self,
            "CostReconcilerStaleAlarm",
            alarm_name=f"{resource_prefix}-{environment}-cost-reconciler-stale",
            alarm_description=(
                "The cost reconciler has not run. No drift can be detected while "
                "this is alarming, so treat it as loss of cost verification."
            ),
            metric=cloudwatch.Metric(
                namespace=namespace,
                metric_name="ReconciliationRuns",
                dimensions_map=alarm_dimensions,
                statistic="Sum",
                period=Duration.hours(PlatformCost.STALENESS_PERIOD_HOURS),
            ),
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            # Every one of the eight 6-hour periods must breach, so a single run
            # anywhere in the last 48 hours holds this off. A daily schedule leaves
            # three of every four periods empty, and those count as breaching —
            # which is exactly why datapoints_to_alarm must equal
            # evaluation_periods rather than being left at its default of 1.
            evaluation_periods=PlatformCost.STALENESS_EVALUATION_PERIODS,
            datapoints_to_alarm=PlatformCost.STALENESS_EVALUATION_PERIODS,
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
        )
        staleness_alarm.add_alarm_action(cw_actions.SnsAction(observability.alarm_topic))

        self._cost_reconciler = reconciler

    # -----------------------------------------------------------------
    # Failed-message inbox permissions
    # -----------------------------------------------------------------

    def _grant_inbox_permissions(self) -> None:
        """Widen the console role for the failed-message inbox.

        This role is provisioned read-only elsewhere (DataPlaneStack builds it for
        OpenSearch and Neptune reads), which was correct while ``/platform`` was only
        a diagnostic console. The inbox genuinely mutates: it transitions stored items
        and sends payloads back onto live queues, so the two capabilities are granted
        here rather than pretending the role is still read-only.

        Deliberately *not* gated behind ``PLATFORM_CONSOLE_ALLOW_MUTATIONS``. That
        flag exists so a console operator cannot accidentally run a destructive
        OpenSearch or Neptune command; replay and discard are the inbox's entire
        purpose, and an inbox that could only ever look at failures would be a
        strictly worse version of the CloudWatch console it replaces. The real gate on
        these actions is the ``platform.observability:replay`` /
        ``:discard`` scopes, which are separately grantable.
        """
        props = self._props
        function = self._api_fn.function

        events_table = PlatformDlqEventsTable.from_ssm_lookup(
            self,
            "DlqEventsTableRef",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )
        events_table.grant_read_write_data(function)

        # The composed-payload cache. Read *and* write, because it is a read-through
        # cache: the request that finds it stale is the request that refreshes it. That
        # is deliberately not a scheduled writer — a 60-second precompute of this
        # payload measured ~$600/month in GetMetricData charges billed whether or not
        # anyone is looking, which is the trade already rejected.
        snapshot_table = PlatformHealthSnapshotTable.from_ssm_lookup(
            self,
            "HealthSnapshotTableRef",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )
        snapshot_table.grant_read_write_data(function)

        # Replay sends a stored payload to the queue recorded on the item. Wildcarded
        # across this deployment's queues because the target is data, not
        # configuration — the inbox learns it from the item at request time, so there
        # is no synth-time set of queues to enumerate. Prefix-scoped, so the blast
        # radius is this deployment's own queues.
        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReplayToManagedQueues",
                actions=["sqs:SendMessage", "sqs:GetQueueAttributes"],
                resources=[
                    f"arn:aws:sqs:{self.region}:{self.account}:"
                    f"{props.resource_prefix}-{props.environment}-*"
                ],
            )
        )

    # -----------------------------------------------------------------
    # Observability read path permissions
    # -----------------------------------------------------------------

    def _grant_observability_read_permissions(self) -> None:
        """Grant the reads the health composer, markers and self-test need.

        Every statement here is read-only. That is why they sit on the same role
        and the same function as the console rather than on a second Lambda: the
        plan's least-privilege concern was about not widening this role with new
        *write* authority, and an earlier change already crossed that line for the inbox
        (DynamoDB read/write plus ``sqs:SendMessage``). Splitting the function to
        separate a set of read-only grants would add a second API Gateway
        integration on the same ``/platform`` root and a second cold start, and buy
        no privilege reduction that matters.

        Two statements are unavoidably wildcarded on resource, and both are worth
        stating plainly rather than burying:

        * ``cloudwatch:GetMetricData`` has **no resource-level permission** in IAM —
          AWS scopes it by API only. The existing precedent is
          ``connector_service_stack.py``. Metric data is not customer content and the
          call cannot mutate anything, so the exposure is knowledge of metric names.
        * ``tag:GetResources`` is likewise account-wide by design; it is the
          discovery mechanism, and the composer filters the result by the
          ``{prefix}-{env}-`` name prefix so another deployment's queues are ignored
          in code even though they are visible to the call.

        Everything that *can* be scoped is: SQS and CloudFormation to this
        deployment's prefix, and ``execute-api`` to ``*/health`` only — so this role
        cannot be turned into a general-purpose proxy for the rest of the API by
        changing a path string in the self-test.
        """
        props = self._props
        function = self._api_fn.function

        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadPlatformMetrics",
                actions=[
                    "cloudwatch:GetMetricData",
                    "cloudwatch:DescribeAlarms",
                    "cloudwatch:DescribeAlarmHistory",
                ],
                resources=["*"],
            )
        )

        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DiscoverManagedQueues",
                actions=["tag:GetResources"],
                resources=["*"],
            )
        )

        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadManagedQueueDepths",
                actions=["sqs:GetQueueAttributes", "sqs:ListQueueTags"],
                resources=[
                    f"arn:{self.partition}:sqs:{self.region}:{self.account}:"
                    f"{props.resource_prefix}-{props.environment}-*"
                ],
            )
        )

        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadDeploymentHistory",
                actions=["cloudformation:DescribeStackEvents"],
                resources=[
                    f"arn:{self.partition}:cloudformation:{self.region}:{self.account}:"
                    f"stack/{props.resource_prefix}-{props.environment}-*/*"
                ],
            )
        )

        # ListStacks cannot be resource-scoped either (it is the call that
        # discovers which stacks exist), so it is separated from the scoped
        # DescribeStackEvents above rather than dragging that statement to "*".
        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListDeploymentStacks",
                actions=["cloudformation:ListStacks"],
                resources=["*"],
            )
        )

        # The operator-triggered self-test calls this deployment's own
        # ``GET /{domain}/health`` with SigV4. Scoped to the health path so it
        # cannot become a signed proxy for any other route.
        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="InvokeDomainSelfTests",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:{self.partition}:execute-api:{self.region}:{self.account}:*/*/GET/*/health"
                ],
            )
        )

    # -----------------------------------------------------------------
    # S3 Vectors console permissions
    # -----------------------------------------------------------------

    def _grant_s3_vectors_read_permissions(self) -> None:
        """Grant the S3 Vectors console its reads — and only reads.

        Every action here is a GET/List/Query. The mutating half of the S3 Vectors
        API (``PutVectors``, ``DeleteVectors``, ``CreateIndex``, ``DeleteIndex``,
        ``DeleteVectorBucket``) is deliberately absent, which is what makes the
        console's read-only claim structural rather than a runtime flag: the service
        code contains no mutating call, and this role could not perform one if it did.
        That is a stronger guarantee than the OpenSearch and Neptune consoles get,
        because those forward arbitrary commands and can only gate them in code.

        Scoped to this deployment's vector bucket and the indexes inside it. The
        bucket ARN comes from the same SSM parameter the Lambda's
        ``S3_VECTOR_BUCKET_NAME`` does, so the name the console addresses and the ARN
        it is permitted on cannot drift apart. ``ListVectorBuckets`` is NOT granted:
        the console has exactly one bucket by configuration and does not need to
        discover others, so withholding it removes account-wide enumeration.
        """
        function = self._api_fn.function
        bucket_arn = self._s3_vector_bucket_arn

        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadS3VectorsBucketAndIndexes",
                actions=[
                    "s3vectors:GetVectorBucket",
                    "s3vectors:ListIndexes",
                    "s3vectors:GetIndex",
                    "s3vectors:ListVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:QueryVectors",
                ],
                # The bucket itself and every index within it. Index-level ARNs are
                # children of the bucket ARN, so both are named rather than relying on
                # the bucket ARN alone to cover index-scoped actions.
                resources=[bucket_arn, f"{bucket_arn}/index/*"],
            )
        )

    # -----------------------------------------------------------------
    # API Gateway deployment
    # -----------------------------------------------------------------

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="PlatformConsoleServiceStack",
            depends_on=[self._api_fn],
        )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def api_fn(self):
        """The Platform Console API Lambda construct."""
        return self._api_fn
