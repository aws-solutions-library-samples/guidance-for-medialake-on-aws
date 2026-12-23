"""CDK stack for the Entity Service.

Deploys:
- Entities DynamoDB table (authoritative source of record; PK/SK single-table)
- Entities API Lambda (POST /entities, GET /entities[?q=], GET /entities/{id}, GET /entities/{id}/graph, GET /entities/search/semantic)
- Entity-views DynamoDB table (View Definitions; provenance partitions)
- Entity Views API Lambda (/entity-views View Definition CRUD)
- Index Entities Worker (EventBridge → SQS → Lambda → shared OpenSearch entities-0001 index)
- neptune-client + opensearch-client layers; domain-entities layer
- EntitiesApiRole (API, created here so it carries the stack's service ids) + entities
  FGAC category role (indexer) as execution roles
- Bedrock InvokeModel permission for amazon.titan-embed-text-v2:0
- API Gateway deployment trigger

Reads the Neptune read/writer endpoints and port from SSM parameters published by
the NeptuneGraphPlatform construct in DataPlaneStack, and passes them to Lambdas as
NEPTUNE_ENDPOINT / NEPTUNE_PORT.

"""

import dataclasses
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as lambda_destinations
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from config.models.merged_models import EntitiesSection, FacesConfig, OnnxConfig, ShotsConfig
from constants import (
    CloudWatch,
    EntityViewDrift,
    EnvVars,
    EventsV2,
    IdentityFeatures,
    NeptuneGraph,
    SSMPaths,
    Tenants,
)
from constants import ContentIndex as ContentIndexConst
from constants import OpenSearch as OsConst
from constants import SchemaService as SchemaSvc
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.layer_lookup import LayerLookupConstruct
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
from constructs.core.private_access import private_api_vpc_kwargs
from constructs.core.role_import import import_same_account_role
from constructs.core.rule_target_dlq import (
    RULE_TARGET_MAX_EVENT_AGE,
    RULE_TARGET_RETRY_ATTEMPTS,
    RuleTargetDlqs,
)
from constructs.core.run_verification_alarm import RunVerificationAlarm
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig, ProjectionType
from constructs.edge.rest_api import BaseApiGateway


def _directory_fingerprint(*directories: Path) -> str:
    """A hash over every ``.py`` file under the given directories, sorted.

    Fed into a custom resource's properties so a code change re-triggers it.
    CloudFormation re-invokes a custom resource only when a property changes, and
    a seed whose properties are constant deploys new code and never runs it.

    A MISSING directory raises rather than hashing to a constant: silently
    fingerprinting nothing would freeze the resource at one value — the failure
    this function exists to remove, and it would do it quietly, at synth.
    """
    digest = hashlib.sha256()
    for directory in directories:
        if not directory.is_dir():
            raise FileNotFoundError(f"fingerprint input is not a directory: {directory}")
        for path in sorted(directory.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            digest.update(str(path.relative_to(directory)).encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


_ACTIVITY_METRIC_NAMESPACE = "MediaLake/EntityActivity"
_PURGE_METRIC_NAMESPACE = "MediaLake/EntityPurge"
_PURGE_METRIC_SERVICE = "entities-purge"
_ACTIVITY_METRIC_SERVICE = "entities-activity-relay"

#: Entity lifecycle events. Trash, restore and the start of a
#: purge reconcile every projection from the entity's row; the end of a purge removes
#: what is left (search document, embedding; the Activity purge has its own rule).
_LIFECYCLE_EVENTS = ["EntityTrashed", "EntityRestored", "EntityPurging"]
_PURGED_EVENT = "EntityPurged"
_DRIFT_METRIC_NAMESPACE = "MediaLake/EntityCountDrift"
_DRIFT_METRIC_SERVICE = "entities-count-drift"
#: The API function's Powertools namespace: the LambdaFactory default, which
#: ``lambda.metrics_namespace`` in deploy-config can override.
_API_METRIC_NAMESPACE = "MediaLake"
_API_METRIC_SERVICE = "entities-api"
#: How often the entities API is kept warm (see ``EntitiesApiKeepWarmSchedule``).
_KEEP_WARM_MINUTES = 4
#: Runbook pages, linked from alarm descriptions.
_RUNBOOK_RELAY = "openwiki/runbooks/runbook-entity-activity-relay.md"
_RUNBOOK_PURGE = "openwiki/runbooks/runbook-entity-purge.md"
_RUNBOOK_DRIFT = "openwiki/runbooks/runbook-entity-count-drift.md"
_RUNBOOK_RESTORE = "openwiki/runbooks/runbook-entity-restore-cutover.md"


@dataclass
class EntityServiceStackProps:
    """Properties for EntityServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    #: Identity feature flags. Optional so a caller that does not supply
    #: them gets the model's own defaults rather than a crash — but note the
    #: defaults are the RESTRICTIVE posture (suggestion / enrollment / unattended
    #: all off), so a missed wiring turns capability off, never on.
    faces: FacesConfig | None = None
    shots: ShotsConfig | None = None
    onnx: OnnxConfig | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Entity table retention/protection and Trash timing (``entities:`` in deploy-config).
    entities: EntitiesSection = dataclasses.field(default_factory=EntitiesSection)
    #: The models-service ALIAS the entity-view generator invokes.
    #:
    #: Populated from ``config.agents.entity_view_model_alias`` in ``app.py``, so an operator
    #: names it in their environment config rather than by editing a stack.
    #:
    #: Empty by default, and empty means the AI path is NOT OFFERED — the wizard's step 1
    #: hides it and a client that posts to generate anyway receives the deterministic draft
    #: with ``outcome: model-unavailable``. Deliberately no default alias: shipping one would
    #: spend a tenant's model budget on a choice no operator made, and would turn an
    #: unconfigured deployment's every generation into a silent fallback that LOOKS like an
    #: outage. An ALIAS rather than a model id because the alias→model routing table lives in
    #: the models service's own catalog, where an operator repoints WHICH MODEL answers
    #: without a deploy here; changing WHICH ALIAS is asked for is a deploy, because it is a
    #: Lambda environment variable.
    entity_view_model_alias: str = ""


class EntityServiceStack(Stack):
    """Entity Service stack — owns /entities API and Neptune graph access.

    Fully self-contained. Looks up shared resources from SSM Parameter Store
    (API Gateway, authorizer, VPC, LambdaSG, Neptune endpoints, port and cluster
    resource id). The Lambda runs in the VPC so it can reach the Neptune
    cluster through the LambdaSG → NeptuneSG ingress rule on port 8182.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: EntityServiceStackProps,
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
        # One customer-managed key for every EventBridge target DLQ in this stack.
        self._rule_dlqs = RuleTargetDlqs(
            self,
            "RuleTargetDlqs",
            environment=environment,
            resource_prefix=resource_prefix,
            domain="entities",
            alarm_topic=observability.alarm_topic,
            escalator_function_arn=observability.escalator_function_arn,
            removal_policy=props.removal_policy,
        )
        self._rule_target_dlq_cache: dict[str, sqs.IQueue] = {}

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

        # Neptune SSM parameters published by DataPlaneStack. The API reads, so it
        # gets the read endpoint (the reader endpoint when the sizing routes reads
        # there); the lineage projector writes, so it gets the writer endpoint.
        neptune_read_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            NeptuneGraph.SSMPaths.read_endpoint(resource_prefix, environment),
        )
        neptune_writer_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            NeptuneGraph.SSMPaths.writer_endpoint(resource_prefix, environment),
        )
        neptune_port = ssm.StringParameter.value_for_string_parameter(
            self,
            NeptuneGraph.SSMPaths.port(resource_prefix, environment),
        )
        neptune_cluster_resource_id = ssm.StringParameter.value_for_string_parameter(
            self,
            NeptuneGraph.SSMPaths.cluster_resource_id(resource_prefix, environment),
        )
        neptune_write_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            NeptuneGraph.SSMPaths.write_role_arn(resource_prefix, environment),
        )

        # OpenSearch SSM parameters (domain endpoint/ARN + entities FGAC role)
        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(resource_prefix, environment)
        )
        opensearch_domain_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_domain_arn(resource_prefix, environment)
        )
        entities_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                resource_prefix, environment, OsConst.CATEGORY_ENTITIES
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

        # ── The Entity Service API role ──────────────────────────────
        # Created here, not imported: the per-stack tag loop in app.py tags only the
        # roles a stack creates, and the signed service identity the API presents on
        # its service calls (run verification, schema resolve) is read from the role's
        # ``medialake:service-ids`` tag. The shared DataPlaneStack NeptuneReadRole
        # carried no such tag, so every run-verification call was refused with 401 and
        # every pipeline-made entity was stamped unverified. Same managed policies and
        # the same read-only ``neptune-db`` actions that role had.
        api_role = iam.Role(
            self,
            "EntitiesApiRole",
            role_name=NeptuneGraph.entities_api_role_name(resource_prefix, environment),
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Entity Service API: graph reads, entities table, signed service calls",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaVPCAccessExecutionRole"
                ),
            ],
        )
        api_role.add_to_policy(
            iam.PolicyStatement(
                sid="EntitiesApiReadGraph",
                actions=list(NeptuneGraph.READ_ACTIONS),
                resources=[
                    f"arn:{self.partition}:neptune-db:{self.region}:{self.account}:"
                    f"{neptune_cluster_resource_id}/*"
                ],
            )
        )

        # Bedrock InvokeModel for the embedding model used by semantic search.
        # Scoped to the specific foundation model rather than wildcard.
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[
                    f"arn:{self.partition}:bedrock:{self.region}::foundation-model/"
                    "amazon.titan-embed-text-v2:0",
                ],
            )
        )

        # ── Entity tables (authoritative source of record) ──
        # entities-data: one partition per entity (and per linked asset), so an
        # entity's history lives and dies with it and purge never scans. Its stream
        # (NEW_IMAGE, filtered to Activity inserts) feeds the Activity relay.
        # entities-control: tenant/system-lifetime records with the tenant-rooted
        # layout; TTL only on idempotency rows, no stream.
        storage = props.entities.storage
        removal = {
            "destroy": RemovalPolicy.DESTROY,
            "retain": RemovalPolicy.RETAIN,
            "snapshot": RemovalPolicy.SNAPSHOT,
        }[storage.removal_policy]

        def _gsis(indexes: tuple[tuple[str, str, str], ...]) -> list[GSIConfig]:
            return [
                GSIConfig(
                    index_name=name,
                    partition_key_name=pk,
                    sort_key_name=sk,
                    projection_type=ProjectionType.KEYS_ONLY,
                )
                for name, pk, sk in indexes
            ]

        self._entities_data_table = DynamoDBTable(
            self,
            "EntitiesDataTable",
            props=DynamoDBTableProps(
                table_name=NeptuneGraph.ENTITIES_DATA_TABLE_NAME,
                environment=environment,
                resource_prefix=resource_prefix,
                removal_policy=removal,
                deletion_protection=storage.deletion_protection,
                pitr_max_recovery_days=storage.pitr_recovery_days,
                global_secondary_indexes=_gsis(NeptuneGraph.ENTITIES_DATA_INDEXES),
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_IMAGE,
                honor_removal_policy=True,
            ),
        )
        self._entities_control_table = DynamoDBTable(
            self,
            "EntitiesControlTable",
            props=DynamoDBTableProps(
                table_name=NeptuneGraph.ENTITIES_CONTROL_TABLE_NAME,
                environment=environment,
                resource_prefix=resource_prefix,
                removal_policy=removal,
                deletion_protection=storage.deletion_protection,
                pitr_max_recovery_days=storage.pitr_recovery_days,
                global_secondary_indexes=_gsis(NeptuneGraph.ENTITIES_CONTROL_INDEXES),
                time_to_live_attribute=NeptuneGraph.ENTITIES_CONTROL_TTL_ATTRIBUTE,
                honor_removal_policy=True,
            ),
        )
        #: Every function that touches entity data gets both names; readers and
        #: writers resolve them through shared_utilities.entity_keys.
        self._entity_table_env = {
            "ENTITIES_DATA_TABLE_NAME": self._entities_data_table.table.table_name,
            "ENTITIES_CONTROL_TABLE_NAME": self._entities_control_table.table.table_name,
        }
        self._grant_entity_tables(api_role, write=True)
        # Allow publishing EntityCreated / EntityUpdated / … to the app event bus.
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:{self.partition}:events:{self.region}:{self.account}:"
                    f"event-bus/{props.event_bus_name}"
                ],
            )
        )
        # The API Lambda runs as its own role; it is FGAC-mapped to the entities
        # category in DataPlaneStack by its deterministic ARN. The identity policy has to
        # allow the target index too, or IAM denies the read before FGAC is consulted.
        # `entities-*` covers the entity vectors (semantic search) and the Activity index.
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["es:ESHttpGet", "es:ESHttpPost"],
                resources=[
                    f"{opensearch_domain_arn}/entities-*",
                    f"{opensearch_domain_arn}/entities-*/_search",
                    f"{opensearch_domain_arn}/entities-*/_msearch",
                ],
            )
        )
        # The tenant's entities content index: entity and relationship documents, read
        # through `entities_{t}_read`. `content_indexes.msearch` names each sub-request's
        # index in its header, so the request itself goes to the top-level `/_msearch`;
        # FGAC still checks every header's index against the entities category.
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["es:ESHttpGet", "es:ESHttpPost"],
                resources=[
                    *(
                        f"{opensearch_domain_arn}/{pattern}"
                        for pattern in ContentIndexConst.family_patterns(
                            ContentIndexConst.FAMILY_ENTITIES
                        )
                    ),
                    *(
                        f"{opensearch_domain_arn}/{pattern}/*"
                        for pattern in ContentIndexConst.family_patterns(
                            ContentIndexConst.FAMILY_ENTITIES
                        )
                    ),
                    f"{opensearch_domain_arn}/_msearch",
                ],
            )
        )

        # ── Layer lookups ────────────────────────────────────────────
        entities_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="entities",
            resource_prefix=resource_prefix,
            environment=environment,
        )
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
        # Entities FGAC category role — execution role for the index worker
        # (write access to the shared entities-0001 index).
        entities_os_role = import_same_account_role(self, "EntitiesOsRole", entities_os_role_arn)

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

        # ── Versioned metadata writes ─────
        # The Entities API mirrors the Assets scope-owner machinery: it
        # resolves namespace promotion config from the Schema Service
        # (short-TTL; unavailability fails closed to candidate) and verifies a
        # write's TRUE execution mode via the Pipelines Service's internal
        # verification route (IAM SigV4 — the executions table stays a private
        # detail of the pipelines domain).
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
        )
        # This value KEEPS the ``/v1`` stage the SSM parameter carries, and every
        # ``PLATFORM_API_BASE_URL`` below uses it unmodified. Consumers go through
        # ``shared_utilities.service_urls``, which appends a BARE resource path
        # (``service_url(ServicePaths.SCHEMAS)`` -> ``.../v1/schemas``), so a
        # stage-less base URL makes every service-to-service call an unmatched route
        # and API Gateway answers 403 BEFORE the authorizer runs — silently, because
        # each of those call sites is deliberately fail-closed. Do not reintroduce a
        # ``Fn.select(0, Fn.split("/v1", ...))`` here; stripping the stage is correct
        # only for the legacy per-service node-Lambda variables, which this stack
        # does not set. Pinned by
        # ``infra/tests/test_service_url_consolidation.py::test_platform_api_base_url_keeps_the_stage``.
        # Verification read — the public Pipelines route ``GET
        # /pipelines/node-runs/{id}/verification`` (pipelines:read, SigV4).
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/v1/GET/pipelines/node-runs/*",
                    # No ``GET /agents/invocations/*/verification`` grant: the agents
                    # service has no such route (the authorizer maps only
                    # ``agents/invocations/*`` reads), so a grant would bound nothing.
                ],
            )
        )
        # Naming the person who made a link (``infra/people_directory.py``): reach to the
        # users LIST route only. Authority is the ``entity-service`` ceiling's
        # ``users:list`` (api_stack.py); both are required.
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/users"],
            )
        )
        # Namespace promotion-config resolve through the shared API Gateway.
        #
        # V2 path: a namespace IS a block, so the write-mode gate is read from
        # ``GET /v1/schemas/blocks/by-namespace/{ns}/config``. This named the retired
        # ``GET /v1/schemas/namespaces/*`` until the V1 surface was deleted, at which point
        # it granted reach over a route that cannot exist while the resolver's real call was
        # ungranted -- the boundary reads as tight and bounds nothing.
        api_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/schemas/blocks/*"
                ],
            )
        )

        # ── Identity feature flags ───────────────
        #
        # Resolved from base-config.json at synth. The face feature is OPT-OUT there,
        # so the model's own defaults are permissive — which is why the fallback here
        # is `FacesConfig.withheld()` and not `FacesConfig()`. A caller that omits the
        # props has a wiring bug, not a posture, and a bug must withhold capability
        # rather than grant biometric storage and unattended naming. Those two
        # concerns shared one definition until the default flipped, and reversing the
        # default reversed this failure mode with it.
        faces = props.faces or FacesConfig.withheld()
        shots = props.shots or ShotsConfig()
        onnx = props.onnx or OnnxConfig()
        identity_feature_env = {
            IdentityFeatures.ENV_FACES_ENABLED: IdentityFeatures.env_value(faces.enabled),
            IdentityFeatures.ENV_FACES_SUGGESTION_ENABLED: IdentityFeatures.env_value(
                faces.suggestion_enabled
            ),
            IdentityFeatures.ENV_FACES_AUTO_ACCEPT_MATCHES: IdentityFeatures.env_value(
                faces.auto_accept_matches
            ),
            IdentityFeatures.ENV_FACES_ENROLLMENT_ENABLED: IdentityFeatures.env_value(
                faces.enrollment_enabled
            ),
            IdentityFeatures.ENV_FACES_UNATTENDED_IDENTITIES: IdentityFeatures.env_value(
                faces.unattended_identities
            ),
            IdentityFeatures.ENV_FACES_CELEBRITY_NAMING_ENABLED: IdentityFeatures.env_value(
                faces.celebrity_naming_enabled
            ),
            # Voiceprint storage: gates voice evidence and
            # caps the tenant voiceprint switch below `persistent` while off.
            IdentityFeatures.ENV_VOICES_ENROLLMENT_ENABLED: IdentityFeatures.env_value(
                faces.voice_enrollment_enabled
            ),
        }

        # Bucket names, resolved once. The API Lambda needs the derived bucket to
        # read face crops (a face vector outlives the execution prefix, so the crop
        # it came from has to live somewhere durable), and the erasure worker
        # and sweeper need both.
        derived_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.derived_bucket_name(resource_prefix, environment)
        )
        display_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.display_bucket_name(resource_prefix, environment)
        )
        runtime_data_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(resource_prefix, environment)
        )
        # Stored voiceprints. The entities domain owns
        # voice evidence rows, so it deletes the vectors behind them: on detach, the
        # 20-per-person cap, retention, EntityDeleted, erasure and the tenant purge.
        # Only on the speaker index (CDK-owned, `S3VectorStore`), never the bucket.
        s3_vector_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.s3_vector_bucket_name(resource_prefix, environment)
        )
        s3_vector_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.s3_vector_bucket_arn(resource_prefix, environment)
        )
        voice_index_arn = f"{s3_vector_bucket_arn}/index/{IdentityFeatures.VOICE_VECTOR_INDEX}"
        # The voice registry's route-less cluster index, CDK-owned by
        # `S3VectorStore`. Only the entities API, erasure worker and sweeper reach it.
        voice_cluster_index_arn = (
            f"{s3_vector_bucket_arn}/index/{IdentityFeatures.VOICE_CLUSTER_INDEX}"
        )
        voice_vector_env = {
            "S3_VECTOR_BUCKET_NAME": s3_vector_bucket_name,
            "VOICE_VECTOR_INDEX": IdentityFeatures.VOICE_VECTOR_INDEX,
            "VOICE_CLUSTER_INDEX": IdentityFeatures.VOICE_CLUSTER_INDEX,
        }

        # ── Entities API Lambda ──────────────────────────────────────
        self._api_fn = factory.api_function(
            "EntitiesApiFn",
            entry="backend/src/entities/api",
            handler="handler.handler",
            resource_path="entities",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Entities Service API — graph traversal and semantic search",
            domain_layer=entities_domain_layer,
            layers_extra=[neptune_client_layer, opensearch_layer],
            execution_role=api_role,
            vpc=True,
            environment_variables={
                NeptuneGraph.ENV_ENDPOINT: neptune_read_endpoint,
                NeptuneGraph.ENV_PORT: neptune_port,
                **self._entity_table_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # `GET /entities/search/semantic` runs k-NN over this index.
                "ENTITY_VECTORS_INDEX": OsConst.INDEX_ENTITY_VECTORS,
                # Scope-owner versioned metadata writes. Schema and
                # Pipelines are both reached over the ONE shared API Gateway;
                # callers pick the destination with ServicePaths, which append a
                # BARE resource path — so this must keep the ``/v1`` stage the SSM
                # value carries. Stripping it made every service-to-service call
                # an unmatched route, which API Gateway answers with 403 before the
                # authorizer runs.
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # The API enforces two of these on the REQUEST path, which is why
                # they are env vars rather than only SSM: the transition routes
                # refuse a policyRef unless unattended identities are permitted,
                # and the face-attach route refuses unless enrollment is on.
                **identity_feature_env,
                # Face surface: the crop the vector is indexed from,
                # and the two components the tenant collection id is derived from.
                # The id is DERIVED at call time, never configured — that is what
                # stops every tenant landing in one shared collection, which is the
                # defect the external stack shipped.
                "DERIVED_BUCKET": derived_bucket_name,
                # Curated presentation art (presentation-art). Distinct bucket
                # from DERIVED_BUCKET on purpose: a display object is never an
                # Asset/Representation, so it can never reach asset search.
                "DISPLAY_BUCKET": display_bucket_name,
                # Voice evidence: the cap on attach and "Remove voice data" delete
                # the detached bindings' vectors.
                **voice_vector_env,
                "RESOURCE_PREFIX": resource_prefix,
                "ENVIRONMENT": environment,
                # Entity-view basemap. The API
                # proxies ALS map tiles at /entities/maps/* so the browser needs no
                # AWS creds; this names the basemap CoreStack provisions. Name is
                # deterministic ({prefix}-{env}-basemap) matching LocationServiceMap.
                "LOCATION_MAP_NAME": f"{resource_prefix}-{environment}-basemap",
            },
            exclude=common_exclude,
        )

        # A refused run verification lets the write land unverified and silently;
        # alarm on the verifier's failure lines.
        RunVerificationAlarm(
            self,
            "RunVerificationAlarm",
            log_group=self._api_fn.lambda_construct.log_group,
            service="entities-api",
            resource_prefix=resource_prefix,
            environment=environment,
            alarm_topic=observability.alarm_topic,
        )
        # Voice evidence: the attach route's 20-per-person cap and
        # `DELETE /entities/{id}/evidence/voice` delete detached voiceprints by key.
        # DeleteVectors only, and only on the speaker index.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EntitiesDeleteVoiceVectors",
                actions=["s3vectors:DeleteVectors"],
                resources=[voice_index_arn],
            )
        )
        # The voice registry: resolve, bind, merge and split query the
        # cluster index and put, replace and delete centroids. A query with a metadata
        # filter and returnMetadata needs GetVectors. The cluster index only.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EntitiesVoiceClusterVectors",
                actions=[
                    "s3vectors:QueryVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                    "s3vectors:DeleteVectors",
                ],
                resources=[voice_cluster_index_arn],
            )
        )

        # Entity-view basemap read access. The
        # /entities/maps/* proxy calls ALS server-side with this role so the
        # browser never signs SigV4. Read-only, scoped to the one basemap ARN.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EntitiesReadBasemap",
                actions=[
                    "geo:GetMapStyleDescriptor",
                    "geo:GetMapTile",
                    "geo:GetMapSprites",
                    "geo:GetMapGlyphs",
                ],
                resources=[
                    f"arn:aws:geo:{self.region}:{self.account}:map/"
                    f"{resource_prefix}-{environment}-basemap"
                ],
            )
        )

        # Static map renders for entity-card map art.
        # /entities/maps/static uses the STANDALONE geo-maps (v2) API — no
        # provisioned Map resource exists or is needed; the service exposes one
        # account-less provider ARN per region, so this is as narrow as the
        # action can be scoped. Read-only render calls, no data plane.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EntitiesRenderStaticMap",
                actions=["geo-maps:GetStaticMap"],
                resources=[f"arn:aws:geo-maps:{self.region}::provider/default"],
            )
        )

        # Location lookup for the entity location editor (Feature:
        # entity-location-edit). `/entities/geo/*` (routes/geo_places.py) proxies
        # the standalone geo-places (v2) API with this role — same auth model as
        # the tile/static-map proxies above: API keys are SCP-denied and the
        # browser holds no credentials. Exactly the five operations the gateway
        # calls, nothing wider (Suggest with a map bias, Autocomplete without one
        # — Suggest REQUIRES a bias, found live on a test deployment); the service exposes one
        # account-less provider ARN per region so this is as narrow as the
        # resource can be scoped. All are
        # read-only lookups — no data plane, no stored resources.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EntitiesLocationLookup",
                actions=[
                    "geo-places:Suggest",
                    "geo-places:Autocomplete",
                    "geo-places:GetPlace",
                    "geo-places:Geocode",
                    "geo-places:ReverseGeocode",
                ],
                resources=[f"arn:aws:geo-places:{self.region}::provider/default"],
            )
        )

        # ── The deployment's only tenant-collection write grant ──
        #
        # `POST /entities/{id}/faces` is the sole IndexFaces call site on a TENANT
        # collection anywhere in the deployment. No pipeline role has it — the
        # pipeline's Rekognition grant covers detection plus the transient per-run
        # clustering collection plus tenant-collection *reads*, and stops there
        # (`_build_rekognition_statements` in provisioner.py). That split is what
        # makes "a biometric vector is stored only because an identity was named"
        # a property of IAM rather than of everybody remembering.
        #
        # Withheld entirely when enrollment is off: with `faces.enrollment_enabled`
        # false no vector is ever stored, the route 404s, and a grant that cannot be
        # exercised should not exist. A deployment that later turns enrollment on
        # gets the grant on the next deploy, in the same change that flips the flag.
        #
        # CreateCollection is here because provisioning is a consequence of the first
        # attachment, not an operator action — so its only caller is this
        # route. DeleteFaces/DeleteCollection are deliberately ABSENT: erasure runs
        # in its own Lambda with its own role, and a request-path role that can
        # delete a tenant's vectors is a blast radius nothing here needs.
        if faces.enabled and faces.enrollment_enabled:
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesIndexTenantFaces",
                    actions=[
                        *IdentityFeatures.REKOGNITION_TENANT_COLLECTION_WRITE_ACTIONS,
                        *IdentityFeatures.REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
                    ],
                    resources=[
                        # The `t-` infix keeps this disjoint from the transient
                        # pattern (`…-transient-*`): a `-` must follow the `t`, and
                        # `transient` continues with `r`. Without the infix this
                        # wildcard would also grant IndexFaces on every run's
                        # clustering sandbox, which is the pipeline's namespace.
                        f"arn:aws:rekognition:{self.region}:{self.account}:"
                        f"collection/{resource_prefix}-{environment}-t-*"
                    ],
                )
            )
            # The crop check that runs BEFORE IndexFaces (and before a resolve's search).
            # IndexFaces stores the vector before its response can show a second face,
            # and this role holds no DeleteFaces — so a crop refused afterwards left the
            # ambiguous vector in the collection under the identity's ExternalImageId.
            # DetectFaces stores nothing. It takes an image and no collection, so ``*``
            # is its only expressible scope — deliberately its own statement so the
            # wildcard can never widen the collection grant above. Only DetectFaces:
            # RecognizeCelebrities is a pipeline concern, not the attach route's.
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesCheckFaceCrops",
                    actions=["rekognition:DetectFaces"],
                    resources=["*"],
                )
            )
            # The face-cluster registry (person-faces): the tenant's one
            # `…-fc-…` collection of UNNAMED-face vectors. The `fc-` infix is disjoint
            # from the tenant (`t-`), transient (`ft-`) and legacy (`transient-`)
            # namespaces, so this grant reaches no enrolled face. DeleteFaces is here,
            # and only on this pattern: the registry replaces, caps and retires its own
            # vectors. Registry `persistent` needs the enrollment flag, hence this gate.
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesFaceClusterRegistry",
                    actions=[*IdentityFeatures.REKOGNITION_FACE_CLUSTER_ACTIONS],
                    resources=[
                        f"arn:aws:rekognition:{self.region}:{self.account}:"
                        f"collection/{resource_prefix}-{environment}-"
                        f"{IdentityFeatures.FACE_CLUSTER_COLLECTION_INFIX}*"
                    ],
                )
            )
            # CompareFaces takes two images and no collection, so `*` is its only
            # expressible scope: the registry's crop-to-crop re-check under the mint
            # lease and the drift check of an already resolved face.
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesCompareFaceCrops",
                    actions=["rekognition:CompareFaces"],
                    resources=["*"],
                )
            )
            # Registry crops are copied to tenants/{t}/face-clusters/ (they outlive run
            # prefixes) and, on a card or confirmed binding, to the person's face-crop
            # prefix as registry-*.jpg. Tenant confinement comes from the key being
            # built from the request context; the patterns keep the write this narrow.
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesWriteFaceClusterCrops",
                    actions=["s3:PutObject", "s3:DeleteObject"],
                    resources=[
                        f"arn:aws:s3:::{derived_bucket_name}/tenants/*/face-clusters/*",
                    ],
                )
            )
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesWriteRegistryEnrollmentCrops",
                    actions=["s3:PutObject"],
                    resources=[
                        f"arn:aws:s3:::{derived_bucket_name}/tenants/*/faces/*/registry-*",
                    ],
                )
            )
        # READS follow `faces.enabled` alone, deliberately wider than the write
        # gate above. `POST /entities/identify` (person-evidence-bindings F3) is a
        # SearchFacesByImage against vectors that may well have been stored before
        # enrollment was turned OFF — and reading what exists is not storage, the
        # same principle that keeps `GET /entities/{id}/faces` ungated. With
        # enrollment on this overlaps the statement above, which is harmless;
        # with faces off entirely there is no surface and no grant.
        if faces.enabled:
            # Entities-owned transient face collections (person-faces): the
            # transient-collections routes create, describe and delete the caller's
            # hour- and run-scoped collections. The `ft-` infix is disjoint from the
            # tenant (`t-`), registry (`fc-`) and legacy (`transient-`) namespaces, so
            # this grant reaches no stored biometrics.
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesTransientFaceCollections",
                    actions=[
                        "rekognition:CreateCollection",
                        "rekognition:DescribeCollection",
                        "rekognition:DeleteCollection",
                    ],
                    resources=[
                        f"arn:aws:rekognition:{self.region}:{self.account}:"
                        f"collection/{resource_prefix}-{environment}-ft-*"
                    ],
                )
            )
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesSearchTenantFaces",
                    actions=[*IdentityFeatures.REKOGNITION_TENANT_COLLECTION_READ_ACTIONS],
                    resources=[
                        f"arn:aws:rekognition:{self.region}:{self.account}:"
                        f"collection/{resource_prefix}-{environment}-t-*"
                    ],
                )
            )
            # The crop a vector is indexed from, and the probe an identification
            # reads. Read-only, and scoped to the tenant subtree — a request-path
            # role that could read any object in the derived bucket would be a
            # cross-tenant media grant, not a crop grant.
            self._api_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="EntitiesReadFaceCrops",
                    actions=["s3:GetObject"],
                    resources=[f"arn:aws:s3:::{derived_bucket_name}/tenants/*"],
                )
            )

        # ── Presentation art writes (presentation-art) ────────────────
        # PUT/DELETE /entities/{id}/key-art/{slot} stores curated poster art in
        # the managed Display bucket. Tenant confinement is NOT in this policy:
        # one API role serves every tenant, so there is no single prefix to scope
        # to. It comes from the key being derived from the authenticated request
        # context in shared_utilities.display_art — never from a path parameter
        # or body field, with the owner-id segment validated against traversal.
        # The bucket policy's job is keeping principals with accidental broad
        # PutObject (pipeline roles) out entirely; see DisplayBucket.
        #
        # The tagging actions are load-bearing, not incidental: replacing art
        # TAGS the previous object and the bucket's lifecycle rule reclaims what
        # is tagged. Without them the supersede call fails as a swallowed
        # best-effort write, so the art still changes correctly and replaced
        # objects simply accumulate forever with nothing surfacing it.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EntitiesWritePresentationArt",
                actions=[
                    "s3:PutObject",
                    "s3:GetObject",
                    "s3:DeleteObject",
                    "s3:PutObjectTagging",
                    "s3:GetObjectTagging",
                    "s3:DeleteObjectTagging",
                ],
                resources=[f"arn:aws:s3:::{display_bucket_name}/tenant/*"],
            )
        )

        # ── Entity-views DynamoDB table (View Definitions) ─────
        # Owned by the entities domain, provisioned here per the entities-table
        # precedent (platform-tier stateful resources read as the DataPlaneStack
        # rule's scope). Provenance partitions (TENANT#SYSTEM / TENANT#{t}) and
        # the five VIEW#{entityTypeId}# row kinds live INSIDE the generic PK/SK
        # layout — no GSIs needed for the current access patterns.
        self._entity_views_table = DynamoDBTable(
            self,
            "EntityViewsTable",
            props=DynamoDBTableProps(
                table_name=NeptuneGraph.ENTITY_VIEWS_TABLE_NAME,
                environment=environment,
                removal_policy=props.removal_policy,
            ),
        )
        entity_views_table_name = self._entity_views_table.table.table_name

        # ── Context summary wiring ─────────────────
        # The Entities API's context-summary route reads the entity-views
        # table (the view-echo ladder); its counts come from the tenant's
        # relationship documents. The table is declared AFTER the API fn, so
        # this rides add_environment rather than the constructor dict.
        self._api_fn.function.add_environment("ENTITY_VIEWS_TABLE_NAME", entity_views_table_name)
        # The echo ladder is read-only (tenant ACTIVE → SYSTEM ACTIVE).
        self._entity_views_table.table.grant_read_data(api_role)

        # ── Keep the entities API and its graph path warm ───────────
        # The first graph read after a quiet spell took 5-7 s (18 s after 3 h): Neptune
        # warms up slowly after about 5-20 idle minutes, and this function is reclaimed
        # after about 15-20 (test deployment, 2026-11-20). Warming Neptune alone left the read at
        # 5.3 s, so the schedule invokes THIS function, which runs the graph read's own
        # steps on sentinel ids (backend/src/entities/api/keep_warm.py). Every 4 minutes:
        # 6 idle minutes was already enough to slow Neptune. A missed tick costs one
        # slow read, so it is not retried (the next tick is 4 minutes away). Like every
        # rule here it has a dead-letter queue: an event EventBridge cannot deliver
        # means the API function itself could not be invoked, which is worth an alarm.
        events.Rule(
            self,
            "EntitiesApiKeepWarmSchedule",
            schedule=events.Schedule.rate(Duration.minutes(_KEEP_WARM_MINUTES)),
            targets=[
                events_targets.LambdaFunction(
                    self._api_fn.function,
                    event=events.RuleTargetInput.from_object({"action": "entities-keep-warm"}),
                    dead_letter_queue=self._rule_target_options("keep-warm")["dead_letter_queue"],
                    retry_attempts=0,
                    max_event_age=Duration.minutes(2),
                )
            ],
            description="Keep the entities API Lambda and its Neptune graph read warm",
        )

        # ── Entity Views API Lambda (/entity-views) ────────────
        # Its own API-profile Lambda per one-Lambda-per-root-resource, sharing
        # the domain-entities layer. No VPC/Neptune/OpenSearch: it reads and
        # writes DynamoDB only (the entities table read feeds the unknown-type
        # check against the type-catalog projection).
        self._views_api_fn = factory.api_function(
            "EntityViewsApiFn",
            entry="backend/src/entities/views_api",
            handler="handler.handler",
            resource_path="entity-views",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description=(
                "Entity Views API — View Definition CRUD with structural + "
                "semantic validation and the publish gate"
            ),
            domain_layer=entities_domain_layer,
            environment_variables={
                "ENTITY_VIEWS_TABLE_NAME": entity_views_table_name,
                **self._entity_table_env,
                # The ONE shared REST API this function talks to, for three different
                # reasons: the semantic validator resolving a bound type's FIELD
                # SET on a cold container (the last rung of the schema-pointer chain — without it
                # every field-level rule silently skips and the validator looks clean
                # because it never ran), the version currency and template diff
                # (unset, the gateway logs and answers `unknown`: the overview loses one
                # column and the diff says "unavailable", and neither ever reads
                # `current`), and the AI generation.
                #
                # Previously three per-service variables carrying the SAME value, named
                # for their consumers. They are consolidated because they were never
                # three endpoints — `shared_utilities.service_urls` owns the base URL and
                # `tests/test_service_url_consolidation.py` refuses the old names.
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # And WHICH model this domain asks for, as an ALIAS the models service
                # resolves per tenant. An ALIAS rather than a model id so an operator
                # repoints the model in that service's catalog without a deploy here.
                # Sourced from `config.agents.entity_view_model_alias`; see the prop for why
                # the default is empty and what empty MEANS.
                "ENTITY_VIEW_MODEL_ALIAS": props.entity_view_model_alias,
            },
            exclude=common_exclude,
        )
        self._entity_views_table.table.grant_read_write_data(self._views_api_fn.function)
        # Unknown-type check reads the ENTITYTYPE# projection rows; the semantic
        # validator also reads RELTYPE# and the ASSETPRED# predicate-field row.
        self._grant_entity_tables(self._views_api_fn.function, write=False)
        # The cold-path resolve the env var above configures is an IAM-authorized
        # internal route, so the endpoint alone is not enough: without this grant
        # every signed request is rejected, the caller swallows it, and the field
        # rules skip forever while looking configured.
        self._grant_schema_resolve(self._views_api_fn.function)
        # The same shape one service boundary over. Both Templates reads go
        # through the shared gateway, and the grant keeps this identity's SigV4 scope
        # least-privilege. Note what it does NOT do: every method on this API is
        # `AuthorizationType: CUSTOM`, so API Gateway never evaluates the caller role's
        # IAM policy — authorization runs in the custom authorizer, which resolves the
        # service principal against its registry ceiling (`api_stack.py`'s
        # `entity-service: [schemas:read, templates:read]`). The ceiling is the gate; this
        # statement is the boundary the identity would be held to if a method were ever
        # switched to `AWS_IAM`, and the record of what this function is entitled to.
        self._views_api_fn.function.add_to_role_policy(self._templates_read_statement())
        # The cold path. On a type-catalog projection miss the definition
        # gate asks the OWNER whether the type exists, because a miss is the normal state
        # of affairs for a type published seconds ago — the Schema Builder hand-off and
        # the import engine both create a type and a view for it in quick succession.
        # ONLY this identity holds it: the drift-plane functions read views, never the
        # type collection, and the entities API's validator resolves by id.
        self._views_api_fn.function.add_to_role_policy(self._schema_type_catalog_statement())
        # The ONE models-service route the AI generation path calls. Same posture
        # as the two statements above — the registry ceiling in `api_stack.py` is what
        # actually authorizes it (`entity-service` gains `models:invoke`); this is the
        # least-privilege record on the SigV4 identity. Narrow on purpose: invoke only. This
        # identity may not read, author or delete prompts, may not touch the model catalog,
        # and may not read another tenant's invocation history.
        self._views_api_fn.function.add_to_role_policy(self._models_invoke_statement())
        # Same route, same gap, on the entities API Lambda: its versioned-metadata
        # validator resolves through the identical ladder, so a cold
        # container there was equally unable to reach the resolver.
        api_role.add_to_principal_policy(self._schema_resolve_statement())
        # Lifecycle verbs publish EntityViewPublished/Archived/
        # RolledBack to the app event bus. Without this grant the
        # fire-and-forget publish_event helper silently drops every event.
        events.EventBus.from_event_bus_name(
            self, "EntityViewsAppBus", props.event_bus_name
        ).grant_put_events_to(self._views_api_fn.function)

        # ── Index Entities Worker (EventBridge → SQS → Lambda → OpenSearch) ─
        # Projects entity events into the tenant's entities index (kind `entity`), feeding
        # attribute search (GET /entities?q=) and identity-resolution Pass-1.
        index_entities_mq = ManagedQueue(
            self,
            "IndexEntities",
            ManagedQueueProps(
                name="entities-index",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        index_entities_queue = index_entities_mq.queue
        # A write to a tenant whose index is still provisioning is parked here and
        # retried for 24 hours (15 min visibility x 96 receives), then dead-lettered.
        index_entities_parked = ManagedQueue(
            self,
            "IndexEntitiesParked",
            ManagedQueueProps(
                name=ContentIndexConst.PARKED_QUEUE_NAMES["index-entities"],
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(ContentIndexConst.PARKED_VISIBILITY_SECONDS),
                max_receive_count=ContentIndexConst.PARKED_MAX_RECEIVE_COUNT,
                removal_policy=props.removal_policy,
            ),
        ).queue
        # The indexer runs as its own role (created here, FGAC-mapped to the entities category
        # in DataPlaneStack by its deterministic ARN). Its one delete, the search sequence of
        # an entity that is gone, must not reach the shared category role, which the relay,
        # the projector and the drift check also run as and which removes no entity row.
        indexer_role = iam.Role(
            self,
            "IndexEntitiesRole",
            role_name=NeptuneGraph.entities_indexer_role_name(resource_prefix, environment),
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Entities indexer: entity documents into OpenSearch, the search sequence",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaVPCAccessExecutionRole"
                ),
            ],
        )
        # Document writes, alias reads and by-query deletes on the entities indexes only; FGAC
        # (the entities category) narrows them further.
        _entity_index_patterns = [
            "entities-*",
            *ContentIndexConst.family_patterns(ContentIndexConst.FAMILY_ENTITIES),
        ]
        indexer_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=[
                    "es:ESHttpGet",
                    "es:ESHttpHead",
                    "es:ESHttpPost",
                    "es:ESHttpPut",
                    "es:ESHttpDelete",
                ],
                resources=[
                    *(f"{opensearch_domain_arn}/{p}" for p in _entity_index_patterns),
                    *(f"{opensearch_domain_arn}/{p}/*" for p in _entity_index_patterns),
                    f"{opensearch_domain_arn}/_msearch",
                    f"{opensearch_domain_arn}/_bulk",
                ],
            )
        )
        index_entities_fn = factory.worker_function(
            "IndexEntitiesFn",
            entry="backend/src/entities/workers/index_entities",
            handler="handler.handler",
            execution_role=indexer_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description="Index Entities Worker — projects entity events into OpenSearch",
            environment_variables={
                **self._entity_table_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # The tenant's write alias is derived per document
                # (`content_indexes.resolve_write_target`), so there is no index name.
                ContentIndexConst.ENV_PARKED_QUEUE_URL: index_entities_parked.queue_url,
            },
            exclude=common_exclude,
        )
        # The indexer reads the authoritative entity item from DynamoDB before
        # building the OpenSearch document, and writes exactly one row: every (re)index
        # allocates the entity's next search sequence with an atomic UpdateItem on its
        # SEQ row (EntityRepository.next_doc_seq), and an event for an entity that is gone
        # deletes that row again (discard_doc_seq), so it needs those two actions.
        self._grant_entity_tables(indexer_role, write=False)
        self._entities_data_table.table.grant(
            indexer_role, "dynamodb:UpdateItem", "dynamodb:DeleteItem"
        )
        index_entities_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                index_entities_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        index_entities_parked.grant_send_messages(index_entities_fn.function)
        # Announces every document write and delete (DocumentIndexed / DocumentDeleted).
        events.EventBus.from_event_bus_name(
            self, "IndexEntitiesAppBus", props.event_bus_name
        ).grant_put_events_to(index_entities_fn.function)
        index_entities_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                index_entities_parked,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "EntityEventsIndexRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "EntityEventsBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=[
                    "EntityCreated",
                    "EntityUpdated",
                    "EntityDeleted",
                    "EntityMerged",
                    # An open-identity link rewritten in place re-indexes its endpoints.
                    "RelationshipUpdated",
                    *_LIFECYCLE_EVENTS,
                    _PURGED_EVENT,
                    # A governed metadata write moves the production mirror (how a
                    # live interview is closed) without an EntityUpdated.
                    # A metadata write or alias move changes the type's field values, which
                    # the document carries as `metadata_fields` for filter, sort and counts.
                    # The indexer ignores the asset scope.
                    "EntityMetadataUpdated",
                    "MetadataAliasUpdated",
                ],
            ),
            targets=[
                AppBusTarget.queue(index_entities_queue, **self._app_bus_target_options("index"))
            ],
        )

        # ── Collection Ids Worker (Collections item events → SQS → Lambda → DynamoDB) ─
        # Keeps the entity's local copy of the collections that hold it and asks the indexer
        # above to rebuild the document, which then carries `collection_ids`. The indexer's own
        # queue is the rebuild channel, so no event is published and nothing else reacts.
        collection_ids_queue = ManagedQueue(
            self,
            "EntityCollectionIds",
            ManagedQueueProps(
                name="entities-collection-ids",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        ).queue
        collection_ids_fn = factory.worker_function(
            "EntityCollectionIdsFn",
            execution_role=factory.role_class("entity-view-revalidation"),
            entry="backend/src/entities/workers/collection_ids",
            handler="handler.handler",
            description=(
                "Entity Collection Ids Worker — keeps the entity's collection membership copy "
                "and requests a document rebuild"
            ),
            domain_layer=entities_domain_layer,
            environment_variables={
                **self._entity_table_env,
                "INDEX_QUEUE_URL": index_entities_queue.queue_url,
            },
            exclude=common_exclude,
        )
        self._grant_entity_tables(collection_ids_fn.function, write=True, delete=False)
        index_entities_queue.grant_send_messages(collection_ids_fn.function)
        collection_ids_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                collection_ids_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "EntityCollectionItemEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "EntityCollectionItemEventsBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.collections"],
                detail_type=["CollectionItemAdded", "CollectionItemRemoved"],
                detail={"kind": ["entity"]},
            ),
            targets=[
                AppBusTarget.queue(
                    collection_ids_queue, **self._app_bus_target_options("collection-ids")
                )
            ],
        )

        # ── Entity Embedding Worker (EventBridge → SQS → Lambda → OpenSearch k-NN) ─
        # Embeds an entity's name/description/own-type description/aliases with Bedrock
        # Titan and writes
        # the vector to the entities-vectors index that semantic entity search
        # queries. Same shape and role as the indexer above: it re-reads the
        # authoritative item, so a standard queue is enough (every event converges
        # on the current row), and it removes the vector for a deleted or merged-away
        # entity — which is also how an erasure (EntityDeleted) reaches the vector.
        entity_embedding_mq = ManagedQueue(
            self,
            "EntitiesEmbedding",
            ManagedQueueProps(
                name="entities-embedding",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        entity_embedding_fn = factory.worker_function(
            "EntityEmbeddingFn",
            entry="backend/src/entities/workers/update_entity_embedding",
            handler="handler.handler",
            execution_role=entities_os_role,
            # The own-type `description` metadata is part of the embedded text; it is
            # read through the domain repository (type catalog + assembled metadata),
            # exactly as the indexer above reads it, with the same role and grants.
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description=(
                "Entity Embedding Worker — Bedrock Titan embeddings into the "
                "OpenSearch entity-vectors index"
            ),
            environment_variables={
                **self._entity_table_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                "ENTITY_VECTORS_INDEX": OsConst.INDEX_ENTITY_VECTORS,
            },
            exclude=common_exclude,
        )
        self._grant_entity_tables(entities_os_role, write=False)
        entities_os_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[
                    f"arn:{self.partition}:bedrock:{self.region}::foundation-model/"
                    f"{OsConst.ENTITY_EMBEDDING_MODEL_ID}"
                ],
            )
        )
        entity_embedding_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                entity_embedding_mq.queue,
                batch_size=10,
                report_batch_item_failures=True,
                # One Bedrock call per entity: a bulk import must queue rather than
                # fan out into InvokeModel throttling (which only adds retries).
                max_concurrency=10,
            )
        )
        app_bus_rule(
            self,
            "EntityEventsEmbeddingRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "EntityEmbeddingEventsBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=[
                    "EntityCreated",
                    "EntityUpdated",
                    "EntityDeleted",
                    "EntityMerged",
                    *_LIFECYCLE_EVENTS,
                    _PURGED_EVENT,
                    # The own-type `description` (the summary of an interview or a story)
                    # is embedded, and it changes through a metadata write. The worker
                    # ignores the asset scope; an unchanged text costs no Bedrock call.
                    "EntityMetadataUpdated",
                    "MetadataAliasUpdated",
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    entity_embedding_mq.queue, **self._app_bus_target_options("embedding")
                )
            ],
        )

        # ── Rollup Worker (identity lane + merges → SQS → Lambda → DynamoDB) ─
        # Projects the identity segment lane into per-entity aggregates.
        #
        # It re-READS the lane through the Asset Service API rather than trusting
        # the event, because segment events are identifiers-only by design. That is
        # what makes duplicate and out-of-order delivery harmless: every invocation
        # derives its answer from current state rather than from the message that
        # woke it, so no dedup table and no ordering guarantee is needed — neither of
        # which EventBridge could provide anyway.
        rollup_mq = ManagedQueue(
            self,
            "EntityRollup",
            ManagedQueueProps(
                name="entities-rollup",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # A crowded asset means many identities, each costing a ledger write
                # plus a conditional fold. Generous relative to the indexer's work.
                visibility_timeout=Duration.seconds(900),
                removal_policy=props.removal_policy,
            ),
        )
        rollup_queue = rollup_mq.queue
        rollup_fn = factory.worker_function(
            "EntityRollupFn",
            execution_role=factory.role_class("entity-view-revalidation"),
            entry="backend/src/entities/workers/rollup",
            handler="handler.handler",
            domain_layer=entities_domain_layer,
            description="Entity Rollup Worker — folds the identity lane into per-entity aggregates",
            environment_variables={
                **self._entity_table_env,
                # The shared REST API. The worker calls GET /assets/{id}/segments
                # signed as SERVICE#entities-rollup-worker (assets:read).
                "ASSETS_API_URL": api_gateway_endpoint,
            },
            exclude=common_exclude,
        )
        self._grant_entity_tables(rollup_fn.function, write=True)
        # Cross-domain READ over the signed API, scoped to the one route it calls.
        # Deliberately not a grant on the assets table: the segment plane's
        # version/alias semantics live in that service, and a second implementation
        # of them here would drift the first time the plane changes.
        rollup_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/assets/*/segments"
                ],
            )
        )
        rollup_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                rollup_queue,
                batch_size=5,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "IdentityRollupRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "RollupEventsBus", props.event_bus_name
            ),
            # Two sources on one rule. The asset side is the lane commit; the entity
            # side is a merge, which has to re-parent the loser's ledger rows onto
            # the survivor — an operation only possible because the ledger exists.
            #
            # The namespace is NOT filterable here (the rule matches detail-type), so
            # every committed lane in the deployment arrives and the worker filters.
            event_pattern=events.EventPattern(
                source=["media-lake.assets", "media-lake.entities"],
                detail_type=["AssetMetadataUpdated", "EntityMerged"],
            ),
            targets=[AppBusTarget.queue(rollup_queue, **self._app_bus_target_options("rollup"))],
        )

        # ── Erasure Worker + Retention Sweeper ─────────────────────────
        # Erasure is the direct benefit of bringing face recognition in-house: one
        # worker, one list of things to remove, all of them inside Media Lake, and
        # every one reachable from an entity id through a named key path. Under the
        # external stack it was not expressible at all.
        #
        # Invoked directly (not queued): an erasure is a request with an owner
        # waiting on it, and it is idempotent + step-checkpointed, so a retry resumes
        # rather than restarting. The sweeper shares the code and is scheduled.
        # (Both bucket names were resolved above, for the API Lambda's crop reads.)

        erasure_env = {
            **self._entity_table_env,
            "ASSETS_API_URL": api_gateway_endpoint,
            "REVIEWS_API_URL": api_gateway_endpoint,
            "DERIVED_BUCKET": derived_bucket_name,
            "RUNTIME_DATA_BUCKET": runtime_data_bucket_name,
            # Presentation art (presentation-art). The erasure worker HARD-deletes
            # by prefix here, unlike every other path, which only tags art for the
            # lifecycle rule — an erasure that left a recoverable portrait behind
            # would not have erased anything.
            "DISPLAY_BUCKET": display_bucket_name,
            # The artifact prefix's own clock, from config rather than the
            # sweeper's compiled-in fallback, so the retention window for face
            # crops is a reviewed decision instead of a default nobody chose.
            "RUN_ARTIFACT_TTL_DAYS": str(faces.run_artifact_ttl_days),
            # Stored voiceprints: erasure, EntityDeleted, the tenant purge and the
            # retention pass delete them from the speaker index.
            **voice_vector_env,
            "RESOURCE_PREFIX": resource_prefix,
            "ENVIRONMENT": environment,
        }

        erasure_fn = factory.worker_function(
            "IdentityErasureFn",
            entry="backend/src/entities/workers/erasure",
            handler="handler.handler",
            domain_layer=entities_domain_layer,
            profile=LambdaProfiles.HEAVY,
            description="Identity Erasure Worker — removes a person identity from every plane",
            environment_variables=erasure_env,
            exclude=common_exclude,
        )
        sweeper_fn = factory.worker_function(
            "IdentityRetentionSweeperFn",
            entry="backend/src/entities/workers/erasure",
            handler="sweeper.handler",
            domain_layer=entities_domain_layer,
            description="Identity Retention Sweeper — run-artifact expiry + collection reconciliation",
            environment_variables=erasure_env,
            exclude=common_exclude,
        )

        self._grant_entity_tables(erasure_fn.function, write=True)
        # Read-write, not read: the orphan reconciliation (sweeper pass 4) records each
        # unowned vector it finds (ORPHANFACE#) and drops the record once the vector is
        # deleted or registered. It writes no other item type.
        self._grant_entity_tables(sweeper_fn.function, write=True)

        # ── Index erasure triggers ──
        # Two EventBridge routes into the SAME worker: the platform route's
        # FaceIndexErasureRequested (one custom index) and the tenants domain's
        # TenantDeletionRequested (every index the tenant has). Events rather than
        # a direct invoke so the API role holds no lambda:InvokeFunction and the job
        # gets retry + DLQ for free. The worker re-invokes ITSELF when a paged walk
        # runs low on budget, hence the self-invoke grant.
        erasure_dlq = ManagedDeadLetterQueue(
            self,
            "IdentityErasureIndexJobs",
            ManagedDeadLetterQueueProps(
                name="entities-index-erasure-dlq",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                encryption_key=self._rule_dlqs.key,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        # The rule's DLQ holds events that could not be DELIVERED, and only on the classic
        # bus: an EventsV2 subscriber reports delivery failures to the stack's shared queue.
        # Either way the function is invoked asynchronously, so a FAILED erasure would be
        # retried twice by Lambda and then dropped. Its on-failure destination keeps the
        # event in this queue (and its alarm), on both buses.
        erasure_fn.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(erasure_dlq),
            retry_attempts=2,
        )
        erasure_bus = events.EventBus.from_event_bus_name(
            self, "IdentityErasureBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "FaceIndexErasureRequestedRule",
            event_bus=erasure_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=["FaceIndexErasureRequested"],
            ),
            targets=[
                AppBusTarget.function(
                    erasure_fn.function,
                    retry_attempts=2,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=erasure_dlq,
                )
            ],
            description="Platform-requested face index erasure → identity erasure worker",
        )
        app_bus_rule(
            self,
            "TenantDeletionFaceIndexesRule",
            event_bus=erasure_bus,
            event_pattern=events.EventPattern(
                source=[Tenants.EVENT_SOURCE],
                detail_type=[Tenants.TENANT_DELETION_REQUESTED],
            ),
            targets=[
                AppBusTarget.function(
                    erasure_fn.function,
                    retry_attempts=2,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=erasure_dlq,
                )
            ],
            description="Tenant cascade delete → erase every face index, ack TenantDataErased",
        )
        # Self re-invoke for the paged index walk. An explicit ARN rather than
        # `grant_invoke(self)`: granting a function invoke on itself through the L2
        # helper references the function ARN from its own role's policy, which CDK
        # resolves as a circular dependency.
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureReinvokeSelf",
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{resource_prefix}-{environment}-identityerasurefn"
                ],
            )
        )
        erasure_bus.grant_put_events_to(erasure_fn.function)
        # The sweeper's pass 8 publishes IdentityProposalOpened for unpublished open
        # proposals (person-faces); the voice registry's expiry inside pass 6
        # publishes IdentityProposalClosed.
        erasure_bus.grant_put_events_to(sweeper_fn.function)

        # ── Identity proposals worker (person-faces, defect D-2) ──
        # The only consumer of the resolution review queue the data plane owns. The queue
        # is read from SSM and imported here, so the consume grant lands on this
        # worker's role in this stack (a grant in the data plane would be a cycle). The
        # queue is SQS-managed encrypted, so no KMS grant is needed.
        review_queue = sqs.Queue.from_queue_attributes(
            self,
            "IdentityResolutionReviewQueue",
            queue_arn=ssm.StringParameter.value_for_string_parameter(
                self, NeptuneGraph.SSMPaths.identity_review_queue_arn(resource_prefix, environment)
            ),
            queue_url=ssm.StringParameter.value_for_string_parameter(
                self, NeptuneGraph.SSMPaths.identity_review_queue_url(resource_prefix, environment)
            ),
        )
        identity_proposals_fn = factory.worker_function(
            "IdentityProposalsFn",
            entry="backend/src/entities/workers/identity_proposals",
            handler="handler.handler",
            domain_layer=entities_domain_layer,
            profile=LambdaProfiles.BACKGROUND,
            description="Identity Proposals Worker — name-variant proposals from the resolution review queue",
            environment_variables={**self._entity_table_env},
            exclude=common_exclude,
        )
        self._grant_entity_tables(identity_proposals_fn.function, write=True)
        erasure_bus.grant_put_events_to(identity_proposals_fn.function)
        review_queue.grant_consume_messages(identity_proposals_fn.function)
        identity_proposals_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                review_queue, batch_size=10, report_batch_item_failures=True
            )
        )

        # ── Identity review apply worker (person-faces) ──
        # A reviewer's decision on an identity.proposal item. The worker re-reads the
        # review from the Reviews API (signed, as entities-identity-review-apply, whose
        # registry ceiling is reviews:read), applies it through the same per-kind rule
        # as the voices decide route, and closes the proposal (IdentityProposalClosed)
        # or reports IdentityProposalApplyFailed.
        review_apply_dlq = ManagedDeadLetterQueue(
            self,
            "IdentityReviewApplyDlq",
            ManagedDeadLetterQueueProps(
                name="entities-identity-review-apply-dlq",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                encryption_key=self._rule_dlqs.key,
                removal_policy=props.removal_policy,
            ),
        ).dlq
        review_apply_fn = factory.worker_function(
            "IdentityReviewApplyFn",
            entry="backend/src/entities/workers/identity_review_apply",
            handler="handler.handler",
            domain_layer=entities_domain_layer,
            profile=LambdaProfiles.BACKGROUND,
            description="Identity Review Apply Worker — applies decided identity.proposal reviews",
            environment_variables={
                **self._entity_table_env,
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # A voice merge or bind runs the same voice_registry_ops as
                # `POST /entities/voices/proposals/{id}/decide`, which deletes and
                # puts centroids on the cluster index; a name-variant merge runs
                # merge_key_art, which skips without the display bucket.
                **voice_vector_env,
                "DISPLAY_BUCKET": display_bucket_name,
                # A face decision binds and enrolls through the face-cluster registry
                # (person-faces): the crop bucket, the collection-id components
                # and the face flags the enrollment honours.
                **identity_feature_env,
                "DERIVED_BUCKET": derived_bucket_name,
                "RESOURCE_PREFIX": resource_prefix,
                "ENVIRONMENT": environment,
            },
            exclude=common_exclude,
        )
        self._grant_entity_tables(review_apply_fn.function, write=True)
        erasure_bus.grant_put_events_to(review_apply_fn.function)
        # The API function's EntitiesVoiceClusterVectors statement: the cluster index only.
        review_apply_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="IdentityReviewApplyVoiceClusterVectors",
                actions=[
                    "s3vectors:QueryVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                    "s3vectors:DeleteVectors",
                ],
                resources=[voice_cluster_index_arn],
            )
        )
        # The API function's EntitiesWritePresentationArt statement: merge_key_art
        # copies the loser's art into the survivor's prefix and tags the loser's
        # Copy and tag only (copy_object, put/delete_object_tagging): the merge
        # supersedes the loser's art and never deletes an object, so no
        # s3:DeleteObject, under tenant/* of the display bucket only.
        review_apply_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="IdentityReviewApplyPresentationArt",
                actions=[
                    "s3:PutObject",
                    "s3:GetObject",
                    "s3:PutObjectTagging",
                    "s3:GetObjectTagging",
                    "s3:DeleteObjectTagging",
                ],
                resources=[f"arn:aws:s3:::{display_bucket_name}/tenant/*"],
            )
        )
        # Face decisions (person-faces): the registry's collection (bind,
        # merge, keep-distinct) and, for a confirmed binding, enrollment of the
        # cluster's crops in the person's default index: the API function's
        # EntitiesFaceClusterRegistry, EntitiesIndexTenantFaces and EntitiesCheckFaceCrops
        # statements, and the crop reads and copies behind them.
        if faces.enabled and faces.enrollment_enabled:
            review_apply_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="IdentityReviewApplyFaceClusterRegistry",
                    actions=[*IdentityFeatures.REKOGNITION_FACE_CLUSTER_ACTIONS],
                    resources=[
                        f"arn:aws:rekognition:{self.region}:{self.account}:"
                        f"collection/{resource_prefix}-{environment}-"
                        f"{IdentityFeatures.FACE_CLUSTER_COLLECTION_INFIX}*"
                    ],
                )
            )
            review_apply_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="IdentityReviewApplyEnrollFaces",
                    actions=[
                        *IdentityFeatures.REKOGNITION_TENANT_COLLECTION_WRITE_ACTIONS,
                        *IdentityFeatures.REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
                    ],
                    resources=[
                        f"arn:aws:rekognition:{self.region}:{self.account}:"
                        f"collection/{resource_prefix}-{environment}-t-*"
                    ],
                )
            )
            review_apply_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="IdentityReviewApplyCheckFaceCrops",
                    actions=["rekognition:DetectFaces"],
                    resources=["*"],
                )
            )
            review_apply_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="IdentityReviewApplyFaceCrops",
                    actions=["s3:GetObject"],
                    resources=[f"arn:aws:s3:::{derived_bucket_name}/tenants/*"],
                )
            )
            review_apply_fn.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="IdentityReviewApplyWriteFaceCrops",
                    actions=["s3:PutObject", "s3:DeleteObject"],
                    resources=[
                        f"arn:aws:s3:::{derived_bucket_name}/tenants/*/face-clusters/*",
                        f"arn:aws:s3:::{derived_bucket_name}/tenants/*/faces/*/registry-*",
                    ],
                )
            )
        # The one cross-service call: the Reviews detail read, nothing else.
        review_apply_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="IdentityReviewApplyReadReview",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/reviews/*"
                ],
            )
        )
        # Invoked asynchronously by the rule: a failed apply is retried by Lambda and
        # then kept in the DLQ (and its alarm) rather than dropped.
        review_apply_fn.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(review_apply_dlq),
            retry_attempts=2,
            max_event_age=Duration.hours(1),
        )
        app_bus_rule(
            self,
            "IdentityReviewDecidedRule",
            event_bus=erasure_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.reviews"],
                detail_type=["ReviewDecisionSubmitted"],
                detail={"purpose": ["identity.proposal"]},
            ),
            targets=[
                AppBusTarget.function(
                    review_apply_fn.function,
                    retry_attempts=3,
                    max_event_age=Duration.hours(1),
                    dead_letter_queue=review_apply_dlq,
                )
            ],
            description="Identity proposal review decided → apply it in the entities domain",
        )

        # Stored voiceprints. Two more routes into the
        # erasure worker: a deleted person's voice vectors (EntityDeleted), and a
        # tenant whose voiceprint switch left `persistent` (VoiceprintPurgeRequested).
        app_bus_rule(
            self,
            "VoiceEvidenceEntityDeletedRule",
            event_bus=erasure_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=["EntityDeleted", "VoiceprintPurgeRequested"],
            ),
            targets=[
                AppBusTarget.function(
                    erasure_fn.function,
                    retry_attempts=2,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=erasure_dlq,
                )
            ],
            description="Deleted person or voiceprints switched off → delete stored voiceprints",
        )
        # The tenant face switch (person-faces): a tenant whose switch left
        # `persistent` has its enrolled faces deleted. Same retry, max event age and DLQ
        # as the voiceprint purge rule above.
        app_bus_rule(
            self,
            "FacePurgeRequestedRule",
            event_bus=erasure_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=["FacePurgeRequested"],
            ),
            targets=[
                AppBusTarget.function(
                    erasure_fn.function,
                    retry_attempts=2,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=erasure_dlq,
                )
            ],
            description="Faces switched off persistent → delete the tenant's enrolled faces",
        )
        # The worker deletes by key from the rows, and tenant erasure and the purge
        # walk the speaker index for vectors still carrying the tenant id
        # (ListVectors with metadata needs GetVectors too). The speaker index only.
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureDeleteVoiceVectors",
                actions=[
                    "s3vectors:DeleteVectors",
                    "s3vectors:ListVectors",
                    "s3vectors:GetVectors",
                ],
                resources=[voice_index_arn],
            )
        )
        # Pass 5 — voiceprint retention: detach by key, no walk.
        sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SweeperExpireVoiceVectors",
                actions=["s3vectors:DeleteVectors"],
                resources=[voice_index_arn],
            )
        )
        # The voice registry. Erasure and the tenant purge delete
        # clusters by key and then walk the cluster index for the tenant; an asset
        # purge re-puts recomputed centroids. The cluster index only.
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureVoiceClusterVectors",
                actions=[
                    "s3vectors:DeleteVectors",
                    "s3vectors:ListVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                ],
                resources=[voice_cluster_index_arn],
            )
        )
        # Pass 6: retention deletes clusters; dropping capped contributions, finishing
        # merges and repairing pending vectors re-put centroids. No walk.
        sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SweeperVoiceClusterVectors",
                actions=[
                    "s3vectors:DeleteVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                ],
                resources=[voice_cluster_index_arn],
            )
        )
        # A permanently deleted hour or source asset leaves the voice registry: its hour
        # speakers' contributions go and the clusters' centroids are recomputed. Moving to the trash is not matched, so a restore loses nothing.
        app_bus_rule(
            self,
            "VoiceClusterAssetPurgedRule",
            event_bus=erasure_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=["AssetPermanentlyDeleted"],
            ),
            targets=[
                AppBusTarget.function(
                    erasure_fn.function,
                    retry_attempts=2,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=erasure_dlq,
                )
            ],
            description="Permanently deleted asset → drop its hour speakers from the voice registry",
        )

        # Rekognition: the erasure worker deletes stored vectors from a TENANT
        # collection, and the sweeper reaps leaked TRANSIENT ones. With the sweeper's
        # orphan pass below, these are the only principals in the deployment that may
        # delete a tenant collection's faces — no pipeline role can.
        # This is the boundary worth having enforced by IAM rather than by code.
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureDeleteTenantFaces",
                actions=["rekognition:DeleteFaces", "rekognition:DeleteCollection"],
                resources=[
                    f"arn:aws:rekognition:{self.region}:{self.account}:"
                    f"collection/{resource_prefix}-{environment}-t-*"
                ],
            )
        )
        # Pass 4 — orphan reconciliation. A vector in a TENANT collection that no face
        # row owns is invisible to erasure (which walks rows), so the sweeper lists the
        # tenant's indexes and deletes a vector that stays unowned past the grace
        # period. The third principal allowed to delete tenant faces, and only on the
        # tenant pattern; it still holds no IndexFaces and no DeleteCollection there.
        sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SweeperReconcileTenantFaces",
                actions=["rekognition:ListFaces", "rekognition:DeleteFaces"],
                resources=[
                    f"arn:aws:rekognition:{self.region}:{self.account}:"
                    f"collection/{resource_prefix}-{environment}-t-*"
                ],
            )
        )
        # The face-cluster registry collection (person-faces): the face purge
        # and tenant erasure delete it; the sweeper's pass 4 lists it for vectors no
        # FACEVEC# row owns and pass 7 drops expired clusters' and over-cap vectors.
        face_cluster_arn = (
            f"arn:aws:rekognition:{self.region}:{self.account}:"
            f"collection/{resource_prefix}-{environment}-"
            f"{IdentityFeatures.FACE_CLUSTER_COLLECTION_INFIX}*"
        )
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureFaceClusterRegistry",
                actions=[
                    "rekognition:DeleteCollection",
                    "rekognition:DeleteFaces",
                    "rekognition:ListFaces",
                ],
                resources=[face_cluster_arn],
            )
        )
        sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SweeperFaceClusterRegistry",
                actions=["rekognition:DeleteFaces", "rekognition:ListFaces"],
                resources=[face_cluster_arn],
            )
        )
        sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="SweeperReapTransientCollections",
                actions=[
                    "rekognition:ListCollections",
                    "rekognition:DescribeCollection",
                    "rekognition:DeleteCollection",
                ],
                # ListCollections takes no resource, so it is granted on "*" while
                # the destructive Describe/Delete are pattern-scoped by the same
                # statement's resource list. The `t-` infix is what keeps
                # `transient-*` from matching a tenant collection. Pass 2 also reaps
                # entities-owned `ft-*` collections .
                resources=["*"],
                conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
            )
        )

        # Face crops live in the Derived bucket under the entity prefix; run
        # artifacts (frames, crops, candidate evidence) live in the runtime-data
        # bucket under the run prefix. Both are prefix deletes, and the worker
        # refuses a prefix that does not name a tenant AND an entity/run.
        # The sweeper deletes a face's crop in the Derived bucket when face retention
        # (pass 7, person-faces) detaches it.
        for bucket_name, functions in (
            (derived_bucket_name, (erasure_fn, sweeper_fn)),
            (runtime_data_bucket_name, (erasure_fn, sweeper_fn)),
        ):
            for fn in functions:
                fn.function.add_to_role_policy(
                    iam.PolicyStatement(
                        actions=["s3:ListBucket"],
                        resources=[f"arn:aws:s3:::{bucket_name}"],
                    )
                )
                fn.function.add_to_role_policy(
                    iam.PolicyStatement(
                        actions=["s3:DeleteObject", "s3:GetObject"],
                        resources=[f"arn:aws:s3:::{bucket_name}/tenants/*"],
                    )
                )

        # Presentation art is a THIRD prefix delete, kept out of the loop above
        # because its bucket root is `tenant/` (singular) rather than `tenants/`.
        # Folding it in with a shared resource suffix is exactly how this ends up
        # granting nothing and deleting nothing while every step reports success.
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureListPresentationArt",
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{display_bucket_name}"],
            )
        )
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ErasureDeletePresentationArt",
                actions=["s3:DeleteObject", "s3:GetObject"],
                resources=[f"arn:aws:s3:::{display_bucket_name}/tenant/*"],
            )
        )

        # The two governed writes erasure makes through other services' APIs. Scoped
        # to the exact routes: the redaction route is the one place this plane's
        # immutability rule is broken, so the grant naming it is the audit trail.
        erasure_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/POST/v1/assets/*/segments/redact",
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/POST/v1/reviews/identity/redact",
                ],
            )
        )
        events.Rule(
            self,
            "IdentityRetentionSweepSchedule",
            # Daily. The sweeper is a cost backstop and a drift reconciler, and
            # nothing user-visible depends on it having run — there is no expiring
            # row a reader could observe in a stale state.
            schedule=events.Schedule.rate(Duration.days(1)),
            targets=[
                events_targets.LambdaFunction(
                    sweeper_fn.function, **self._rule_target_options("retention-sweep")
                )
            ],
            description="Daily identity retention sweep (run artifacts + collection reconciliation)",
        )

        self._wire_trash_purge(
            erasure_fn=erasure_fn,
            read_role=api_role,
            trash=props.entities.trash,
            observability=observability,
            resource_prefix=resource_prefix,
            environment=environment,
        )

        self._wire_projection_verifier(
            factory=factory,
            entities_domain_layer=entities_domain_layer,
            opensearch_layer=opensearch_layer,
            neptune_client_layer=neptune_client_layer,
            read_role=api_role,
            erasure_fn=erasure_fn,
            opensearch_endpoint=opensearch_endpoint,
            neptune_endpoint=neptune_read_endpoint,
            neptune_port=neptune_port,
            common_exclude=common_exclude,
        )

        self._wire_activity_relay(
            factory=factory,
            entities_domain_layer=entities_domain_layer,
            opensearch_layer=opensearch_layer,
            entities_os_role=entities_os_role,
            read_role=api_role,
            opensearch_domain_arn=opensearch_domain_arn,
            opensearch_endpoint=opensearch_endpoint,
            common_exclude=common_exclude,
            event_bus_name=props.event_bus_name,
            observability=observability,
            resource_prefix=resource_prefix,
            environment=environment,
            removal_policy=props.removal_policy,
            alarms=props.entities.alarms,
        )

        self._wire_count_drift(
            factory=factory,
            entities_domain_layer=entities_domain_layer,
            opensearch_layer=opensearch_layer,
            entities_os_role=entities_os_role,
            opensearch_domain_arn=opensearch_domain_arn,
            opensearch_endpoint=opensearch_endpoint,
            common_exclude=common_exclude,
            observability=observability,
            resource_prefix=resource_prefix,
            environment=environment,
            alarms=props.entities.alarms,
        )
        self._wire_entity_write_alarms(
            observability=observability,
            resource_prefix=resource_prefix,
            environment=environment,
            alarms=props.entities.alarms,
        )

        self._wire_face_index_provisioning(
            factory=factory,
            faces=faces,
            entities_domain_layer=entities_domain_layer,
            common_exclude=common_exclude,
            event_bus_name=props.event_bus_name,
            api_gateway_endpoint=api_gateway_endpoint,
            observability=observability,
            resource_prefix=resource_prefix,
            environment=environment,
            removal_policy=props.removal_policy,
        )
        # ── Project Read Plane Worker ─────
        # EventBridge → SQS → Lambda → the tenant's relationship documents (kind
        # `relationship` in `entities_{t}`), every edge including asset-sourced links.
        # Same platform worker pattern as IndexEntities: ManagedQueue owns the
        # DLQ + depth alarm.
        project_read_plane_mq = ManagedQueue(
            self,
            "ProjectReadPlane",
            ManagedQueueProps(
                name="entities-project-read-plane",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        project_read_plane_queue = project_read_plane_mq.queue
        project_read_plane_fn = factory.worker_function(
            "ProjectReadPlaneFn",
            entry="backend/src/entities/workers/project_read_plane",
            handler="handler.handler",
            execution_role=entities_os_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description=(
                "Project Read Plane Worker — maintains the relationship documents "
                "entity pages render from"
            ),
            environment_variables={
                **self._entity_table_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # Cold-path capabilities read (predicate-field set) and the asset
                # link snapshot (`GET /assets/{id}/link-snapshot`).
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
            },
            exclude=common_exclude,
        )
        project_read_plane_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                project_read_plane_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        # The projector reads endpoint truth (ENTITY# rows + ENTITYTYPE#
        # bindings + REL# rows — read grant already held via IndexEntities) and
        # WRITES the per-tenant ASSETPRED# predicate-set row.
        # No DeleteItem: this role is shared by the read-plane projector,
        # the Activity relay and the drift check, and none of them removes rows.
        self._grant_entity_tables(entities_os_role, write=True, delete=False)
        # Sanctioned cold-path capabilities read through the shared API
        # Gateway (IAM SigV4, X-Source-Service: entity-service).
        entities_os_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/schemas/capabilities",
                    # The asset snapshot an asset-sourced relationship carries
                    # (`assets:read` in the entity-service ceiling).
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    "*/*/GET/v1/assets/*/link-snapshot",
                ],
            )
        )
        # Rules: EventBridge patterns AND across fields, so each source family
        # pairs with its own detail-type list (lineage two-rule exemplar).
        read_plane_bus = events.EventBus.from_event_bus_name(
            self, "ReadPlaneEventsBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "ReadPlaneEntityEventsRule",
            event_bus=read_plane_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=[
                    "RelationshipCreated",
                    "AssetRelationshipCreated",
                    "RelationshipUpdated",
                    "RelationshipDeleted",
                    "EntityUpdated",
                    "EntityDeleted",
                    "EntityMerged",
                    # Trash / restore / purge start flip the status on every projected
                    # relationship and asset-link document of the entity.
                    *_LIFECYCLE_EVENTS,
                    "EntityMetadataUpdated",
                    # Alias moves (promote/rollback) repoint the entity row's
                    # production metadata mirror — bindings must re-resolve.
                    "MetadataAliasUpdated",
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    project_read_plane_queue, **self._app_bus_target_options("read-plane")
                )
            ],
        )
        app_bus_rule(
            self,
            "ReadPlaneSchemaEventsRule",
            event_bus=read_plane_bus,
            event_pattern=events.EventPattern(
                source=[SchemaSvc.EVENT_SOURCE],
                # A pattern that names the wrong detail-type matches nothing and EventBridge
                # drops the event without a trace.
                detail_type=[
                    SchemaSvc.EventTypes.BLOCK_VERSION_PUBLISHED,
                    # A presentation PATCH can move the display-role bindings
                    # (title/subtitle/thumbnail fields) the display sub-docs are
                    # built from. The worker diffs the event's own before/after
                    # and only sweeps when a role actually moved.
                    SchemaSvc.EventTypes.BLOCK_PRESENTATION_UPDATED,
                    # An index flag turned on in place can add a filterable asset field, which
                    # the ASSETPRED# row (the predicate set of an asset link) is built from.
                    SchemaSvc.EventTypes.BLOCK_SETTINGS_UPDATED,
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    project_read_plane_queue, **self._app_bus_target_options("read-plane")
                )
            ],
        )
        # A SYSTEM block publish names the reserved partition, which the schema rule above
        # skips, so a tenant's relationship display values and ASSETPRED# row would stay stale
        # after one. The indexes domain emits ContentIndexReconciled for each tenant once the
        # tenant's own index is mapped; that is the tenant-scoped signal to sweep on.
        app_bus_rule(
            self,
            "ReadPlaneContentIndexReconciledRule",
            event_bus=read_plane_bus,
            description="Content-index reconcile runs → read-plane predicate and display sweeps",
            event_pattern=events.EventPattern(
                source=[ContentIndexConst.EVENT_SOURCE],
                detail_type=[ContentIndexConst.RECONCILED_DETAIL_TYPE],
            ),
            targets=[
                AppBusTarget.queue(
                    project_read_plane_queue, **self._app_bus_target_options("read-plane")
                )
            ],
        )
        # The asset detail-types the assets domain actually emits today for
        # display/predicate freshness (no AssetDeleted/AssetUpdated emitters
        # exist — trash/purge are the delete signals).
        # RepresentationRegistered is how a thumbnail/proxy appears after link
        # time: without it, an asset linked before its pipeline ran kept a null
        # asset_display.thumbnail snapshot forever.
        app_bus_rule(
            self,
            "ReadPlaneAssetEventsRule",
            event_bus=read_plane_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=[
                    "AssetMetadataUpdated",
                    "AssetReclassified",
                    "AssetMovedToTrash",
                    "AssetRestoredFromTrash",
                    "AssetPermanentlyDeleted",
                    "RepresentationRegistered",
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    project_read_plane_queue, **self._app_bus_target_options("read-plane")
                )
            ],
        )

        # ── Project Schema Types Worker (Schema events → SQS → Lambda → DynamoDB) ─
        # A single generalized worker maintains BOTH type-catalog projections in
        # the entities table from Schema Service lifecycle events:
        #   - scope=entity       → SK=ENTITYTYPE# rows  (GET /entities/types)
        #   - scope=relationship → SK=RELTYPE#   rows  (GET /entities/relationship-types
        #                          + link-time endpoint/cardinality enforcement)
        # so the Entity Service never reads the Schema Service directly.
        project_types_mq = ManagedQueue(
            self,
            "ProjectSchemaTypes",
            ManagedQueueProps(
                name="entities-project-schema-types",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        project_types_queue = project_types_mq.queue
        project_types_fn = factory.worker_function(
            "ProjectSchemaTypesFn",
            entry="backend/src/entities/workers/project_schema_types",
            handler="handler.handler",
            # Reuse the entities api_role: it already has read/write on the
            # entities table (where the SK=ENTITYTYPE#/RELTYPE# projection rows
            # live) plus VPC + basic-execution managed policies. The worker only
            # writes the projections; the SqsEventSource grants queue-consume below.
            execution_role=api_role,
            domain_layer=entities_domain_layer,
            vpc=True,
            description=(
                "Project Schema Types Worker — maintains the entity-type + "
                "relationship-type catalogs from Schema Service events"
            ),
            environment_variables={
                **self._entity_table_env,
            },
            exclude=common_exclude,
        )
        project_types_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                project_types_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "SchemaTypeEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "SchemaEventsBus", props.event_bus_name
            ),
            description=(
                "Block publish/retire → the ENTITYTYPE#/RELTYPE# catalogs that link-time "
                "enforcement reads"
            ),
            event_pattern=events.EventPattern(
                source=[SchemaSvc.EVENT_SOURCE],
                # Without `BlockVersionPublished` here, every entity and relationship type
                # imported from a template package is absent from the catalog while the
                # Schema Service reports it active — and the only symptom is a 404 from the
                # link route two services away, because an unmatched pattern is silent.
                detail_type=[
                    SchemaSvc.EventTypes.BLOCK_VERSION_PUBLISHED,
                    SchemaSvc.EventTypes.BLOCK_DEPRECATED,
                    SchemaSvc.EventTypes.BLOCK_ARCHIVED,
                    # One major retired: the type row's `resolvable_major` moves down, so a
                    # field filter is not validated against a major new writes no longer use.
                    SchemaSvc.EventTypes.BLOCK_VERSION_DEPRECATED,
                    SchemaSvc.EventTypes.BLOCK_VERSION_ARCHIVED,
                    # A mutable presentation PATCH re-labels the catalog row
                    # (title/subtitle/thumbnail pointers, plural, columns)
                    # without a publish. Absent here, an author's presentation
                    # edit reaches no entity surface until the next major —
                    # silently, for the same unmatched-pattern reason.
                    SchemaSvc.EventTypes.BLOCK_PRESENTATION_UPDATED,
                    # The loose-blob switch moves in place; the type row keeps it for the
                    # entity indexer.
                    SchemaSvc.EventTypes.BLOCK_SETTINGS_UPDATED,
                ],
            ),
            targets=[
                AppBusTarget.queue(project_types_queue, **self._app_bus_target_options("types"))
            ],
        )

        # ── Derive Depictions Worker ───────────────────────────────────────
        # Entity events → SQS → Lambda → derived `production-location —depicts→
        # narrative-location` edges. A production scene that `uses-location` a production
        # location and `represents` a narrative scene `set-in` a story place is, by itself,
        # the statement that the real place stood in for the story place; the worker writes
        # that statement as the `depicts` edge the narrative-location page maps, scoped and
        # dated from the scenes, and retires it when the production data stops saying so. A
        # production set the scene `uses-object` is a place the same way. In-domain (it
        # writes the entities table the API owns), so the API's role is reused: entities
        # table read/write and PutEvents on the bus, nothing more.
        derive_depictions_mq = ManagedQueue(
            self,
            "DeriveDepictions",
            ManagedQueueProps(
                name="entities-derive-depictions",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        derive_depictions_queue = derive_depictions_mq.queue
        derive_depictions_fn = factory.worker_function(
            "DeriveDepictionsFn",
            entry="backend/src/entities/workers/derive_depictions",
            handler="handler.handler",
            execution_role=api_role,
            domain_layer=entities_domain_layer,
            vpc=True,
            description=(
                "Derive Depictions Worker — keeps the derived production location/set→"
                "narrative-location depicts edges equal to the production scenes that imply them"
            ),
            environment_variables={
                # EVENT_BUS_NAME is injected by LambdaFactory.
                **self._entity_table_env,
            },
            exclude=common_exclude,
        )
        derive_depictions_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                derive_depictions_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        # Two rules because EventBridge ANDs across fields: the link events are narrowed
        # to the five contracts the derivation reads (every other link, including the
        # `depicts` edges this worker writes, never reaches the queue; `uses-object`
        # links to props and costumes do, and the worker drops them); the entity
        # events carry no type to narrow on, so the worker filters those itself.
        derive_depictions_bus = events.EventBus.from_event_bus_name(
            self, "DeriveDepictionsBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "DeriveDepictionsLinkEventsRule",
            event_bus=derive_depictions_bus,
            description="Production-scene links → derived depictions",
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=["RelationshipCreated", "RelationshipDeleted"],
                detail={
                    "relationship_type": [
                        "uses-location",
                        "uses-object",
                        "represents",
                        "set-in",
                        "scheduled-on",
                    ]
                },
            ),
            targets=[
                AppBusTarget.queue(
                    derive_depictions_queue, **self._app_bus_target_options("derive-depictions")
                )
            ],
        )
        app_bus_rule(
            self,
            "DeriveDepictionsEntityEventsRule",
            event_bus=derive_depictions_bus,
            description="Scene header, interior/exterior and shoot-date edits → derived depictions",
            event_pattern=events.EventPattern(
                source=["media-lake.entities"],
                detail_type=["EntityUpdated", "EntityMetadataUpdated", "EntityDeleted"],
            ),
            targets=[
                AppBusTarget.queue(
                    derive_depictions_queue, **self._app_bus_target_options("derive-depictions")
                )
            ],
        )

        # ── Revalidate Views Worker — the drift plane ───────────
        # Schema lifecycle + workflow lifecycle → SQS → Lambda → the FLAGS carrier row.
        #
        # A SEPARATE queue from ProjectSchemaTypes, which consumes the same schema
        # events. That worker's job is a fast id-keyed projection write; this one fans
        # out to N published views and makes 1+N schema resolutions each. Sharing a
        # queue would put a multi-second job behind the type catalog on every publish,
        # and a single view this plane cannot read would DLQ the CATALOG — taking down
        # link-time endpoint enforcement and GET /entities/types in order to report a
        # drift finding.
        revalidate_views_mq = ManagedQueue(
            self,
            "RevalidateViews",
            ManagedQueueProps(
                name="entities-revalidate-views",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                # Must exceed the consumer's own timeout (the BACKGROUND profile's 5
                # minutes) or a slow batch is delivered twice — which here would mean
                # two workers writing the same conclusion to the same FLAGS row. 360s
                # is what every other entities worker uses, for the same reason.
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        revalidate_views_queue = revalidate_views_mq.queue
        revalidate_views_fn = factory.worker_function(
            "RevalidateViewsFn",
            execution_role=factory.role_class("entity-view-revalidation"),
            entry="backend/src/entities/workers/revalidate_views",
            handler="handler.handler",
            domain_layer=entities_domain_layer,
            description=(
                "Revalidate Views Worker — re-checks published entity views on "
                "schema drift, maintains the workflow-existence projection, and writes "
                "the FLAGS carrier row"
            ),
            environment_variables={
                "ENTITY_VIEWS_TABLE_NAME": entity_views_table_name,
                **self._entity_table_env,
                # The same cold-path resolve the views API needs, and for the same
                # reason: without it the schema-pointer chain dead-ends on every cold container
                # and every field-level rule silently skips — so a drifted view would
                # come back CLEAN, which is the one answer this worker must never give
                # by accident. `field_set_resolved: false` rides the row when it does
                # fail, so unchecked is never mistaken for checked.
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # ── The metric identity the alarms below subscribe to ──────────────
                # Both MUST be set explicitly. Left to the defaults, BaseLambda
                # publishes into the platform-wide `MediaLake` namespace with
                # `service` defaulted to the lowercased construct id
                # (`revalidateviewsfn`) — so every alarm here would watch a
                # namespace/dimension pair nothing writes to and could never fire.
                # Both drift-plane functions publish the SAME service on purpose:
                # they emit the same metric names from the same shared core, and
                # splitting the dimension would split one signal into two half-signals.
                "POWERTOOLS_METRICS_NAMESPACE": EntityViewDrift.METRIC_NAMESPACE,
                "POWERTOOLS_SERVICE_NAME": EntityViewDrift.METRIC_SERVICE,
            },
            exclude=common_exclude,
        )
        # The resolve grant the endpoint env var above is USELESS without.
        #
        # This is the gap the views API's own statement (further up this file) already
        # warns about in as many words, reintroduced here by copying the environment
        # variable and not the permission: the route is IAM-authorized, so an ungranted
        # signed request is rejected at the gateway, the adapter swallows the non-2xx, and
        # every field-level rule skips forever while the function LOOKS configured.
        #
        # Found by DEPLOYING, not by reading: `field_set_resolved: false` on both platform
        # seeds, "Schema resolve returned non-2xx" in this function's log, and nothing at
        # all in the Schema API's — the request never got past the gateway. The drift plane
        # was writing honest `unchecked` rows and would have gone on doing it forever.
        self._grant_schema_resolve(revalidate_views_fn.function)

        # Read the published bodies, WRITE the FLAGS rows.
        self._entity_views_table.table.grant_read_write_data(revalidate_views_fn.function)
        # Read ENTITYTYPE#/RELTYPE#/ASSETPRED# (the validator's facts) and the workflow
        # tombstones (WORKFLOWGONE#, the positive evidence a bound workflow was deleted).
        # Read only: the worker's writes are the FLAGS rows in the views table above.
        self._grant_entity_tables(revalidate_views_fn.function, write=False)
        revalidate_views_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                revalidate_views_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "RevalidateViewsSchemaEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "DriftSchemaEventsBus", props.event_bus_name
            ),
            description=(
                "Block lifecycle → entity-view drift plane: a publish can retire a bound "
                "field, and deprecate/archive can retire the bound type itself."
            ),
            event_pattern=events.EventPattern(
                source=[SchemaSvc.EVENT_SOURCE],
                detail_type=[
                    SchemaSvc.EventTypes.BLOCK_VERSION_PUBLISHED,
                    SchemaSvc.EventTypes.BLOCK_DEPRECATED,
                    SchemaSvc.EventTypes.BLOCK_ARCHIVED,
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    revalidate_views_queue, **self._app_bus_target_options("revalidate")
                )
            ],
        )
        app_bus_rule(
            self,
            "RevalidateViewsWorkflowEventsRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "DriftPipelineEventsBus", props.event_bus_name
            ),
            description=(
                "Workflow lifecycle → the local workflow-existence projection. "
                "`workflowId` is a pipelines-domain id per the view-definition contract. "
                "PipelineDeploymentFailed is deliberately absent: a failed deploy does not "
                "unmake a workflow, and subscribing would flap a flag on someone else's "
                "build failures."
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=[
                    "PipelineCreated",
                    "PipelineCreatedFromTemplate",
                    "PipelineUpdated",
                    "PipelineDeployed",
                    "PipelineDeleted",
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    revalidate_views_queue, **self._app_bus_target_options("revalidate")
                )
            ],
        )

        # ── The scheduled reconciliation backstop ────────────────────
        # Same asset, different entry point (`sweep.handler`) — the hydration sweep's
        # precedent. The event path is correct and LOSSY: events get dropped, a Lambda
        # gets throttled past its retries, a queue gets purged, and a view whose event
        # went missing keeps a FLAGS row saying "clean" that nobody will ever correct.
        revalidate_sweep_fn = factory.worker_function(
            "RevalidateViewsSweepFn",
            execution_role=factory.role_class("entity-view-revalidation"),
            entry="backend/src/entities/workers/revalidate_views",
            handler="sweep.handler",
            domain_layer=entities_domain_layer,
            description=(
                "Entity-view reconciliation sweep (backstop) — discovers every "
                "partition holding a published view, re-checks them all, and reports "
                "platform-seed hydration gaps"
            ),
            environment_variables={
                "ENTITY_VIEWS_TABLE_NAME": entity_views_table_name,
                **self._entity_table_env,
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # Same namespace and the same `service` as the event-driven worker —
                # see that function for why both are set explicitly. Sharing the
                # dimension is what lets one alarm watch the whole drift plane.
                "POWERTOOLS_METRICS_NAMESPACE": EntityViewDrift.METRIC_NAMESPACE,
                "POWERTOOLS_SERVICE_NAME": EntityViewDrift.METRIC_SERVICE,
            },
            # The BACKGROUND profile's five minutes, not a bespoke timeout. The work is
            # I/O bound and bounded by how many published views exist: one key-projected
            # scan to discover partitions, then one query per partition and one memoized
            # schema resolve per entity type. A deployment large enough to exceed this
            # should shard the schedule rather than buy a 4 GB Lambda for a job that
            # needs none of it.
            exclude=common_exclude,
        )
        self._entity_views_table.table.grant_read_write_data(revalidate_sweep_fn.function)
        # Read only, like the worker: the sweep writes FLAGS rows in the views table.
        self._grant_entity_tables(revalidate_sweep_fn.function, write=False)
        # Same grant, same reason — and the sweep needs it MORE than the worker does, since
        # it is the path that re-checks every published view on a cadence.
        self._grant_schema_resolve(revalidate_sweep_fn.function)
        events.Rule(
            self,
            "RevalidateViewsSweepSchedule",
            rule_name=f"{resource_prefix}-{environment}-entity-views-drift-sweep",
            description=(
                "Reconciliation sweep: re-validates every published entity view so a "
                "missed drift event cannot leave a stale clean flag forever."
            ),
            schedule=events.Schedule.rate(Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS)),
            targets=[
                events_targets.LambdaFunction(
                    revalidate_sweep_fn.function,
                    # No retries: the next sweep reconciles, but a failed delivery is
                    # still dead-lettered so it is seen.
                    **{**self._rule_target_options("views-drift-sweep"), "retry_attempts": 0},
                    # ONLY the declared seed list. The partitions to sweep are
                    # deliberately NOT here: the sweep discovers them from its own table
                    # (every partition holding an ACTIVE row). A declared partition list
                    # was the first design and it made the backstop useless — the rule
                    # could only ever name SYSTEM, so a mechanism whose entire job is
                    # finding views nobody is watching covered zero tenant views.
                    #
                    # The seed list stays declarative because it is genuinely a
                    # deployment fact, not a discoverable one: it is generated at synth
                    # from the SAME constant the hydration seeder pins, so the deployment
                    # and the sweep cannot disagree about which platform views are
                    # supposed to exist, with no 4 KB environment-variable budget between
                    # them. The hydration sweep does exactly this with its entry list.
                    event=events.RuleTargetInput.from_object(
                        {"expectedSeeds": list(EntityViewDrift.EXPECTED_PLATFORM_SEEDS)}
                    ),
                )
            ],
        )

        # Detection: a platform seed drifted, and no tenant admin can see it.
        # ``needs_attention`` never fires for a platform view (nobody in the tenant can
        # act on one), so without this metric a drifted shipped seed is invisible to
        # everyone. TREAT_MISSING_DATA=NOT_BREACHING because zero drift is the normal
        # state and the sweep's own liveness is alarmed separately below.
        platform_drift_alarm = cloudwatch.Alarm(
            self,
            "EntityViewPlatformDriftAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entity-view-platform-drift",
            alarm_description=(
                "A platform-scope entity view failed revalidation. Tenant admins cannot "
                "edit a platform seed, so this is the only surface the finding reaches. "
                "Look at the RevalidateViews logs for the flag kinds and findings."
            ),
            metric=cloudwatch.Metric(
                namespace=EntityViewDrift.METRIC_NAMESPACE,
                metric_name=EntityViewDrift.PLATFORM_DRIFT_METRIC,
                dimensions_map={"service": EntityViewDrift.METRIC_SERVICE},
                period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
                statistic="Sum",
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        platform_drift_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )

        # Run the sweep ONCE at deploy, and this is load-bearing rather than a nicety.
        #
        # The liveness alarm below treats missing data as BREACHING, and an EventBridge
        # rate schedule first fires one full INTERVAL after creation — so without a
        # deploy-time run, every deployment sits in ALARM for six hours. Raising
        # `evaluation_periods` does not help: CloudWatch evaluates the trailing window at
        # creation and treats each missing period as breaching, so the alarm opens
        # immediately whatever the count. Producing the first datapoint is the only fix
        # that keeps the alarm honest, and it is the same shape the hydration stack uses
        # (its custom resource runs the seeder at deploy, which is why ITS breaching alarm
        # is quiet from the start).
        #
        # The second reason is the product one: the drift plane's whole output is the FLAGS
        # rows, and without this the first ones appear up to six hours after the feature
        # ships. The management surface would open onto "never checked" for everything.
        #
        # Re-run on every deploy via a version-stamped physical id: a revalidation is
        # idempotent (same inputs, same conclusions, `put` semantics), and a deploy is
        # exactly when the check may have CHANGED.
        sweep_at_deploy = cr.AwsCustomResource(
            self,
            "EntityViewDriftSweepOnDeploy",
            on_create=cr.AwsSdkCall(
                service="Lambda",
                action="invoke",
                parameters={
                    "FunctionName": revalidate_sweep_fn.function.function_name,
                    # Async: the sweep walks every partition and the custom resource must
                    # not hold the deployment open behind it. The alarm only needs the run
                    # to HAPPEN, not to have finished before CloudFormation returns.
                    "InvocationType": "Event",
                    "Payload": json.dumps(
                        {"expectedSeeds": list(EntityViewDrift.EXPECTED_PLATFORM_SEEDS)}
                    ),
                },
                physical_resource_id=cr.PhysicalResourceId.of("entity-view-drift-sweep-on-deploy"),
            ),
            on_update=cr.AwsSdkCall(
                service="Lambda",
                action="invoke",
                parameters={
                    "FunctionName": revalidate_sweep_fn.function.function_name,
                    "InvocationType": "Event",
                    "Payload": json.dumps(
                        {"expectedSeeds": list(EntityViewDrift.EXPECTED_PLATFORM_SEEDS)}
                    ),
                },
                physical_resource_id=cr.PhysicalResourceId.of("entity-view-drift-sweep-on-deploy"),
            ),
            policy=cr.AwsCustomResourcePolicy.from_statements(
                [
                    iam.PolicyStatement(
                        actions=["lambda:InvokeFunction"],
                        resources=[revalidate_sweep_fn.function.function_arn],
                    )
                ]
            ),
        )
        # The sweep reads published views and writes FLAGS rows, so it must not run before
        # the table and its own permissions exist.
        sweep_at_deploy.node.add_dependency(revalidate_sweep_fn.function)

        # LIVENESS, and only liveness. A drift plane that has silently stopped looks
        # exactly like a healthy one from the tenant surface — the flags simply stop
        # changing — so missing data has to be treated as BREACHING, the same posture the
        # hydration failure alarm takes for the same reason.
        #
        # SampleCount, not Sum, and the distinction is the point: the sweep publishes a
        # count on every run INCLUDING a run that legitimately checked nothing, so
        # SampleCount answers "did it run" while Sum would conflate "did not run" with
        # "ran and found no views" — a false page on every empty deployment.
        #
        # Whether the sweep runs but covers nothing is a different question and is NOT
        # asked here; the failures alarm below asks it. Two alarms because they have two
        # different remediations: restart the schedule, versus fix what it could not read.
        sweep_stalled_alarm = cloudwatch.Alarm(
            self,
            "EntityViewDriftSweepStalledAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entity-view-drift-sweep-stalled",
            alarm_description=(
                "The entity-view reconciliation sweep stopped reporting. It publishes a "
                "checked-count on every run including an empty one, so no datapoints "
                "means the backstop is not running and stale flags will not be corrected."
            ),
            metric=cloudwatch.Metric(
                namespace=EntityViewDrift.METRIC_NAMESPACE,
                metric_name=EntityViewDrift.SWEEP_CHECKED_METRIC,
                dimensions_map={"service": EntityViewDrift.METRIC_SERVICE},
                period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
                statistic="SampleCount",
            ),
            threshold=1,
            # TWO periods, so one skipped or slow run is not a page. This does NOT make a
            # fresh deploy quiet on its own — CloudWatch evaluates the trailing window at
            # creation and treats every missing period as breaching, so the alarm would
            # open immediately at any evaluation count. What keeps it quiet is the
            # deploy-time invocation above, which produces the first datapoint.
            evaluation_periods=2,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
        )
        sweep_stalled_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )

        # The sweep ran but could not do part of its job: a partition it could not list,
        # a discovery scan that failed, or a seed check that could not read the SYSTEM
        # partition. Every one of those fails OPEN — the sweep reports no gaps and moves
        # on rather than manufacturing false findings — which is the right posture for a
        # plane whose output accuses people, and which would otherwise make "nothing is
        # wrong" and "I could not look" the same datapoint. This alarm is what separates
        # them. NOT_BREACHING on missing data: the liveness alarm above already owns
        # "the sweep is not running", and two alarms for one condition is one page too
        # many.
        sweep_failure_alarm = cloudwatch.Alarm(
            self,
            "EntityViewDriftSweepFailureAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entity-view-drift-sweep-failures",
            alarm_description=(
                "The entity-view reconciliation sweep could not complete part of its "
                "work — partition discovery, a partition listing, or the platform-seed "
                "presence check. It fails open, so its 'no gaps' result this run means "
                "'could not look'. Check the RevalidateViewsSweep logs."
            ),
            metric=cloudwatch.Metric(
                namespace=EntityViewDrift.METRIC_NAMESPACE,
                metric_name=EntityViewDrift.SWEEP_FAILURES_METRIC,
                dimensions_map={"service": EntityViewDrift.METRIC_SERVICE},
                period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
                statistic="Sum",
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        sweep_failure_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(observability.alarm_topic)
        )

        # A platform seed a deployment declares and the SYSTEM partition does not carry.
        # The gap is invisible to every tenant (nobody can see a platform view is
        # missing — the page just falls back to the generic screen) and unfixable by
        # them, so this metric is its only route to anyone. Remediation is the hydration
        # sweep, which re-imports idempotently; this plane only detects.
        seed_gap_alarm = cloudwatch.Alarm(
            self,
            "EntityViewSeedGapAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entity-view-seed-gaps",
            alarm_description=(
                "A platform entity view this deployment ships is missing from the SYSTEM "
                "partition, so those entity pages silently fall back to the generic "
                "screen. Remediate with the Templates hydration sweep (idempotent per "
                "tenant/entry/version)."
            ),
            metric=cloudwatch.Metric(
                namespace=EntityViewDrift.METRIC_NAMESPACE,
                metric_name=EntityViewDrift.SEED_GAP_METRIC,
                dimensions_map={"service": EntityViewDrift.METRIC_SERVICE},
                period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
                statistic="Sum",
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            # Zero gaps is the normal state and is published every run; liveness is the
            # stalled alarm's job.
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        seed_gap_alarm.add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        # The plane is RUNNING and CONCLUDING NOTHING — the failure mode that survived the
        # first deployment of this story. A missing `execute-api:Invoke` grant made every
        # schema resolve fail, so every view was written `unchecked`: honest rows, a healthy
        # liveness metric, zero drift reported, and a drift plane that could not have found
        # a defect if there had been one.
        #
        # Alarmed as a RATE rather than a count, because `unchecked` is legitimate for an
        # ungoverned type and a deployment may hold a few forever. What is never legitimate
        # is EVERY view being unchecked, which is what a broken resolver produces.
        unchecked_alarm = cloudwatch.Alarm(
            self,
            "EntityViewDriftUncheckedAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entity-view-drift-unchecked",
            alarm_description=(
                "Every TENANT-scope entity view failed to resolve a field set, so no "
                "binding is being judged. Usually the Schema resolve route: check for "
                "'Schema resolve returned non-2xx' in the RevalidateViews logs and confirm "
                "the function's execute-api:Invoke grant on "
                "GET /v1/schemas/blocks/*/versions/*/artifact. Platform-scope seeds are excluded "
                "— their field set is unresolvable by construction."
            ),
            metric=cloudwatch.MathExpression(
                expression="IF(checked > 0, 100 * unchecked / checked, 0)",
                using_metrics={
                    "unchecked": cloudwatch.Metric(
                        namespace=EntityViewDrift.METRIC_NAMESPACE,
                        metric_name=EntityViewDrift.VIEWS_UNCHECKED_METRIC,
                        dimensions_map={"service": EntityViewDrift.METRIC_SERVICE},
                        period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
                        statistic="Sum",
                    ),
                    "checked": cloudwatch.Metric(
                        namespace=EntityViewDrift.METRIC_NAMESPACE,
                        metric_name=EntityViewDrift.TENANT_VIEWS_CHECKED_METRIC,
                        dimensions_map={"service": EntityViewDrift.METRIC_SERVICE},
                        period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
                        statistic="Sum",
                    ),
                },
                period=Duration.hours(EntityViewDrift.SWEEP_SCHEDULE_HOURS),
            ),
            # 100%: every single view unchecked. A threshold below that would fire on a
            # deployment whose types are genuinely ungoverned, which is a supported state.
            threshold=100,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        unchecked_alarm.add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        # ── Lineage Projector Worker ──────
        # EventBridge → SQS → Lambda → Neptune run-graph. Projects
        # the contract-library lineage event families (NodeRun events,
        # scope-owner metadata events, RepresentationRegistered) into the
        # run-graph with deterministic vertex ids — re-delivery is a no-op,
        # arrival order is irrelevant, and no synchronous read-backs happen.
        neptune_write_role = import_same_account_role(
            self,
            "NeptuneWriteRole",
            neptune_write_role_arn,
            mutable=True,
        )
        lineage_projector_mq = ManagedQueue(
            self,
            "LineageProjector",
            ManagedQueueProps(
                name="entities-lineage-projector",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(360),
                removal_policy=props.removal_policy,
            ),
        )
        lineage_projector_queue = lineage_projector_mq.queue
        lineage_projector_fn = factory.worker_function(
            "LineageProjectorFn",
            entry="backend/src/entities/workers/lineage_projector",
            handler="handler.handler",
            execution_role=neptune_write_role,
            domain_layer=entities_domain_layer,
            layers_extra=[neptune_client_layer],
            vpc=True,
            description=(
                "Lineage Projector — projects contract-library lineage events "
                "into the Neptune run-graph (idempotent, order-tolerant)"
            ),
            environment_variables={
                NeptuneGraph.ENV_ENDPOINT: neptune_writer_endpoint,
                NeptuneGraph.ENV_PORT: neptune_port,
            },
            exclude=common_exclude,
        )
        lineage_projector_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                lineage_projector_queue,
                batch_size=10,
                # Bounded: an asset burst enqueues thousands of lineage events at once and
                # an unbounded consumer scaled to 707 concurrent executions — most of the
                # account's 1000 — starving the Models Service control plane (500s on
                # synchronous calls) mid-ingest. The queue absorbs the wait.
                max_concurrency=50,
                report_batch_item_failures=True,
            )
        )
        # Two rules because EventBridge patterns AND across fields — each
        # family's source list must pair with its own detail-type list.
        lineage_bus = events.EventBus.from_event_bus_name(
            self, "LineageEventsBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "LineageNodeRunRule",
            event_bus=lineage_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=["NodeRunStarted", "NodeRunCompleted"],
            ),
            targets=[
                AppBusTarget.queue(
                    lineage_projector_queue, **self._app_bus_target_options("lineage")
                )
            ],
        )
        # Run lifecycle from the same source but its own rule, so the NodeRun rule's
        # detail-type list stays the contract-library set. These carry the run's subject
        # assets (PipelineRun -PROCESSED-> Asset) and its terminal status.
        app_bus_rule(
            self,
            "LineageExecutionRule",
            event_bus=lineage_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=["ExecutionStarted", "ExecutionCompleted", "ExecutionFailed"],
            ),
            targets=[
                AppBusTarget.queue(
                    lineage_projector_queue, **self._app_bus_target_options("lineage")
                )
            ],
        )
        # ModelInvoked: the Models service's own record of a call, so the
        # ModelInvocation vertex carries the prompt/model snapshot even when no
        # writer ever cites the call.
        app_bus_rule(
            self,
            "LineageModelInvokedRule",
            event_bus=lineage_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["ModelInvoked"],
            ),
            targets=[
                AppBusTarget.queue(
                    lineage_projector_queue, **self._app_bus_target_options("lineage")
                )
            ],
        )
        app_bus_rule(
            self,
            "LineageScopeOwnerRule",
            event_bus=lineage_bus,
            event_pattern=events.EventPattern(
                source=[
                    "media-lake.assets",
                    "media-lake.entities",
                    "media-lake.collections",
                ],
                detail_type=[
                    "AssetMetadataUpdated",
                    "EntityMetadataUpdated",
                    "MetadataAliasUpdated",
                    "RepresentationRegistered",
                    "EmbeddingSetReady",
                    "EntityCreated",
                ],
            ),
            targets=[
                AppBusTarget.queue(
                    lineage_projector_queue, **self._app_bus_target_options("lineage")
                )
            ],
        )
        # Watched set: projector DLQ depth + projector lag (oldest message age
        # on the source queue). ManagedQueue owns the DLQ depth alarm — the local
        # one that used to live here was threshold > 1, so a single dead lineage
        # event never fired it, and it had no action so nothing would have been
        # notified anyway. The lag alarm is projector-specific and stays, now
        # publishing to the platform topic like every other alarm.
        lag_alarm = cloudwatch.Alarm(
            self,
            "LineageProjectorLagAlarm",
            metric=lineage_projector_queue.metric_approximate_age_of_oldest_message(),
            threshold=300,
            evaluation_periods=3,
            alarm_description=(
                "Lineage projector lag — oldest queued lineage event is over "
                "5 minutes old for 3 consecutive periods (projection stalled)"
            ),
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        lag_alarm.add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        # ── Identity feature flags → SSM ─────────────────────────────
        self._publish_identity_feature_flags(
            resource_prefix=resource_prefix,
            environment=environment,
            faces=faces,
            shots=shots,
            onnx=onnx,
        )

        # ── API Gateway deployment ───────────────────────────────────
        self._create_api_deployment()

    # -----------------------------------------------------------------
    # Face-index provisioning
    # -----------------------------------------------------------------

    def _wire_count_drift(
        self,
        *,
        factory,
        entities_domain_layer,
        opensearch_layer,
        entities_os_role: iam.IRole,
        opensearch_domain_arn: str,
        opensearch_endpoint: str,
        common_exclude: list[str],
        observability,
        resource_prefix: str,
        environment: str,
        alarms,
    ) -> None:
        """Daily sampled count-drift check.

        Compares a bounded sample of each tenant's entities' link counts in the
        relationship and asset-link indexes with a strongly consistent count of
        the ``REL#`` rows. Runs as the entities OpenSearch role, which already
        reads both tables and the entity indexes; the only grant added is the
        ``_msearch`` over the two link indexes.
        """
        drift_fn = factory.worker_function(
            "EntityCountDriftFn",
            entry="backend/src/entities/workers/count_drift",
            handler="handler.handler",
            execution_role=entities_os_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            profile=LambdaProfiles.HEAVY,
            description="Daily sampled check that indexed link counts match the REL# rows",
            environment_variables={
                **self._entity_table_env,
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                "COUNT_DRIFT_SAMPLE_PER_TENANT": str(alarms.count_drift_sample_per_tenant),
                "POWERTOOLS_METRICS_NAMESPACE": _DRIFT_METRIC_NAMESPACE,
                "POWERTOOLS_SERVICE_NAME": _DRIFT_METRIC_SERVICE,
            },
            exclude=common_exclude,
        )
        self._grant_entity_tables(entities_os_role, write=False)
        entities_os_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["es:ESHttpPost", "es:ESHttpGet"],
                resources=[
                    f"{opensearch_domain_arn}/entities-*/_msearch",
                    f"{opensearch_domain_arn}/entities-*",
                ],
            )
        )
        events.Rule(
            self,
            "EntityCountDriftSchedule",
            schedule=events.Schedule.rate(Duration.days(1)),
            targets=[
                events_targets.LambdaFunction(
                    drift_fn.function, **self._rule_target_options("count-drift")
                )
            ],
            description="Daily sampled check of indexed entity link counts against REL# rows",
        )
        cloudwatch.Alarm(
            self,
            "EntityCountDriftAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-count-drift",
            alarm_description=(
                "Indexed relationship or asset-link counts disagree with the REL# rows "
                f"for at least one sampled entity. Runbook: {_RUNBOOK_DRIFT}"
            ),
            metric=cloudwatch.Metric(
                namespace=_DRIFT_METRIC_NAMESPACE,
                metric_name="CountDrift",
                dimensions_map={"service": _DRIFT_METRIC_SERVICE},
                statistic="Maximum",
                # One hour, and the state is KEPT between runs (missing data is ignored):
                # the alarm reports the latest check. A 24 h window held ALARM for up to a
                # day after a re-run had reported 0, so a fixed drift still paged.
                period=Duration.hours(1),
            ),
            threshold=0,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.IGNORE,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))
        # A check that cannot run reports no drift. Alarm on the function failing.
        cloudwatch.Alarm(
            self,
            "EntityCountDriftErrorsAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-count-drift-errors",
            alarm_description=(
                f"The daily entity count-drift check failed to run. Runbook: {_RUNBOOK_DRIFT}"
            ),
            metric=drift_fn.function.metric_errors(statistic="Sum", period=Duration.hours(24)),
            threshold=0,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

    def _wire_entity_write_alarms(
        self,
        *,
        observability,
        resource_prefix: str,
        environment: str,
        alarms,
    ) -> None:
        """Alarms over the API's batch and write metrics."""
        names = {
            n: cloudwatch.Metric(
                namespace=_API_METRIC_NAMESPACE,
                metric_name=n,
                dimensions_map={"service": _API_METRIC_SERVICE},
                statistic="Sum",
                period=Duration.minutes(15),
            )
            for n in (
                "BatchOperationsApplied",
                "BatchOperationsReplayed",
                "BatchOperationsRejected",
                "BatchOperationsNotAttempted",
            )
        }
        # A share rather than a count, so a busy tenant does not hide a broken one and a
        # quiet period cannot trip it: fewer than 20 operations reports 0.
        rejected_share = cloudwatch.MathExpression(
            expression=(
                "IF((applied + replayed + rejected + skipped) >= 20, "
                "100 * rejected / (applied + replayed + rejected + skipped), 0)"
            ),
            using_metrics={
                "applied": names["BatchOperationsApplied"],
                "replayed": names["BatchOperationsReplayed"],
                "rejected": names["BatchOperationsRejected"],
                "skipped": names["BatchOperationsNotAttempted"],
            },
            period=Duration.minutes(15),
        )
        cloudwatch.Alarm(
            self,
            "EntityBatchRejectedRateAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-batch-rejected-rate",
            alarm_description=(
                f"More than {alarms.batch_rejected_percent}% of entity batch operations were "
                "rejected in a period. Look at BatchRejectionsByCode for the code."
            ),
            metric=rejected_share,
            threshold=alarms.batch_rejected_percent,
            evaluation_periods=2,
            datapoints_to_alarm=2,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))
        # The voice registry reached its active-cluster ceiling: new
        # voices stay hour-scoped until clusters expire or the ceiling is raised.
        cloudwatch.Alarm(
            self,
            "VoiceRegistryFullAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-voice-registry-full",
            alarm_description=(
                "A tenant's voice registry is at its active-cluster ceiling; new voices get "
                "no global speaker id."
            ),
            metric=cloudwatch.Metric(
                namespace=_API_METRIC_NAMESPACE,
                metric_name="VoiceRegistryFull",
                dimensions_map={"service": _API_METRIC_SERVICE},
                statistic="Sum",
                period=Duration.hours(1),
            ),
            threshold=0,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))
        # Entity size refusals through the batch route. The metric carries no service
        # dimension, only the code. Writes outside the batch route are not counted.
        cloudwatch.Alarm(
            self,
            "EntitySizeRefusalsAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-size-refusals",
            alarm_description=(
                "Entity batch operations were refused as ENTITY_TOO_LARGE: an entity is at "
                "a size limit."
            ),
            metric=cloudwatch.Metric(
                namespace=_API_METRIC_NAMESPACE,
                metric_name="BatchRejectionsByCode",
                dimensions_map={"ErrorCode": "ENTITY_TOO_LARGE"},
                statistic="Sum",
                period=Duration.minutes(15),
            ),
            threshold=0,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

    def _app_bus_target_options(self, key: str) -> dict:
        """Retry policy and, on the classic bus only, a dead-letter queue for one app-bus target.

        Where the Region runs EventsV2 the consumer is a subscriber
        (``constructs.data.app_bus``): its delivery failures go to the stack's shared
        delivery-failure queue and a target's own queue is never used, so none is made.
        Every pattern routed here is published to the V2 bus (none is classic-only).
        """
        if EventsV2.supported(self.region):
            return {
                "retry_attempts": RULE_TARGET_RETRY_ATTEMPTS,
                "max_event_age": RULE_TARGET_MAX_EVENT_AGE,
            }
        return self._rule_target_options(key)

    def _rule_target_options(self, key: str) -> dict:
        """Dead-letter queue and retry policy for one EventBridge rule target.

        Targets that share a key share a queue, so the three read-plane rules land
        in one place an operator can inspect.
        """
        queue = self._rule_target_dlq_cache.get(key)
        if queue is None:
            stem = "".join(part.title() for part in key.split("-"))
            queue = self._rule_dlqs.create(f"{stem}RuleDlq", f"entities-{key}-rule").dlq
            self._rule_target_dlq_cache[key] = queue
        return {
            "dead_letter_queue": queue,
            "retry_attempts": RULE_TARGET_RETRY_ATTEMPTS,
            "max_event_age": RULE_TARGET_MAX_EVENT_AGE,
        }

    def _grant_entity_tables(
        self, grantee: iam.IGrantable, *, write: bool, delete: bool = True
    ) -> None:
        """Grant both entity tables (and their indexes) to *grantee*.

        ``delete=False`` grants writes without ``DeleteItem`` or ``BatchWriteItem``
        (which can carry deletes): the grantee can put and update rows but never
        remove one. Only the purge worker and the API's own business deletes need
        removal.
        """
        for table in (self._entities_data_table.table, self._entities_control_table.table):
            if write and delete:
                table.grant_read_write_data(grantee)
            elif write:
                table.grant_read_data(grantee)
                table.grant(grantee, "dynamodb:PutItem", "dynamodb:UpdateItem")
            else:
                table.grant_read_data(grantee)

    def _wire_trash_purge(
        self,
        *,
        erasure_fn,
        read_role: iam.IRole,
        trash,
        observability,
        resource_prefix: str,
        environment: str,
    ) -> None:
        """Trash and purge.

        The purge saga runs in the identity erasure worker, which already holds every
        grant a purge needs (face vectors, crops, art, redaction routes). Two
        schedules drive it: the sweeper claims due Trash entries (only with automatic
        purge on), and the job resumer runs claimed and stalled jobs (always, so a
        permanent delete or Empty trash finishes even with automatic purge off).
        """
        erasure_fn.function.add_environment("POWERTOOLS_METRICS_NAMESPACE", _PURGE_METRIC_NAMESPACE)
        erasure_fn.function.add_environment("POWERTOOLS_SERVICE_NAME", _PURGE_METRIC_SERVICE)
        self._api_fn.function.add_environment(
            "ENTITY_TRASH_RETENTION_DAYS", str(trash.retention_days)
        )
        self._api_fn.function.add_environment(
            "ENTITY_PURGE_FUNCTION_NAME", f"{resource_prefix}-{environment}-identityerasurefn"
        )
        # Async start of a claimed purge or Empty trash. By name, not by the
        # function's token, so the API role does not depend on the worker.
        read_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{resource_prefix}-{environment}-identityerasurefn"
                ],
            )
        )

        def _schedule(name: str, minutes: int, action: str, description: str) -> None:
            events.Rule(
                self,
                name,
                schedule=events.Schedule.rate(Duration.minutes(minutes)),
                targets=[
                    events_targets.LambdaFunction(
                        erasure_fn.function,
                        event=events.RuleTargetInput.from_object({"action": action}),
                        **self._rule_target_options("purge-schedule"),
                    )
                ],
                description=description,
            )

        _schedule(
            "PurgeJobResumeSchedule", 5, "purge-resume", "Run claimed and stalled entity purge jobs"
        )
        if trash.auto_purge_enabled:
            _schedule(
                "TrashPurgeSweepSchedule",
                trash.sweep_interval_minutes,
                "purge-sweep",
                "Claim entity Trash entries whose purge time has passed",
            )

        def _alarm(name: str, metric: str, minutes: int, description: str) -> None:
            cloudwatch.Alarm(
                self,
                name,
                alarm_name=f"{resource_prefix}-{environment}-{name.lower()}",
                alarm_description=description,
                metric=cloudwatch.Metric(
                    namespace=_PURGE_METRIC_NAMESPACE,
                    metric_name=metric,
                    dimensions_map={"service": _PURGE_METRIC_SERVICE},
                    statistic="Maximum",
                    period=Duration.minutes(5),
                ),
                threshold=minutes * 60,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        _alarm(
            "EntityPurgeStuck",
            "PurgeJobOldestDueSeconds",
            trash.stuck_alarm_minutes,
            f"An entity purge job has been due for over {trash.stuck_alarm_minutes} minutes. "
            f"Runbook: {_RUNBOOK_PURGE}",
        )
        if trash.auto_purge_enabled:
            _alarm(
                "EntityTrashOverdue",
                "TrashOldestOverdueSeconds",
                trash.overdue_alarm_minutes,
                f"An entity Trash entry is over {trash.overdue_alarm_minutes} minutes past its purge "
                f"time. Runbook: {_RUNBOOK_PURGE}",
            )
        # The worker that runs purges and index erasure raising at all. Failed purge
        # jobs are retried by the resumer, so one error is noise; errors in two of
        # three periods mean a job is not getting through.
        cloudwatch.Alarm(
            self,
            "EntityPurgeWorkerErrors",
            alarm_name=f"{resource_prefix}-{environment}-entity-purge-worker-errors",
            alarm_description=(
                "The entity purge/erasure worker is failing. Runbook: " + _RUNBOOK_PURGE
            ),
            metric=erasure_fn.function.metric_errors(statistic="Sum", period=Duration.minutes(5)),
            threshold=0,
            evaluation_periods=3,
            datapoints_to_alarm=2,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))
        # The stuck alarm treats missing data as healthy, so it cannot see the resumer
        # itself stopping. The resumer publishes every five minutes; no datapoint at
        # all for three periods means it is not running.
        cloudwatch.Alarm(
            self,
            "EntityPurgeResumerSilent",
            alarm_name=f"{resource_prefix}-{environment}-entity-purge-resumer-silent",
            alarm_description=(
                "The entity purge job resumer has published nothing for 15 minutes. "
                f"Runbook: {_RUNBOOK_PURGE}"
            ),
            metric=cloudwatch.Metric(
                namespace=_PURGE_METRIC_NAMESPACE,
                metric_name="PurgeJobOldestDueSeconds",
                dimensions_map={"service": _PURGE_METRIC_SERVICE},
                statistic="SampleCount",
                period=Duration.minutes(5),
            ),
            threshold=1,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

    def _wire_projection_verifier(
        self,
        *,
        factory: LambdaFactory,
        entities_domain_layer: lambda_.ILayerVersion,
        opensearch_layer: lambda_.ILayerVersion,
        neptune_client_layer: lambda_.ILayerVersion,
        read_role: iam.IRole,
        erasure_fn,
        opensearch_endpoint: str,
        neptune_endpoint: str,
        neptune_port: str,
        common_exclude: list[str],
    ) -> None:
        """Projection verifier: the purge saga's read-only "is anything still projected?".

        The saga runs outside the VPC and cannot reach OpenSearch or Neptune, so before it
        deletes ``CORE`` it invokes this function and re-publishes the removal events while
        any sink still holds the entity. Its code only counts and makes no write call on any
        sink (``workers/projection_verifier``).

        It runs on the entities API role (``read_role``), so IAM alone does NOT keep it
        read-only: that role also holds the API's table writes and PutEvents. A dedicated
        read-only role would need its own OpenSearch FGAC mapping, created in the data plane
        stack that this stack deploys after, and the entities FGAC category maps only this
        role. That role already carries the read grants this needs (``entities-*``, the
        tenant ``entities_*`` content indexes and ``entity-activity-*``, which also cover the
        read aliases). A dedicated role is the follow-up if the verifier ever needs to be
        isolated.
        """
        verifier_fn = factory.worker_function(
            "ProjectionVerifierFn",
            entry="backend/src/entities/workers/projection_verifier",
            handler="handler.handler",
            execution_role=read_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer, neptune_client_layer],
            vpc=True,
            description=(
                "Projection verifier — reports which of search, vector, activity and graph "
                "still hold a purging entity (makes no writes)"
            ),
            environment_variables={
                "OPENSEARCH_ENDPOINT": opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                "ENTITY_VECTORS_INDEX": OsConst.INDEX_ENTITY_VECTORS,
                "ACTIVITY_INDEX_NAME": OsConst.INDEX_ENTITY_ACTIVITY,
                "ACTIVITY_INDEX_READ_ALIAS": OsConst.ENTITY_ACTIVITY_READ_ALIAS,
                "ACTIVITY_INDEX_WRITE_ALIAS": OsConst.ENTITY_ACTIVITY_WRITE_ALIAS,
                NeptuneGraph.ENV_ENDPOINT: neptune_endpoint,
                NeptuneGraph.ENV_PORT: neptune_port,
            },
            exclude=common_exclude,
        )
        # Invoke on exactly this function; the grant lands on the erasure worker's role.
        erasure_fn.function.add_environment(
            "ENTITY_PROJECTION_VERIFY_FUNCTION_NAME", verifier_fn.function.function_name
        )
        verifier_fn.function.grant_invoke(erasure_fn.function)

    def _wire_activity_relay(
        self,
        *,
        factory: LambdaFactory,
        entities_domain_layer: lambda_.ILayerVersion,
        opensearch_layer: lambda_.ILayerVersion,
        entities_os_role: iam.IRole,
        read_role: iam.IRole,
        opensearch_domain_arn: str,
        opensearch_endpoint: str,
        common_exclude: list[str],
        event_bus_name: str,
        observability,
        resource_prefix: str,
        environment: str,
        removal_policy: RemovalPolicy,
        alarms,
    ) -> None:
        """Activity relay, Activity read and the cursor key.

        Every committed entity change writes an Activity row (the transactional
        outbox). The relay delivers each row to EventBridge (primary rows' domain
        events) and to the Activity index. The stream handler is the fast path; the
        sweeper delivers anything still pending, so delivery does not depend on the
        24-hour stream.
        """
        relay_env = {
            **self._entity_table_env,
            "OPENSEARCH_ENDPOINT": opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
            "ACTIVITY_INDEX_NAME": OsConst.INDEX_ENTITY_ACTIVITY,
            # Indexing and purge go through the write alias, so a new index revision is
            # swapped in by repointing it.
            "ACTIVITY_INDEX_READ_ALIAS": OsConst.ENTITY_ACTIVITY_READ_ALIAS,
            "ACTIVITY_INDEX_WRITE_ALIAS": OsConst.ENTITY_ACTIVITY_WRITE_ALIAS,
            # Explicit so the pending-age alarms below dimension on what the code emits.
            "POWERTOOLS_METRICS_NAMESPACE": _ACTIVITY_METRIC_NAMESPACE,
            "POWERTOOLS_SERVICE_NAME": _ACTIVITY_METRIC_SERVICE,
        }
        relay_fn = factory.worker_function(
            "ActivityRelayFn",
            entry="backend/src/entities/workers/activity_relay",
            handler="handler.handler",
            execution_role=entities_os_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description="Activity relay — publishes committed entity events and indexes Activity",
            environment_variables=relay_env,
            exclude=common_exclude,
        )
        sweeper_fn = factory.worker_function(
            "ActivityRelaySweeperFn",
            entry="backend/src/entities/workers/activity_relay",
            handler="sweeper.handler",
            execution_role=entities_os_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description="Activity relay sweeper — delivers Activity still pending after the grace period",
            environment_variables=relay_env,
            exclude=common_exclude,
        )
        # The relay reads Activity rows and clears their pending-delivery keys; it
        # never writes entity state, so it holds read, Put and Update on the data table
        # and no DeleteItem: the code only issues REMOVE on RELAY_* attributes.
        self._entities_data_table.table.grant_read_data(entities_os_role)
        self._entities_data_table.table.grant(
            entities_os_role, "dynamodb:PutItem", "dynamodb:UpdateItem"
        )
        entities_os_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:{self.partition}:events:{self.region}:{self.account}:event-bus/{event_bus_name}"
                ],
            )
        )
        entities_os_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["es:ESHttpPost", "es:ESHttpPut", "es:ESHttpGet"],
                resources=[
                    f"{opensearch_domain_arn}/{OsConst.ENTITY_ACTIVITY_INDEX_PATTERN}",
                    f"{opensearch_domain_arn}/_bulk",
                    f"{opensearch_domain_arn}/{OsConst.ENTITY_ACTIVITY_INDEX_PATTERN}/_bulk",
                ],
            )
        )

        # Exhausted stream batches land here as coordinates (shard + sequence range),
        # never payloads; the sweeper delivers the rows themselves.
        relay_failures = ManagedDeadLetterQueue(
            self,
            "ActivityRelay",
            ManagedDeadLetterQueueProps(
                name="entities-activity-relay",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                removal_policy=removal_policy,
                encryption=sqs.QueueEncryption.KMS_MANAGED,
            ),
        ).dlq
        relay_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._entities_data_table.table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=100,
                max_batching_window=Duration.seconds(1),
                retry_attempts=5,
                bisect_batch_on_error=True,
                max_record_age=Duration.hours(6),
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(relay_failures),
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "eventName": lambda_.FilterRule.is_equal("INSERT"),
                            "dynamodb": {
                                "Keys": {"SK": {"S": lambda_.FilterRule.begins_with("ACT#")}}
                            },
                        }
                    )
                ],
            )
        )
        events.Rule(
            self,
            "ActivityRelaySweepSchedule",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            targets=[
                events_targets.LambdaFunction(
                    sweeper_fn.function, **self._rule_target_options("relay-sweep")
                )
            ],
            description="Deliver entity Activity still pending after the stream grace period",
        )
        # Committed-but-undelivered Activity older than the threshold means a sink is
        # down or the relay is failing; either way history or events are stale.
        for sink in ("event", "index"):
            cloudwatch.Alarm(
                self,
                f"ActivityPending{sink.title()}Alarm",
                alarm_name=f"{resource_prefix}-{environment}-entities-activity-pending-{sink}",
                alarm_description=(
                    f"Entity Activity pending the {sink} sink for over "
                    f"{alarms.relay_pending_age_minutes} minutes. Runbook: {_RUNBOOK_RELAY}"
                ),
                metric=cloudwatch.Metric(
                    namespace=_ACTIVITY_METRIC_NAMESPACE,
                    metric_name=f"ActivityPendingOldestAge_{sink}",
                    dimensions_map={"service": _ACTIVITY_METRIC_SERVICE},
                    statistic="Maximum",
                    period=Duration.minutes(5),
                ),
                threshold=alarms.relay_pending_age_minutes * 60,
                evaluation_periods=3,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        # The stream consumer falling behind is the earliest sign of trouble: pending
        # age only moves after the sweeper's grace period. IteratorAge is in
        # milliseconds and only reports while the stream has records.
        cloudwatch.Alarm(
            self,
            "ActivityRelayIteratorAgeAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-activity-relay-iterator-age",
            alarm_description=(
                f"The Activity relay is more than {alarms.relay_iterator_age_minutes} minutes "
                f"behind the entities stream. Runbook: {_RUNBOOK_RELAY}"
            ),
            metric=relay_fn.function.metric(
                "IteratorAge", statistic="Maximum", period=Duration.minutes(5)
            ),
            threshold=alarms.relay_iterator_age_minutes * 60 * 1000,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))
        # Rows the relay could not deliver. The sweeper retries them, so a single
        # failure is noise; failures in every one of three periods are not.
        cloudwatch.Alarm(
            self,
            "ActivityRelayFailedAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-activity-relay-failed",
            alarm_description=(
                "The Activity relay failed to deliver rows in three consecutive "
                f"periods. Runbook: {_RUNBOOK_RELAY}"
            ),
            metric=cloudwatch.Metric(
                namespace=_ACTIVITY_METRIC_NAMESPACE,
                metric_name="ActivityRelayFailed",
                dimensions_map={"service": _ACTIVITY_METRIC_SERVICE},
                statistic="Sum",
                period=Duration.minutes(5),
            ),
            threshold=0,
            evaluation_periods=3,
            datapoints_to_alarm=3,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        # EntityPurged → delete the purged entity's Activity documents. On the relay's
        # role because the purge worker has no OpenSearch access.
        purge_docs_fn = factory.worker_function(
            "ActivityPurgeFn",
            entry="backend/src/entities/workers/activity_relay",
            handler="purge.handler",
            execution_role=entities_os_role,
            domain_layer=entities_domain_layer,
            layers_extra=[opensearch_layer],
            vpc=True,
            description="Deletes a purged entity's Activity documents",
            environment_variables=relay_env,
            exclude=common_exclude,
        )
        purge_docs_dlq = ManagedDeadLetterQueue(
            self,
            "ActivityPurge",
            ManagedDeadLetterQueueProps(
                name="entities-activity-purge",
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                encryption_key=self._rule_dlqs.key,
                removal_policy=removal_policy,
            ),
        ).dlq
        # A failed delete keeps its event here on either bus (see the erasure worker above).
        purge_docs_fn.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(purge_docs_dlq),
            retry_attempts=2,
        )
        app_bus_rule(
            self,
            "EntityPurgedActivityRule",
            event_bus=events.EventBus.from_event_bus_name(self, "EntityPurgedBus", event_bus_name),
            event_pattern=events.EventPattern(
                source=["media-lake.entities"], detail_type=["EntityPurged"]
            ),
            targets=[
                AppBusTarget.function(
                    purge_docs_fn.function,
                    retry_attempts=RULE_TARGET_RETRY_ATTEMPTS,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=purge_docs_dlq,
                )
            ],
            description="Purged entity → delete its Activity documents",
        )
        entities_os_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["es:ESHttpPost"],
                resources=[
                    f"{opensearch_domain_arn}/{OsConst.ENTITY_ACTIVITY_INDEX_PATTERN}/_delete_by_query"
                ],
            )
        )

        # Activity read + signed cursors on the API.
        cursor_key = secretsmanager.Secret(
            self,
            "EntityCursorKey",
            secret_name=f"{resource_prefix}-{environment}-entities-cursor-key",
            description="HMAC key for entity list cursors (Activity, browse)",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=64, exclude_punctuation=True
            ),
            removal_policy=removal_policy,
        )
        cursor_key.grant_read(read_role)
        # Rotate monthly. The previous version stays valid (infra.cursors accepts
        # AWSPREVIOUS), so a cursor lives for at least one full rotation period.
        rotation_fn = factory.worker_function(
            "EntityCursorKeyRotationFn",
            entry="backend/src/entities/workers/cursor_key_rotation",
            handler="handler.handler",
            description="Rotates the entity cursor HMAC key",
            exclude=common_exclude,
        )
        cursor_key.add_rotation_schedule(
            "EntityCursorKeyRotation",
            rotation_lambda=rotation_fn.function,
            automatically_after=Duration.days(30),
        )
        # CDK's RotationSchedule grants secretsmanager.amazonaws.com invoke with no source, so
        # Secrets Manager acting for any account could call this function (confused deputy).
        # Pin the permission to this account and this secret.
        rotation_invokes = [
            child
            for child in rotation_fn.function.node.children
            if isinstance(child, lambda_.CfnPermission)
            and child.principal == "secretsmanager.amazonaws.com"
        ]
        if len(rotation_invokes) != 1:
            raise ValueError(
                "expected one Secrets Manager invoke permission on the cursor-key rotation "
                f"function, found {len(rotation_invokes)}"
            )
        rotation_invokes[0].source_account = self.account
        rotation_invokes[0].source_arn = cursor_key.secret_arn
        rotation_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetRandomPassword"],
                resources=["*"],  # account-level action; it has no resource ARN
            )
        )
        self._api_fn.function.add_environment("ENTITY_CURSOR_SECRET_ARN", cursor_key.secret_arn)
        self._api_fn.function.add_environment("ACTIVITY_INDEX_NAME", OsConst.INDEX_ENTITY_ACTIVITY)
        self._api_fn.function.add_environment(
            "ACTIVITY_INDEX_READ_ALIAS", OsConst.ENTITY_ACTIVITY_READ_ALIAS
        )
        self._api_fn.function.add_environment(
            "ACTIVITY_INDEX_WRITE_ALIAS", OsConst.ENTITY_ACTIVITY_WRITE_ALIAS
        )
        read_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["es:ESHttpGet", "es:ESHttpPost"],
                resources=[
                    f"{opensearch_domain_arn}/{OsConst.ENTITY_ACTIVITY_INDEX_PATTERN}",
                    f"{opensearch_domain_arn}/{OsConst.ENTITY_ACTIVITY_INDEX_PATTERN}/_search",
                ],
            )
        )

    def _wire_face_index_provisioning(
        self,
        *,
        factory: LambdaFactory,
        faces: FacesConfig,
        entities_domain_layer: lambda_.ILayerVersion,
        common_exclude: list[str],
        event_bus_name: str,
        api_gateway_endpoint: str,
        observability,
        resource_prefix: str,
        environment: str,
        removal_policy: RemovalPolicy,
    ) -> None:
        """Eager default face indexes: worker + lifecycle rule + sweep + deploy seed.

        Everything here exists only when BOTH ``faces.enabled`` and
        ``faces.enrollment_enabled`` are on. With enrollment off no collection is ever
        created, so a worker that could create one is a grant that cannot be exercised
        and should not exist — the same rule the API role's IndexFaces grant follows.
        The deployment flags stay the ceiling; this merely executes their decision at
        tenant creation instead of at the first face attachment.
        """
        if not (faces.enabled and faces.enrollment_enabled):
            return

        worker = factory.worker_function(
            "FaceIndexProvisionerFn",
            entry="backend/src/entities/workers/provision_face_index",
            handler="handler.handler",
            function_name=IdentityFeatures.FACE_INDEX_WORKER_FUNCTION,
            domain_layer=entities_domain_layer,
            description=(
                "Face Index Provisioner — eager default face index per active tenant "
                "(TenantCreated + deploy seed + reconciliation sweep)"
            ),
            environment_variables={
                **self._entity_table_env,
                "RESOURCE_PREFIX": resource_prefix,
                "ENVIRONMENT": environment,
                IdentityFeatures.ENV_FACES_ENABLED: IdentityFeatures.env_value(faces.enabled),
                IdentityFeatures.ENV_FACES_ENROLLMENT_ENABLED: IdentityFeatures.env_value(
                    faces.enrollment_enabled
                ),
                # Explicit so the alarm below dimensions on what the worker writes.
                "POWERTOOLS_METRICS_NAMESPACE": IdentityFeatures.FACE_INDEX_METRIC_NAMESPACE,
                "POWERTOOLS_SERVICE_NAME": IdentityFeatures.FACE_INDEX_METRIC_SERVICE,
            },
            exclude=common_exclude,
        )
        self._grant_entity_tables(worker.function, write=True)

        # CreateCollection + DescribeCollection on the tenant namespace ONLY. No
        # IndexFaces (that is the attach route's, and the only one), no delete (the
        # erasure worker's). The `t-` infix keeps this pattern off the transient
        # collections the pipeline role writes to.
        worker.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="FaceIndexProvisionerCreate",
                actions=["rekognition:CreateCollection", "rekognition:DescribeCollection"],
                resources=[
                    f"arn:aws:rekognition:{self.region}:{self.account}:"
                    f"collection/{resource_prefix}-{environment}-t-*"
                ],
            )
        )

        # ── Tenant lifecycle events → projection (+ provision on create/reactivate) ──
        # All five lifecycle detail-types, not just TenantCreated: the worker keeps
        # its own TENANTLIFECYCLE# projection so the sweep can enumerate tenants
        # without reading the tenants table (cross-domain stays EventBridge-only).
        provision_dlq = ManagedDeadLetterQueue(
            self,
            "FaceIndexProvisionerWorker",
            ManagedDeadLetterQueueProps(
                name=IdentityFeatures.FACE_INDEX_WORKER_DLQ,
                environment=environment,
                resource_prefix=resource_prefix,
                domain="entities",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                encryption_key=self._rule_dlqs.key,
                removal_policy=removal_policy,
            ),
        ).dlq
        app_bus_rule(
            self,
            "FaceIndexTenantLifecycleRule",
            event_bus=events.EventBus.from_event_bus_name(
                self, "FaceIndexTenantsBus", event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=[Tenants.EVENT_SOURCE],
                detail_type=list(Tenants.LIFECYCLE_DETAIL_TYPES),
            ),
            targets=[
                AppBusTarget.function(
                    worker.function,
                    retry_attempts=IdentityFeatures.FACE_INDEX_WORKER_RETRY_ATTEMPTS,
                    max_event_age=RULE_TARGET_MAX_EVENT_AGE,
                    dead_letter_queue=provision_dlq,
                )
            ],
            description="Tenant lifecycle → face-index projection + default index provisioning",
        )

        # ── Reconciliation sweep ──
        events.Rule(
            self,
            "FaceIndexSweepSchedule",
            schedule=events.Schedule.rate(
                Duration.hours(IdentityFeatures.FACE_INDEX_SWEEP_SCHEDULE_HOURS)
            ),
            targets=[
                events_targets.LambdaFunction(
                    worker.function,
                    event=events.RuleTargetInput.from_object({"sweep": True}),
                    **self._rule_target_options("face-index-sweep"),
                )
            ],
            description="Face-index reconciliation sweep (missing defaults, teardown registration, stale claims)",
        )
        gap_metric = cloudwatch.Metric(
            namespace=IdentityFeatures.FACE_INDEX_METRIC_NAMESPACE,
            metric_name=IdentityFeatures.FACE_INDEX_SEED_GAP_METRIC,
            dimensions_map={"service": IdentityFeatures.FACE_INDEX_METRIC_SERVICE},
            statistic="Sum",
            period=Duration.hours(IdentityFeatures.FACE_INDEX_SWEEP_SCHEDULE_HOURS),
        )
        gap_alarm = cloudwatch.Alarm(
            self,
            "FaceIndexSeedGapsAlarm",
            alarm_name=f"{resource_prefix}-{environment}-entities-face-index-seed-gaps",
            metric=gap_metric,
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            # Two consecutive sweeps: one gap is a tenant created between the event
            # and the sweep (the sweep fixes it); two means the event path is broken.
            evaluation_periods=2,
            datapoints_to_alarm=2,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                "The face-index sweep keeps finding active tenants without a default "
                "index — the TenantCreated → provisioner path is not working."
            ),
        )
        gap_alarm.add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))

        # ── Deploy-time seed ──
        # A standalone custom-resource handler (no domain layer), so it DRIVES the
        # worker rather than re-implementing provisioning: lists active tenants via
        # GET /tenants (SigV4, as `entities-seed`) and invokes the worker per tenant.
        seed_path = Path(__file__).resolve().parents[1] / "custom_resources" / "seed_face_indexes"
        seed_fn_name = f"{resource_prefix}-{environment}-entities-face-index-seed"
        seed_log_group = logs.LogGroup(
            self,
            "FaceIndexSeedLogGroup",
            log_group_name=f"/aws/lambda/{seed_fn_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        seed_fn = lambda_.Function(
            self,
            "FaceIndexSeedFn",
            function_name=seed_fn_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(seed_path)),
            timeout=Duration.minutes(10),
            memory_size=256,
            log_group=seed_log_group,
            description=(
                "CDK custom resource: seeds every active tenant's default face index by "
                "driving the face-index provisioner worker"
            ),
            environment={
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                "ENVIRONMENT": environment,
            },
            **private_api_vpc_kwargs(
                self, resource_prefix=resource_prefix, environment=environment
            ),
        )
        seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="FaceIndexSeedListTenants",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/v1/tenants"],
            )
        )
        worker.function.grant_invoke(seed_fn)

        seed_provider = CustomResourceProvider(
            self,
            "FaceIndexSeedProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        CustomResource(
            self,
            "FaceIndexSeedCR",
            service_token=seed_provider.service_token,
            properties={
                "WorkerFunctionName": worker.function.function_name,
                # A code change to EITHER side re-triggers the seed. Without this the
                # properties are identical across deploys and CloudFormation sends
                # no Update — the fix deploys and does nothing.
                "CodeHash": _directory_fingerprint(
                    seed_path,
                    Path(__file__).resolve().parents[2]
                    / "backend"
                    / "src"
                    / "entities"
                    / "workers"
                    / "provision_face_index",
                ),
            },
        )

    # -----------------------------------------------------------------
    # Identity feature flags
    # -----------------------------------------------------------------

    def _publish_identity_feature_flags(
        self,
        *,
        resource_prefix: str,
        environment: str,
        faces: FacesConfig,
        shots: ShotsConfig,
        onnx: OnnxConfig,
    ) -> None:
        """Publish the identity feature flags to SSM for consumers outside this stack.

        Published rather than passed, for one reason: the consumers are the
        pipeline provisioner and the face node Lambdas, and the node Lambdas do
        not exist at synth — they are created at runtime when a pipeline is
        deployed, so there is no prop to give them. Passing the flags instead
        would also make the Entity Service a build-time dependency of the pipeline
        stack purely to answer "is unattended naming permitted", which is a
        dependency edge with no other justification.

        The Entity Service publishes them because it owns the identity domain and
        is where the flags are enforced on the request path. One writer, so a flag
        never acquires a second source of truth that can disagree with the first.
        """
        flags: list[tuple[str, str, str]] = [
            (
                "FacesEnabledParam",
                IdentityFeatures.SSMPaths.faces_enabled(resource_prefix, environment),
                IdentityFeatures.env_value(faces.enabled),
            ),
            (
                "FacesSuggestionEnabledParam",
                IdentityFeatures.SSMPaths.faces_suggestion_enabled(resource_prefix, environment),
                IdentityFeatures.env_value(faces.suggestion_enabled),
            ),
            (
                "FacesAutoAcceptMatchesParam",
                IdentityFeatures.SSMPaths.faces_auto_accept_matches(resource_prefix, environment),
                IdentityFeatures.env_value(faces.auto_accept_matches),
            ),
            (
                "FacesEnrollmentEnabledParam",
                IdentityFeatures.SSMPaths.faces_enrollment_enabled(resource_prefix, environment),
                IdentityFeatures.env_value(faces.enrollment_enabled),
            ),
            (
                "FacesUnattendedIdentitiesParam",
                IdentityFeatures.SSMPaths.faces_unattended_identities(resource_prefix, environment),
                IdentityFeatures.env_value(faces.unattended_identities),
            ),
            (
                "FacesCelebrityNamingEnabledParam",
                IdentityFeatures.SSMPaths.faces_celebrity_naming_enabled(
                    resource_prefix, environment
                ),
                IdentityFeatures.env_value(faces.celebrity_naming_enabled),
            ),
            (
                "ShotsEnabledParam",
                IdentityFeatures.SSMPaths.shots_enabled(resource_prefix, environment),
                IdentityFeatures.env_value(shots.enabled),
            ),
            (
                "OnnxEnabledParam",
                IdentityFeatures.SSMPaths.onnx_enabled(resource_prefix, environment),
                IdentityFeatures.env_value(onnx.enabled),
            ),
        ]
        for construct_id, parameter_name, value in flags:
            ssm.StringParameter(
                self,
                construct_id,
                parameter_name=parameter_name,
                string_value=value,
                description=f"Media Lake identity feature flag ({parameter_name})",
            )

    # The Schema-resolve grant every semantic caller needs
    # -----------------------------------------------------------------

    def _schema_resolve_statement(self) -> iam.PolicyStatement:
        """`execute-api:Invoke` on the ONE resolve route the semantic validator calls.

        Four identities in this stack resolve compiled entity artifacts through the shared
        API Gateway — the views API (publish gate), the entities API (versioned-metadata
        validation), and both drift-plane functions. All four set
        ``PLATFORM_API_BASE_URL``, and the endpoint on its own does nothing: the route is
        IAM-authorized, so an ungranted signed request is rejected at the gateway, the
        adapter swallows the non-2xx as "unresolvable", and every field-level rule skips
        FOREVER while the function looks correctly configured.

        The grant lives here, as one statement with one reason, because it was written out
        per caller and the fourth and fifth callers were added with the env var and without
        the policy. That failure is silent by construction — the never-false-flag posture
        means an unreachable resolver degrades quietly — so it survived a green suite and
        was found by reading a deployed log.

        Narrowed to the single method and path rather than the schemas namespace: this
        identity may resolve an entity type's compiled artifact and nothing else.

        V2 path. This named ``GET /v1/schemas/entity-types/*/resolve`` until the V1 surface
        was deleted; the adapter now reads the artifact directly
        (``schema_validator_adapter.resolve_entity_artifact`` →
        ``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact``). A grant naming a
        route that no longer exists is the same defect this statement was written to prevent,
        one level up: it reads as narrow and bounds nothing.
        """
        return iam.PolicyStatement(
            actions=["execute-api:Invoke"],
            resources=[
                f"arn:aws:execute-api:{self.region}:{self.account}:"
                "*/*/GET/v1/schemas/blocks/*/versions/*/artifact"
            ],
        )

    def _schema_type_catalog_statement(self) -> iam.PolicyStatement:
        """`execute-api:Invoke` on the type CONFIRMATION read, for the cold path.

        A distinct statement from {@link _schema_resolve_statement} because it answers a
        distinct question and only ONE identity asks it. The resolve grant reads a
        compiled artifact **by id**; this answers "does a type with this NAME have a
        published version", which is the question the definition gate's projection normally
        answers and cannot answer during the propagation window.

        **It is a point read in V2, and that is a narrowing.** Under V1 this had to be the
        entity-type LIST, because schema ids were minted (``generate_id(SCHEMA_PREFIX)``) and
        no read took a slug — so confirming one name meant being allowed to enumerate every
        type. In V2 the namespace IS the identity, so ``entity_type_authority`` asks
        ``GET /v1/schemas/blocks/by-namespace/{id}/config`` and this identity no longer needs
        enumeration at all.

        Same caveat as every grant in this stack: ``AuthorizationType: CUSTOM`` means the
        authorizer and the service-registry ceiling are what actually gate the call. This
        is least-privilege bookkeeping. But it is not decorative either — the failure it
        prevents is the one a prior bug shipped: the env var set, the grant missing, the
        non-2xx swallowed, and a fallback that looks configured and never once succeeds.
        Here that would surface as ``ENTITYVIEW-038`` on every projection miss, which is
        at least loud; before the 038/002 split it would have been silent.
        """
        return iam.PolicyStatement(
            actions=["execute-api:Invoke"],
            resources=[
                f"arn:aws:execute-api:{self.region}:{self.account}:"
                "*/*/GET/v1/schemas/blocks/by-namespace/*/config"
            ],
        )

    def _grant_schema_resolve(self, function: lambda_.IFunction) -> None:
        """Attach {@link _schema_resolve_statement} to one function's execution role."""
        function.add_to_role_policy(self._schema_resolve_statement())

    # -----------------------------------------------------------------
    # The Templates-read grant the version-currency seam needs
    # -----------------------------------------------------------------

    def _templates_read_statement(self) -> iam.PolicyStatement:
        """`execute-api:Invoke` on the THREE Templates routes the views API calls.

        Enumerated rather than wildcarded to ``*/v1/templates/*``: this identity may
        ask which release a tenant imported, ask what an entry's current release is, and
        read a published resource body — and must not gain the authoring, availability or
        import surface that shares that prefix. The import that re-adopts a template is
        initiated by the USER's own JWT from the browser precisely so no service identity
        here needs it.

        The third resource is the archetype ROOT read: the catalog has no
        "latest body" route, so the wizard asks what the current release is before asking
        for the body. Its ``resources/*`` segment does subsume the deeper body path under
        IAM's own matching — stated plainly rather than presented as two disjoint grants —
        and it is still exactly the read half of ONE plane: no packages, no imports, no
        availability, no authoring, no hydrate, no catalog browse.

        **What actually gates the call, so this is not mistaken for it.** Every method
        on the shared REST API is created with ``AuthorizationType: CUSTOM``
        (``api_lambda.py``), and API Gateway evaluates a caller's IAM policy only for
        ``AWS_IAM`` methods. So authorization runs entirely in the custom authorizer,
        which resolves the ``X-Source-Service`` header to a registry item and grants
        that item's ``allowedActions`` — the ceiling in ``api_stack.py``. This statement
        is least-privilege bookkeeping on the SigV4 identity: it records what this
        function may reach, holds if a method is ever moved to ``AWS_IAM``, and keeps a
        stolen role from being useful against the rest of the Templates surface. It is
        deliberately narrow for those reasons, not because it is the enforcement point.
        """
        return iam.PolicyStatement(
            actions=["execute-api:Invoke"],
            resources=[
                f"arn:aws:execute-api:{self.region}:{self.account}:*/*/POST/v1/templates/update-availability",
                f"arn:aws:execute-api:{self.region}:{self.account}:"
                "*/*/GET/v1/templates/resources/*/releases/*/body",
                f"arn:aws:execute-api:{self.region}:{self.account}:"
                "*/*/GET/v1/templates/resources/*",
            ],
        )

    def _models_invoke_statement(self) -> iam.PolicyStatement:
        """`execute-api:Invoke` on the ONE models route the AI generation path calls.

        `POST /v1/models/invoke` and nothing else. Not
        ``*/v1/models/*``: that prefix carries the prompt catalog, the model registry and the
        invocation history, and a view generator has no business in any of them. It sends
        messages and reads one answer.

        The same caveat the Templates statement carries applies verbatim: every method on the
        shared REST API is ``AuthorizationType: CUSTOM``, so API Gateway never evaluates this
        policy — the custom authorizer resolves ``X-Source-Service: entity-service`` against
        the registry ceiling in ``api_stack.py``, and ``models:invoke`` has to be in that
        item's ``allowedActions`` or the call is refused with a 403 the gateway reports as
        ``model-unavailable``. This statement is the least-privilege record on the identity
        and the boundary that would hold if a method were ever moved to ``AWS_IAM``.
        """
        return iam.PolicyStatement(
            actions=["execute-api:Invoke"],
            resources=[
                f"arn:aws:execute-api:{self.region}:{self.account}:*/*/POST/v1/models/invoke",
            ],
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
            stack_label="EntityServiceStack",
            depends_on=[self._api_fn, self._views_api_fn],
        )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def api_fn(self):
        """The Entities API Lambda construct."""
        return self._api_fn

    @property
    def views_api_fn(self):
        """The Entity Views API Lambda construct."""
        return self._views_api_fn
