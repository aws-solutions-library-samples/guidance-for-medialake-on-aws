"""OpenSearchPlatform construct — domain, FGAC, provisioner, SSM outputs."""

import json
from dataclasses import dataclass, field

from aws_cdk import CustomResource, RemovalPolicy, Stack, Tags
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_opensearchservice as opensearch
from aws_cdk import aws_ssm as ssm

from constants import ContentIndex as ContentIndexConst
from constants import OpenSearch as OsConst
from constants import ResourceNames, ServiceIdentity, SSMPaths
from repo_paths import repo_path

from .._cdk import Construct
from ..compute.custom_resource_provider import CustomResourceProvider, CustomResourceProviderProps
from ..compute.lambda_factory import LambdaFactory, LambdaFactoryProps
from ..compute.lambda_profiles import LambdaProfiles
from ..compute.opensearch_provisioner_layer import OpenSearchProvisionerLayerConstruct
from ..compute.service_caller_tags import SERVICE_CALLER_TAG


@dataclass
class OpenSearchCategory:
    name: str
    index_patterns: list[str]
    allowed_actions: list[str]
    lambda_role_arns: list[str] = field(default_factory=list)
    cluster_permissions: list[str] = field(default_factory=lambda: ["cluster_composite_ops"])
    # Extra index patterns granted READ-ONLY (a second FGAC index_permissions
    # entry with allowed_actions=["read"]). The minimal mechanism for a
    # sanctioned cross-domain projection read — e.g. the entities category
    # reads ``assets-*`` to embed asset display fields in its read-plane
    # documents without gaining write access to them.
    read_only_index_patterns: list[str] = field(default_factory=list)
    # Per-tenant content-index patterns this category writes (``entities_*``), granted
    # ``ContentIndexConst.WRITER_ALLOWED_ACTIONS`` in their own ``index_permissions``
    # entry: read and write, never ``create_index``, whatever ``allowed_actions`` says for
    # the category's other patterns.
    content_index_patterns: list[str] = field(default_factory=list)
    # Domain-owned index schemas, provisioned with the category so a domain
    # declares its FGAC access AND its mappings in one place:
    #
    # - ``index_templates``: ``[{"name": ..., "body": <composable template>}]``
    #   — registered BEFORE any index creation (provisioner step 2), so every
    #   creation path (deploy-time create, runtime ensure, or OpenSearch
    #   auto-create from a plain document write) yields the explicit mapping
    #   instead of dynamic-mapping every string field as analyzed ``text``.
    # - ``indices``: ``[{"name": ..., "body": {settings, mappings}}]`` —
    #   created at deploy if missing, and CONVERGED via ``put_mapping`` on
    #   every deploy when they already exist (heals bare/pre-template indexes).
    #
    # Bodies should carry a ``dynamic_templates`` strings→keyword backstop so
    # future unmapped fields degrade to exact-match, never to silent
    # term-filter misses (see backend/src/pipelines/infra/search_mappings.py).
    index_templates: list[dict] = field(default_factory=list)
    indices: list[dict] = field(default_factory=list)
    # - ``ism_policies``: ``[{"id": ..., "body": <ISM policy>}]`` — registered
    #   FIRST (provisioner step 1, before templates that reference them).
    # - ``rollover_indices``: ``[{"name": ..., "alias_write": ...,
    #   "alias_read": ...}]`` — the initial concrete index behind a write/read
    #   alias pair (provisioner step 3). Used both for ISM rollover streams
    #   (the matching template carries the rollover_alias setting) and for
    #   plain alias-fronted indexes (blue/green cutover), e.g. the Playback
    #   state index.
    ism_policies: list[dict] = field(default_factory=list)
    rollover_indices: list[dict] = field(default_factory=list)


@dataclass
class OpenSearchPlatformProps:
    vpc: ec2.IVpc
    opensearch_sg: ec2.ISecurityGroup
    lambda_sg: ec2.ISecurityGroup
    kms_key: kms.IKey
    environment: str
    resource_prefix: str
    data_node_count: int = 1
    data_node_type: str = "t3.medium.search"
    master_node_count: int = 0
    master_node_type: str | None = None
    volume_size_gb: int = 100
    availability_zone_count: int = 1
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Search-telemetry retention, from ``search_telemetry`` in deploy-config.yaml
    #: search telemetry retention. Defaults are the shipped policy, so a caller that passes
    #: nothing gets a bounded stream rather than one that never expires.
    #:
    #: Configurable because the default treats implicit relevance judgements as a
    #: quality-MEASUREMENT window, and fine-tuning a ranking model on them wants a much
    #: longer, denser history.
    search_telemetry_hot_days: int = OsConst.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS
    search_telemetry_total_days: int = OsConst.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS
    #: Searchable audit retention, from ``audit`` in deploy-config.yaml.
    audit_index_hot_days: int = OsConst.AUDIT_LOGS_DEFAULT_HOT_DAYS
    audit_index_retention_days: int = OsConst.AUDIT_LOGS_DEFAULT_TOTAL_DAYS


class OpenSearchPlatform(Construct):
    """Manages an OpenSearch domain with FGAC categories and a provisioner custom resource."""

    def __init__(
        self, scope: Construct, construct_id: str, *, props: OpenSearchPlatformProps
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._categories: list[OpenSearchCategory] = []
        self._category_roles: dict[str, iam.Role] = {}

        # Master role for FGAC admin
        self.master_role = iam.Role(
            self,
            "OsMasterRole",
            assumed_by=iam.CompositePrincipal(
                iam.ServicePrincipal("lambda.amazonaws.com"),
                iam.ServicePrincipal("es.amazonaws.com"),
            ),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaVPCAccessExecutionRole"
                )
            ],
        )

        # Config-driven sizing
        has_dedicated_masters = props.master_node_count and props.master_node_count > 0
        multi_az = props.availability_zone_count > 1

        capacity_kwargs: dict = {
            "data_nodes": props.data_node_count,
            "data_node_instance_type": props.data_node_type,
        }
        if has_dedicated_masters:
            capacity_kwargs["master_nodes"] = props.master_node_count
            capacity_kwargs["master_node_instance_type"] = props.master_node_type

        capacity = opensearch.CapacityConfig(**capacity_kwargs)
        # gp3 (not CDK's legacy gp2 default): current-generation Graviton data
        # nodes — r7g and the other current-gen families — REQUIRE gp3 or io1 and
        # reject gp2 at CreateDomain ("EBS volume-types :[io1, gp3] must be
        # selected for r7g.large.search"). gp3 is also strictly better for the
        # older families (r6g/t3): ~20% cheaper per GB with a 3000 IOPS / 125
        # MiB/s baseline included, so it is the right default for every node type.
        ebs = opensearch.EbsOptions(
            enabled=True,
            volume_size=props.volume_size_gb,
            volume_type=ec2.EbsDeviceVolumeType.GP3,
        )

        # Subnet selection: a domain with N zones takes exactly N subnets, one per
        # distinct AZ (OpenSearch rejects any other count: "You must specify exactly
        # two subnets because you've set zone count to two"). A VPC may hold more
        # private subnets than zones, so selecting the whole subnet group is wrong.
        # Single-AZ is the N=1 case and pins the first private subnet. Not the zone
        # named "<region>a": that name is a per-account alias, and in an existing VPC
        # no Media Lake subnet need be in it (existing-VPC design).
        private_subnets = props.vpc.select_subnets(
            subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
        ).subnets
        chosen: list[ec2.ISubnet] = []
        seen_azs: set[str] = set()
        for subnet in private_subnets:
            if subnet.availability_zone in seen_azs:
                continue
            seen_azs.add(subnet.availability_zone)
            chosen.append(subnet)
            if len(chosen) == props.availability_zone_count:
                break
        if len(chosen) < props.availability_zone_count:
            raise ValueError(
                f"OpenSearch availability_zone_count={props.availability_zone_count} needs "
                f"private subnets in {props.availability_zone_count} distinct Availability "
                f"Zones, but the VPC has {len(seen_azs)}"
            )
        vpc_subnets = [ec2.SubnetSelection(subnets=chosen)]

        domain_kwargs: dict = {
            "version": opensearch.EngineVersion.OPENSEARCH_3_3,
            "vpc": props.vpc,
            "vpc_subnets": vpc_subnets,
            "security_groups": [props.opensearch_sg],
            "fine_grained_access_control": opensearch.AdvancedSecurityOptions(
                master_user_arn=self.master_role.role_arn,
            ),
            "encryption_at_rest": opensearch.EncryptionAtRestOptions(
                enabled=True, kms_key=props.kms_key
            ),
            "node_to_node_encryption": True,
            "enforce_https": True,
            "capacity": capacity,
            "ebs": ebs,
            "removal_policy": props.removal_policy,
            "logging": opensearch.LoggingOptions(
                audit_log_enabled=True,
                slow_search_log_enabled=True,
                app_log_enabled=True,
                slow_index_log_enabled=True,
                slow_search_log_group=logs.LogGroup(
                    self,
                    "SlowSearchLogs",
                    retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=props.removal_policy,
                ),
                slow_index_log_group=logs.LogGroup(
                    self,
                    "SlowIndexLogs",
                    retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=props.removal_policy,
                ),
                app_log_group=logs.LogGroup(
                    self,
                    "AppLogs",
                    retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=props.removal_policy,
                ),
                audit_log_group=logs.LogGroup(
                    self,
                    "AuditLogs",
                    retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=props.removal_policy,
                ),
            ),
        }
        if multi_az:
            domain_kwargs["zone_awareness"] = opensearch.ZoneAwarenessConfig(
                enabled=True, availability_zone_count=props.availability_zone_count
            )

        domain_name = ResourceNames.opensearch_domain_name(
            OsConst.DOMAIN_NAME, props.environment, props.resource_prefix
        )

        self.domain = opensearch.Domain(self, "Domain", domain_name=domain_name, **domain_kwargs)
        self.domain.grant_read_write(self.master_role)

    def register_category(self, category: OpenSearchCategory) -> iam.IRole:
        """Register an FGAC category — creates an IAM role and grants domain access.

        The role runs the owning domain's Lambdas, so it carries that domain's
        service identities (``medialake:service-ids``) for the custom authorizer's
        signed-identity binding — not DataPlaneStack's, which has none.
        """
        role = iam.Role(
            self,
            f"CategoryRole-{category.name}",
            assumed_by=iam.CompositePrincipal(
                iam.ServicePrincipal("lambda.amazonaws.com"),
                iam.AccountRootPrincipal(),
            ),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaVPCAccessExecutionRole"
                )
            ],
        )
        service_ids = ServiceIdentity.ids_for_category(category.name)
        if service_ids:
            Tags.of(role).add(
                ServiceIdentity.SERVICE_IDS_TAG, ServiceIdentity.tag_value(service_ids)
            )
        self.domain.grant_read_write(role)
        # Platform Lambdas in other stacks run as this role, so the ServiceCallerTags
        # aspect never sees it beside a function (service-caller-proof section 9).
        Tags.of(role).add(SERVICE_CALLER_TAG, "true")
        category.lambda_role_arns.append(role.role_arn)
        self._categories.append(category)
        self._category_roles[category.name] = role
        return role

    def finalize(self) -> None:
        """Create the provisioner Lambda, custom resource, and SSM parameters."""
        props = self._props

        payload = {
            # One-time bump so CloudFormation re-invokes this custom resource on
            # the next deploy even though only the provisioner *code* changed
            # (idempotent skip + readiness retries, create_index_if_not_exists
            # converging existing indices onto the known mapping, the reviews
            # projection schema registered via its OpenSearchCategory, and the
            # schema discovery index mapping). Future mapping edits change the
            # template bodies in the payload below and re-trigger on their own;
            # bump this again only to force a re-apply without a mapping change.
            # 10: MERGE of two independent revisions — this branch's entity read-plane
            # indexes (7, plus the `read_only_index_patterns` second
            # `index_permissions` entry on FGAC roles) and main's search projections and
            # framework-native response (9). Exceeds both: an environment provisioned at 9
            # would skip the read-plane indexes and one at 7 would skip the projections.
            # 12: the vector index plane — the `vectors` FGAC
            # category, the `vec-osm-*` k-NN indexes with both aliases attached at
            # creation, `search`'s read-only grant on `vec-osm-*-read`, and the new
            # `_meta` geometry check. The bump is REQUIRED, not cosmetic: without it
            # CloudFormation sees an unchanged custom resource in an environment already
            # at 11 and never invokes the provisioner, so the vector indexes are never
            # created and every route resolves to a physical index that does not exist.
            # 13: declarations 5 and 6 — `vec-osm-0005-r001`
            # (video/audio/segment) and `vec-osm-0006-r001` (video/text/segment), the
            # other two families of one Marengo 3.0 call. Same reasoning as 12: an
            # environment sitting at 12 would never create them, and
            # `store-embeddings` 2.0.0 would then refuse every audio and transcript
            # vector at its write step — correctly, but on a route pointing at nothing.
            # 14: declaration 7 — `vec-osm-0007-r001` (video/multimodal/segment) for
            # Marengo's FUSED family. Without the bump, ticking `fusedEmbedding` on an
            # environment already at 13 produces vectors with nowhere to go.
            # 15: declarations 8 and 9 — `vec-osm-0008-r001` (audio/audio/segment) and
            # `vec-osm-0009-r001` (audio/text/segment), an AUDIO ASSET's own two
            # families. Distinct from ordinal 5, which is a VIDEO's audio track. The
            # retired plane had a `default-sys-vector-audio` index and the new one had
            # nothing for modality `audio` at all, so `asset-embeddings-audio-pipeline`
            # had no destination until these existed.
            # 16: index bodies now travel as `body_json` (a JSON string) instead of a
            # nested property tree. CloudFormation stringifies every scalar in
            # ResourceProperties, and a `knn_vector`'s `method.parameters` are
            # strictly Integer-typed, so `ef_construction`/`m` arriving as "256"/"16"
            # failed every vector index creation with `mapper_parsing_exception`. The
            # bump is REQUIRED: revision 15 recorded the audio declarations but no
            # environment ever created them, because the create failed and rolled back.
            # 17: MERGE of two independent numbering lines, resolved the same way ordinal 10
            # was. This branch had reached 13 with the search-telemetry stream (search
            # search-telemetry stream) while main reached 16 with the vector index plane, and 12
            # and 13 mean DIFFERENT things on the two sides — so the merged revision has to
            # exceed both rather than pick one. 17 carries:
            #   * the `search-telemetry-*` ISM policy, index template and rollover index. An
            #     environment provisioned at 16 has no telemetry index at all, and the
            #     writes are fire-and-forget, so it would drop every event silently.
            #   * the three reformulation fields on that template
            #     (`search_session_id`, `query_sequence`, `previous_query`). That mapping is
            #     `dynamic: strict`, so an environment missing them REJECTS every telemetry
            #     document the moment a client sends a session id — a 400 per event on a
            #     write nothing awaits, i.e. the whole stream lost with nothing logged.
            # Anything referring to "revision 13" for telemetry (the plan doc, earlier
            # commits) means this.
            # 18: index template bodies travel as `body_json` too (see finalize), and
            #     the entities category gains the `entities-vectors` k-NN template and
            #     index for semantic entity search.
            "provisioner_revision": "19-asset-storage-tier-facet",
            # Persistent cluster settings, applied in the provisioner's FIRST step: the
            # `action.auto_create_index` exclusions that make a write to a missing
            # per-tenant content index fail `index_not_found` instead of creating a
            # dynamic-mapped index. The setting travels in the payload, so changing it
            # re-invokes the resource without a `provisioner_revision` bump.
            "cluster_settings": dict(ContentIndexConst.CLUSTER_SETTINGS),
            "ism_policies": [
                {
                    "id": OsConst.ACTIVITY_LOGS_ISM_POLICY,
                    "body": OsConst.ACTIVITY_LOGS_ISM_POLICY_BODY,
                },
                {
                    "id": OsConst.AUDIT_LOGS_ISM_POLICY,
                    # From the environment's ``audit`` config: how long audit stays
                    # searchable is a per-deployment compliance choice.
                    "body": OsConst.audit_logs_ism_policy_body(
                        hot_days=self._props.audit_index_hot_days,
                        total_days=self._props.audit_index_retention_days,
                    ),
                },
                # Search telemetry — query → impression → click.
                # Shorter retention than audit-logs: implicit relevance judgements describe a
                # corpus and a ranking configuration that age out, whereas an audit record
                # answers a compliance question.
                {
                    "id": OsConst.SEARCH_TELEMETRY_ISM_POLICY,
                    # Built from the ENVIRONMENT's retention, not the shipped constant: this is
                    # the one policy here whose right answer differs per deployment, because a
                    # deployment fine-tuning a ranking model on this stream needs years of it
                    # while one merely measuring quality needs weeks.
                    "body": OsConst.search_telemetry_ism_policy_body(
                        hot_days=self._props.search_telemetry_hot_days,
                        total_days=self._props.search_telemetry_total_days,
                    ),
                },
                # Category-owned ISM policies (see OpenSearchCategory) — the
                # Playback event-stream lifecycle rides here.
                *[policy for cat in self._categories for policy in cat.ism_policies],
            ],
            "templates": [
                {
                    "name": OsConst.ACTIVITY_LOGS_TEMPLATE,
                    "body": OsConst.ACTIVITY_LOGS_TEMPLATE_BODY,
                },
                {"name": OsConst.AUDIT_LOGS_TEMPLATE, "body": OsConst.AUDIT_LOGS_TEMPLATE_BODY},
                {
                    "name": OsConst.SEARCH_TELEMETRY_TEMPLATE,
                    "body": OsConst.SEARCH_TELEMETRY_TEMPLATE_BODY,
                },
                # Models catalog index mapping — registered before models-0001
                # is created so keyword/date fields (id, name.keyword, status,
                # modalities, last_synced_at) are explicit. Dynamic mapping made
                # the search client's `id` sort 400 on every query.
                {"name": OsConst.MODELS_INDEX_TEMPLATE, "body": OsConst.MODELS_TEMPLATE_BODY},
                # Category-owned templates (see OpenSearchCategory.index_templates)
                # — registered before step-4 index creation for the same reason.
                # The reviews projection template rides here.
                *[tpl for cat in self._categories for tpl in cat.index_templates],
            ],
            "rollover_indices": [
                {
                    "name": OsConst.ACTIVITY_LOGS_INITIAL_INDEX,
                    "alias_write": OsConst.ACTIVITY_LOGS_WRITE_ALIAS,
                    "alias_read": OsConst.ACTIVITY_LOGS_READ_ALIAS,
                    # Strict top-level mapping, like audit-logs: converge the live index.
                    "mappings": OsConst.ACTIVITY_LOGS_TEMPLATE_BODY["template"]["mappings"],
                },
                {
                    "name": OsConst.AUDIT_LOGS_INITIAL_INDEX,
                    "alias_write": OsConst.AUDIT_LOGS_WRITE_ALIAS,
                    "alias_read": OsConst.AUDIT_LOGS_READ_ALIAS,
                    # Converge the LIVE write index onto the template's mapping,
                    # not just newly-created ones. The template governs creation
                    # only, so without this a deployed environment keeps the
                    # mapping its audit index was born with — and the strict
                    # mapping that omitted `performed_by`/`severity` kept
                    # rejecting every actor-attributed event with 400 until the
                    # stream happened to roll over.
                    "mappings": OsConst.AUDIT_LOGS_TEMPLATE_BODY["template"]["mappings"],
                },
                {
                    "name": OsConst.SEARCH_TELEMETRY_INITIAL_INDEX,
                    "alias_write": OsConst.SEARCH_TELEMETRY_WRITE_ALIAS,
                    "alias_read": OsConst.SEARCH_TELEMETRY_READ_ALIAS,
                    # Converge the LIVE write index, not only newly-created ones — the same
                    # reason audit-logs carries this. A `dynamic: strict` mapping that gains a
                    # field rejects every document carrying it with a 400 until the stream
                    # happens to roll over, and a fire-and-forget telemetry write surfaces that
                    # nowhere at all.
                    "mappings": OsConst.SEARCH_TELEMETRY_TEMPLATE_BODY["template"]["mappings"],
                },
                # Category-owned alias-fronted indexes — the Playback state
                # index (plain alias pair) and event stream (ISM rollover).
                *[roll for cat in self._categories for roll in cat.rollover_indices],
            ],
            "indices": [
                # assets-0001, entities-0001 and schema-0001 were provisioned here and
                # are gone with the legacy schema model: nothing reads or writes them.
                #
                # search-0001 / collections-0001 / connectors-0001 / chat-0001
                # were provisioned here and queried by NO code. They are removed
                # rather than left dynamic-mapped and unread. Re-add one when it
                # has a consumer, WITH an explicit mapping body.
                # ml-pipelines / ml-pipeline-executions moved to the pipelines
                # category's `indices` (with explicit mapping bodies) — a bare
                # {"name": ...} entry here is what let the July 2026 rebuild
                # produce dynamic-mapped pipeline indexes. ml-templates moved to
                # the templates category's `indices` for the same reason: its
                # bare entry here dynamic-mapped the test deployment's index and 400ed every
                # catalog facet aggregation into the degraded listing.
                {"name": OsConst.INDEX_MODELS, "body": OsConst.MODELS_INDEX_BODY},
                # Category-owned indices (see OpenSearchCategory.indices) —
                # created with their explicit bodies, converged on every deploy.
                # The reviews-0001 projection index rides here: explicit mapping
                # at creation (mirrors the assets index) so a priority/due_at
                # sort never 400s on a freshly-created index.
                *[idx for cat in self._categories for idx in cat.indices],
            ],
            "categories": [
                {
                    "name": cat.name,
                    "index_patterns": cat.index_patterns,
                    "allowed_actions": cat.allowed_actions,
                    "lambda_role_arns": cat.lambda_role_arns,
                    "cluster_permissions": cat.cluster_permissions,
                    "read_only_index_patterns": cat.read_only_index_patterns,
                    "content_index_patterns": cat.content_index_patterns,
                    "content_index_actions": list(ContentIndexConst.WRITER_ALLOWED_ACTIONS),
                }
                for cat in self._categories
            ],
        }

        # CloudFormation coerces EVERY scalar in a custom resource's
        # ResourceProperties to a string, recursively: `"m": 16` reaches the
        # provisioner as `"m": "16"`. Index *settings* tolerate that (OpenSearch
        # happily parses "1" as a shard count), which is why it went unnoticed
        # for as long as this payload has existed — but a `knn_vector` field's
        # `method.parameters` are strictly Integer-typed, so a stringified body
        # fails index creation outright:
        #
        #   mapper_parsing_exception: Failed to parse mapping [_doc]:
        #   value is not an instance of Integer for Integer parameter
        #   [ef_construction]  ... [m]
        #
        # The vector plane is the first thing in this repo to put numbers
        # somewhere OpenSearch type-checks, which is why it is the first thing
        # to trip over it. Serializing the body to a JSON string keeps
        # CloudFormation away from the scalars entirely, so the provisioner
        # recovers the declared types exactly.
        #
        # The alternative — coercing numeric-looking strings back to ints inside
        # the provisioner — is guesswork: nothing there can distinguish a shard
        # count from a keyword field's `null_value: "123"`, and it would silently
        # rewrite legitimate string values.
        #
        # `mappings._meta` rides inside the same body, so this also keeps the
        # geometry drift check comparing ints to ints instead of "512" to 512.
        payload["indices"] = [
            (
                {key: value for key, value in index.items() if key != "body"}
                | {"body_json": json.dumps(index["body"])}
            )
            if index.get("body") is not None
            else index
            for index in payload["indices"]
        ]
        # Index TEMPLATES need the same treatment, and for the same reason. Every
        # template here was plain keyword/text/date until the entity-vectors
        # template, the first with a `knn_vector` mapping: its stringified
        # `dimension` and HNSW parameters made OpenSearch reject the PUT with
        # "composable template [entities-vectors-template] template after
        # composition is invalid", and DataPlaneStack rolled back.
        payload["templates"] = [
            (
                {key: value for key, value in template.items() if key != "body"}
                | {"body_json": json.dumps(template["body"])}
            )
            if template.get("body") is not None
            else template
            for template in payload["templates"]
        ]

        factory = LambdaFactory(
            self,
            "ProvisionerFactory",
            props=LambdaFactoryProps(
                vpc=props.vpc,
                lambda_sg=props.lambda_sg,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name="provisioner",
            ),
        )

        provisioner_layer = OpenSearchProvisionerLayerConstruct.from_ssm_lookup(
            self,
            "ProvisionerLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # Full 15-minute Lambda budget (BACKGROUND memory, HEAVY timeout):
        # the provisioner waits for a freshly-created domain to become
        # ready before configuring it, and a VPC domain can take several
        # minutes after CREATE_COMPLETE to serve TLS. The handler reserves
        # the final 30s for crhelper's CloudFormation response, so a hard
        # timeout never leaves the stack hanging. CloudFormation itself
        # allows custom resources up to 1 hour, so 15 minutes is safe.
        provisioner_fn = factory.worker_function(
            "ProvisionerFn",
            # Anchored with `repo_path()` rather than left repo-root-relative: CDK
            # resolves a relative entry against the PROCESS working directory, so
            # `"infra/constructs/..."` only resolved when the app was invoked from the
            # repo root. Synthesizing this stack from `infra/` — which is where pytest
            # runs — looked for `infra/infra/constructs/...` and raised CannotFindAsset.
            # `tests/stacks/conftest.py` names this anchor as the fix for new asset
            # paths, in preference to another alias symlink.
            entry=repo_path("infra", "constructs", "data", "opensearch", "provisioner"),
            execution_role=self.master_role,
            profile=LambdaProfiles.custom(
                name="opensearch-provisioner",
                memory_size_mb=LambdaProfiles.BACKGROUND.memory_size_mb,
                timeout_seconds=900,
                description="OpenSearch provisioner — waits for domain readiness",
            ),
            include_shared_utilities_layer=False,
            layers_extra=[provisioner_layer],
            vpc=True,
            environment_variables={
                "OPENSEARCH_ENDPOINT": self.domain.domain_endpoint,
                "OPENSEARCH_REGION": Stack.of(self).region,
            },
        )

        provider = CustomResourceProvider(
            self,
            "ProvisionerProvider",
            props=CustomResourceProviderProps(
                handler=provisioner_fn.function,
                removal_policy=props.removal_policy,
            ),
        )

        custom_resource = CustomResource(
            self,
            "ProvisionerCR",
            service_token=provider.service_token,
            properties=payload,
        )

        # SSM outputs — depend on the custom resource completing first
        endpoint_param = ssm.StringParameter(
            self,
            "OsEndpointParam",
            parameter_name=SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment),
            string_value=self.domain.domain_endpoint,
        )
        endpoint_param.node.add_dependency(custom_resource)

        domain_arn_param = ssm.StringParameter(
            self,
            "OsDomainArnParam",
            parameter_name=SSMPaths.opensearch_domain_arn(props.resource_prefix, props.environment),
            string_value=self.domain.domain_arn,
        )
        domain_arn_param.node.add_dependency(custom_resource)

        for category in self._categories:
            cat_param = ssm.StringParameter(
                self,
                f"OsCategoryRoleParam-{category.name}",
                parameter_name=SSMPaths.opensearch_category_role_arn(
                    props.resource_prefix, props.environment, category.name
                ),
                string_value=self._category_roles[category.name].role_arn,
            )
            cat_param.node.add_dependency(custom_resource)
