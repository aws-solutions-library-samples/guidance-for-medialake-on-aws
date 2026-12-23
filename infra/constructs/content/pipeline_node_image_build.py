"""CDK construct for the pipeline-node CONTAINER-IMAGE build project.

Creates a privileged CodeBuild project that:

- Derives the build set from the node manifests (``node_registry.py --emit``).
- For every entry whose ``packaging`` is ``"container"``, runs
  ``docker build --platform linux/arm64`` against the node's build context and
  pushes the image to the shared pipeline-nodes ECR repository under a
  semantically-versioned tag (``{node_id}-{version}``) plus an immutable
  content-addressed tag (``{node_id}-{version}-{sha12}``).
- Writes the digest-pinned ``image-uri`` + ``image-digest`` + ``packaging`` +
  ``runtime`` + ``built-at`` + ``source-hash`` SSM parameters per node version
  (see :class:`infra.constants.SSMPaths.pipeline_node_image_*` helpers).

Nothing is built locally — CodeBuild is the only builder. Zip-packaged nodes are
handled by :class:`PipelineNodeBuild` and ignored here.

It also SEEDS the base-image ``image-uri`` SSM parameters that this build later
overwrites (see :meth:`PipelineNodeImageBuild.placeholder_parameters`). That is what lets a
consumer in another stack read the value at DEPLOY time and still deploy in one pass — see
:mod:`stacks.onnx_runtime_stack` for the full four-part pattern.

Multi-platform (audio-intelligence OI-6)
----------------------------------------
The project is instantiated **once per architecture**, selected by
``target_platform``, and each instance builds only what it can build natively:

* ``linux/arm64`` (the default) — every ``extensions/images/`` entry whose
  ``platform`` is arm64, plus every container NODE image. Node Lambdas are
  provisioned ``arm64``, so that is their only correct platform and the x86
  project deliberately skips them.
* ``linux/amd64`` — only the ``extensions/images/`` entries declaring
  ``"platform": "linux/amd64"``. Those exist because SageMaker **Serverless
  Inference is x86-only**, and because some GPU serving images have no arm64
  CUDA/PyTorch wheels.

Two native projects rather than one emulating the other: a PyTorch serving image
takes tens of minutes to build natively and QEMU multiplies that by roughly an
order of magnitude, so an emulated build would hit the timeout instead of
producing an image. The buildspec refuses a project whose host architecture
cannot natively produce its target, so a mis-wired ``build_image`` fails the build
with that stated rather than silently emulating.

Because the placeholder seeding above is driven by the same manifest, it covers the
amd64 entries too: an x86 serving image is read at deploy time by exactly the same
kind of consumer, so it needs its placeholder for the same reason.

Mirrors the zip :class:`PipelineNodeBuild` project and the Docker→ECR pattern in
:class:`constructs.domain.agent_image_build.AgentImageBuild`.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from aws_cdk import Duration, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm

from constants import BuildPlaceholders, CodeBuild, SSMPaths

from .._cdk import Construct
from ..compute.shared_codebuild_role import shared_codebuild_role

#: Pass 1 of the buildspec derives which BASE images to build — and therefore which
#: ``/pipeline-images/{id}/{version}/image-uri`` parameters it publishes — from the
#: per-version ``extensions/images/<id>/<version>/image-manifest.json`` files via
#: ``layers/build_config/image_registry.py``. The same derivation runs here at synth
#: so the placeholders seeded below are exactly the set the build will overwrite —
#: deriving both from one source is what stops a consumer resolving a path nothing
#: ever writes.
IMAGE_REGISTRY_MODULE = "layers/build_config/image_registry.py"


def load_image_registry() -> ModuleType:
    """Import ``layers/build_config/image_registry.py`` from this checkout.

    Loaded by path rather than by package: ``layers/build_config`` is not on the
    CDK app's import path (the buildspecs run it from the bundled source). The
    module comes from the code tree this construct lives in; the *content* tree it
    derives from is the caller's ``repo_root_path``, which a test may point at a
    fixture that has ``extensions/`` and nothing else.
    """
    path = Path(_default_repo_root()) / IMAGE_REGISTRY_MODULE
    spec = importlib.util.spec_from_file_location("_medialake_image_registry", path)
    if spec is None or spec.loader is None:  # pragma: no cover — a missing file is a repo bug
        raise FileNotFoundError(path)
    module = importlib.util.module_from_spec(spec)
    # dataclasses under ``from __future__ import annotations`` resolve their field
    # types through ``sys.modules[cls.__module__]``, so the module must be registered
    # before it executes.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: What a seeded ``image-uri`` parameter holds until the build overwrites it.
#:
#: Deliberately NOT a usable image reference. A consumer reads this at deploy time, and the
#: two candidate failure modes are very different: a plausible-looking mutable tag would
#: deploy a function against the wrong image and look like a success, whereas this fails
#: ``CreateFunction`` with the missing artifact named in the value. A loud failure that
#: says what is missing beats a silent success against something unintended.
IMAGE_URI_PLACEHOLDER_PREFIX = BuildPlaceholders.IMAGE_URI_PREFIX


def image_uri_placeholder(image_id: str, version: str) -> str:
    """The placeholder value for one base image's ``image-uri`` parameter."""
    return f"{IMAGE_URI_PLACEHOLDER_PREFIX}{image_id}@{version}"


#: CodeBuild's hard limit on ``description``. Exceeding it is rejected by the SERVICE at
#: deploy time ("Max description length is 255"), not by synth — so it surfaces as a stack
#: rollback minutes into a deployment, naming a logical id rather than the prose that grew.
MAX_PROJECT_DESCRIPTION_CHARS = 255


def _fit_description(text: str) -> str:
    """Return ``text``, refusing at SYNTH what CodeBuild would refuse at deploy.

    Raising rather than truncating: a silently clipped description is how the next person
    ends up with a sentence that stops mid-word, and the fix is to write a shorter one.
    """
    if len(text) > MAX_PROJECT_DESCRIPTION_CHARS:
        raise ValueError(
            f"CodeBuild project description is {len(text)} characters, over the service "
            f"limit of {MAX_PROJECT_DESCRIPTION_CHARS}. CodeBuild rejects this at DEPLOY "
            f"time, which rolls the stack back mid-deployment. Shorten it: {text!r}"
        )
    return text


def _default_repo_root() -> str:
    """Repo root, from this file's location (``constructs/content/`` → ``infra/`` → repo)."""
    return str(Path(__file__).resolve().parents[3])


@dataclass
class PipelineNodeImageBuildProps:
    """Properties for :class:`PipelineNodeImageBuild`.

    Attributes:
        resource_prefix: Resource prefix (e.g., "ml2"), combined with
            ``environment`` to form ``SSM_PREFIX``.
        environment: Deployment environment (``dev``, ``staging``, ``prod``).
        repository: Shared ECR repository that receives the node images.
        source_asset: Pre-built S3 asset containing the repo root (must include
            the manifest, this buildspec, the change-detection helper, and each
            container node's build context). Bundled by the caller so the image
            build and zip build share one asset (one re-trigger hash).
        build_timeout_minutes: CodeBuild project timeout in minutes.
        target_platform: Docker platform this project builds natively — one of
            ``linux/arm64`` (default) or ``linux/amd64``. Decides the CodeBuild
            image and is passed to the buildspec, which skips manifest entries
            declaring the other platform.
        repo_root_path: Repo root on disk, used to derive the shared-image build
            set (``extensions/images/<id>/<version>/image-manifest.json``) at synth
            so the seeded placeholders match the base images the build will publish. Defaults to the
            repo root derived from this module's own location. Worth passing explicitly
            when the caller already knows it (``PipelineNodeBuildStack`` does), so the
            manifest read and the bundled ``source_asset`` come from the same tree.
        seed_placeholders: Whether this instance creates the placeholder parameters.
            A placeholder is per IMAGE, not per platform, and the paths are
            platform-independent — so when two projects are instantiated for the two
            architectures, exactly ONE of them may seed. Two would declare the same
            ``parameter_name`` twice in one stack and fail the deployment. The arm64
            project seeds for both (its manifest read is not platform-filtered); the
            amd64 project passes ``False`` and orders its trigger after the arm64
            project's placeholders instead.
    """

    resource_prefix: str
    environment: str
    repository: ecr.IRepository
    source_asset: s3_assets.Asset
    build_timeout_minutes: int = 30
    target_platform: str = "linux/arm64"
    repo_root_path: str | None = None
    seed_placeholders: bool = True


class PipelineNodeImageBuild(Construct):
    """Privileged CodeBuild project that builds + pushes container-node images."""

    BUILDSPEC_PATH = "layers/build_config/buildspec-pipeline-node-images.yml"

    #: Docker platform → the CodeBuild image that builds it NATIVELY.
    #:
    #: A map rather than a boolean so an unsupported platform fails at synth with
    #: the value named. Emulation is deliberately not an option here — see the
    #: module docstring.
    _BUILD_IMAGES = {
        "linux/arm64": codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
        "linux/amd64": codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5,
    }

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineNodeImageBuildProps,
    ) -> None:
        super().__init__(scope, construct_id)

        if props.target_platform not in self._BUILD_IMAGES:
            raise ValueError(
                f"PipelineNodeImageBuild.target_platform must be one of "
                f"{sorted(self._BUILD_IMAGES)}, got {props.target_platform!r}"
            )

        self._props = props
        self._ssm_prefix = f"/{props.resource_prefix}/{props.environment}"
        self._source_asset = props.source_asset
        self._project = self._create_build_project()
        self._grant_permissions(Stack.of(self))
        self._placeholder_params: list[ssm.StringParameter] = []
        self._seed_base_image_placeholders()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------
    def _seed_base_image_placeholders(self) -> None:
        """Create the ``image-uri`` parameters pass 1 of the build overwrites.

        A consumer that reads one of these with ``value_for_string_parameter`` gets a
        deploy-time reference, and a deploy-time reference to a parameter that does not
        exist fails the CONSUMING stack — with an error about a missing SSM parameter,
        which is a long way from "the image build has never run in this account". So the
        producer seeds them: the parameter always exists, and the build's job is to make
        its value real.

        Seeded for every entry in the image manifest rather than only for the one current
        consumer (``onnx-inference``), because the set of parameters the build publishes is
        already defined there and keeping a second, shorter list here is how the two drift.

        The caller MUST order the build trigger after these — see
        :meth:`placeholder_parameters`. Skipped entirely when
        ``seed_placeholders`` is False, which is how the second (amd64) project
        avoids declaring the same parameter names as the first.
        """
        if not self._props.seed_placeholders:
            return
        for image_id, version in self._manifest_base_images():
            # Sanitised because a construct id may not contain '.' or '@'.
            safe_id = f"{image_id}-{version}".replace(".", "-").replace("@", "-")
            self._placeholder_params.append(
                ssm.StringParameter(
                    self,
                    f"BaseImageUriPlaceholder-{safe_id}",
                    parameter_name=SSMPaths.pipeline_image_uri(
                        self._props.resource_prefix,
                        self._props.environment,
                        image_id,
                        version,
                    ),
                    string_value=image_uri_placeholder(image_id, version),
                    description=(
                        f"Placeholder for the {image_id}@{version} image URI; overwritten "
                        "with the digest-pinned reference by the pipeline-node image build."
                    ),
                )
            )

    def _manifest_base_images(self) -> list[tuple[str, str]]:
        """``(image_id, version)`` for every image build the manifests derive.

        Derived from disk at synth. A tree with no ``extensions/images/`` yields an
        empty list — a deployment with no shared images is a legitimate configuration
        (the arm64 project then builds node images only). A tree whose manifests do
        not derive (unknown base, cross-platform base, duplicate id) fails synth: the
        buildspec would fail on the same rule later, with less context.
        """
        root = Path(self._props.repo_root_path or _default_repo_root())
        registry = load_image_registry()
        return [(e.image_id, e.version) for e in registry.derive_image_entries(root)]

    def _create_build_project(self) -> codebuild.Project:
        """Create the privileged CodeBuild project for this project's platform.

        Uses the Amazon Linux 2023 standard image matching ``target_platform``
        (ARM for arm64, x86 for amd64 — both ship Docker + AWS CLI) with
        ``privileged=True`` so ``docker build`` can run, producing native images
        for that architecture.
        """
        stack = Stack.of(self)
        platform = self._props.target_platform
        build_spec = codebuild.BuildSpec.from_source_filename(self.BUILDSPEC_PATH)

        source = codebuild.Source.s3(
            bucket=self._source_asset.bucket,
            path=self._source_asset.s3_object_key,
        )

        arch = platform.split("/")[-1]
        if arch == "arm64":
            scope_note = (
                "Builds arm64 shared images plus every container-packaged pipeline node "
                "derived from the node manifests."
            )
        else:
            scope_note = (
                "Builds only extensions/images entries declaring platform=linux/amd64 "
                "(SageMaker Serverless is x86-only; some GPU images lack arm64 wheels)."
            )

        description = _fit_description(
            f"{scope_note} Pushes to the shared pipeline-nodes ECR repo and writes "
            "per-node/per-image SSM parameters."
        )

        return codebuild.Project(
            self,
            "Project",
            # arm64 and x86 image builds push to the same repository with identical grants.
            role=shared_codebuild_role(
                self,
                "PipelineImageBuild",
                "Shared service role for the pipeline node container image builds",
            ),
            description=description,
            environment=codebuild.BuildEnvironment(
                build_image=self._BUILD_IMAGES[platform],
                compute_type=codebuild.ComputeType.LARGE,
                privileged=True,
            ),
            build_spec=build_spec,
            source=source,
            environment_variables={
                "ECR_REPO_URI": codebuild.BuildEnvironmentVariable(
                    value=self._props.repository.repository_uri,
                ),
                "ECR_REPO_NAME": codebuild.BuildEnvironmentVariable(
                    value=self._props.repository.repository_name,
                ),
                "SSM_PREFIX": codebuild.BuildEnvironmentVariable(
                    value=self._ssm_prefix,
                ),
                "AWS_ACCOUNT_ID": codebuild.BuildEnvironmentVariable(value=stack.account),
                # The buildspec skips manifest entries declaring another platform,
                # and refuses to run at all if the host cannot build this one
                # natively — so a mis-wired build_image is a failed build with the
                # reason stated, not a slow emulated one.
                "TARGET_PLATFORM": codebuild.BuildEnvironmentVariable(value=platform),
                # Runs alongside ~30 parallel deploy-time builds that all
                # write SSM at the same time — retry throttled AWS CLI calls
                # with adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            timeout=Duration.minutes(self._props.build_timeout_minutes),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    enabled=True,
                    log_group=logs.LogGroup(
                        self,
                        "BuildLogs",
                        retention=logs.RetentionDays.ONE_MONTH,
                    ),
                ),
            ),
        )

    def _grant_permissions(self, stack: Stack) -> None:
        """Grant the build role ECR push, ECR auth, SSM, and KMS permissions."""
        self._source_asset.grant_read(self._project)

        # Push/pull images to the shared node ECR repository.
        self._props.repository.grant_pull_push(self._project)
        # The buildspec resolves the pushed image's digest via
        # ``aws ecr describe-images`` (grant_pull_push does not include it).
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="EcrDescribeImages",
                actions=["ecr:DescribeImages"],
                resources=[self._props.repository.repository_arn],
            )
        )
        # GetAuthorizationToken is account-wide (not resource-scoped).
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="EcrAuthToken",
                actions=["ecr:GetAuthorizationToken"],
                resources=["*"],
            )
        )
        # Pull from FOREIGN ECR registries — AWS's Deep Learning Containers, which a GPU
        # serving image bases on (see the manifest's `base_registries`). GetAuthorizationToken
        # above lets the build obtain a token; it does not let it read someone else's
        # repository, and without these two actions the pull fails as a bare 401 from a
        # registry nothing in the build mentions.
        #
        # Wildcarded on purpose and narrow in the way that matters: these are READ-only
        # actions, the DLC account ids differ per region and per framework, and pinning
        # them here would make adding a region a change in two places. The image being
        # pulled is still pinned by tag in the reviewed Dockerfile.
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="EcrPullForeignBaseImages",
                actions=["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                resources=["*"],
            )
        )

        # SSM scoped to the TWO paths the buildspec writes, which is not one path with a
        # wildcard by design: `test_base_ssm_paths_do_not_collide_with_node_paths` keeps
        # `pipeline-images/` and `pipeline-nodes/` separate so a base image whose id matched
        # a node id could not overwrite that node's image-uri. Granting only the node path
        # (which is what shipped) let pass 1 build and push the base image to ECR and then
        # fail on the PutParameter that records its digest — so the whole stack rolled back
        # having done the expensive half of the work. Found on the first real deploy.
        ssm_prefix_path = self._ssm_prefix.lstrip("/")
        ssm_arns = [
            f"arn:aws:ssm:{stack.region}:{stack.account}:parameter/{ssm_prefix_path}/{segment}/*"
            for segment in ("pipeline-images", "pipeline-nodes")
        ]
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeImageSsmReadWrite",
                actions=[
                    "ssm:PutParameter",
                    "ssm:GetParameter",
                    "ssm:GetParameters",
                ],
                resources=ssm_arns,
            )
        )

        # Bring-your-own build assets (buildspec pass 2, `build_assets`). A node
        # image may need a file the repository cannot carry — the REDline
        # installer for red-raw-mezzanine, whose licence forbids redistribution.
        # The deploying customer stages it in ANY bucket in the account under a
        # `node-build-assets/` key prefix and publishes the s3:// URI in SSM (the
        # path segment granted above). The grant is on that key prefix, not on a
        # bucket: it lets the build read exactly the objects a human deliberately
        # put there for it, and nothing else in any bucket. The buildspec refuses
        # a URI outside the prefix before calling S3, so a misconfigured
        # parameter fails with the rule stated rather than with AccessDenied.
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeImageBuildAssetsRead",
                actions=["s3:GetObject", "s3:GetObjectVersion"],
                resources=["arn:aws:s3:::*/node-build-assets/*"],
            )
        )

    # ------------------------------------------------------------------
    # Public accessors
    # ------------------------------------------------------------------
    @property
    def project(self) -> codebuild.Project:
        """Return the underlying CodeBuild project."""
        return self._project

    @property
    def project_name(self) -> str:
        """Return the CodeBuild project name (convenience)."""
        return self._project.project_name

    @property
    def source_asset(self) -> s3_assets.Asset:
        """Return the S3 asset holding the repo bundle used by the build."""
        return self._source_asset

    @property
    def placeholder_parameters(self) -> list[ssm.StringParameter]:
        """The seeded base-image ``image-uri`` parameters.

        Exposed so the caller can order this build's TRIGGER after them. Without that edge
        the placeholder writes and the trigger custom resource have no data dependency, so
        CloudFormation is free to run the build first — and then create the placeholder,
        overwriting the digest the build just published. The parameter stays stranded,
        because the placeholder's template value never changes (so CloudFormation never
        rewrites it) and the trigger only re-fires when the source hash changes.

        This is not hypothetical: it is the same failure that stranded layer ARNs on
        ``…:layer:pending:1``. See ``LayerBuildStack._order_after_placeholders``.
        """
        return list(self._placeholder_params)

    @property
    def published_parameter_names(self) -> list[str]:
        """The ``image-uri`` parameters THIS project's build writes.

        Exactly the set pass 1 of the buildspec builds: ``image_registry.py --emit
        --for-nodes``, the images a pipeline node builds FROM, for this project's
        ``target_platform``. Every manifest image has a seeded parameter, but model
        serving images (allin1, demucs, SAM, vLLM ...) are no node's base: a runtime
        install builds those, so their parameters stay on the placeholder after a deploy
        and checking them failed every deploy. The build trigger reads these back after
        the build and fails the deploy when one still holds its placeholder.
        """
        root = Path(self._props.repo_root_path or _default_repo_root())
        registry = load_image_registry()
        return [
            SSMPaths.pipeline_image_uri(
                self._props.resource_prefix, self._props.environment, e.image_id, e.version
            )
            for e in registry.node_base_entries(root)
            if e.platform == self._props.target_platform
        ]
