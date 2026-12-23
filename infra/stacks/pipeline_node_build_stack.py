"""Pipeline-node CodeBuild Stack for Media Lake.

Hosts the single :class:`~constructs.content.pipeline_node_build.PipelineNodeBuild`
construct and its :class:`~constructs.edge.codebuild_trigger.CodeBuildTriggerConstruct`
so every ``cdk deploy --all`` produces per-node ``handler.zip`` artifacts plus
the five SSM parameters per node version required by the ``NodeCatalogSeeder``
custom resource in :mod:`stacks.nodes_service_stack`.

Stack ordering (enforced in ``infra/app.py``)::

    LayerBuildStack → PipelineNodeBuildStack → NodesServiceStack

The trigger's ``source_hash`` argument is wired to the asset hash of the
repo bundle, so CloudFormation re-runs the build whenever the source
content changes.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames, SSMPaths
from constructs._cdk import Construct
from constructs.content.pipeline_node_build import (
    PipelineNodeBuild,
    PipelineNodeBuildProps,
)
from constructs.content.pipeline_node_image_build import (
    PipelineNodeImageBuild,
    PipelineNodeImageBuildProps,
    load_image_registry,
)
from constructs.content.pipeline_trigger_build import (
    PipelineTriggerBuild,
    PipelineTriggerBuildProps,
)
from constructs.edge.codebuild_trigger import (
    ASYNC_WAIT_MAX_MINUTES,
    CodeBuildTriggerConstruct,
    CodeBuildTriggerProps,
)

#: Node-manifest ``build.architecture`` -> Docker platform, mirroring the buildspec.
_NODE_ARCHITECTURE_PLATFORMS = {"arm64": "linux/arm64", "x86_64": "linux/amd64"}


def load_node_registry() -> ModuleType:
    """Import ``layers/build_config/node_registry.py`` from this checkout.

    Same loading rule as :func:`load_image_registry`: ``layers/build_config`` is
    not on the CDK app's import path, so the module is loaded by file path.
    """
    build_config = Path(__file__).resolve().parents[2] / "layers" / "build_config"
    path = build_config / "node_registry.py"
    spec = importlib.util.spec_from_file_location("_medialake_node_registry", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a missing file is a repo bug
        raise FileNotFoundError(path)
    module = importlib.util.module_from_spec(spec)
    # Registered before executing (dataclass field types resolve via sys.modules),
    # and the registry's sibling ``node_runtimes`` must be importable by name —
    # the buildspec runs it with ``layers/build_config`` as the CWD.
    sys.modules[spec.name] = module
    added = str(build_config) not in sys.path
    if added:
        sys.path.insert(0, str(build_config))
    try:
        spec.loader.exec_module(module)
    finally:
        if added:
            sys.path.remove(str(build_config))
    return module


@dataclass
class PipelineNodeBuildStackProps:
    """Properties for :class:`PipelineNodeBuildStack`.

    Attributes:
        environment: Deployment environment (``dev``, ``staging``, ``prod``).
        resource_prefix: Short resource prefix (e.g. ``"ml2"``).
        removal_policy: Applied to stack-level resources. Defaults to
            ``RemovalPolicy.RETAIN`` so redeploys never delete in-flight
            build artifacts.
        repo_root_path: Path (relative to ``cdk.json``) used when bundling
            the repo source asset. Defaults to ``"."``.
        build_timeout_minutes: CodeBuild project timeout for the ZIP node build.
            Defaults to 50 — well under
            :data:`constructs.edge.codebuild_trigger.ASYNC_WAIT_MAX_MINUTES` (60), so a
            stuck build fails as a BUILD timeout with its log intact rather than as
            a deploy-time wait timeout, which reports nothing useful about why.

            It was 30 while the trigger polled synchronously, where it was only a
            margin: the trigger gave up at Lambda's 15-minute ceiling long before
            the project did, so a cold build was killed with half its budget
            unspent. The trigger now waits asynchronously, so this is the real
            constraint.

            30 was also crossed in practice, which is why the number is generous
            rather than merely legal: a cold the test-deployment deploy ran the BUILD phase alone
            for 1700 s (28 min) and the surrounding phases pushed the total past the
            limit, ending ``TIMED_OUT`` and rolling the stack back. The project
            pip-installs and packages every buildable node version (derived from the
            manifests),
            so its duration grows with the node count — a threshold crossed by ADDING
            nodes, not a flake, and one that will keep being crossed as the catalog
            grows.

            **50, not 55, on purpose.** This branch had raised it to 55 independently;
            ``tests/stacks/test_pipeline_node_image_build_async_wait.py`` asserts all
            THREE builds share one timeout (``timeouts.count(50) == 3``), so the zip
            node build tracks the two image builds rather than sitting alone five
            minutes higher. Raising it again means moving that assertion with it, on
            evidence.
        image_build_timeout_minutes: CodeBuild timeout for the CONTAINER-IMAGE
            builds (both platforms). Higher than the zip build's because those
            projects run a cold, uncached ``docker build`` per base image and per
            container node, sequentially — and the two platform projects run
            concurrently, contending for the same ECR pushes and SSM writes. Kept
            under :data:`constructs.edge.codebuild_trigger.ASYNC_WAIT_MAX_MINUTES`
            so a build's own timeout — not the deploy-time waiter — is what fails
            a genuinely stuck build. Defaults to 50.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.RETAIN
    repo_root_path: str = "."
    build_timeout_minutes: int = 50
    image_build_timeout_minutes: int = 50


class PipelineNodeBuildStack(Stack):
    """Stack wrapping the pipeline-node CodeBuild project and its trigger.

    The stack:

    1. Resolves the runtime-data S3 bucket name from SSM (published by
       ``DataPlaneStack`` via
       :meth:`constants.SSMPaths.runtime_data_bucket_name`).
    2. Bundles the repository root as an :class:`aws_s3_assets.Asset`,
       scoped to the exclude list on
       :attr:`PipelineNodeBuild._DEFAULT_ASSET_EXCLUDES`.
    3. Instantiates the :class:`PipelineNodeBuild` CodeBuild project.
    4. Instantiates a :class:`CodeBuildTriggerConstruct` with
       ``source_hash`` tied to the asset hash, so CloudFormation
       re-triggers the build whenever source content changes.
    5. Emits a ``PipelineNodeBuildProjectName`` :class:`CfnOutput` for
       operator verification.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineNodeBuildStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if props is None:
            raise ValueError("PipelineNodeBuildStackProps is required")
        self._props = props

        # 1. Resolve the runtime-data bucket name from SSM and import it.
        artifact_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment),
        )
        artifact_bucket = s3.Bucket.from_bucket_name(self, "ArtifactBucket", artifact_bucket_name)

        # 2. Bundle the repository root. ``exclude`` must be a list (not a
        #    tuple) because jsii serializes it as a JSON array.
        source_asset = s3_assets.Asset(
            self,
            "PipelineNodeSource",
            path=props.repo_root_path,
            exclude=list(PipelineNodeBuild._DEFAULT_ASSET_EXCLUDES),
        )

        # 3. Instantiate the pipeline-node CodeBuild project.
        self._pipeline_node_build = PipelineNodeBuild(
            self,
            "PipelineNodeBuild",
            props=PipelineNodeBuildProps(
                resource_prefix=props.resource_prefix,
                environment=props.environment,
                artifact_bucket=artifact_bucket,
                source_asset=source_asset,
                build_timeout_minutes=props.build_timeout_minutes,
            ),
        )

        # 4. Trigger the build and wait for SUCCEEDED. ``source_hash``
        #    flips the custom resource's physical ID whenever the source
        #    bundle content changes, so Update events always re-run the
        #    build.
        #
        #    Waits ASYNCHRONOUSLY via the Provider framework. A synchronous trigger polls
        #    inside one Lambda invocation, so Lambda's 900 s becomes a ceiling on the BUILD,
        #    and the construct's own instruction was to "switch this one over the first time
        #    it times out rather than raising timeout_minutes, which cannot go above 15".
        #
        #    That happened independently on both sides of this merge, in both directions,
        #    which is worth keeping because the two failures look nothing alike:
        #
        #      * WARM account, catalog merely grown: the zip build reached 15m04s and the
        #        synchronous waiter gave up 23 seconds short, rolling the stack back over a
        #        build that then SUCCEEDED. The worst shape of the failure — the artifacts
        #        are fine and only the stack is broken. 15 minutes was a measurement, not a
        #        property.
        #      * COLD account (test deployment, virgin, nothing cached): the trigger died at 15
        #        minutes having reached node 17 of 126, ~51 s/node, most of it `npm install`
        #        and `pip install`. It also rolled back every stack downstream —
        #        Audio/Onnx/Agents — since they consume what it publishes.
        #
        #    The waiter is bounded by the framework's state machine instead, and
        #    ASYNC_WAIT_MAX_MINUTES = 60 is a HARD ceiling: the framework caps
        #    ``total_timeout`` at one hour and raises at synth if asked for more. So this
        #    does NOT make a cold 126-node build fit in one deploy, and nothing available
        #    here would.
        #
        #    What makes a cold account converge is the buildspec's per-node caching: each
        #    node's zip is uploaded and its SSM keys written INSIDE the loop, immediately,
        #    so every node finished before a timeout stays cached and is skipped next time.
        #    Verified rather than assumed — after the dev environment rollback, 15 handler.zip
        #    artifacts and ~195 SSM parameters were still present, because the BUILD wrote
        #    them, not CloudFormation. A cold account therefore converges in a few deploys
        #    instead of never, and a warm account finishes well inside the hour.
        #
        #    The project's own timeout stays BELOW the waiter (55 < 60) so a genuinely
        #    stuck build fails as a BUILD timeout, with its log, rather than as a
        #    deploy-time wait timeout that reports nothing about why. It was 30, which
        #    preserved that ordering too but left a cold build killed with half its budget
        #    unspent; 55 keeps the diagnostic property and gives the cold case most of the
        #    hour, at the cost of a hung build taking longer to declare itself.
        self._trigger = CodeBuildTriggerConstruct(
            self,
            "PipelineNodeBuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=self._pipeline_node_build.project.project_name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES,
                source_hash=source_asset.asset_hash,
            ),
        )

        # 5. Output the CodeBuild project name for operator lookup
        #    (used by bugfix verification task 7.3).
        CfnOutput(
            self,
            "PipelineNodeBuildProjectName",
            value=self._pipeline_node_build.project.project_name,
            description=(
                "CodeBuild project name for the pipeline-node builds. "
                "Use with `aws codebuild list-builds-for-project --project-name` "
                "to verify the most recent build succeeded."
            ),
        )

        # 6. Shared pipeline-trigger Lambda artifact build. Reuses the same
        #    repo source bundle + artifact bucket. Without this the Deploy
        #    Worker can't resolve the trigger artifact from SSM, so per-pipeline
        #    trigger Lambdas are never created and deployed pipelines never
        #    execute on their EventBridge trigger.
        self._pipeline_trigger_build = PipelineTriggerBuild(
            self,
            "PipelineTriggerBuild",
            props=PipelineTriggerBuildProps(
                resource_prefix=props.resource_prefix,
                environment=props.environment,
                artifact_bucket=artifact_bucket,
                source_asset=source_asset,
                # 30, not 15: the trigger below now waits asynchronously, so the
                # build is no longer capped at Lambda's 900s and can use a real
                # cold-build margin under the ASYNC_WAIT_MAX_MINUTES (60) waiter.
                build_timeout_minutes=30,
            ),
        )
        self._trigger_build_trigger = CodeBuildTriggerConstruct(
            self,
            "PipelineTriggerBuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=self._pipeline_trigger_build.project.project_name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                # Asynchronous for the same reason as PipelineNodeBuildTrigger: a
                # cold-account pip build exceeds the synchronous 15-minute ceiling.
                wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES,
                source_hash=source_asset.asset_hash,
            ),
        )
        CfnOutput(
            self,
            "PipelineTriggerBuildProjectName",
            value=self._pipeline_trigger_build.project.project_name,
            description=(
                "CodeBuild project name for the shared pipeline-trigger Lambda artifact build."
            ),
        )

        # ------------------------------------------------------------------
        # 7. Container-image node build (Docker → ECR) for packaging=container
        #    nodes (e.g. office-to-pdf, 3d-thumbnail). Shares the same repo
        #    source bundle as the zip build so a single asset hash re-triggers
        #    both. Nothing is built locally — CodeBuild pushes ARM64 images to a
        #    shared ECR repository, semantically versioned like the zip nodes.
        # ------------------------------------------------------------------
        # The image content is fully reproducible — CodeBuild rebuilds and
        # repushes every node image on each deploy — so retaining this repo buys
        # nothing outside production and actively harms dev/uat: a retained repo
        # (RETAIN + no empty-on-delete, which is the stack default) survives a
        # stack delete and then blocks the NEXT create with "Repository ...
        # already exists", and an interrupted/rolled-back deploy leaves exactly
        # that orphan. So the repo's lifecycle is decided HERE from the
        # environment, independently of the stack-level ``removal_policy`` (which
        # stays RETAIN to protect genuinely stateful build artifacts): production
        # retains; everywhere else the repo is destroyed and emptied with the
        # stack so recreation is always clean.
        repo_is_production = props.environment in ("prod", "production")
        repo_removal_policy = RemovalPolicy.RETAIN if repo_is_production else RemovalPolicy.DESTROY
        self._image_repository = ecr.Repository(
            self,
            "PipelineNodeImageRepo",
            repository_name=ResourceNames.ecr_repository_name(
                "pipeline-nodes", props.environment, props.resource_prefix
            ),
            image_scan_on_push=True,
            removal_policy=repo_removal_policy,
            empty_on_delete=repo_removal_policy == RemovalPolicy.DESTROY,
        )
        # Allow the Lambda service to pull node images for this deployment's
        # functions: the per-pipeline image functions the deploy worker makes
        # at runtime ({prefix}-{env}-pipe-*) and the CDK-owned image functions
        # (ONNX inference, audio, intent router). Scoping to pipe-* alone broke
        # the CDK-owned ones as soon as a deploy rewrote this policy and dropped
        # the statement Lambda had added for them (dev, 2026-11-08).
        self._image_repository.add_to_resource_policy(
            iam.PolicyStatement(
                sid="LambdaEcrImageRetrieval",
                principals=[iam.ServicePrincipal("lambda.amazonaws.com")],
                actions=[
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                ],
                conditions={
                    "StringLike": {
                        "aws:sourceArn": (
                            f"arn:aws:lambda:{self.region}:{self.account}:function:"
                            f"{props.resource_prefix}-{props.environment}-*"
                        )
                    }
                },
            )
        )

        self._pipeline_node_image_build = PipelineNodeImageBuild(
            self,
            "PipelineNodeImageBuild",
            props=PipelineNodeImageBuildProps(
                resource_prefix=props.resource_prefix,
                environment=props.environment,
                repository=self._image_repository,
                source_asset=source_asset,
                build_timeout_minutes=props.image_build_timeout_minutes,
                repo_root_path=props.repo_root_path,
            ),
        )
        # The image triggers wait ASYNCHRONOUSLY, unlike every other trigger in the
        # repo. A synchronous trigger polls inside one Lambda invocation, so Lambda's
        # 900 s is a ceiling on the BUILD — and these projects run an uncached
        # `docker build` for each base image and each container node in sequence, with
        # the arm64 and amd64 projects running concurrently against the same ECR repo.
        # The x86 trigger failed exactly there: "Timed out waiting for build …; last
        # known status IN_PROGRESS", rolling back the stack while the build went on to
        # finish. The waiter is bounded by the framework's state machine instead, and is
        # set ABOVE each project's own timeout so a stuck build fails as a build timeout
        # rather than as a deploy-time wait timeout.
        self._image_build_trigger = CodeBuildTriggerConstruct(
            self,
            "PipelineNodeImageBuildTrigger",
            props=CodeBuildTriggerProps(
                project_name=self._pipeline_node_image_build.project.project_name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES,
                source_hash=source_asset.asset_hash,
                # Read back after the build: a SUCCEEDED build that left an image-uri
                # on its seed would let a consumer create from the placeholder.
                postcondition_parameters=self._pipeline_node_image_build.published_parameter_names,
            ),
        )
        # Seed first, then build. Both the placeholder parameters and this trigger live in
        # this stack with no natural data dependency, so without these edges CloudFormation
        # may create the placeholders AFTER the build published the real digests — leaving
        # every parameter stranded on its placeholder, permanently, because neither side
        # changes again on a later deploy. A consumer reading these at deploy time would
        # create from a placeholder digest.
        for placeholder in self._pipeline_node_image_build.placeholder_parameters:
            self._image_build_trigger.node.add_dependency(placeholder)

        # ── x86 sibling (audio-intelligence OI-6) ──────────────────────────
        # Created only when the image manifest actually declares an amd64 image.
        # An always-on second project would be a CodeBuild project, a trigger
        # custom resource and a deploy-time build that every existing deployment
        # pays for to produce nothing.
        #
        # It shares the buildspec, the source asset and the ECR repository with
        # the arm64 project; `TARGET_PLATFORM` is what makes them build disjoint
        # sets. Note the ordering consequence: the two run CONCURRENTLY, so an
        # amd64 image must not declare an arm64 `base_image` (or vice versa) — the
        # buildspec refuses a cross-platform base rather than resolving one from
        # the other project's in-flight output.
        self._x86_image_build = None
        self._x86_image_build_trigger = None
        if self._manifest_declares_platform(props.repo_root_path, "linux/amd64"):
            self._x86_image_build = PipelineNodeImageBuild(
                self,
                "PipelineNodeImageBuildX86",
                props=PipelineNodeImageBuildProps(
                    resource_prefix=props.resource_prefix,
                    environment=props.environment,
                    repository=self._image_repository,
                    source_asset=source_asset,
                    build_timeout_minutes=props.image_build_timeout_minutes,
                    target_platform="linux/amd64",
                    repo_root_path=props.repo_root_path,
                    # The arm64 project already seeded a placeholder for every
                    # manifest image, amd64 entries included — the paths carry no
                    # platform. Seeding again here would declare the same
                    # parameter_name twice in this stack and fail the deployment.
                    seed_placeholders=False,
                ),
            )
            self._x86_image_build_trigger = CodeBuildTriggerConstruct(
                self,
                "PipelineNodeImageBuildX86Trigger",
                props=CodeBuildTriggerProps(
                    project_name=self._x86_image_build.project.project_name,
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    # Asynchronous for the same reason as the arm64 trigger, and more
                    # acutely: this is the trigger that timed out at 15 minutes on
                    # a test deployment while its build was still healthy.
                    wait_timeout_minutes=ASYNC_WAIT_MAX_MINUTES,
                    source_hash=source_asset.asset_hash,
                    postcondition_parameters=self._x86_image_build.published_parameter_names,
                ),
            )
            # Same ordering requirement as the arm64 trigger, and for the same
            # reason: this build publishes real digests over the placeholders, so
            # it must not start before they exist or CloudFormation can seed them
            # afterwards and strand the parameter on the placeholder forever.
            for placeholder in self._pipeline_node_image_build.placeholder_parameters:
                self._x86_image_build_trigger.node.add_dependency(placeholder)

        # Publish the repo URI + ARN so the Pipelines deploy worker (a separate
        # stack) can resolve the repo for IAM grants / image-exists preflight
        # without a cross-stack dependency (SSM is the sanctioned channel).
        ssm.StringParameter(
            self,
            "PipelineNodeImageRepoUriParam",
            parameter_name=SSMPaths.pipeline_node_image_repository_uri(
                props.resource_prefix, props.environment
            ),
            string_value=self._image_repository.repository_uri,
        )
        ssm.StringParameter(
            self,
            "PipelineNodeImageRepoArnParam",
            parameter_name=SSMPaths.pipeline_node_image_repository_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._image_repository.repository_arn,
        )
        CfnOutput(
            self,
            "PipelineNodeImageBuildProjectName",
            value=self._pipeline_node_image_build.project.project_name,
            description=(
                "CodeBuild project name for the container-packaged pipeline node "
                "image builds (Docker → ECR)."
            ),
        )
        if self._x86_image_build is not None:
            CfnOutput(
                self,
                "PipelineNodeImageBuildX86ProjectName",
                value=self._x86_image_build.project.project_name,
                description=(
                    "CodeBuild project name for the x86_64 shared-image builds "
                    "(SageMaker Serverless and amd64-only GPU serving images)."
                ),
            )

    # ------------------------------------------------------------------
    # Synth-time manifest inspection
    # ------------------------------------------------------------------
    @staticmethod
    def _manifest_declares_platform(repo_root_path: str, platform: str) -> bool:
        """Whether any shared image (``extensions/images/<id>/<version>/image-manifest.json``,
        including a ``build.variants`` entry) builds for ``platform``.

        Derived at SYNTH, from the same repo tree the source asset is bundled from,
        so the x86 project exists exactly when there is amd64 work for it. The
        alternative — always creating it — makes every deployment pay for a second
        privileged CodeBuild project and a deploy-time build that produces nothing.

        A tree with no ``extensions/images/`` answers ``False``: no shared images at
        all is a legitimate state (the arm64 project already handles it by building
        node images only). A tree whose manifests do not derive raises — the same
        rule would fail the build later, with less context.

        Container NODES answer too: a node manifest whose ``build.architecture`` is
        ``x86_64`` (red-raw-mezzanine wraps REDline, which RED ships x86-64 only)
        needs the amd64 project even when no shared image does.
        """
        root = Path(repo_root_path)
        registry = load_image_registry()
        if any(e.platform == platform for e in registry.derive_image_entries(root)):
            return True
        node_registry = load_node_registry()
        return any(
            e.packaging == "container"
            and _NODE_ARCHITECTURE_PLATFORMS.get(e.architecture or "arm64") == platform
            for e in node_registry.derive_build_entries(root)
        )

    # ------------------------------------------------------------------
    # Public accessors
    # ------------------------------------------------------------------
    @property
    def image_repository(self) -> ecr.Repository:
        """Return the shared ECR repository holding container-node images."""
        return self._image_repository

    @property
    def pipeline_node_build(self) -> PipelineNodeBuild:
        """Return the underlying :class:`PipelineNodeBuild` construct."""
        return self._pipeline_node_build

    @property
    def trigger(self) -> CodeBuildTriggerConstruct:
        """Return the :class:`CodeBuildTriggerConstruct` that re-runs the build."""
        return self._trigger

    @property
    def x86_image_build(self) -> PipelineNodeImageBuild | None:
        """The x86_64 image-build project, or ``None`` when nothing needs it."""
        return self._x86_image_build

    @property
    def image_build(self) -> PipelineNodeImageBuild:
        """The arm64 (default) image-build project.

        Also the one that seeds the placeholder parameters for EVERY manifest image,
        both platforms — see ``PipelineNodeImageBuildProps.seed_placeholders``.
        """
        return self._pipeline_node_image_build
