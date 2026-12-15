"""Nodes Service domain construct.

Creates the Nodes API Lambda, Catalog Seeder custom resource,
and all IAM permissions for the node registry service.

Resources:
- Nodes API Lambda (/nodes) — 256 MB, 35s, Python 3.13, ARM64
- NodeCatalogSeeder CDK Custom Resource (Provider pattern)
- IAM permissions: DynamoDB read for API, read/write for Seeder
- Domain layer (domain-nodes) for shared domain/infra code
- OpenSearch client layer for opensearch-py
- EventBridge PutEvents permission for Seeder

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import CustomResource, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sns as sns

# ``LambdaLayers`` is imported rather than re-spelled: the seeder reads the same
# parameter the NodeAttachableLayers construct writes, and two copies of that path
# is exactly how a grant silently stops matching the thing it is meant to authorise.
from constants import ArtifactsBucket, EnvVars, LambdaLayers
from constants import NodesService as NodesConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.core import ManagedDeadLetterQueue, ManagedDeadLetterQueueProps


@dataclass
class NodesServiceProps:
    """Properties for NodesService construct."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object
    authorizer_id: str
    nodes_table: dynamodb.ITable
    nodes_table_name: str
    opensearch_endpoint: str
    nodes_domain_layer: lambda_.ILayerVersion
    opensearch_layer: lambda_.ILayerVersion
    nodes_os_role: iam.IRole
    event_bus_arn: str
    content_bucket: s3.IBucket
    content_prefix: str
    vpc: object | None = None
    lambda_sg: object | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    content_hash: str | None = None
    # Where the preset-indexer DLQ publishes its depth alarm, and which escalator
    # drains it. Optional so the construct still synths in tests that do not build
    # the observability tier; a DLQ without an alarm is still better than a stream
    # mapping that drops its batch.
    alarm_topic: sns.ITopic | None = None
    escalator_function_arn: str | None = None


class NodesService(Construct):
    """Nodes Service — API Lambda, Catalog Seeder CR, and IAM permissions."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NodesServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=props.vpc,
                lambda_sg=props.lambda_sg,
            ),
        )

        self._create_api_lambda()
        self._create_seeder_custom_resource()
        self._create_preset_search_indexer()
        self._grant_permissions()

    def _create_api_lambda(self) -> None:
        """Create the Nodes API Lambda at /nodes."""
        # Shared REST API base URL (stage "v1") so the API can make SigV4-signed
        # service-to-service calls. Built from the REST API id rather than read
        # from SSM so this construct adds no cross-stack dependency. Connectors,
        # Teams, Users and Integrations all live on THIS api — callers select
        # among them with ServicePaths, not with a variable per destination.
        platform_api_base_url = (
            f"https://{self._props.rest_api.rest_api_id}.execute-api."
            f"{cdk.Stack.of(self).region}.amazonaws.com/v1"
        )
        self._api_fn = self._factory.api_function(
            "NodesApiFn",
            entry="backend/src/nodes/api",
            handler="handler.handler",
            resource_path="nodes",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Nodes Service API — node catalog CRUD and search",
            domain_layer=self._props.nodes_domain_layer,
            layers_extra=[self._props.opensearch_layer],
            execution_role=self._props.nodes_os_role,
            vpc=True,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "domain/**",
                "infra/**",
            ],
            environment_variables={
                "NODES_TABLE_NAME": self._props.nodes_table_name,
                "OPENSEARCH_ENDPOINT": self._props.opensearch_endpoint,
                "OPENSEARCH_REGION": cdk.Stack.of(self).region,
                EnvVars.PLATFORM_API_BASE_URL: platform_api_base_url,
            },
        )

    def _create_preset_search_indexer(self) -> None:
        """Project ``PRESET#`` rows from the nodes table into ``nodes-presets``.

        Streams rather than in-route indexing: a synchronous index would couple
        "save as preset" to OpenSearch availability and fail either by erroring
        after the preset is already durably saved, or by succeeding with the preset
        invisible in the library. This makes search a retried projection with
        DynamoDB as the source of truth — same shape as the pipelines and models
        indexers.
        """
        stack = cdk.Stack.of(self)
        props = self._props

        indexer_construct = self._factory.worker_function(
            "PresetSearchIndexerFn",
            entry="backend/src/nodes/workers/nodes_search_indexer",
            handler="handler.handler",
            function_name="nodes-preset-search-indexer",
            description="Syncs node preset DynamoDB records to the nodes-presets index",
            domain_layer=props.nodes_domain_layer,
            layers_extra=[props.opensearch_layer],
            execution_role=props.nodes_os_role,
            vpc=True,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "domain/**",
                "infra/**",
            ],
            environment_variables={
                "POWERTOOLS_SERVICE_NAME": "nodes-preset-search-indexer",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "OPENSEARCH_ENDPOINT": props.opensearch_endpoint,
                "OPENSEARCH_REGION": stack.region,
                # Needed by the on-demand {"action": "reindex"} rebuild, which
                # scans the nodes table.
                "NODES_TABLE_NAME": props.nodes_table_name,
            },
        )
        self._preset_indexer_fn = indexer_construct.function

        # The reindex path scans the whole table; the stream read itself comes from
        # the event source's own grants.
        props.nodes_table.grant_read_data(self._preset_indexer_fn)

        # A stream mapping with retries and no `on_failure` DROPS the batch once
        # they are exhausted: nothing holds it, nothing alarms, and the records age
        # out of the 24h stream unrecoverably. Enforced repo-wide by
        # infra/tests/test_stream_dlq_invariant.py.
        indexer_dlq = ManagedDeadLetterQueue(
            self,
            "PresetIndexer",
            ManagedDeadLetterQueueProps(
                name="preset-indexer",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="nodes",
                alarm_topic=props.alarm_topic,
                escalator_function_arn=props.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq

        self._preset_indexer_fn.add_event_source(
            lambda_events.DynamoEventSource(
                props.nodes_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                # The handler returns per-record failures, so one bad row is retried
                # alone instead of failing (and discarding) the whole batch.
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(indexer_dlq),
            )
        )

    def _create_seeder_custom_resource(self) -> None:
        stack = cdk.Stack.of(self)
        props = self._props
        resource_prefix = props.resource_prefix

        seeder_construct = self._factory.worker_function(
            "SeederFn",
            entry="backend/src/nodes/workers/seed_catalog",
            handler="handler.handler",
            # Short name only — BaseLambda prepends {prefix}-{environment};
            # a pre-formatted name here double-prefixed the deployed function.
            function_name="nodes-catalog-seeder",
            description="NodeCatalogSeeder — seeds node definitions on deploy",
            # LONG_IO, not the default BACKGROUND (5 min). A re-seed walks every node
            # version (715 on a dev environment in Nov 2026) and spends most of each one waiting on
            # DynamoDB and OpenSearch: it took 210-230 s on a quiet deploy and ~510 s
            # while the account ran a few hundred pipelines, so the 300 s ceiling timed
            # out, rolled NodesServiceStack back, and timed out again on the rollback.
            # The work is waiting, not compute, so the wall clock is what it needs.
            profile=LambdaProfiles.LONG_IO,
            domain_layer=self._props.nodes_domain_layer,
            layers_extra=[self._props.opensearch_layer],
            execution_role=self._props.nodes_os_role,
            vpc=True,
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "domain/**",
                "infra/**",
            ],
            environment_variables={
                "POWERTOOLS_SERVICE_NAME": "nodes-catalog-seeder",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "NODES_TABLE_NAME": props.nodes_table_name,
                "OPENSEARCH_ENDPOINT": props.opensearch_endpoint,
                "OPENSEARCH_REGION": stack.region,
                "ENVIRONMENT": props.environment,
                "RESOURCE_PREFIX": resource_prefix,
                "NODES_CONTENT_BUCKET": props.content_bucket.bucket_name,
                "NODES_CONTENT_PREFIX": props.content_prefix,
                "BLOCKS_CONTENT_PREFIX": NodesConst.BLOCKS_PREFIX,
            },
        )
        self._seeder_fn = seeder_construct.function

        provider = CustomResourceProvider(
            self,
            "SeederProvider",
            props=CustomResourceProviderProps(
                handler=self._seeder_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Build properties dict. Include content_hash when provided so
        # CloudFormation re-invokes the seeder whenever the node manifests
        # or the set of buildable node versions changes (new builds → new SSM
        # params → seeder must re-run to pick them up).
        #
        # ``Version`` is the manual re-run knob and it is LOAD-BEARING: bump it
        # whenever the seeder's WRITE PATH changes, not just its manifests.
        #
        # A CustomResource only re-invokes when one of these properties changes.
        # Nothing here fingerprints the seeder's code — and it could not easily,
        # because the code that builds the DynamoDB item lives in
        # ``nodes/infra/repositories.py``, which the seeder function excludes from
        # its own asset (``infra/**``) and receives through the domain LAYER. So
        # editing the write path changes neither the function asset hash nor
        # ContentHash, the CR sees identical properties, and the fix silently does
        # not run: the Lambda gets new code and is never invoked with it.
        #
        # That is not hypothetical. `consumes` was missing from every seeded node
        # version; the fix to persist it deployed cleanly, updated the function, and
        # changed nothing in DynamoDB, because this CR was last invoked by the
        # previous deploy. The seeder is idempotent (unconditional PutItem), so a
        # bump is always safe.
        cr_properties: dict[str, str] = {
            "NodesTableName": props.nodes_table_name,
            "Environment": props.environment,
            "ContentBucket": props.content_bucket.bucket_name,
            "ContentPrefix": props.content_prefix,
            # 12: re-invoke so the fixes described under 11 actually APPLY. The knob
            # and the domain LAYER ship from different stacks (`LayerBuildStack` owns
            # the layer), so a bump can be consumed by a deploy whose layer still
            # carries the old library code: the CR re-runs, calls the stale
            # `put_system_pointer`, and writes the empty `updated_at` straight back.
            # Observed exactly that on <prefix>-<env>. When a knob bump exists to fix code that
            # lives in the layer, the layer has to be rebuilt FIRST — or the knob bumped
            # again afterwards, which is what this is.
            #
            # 11: two more write-path fixes on already-seeded rows.
            # `put_system_pointer` now STAMPS `updated_at` instead of storing whatever
            # the caller built (the refresh rebuilds the pointer from the manifest,
            # where it defaults to ````), and the refresh treats an empty stored
            # `updated_at` as a change so rows already written that way heal. That
            # empty string reaches the search index as `null`, which the library read
            # cannot validate back into a `NodePreset` — ONE such row made every
            # shared-scope `GET /nodes/presets` a 400. No preset FILE changes for
            # either fix, so only this knob re-invokes the CR.
            #
            # 10: preset write-path changes that the seeder itself performs and that
            # a content-only hash would NOT force — the pointer's forward-only CAS
            # (`_advance_pointer`), the pointer metadata refresh
            # (`_refresh_pointer_metadata`, which backfills name/description/icon/
            # tags/node_version_range onto existing pointers), and fail-closed
            # collection of `PresetSeedError`. The preset FILES did not change for
            # those, so `ContentHash` stays the same and only this knob re-invokes
            # the CR to apply the new logic to already-seeded rows.
            #
            # 9: persist consumes/produces on the version item.
            #
            # 13: the write path stores the version's compute block, summary,
            # sections and locale translations, and the NODE# record's summary and
            # README translations (node settings panel).
            "Version": "13",
        }
        if props.content_hash:
            cr_properties["ContentHash"] = props.content_hash

        self._seeder_cr = CustomResource(
            self,
            "SeederCR",
            service_token=provider.service_token,
            properties=cr_properties,
        )

    def _grant_permissions(self) -> None:
        """Grant IAM permissions following least-privilege principle."""
        stack = cdk.Stack.of(self)
        resource_prefix = self._props.resource_prefix

        self._props.nodes_table.grant_read_data(self._api_fn.function)

        # Allow the API to invoke the shared REST API for service-to-service
        # node-field option lookups (SigV4-signed). The shared custom authorizer
        # authenticates SigV4 callers as SERVICE principals, so pipeline editors
        # don't need the underlying resource's permissions themselves.
        #
        #   GET /connectors                             — connector pickers
        #   GET /integrations/sfn-targets/candidates    — the external-sfn-step
        #       "State Machine" picker: every state machine in this account, offered
        #       by name (the implicit registry).
        #   GET /integrations/sfn-targets               — the same picker's second
        #       read, so targets registered explicitly — including cross-account ones,
        #       which no listing of this account contains — stay offerable.
        #
        #   GET /reviews/queues                         — the review nodes' Queue picker
        #       (every queue's id and name; the Reviews route trims a service caller).
        #
        # All are READS. Materialising a selection into a registration (and its IAM
        # statement) is the deploy worker's POST .../ensure, deliberately not granted
        # here: a picker read must never be able to provision a permission.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{stack.region}:{stack.account}:"
                    f"{self._props.rest_api.rest_api_id}/v1/GET/connectors",
                    f"arn:aws:execute-api:{stack.region}:{stack.account}:"
                    f"{self._props.rest_api.rest_api_id}/v1/GET/integrations/sfn-targets",
                    f"arn:aws:execute-api:{stack.region}:{stack.account}:"
                    f"{self._props.rest_api.rest_api_id}"
                    "/v1/GET/integrations/sfn-targets/candidates",
                    f"arn:aws:execute-api:{stack.region}:{stack.account}:"
                    f"{self._props.rest_api.rest_api_id}/v1/GET/reviews/queues",
                ],
            )
        )

        self._props.nodes_table.grant_read_write_data(self._seeder_fn)
        self._props.content_bucket.grant_read(
            self._seeder_fn, f"{ArtifactsBucket.NODES_CONTENT_PREFIX}*"
        )
        self._seeder_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[self._props.event_bus_arn],
            )
        )
        # Seeder must resolve per-(node_id, version) build outputs written to SSM
        # by the pipeline-nodes CodeBuild projects. Path shapes:
        #   /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-s3-key  (zip nodes)
        #   /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/image-uri        (container nodes)
        #   /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-hash    (reuse digest)
        # The artifact-hash feeds NodeVersion.code_package_digest (the
        # seed-time reuse identity); image-uri backs container-packaged nodes.
        self._seeder_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    stack.format_arn(
                        service="ssm",
                        resource="parameter",
                        resource_name=(
                            f"{resource_prefix}/{self._props.environment}/pipeline-nodes/*/*/artifact-s3-key"
                        ),
                    ),
                    stack.format_arn(
                        service="ssm",
                        resource="parameter",
                        resource_name=(
                            f"{resource_prefix}/{self._props.environment}/pipeline-nodes/*/*/image-uri"
                        ),
                    ),
                    stack.format_arn(
                        service="ssm",
                        resource="parameter",
                        resource_name=(
                            f"{resource_prefix}/{self._props.environment}/pipeline-nodes/*/*/artifact-hash"
                        ),
                    ),
                    # The node-attachable layer ALLOWLIST. `_validate_layer_declarations`
                    # reads this for any node whose manifest declares layers, and membership
                    # is checked here precisely because the domain model cannot reach SSM.
                    # Omitting it (which is what shipped) failed every layer-declaring node
                    # with AccessDenied while nodes declaring none seeded fine — so the
                    # catalog came up looking complete and was missing exactly the nodes
                    # that needed a layer. Found on the first real deploy: 4 of 61 nodes
                    # absent, including `extract-frames`, without which the shot pipeline
                    # cannot be instantiated.
                    stack.format_arn(
                        service="ssm",
                        resource="parameter",
                        resource_name=LambdaLayers.SSMPaths.node_attachable_layers(
                            resource_prefix, self._props.environment
                        ).lstrip("/"),
                    ),
                ],
            )
        )

    @property
    def api_fn(self) -> ApiLambdaConstruct:
        """The Nodes API Lambda construct."""
        return self._api_fn

    @property
    def seeder_fn(self) -> lambda_.Function:
        """The Catalog Seeder Lambda function."""
        return self._seeder_fn

    @property
    def seeder_cr(self) -> CustomResource:
        """The Catalog Seeder CloudFormation CustomResource."""
        return self._seeder_cr
