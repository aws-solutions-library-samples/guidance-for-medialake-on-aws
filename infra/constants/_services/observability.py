"""Platform observability constants.

Backs the ``platform.observability`` module: managed-queue discovery tags, the
platform alarm sink, dead-letter alarm defaults, and the failed-message store.

"""

from __future__ import annotations

# =============================================================================
# Platform Observability Constants
# =============================================================================


class PlatformObservability:
    """Constants for platform health, managed queues, and the failed-message store."""

    # ------------------------------------------------------------------
    # API surface
    # ------------------------------------------------------------------

    #: Sub-path under the platform-ops API Lambda's ``/platform`` root.
    RESOURCE_PATH = "observability"

    #: EventBridge source for observability events. Shares the platform source so
    #: a single rule can match the whole plane.
    EVENT_SOURCE = "media-lake.platform"

    #: A message reached a dead-letter queue and was recorded in the store.
    EVENT_TYPE_DLQ_ESCALATED = "DlqEventEscalated"
    #: An operator replayed a failed message.
    EVENT_TYPE_DLQ_REPLAYED = "DlqEventReplayed"
    #: An operator discarded a failed message, with a reason.
    EVENT_TYPE_DLQ_DISCARDED = "DlqEventDiscarded"
    #: A subject's health band changed.
    EVENT_TYPE_HEALTH_CHANGED = "PlatformHealthChanged"

    # ------------------------------------------------------------------
    # Managed-queue discovery tags
    # ------------------------------------------------------------------
    # Discovery is by tag rather than by a registry, so there is nothing to keep
    # in sync and a queue cannot exist without being discoverable: one
    # ``resourcegroupstaggingapi:GetResources`` call finds every queue and DLQ in
    # the account, and newly deployed ones appear without any code change.

    #: Marks a queue as created by the ManagedQueue construct. The discovery
    #: filter for the observability read path.
    TAG_MANAGED = "medialake:managed-queue"

    #: ``main`` or ``dlq`` — lets the reader pair a queue with its dead-letter
    #: queue without parsing names.
    TAG_ROLE = "medialake:queue-role"
    TAG_ROLE_MAIN = "main"
    TAG_ROLE_DLQ = "dlq"

    #: Owning domain, so health can be attributed to a service rather than to a
    #: queue name an operator has to decode.
    TAG_DOMAIN = "medialake:domain"

    #: On a DLQ: the **name** of the queue a replayed message goes back to. This is
    #: what makes replay work with no per-domain code — the escalator copies it onto
    #: every stored item, so the item knows its own way home.
    #:
    #: The name, not the URL, deliberately. A URL is a CloudFormation ``Ref`` to the
    #: main queue, and the main queue already references the DLQ through its redrive
    #: policy, so tagging with a URL creates an undeployable dependency cycle. The
    #: name is a string the construct computes itself, so there is no cycle — and it
    #: is also more useful, being readable in the console and stable across
    #: re-creations. The escalator resolves name to URL once via ``GetQueueUrl``.
    TAG_REPLAY_TARGET = "medialake:replay-target"

    #: ``redrive`` (an SQS dead-letter target) or ``lambda-failure`` (a Lambda
    #: async failure destination, which has no partner queue). The two need
    #: different replay handling, and the distinction is invisible from the queue
    #: itself.
    TAG_DLQ_KIND = "medialake:dlq-kind"
    DLQ_KIND_REDRIVE = "redrive"
    DLQ_KIND_LAMBDA_FAILURE = "lambda-failure"
    #: An EventsV2 subscriber's dead-letter queue. It holds failure RECORDS (event
    #: id, error), not events, so it has nothing to replay; recovery is a
    #: point-in-time subscriber over the bus's retention.
    DLQ_KIND_DELIVERY_FAILURE = "delivery-failure"

    # ------------------------------------------------------------------
    # Queue defaults
    # ------------------------------------------------------------------

    #: Default deliveries before a message is dead-lettered. Matches the most
    #: common existing value; relay-style queues override it upward.
    DEFAULT_MAX_RECEIVE_COUNT = 3

    #: Dead-letter retention. The maximum SQS allows, because a DLQ message is
    #: evidence: the escalator copies it to DynamoDB immediately, but the
    #: original should outlive a long weekend either way.
    DLQ_RETENTION_DAYS = 14

    # ------------------------------------------------------------------
    # Dead-letter alarm defaults
    # ------------------------------------------------------------------

    #: Grace added to the escalator DLQ visibility timeout for the stuck-message
    #: backstop: a message older than one receive cycle plus this has been taken
    #: by the escalator at least once and not stored. Any message at all is
    #: already alarmed by the escalation metric; this one is for the escalator
    #: itself being down.
    DLQ_STUCK_GRACE_SECONDS = 60

    #: Evaluate over a single period. A DLQ arrival is not noisy the way a
    #: latency metric is, so there is nothing to smooth out.
    DLQ_ALARM_EVALUATION_PERIODS = 1

    #: Alarm period in seconds.
    DLQ_ALARM_PERIOD_SECONDS = 300

    # ------------------------------------------------------------------
    # Backlog (main queue) alarm defaults — BufferedSubscription
    # ------------------------------------------------------------------

    #: Age of the oldest message on a buffered consumer's MAIN queue that counts
    #: as a stalled backlog. A dead-letter record alarms within a minute, but a
    #: downstream outage produces no dead letters at all — the dev drill held 20
    #: events for over three minutes with every alarm OK. This is the "alert
    #: before breach" signal for the 60 s delivery objective: five times the
    #: objective, so a slow minute does not page and a stalled queue does.
    BACKLOG_AGE_ALARM_SECONDS = 300
    #: Consecutive 1-minute periods over the age threshold before alarming.
    BACKLOG_AGE_EVALUATION_PERIODS = 3

    # ------------------------------------------------------------------
    # Publisher failure (every domain's PutEvents)
    # ------------------------------------------------------------------

    #: Namespace/metric ``shared_utilities.events`` emits for an entry EventBridge
    #: did not accept (``FailedEntryCount`` > 0 or a transport error). Written as
    #: an undimensioned series plus a (Source, DetailType) series; the platform
    #: alarm watches the former because an alarm needs one exact dimension set.
    PUBLISH_FAILED_NAMESPACE = "MediaLake/Events"
    PUBLISH_FAILED_METRIC = "PublishFailed"

    # ------------------------------------------------------------------
    # Release flag reads (every service that reads a flag)
    # ------------------------------------------------------------------

    #: Namespace/metric ``shared_utilities.release_flags`` emits each time a reader
    #: could not get the flag list (no answer, a refused call, a function with no API
    #: address, a call with no tenant). The reader then answers each flag's catalog
    #: default and tells its caller nothing, so this count is the only sign. Written as
    #: an undimensioned series plus a (Service) series, like the publisher's.
    RELEASE_FLAG_READ_FAILED_NAMESPACE = "MediaLake/ReleaseFlags"
    RELEASE_FLAG_READ_FAILED_METRIC = "ReadFailed"
    #: One slow answer is harmless (the reader keeps its last good values and tries
    #: again after 5 seconds). A reader that keeps failing is broken: alarm on more
    #: than this many failed reads in a period, for this many periods in a row.
    RELEASE_FLAG_READ_FAILED_PERIOD_MINUTES = 5
    RELEASE_FLAG_READ_FAILED_THRESHOLD = 3
    RELEASE_FLAG_READ_FAILED_EVALUATION_PERIODS = 2
    # ------------------------------------------------------------------
    # Run verification (provenance of pipeline-made writes)
    # ------------------------------------------------------------------

    #: A scope owner that verifies the pipeline run behind a write (``GET
    #: /pipelines/node-runs/{id}/verification``) fails closed: the write lands, stamped
    #: unverified, with its contributions dropped. These are the verifier's log lines
    #: for a refused or failed call (``*/infra/execution_verifier.py``); "run not
    #: resolved" is a real answer and is not counted. A log metric filter turns them
    #: into ``RUN_VERIFICATION_FAILED_METRIC`` under a per-deployment, per-service
    #: namespace, and one alarm per verifier watches it.
    RUN_VERIFICATION_FAILURE_MESSAGES = (
        "Execution verification call non-200",
        "Execution verification call failed",
    )
    RUN_VERIFICATION_NAMESPACE_PREFIX = "MediaLake/Provenance"
    RUN_VERIFICATION_FAILED_METRIC = "RunVerificationFailed"
    #: Sum over this window > 0 alarms; missing data (no failure logged) is health.
    RUN_VERIFICATION_ALARM_PERIOD_MINUTES = 15

    #: Namespace the escalator Lambda emits under (its POWERTOOLS_METRICS_NAMESPACE).
    ESCALATOR_METRICS_NAMESPACE = "MediaLake"
    #: Per-queue escalation count: dimensions Domain, Queue, FailurePath. Written by
    #: the escalator on every dead-lettered message it records; the per-queue alarm
    #: in ManagedQueue watches it because a depth sample can miss a fast drain.
    METRIC_DLQ_ESCALATED_BY_QUEUE = "DlqEventEscalatedByQueue"

    # ------------------------------------------------------------------
    # Escalator event-source settings
    # ------------------------------------------------------------------
    # Shared by all ~27 event source mappings so they cannot drift apart. They live
    # here rather than on the escalator construct because the mappings are created
    # in the service stacks, alongside the queues, and only the escalator itself is
    # in the data tier.

    #: Visibility timeout every escalator-consumed dead-letter queue must carry.
    #:
    #: Lambda REFUSES an SQS event source whose queue visibility timeout is below the
    #: consuming function's timeout, because a redelivery mid-invocation would let two
    #: invocations process the same message. The escalator runs on the BACKGROUND
    #: profile (300 s), and SQS defaults a queue to 30 s, so every managed dead-letter
    #: queue has to raise it explicitly or the event source mapping fails to create —
    #: at deploy time, with "Queue visibility timeout: 30 seconds is less than Function
    #: timeout: 300 seconds", which is what a fresh account surfaced.
    #:
    #: Kept equal to the function timeout rather than padded: the escalator's own retry
    #: is the batch-item-failure report, not a redelivery, so extra headroom would only
    #: delay a genuinely stuck message becoming visible again.
    ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS = 300

    #: Records per escalator invocation. Ten single-item DynamoDB writes stay well
    #: inside the timeout even when every one of them retries.
    ESCALATOR_BATCH_SIZE = 10

    #: How long the poller waits to fill a batch. Nothing is waiting on a record of
    #: work that has already failed, so a wider window is free and means far fewer
    #: invocations during a dead-letter storm.
    ESCALATOR_BATCHING_WINDOW_SECONDS = 5

    # ------------------------------------------------------------------
    # Logical resource names
    # ------------------------------------------------------------------

    #: SNS topic every managed-queue and service alarm publishes to. Before this
    #: existed the only topic in the repo was the connector health topic, so most
    #: alarms had nowhere to go.
    ALARM_TOPIC_NAME = "platform-alarms"

    #: Failed-message store.
    DLQ_EVENTS_TABLE = "platform-dlq-events"

    #: Cross-container cache for composed observability payloads.
    #:
    #: Not a snapshot *archive* — nothing reads history out of it and it carries a TTL
    #: of an hour. It exists because the composer's in-process cache could not hit when
    #: it mattered: a single page load was measured issuing five requests that were all
    #: cold starts, so five separate containers each composed the same window from
    #: scratch. One item per rendered payload per window lets them share.
    #:
    #: Deliberately a read-through cache rather than a scheduled precompute. A
    #: composition requests ~1,400 CloudWatch metrics, so a 60-second schedule costs
    #: roughly $600/month whether or not the page is open — the arithmetic behind the
    #: cost rejection in ``services.health_service``. Filled on demand, it costs in proportion to
    #: use and is cheaper than the status quo, because concurrent readers now share one
    #: composition instead of each buying their own.
    HEALTH_SNAPSHOT_TABLE = "platform-health-snapshots"

    # ------------------------------------------------------------------
    # Read-path environment variables
    # ------------------------------------------------------------------

    #: Comma-separated domain list the health composer scores. Passed as an
    #: environment variable rather than duplicated in backend code so
    #: ``LambdaLayers.DOMAIN_LAYER_NAMES`` stays the single source of truth — a
    #: second copy would drift the first time a domain was added, and the symptom
    #: would be a service silently missing from the platform view.
    ENV_DOMAINS = "OBSERVABILITY_DOMAINS"

    #: Resource prefix. ``LambdaFactory`` injects ``ENVIRONMENT`` but not this, and
    #: the composer needs both to build the ``{prefix}-{env}-`` filter that keeps one
    #: deployment from reporting another's queues in a shared account.
    ENV_RESOURCE_PREFIX = "RESOURCE_PREFIX"

    #: REST API name, for the ``AWS/ApiGateway`` dimension.
    ENV_REST_API_NAME = "REST_API_NAME"

    #: Cross-container payload cache table. Optional by design — unset degrades the read
    #: path to per-container caching (the pre-cache behaviour) rather than failing, so
    #: the page can never be taken down by the thing that only makes it faster.
    ENV_HEALTH_SNAPSHOT_TABLE = "HEALTH_SNAPSHOT_TABLE"

    #: Base URL of this deployment's own API, used by the SigV4 self-test to call
    #: ``GET /{domain}/health``.
    ENV_API_BASE_URL = "API_BASE_URL"

    #: ``domain=path`` pairs for the domains whose REST resource path is not their
    #: domain name. Carried as configuration rather than hardcoded in the backend
    #: for the same reason as ``ENV_DOMAINS``: the resource path is declared in the
    #: service stack, so infra is where the mapping can be kept honest.
    ENV_DOMAIN_API_PATHS = "OBSERVABILITY_DOMAIN_API_PATHS"

    #: The domains whose ``resource_path=`` differs from their domain name. Without
    #: this the self-test would call ``/schema/health`` — a path no API Gateway
    #: resource serves — and report ``unknown`` forever while the domain was fine.
    DOMAIN_API_PATHS = {
        "schema": "schemas",
        "dashboard": "dashboards",
        # The audit domain's API mounts on /activity (the user-facing name).
        "audit": "activity",
        # The runtime admin API's health route is /models/runtime/health
        # (runtime-models-huggingface correction 148), registered under the
        # ``models-runtime`` health domain.
        "models-runtime": "models/runtime",
    }

    #: Lambda and alarm attribution, by tag rather than by name.
    #:
    #: Every ``AWS::Lambda::Function`` and ``AWS::CloudWatch::Alarm`` in the app is
    #: tagged ``medialake:domain`` by :class:`constructs.core.domain_tags.DomainTagAspect`.
    #: The health page lists them with one ``tag:GetResources`` call and reads each
    #: function's metrics by exact name, so a function whose name does not carry its
    #: domain (``<prefix>-dev-applyembeddedmetadatafn``, ``<prefix>-dev-pipeline-*``) still
    #: lands on the right row, and an alarm marker on the timeline can say which row
    #: it belongs to. Before this, attribution was a name SEARCH on
    #: ``{prefix}-{env}-{domain}`` that matched whole tokens only, and roughly a
    #: third of the platform's functions reached no row at all.
    #:
    #: Resolution, nearest first:
    #:
    #: 1. An explicit ``DomainTagAspect.tag(construct, domain)`` on the construct or
    #:    any ancestor — for constructs that live in a stack owned by another domain
    #:    (the graph workers in ``DataPlaneStack`` belong to ``entities``).
    #: 2. :data:`STACK_DOMAINS` for the owning stack's class.
    #:
    #: A function in a stack absent from both is a synth-time test failure, so a new
    #: stack cannot silently drop off the health page.
    #:
    #: Value for build and deploy plumbing (CodeBuild triggers, layer builds, the
    #: CDK provider frameworks) that is real infrastructure but no service. Tagged
    #: so the "every function is tagged" invariant can hold, and excluded from the
    #: timeline because no operator owns it as a service.
    DOMAIN_UNATTRIBUTED = "build"

    #: Owning domain per stack class name. Values are domain names as they appear
    #: on the timeline; most are an observable domain, and the handful that are not
    #: (``auth``, ``websocket_transport``, ``deprovision``, ``uploads``) are added
    #: to the timeline by discovery — see ``health_service._domain_list``.
    #: Name stem of a stack's shared EventsV2 delivery-failure queue (and its alarms) when
    #: the domain stem would collide: the stem is the domain (``models-v2-delivery``), and
    #: two stacks of one domain that both consume the app bus would then declare the same
    #: queue and alarm names. ModelRuntimeStack and ModelsServiceStack are both ``models``.
    DELIVERY_DLQ_NAMES: dict[str, str] = {"ModelRuntimeStack": "model-runtime"}

    STACK_DOMAINS: dict[str, str] = {
        "AgentsServiceStack": "agents",
        # The nested stack holding the agents invocation tiers.
        "AgentsInvocationTiersStack": "agents",
        "AgentsEventSubscriptionsStack": "agents",
        "AgentsLiveCheckFixturesStack": "agents",
        "AgentsLangGraphRuntimeStack": "agents",
        # The nested stack that ensures CloudWatch Transaction Search.
        "AgentsTransactionSearchStack": "agents",
        "ApiStack": "auth",
        "AssetServiceStack": "assets",
        "AuditServiceStack": "audit",
        "AuthApiServiceStack": "auth",
        "AuthStack": "auth",
        "AuthorizationStack": "auth",
        "CollectionsServiceStack": "collections",
        "ConfigServiceStack": "config",
        "ConnectorBuildStack": DOMAIN_UNATTRIBUTED,
        "ConnectorServiceStack": "connectors",
        "CoreStack": DOMAIN_UNATTRIBUTED,
        "DashboardServiceStack": "dashboard",
        "DataPlaneStack": DOMAIN_UNATTRIBUTED,
        "DeprovisionStack": "deprovision",
        "EdgeStack": DOMAIN_UNATTRIBUTED,
        "EntityServiceStack": "entities",
        "IndexServiceStack": "indexes",
        "InitialUserStack": DOMAIN_UNATTRIBUTED,
        "IntegrationServiceStack": "integrations",
        "LayerBuildStack": DOMAIN_UNATTRIBUTED,
        "ModelRuntimeStack": "models",
        "McpAccessStack": "auth",
        "ModelsServiceStack": "models",
        "NodeBuildStack": DOMAIN_UNATTRIBUTED,
        "NodesServiceStack": "nodes",
        "NotificationsApiServiceStack": "notifications",
        "NotificationsStack": "notifications",
        "PermissionsServiceStack": "permissions",
        "PipelineHydrationStack": "pipelines",
        "PipelineNodeBuildStack": DOMAIN_UNATTRIBUTED,
        "PipelinesServiceStack": "pipelines",
        "PlatformConsoleServiceStack": "platform_ops",
        "PreDeploymentValidationStack": DOMAIN_UNATTRIBUTED,
        "PromptsServiceStack": "prompts",
        "ReviewServiceStack": "reviews",
        "SchemaServiceStack": "schema",
        "SearchServiceStack": "search",
        "TeamsServiceStack": "teams",
        "TemplatesServiceStack": "templates",
        "TenantsServiceStack": "tenants",
        "UploadsServiceStack": "uploads",
        "UserInterfaceStack": DOMAIN_UNATTRIBUTED,
        "UsersServiceStack": "users",
        "WebhooksServiceStack": "webhooks",
        "WebsocketTransportStack": "websocket_transport",
    }

    #: Domains the self-test sweep does not call over HTTP.
    #:
    #: ``platform_ops`` serves the self-test itself, so probing it through its own
    #: API proves nothing: if the request that asked for the result was answered,
    #: that runtime is already known to work. It is excluded rather than reported
    #: green, because "we did not check" and "we checked and it passed" must not
    #: collapse into the same answer.
    #:
    #: ``notifications`` is event-driven — SQS routers and EventBridge bridge
    #: handlers — and registers no ``GET /health`` route to sweep. It still belongs
    #: on the platform health page (its Lambdas and queues are discovered there), but
    #: an HTTP smoke check has nothing to call, so probing it would report ``unknown``
    #: forever for a domain that is fine. Excluded for the same reason as
    #: ``platform_ops``: absence of a route is not absence of health.
    SELFTEST_EXCLUDED_DOMAINS = ("platform_ops", "notifications")

    # ------------------------------------------------------------------
    # Service alarm defaults
    # ------------------------------------------------------------------
    # Before these there were no Lambda or API Gateway alarms anywhere in the
    # repo — only queue-depth ones. Without them this feature is a dashboard
    # nobody is watching: the timeline answers "what happened" only once somebody
    # has already been told to look, and alarms are what tells them.

    #: Alarm period for service alarms. Five minutes matches the DLQ alarms and the
    #: default metric bucket, so an alarm and the timeline segment that explains it
    #: cover the same span.
    SERVICE_ALARM_PERIOD_SECONDS = 300

    #: Lambda ``Errors`` in a period before alarming. Not zero: a single retried
    #: invocation failure is normal in a distributed system and paging on it trains
    #: people to ignore the topic. The DLQ alarm at zero is the backstop for work
    #: that actually got lost.
    #:
    #: Applied **per function**, by ``BaseLambdaConstruct`` where each Lambda is
    #: defined. It is not a per-domain threshold, because a per-domain Lambda alarm is
    #: not expressible in CloudWatch at all — ``SEARCH`` is graph-only and Metrics
    #: Insights has no ``LIKE``, so nothing can watch a function-name pattern (see
    #: ``constructs.core.service_metrics``). Alarming at the point of definition
    #: sidesteps that: there is no pattern because there is no enumeration.
    LAMBDA_ERROR_THRESHOLD = 5

    #: Two consecutive periods, so one bad deploy-time minute does not page.
    LAMBDA_ERROR_EVALUATION_PERIODS = 2

    #: Any throttling at all: it means work was *refused*, not merely slow, and
    #: concurrency limits do not fix themselves. Also applied per function.
    LAMBDA_THROTTLE_THRESHOLD = 0

    #: Band rank a domain must exceed before its reported-health alarm fires. The
    #: ranks are ``0 healthy, 1 unknown, 2 degraded, 3 error``, and the comparison is
    #: strictly-greater, so ``degraded`` and ``error`` page and ``unknown`` does not.
    #:
    #: ``unknown`` is excluded on purpose: the gauge is emitted when a health route is
    #: called rather than on a timer, so every un-probed domain on a quiet deployment
    #: reports ``unknown``. An alarm that pages for silence gets muted, and a muted
    #: alarm is worse than none — it looks like coverage.
    REPORTED_HEALTH_ALARM_THRESHOLD = 1

    #: API Gateway ``5XXError`` count in a period. A 5XX is the platform's own
    #: fault by definition, so the tolerance is low but non-zero for the same
    #: single-blip reason as Lambda errors.
    API_5XX_THRESHOLD = 5

    #: Evaluation periods for the edge 5XX alarm.
    API_5XX_EVALUATION_PERIODS = 2

    #: p95 latency budget in milliseconds for the shared REST API. Generous
    #: because this is one alarm over every route, and the slowest legitimate route
    #: sets the floor — a tighter budget belongs on a per-route alarm, not here.
    API_LATENCY_P95_THRESHOLD_MS = 5000

    #: Evaluation periods for the latency alarm. Three, because latency is the
    #: noisiest of these signals and a single slow period is not an incident.
    API_LATENCY_EVALUATION_PERIODS = 3

    class SSMPaths:
        """SSM parameter paths for platform observability resources."""

        @staticmethod
        def alarm_topic_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the platform alarm SNS topic ARN."""
            return f"/{resource_prefix}/{environment}/observability/alarm-topic-arn"

        @staticmethod
        def dlq_events_table_name(resource_prefix: str, environment: str) -> str:
            """SSM path for the failed-message store table name."""
            return f"/{resource_prefix}/{environment}/observability/dlq-events-table-name"

        @staticmethod
        def dlq_events_table_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the failed-message store table ARN."""
            return f"/{resource_prefix}/{environment}/observability/dlq-events-table-arn"

        @staticmethod
        def health_snapshot_table_name(resource_prefix: str, environment: str) -> str:
            """SSM path for the composed-payload cache table name."""
            return f"/{resource_prefix}/{environment}/observability/health-snapshot-table-name"

        @staticmethod
        def health_snapshot_table_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the composed-payload cache table ARN."""
            return f"/{resource_prefix}/{environment}/observability/health-snapshot-table-arn"

        @staticmethod
        def escalator_function_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the DLQ escalator Lambda ARN.

            Published by the observability stack and read by every stack that owns
            a managed queue, so a DLQ can be wired to the escalator without a
            cross-stack construct reference.
            """
            return f"/{resource_prefix}/{environment}/observability/escalator-function-arn"
