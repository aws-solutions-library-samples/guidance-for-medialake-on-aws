"""ReviewServiceStack — owns the ``/reviews`` API and the review async workers.

Infrastructure substrate. Fully self-contained: shared
resources (VPC, KMS, API Gateway, OpenSearch endpoint + reviews category role,
reviews table name + stream ARN, event bus) are looked up from SSM — no
cross-domain stack dependency (AGENTS.md CDK rule 4). The reviews table itself
and the OpenSearch ``reviews`` category live in DataPlaneStack.

Five Lambdas (spine): ``reviews-api`` (API profile, all routes)
and three BACKGROUND workers — ``reviews-events`` (SQS fed by EventBridge rules
for asset-deletion + ``AgentHumanReviewNeeded``), ``reviews-scheduled`` (sole
EventBridge Scheduler target for timeout + SLA-breach fires), and
``reviews-indexer`` (DynamoDB Streams ESM → OpenSearch projection, SUP-1). The
fifth Lambda (the ``human-review`` pipeline node) is packaged separately under
``extensions/nodes`` and is out of scope here.

Handlers are minimal placeholders in this ticket; business logic lands in
IMPL-2..5. The wiring compiles and ``cdk synth`` passes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_ssm as ssm

from config.limits import DeploymentLimits
from constants import DynamoDB, EnvVars, ResourceNames, ReviewService, SSMPaths
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    core_vpc_subnet_attributes,
    import_observability,
)
from constructs.core.role_import import import_same_account_role
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.edge.rest_api import BaseApiGateway

# Bundling exclusions for the API Lambda: the domain-reviews layer already ships
# ``domain/`` + ``infra/`` (AGENTS.md CDK rule 10), so they are excluded from the
# function bundle. Workers keep ``infra/`` out of the bundle too (they import it
# from the layer) but the events/scheduled/indexer entry dirs carry no domain/.
_API_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]
_WORKER_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]


@dataclass
class ReviewServiceStackProps:
    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Count limits from the deployment config; see config.limits.
    limits: DeploymentLimits = field(default_factory=DeploymentLimits)


class ReviewServiceStack(Stack):
    """Review Service stack — ``/reviews`` API + async workers."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ReviewServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        resource_prefix = props.resource_prefix
        environment = props.environment

        # Shared by every managed queue in this stack, so the dead-letter alarms all
        # land on the one platform topic. Imported from SSM rather than passed from
        # CoreStack to avoid making CoreStack a build-time dependency of every
        # service stack.
        observability = import_observability(
            self,
            resource_prefix=resource_prefix,
            environment=environment,
        )

        # ── SSM lookups (shared infra) ───────────────────────────────
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )
        reviews_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                resource_prefix, environment, OsConst.CATEGORY_REVIEWS
            ),
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(resource_prefix, environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        )
        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_authorizer_id(resource_prefix, environment)
        )
        reviews_table_name = ssm.StringParameter.value_for_string_parameter(
            self, ReviewService.SSMPaths.table_name(resource_prefix, environment)
        )
        reviews_table_arn = ssm.StringParameter.value_for_string_parameter(
            self, ReviewService.SSMPaths.table_arn(resource_prefix, environment)
        )
        reviews_stream_arn = ssm.StringParameter.value_for_string_parameter(
            self, ReviewService.SSMPaths.table_stream_arn(resource_prefix, environment)
        )

        # ── Resource reconstruction ──────────────────────────────────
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

        # The shared reviews category role (FGAC-mapped to reviews-*) is the
        # execution role for the projection-reading API Lambda and the indexer.
        reviews_os_role = import_same_account_role(self, "ReviewsOsRole", reviews_role_arn)

        # Import by ARN only (CDK forbids passing both tableArn and tableName);
        # the ARN carries the name for grants. The stream ARN + GSI names enable
        # the DynamoDB Streams ESM and index-scoped grants. REVIEWS_TABLE_NAME is
        # passed to Lambdas separately from the SSM-resolved name.
        reviews_table = dynamodb.Table.from_table_attributes(
            self,
            "ReviewsTable",
            table_arn=reviews_table_arn,
            table_stream_arn=reviews_stream_arn,
            global_indexes=[ReviewService.GSI_ASSIGNEE, ReviewService.GSI_ASSET],
        )

        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=resource_prefix,
            environment=environment,
            deploy_time=True,
        )

        reviews_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="reviews",
            resource_prefix=resource_prefix,
            environment=environment,
        )
        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=environment,
            resource_prefix=resource_prefix,
        )

        # ── EventBridge Scheduler target role ──────────────────
        # The per-review timeout / SLA-breach schedules (minted at runtime by
        # reviews-api) target reviews-scheduled. EventBridge Scheduler assumes
        # this role to invoke the worker; reviews-api is granted iam:PassRole on
        # it (scoped below). Kept in CDK (deterministic name) so reviews-api can
        # reference the ARN via env var without a runtime role-creation dance.
        scheduler_target_role = iam.Role(
            self,
            "ReviewsSchedulerTargetRole",
            role_name=f"{resource_prefix}-{environment}-reviews-scheduler-target",
            assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com"),
            description="EventBridge Scheduler role to invoke reviews-scheduled (timeout/SLA fires)",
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

        common_env = {
            # The subject cap is validated wherever a review is parsed, so every
            # Reviews Lambda carries it.
            **self._props.limits.reviews_env(),
            "REVIEWS_TABLE_NAME": reviews_table_name,
            "REVIEWS_INDEX": OsConst.INDEX_REVIEWS,
            # Schedule names are {RESOURCE_PREFIX}-{ENVIRONMENT}-reviews-{kind}-{id}
            # (schema-service precedent). Both are REQUIRED by the adapter with no
            # fallback: an unprefixed schedule name collides across environments
            # sharing an account AND escapes every prefix-scoped teardown sweep,
            # which is exactly how per-review schedules outlived their deployment.
            "RESOURCE_PREFIX": resource_prefix,
            "ENVIRONMENT": environment,
        }
        # Assets table — owner-facts resolution (self-review prevention,
        # owner resubmit). Deterministic-name import (api_stack
        # precedent): no cross-stack CFN dependency, GetItem-only least privilege.
        assets_table_name = ResourceNames.table_name(
            DynamoDB.ASSETS_TABLE, environment, resource_prefix
        )
        asset_env = {"ASSET_TABLE_NAME": assets_table_name}
        opensearch_env = {
            "OPENSEARCH_ENDPOINT": opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
        }

        # ── reviews-indexer worker (DynamoDB Streams ESM) ─────────────
        # The table is the projection's source of truth. Filtered
        # to review METADATA rows on INSERT/MODIFY (child rows never match), with
        # bisect-on-error + a DLQ and partial-batch reporting. NO ingest/retry SQS
        # queues — NewImage carries the full item into the ESM.
        indexer_dlq = ManagedDeadLetterQueue(
            self,
            "ReviewsIndexer",
            ManagedDeadLetterQueueProps(
                name="reviews-indexer",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="reviews",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        indexer_fn = factory.worker_function(
            "ReviewsIndexerFn",
            function_name="reviews-indexer",
            entry="backend/src/reviews/workers/reviews_indexer",
            execution_role=reviews_os_role,
            domain_layer=reviews_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            environment_variables={**common_env, **opensearch_env},
            description="Reviews search indexer — DynamoDB Streams to OpenSearch reviews-0001",
            exclude=_WORKER_EXCLUDE,
        )
        indexer_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                reviews_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(indexer_dlq),
                filters=[
                    # DynamoDB stream records expose the key map as ``Keys``
                    # (capitalized); Lambda filter field names are case-sensitive.
                    # Match review METADATA rows on INSERT/MODIFY only — annotation
                    # and comment child rows are filtered out structurally.
                    lambda_.FilterCriteria.filter(
                        {
                            "dynamodb": {
                                "Keys": {"SK": {"S": lambda_.FilterRule.is_equal("METADATA")}}
                            },
                            "eventName": lambda_.FilterRule.is_equal("INSERT"),
                        }
                    ),
                    lambda_.FilterCriteria.filter(
                        {
                            "dynamodb": {
                                "Keys": {"SK": {"S": lambda_.FilterRule.is_equal("METADATA")}}
                            },
                            "eventName": lambda_.FilterRule.is_equal("MODIFY"),
                        }
                    ),
                ],
            )
        )

        # ── reviews-events worker (SQS ← EventBridge rules) ───────────
        # Fed by asset-deletion detail-types and AgentHumanReviewNeeded.
        events_mq = ManagedQueue(
            self,
            "ReviewsEvents",
            ManagedQueueProps(
                name="reviews-events",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="reviews",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=5,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        events_queue = events_mq.queue
        events_fn = factory.worker_function(
            "ReviewsEventsFn",
            function_name="reviews-events",
            entry="backend/src/reviews/workers/reviews_events",
            domain_layer=reviews_domain_layer,
            vpc=True,
            environment_variables={
                **common_env,
                **asset_env,
                "REVIEWS_EVENTS_QUEUE_URL": events_queue.queue_url,
            },
            description="Reviews events consumer — asset-deletion, AgentHumanReviewNeeded, identity proposals",
            exclude=_WORKER_EXCLUDE,
        )
        events_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                events_queue, batch_size=10, report_batch_item_failures=True
            )
        )
        app_bus = events.EventBus.from_event_bus_name(self, "AppBus", props.event_bus_name)
        # Asset-deletion events (source media-lake.assets). Single-asset
        # reviews cancel; workflow reviews call back SendTaskFailure(asset_deleted).
        app_bus_rule(
            self,
            "AssetDeletionRule",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=["AssetMovedToTrash", "AssetPermanentlyDeleted"],
            ),
            targets=[AppBusTarget.queue(events_queue)],
        )
        # Agent-triggered review creation (source media-lake.agents).
        app_bus_rule(
            self,
            "AgentHumanReviewNeededRule",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.agents"],
                detail_type=["AgentHumanReviewNeeded"],
            ),
            targets=[AppBusTarget.queue(events_queue)],
        )
        # person-faces the identity review queue. The entities proposal outbox
        # publishes these; the worker creates, closes or retries identity.proposal items.
        app_bus_rule(
            self,
            "IdentityProposalEventsRule",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=[ReviewService.ConsumedEvents.ENTITIES_SOURCE],
                detail_type=[
                    ReviewService.ConsumedEvents.IDENTITY_PROPOSAL_OPENED,
                    ReviewService.ConsumedEvents.IDENTITY_PROPOSAL_CLOSED,
                    ReviewService.ConsumedEvents.IDENTITY_PROPOSAL_APPLY_FAILED,
                ],
            ),
            targets=[AppBusTarget.queue(events_queue)],
        )

        # ── reviews-scheduled worker (EventBridge Scheduler target) ───
        scheduled_fn = factory.worker_function(
            "ReviewsScheduledFn",
            function_name="reviews-scheduled",
            entry="backend/src/reviews/workers/reviews_scheduled",
            domain_layer=reviews_domain_layer,
            vpc=True,
            environment_variables={**common_env},
            description="Reviews scheduled worker — per-review timeout + SLA-breach fires",
            exclude=_WORKER_EXCLUDE,
        )
        # EventBridge Scheduler assumes the target role to invoke this worker.
        scheduled_fn.function.grant_invoke(scheduler_target_role)
        # Publish the scheduler-target role ARN for any later consumer (IMPL-4).
        ssm.StringParameter(
            self,
            "ReviewsSchedulerRoleArnParam",
            parameter_name=ReviewService.SSMPaths.scheduler_role_arn(resource_prefix, environment),
            string_value=scheduler_target_role.role_arn,
            description="Reviews EventBridge Scheduler target role ARN (SCHEDULER_ROLE_ARN)",
        )

        # ── reviews-api Lambda (all routes) ──────────────────────────
        # Runs with the reviews category role so it can read the OpenSearch
        # projection (All Reviews, custom queues, badge counts). Scoped
        # Scheduler + PassRole grants let it mint/replace per-review schedules.
        api_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        self._api_fn = factory.api_function(
            "ReviewsApiFn",
            entry="backend/src/reviews/api",
            handler="handler.handler",
            resource_path="reviews",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            execution_role=reviews_os_role,
            domain_layer=reviews_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                **opensearch_env,
                **asset_env,
                # EVENT_BUS_NAME is auto-injected by LambdaFactory.
                # Names MUST match backend/src/reviews/infra/scheduler.py
                # (REVIEWS_SCHEDULER_ROLE_ARN / REVIEWS_SCHEDULED_TARGET_ARN) —
                # an empty fallback there means schedule minting fails at create.
                "REVIEWS_SCHEDULER_ROLE_ARN": scheduler_target_role.role_arn,
                "REVIEWS_SCHEDULED_TARGET_ARN": scheduled_fn.function.function_arn,
                # Entity Service, for the ONE cross-service write a review outcome
                # makes: recording a keep-distinct constraint.
                # Read from SSM rather than passed, so this stack takes no build-time
                # dependency on the entity stack.
                "ENTITIES_API_URL": api_endpoint,
                # GET /reviews/directory reads /users and /teams through the shared
                # directory client, which resolves service URLs from this variable.
                EnvVars.PLATFORM_API_BASE_URL: api_endpoint,
            },
            exclude=_API_EXCLUDE,
        )

        # ── IAM grants ───────────────────────────────────────────────
        # Table access (read/write) for API, scheduled, and events workers.
        # The indexer also needs the table (not just the stream): its dual duty
        # closes non-decider assignment rows on decision-finalizing
        # transitions (write), and the on-demand reindex self-heal
        # scans the table to rebuild the projection (read). The per-record
        # projection upsert itself uses only NewImage from the ESM (no re-fetch),
        # but row closure + reindex do touch the table.
        for fn in (self._api_fn, scheduled_fn, events_fn, indexer_fn):
            reviews_table.grant_read_write_data(fn.function)
        events_queue.grant_consume_messages(events_fn.function)

        # The keep-distinct write, scoped to the match-exclusion
        # create and remove routes. A review outcome may plant
        # or lift a suppression; it may not name, merge or attach —
        # those travel back to the pipeline on the typed callback and are applied under
        # the pipeline's own identity, so a compromised Review Service cannot rename
        # people. That property is only true if this grant stays this narrow.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/POST/v1/entities/match-exclusions",
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/DELETE/v1/entities/match-exclusions/*/*",
                ],
            )
        )
        # GET /reviews/directory: network reachability for the two list routes only.
        # Authority is the reviews-service ceiling (api_stack.py); both are required.
        for route in ("users", "teams"):
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["execute-api:Invoke"],
                    resources=[
                        f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/{route}"
                    ],
                )
            )

        # Resuming a paused workflow. A review created with a
        # `stepToken` is a Step Functions `.waitForTaskToken` iteration waiting on a human,
        # and a decision has to hand the outcome back. Without this the decision route
        # accepted the decision and then failed 403 —
        # "not authorized to perform: states:SendTaskSuccess" — so the reviewer saw an
        # error, the workflow stayed paused forever, and `identity-apply` never ran. Live in
        # ml2-uat that made the entire review-gated identity pipeline a dead end at its last
        # step.
        #
        # SEND-ONLY: this is the same action set `PipelinesServiceStack` grants its own
        # workers, minus every ability to START or STOP an execution. The Review Service
        # may answer a question it was asked; it may not launch pipelines. Heartbeat is
        # included because the approval state carries `HeartbeatSeconds` when the review
        # type declares an SLA — without it a long review's iteration would fail the
        # heartbeat while a human was still looking at it.
        #
        # ``resources=["*"]`` is REQUIRED, not lax. The three task-token actions do not
        # support resource-level permissions: the caller presents an opaque task token,
        # not an ARN, so there is nothing for IAM to match a state-machine or execution
        # pattern against. A statement that names ARNs for these actions therefore
        # matches NOTHING and grants NOTHING.
        #
        # This was verified against the deployed role rather than reasoned about:
        # `aws iam simulate-principal-policy --action-names states:SendTaskSuccess`
        # returned `implicitDeny` with zero matched statements for this role while the
        # templates-api role — which grants the same action on `"*"` — returned
        # `allowed`. The scoped form looked like least privilege and was in fact a
        # silent denial, which is the worse failure: the decision route accepts the
        # decision, the callback never lands, and the execution waits forever.
        #
        # The capability is bounded by the TOKEN, not by the ARN. A token is single-use,
        # scoped to one paused iteration, and only ever handed to this service by the
        # state machine that is waiting on it.
        for fn in (self._api_fn, scheduled_fn, events_fn):
            fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="AllowResumeWaitingWorkflow",
                    actions=[
                        "states:SendTaskSuccess",
                        "states:SendTaskFailure",
                        "states:SendTaskHeartbeat",
                    ],
                    resources=["*"],
                )
            )

        # Assets table — GetItem-only read of the asset core item for owner
        # facts. Scoped to the exact table ARN (api_stack precedent).
        assets_read_statement = iam.PolicyStatement(
            sid="AllowAssetOwnerFactsRead",
            actions=["dynamodb:GetItem"],
            resources=[f"arn:aws:dynamodb:{self.region}:{self.account}:table/{assets_table_name}"],
        )
        for fn in (self._api_fn, events_fn):
            fn.function.add_to_role_policy(assets_read_statement)

        # EventBridge publish — reviews-api and the workers publish
        # domain events via ``shared_utilities.publish_event``. The API Lambda
        # runs on the imported OpenSearch category role, which carries NO
        # events:PutEvents; publishes were silently suppressed without this
        # (publish_event never raises). Scoped to the app bus.
        put_events_statement = iam.PolicyStatement(
            sid="AllowReviewEventsPublish",
            actions=["events:PutEvents"],
            resources=[
                f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
            ],
        )
        for fn in (self._api_fn, events_fn, scheduled_fn, indexer_fn):
            fn.function.add_to_role_policy(put_events_statement)

        # The reviews table is CMK-encrypted (DataPlaneStack encrypts with the
        # shared core key). Because the table is imported via
        # ``from_table_attributes`` WITHOUT ``encryption_key`` (the key lives in
        # another stack and is resolved via SSM), ``grant_read_write_data``
        # cannot add the KMS grant — and ``dynamodb:*`` alone fails with
        # AccessDeniedException on every read (api_stack authorizer precedent).
        # Grant the key explicitly to every Lambda that touches the table.
        core_kms_key_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_kms_key_arn(resource_prefix, environment)
        )
        for fn in (self._api_fn, scheduled_fn, events_fn, indexer_fn):
            fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="AllowKMSForReviewsTable",
                    actions=["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"],
                    resources=[core_kms_key_arn],
                )
            )

        # Scheduler control-plane grants (schema/connector precedent): create/
        # replace/delete per-review schedules and pass the scheduler target role.
        # NOTE: the adapter names schedules
        # ``{resource_prefix}-{environment}-reviews-{kind}-{review_id}``, so the
        # grant MUST be scoped to that actual shape. Both sides derive the stem
        # from ReviewService.schedule_name_prefix so they cannot drift; the
        # deployment namespace is load-bearing because the teardown sweeps match
        # on it (an unprefixed name is invisible to them).
        schedule_stem = ReviewService.schedule_name_prefix(resource_prefix, environment)
        scheduler_statement = iam.PolicyStatement(
            actions=[
                "scheduler:CreateSchedule",
                "scheduler:DeleteSchedule",
                "scheduler:GetSchedule",
                "scheduler:UpdateSchedule",
            ],
            resources=[
                f"arn:aws:scheduler:{self.region}:{self.account}:schedule/default/{schedule_stem}*"
            ],
        )
        pass_role_statement = iam.PolicyStatement(
            actions=["iam:PassRole"],
            resources=[scheduler_target_role.role_arn],
        )
        # reviews-api mints/replaces schedules on create/resubmit/due-date edit;
        # reviews-events mints on AgentHumanReviewNeeded creation and deletes on
        # asset-deletion cancel; reviews-scheduled deletes both after a
        # timeout fire.
        for fn in (self._api_fn, events_fn, scheduled_fn):
            fn.function.add_to_role_policy(scheduler_statement)
        for fn in (self._api_fn, events_fn):
            fn.function.add_to_role_policy(pass_role_statement)
        # The events worker creates reviews too — it needs the same scheduler
        # wiring the API Lambda gets (names from backend scheduler.py).
        events_fn.function.add_environment(
            "REVIEWS_SCHEDULER_ROLE_ARN", scheduler_target_role.role_arn
        )
        events_fn.function.add_environment(
            "REVIEWS_SCHEDULED_TARGET_ARN", scheduled_fn.function.function_arn
        )

        # ── Schedule-count quota guardrail ────────────
        # EventBridge Scheduler's default quota is 10M schedules/account; the
        # worst case (1M reviews/tenant × 2 schedules) clears it ~5×, and
        # ActionAfterCompletion=DELETE reaps fired schedules. This alarm is the
        # operational tripwire: it watches the CloudWatch usage metric for the
        # account's schedule count and fires well before the quota, so an
        # unexpected schedule leak (e.g. a fencing/cleanup regression) is caught
        # long before creation starts failing. Threshold 8M ≈ 80% of the default
        # quota — the documented sweep-worker fallback is adopted only if this
        # trips. It notifies the platform alarm topic so the tripwire reaches
        # whoever subscribes to platform alarms.
        schedule_count_alarm = cloudwatch.Alarm(
            self,
            "SchedulerScheduleCountAlarm",
            metric=cloudwatch.Metric(
                namespace="AWS/Usage",
                metric_name="ResourceCount",
                dimensions_map={
                    "Type": "Resource",
                    "Resource": "ScheduleCount",
                    "Service": "Scheduler",
                    "Class": "None",
                },
                statistic="Maximum",
                period=Duration.hours(1),
            ),
            threshold=ReviewService.SCHEDULE_COUNT_ALARM_THRESHOLD,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            alarm_description=(
                "EventBridge Scheduler schedule count approaching the 10M default "
                "quota. Investigate schedule leaks / adopt the "
                "documented sweep-worker fallback."
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        schedule_count_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )

        # ── API Gateway deployment ───────────────────────────────────
        self._create_api_deployment()

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment so the new /reviews routes go live."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="ReviewServiceStack",
            depends_on=[self._api_fn],
        )
