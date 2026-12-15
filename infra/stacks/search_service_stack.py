"""CDK stack for the Search Service.

Deploys a single read-only API Lambda that backs ``GET /search`` against the
shared ``assets-0001`` OpenSearch index (projected by the Asset Service's
index_assets worker). The Search Service owns no datastore and no indexer — it
only reads.

It reuses the existing ``search`` FGAC category role (registered in
DataPlaneStack, ARN published to SSM) as the Lambda execution role. That role
already carries ``es:ESHttp*`` IAM permissions and is FGAC-mapped with read
access to ``assets-*`` / ``entities-*`` / ``search-*``, so no DataPlaneStack
change is required to add this service.

"""

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import (
    BedrockModels,
    CloudWatch,
    EnvVars,
    Lambda,
    ModelRuntime,
    ResourceNames,
    SSMPaths,
)
from constants import ConfigService as ConfigSvcConst
from constants import ContentIndex as ContentIndexConst
from constants import DynamoDB as DynamoConst
from constants import OpenSearch as OsConst
from constants import SearchService as SearchSvcConst
from constants import Tenants as TenantsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.lambda_profiles import LambdaProfiles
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
from constructs.data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class SearchServiceStackProps:
    """Properties for SearchServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    intent_router_enabled: bool = False
    """Whether the query path consults the intent router (``intent_router.consult_on_query``).

    Default off, and deliberately not derived from whether the router is installed:
    an installed router is invocable for shadow evaluation without being on the live
    query path. See :meth:`SearchServiceStack._wire_intent_router`.
    """
    intent_router_budget_ms: int = 8000
    """How long the query path waits for the router (``intent_router.budget_ms``)."""
    capture_channel_ranks: bool = False
    """Whether the plan carries per-channel ranked keys (``intent_router.capture_channel_ranks``).

    Independent of the router: it records the fusion INPUT, which is what an offline
    evaluation needs and is equally useful for tuning static profile weights. Off by
    default because it widens what a response discloses.
    """


class SearchServiceStack(Stack):
    """Search Service stack — owns the read-only ``/search`` API.

    Fully self-contained. Looks up shared resources from SSM Parameter Store
    (API Gateway, authorizer, VPC, LambdaSG, OpenSearch endpoint, and the
    ``search`` FGAC category role). The Lambda runs in the VPC so it can reach
    the OpenSearch domain.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SearchServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        resource_prefix = props.resource_prefix
        environment = props.environment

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
        # The ``search`` FGAC category role — read access to assets-*/entities-*/
        # search-* plus es:ESHttp* IAM (granted by register_category). Used as the
        # API Lambda execution role.
        search_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                resource_prefix, environment, OsConst.CATEGORY_SEARCH
            ),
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

        search_os_role = import_same_account_role(self, "SearchOsRole", search_os_role_arn)
        self._search_os_role = search_os_role

        # ── Layer lookups ────────────────────────────────────────────
        # Looked up ONCE and reused by every Lambda in this stack (a second
        # lookup would collide on the ``DomainSearchLayer`` construct id here).
        search_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="search",
            resource_prefix=resource_prefix,
            environment=environment,
        )
        self._search_domain_layer = search_domain_layer
        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self, "OsClientLayer", environment=environment, resource_prefix=resource_prefix
        )
        self._opensearch_layer = opensearch_layer
        self._opensearch_endpoint = opensearch_endpoint

        # The shared API base, WITH the `/v1` stage the SSM parameter carries. Consumers go
        # through `shared_utilities.service_urls`, which appends a bare resource path, so
        # stripping the stage here would make every service-to-service call an unmatched
        # route — answered 403 by API Gateway before the authorizer runs, silently, because
        # the gateways that read it are deliberately fail-closed.
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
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

        common_exclude = [
            "**/__pycache__",
            "**/*.pyc",
            "**/tests/**",
            "domain/**",
            "infra/**",
        ]

        # ── Search API Lambda (GET /search) ──────────────────────────
        self._api_fn = factory.api_function(
            "SearchApiFn",
            entry="backend/src/search/api",
            handler="handler.handler",
            resource_path="search",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Search Service API — OpenSearch-backed asset search",
            domain_layer=search_domain_layer,
            layers_extra=[opensearch_layer],
            execution_role=search_os_role,
            vpc=True,
            # API_MAX (10240 MB ≈ 5.79 vCPU) — Lambda's ceiling, at the API Gateway timeout.
            #
            # One request now fans out across every declared channel in a single `msearch`,
            # embeds the query once PER VECTOR CHANNEL ON ITS OWN THREAD, then merges,
            # fuses, caps and materializes an ordering of up to `fusion.depth` rows before
            # cutting a page out of it. Lambda allocates CPU IN PROPORTION TO MEMORY, and
            # only crosses one vCPU at 1769 MB — so anything below that runs the fan-out
            # nearly serially however wide it is, and raising the timeout buys nothing
            # because the wall clock is going to a fraction of a core.
            #
            # Raised from API_PARALLEL (1769 MB ≈ 1 vCPU) because that profile's premise no
            # longer holds. It was chosen when the route was one round trip plus rank
            # arithmetic, where a second core had nothing to do. The route now runs
            # concurrent vector lanes, each deserializing its own hit payload and running
            # its own rank arithmetic, so the parallelism is real and one vCPU serializes it
            # again — which is the opposite of what the threading was added for.
            #
            # NOT HEAVY/VCPU_6: both carry a 15-minute timeout, which is incoherent for a
            # handler API Gateway severs at 29 s. API_MAX exists to pair the memory ceiling
            # with the envelope this route actually has to fit inside.
            profile=LambdaProfiles.API_MAX,
            environment_variables={
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # The HEALTH PROBE's index, and nothing else: the query path reads each
                # tenant's read aliases. The `default` tenant's assets read alias exists on
                # every deployment, so a `_search?size=0` on it proves the endpoint, the
                # FGAC role mapping and the read grant.
                "SEARCH_INDEX_NAME": f"{ContentIndexConst.FAMILY_ASSETS}_default_read",
                # Where `POST /search/telemetry` writes. The WRITE
                # alias, never a concrete index: ISM rolls the stream, and a pinned index name
                # would keep writing to a rolled-over generation until someone noticed.
                OsConst.ENV_SEARCH_TELEMETRY_WRITE_ALIAS: OsConst.SEARCH_TELEMETRY_WRITE_ALIAS,
                # Reaches the Models Service for the rerank stage. Rerank ships
                # DISABLED on every seeded profile, so this is wiring for a stage an operator
                # turns on by editing a profile — not a deploy. An unset value is a supported
                # posture: the gateway reports the stage as unavailable and returns the fused
                # ordering, which is already a good answer.
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # The tracer recorded every traced method's RETURN VALUE as segment metadata,
                # and the search route returns ~630 KB (a 20-row hybrid page). A segment is
                # sent to the X-Ray daemon as one UDP datagram, capped at 64 KB, so every
                # search trace failed with "OSError: [Errno 90] Message too long" and none
                # reached X-Ray. Errors are still captured; the phase timings ride as
                # explicit metadata (`searchTimings`) instead.
                "POWERTOOLS_TRACER_CAPTURE_RESPONSE": "false",
            },
            exclude=common_exclude,
            # One warm execution environment, set in config as
            # infrastructure.lambda.provisioned_concurrency.functions."search-api"
            # (base-config.json) so a constrained account can turn it off.
            #
            # Measured against a dev environment before this change: the same query returned in
            # 1.12-1.14 s on a warm container and 1.97-2.04 s otherwise — an ~0.9 s
            # penalty, which is most of a second of dead air on the product's headline
            # interaction. The route cannot amortise that away: it is a 10 GB arm64 handler
            # importing opensearch-py and the fusion stack, so init dominates the first
            # call into any new environment, and searches arrive in bursts as a user types
            # and refines.
            #
            # ONE, not more. A single environment removes the cold start for the serialised
            # case a single user actually generates; concurrency beyond that is a
            # throughput decision for a load profile this deployment does not have, and
            # each additional unit is billed continuously whether or not a query arrives.
            #
            # This is a real ongoing cost on a 10 GB function rather than a free win, which
            # is why it is stated here rather than left as a bare `1`.
        )

        # ── Search-config projection table + worker
        # A small DynamoDB table OWNED by the search stack (Errata C). PK/SK only,
        # on-demand, no GSIs, DESTROY. It now holds the search PROFILE read model —
        # ``SEARCHPROFILE#`` rows plus ``BINDINGPROJECTION#`` rows — projected from
        # Config. The per-tenant ``SEARCHCONFIG#`` row it was created for is gone
        # (plan C.6), along with the worker that built it.
        self._search_config_table = self._create_search_config_table()

        # ── Materialized result-set cache ─────────────────
        # A SEPARATE table, not a row family in the one above, and the reason is
        # structural rather than tidiness: this table carries a TTL attribute, and a TTL on
        # the table that also holds the profile read model means a bug that ever wrote
        # `expires_at` onto a SEARCHPROFILE# row would DELETE a tenant's search profile.
        # Two tables make that unexpressible.
        self._result_set_table = self._create_result_set_table()

        # ── Search Profile projection (Config → Search read model) ───
        # Profiles are AUTHORED in Config and EXECUTED here. Reading them from
        # Config on the query path would put another service's latency and
        # availability on every search, so the boundary is an event: Config
        # publishes, this worker projects into the search-owned table, and the
        # query path reads only local data.
        self._profile_projection_fn = self._create_profile_projection_worker(factory)
        self._wire_profile_projection_events()
        self._seed_default_search_profile()

        # ── Binding derivation (indexes reconcile → search bindings) ──────
        # A mapped field is unqueryable until it has a binding: every clause resolves
        # through one. The indexes service maps the tenant's index and reports every
        # flagged path; this worker binds the ones the index maps.
        self._derive_bindings_fn = self._create_derive_bindings_worker(factory)
        self._wire_derive_bindings_events()

        # ── Saved matches (collection rules) ──────────────────────────────
        # The registration routes store rule documents in a table this stack owns; its
        # stream registers them in the tenant's percolator index, and a content-index
        # reconcile rebuilds them against the current mapping. Each worker has its own
        # OpenSearch role.
        self._wire_saved_matches(factory)

        # The API both reads the profile model and writes profile rows.
        self._grant_api_table_permissions()
        self._grant_models_rerank()
        self._grant_collection_read()

        # ── Bedrock managed Knowledge Base provider (feat/search-marengo-kb) ─
        # One KB per tenant, provisioned at RUNTIME when an operator adds the
        # provider. CDK owns the two things every tenant's KB shares — the service
        # role Bedrock assumes and (in DataPlaneStack) the supplemental bucket — plus
        # the worker that creates, syncs and deletes the per-tenant resources.
        self._wire_bedrock_kb_plane(factory)

        # ── API Gateway deployment ───────────────────────────────────
        self._create_api_deployment()

    # -----------------------------------------------------------------
    # The search-owned table (Errata C) — profile read model
    # -----------------------------------------------------------------

    def _create_search_config_table(self) -> dynamodb.ITable:
        """The search-owned DynamoDB table (Errata C).

        PK/SK only, on-demand, NO GSIs, DESTROY policy matching sibling stacks.
        Owned by the search stack because the search domain owns the query path.

        Holds the PROFILE read model: ``SEARCHPROFILE#`` rows (plus the
        ``SEARCHPROFILE#DEFAULT`` pointer) and ``BINDINGPROJECTION#`` rows,
        projected from Config by ``project_search_profiles``. The per-tenant
        ``SEARCHCONFIG#`` row this table was introduced for, and the TTL-cached
        read of it on the query path, are gone (plan C.6) — field exposure is
        decided by binding activation now, not by a query-time projection.
        """
        table_construct = DynamoDBTable(
            self,
            "SearchConfigTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.SEARCH_CONFIG_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                # PK/SK only — no GSIs (Errata C).
                global_secondary_indexes=[],
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/search-config"
                ),
            ),
        )
        return table_construct.table

    def _create_result_set_table(self) -> dynamodb.ITable:
        """The materialized result-set cache.

        ``PK = TENANT#{tenant}`` / ``SK = RESULTSET#{key}``, with a TTL attribute.

        **Owned by the search stack, which is an exception to "DataPlaneStack owns stateful
        resources" — and a sanctioned one, on the same ground as the sibling table above
        (the query owner).** The search domain owns the query path, and this table IS the query
        path: it is written and read inside one request, keyed by a hash the query builder
        computes, and its schema changes whenever the fusion pipeline does. Putting it in
        DataPlaneStack would mean routing the name through SSM and coupling a cache's shape
        to a stack that knows nothing about fusion — while the thing that makes DataPlaneStack
        the right home for state, namely that losing it loses data, does not apply here at
        all. Nothing in this table is data; it is arithmetic that has already been done.

        The tenant is the PARTITION key, so a cross-tenant read is unexpressible rather
        than merely unlikely — a ``get_item`` scoped to one partition cannot return another
        tenant's ordering whatever the hashed key does. The store checks the stored tenant a
        second time on top of that, because the spec calls a cache that outlives its
        isolation assumption the worst failure available here.

        No PITR and no deletion protection: every row is reconstructible by re-running the
        pipeline, which produces the identical ordering because fusion's ordering is total
        and reproducible. Paying to recover a cache would be paying to recover something
        cheaper to recompute.
        """
        table_construct = DynamoDBTable(
            self,
            "SearchResultSetTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.SEARCH_RESULT_SET_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[],
                # The 10-minute staleness bound of the spec is enforced by the WRITER,
                # which stamps an absolute expiry; this only tells DynamoDB which attribute
                # to sweep. The sweep is asynchronous and can lag by hours, which is why the
                # store also refuses an expired row on read.
                time_to_live_attribute="expires_at",
                point_in_time_recovery=False,
                deletion_protection=False,
                removal_policy=RemovalPolicy.DESTROY,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/search-result-set"
                ),
            ),
        )
        return table_construct.table

    def _create_profile_projection_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Search Profile projection worker.

        Consumes Config's profile lifecycle events and mirrors published profiles
        into the search-owned table. Runs OUTSIDE the VPC — it only touches
        DynamoDB, not the OpenSearch VPC path.
        """
        worker = factory.worker_function(
            "SearchProfileProjectorFn",
            entry="backend/src/search/workers/project_search_profiles",
            handler="handler.handler",
            function_name="search-profile-projector",
            description=(
                "Projects Config-authored Search Profiles into the search-owned "
                "read model so the query path never calls Config"
            ),
            domain_layer=self._search_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                EnvVars.SEARCH_CONFIG_TABLE_NAME: self._search_config_table.table_name,
            },
        )
        # Writes SEARCHPROFILE# rows into the table this stack owns. No
        # cross-domain grant: the profile content arrives in the event payload.
        self._search_config_table.grant_read_write_data(worker.function)
        return worker

    def _seed_default_search_profile(self) -> None:
        """Seed the system default Search Profile so search works on first deploy.

        Without a published profile ``POST /search`` answers
        ``503 PROFILE_UNAVAILABLE`` by design — there are no bindings, and
        guessing a default field is the unvalidated behaviour the binding model
        removes. So one profile has to exist before search is usable.

        A dedicated Lambda rather than ``AwsCustomResource``: the collection-type
        seeds in ConfigServiceStack are ``on_create`` only, so a fix to a seed
        never re-runs on an existing environment and nothing verifies the write.
        ``seed_initial_user_tenant`` was moved off AwsCustomResource for that
        reason; this follows it. Writes are conditional, so a re-run never
        overwrites an operator's edits.
        """
        resource_prefix = self._props.resource_prefix
        environment = self._props.environment
        handler_path = Path(__file__).parent.parent / "custom_resources" / "seed_search_profile"

        seed_log_group = logs.LogGroup(
            self,
            "SeedSearchProfileLogGroup",
            log_group_name=f"/aws/lambda/{resource_prefix}-{environment}-search-profile-seed",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )

        seed_fn = lambda_.Function(
            self,
            "SeedSearchProfileFn",
            function_name=f"{resource_prefix}-{environment}-search-profile-seed",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            code=lambda_.Code.from_asset(str(handler_path)),
            handler="handler.handler",
            timeout=Duration.minutes(2),
            memory_size=Lambda.Memory.API_LIGHT,
            description=(
                "Seeds the system default Search Profile + its binding projection "
                "so search is usable immediately after a deploy"
            ),
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "search-profile-seed",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                EnvVars.SEARCH_CONFIG_TABLE_NAME: self._search_config_table.table_name,
                # The config table is looked up by deterministic name rather than
                # a cross-stack ref (an import would couple the stacks' lifecycles).
                # app.py makes this stack depend on ConfigServiceStack, so the
                # table exists before this seed runs — the previous comment said
                # Config deployed after this stack, and with no edge it raced.
                "CONFIG_TABLE_NAME": ResourceNames.table_name(
                    "config", environment, resource_prefix
                ),
            },
        )

        seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                # DeleteItem as well as PutItem: unifying the two per-kind profiles
                # into one means RETIRING the pair they replace. While they exist the
                # field catalog reports three projections and the profile picker
                # offers two surfaces that read indexes nothing writes any more —
                # both of which look like working choices and return nothing. The
                # deletes are conditional in the handler (unedited profiles,
                # seed-owned binding rows only), so this grant cannot remove an
                # operator's work or an activated revision.
                # Query: the seed reads a projection's latest binding revision to carry
                # seeded system bindings forward (_carry_seed_bindings_forward).
                actions=["dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"],
                resources=[
                    self._search_config_table.table_arn,
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/"
                    f"{ResourceNames.table_name('config', environment, resource_prefix)}",
                ],
            )
        )

        provider = CustomResourceProvider(
            self,
            "SeedSearchProfileProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        CustomResource(
            self,
            "SeedSearchProfileCR",
            service_token=provider.service_token,
            properties={
                "TenantId": "default",
                # Bump to force an Update re-run; conditional writes make it a
                # no-op on already-seeded data.
                # 4: adds the `segment-search` binding projection and its
                # `targets: ["segments"]` profile. Without the bump they never reach
                # an already-seeded environment, so `POST /search/segments` returns
                # 503 PROFILE_UNAVAILABLE forever — correct, but indistinguishable
                # from a broken deploy.
                # 5: the technical bindings. Without the bump the asset projection on an
                # already-seeded environment keeps only its 6 bindings, so every
                # declared media field stays unbindable — the defect this fixes.
                # 6: revision 5 re-ran the handler but landed nothing, because every row
                # went through a put-IF-ABSENT and the bindings row already existed.
                # Bindings are platform-derived, so they now refresh while seed-owned;
                # this bump is what carries revision 5's payload in for real.
                # 7: exposes the technical lane on the seeded PROFILE. Binding a field
                # is not enough to make it usable — the query builder's filterable set
                # is the profile's facet list, so all 14 bound media fields were
                # answering filtered queries with the unfiltered result set.
                # 8: ONE profile over ONE projection. The asset and segment binding
                # sets merge into `content-search`, the two profiles collapse into
                # `system-content-search` targeting both kinds, and the two legacy
                # surfaces are retired. The bump also carries the pointer repoint:
                # every already-seeded environment has SEARCHPROFILE#DEFAULT naming
                # `system-asset-keyword`, so without it the unified profile would be
                # published and correct while every search kept resolving the
                # retired asset-only one.
                # 9: ONE binding row PER PROJECTION. The unified `content-search` row
                # is retired and replaced by `asset-search`/`segment-search`/
                # `entity-search` rows (since renamed `asset`/`segment`/`entity`), each carrying its own kind's bindings plus the
                # shared discriminator and spine. The bump is not optional: the query
                # path resolves bindings for the projection it is about to search, so an
                # environment still holding only the unified row resolves NOTHING —
                # every field reports unbound and a correct profile publishes `blocked`
                # with `projectionBindingMissing` per field. That is the same failure
                # revision 8 was written to fix, in the opposite direction.
                # 10: CHANNELS. `keyword_fields` and `search_mode` leave the profile row —
                # keyword fields move onto one lexical channel per projection, and the
                # mode is derived from the channel set. Without the bump
                # an already-seeded environment keeps a profile row the store no longer
                # reads those fields from, so it resolves to NO channels: nothing is
                # searchable and the profile reports no keyword field at all.
                # 11: SEMANTIC CHANNELS. The profile gains one vector channel per
                # Marengo family (video visual / audio / transcript), each pinning its
                # ROUTE alias rather than an index id, so a revision cutover is
                # invisible to search. The mode derives from keyword to `hybrid` and
                # the Semantic toggle becomes available. The bump is REQUIRED: an
                # already-seeded environment holds a profile with lexical channels
                # only, and since the mode is DERIVED it would keep reporting
                # `keyword` with the toggle hidden — semantic retrieval would be fully
                # built, deployed and unreachable, with `semanticRetrievalUnavailable`
                # as the only symptom and nothing anywhere naming the profile as the
                # reason.
                # 15: VECTOR CHANNEL TAXONOMY. Each semantic channel now carries the
                # vector index registry's `modality` and `representation` for the route
                # it pins, replacing `modalities: ["video"]` and an EMPTY
                # `representation_ids`. The bump is REQUIRED for the same reason as 11
                # and fails the same silent way: `_put_if_unedited` refreshes the
                # profile only when the CR actually runs, and an already-seeded
                # environment holds three vector channels that declare no
                # representation at all. `channel_modalities` resolves those to
                # nothing, so all three report `channelModalityUnknown`, fuse at the
                # NEUTRAL weight, and the intent router — which runs on every query
                # and is billed for it — orders only the two lexical channels.
                # Verified live before the bump: three `channelModalityUnknown`
                # degradations plus one `modalityMappingIncomplete` on every semantic
                # search, with search otherwise working perfectly.
                # 16: PER-SEGMENT SEMANTIC RESULTS. The profile gains four merge settings —
                # `semantic_granularity` (one row per matching MOMENT rather than per asset),
                # the two adjacency thresholds that let abutting clips of one continuous
                # passage merge, and `max_clips_per_asset`. The bump is REQUIRED and fails
                # the same silent way as 11 and 15: `_put_if_unedited` only refreshes the
                # profile when the CR actually runs, so an already-seeded environment would
                # keep a profile with none of these keys. Both readers default a missing
                # attribute — to per-segment, as it happens — so retrieval would change shape
                # while the GET representation showed no setting to explain it, and
                # `max_clips_per_asset` would sit at a default the operator never chose.
                # 19: PROVENANCE FACETS. asset.generatedByModel / generatedByProvider /
                # origin bindings and facets. Without the bump the CR does not run, the
                # seeded profile keeps its old facet list, and a provider filter is
                # dropped with fieldNotExposedByProfile (found on a test deployment).
                # 20: CARRY SEEDED BINDINGS FORWARD. Refreshing revision 1 is not read once
                # a block publish has appended revisions; the seed now appends a revision
                # with any system binding the latest one lacks.
                # 22: RAIL CONTRACT. The seeded profile gains a
                # `scope` policy, its `entities` block loses the retired lens keys, and
                # the entity channel carries its implicit-OR grammar override. Without
                # the bump an already-seeded environment keeps the entity channel on the
                # profile's implicit AND, so a multi-word entity search drops every name
                # that does not contain all the words.
                # 23: ENTITY LINKS ON BOTH MEDIA PROJECTIONS. The
                # binding rows gain `asset.entities*` on the segment channel and the two Direct
                # variants, over the new `entity_*` document fields; the profile's entities
                # block gains assetCombination/linkDepth. Without the bump the segment lane
                # keeps compiling match_none for every entity filter on an existing env.
                # 26: LIVE FACET. `asset.live` (live_state) binding and facet; without
                # the bump an already-seeded profile never exposes it, and a Live filter
                # is dropped with fieldNotExposedByProfile (found on a test deployment).
                # 27: RENDITION FACETS. The seven `asset.rendition*` / `asset.dialogueAudio`
                # bindings and facets over the revision-5 flat fields; same reason.
                # 28: merge of main's 26-entity-name-prefix and this line's
                # 27-rendition-facets; both binding sets must reseed.
                # 29: ANALYSIS STATUS FACET. `entity.analysisStatus` (analysis_status)
                # binding and facet for live and final interviews; without the bump an
                # already-seeded profile never exposes it, and the filter is dropped
                # with fieldNotExposedByProfile (found on a test deployment).
                # 30: merge of main's 27-storage-tier-facet and this line's
                # 29-entity-analysis-status; both binding sets must reseed.
                # 31: collection-id filter field added to the profile.
                # 31 (main): IMAGE AND AUDIO SEMANTIC CHANNELS. The profile gains `image-visual`
                # and `audio-audio` vector channels. Without the bump an already-seeded
                # profile keeps only the three video channels, and semantic search can
                # return nothing but videos.
                # 32: merge of both lines; both binding sets must reseed.
                "SeedRevision": "32-collection-id-filter-image-audio-channels",
            },
        )

        # New tenants need the same default profile. The custom resource above only
        # ever seeds `default`, so a tenant created at runtime came up with no profile
        # and every search answered 503 PROFILE_UNAVAILABLE. Same code and grants as the
        # deploy seed, a different entry point, driven by the tenants service's
        # `TenantCreated`. The writes are conditional, so a replay is a no-op.
        tenant_seed_log_group = logs.LogGroup(
            self,
            "SeedTenantSearchProfileLogGroup",
            log_group_name=(
                f"/aws/lambda/{resource_prefix}-{environment}-search-profile-tenant-seed"
            ),
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        tenant_seed_fn = lambda_.Function(
            self,
            "SeedTenantSearchProfileFn",
            function_name=f"{resource_prefix}-{environment}-search-profile-tenant-seed",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            code=lambda_.Code.from_asset(str(handler_path)),
            handler="handler.tenant_created_handler",
            timeout=Duration.minutes(2),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Seeds the default Search Profile for a newly created tenant",
            log_group=tenant_seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "search-profile-tenant-seed",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                EnvVars.SEARCH_CONFIG_TABLE_NAME: self._search_config_table.table_name,
                "CONFIG_TABLE_NAME": ResourceNames.table_name(
                    "config", environment, resource_prefix
                ),
            },
        )
        tenant_seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                # Query: the seed reads a projection's latest binding revision to carry
                # seeded system bindings forward (_carry_seed_bindings_forward).
                actions=["dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"],
                resources=[
                    self._search_config_table.table_arn,
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/"
                    f"{ResourceNames.table_name('config', environment, resource_prefix)}",
                ],
            )
        )
        app_bus_rule(
            self,
            "TenantCreatedSeedSearchProfileRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "TenantSeedEventBus", self._props.event_bus_name
            ),
            description="Seeds the default Search Profile when a tenant is created",
            event_pattern=events.EventPattern(
                source=[TenantsConst.EVENT_SOURCE],
                detail_type=[TenantsConst.TENANT_CREATED],
            ),
            targets=[AppBusTarget.function(tenant_seed_fn, retry_attempts=8)],
        )

    def _observability(self):
        """Cached observability wiring.

        ``import_observability`` CREATES a construct, so calling it twice in one
        stack collides on the construct id. Both projection workers need the same
        alarm topic and escalator, so the lookup is memoized here.
        """
        if getattr(self, "_observability_cache", None) is None:
            self._observability_cache = import_observability(
                self,
                resource_prefix=self._props.resource_prefix,
                environment=self._props.environment,
            )
        return self._observability_cache

    def _create_derive_bindings_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        """Derives field bindings from a content-index reconcile run.

        In the VPC and on the ``search`` FGAC role: its one OpenSearch call is a field
        mapping read on the tenant's read aliases, which that role may make and nothing
        more. It writes no mapping.
        """
        worker = factory.worker_function(
            "DeriveBindingsFn",
            entry="backend/src/search/workers/derive_bindings",
            handler="handler.handler",
            function_name="derive-bindings",
            description=(
                "Derives search field bindings from a content-index reconcile run and "
                "announces each new binding revision"
            ),
            domain_layer=self._search_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._search_os_role,
            vpc=True,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "api/**"],
            environment_variables={
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": Stack.of(self).region,
                # The worker mints the next BINDINGPROJECTION# revision, without which a
                # mapped field is still unreachable: every clause resolves through a
                # binding.
                EnvVars.SEARCH_CONFIG_TABLE_NAME: self._search_config_table.table_name,
            },
        )
        # Read to carry forward the active revision's bindings, write to publish the next one.
        self._search_config_table.grant_read_write_data(worker.function)
        events.EventBus.from_event_bus_name(
            self, "DeriveBindingsOutBus", self._props.event_bus_name
        ).grant_put_events_to(worker.function)
        return worker

    def _wire_derive_bindings_events(self) -> None:
        """Route ``ContentIndexReconciled`` → SQS → the derive-bindings worker.

        Through a queue so a transient OpenSearch failure is retried and a poison message
        lands in a DLQ instead of being dropped: a lost run leaves a field unbound until the
        next 15-minute sweep, with nothing else to say so.
        """
        observability = self._observability()
        queue = ManagedQueue(
            self,
            "DeriveBindings",
            ManagedQueueProps(
                name="derive-bindings",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        self._derive_bindings_fn.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=10, report_batch_item_failures=True)
        )
        app_bus_rule(
            self,
            "ContentIndexReconciledRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "DeriveBindingsEventBus", self._props.event_bus_name
            ),
            description="Routes content-index reconcile runs to search binding derivation",
            event_pattern=events.EventPattern(
                source=[ContentIndexConst.EVENT_SOURCE],
                detail_type=[ContentIndexConst.RECONCILED_DETAIL_TYPE],
            ),
            targets=[AppBusTarget.queue(queue)],
        )

    # -----------------------------------------------------------------
    # Saved matches
    # -----------------------------------------------------------------

    def _category_role(self, construct_id: str, category: str) -> iam.IRole:
        """The FGAC category role ``DataPlaneStack`` registered for one saved-match worker."""
        arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                self._props.resource_prefix, self._props.environment, category
            ),
        )
        return import_same_account_role(self, construct_id, arn)

    def _create_saved_matches_table(self) -> dynamodb.ITable:
        """``search-saved-matches``: the rule documents Collections registers, and their count.

        ``PK = TENANT#{tenant}``, ``SK = SAVEDMATCH#{ownerRef}`` (and one ``SAVEDMATCHCOUNT``
        row per tenant that backs the limit). The source of truth the percolator index is
        rebuilt from, so it has point-in-time recovery and a retain-on-delete default from the
        table construct; the index it drives is derived and can be rebuilt from it.

        The stream carries both images: the registrar needs the new image to register and the
        old image (id and version) to remove a document after the row is gone.
        """
        table_construct = DynamoDBTable(
            self,
            "SearchSavedMatchesTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.SEARCH_SAVED_MATCHES_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[],
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}/search-saved-matches"
                ),
            ),
        )
        return table_construct.table

    def _saved_match_worker(
        self,
        factory: LambdaFactory,
        construct_id: str,
        *,
        function_name: str,
        entry: str,
        category: str,
        description: str,
        extra_environment: dict[str, str] | None = None,
    ) -> PythonLambdaConstruct:
        """One saved-match worker in the VPC, on the FGAC role of its own category."""
        return factory.worker_function(
            construct_id,
            entry=entry,
            handler="handler.handler",
            function_name=function_name,
            description=description,
            domain_layer=self._search_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._category_role(f"{construct_id}OsRole", category),
            vpc=True,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "api/**"],
            environment_variables={
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": Stack.of(self).region,
                EnvVars.SEARCH_SAVED_MATCHES_TABLE_NAME: self._saved_matches_table.table_name,
                **(extra_environment or {}),
            },
        )

    def _wire_saved_matches(self, factory: LambdaFactory) -> None:
        """The table, the registrar on its stream and the re-registrar on reconcile runs."""
        self._saved_matches_table = self._create_saved_matches_table()
        observability = self._observability()

        # ── Registrar: table stream → percolator index ───────────────────
        self._register_saved_match_fn = self._saved_match_worker(
            factory,
            "RegisterSavedMatchFn",
            function_name="register-saved-match",
            entry="backend/src/search/workers/register_saved_match",
            category=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_REGISTER,
            description="Registers a saved match in the tenant's percolator index from the table stream",
        )
        # Stream read is granted by the event source. A rule that no longer validates is
        # marked failed on its row (one conditional update) and announced with SavedMatchFailed.
        self._saved_matches_table.grant(
            self._register_saved_match_fn.function, "dynamodb:UpdateItem"
        )
        events.EventBus.from_event_bus_name(
            self, "RegisterSavedMatchOutBus", self._props.event_bus_name
        ).grant_put_events_to(self._register_saved_match_fn.function)
        stream_dlq = ManagedDeadLetterQueue(
            self,
            "RegisterSavedMatchDlq",
            props=ManagedDeadLetterQueueProps(
                name="register-saved-match",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
            ),
        )
        self._register_saved_match_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._saved_matches_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                max_batching_window=Duration.seconds(2),
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(stream_dlq.queue),
                # Only saved-match rows; the count row never invokes the function.
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "dynamodb": {
                                "Keys": {"SK": {"S": lambda_.FilterRule.begins_with("SAVEDMATCH#")}}
                            }
                        }
                    )
                ],
            )
        )

        # ── Re-registrar: ContentIndexReconciled → queue → rebuild ───────
        self._reregister_saved_matches_fn = self._saved_match_worker(
            factory,
            "ReregisterSavedMatchesFn",
            function_name="reregister-saved-matches",
            entry="backend/src/search/workers/reregister_saved_matches",
            category=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_REREGISTER,
            description="Rebuilds a tenant's saved matches against the current percolator mapping",
        )
        # Reads every row of one tenant. It writes only the failure mark of a rule that no
        # longer validates, and announces it with SavedMatchFailed.
        self._saved_matches_table.grant(
            self._reregister_saved_matches_fn.function,
            "dynamodb:Query",
            "dynamodb:GetItem",
            "dynamodb:UpdateItem",
        )
        events.EventBus.from_event_bus_name(
            self, "ReregisterSavedMatchesOutBus", self._props.event_bus_name
        ).grant_put_events_to(self._reregister_saved_matches_fn.function)
        queue = ManagedQueue(
            self,
            "ReregisterSavedMatches",
            ManagedQueueProps(
                name="reregister-saved-matches",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        self._reregister_saved_matches_fn.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=10, report_batch_item_failures=True)
        )
        app_bus_rule(
            self,
            "SavedMatchContentIndexReconciledRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SavedMatchEventBus", self._props.event_bus_name
            ),
            description="Routes content-index reconcile runs to saved-match re-registration",
            event_pattern=events.EventPattern(
                source=[ContentIndexConst.EVENT_SOURCE],
                detail_type=[ContentIndexConst.RECONCILED_DETAIL_TYPE],
            ),
            targets=[AppBusTarget.queue(queue)],
        )

        self._wire_saved_match_evaluator(factory, observability)
        # ── Backfill: job row + queue → scan the content index → events ─
        self._wire_saved_match_backfill(factory)
        # ── Erasure: TenantDeletionRequested → queue → delete rows and index → ack ─
        self._wire_saved_match_erasure(factory)

        # ── The registration routes (the API Lambda) ─────────────────────
        # Get, put, update and delete rows: the routes read the stored version, write a row
        # with its count in one transaction, and delete a row with its count. No query and no
        # stream access: the percolator index is never touched by the API.
        self._saved_matches_table.grant(
            self._api_fn.function,
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
            "dynamodb:DeleteItem",
        )
        self._api_fn.function.add_environment(
            EnvVars.SEARCH_SAVED_MATCHES_TABLE_NAME, self._saved_matches_table.table_name
        )
        self._api_fn.function.add_environment(
            EnvVars.SEARCH_SAVED_MATCH_TENANT_LIMIT,
            str(SearchSvcConst.SAVED_MATCH_DEFAULT_TENANT_LIMIT),
        )

    def _create_saved_match_state_table(self) -> dynamodb.ITable:
        """``search-saved-match-state``: which saved matches each document last satisfied.

        ``PK = TENANT#{tenant}``, ``SK = DOC#{kind}#{documentId}``. One row per document that
        a tenant with saved matches has written, rewritten when its matches change. No stream
        and no secondary index: the match worker reads and writes one row by key. It is
        derived data (a lost row costs one re-evaluation of a document and a repeated hit,
        never a wrong inclusion), so it is not point-in-time recovered beyond the construct's
        default.
        """
        return DynamoDBTable(
            self,
            "SearchSavedMatchStateTable",
            props=DynamoDBTableProps(
                table_name=DynamoConst.SEARCH_SAVED_MATCH_STATE_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[],
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=(
                    f"/{self._props.resource_prefix}/{self._props.environment}"
                    "/search-saved-match-state"
                ),
            ),
        ).table

    def _wire_saved_match_evaluator(self, factory: LambdaFactory, observability) -> None:
        """Document events → queue → the match worker → ``SavedMatchHit`` / ``SavedMatchMiss``.

        ``DocumentIndexed`` and ``DocumentDeleted`` come from Assets and Entities (and from the
        Indexes mapping backfill, under the Assets and Entities sources). A buffered
        subscription gives the worker a queue with a dead-letter queue, a backlog alarm and
        partial-batch failures. The worker's concurrency is bounded across all tenants: one
        percolation costs every saved match of its tenant, so a burst of document writes must
        not reach the domain unthrottled.
        """
        name = SearchSvcConst.SAVED_MATCH_EVALUATOR_NAME
        self._saved_match_state_table = self._create_saved_match_state_table()
        self._saved_match_evaluator_fn = self._saved_match_worker(
            factory,
            "EvaluateSavedMatchesFn",
            function_name=name,
            entry="backend/src/search/workers/saved_match",
            category=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_EVALUATE,
            description="Percolates a changed document against its tenant's saved matches and emits hits and misses",
            extra_environment={
                EnvVars.SEARCH_SAVED_MATCH_STATE_TABLE_NAME: (
                    self._saved_match_state_table.table_name
                ),
            },
        )
        function = self._saved_match_evaluator_fn.function
        # Saved-match rows and the count row are read (the tenant has any, and the version
        # each lost match is registered at); the state rows are read, written and cleared.
        # It never writes a saved match.
        self._saved_matches_table.grant(function, "dynamodb:GetItem")
        self._saved_match_state_table.grant(
            function, "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem"
        )
        # It emits SavedMatchHit and SavedMatchMiss. Without this grant every evaluation of a
        # matching document fails at publish, and no hit reaches the consumers.
        events.EventBus.from_event_bus_name(
            self, "EvaluateSavedMatchesOutBus", self._props.event_bus_name
        ).grant_put_events_to(function)

        self._saved_match_evaluator_subscription = BufferedSubscription(
            self,
            "EvaluateSavedMatchesSubscription",
            BufferedSubscriptionProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                event_bus=events.EventBus.from_event_bus_name(
                    self, "SavedMatchEvaluatorEventBus", self._props.event_bus_name
                ),
                event_pattern=events.EventPattern(
                    source=list(SearchSvcConst.DOCUMENT_EVENT_SOURCES),
                    detail_type=[
                        SearchSvcConst.EventTypes.DOCUMENT_INDEXED,
                        SearchSvcConst.EventTypes.DOCUMENT_DELETED,
                    ],
                ),
                function=function,
                observability=observability,
                max_concurrency=SearchSvcConst.SAVED_MATCH_EVALUATOR_MAX_CONCURRENCY,
            ),
        )

        def metric(metric_name: str, statistic: str) -> cloudwatch.Metric:
            return cloudwatch.Metric(
                namespace=SearchSvcConst.METRIC_NAMESPACE,
                metric_name=metric_name,
                dimensions_map={"service": name},
                statistic=statistic,
                period=Duration.minutes(1),
            )

        prefix = f"{self._props.resource_prefix}-{self._props.environment}-{name}"
        # Event time to evaluation: how far behind the document stream the saved matches are.
        # Missing data is not breaching: an idle tenant base emits no datapoints.
        self._saved_match_lag_alarm = cloudwatch.Alarm(
            self,
            "SavedMatchLagAlarm",
            alarm_name=f"{prefix}-lag",
            alarm_description=(
                "Saved-match evaluation is more than "
                f"{SearchSvcConst.SAVED_MATCH_LAG_ALARM_SECONDS}s behind document writes at "
                "p99, so a collection rule shows a new match that late. Check the worker's "
                "errors and throttles, the queue's age and the OpenSearch domain's load."
            ),
            metric=metric("SavedMatchLagSeconds", "p99"),
            threshold=SearchSvcConst.SAVED_MATCH_LAG_ALARM_SECONDS,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=3,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._saved_match_lag_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )
        # A record the worker could not apply (malformed, index behind, bus refusal, storage
        # error). It is retried and then dead-lettered, which the dead-letter alarms report;
        # this fires on the first failure so the cause is seen before the retries run out.
        self._saved_match_failed_alarm = cloudwatch.Alarm(
            self,
            "SavedMatchEventFailedAlarm",
            alarm_name=f"{prefix}-failed",
            alarm_description=(
                "The saved-match worker failed to apply a document event. It is retried, then "
                "dead-lettered; inspect the dead-letter queue and the worker's logs."
            ),
            metric=metric("SavedMatchEventFailed", "Sum"),
            threshold=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._saved_match_failed_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )

    def _wire_saved_match_backfill(self, factory: LambdaFactory) -> None:
        """The backfill worker and the queue that drives it.

        A job is one row in the saved-match table and a chain of queue messages: a message runs
        a bounded slice (at most 20 pages, and it stops with 90 seconds left) and sends the next.
        A worker killed mid-slice leaves its message to reappear after the visibility timeout,
        and the job resumes from its checkpoint. The queue's dead-letter queue holds a message
        whose job could not be marked failed.
        """
        observability = self._observability()
        worker = self._saved_match_worker(
            factory,
            "BackfillSavedMatchFn",
            function_name="backfill-saved-match",
            entry="backend/src/search/workers/backfill_saved_match",
            category=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_BACKFILL,
            description="Streams the documents that already match a saved match as SavedMatchHit events",
            extra_environment={
                EnvVars.SEARCH_SAVED_MATCH_STATE_TABLE_NAME: (
                    self._saved_match_state_table.table_name
                ),
            },
        )
        self._backfill_saved_match_fn = worker
        self._saved_match_backfill_queue = ManagedQueue(
            self,
            "BackfillSavedMatch",
            ManagedQueueProps(
                name="backfill-saved-match",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Above the function's five-minute timeout, so a running slice is never
                # delivered twice; a killed one reappears after this.
                visibility_timeout=Duration.seconds(360),
                max_receive_count=SearchSvcConst.SAVED_MATCH_BACKFILL_MAX_ATTEMPTS,
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        queue = self._saved_match_backfill_queue
        # Reads the saved match and the job row, and moves the job's checkpoint and state.
        self._saved_matches_table.grant(worker.function, "dynamodb:GetItem", "dynamodb:UpdateItem")
        # Each hit is recorded in the match worker's per-document state, so a later document
        # event does not repeat it and a later miss is emitted. It writes a row or one of its
        # entries, never reads or deletes one.
        self._saved_match_state_table.grant(
            worker.function, "dynamodb:UpdateItem", "dynamodb:PutItem"
        )
        events.EventBus.from_event_bus_name(
            self, "BackfillSavedMatchOutBus", self._props.event_bus_name
        ).grant_put_events_to(worker.function)
        worker.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=1, report_batch_item_failures=True)
        )
        # The worker sends the next slice's message; the API starts a job and retries it.
        queue.grant_send_messages(worker.function)
        queue.grant_send_messages(self._api_fn.function)
        for fn in (worker.function, self._api_fn.function):
            fn.add_environment(EnvVars.SEARCH_SAVED_MATCH_BACKFILL_QUEUE_URL, queue.queue_url)

    def _wire_saved_match_erasure(self, factory: LambdaFactory) -> None:
        """``TenantDeletionRequested`` → managed queue (DLQ + alarms) → the erasure worker.

        The worker deletes the tenant's rows from the saved-match, match-state and search-config
        tables (one partition each, read by key, resumed on redelivery), deletes its percolator
        index and
        acknowledges with ``TenantDataErased{domain: search-saved-matches}``. It runs on its own
        OpenSearch category role, which may delete ``saved-matches_*`` indexes and do nothing
        else there. It is the only role besides the API that may delete saved-match rows, and the
        only one that may delete match-state rows.
        """
        observability = self._observability()
        name = SearchSvcConst.SAVED_MATCH_ERASURE_NAME
        worker = self._saved_match_worker(
            factory,
            "EraseSavedMatchesFn",
            function_name=name,
            entry="backend/src/search/workers/tenant_erasure",
            category=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_ERASURE,
            description="Erases a deleted tenant's saved matches, match state and percolator index",
            extra_environment={
                EnvVars.SEARCH_SAVED_MATCH_STATE_TABLE_NAME: (
                    self._saved_match_state_table.table_name
                ),
                EnvVars.SEARCH_CONFIG_TABLE_NAME: self._search_config_table.table_name,
            },
        )
        self._saved_match_erasure_fn = worker
        # Read the tenant's partition and delete its rows; nothing is written or updated.
        for table in (
            self._saved_matches_table,
            self._saved_match_state_table,
            self._search_config_table,
        ):
            table.grant(
                worker.function, "dynamodb:Query", "dynamodb:BatchWriteItem", "dynamodb:DeleteItem"
            )
        bus = events.EventBus.from_event_bus_name(
            self, "EraseSavedMatchesOutBus", self._props.event_bus_name
        )
        # It acknowledges with ``TenantDataErased``.
        bus.grant_put_events_to(worker.function)
        self._saved_match_erasure_subscription = BufferedSubscription(
            self,
            "EraseSavedMatchesSubscription",
            BufferedSubscriptionProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                event_bus=bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.tenants"],
                    detail_type=["TenantDeletionRequested"],
                ),
                function=worker.function,
                observability=observability,
                # One tenant per invocation: each run may use the whole timeout.
                batch_size=1,
                max_concurrency=2,
                # A large tenant resumes on each redelivery; give it room to finish.
                max_receive_count=20,
            ),
        )

    def _wire_profile_projection_events(self) -> None:
        """Route Config's profile lifecycle events → SQS → profile projector.

        A ManagedQueue with a DLQ and its own depth alarm, partial batch failures
        reported, plus a worker-errors alarm. A silently failing projector would
        leave Search serving stale profiles, which is precisely the invisible
        failure this feature exists to remove.
        """
        observability = self._observability()
        queue = ManagedQueue(
            self,
            "SearchProfiles",
            ManagedQueueProps(
                name="search-profiles",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="search",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        self._profile_projection_fn.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=10, report_batch_item_failures=True)
        )

        self._profile_projection_error_alarm = cloudwatch.Alarm(
            self,
            "SearchProfileProjectorErrorsAlarm",
            alarm_description=(
                "Search-profile projection worker is throwing errors — Search is "
                "serving a stale profile read model"
            ),
            metric=self._profile_projection_fn.function.metric_errors(
                period=Duration.minutes(5),
                statistic="Sum",
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._profile_projection_error_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )

        # Detail-types come from the shared registry, never a literal.
        # Config's own EventTypes mirror is used for the CDK-side pattern because
        # CDK cannot import the Lambda layer.
        app_bus_rule(
            self,
            "SearchProfileEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SearchProfileEventBus", self._props.event_bus_name
            ),
            description=(
                "Routes Config's Search Profile lifecycle events to the profile projection worker"
            ),
            event_pattern=events.EventPattern(
                source=[ConfigSvcConst.EVENT_SOURCE],
                detail_type=[
                    ConfigSvcConst.EventTypes.SEARCH_PROFILE_PUBLISHED,
                    ConfigSvcConst.EventTypes.SEARCH_PROFILE_DEGRADED,
                    ConfigSvcConst.EventTypes.SEARCH_PROFILE_BLOCKED,
                    ConfigSvcConst.EventTypes.SEARCH_PROFILE_ARCHIVED,
                    ConfigSvcConst.EventTypes.SEARCH_PROFILE_DELETED,
                    ConfigSvcConst.EventTypes.SEARCH_DEFAULT_PROFILE_CHANGED,
                ],
            ),
            targets=[AppBusTarget.queue(queue)],
        )

    # -----------------------------------------------------------------
    # Bedrock managed Knowledge Base provider plane
    # -----------------------------------------------------------------

    def _wire_bedrock_kb_plane(self, factory: LambdaFactory) -> None:
        """The per-tenant Bedrock Knowledge Base provider: role, worker, API grants.

        Supported only in the Regions where TwelveLabs Marengo Embed 3.0 is offered
        IN-REGION (``SearchService.BedrockKnowledgeBase.SUPPORTED_REGIONS``). The
        stack still deploys the plane elsewhere — the role and worker are inert
        without a provider row — and the API refuses creation with
        ``UNSUPPORTED_REGION`` while the UI renders the option disabled. Deploying
        it unconditionally keeps the stack shape identical across Regions, so a
        template diff never depends on where it was synthesised.
        """
        resource_prefix = self._props.resource_prefix
        environment = self._props.environment
        kb_const = SearchSvcConst.BedrockKnowledgeBase

        derived_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.derived_bucket_name(resource_prefix, environment)
        )
        supplemental_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, kb_const.SSMPaths.supplemental_bucket_name(resource_prefix, environment)
        )
        mirror_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, kb_const.SSMPaths.source_bucket_name(resource_prefix, environment)
        )
        derived_arn = f"arn:aws:s3:::{derived_bucket_name}"
        supplemental_arn = f"arn:aws:s3:::{supplemental_bucket_name}"
        mirror_arn = f"arn:aws:s3:::{mirror_bucket_name}"

        # The ONE service role every tenant's KB assumes. Bedrock's trust is
        # conditioned on this account and on KB ARNs in this account/Region, so a
        # KB created in another account cannot borrow it. Reads are scoped to
        # ``tenant/*`` on Derived: the per-tenant confinement is the data source's
        # inclusion prefix, not this role — one role for the deployment is the
        # decision recorded in the feature notes (a runtime role per tenant would
        # carry a CloudFormation permissions boundary and block ``cdk destroy``).
        self._kb_service_role = iam.Role(
            self,
            "SearchKbServiceRole",
            role_name=f"{resource_prefix}-{environment}-{kb_const.SERVICE_ROLE}",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:{self.partition}:bedrock:{self.region}:{self.account}:knowledge-base/*"
                        )
                    },
                },
            ),
            description="Assumed by per-tenant Bedrock managed Knowledge Bases (Marengo 3.0)",
        )
        # A geographic profile routes the call to a destination Region chosen by
        # Bedrock, and the foundation model must be granted there too: us. from
        # us-east-1 can land in us-east-1, us-east-2 or us-west-2, and eu. from
        # eu-west-1 in any of six EU Regions.
        model_arns = [kb_const.embedding_model_arn(self.region, self.partition)]
        for prefix in BedrockModels.geo_preference(self.region):
            for destination in BedrockModels.destination_regions(
                BedrockModels.MARENGO_EMBED_3, prefix, self.region
            ):
                arn = kb_const.embedding_model_arn(destination, self.partition)
                if arn not in model_arns:
                    model_arns.append(arn)
        self._kb_service_role.add_to_policy(
            iam.PolicyStatement(
                sid="InvokeMarengoForEmbeddings",
                # Sync for query-time embedding, async for ingestion — a native
                # multimodal KB uses both. The geo inference profile is included
                # because some Regions route the SYNC call through it.
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:StartAsyncInvoke",
                    "bedrock:GetAsyncInvoke",
                    "bedrock:ListAsyncInvokes",
                ],
                resources=[
                    *model_arns,
                    f"arn:{self.partition}:bedrock:{self.region}:{self.account}:inference-profile/"
                    f"*.{kb_const.EMBEDDING_MODEL_ID}",
                    f"arn:{self.partition}:bedrock:{self.region}:{self.account}:async-invoke/*",
                ],
            )
        )
        # The KB's data source is the proxy MIRROR bucket (kb-source/{tenant}/…), not
        # Derived: the connector filters by prefix only, so the mirror's layout is the
        # file-type filter. See infra/kb_source_mirror.py in the search domain.
        self._kb_service_role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadMirroredProxies",
                actions=["s3:GetObject", "s3:ListBucket"],
                resources=[mirror_arn, f"{mirror_arn}/{kb_const.KB_SOURCE_PREFIX}*"],
                conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
            )
        )
        self._kb_service_role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadWriteSupplementalStorage",
                actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"],
                resources=[supplemental_arn, f"{supplemental_arn}/*"],
                conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
            )
        )
        ssm.StringParameter(
            self,
            "SearchKbServiceRoleArnParam",
            parameter_name=kb_const.SSMPaths.service_role_arn(resource_prefix, environment),
            string_value=self._kb_service_role.role_arn,
            description="Service role assumed by per-tenant Bedrock knowledge bases",
        )

        kb_env = {
            EnvVars.SEARCH_CONFIG_TABLE_NAME: self._search_config_table.table_name,
            EnvVars.SEARCH_KB_SERVICE_ROLE_ARN: self._kb_service_role.role_arn,
            EnvVars.SEARCH_KB_SUPPLEMENTAL_BUCKET: supplemental_bucket_name,
            EnvVars.SEARCH_KB_SOURCE_BUCKET: derived_bucket_name,
            EnvVars.SEARCH_KB_MIRROR_BUCKET: mirror_bucket_name,
            # The sweeper's tag value and every physical name's prefix.
            EnvVars.SEARCH_KB_DEPLOYMENT: f"{resource_prefix}-{environment}",
            # CreateDataSource needs the source bucket's owner account. Injected rather
            # than looked up so the worker makes no STS call on every invocation.
            "AWS_ACCOUNT_ID": self.account,
        }

        # The provisioning worker. Outside the VPC: it talks to Bedrock, S3 and
        # DynamoDB only. Sized for CreateKnowledgeBase + CreateDataSource +
        # StartIngestionJob, each of which returns quickly; the KB's own ACTIVE
        # transition is polled by a LATER invocation, not awaited here.
        self._kb_provisioner_fn = factory.worker_function(
            "SearchKbProvisionerFn",
            entry="backend/src/search/workers/provision_search_provider",
            handler="handler.handler",
            function_name="search-kb-provisioner",
            description=(
                "Provisions, syncs and deletes the per-tenant Bedrock managed Knowledge "
                "Base behind the bedrock_managed_kb search provider"
            ),
            domain_layer=self._search_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables=kb_env,
            # BACKGROUND (default): 5 minutes. Each Bedrock call returns quickly; the
            # KB's own ACTIVE transition is polled by a later invocation, not awaited.
        )
        self._search_config_table.grant_read_write_data(self._kb_provisioner_fn.function)
        # The worker polls an ingestion job by sending ITSELF a delayed message on its own
        # queue (Lambda -> SQS -> same Lambda), until Bedrock reports the job finished.
        # Lambda's recursive-loop detection treats that as a runaway loop and, after ~16
        # hops, drops the message (`RecursiveInvocationsDropped`) — which is exactly how the
        # poll chain "stopped for no reason" on a test deployment, twice, leaving the row IN_PROGRESS
        # after the job had completed: at 19:49/19:55/20:01 on 2026-09-24 and
        # 07:26/07:32/07:38 on 2026-09-26, each ~16 polls in. Any job longer than ~8
        # minutes hit it. The loop is intentional and ends when the job does; the
        # auto-sync debounce uses the same self-send.
        self._kb_provisioner_fn.function.node.default_child.add_property_override(
            "RecursiveLoop", "Allow"
        )
        # READ on the assets table, for the mirror's liveness check (see
        # `workers/provision_search_provider/live_assets.py`): a permanently deleted asset
        # leaves its proxies in Derived, and without this they were re-embedded on every
        # sync. Imported by its deterministic name rather than a cross-stack reference, so
        # this stack neither depends on nor waits for the Asset Service — the same pattern
        # the asset indexer uses for the entities table.
        # With its ENCRYPTION KEY: the assets table uses the core customer-managed key, and a
        # table imported by name alone grants DynamoDB read but not `kms:Decrypt` — the scan
        # then fails with AccessDeniedException ("KMS key access denied") and the mirror
        # silently falls back to re-embedding purged assets. Seen on a test deployment.
        assets_table_for_kb = dynamodb.Table.from_table_attributes(
            self,
            "AssetsTableForKbMirror",
            table_name=f"{resource_prefix}-{environment}-{DynamoConst.ASSETS_TABLE}",
            encryption_key=kms.Key.from_key_arn(
                self,
                "AssetsTableKeyForKbMirror",
                ssm.StringParameter.value_for_string_parameter(
                    self, SSMPaths.core_kms_key_arn(resource_prefix, environment)
                ),
            ),
        )
        assets_table_for_kb.grant_read_data(self._kb_provisioner_fn.function)
        self._kb_provisioner_fn.function.add_environment(
            "ASSETS_TABLE_NAME", assets_table_for_kb.table_name
        )
        self._kb_provisioner_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ManageTenantKnowledgeBases",
                actions=[
                    "bedrock:CreateKnowledgeBase",
                    "bedrock:GetKnowledgeBase",
                    "bedrock:DeleteKnowledgeBase",
                    "bedrock:TagResource",
                    "bedrock:CreateDataSource",
                    "bedrock:GetDataSource",
                    "bedrock:DeleteDataSource",
                    "bedrock:StartIngestionJob",
                    "bedrock:GetIngestionJob",
                    "bedrock:ListIngestionJobs",
                ],
                resources=[
                    f"arn:{self.partition}:bedrock:{self.region}:{self.account}:knowledge-base/*"
                ],
            )
        )
        # CreateKnowledgeBase requires the caller to PassRole the service role, and
        # only to Bedrock. Without the service condition this Lambda could hand the
        # role to anything that accepts one.
        self._kb_provisioner_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PassKbServiceRoleToBedrock",
                actions=["iam:PassRole"],
                resources=[self._kb_service_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "bedrock.amazonaws.com"}},
            )
        )
        # The worker MIRRORS the tenant's proxies from Derived into the supplemental
        # bucket's `kb-source/` prefix before each sync (the managed connector filters
        # by prefix only — see infra/kb_source_mirror.py), and purges both that prefix
        # and Bedrock's processed content when a provider is deleted.
        self._kb_provisioner_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadDerivedProxiesForMirror",
                actions=["s3:ListBucket", "s3:GetObject", "s3:GetObjectTagging"],
                resources=[derived_arn, f"{derived_arn}/tenant/*"],
            )
        )
        self._kb_provisioner_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteKbSourceMirror",
                actions=[
                    "s3:ListBucket",
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:PutObjectTagging",
                    "s3:DeleteObject",
                ],
                resources=[mirror_arn, f"{mirror_arn}/{kb_const.KB_SOURCE_PREFIX}*"],
            )
        )
        self._kb_provisioner_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PurgeDeletedKbSupplementalContent",
                actions=["s3:ListBucket", "s3:DeleteObject"],
                resources=[
                    supplemental_arn,
                    f"{supplemental_arn}/{kb_const.SUPPLEMENTAL_KB_PREFIX}*",
                ],
            )
        )

        # Provider lifecycle events → SQS → worker. Same shape as the profile
        # projector: a ManagedQueue with a DLQ and depth alarm, partial batch
        # failures reported, a worker-errors alarm.
        observability = self._observability()
        queue = ManagedQueue(
            self,
            "SearchProviders",
            ManagedQueueProps(
                name="search-providers",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="search",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Just over the worker's 5-minute timeout. Each step is one quick
                # Bedrock call (the row is the checkpoint, so a redelivery cannot mint a
                # second KB), and the poll chain is paced by DELAYED sends: the Lambda
                # SQS poller over-fetches and can hold a poll message invisible until this
                # timeout elapses, so 30 minutes here stalled a READY transition for 30
                # minutes on a dev account.
                visibility_timeout=Duration.minutes(6),
                removal_policy=self._props.removal_policy,
            ),
        ).queue
        self._kb_provisioner_fn.function.add_event_source(
            lambda_events.SqsEventSource(queue, batch_size=1, report_batch_item_failures=True)
        )
        # The worker paces its own polls by sending DELAYED messages to this queue —
        # EventBridge has no delivery delay, and a KB spends minutes in CREATING.
        queue.grant_send_messages(self._kb_provisioner_fn.function)
        self._kb_provisioner_fn.function.add_environment(
            EnvVars.SEARCH_KB_PROVISIONER_QUEUE_URL, queue.queue_url
        )
        self._kb_provisioner_error_alarm = cloudwatch.Alarm(
            self,
            "SearchKbProvisionerErrorsAlarm",
            alarm_description=(
                "Bedrock knowledge-base provisioning worker is throwing errors — a tenant's "
                "search provider is stuck provisioning, syncing or deleting"
            ),
            metric=self._kb_provisioner_fn.function.metric_errors(
                period=Duration.minutes(5), statistic="Sum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._kb_provisioner_error_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )
        app_bus_rule(
            self,
            "SearchProviderEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SearchProviderEventBus", self._props.event_bus_name
            ),
            description="Routes search-provider lifecycle events to the KB provisioning worker",
            event_pattern=events.EventPattern(
                source=[SearchSvcConst.EVENT_SOURCE],
                detail_type=[
                    SearchSvcConst.EventTypes.SEARCH_PROVIDER_REQUESTED,
                    SearchSvcConst.EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED,
                    SearchSvcConst.EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED,
                ],
            ),
            targets=[AppBusTarget.queue(queue)],
        )
        # A new proxy anywhere in the tenant arms an AUTOMATIC sync. The knowledge base
        # reads a mirror of the tenant's proxies, so a connector added after the KB exists
        # was invisible to it until someone pressed "Sync now". Routing the asset domain's
        # `RepresentationRegistered` here lets the worker debounce those arrivals into one
        # ingestion job once they stop (see `on_representation_registered`). The worker
        # filters to `proxy/*` purposes itself, so the rule stays a plain detail-type
        # match rather than a content filter EventBridge would evaluate per event.
        app_bus_rule(
            self,
            "SearchProviderProxyRegisteredRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SearchProviderProxyEventBus", self._props.event_bus_name
            ),
            description="Arms a debounced knowledge-base sync when a tenant gains a new proxy",
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=["RepresentationRegistered"],
            ),
            targets=[AppBusTarget.queue(queue)],
        )
        # A deleted tenant's knowledge base goes with the tenant. Same queue, same
        # worker: the handler translates the tenants domain's cascade-erasure event
        # into a deletion of whatever provider the tenant holds. Without this the KB
        # would outlive its tenant, billing for vectors nobody can query, until the
        # deployment itself was swept.
        app_bus_rule(
            self,
            "SearchProviderTenantDeletionRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SearchProviderTenantEventBus", self._props.event_bus_name
            ),
            description="Tears down a deleted tenant's Bedrock knowledge base provider",
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"],
                detail_type=["TenantDeletionRequested"],
            ),
            targets=[AppBusTarget.queue(queue)],
        )

        # The API: publishes the lifecycle events, reads KB/ingestion status for the
        # provider detail view, and queries the KB on the search path. Retrieve is the
        # only runtime call. Both Lambdas publish to the tenant bus — the API the
        # intent events, the worker the terminal outcomes.
        bus_arn = (
            f"arn:aws:events:{self.region}:{self.account}:event-bus/{self._props.event_bus_name}"
        )
        for fn in (self._api_fn.function, self._kb_provisioner_fn.function):
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    sid="PublishSearchProviderEvents",
                    actions=["events:PutEvents"],
                    resources=[bus_arn],
                )
            )
        for key, value in kb_env.items():
            if key != EnvVars.SEARCH_CONFIG_TABLE_NAME:  # already set by the table grant
                self._api_fn.function.add_environment(key, value)
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="QueryTenantKnowledgeBases",
                actions=[
                    "bedrock:Retrieve",
                    "bedrock:GetKnowledgeBase",
                    "bedrock:GetDataSource",
                    "bedrock:GetIngestionJob",
                    "bedrock:ListIngestionJobs",
                ],
                resources=[
                    f"arn:{self.partition}:bedrock:{self.region}:{self.account}:knowledge-base/*"
                ],
            )
        )

    def _grant_models_rerank(self) -> None:
        """`execute-api:Invoke` on the ONE models route the rerank stage calls.

        `POST /v1/models/rerank` and nothing else. Not `*/v1/models/*`: that prefix carries
        the model registry, the prompt catalog and the invocation history, and a search
        request has no business in any of them. It sends a query with candidate documents and
        reads back scores.

        The same caveat the sibling statements carry applies verbatim: every method on the
        shared REST API is `AuthorizationType: CUSTOM`, so API Gateway never evaluates this
        policy — the custom authorizer resolves `X-Source-Service: search-service` against the
        registry ceiling in `api_stack.py`, and `models:invoke` has to be in that item's
        `allowedActions` or the call is refused with a 403. This statement is the
        least-privilege record on the identity, and the boundary that would hold if a method
        were ever moved to `AWS_IAM`.
        """
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/POST/v1/models/rerank",
                ],
            )
        )

    def _grant_collection_read(self) -> None:
        """`execute-api:Invoke` on `GET /v1/collections/{id}`, the `collectionId` filter's
        readability check (`search/infra/collection_access_gateway.py`).

        One method on one path shape. As for the rerank route, API Gateway never evaluates this
        policy (the methods are `CUSTOM`-authorized): the authorizer resolves the call against
        the `search-service` ceiling, which holds `collections:read`, intersected with the
        searching user's own permission. This statement is the least-privilege record.
        """
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/collections/*",
                ],
            )
        )

    def _grant_api_table_permissions(self) -> None:
        """Grant the read API Lambda its access to the search-owned table.

        Read-write rather than read-only: the API both READS the profile model on
        the query path and OWNS Search Profile CRUD
        (``/settings/search/profiles/*``), which writes ``SEARCHPROFILE#`` rows to
        this same table. Profiles are search's own data, so no cross-domain table
        access is involved.

        This used to live in ``_grant_projection_permissions`` alongside the retired
        SEARCHCONFIG projector's grants (plan C.6). It is its own method now because
        it has nothing to do with that worker — deleting the worker must not
        silently take the API's own table access with it.
        """
        self._search_config_table.grant_read_write_data(self._api_fn.function)
        self._api_fn.function.add_environment(
            EnvVars.SEARCH_CONFIG_TABLE_NAME, self._search_config_table.table_name
        )
        # The result-set cache. Read-WRITE because the query path materializes an ordering
        # on a miss and pages from it afterwards; a read-only grant would make every page a
        # miss, which is correct but re-runs the whole pipeline every time.
        self._result_set_table.grant_read_write_data(self._api_fn.function)
        self._api_fn.function.add_environment(
            EnvVars.SEARCH_RESULT_SET_TABLE_NAME, self._result_set_table.table_name
        )
        self._wire_intent_router()

    def _wire_intent_router(self) -> None:
        """Let the query path consult the intent router, once it is installed.

        The router is the runtime model whose package declares the closed
        ``platformBinding: search-intent-router``. Its function name is deterministic, so this stack passes the gateway the
        one ``live`` alias ARN it may invoke and the runtime table to read its Deployment
        from, with no dependency on the model's existence: before it is installed the
        lookup finds nothing and Search follows its no-router path.

        **Routing is OFF unless config turns it on.** The router changes ranking, so
        installing it must not silently reorder every search.

        No result-set grant is added: the cached router answers live in the result-set
        table as a sibling ``ROUTERANSWER#`` item, which the read-write grant above covers.
        """
        props = self._props
        stack = Stack.of(self)
        fn = self._api_fn.function
        fn.add_environment(
            "SEARCH_INTENT_ROUTER_ENABLED", "true" if props.intent_router_enabled else "false"
        )
        fn.add_environment("SEARCH_INTENT_ROUTER_BUDGET_MS", str(props.intent_router_budget_ms))
        fn.add_environment("SEARCH_INTENT_ROUTER_FUNCTION", self._runtime_router_alias_arn(stack))
        fn.add_environment(
            "MODELS_RUNTIME_TABLE_NAME",
            ResourceNames.table_name(
                ModelRuntime.TABLE_NAME, props.environment, props.resource_prefix
            ),
        )
        # The capture flag rides along here only because this is where the search API's
        # diagnostic env is assembled; it is NOT a router setting. It gates a plan field
        # that records what each channel ranked before fusion, which an offline
        # evaluation replays.
        fn.add_environment(
            "SEARCH_PLAN_CHANNEL_RANKS", "true" if props.capture_channel_ranks else "false"
        )
        self._grant_runtime_intent_router()

    def _runtime_router_alias_arn(self, stack: Stack) -> str:
        """``function:{prefix}-{env}-model-search-intent-router:live``, the only router ARN."""
        props = self._props
        router_function = (
            ModelRuntime.runtime_name_prefix(props.environment, props.resource_prefix)
            + ModelRuntime.SEARCH_INTENT_ROUTER_BINDING
        )
        return (
            f"arn:aws:lambda:{stack.region}:{stack.account}:function:"
            f"{router_function}:{ModelRuntime.LIVE_ALIAS}"
        )

    def _grant_runtime_intent_router(self) -> None:
        """Search's runtime-model IAM.

        Two grants, both exact:

        * ``dynamodb:GetItem``/``Query`` on ``models-runtime`` (and its indexes), to read
          the deployment-wide intent-router descriptor and its single home Deployment.
          The table is CMK-encrypted, so ``kms:Decrypt`` through DynamoDB comes with it.
        * ``lambda:InvokeFunction`` on exactly
          ``function:{prefix}-{env}-model-search-intent-router:live`` — the deterministic
          name a package declaring the closed ``platformBinding: search-intent-router``
          installs under. Not a ``model-*`` pattern: Search may reach this one
          model and no other.

        The grant names a function that does not exist yet, and that is intended:
        installation stays explicit (an operator installs the package through the
        runtime API), and until then the descriptor lookup returns unavailable and
        Search follows its existing no-router path. Because the ARN is deterministic,
        installing the router needs no runtime IAM change and no Lambda resource policy.

        The table name is derived (``ResourceNames.table_name``), not read from SSM, so
        this stack takes no dependency on ``ModelRuntimeStack``.
        """
        props = self._props
        stack = Stack.of(self)
        fn = self._api_fn.function
        table_name = ResourceNames.table_name(
            ModelRuntime.TABLE_NAME, props.environment, props.resource_prefix
        )
        table_arn = f"arn:aws:dynamodb:{stack.region}:{stack.account}:table/{table_name}"
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadModelsRuntimeTable",
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[table_arn, f"{table_arn}/index/*"],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="DecryptModelsRuntimeTable",
                actions=["kms:Decrypt"],
                resources=[
                    ssm.StringParameter.value_for_string_parameter(
                        self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
                    )
                ],
                conditions={
                    "StringEquals": {"kms:ViaService": f"dynamodb.{stack.region}.amazonaws.com"}
                },
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="InvokeRuntimeIntentRouter",
                actions=["lambda:InvokeFunction"],
                resources=[self._runtime_router_alias_arn(stack)],
            )
        )

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="SearchServiceStack",
            depends_on=[self._api_fn],
        )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def api_fn(self):
        """The Search API Lambda construct."""
        return self._api_fn

    @property
    def saved_match_state_table(self):
        """The search-owned table of what each document last satisfied."""
        return self._saved_match_state_table

    @property
    def saved_matches_table(self):
        """The search-owned DynamoDB table holding saved-match rule documents."""
        return self._saved_matches_table

    @property
    def search_config_table(self):
        """The search-owned DynamoDB table holding the profile read model."""
        return self._search_config_table
