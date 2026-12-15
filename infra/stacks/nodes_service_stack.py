"""CDK stack for the Nodes Service.

Deploys:
- Nodes DynamoDB table (PK/SK, on-demand billing)
- Nodes API Lambda (/nodes)
- NodeCatalogSeeder CDK Custom Resource
- IAM permissions (DynamoDB, OpenSearch, EventBridge)
- API Gateway deployment trigger

Cross-stack references use SSM Parameter Store lookups.

"""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_s3_deployment as s3_deploy
from aws_cdk import aws_ssm as ssm

from config import ConfigManager
from constants import ArtifactsBucket, SSMPaths
from constants import NodesService as NodesConst
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute.api_lambda import ApiLambdaConstruct
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.compute.service_caller_tags import SERVICE_CALLER_TAG
from constructs.core import core_vpc_subnet_attributes, import_observability
from constructs.core.role_import import import_same_account_role
from constructs.data.artifacts_bucket import ArtifactsBucketConstruct
from constructs.data.tables import DynamoDBTable, DynamoDBTableProps
from constructs.domain.nodes_service import NodesService, NodesServiceProps
from constructs.edge.rest_api import BaseApiGateway


def catalog_content_hash(source_dir: Path, blocks_dir: Path) -> str:
    """The digest that makes the catalog seeder custom resource re-run.

    It covers every file the seeder reads: each version's manifest, release record,
    presets and locale files, each node's README and its translations, the retired
    list, and the blocks. A catalog input missing from it is an edit that deploys to
    S3 and is never seeded.
    """
    hasher = sha256()
    # The build set is derived from the per-node manifests (R5), so hashing
    # them below covers it; there is no separate registry file any more.
    for node_manifest in sorted(source_dir.glob("*/*/node-manifest.json")):
        hasher.update(str(node_manifest.relative_to(source_dir)).encode("utf-8"))
        hasher.update(node_manifest.read_bytes())
    # The seeder also stamps the artifact README onto the NODE# item (R7) and
    # reads each version's release record (R2) — both are catalog inputs, so an
    # edit to either must re-run it as a manifest edit does.
    # retired.json (extensions/nodes/retired.yaml) too: retiring a version changes
    # no manifest, and without it in the hash the seeder would never mark it.
    # Localized text: each version's locales/<locale>.json and the
    # node root's README.<locale>.md are read by the seeder too.
    for extra in sorted(
        [
            *source_dir.glob("*/README.md"),
            *source_dir.glob("*/README.*.md"),
            *source_dir.glob("*/*/release.json"),
            *source_dir.glob("*/*/locales/*.json"),
            *source_dir.glob("retired.json"),
        ]
    ):
        hasher.update(str(extra.relative_to(source_dir)).encode("utf-8"))
        hasher.update(extra.read_bytes())
    # Presets are seeded by the same custom resource, so their manifests
    # are catalog inputs too — a new or version-bumped preset with no
    # node-manifest edit previously never re-ran the seeder and the
    # registry silently served the stale preset set.
    for preset_manifest in sorted(source_dir.glob("*/*/presets/*.json")):
        hasher.update(str(preset_manifest.relative_to(source_dir)).encode("utf-8"))
        hasher.update(preset_manifest.read_bytes())
    # Blocks are seeded by the same custom resource — a new or edited block
    # with no node edit must re-run it too.
    if blocks_dir.is_dir():
        for block_input in sorted(
            [
                *blocks_dir.glob("*/*/block-manifest.json"),
                *blocks_dir.glob("*/*/release.json"),
                *blocks_dir.glob("*/*/locales/*.json"),
            ]
        ):
            hasher.update(f"blocks/{block_input.relative_to(blocks_dir)}".encode())
            hasher.update(block_input.read_bytes())
    return hasher.hexdigest()[:12]


@dataclass
class NodesServiceStackProps:
    """Properties for NodesServiceStack.

    All cross-stack values are looked up from SSM at synth/deploy time.
    No direct references to other stacks.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


def _stage_release_json(nodes_root: Path) -> int:
    """Write ``release.json`` beside every ``release.yaml`` under ``nodes_root``.

    Dates become ISO strings so the seeder can hand the dict straight to
    ``shared_utilities.release.parse_release_record``.
    """
    import json

    import yaml  # type: ignore[import-untyped]

    # release.json is git-ignored, so removing a version's release.yaml (or the whole
    # version in git) leaves yesterday's JSON behind; it must not outlive its source.
    for orphan in sorted(nodes_root.glob("*/*/release.json")):
        if not orphan.with_suffix(".yaml").is_file():
            orphan.unlink()

    written = 0
    for release_yaml in sorted(nodes_root.glob("*/*/release.yaml")):
        data = yaml.safe_load(release_yaml.read_text(encoding="utf-8")) or {}
        target = release_yaml.with_suffix(".json")
        text = (
            json.dumps(json.loads(json.dumps(data, default=str)), indent=2, sort_keys=True) + "\n"
        )
        if not target.is_file() or target.read_text(encoding="utf-8") != text:
            target.write_text(text, encoding="utf-8")
        written += 1
    return written


def _stage_retired_json(nodes_root: Path) -> bool:
    """Write ``retired.json`` beside ``retired.yaml`` (the seeder reads JSON only).

    Derived and git-ignored like ``release.json``; removed when the YAML is gone so a
    deleted retirement list cannot outlive its source.
    """
    import json

    import yaml  # type: ignore[import-untyped]

    source = nodes_root / "retired.yaml"
    target = nodes_root / "retired.json"
    if not source.is_file():
        target.unlink(missing_ok=True)
        return False
    data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    text = json.dumps(json.loads(json.dumps(data, default=str)), indent=2, sort_keys=True) + "\n"
    if not target.is_file() or target.read_text(encoding="utf-8") != text:
        target.write_text(text, encoding="utf-8")
    return True


class NodesServiceStack(Stack):
    """Nodes Service stack — owns /nodes API resource and nodes DynamoDB table.

    Fully self-contained. Looks up shared resources from SSM Parameter Store.
    Delegates resource creation to the NodesService construct.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NodesServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- Service-owned resources ---
        self._nodes_table = self._create_nodes_table()
        self._content_bucket, self._content_deployment = self._create_content_bucket()

        # --- SSM lookups ---
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(props.resource_prefix, props.environment),
        )

        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment),
        )

        nodes_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix, props.environment, OsConst.CATEGORY_NODES
            ),
        )
        nodes_os_role = import_same_account_role(self, "NodesOsRole", nodes_os_role_arn)

        nodes_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="nodes",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # --- VPC + Lambda SG for OpenSearch connectivity ---
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(props.resource_prefix, props.environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment)
        )
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)

        event_bus_arn = (
            f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
        )

        # --- Resolve resource prefix from config ---
        _cm = ConfigManager(project_root=Path(__file__).parent.parent)
        _cfg = _cm.get_config(props.environment)
        _rp = _cfg.deployment.resource_prefix

        # DLQ observability wiring for the preset search indexer. Resolved from SSM
        # (not a cross-stack ref) so CoreStack does not become a build-time
        # dependency of this stack — the same reasoning every other service stack
        # applies. The alarm says a queue is stuck; the escalator preserves what
        # landed in it. They travel as a pair.
        self._observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # --- Nodes Service construct ---
        self._service = NodesService(
            self,
            "NodesService",
            props=NodesServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                nodes_table=self._nodes_table,
                nodes_table_name=self._nodes_table.table_name,
                opensearch_endpoint=opensearch_endpoint,
                nodes_domain_layer=nodes_domain_layer,
                opensearch_layer=opensearch_layer,
                nodes_os_role=nodes_os_role,
                event_bus_arn=event_bus_arn,
                content_bucket=self._content_bucket,
                content_prefix=NodesConst.CONTENT_PREFIX,
                vpc=vpc,
                lambda_sg=lambda_sg,
                removal_policy=props.removal_policy,
                content_hash=self._content_hash,
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        )
        # Seeder must wait for node manifests to land in S3
        self._service.seeder_cr.node.add_dependency(self._content_deployment)

        # --- API Gateway deployment ---
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="NodesServiceStack",
            depends_on=[self._service],
        )

        self._create_outputs()

    # -----------------------------------------------------------------
    # Service-owned resources
    # -----------------------------------------------------------------

    def _create_nodes_table(self) -> dynamodb.ITable:
        """Create the Nodes DynamoDB table (PK/SK, on-demand billing, streamed).

        STREAMS are on so ``workers/nodes_search_indexer`` can project ``PRESET#``
        pointer rows into the ``nodes-presets`` OpenSearch index. The alternative was
        indexing inline in the preset API routes, which couples a user's "save as
        preset" to OpenSearch availability and fails either by erroring after the
        preset is already saved, or by succeeding with the preset invisible in the
        library. A stream makes search a retried projection with DynamoDB as the
        source of truth.

        ``NEW_AND_OLD_IMAGES`` rather than ``NEW_IMAGE``: the old image is what lets a
        future consumer tell a soft delete (``deleted`` flipped) from an ordinary
        edit without re-reading the table.

        DEPLOY NOTE: this table already holds live TENANT presets, which — unlike
        system presets — are NOT reproducible by re-seeding. Enabling a stream is
        expected to be an in-place update, but read `cdk diff` and confirm no
        replacement before deploying this.
        """
        table_construct = DynamoDBTable(
            self,
            "NodesTable",
            props=DynamoDBTableProps(
                table_name=NodesConst.NODES_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                removal_policy=self._props.removal_policy,
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                ssm_path_prefix=(f"/{self._props.resource_prefix}/{self._props.environment}/nodes"),
            ),
        )
        return table_construct.table

    def _create_content_deployment_role(self, bucket: s3.IBucket) -> iam.IRole:
        """The BucketDeployment handler's role, held to the ``nodes-content/`` prefix.

        CDK's default grants the handler read and write on the whole destination bucket.
        On the shared artifacts bucket that would let a manifest deploy touch layers,
        connectors and node Lambda bundles, so the role is built here and handed over
        immutable: CDK's whole-bucket grant then has no role to attach to.
        """
        role = iam.Role(
            self,
            "ContentDeploymentRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        # The tagging aspect skips a role it cannot reach through the function (this one is
        # handed to the handler as an immutable import), and the default role it replaces
        # was tagged like every other Lambda role.
        role.node.default_child.tags.set_tag(SERVICE_CALLER_TAG, "true")
        prefix = ArtifactsBucket.NODES_CONTENT_PREFIX
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject*", "s3:PutObject", "s3:DeleteObject*", "s3:Abort*"],
                resources=[bucket.arn_for_objects(f"{prefix}*")],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": [f"{prefix}*"]}},
            )
        )
        self._content_deployment_role = role
        return iam.Role.from_role_arn(
            self, "ContentDeploymentRoleImport", role.role_arn, mutable=False
        )

    def _content_source(self, construct_id: str, path: str, **asset_options) -> s3_deploy.ISource:
        """A deployment source whose asset the (immutable) handler role can still read."""
        asset = s3_assets.Asset(self, construct_id, path=path, **asset_options)
        asset.grant_read(self._content_deployment_role)
        return s3_deploy.Source.bucket(asset.bucket, asset.s3_object_key)

    def _create_content_bucket(self) -> tuple[s3.IBucket, s3_deploy.BucketDeployment]:
        """Upload ``extensions/nodes/`` and ``extensions/blocks/`` under ``nodes-content/``.

        The bucket is the shared ``artifacts`` bucket (CoreStack), found by name. Every
        deployment prunes, so each one's ``destination_key_prefix`` must stay strictly
        under ``nodes-content/``: a prune deletes whatever else sits under its prefix.

        Returns:
            Tuple of (bucket, deployment) so callers can add dependencies
            on the deployment.
        """
        bucket = ArtifactsBucketConstruct.from_name(
            self,
            "ArtifactsBucket",
            self._props.environment,
            self._props.resource_prefix,
        )
        deployment_role = self._create_content_deployment_role(bucket)

        # Upload `extensions/nodes/` -> `nodes-content/nodes/` in the bucket. Source path
        # is resolved relative to the repo root (stacks/ -> infra/ -> repo).
        repo_root = Path(__file__).resolve().parents[2]
        source_dir = repo_root / "extensions" / "nodes"
        # The seeder Lambda reads JSON only (no yaml in its runtime), so each
        # version's release.yaml (R2) is converted to release.json at synth, in
        # place next to it. The .json is derived and git-ignored; the .yaml is the
        # declaration.
        _stage_release_json(source_dir)
        # Retired node versions (extensions/nodes/retired.yaml), same JSON staging.
        _stage_retired_json(source_dir)
        # Blocks (saved subgraphs, `extensions/blocks/`) ship under their own
        # prefix and are seeded by the same custom resource after every node.
        blocks_dir = repo_root / "extensions" / "blocks"
        if blocks_dir.is_dir():
            _stage_release_json(blocks_dir)

        # The seeder only reads `node-manifest.json` definitions from this
        # bucket (see backend/src/nodes/workers/seed_catalog) and resolves the
        # runtime artifact (handler.zip) from SSM/CodeBuild — it never needs a
        # node's `node_modules` or build cruft. Excluding them keeps the
        # deployment to a handful of files per node; without this a node that
        # commits `node_modules` (e.g. thousands of @aws-sdk/* files) fans the
        # sync out to thousands of objects and the default 128 MB
        # BucketDeployment Lambda OOMs/times out, so CloudFormation never
        # receives a custom-resource response.
        deployment = s3_deploy.BucketDeployment(
            self,
            "NodesContentDeployment",
            sources=[
                self._content_source(
                    "NodesContentAsset",
                    str(source_dir),
                    exclude=[
                        "**/node_modules",
                        "**/node_modules/**",
                        "**/__pycache__",
                        "**/__pycache__/**",
                        "**/*.pyc",
                        "**/*.tsbuildinfo",
                        "**/_smoke.mjs",
                    ],
                )
            ],
            destination_bucket=bucket,
            destination_key_prefix=NodesConst.CONTENT_PREFIX.rstrip("/"),
            role=deployment_role,
            prune=True,
            # True, so the handler never runs `s3 rm` on a destination it no longer
            # writes to. With False, an update that moves the destination removes the
            # old one first, using this role. The content moved here from the stack's
            # former own bucket, which this role cannot list, so that removal failed
            # the update and then its rollback. The former bucket empties itself when
            # the stack drops it, and `prune` still removes stale files under the
            # current prefix on every sync. When this stack is deleted the files stay
            # under `nodes-content/` until the artifacts bucket, which is deleted with
            # its objects, goes with CoreStack.
            retain_on_delete=True,
            # Headroom over the 128 MB default so larger node sets sync
            # reliably (defense-in-depth alongside the excludes above).
            memory_limit=512,
        )
        # The handler role is imported immutable, so CDK does not order the deployment
        # after the role's policy; without this edge the sync can start before it attaches.
        deployment.node.add_dependency(self._content_deployment_role)

        if blocks_dir.is_dir():
            blocks_deployment = s3_deploy.BucketDeployment(
                self,
                "BlocksContentDeployment",
                sources=[self._content_source("BlocksContentAsset", str(blocks_dir))],
                destination_bucket=bucket,
                destination_key_prefix=NodesConst.BLOCKS_PREFIX.rstrip("/"),
                role=deployment_role,
                prune=True,
                # See the nodes deployment above.
                retain_on_delete=True,
            )
            blocks_deployment.node.add_dependency(self._content_deployment_role)

        # Compute a content hash so the seeder custom resource re-runs
        # whenever the catalog inputs change. It covers the build manifest
        # (new versions added → CodeBuild writes new SSM params) AND every
        # per-node ``node-manifest.json`` — a field edit in a node manifest
        # (e.g. its compute block) previously never triggered a reseed, so the
        # catalog silently served stale definitions.
        self._content_hash = catalog_content_hash(source_dir, blocks_dir)

        return bucket, deployment

    # -----------------------------------------------------------------
    # Outputs
    # -----------------------------------------------------------------

    def _create_outputs(self) -> None:
        CfnOutput(
            self,
            "NodesTableName",
            value=self._nodes_table.table_name,
            description="Nodes DynamoDB table name",
        )
        if self._service.api_fn:
            CfnOutput(
                self,
                "NodesApiFunctionArn",
                value=self._service.api_fn.function.function_arn,
                description="Nodes API Lambda function ARN",
            )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def nodes_table(self) -> dynamodb.ITable:
        """The Nodes DynamoDB table."""
        return self._nodes_table

    @property
    def nodes_api(self) -> ApiLambdaConstruct:
        """The Nodes API Lambda construct."""
        return self._service.api_fn
