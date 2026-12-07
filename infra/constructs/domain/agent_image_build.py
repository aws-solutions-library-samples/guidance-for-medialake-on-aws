"""CDK construct that builds and pushes the interface agent container image.

AgentCore ``Runtime`` requires an ARM64 container image to already exist in ECR
when the runtime is created. This construct creates a privileged CodeBuild
project that builds the image from the versioned agent source under
``extensions/agents/interface-agent/<version>`` and pushes it to the supplied
ECR repository. A :class:`CodeBuildTriggerConstruct` runs the build during
deployment, and the owning service makes the ``Runtime`` depend on that trigger
so the image is present before the runtime is created.

"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType

from aws_cdk import Duration, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3_assets as s3_assets

from hydration import agent_source_relpath

from .._cdk import Construct

# Repo-root-relative path to the versioned interface agent container source —
# derived from the highest version directory, never pinned here.
_AGENT_SOURCE_RELPATH = agent_source_relpath("interface-agent")

#: The base-image digest lock module, repo-root-relative (see :func:`_base_image_lock`).
BASE_IMAGE_LOCK_MODULE = "layers/build_config/base_image_lock.py"


@lru_cache(maxsize=1)
def _base_image_lock() -> ModuleType:
    """Import ``layers/build_config/base_image_lock.py`` from this checkout.

    Loaded by path, like ``load_image_registry`` in
    ``constructs/content/pipeline_node_image_build.py``: ``layers/build_config`` is
    not on the CDK app's import path. Cached so a test can patch the one instance
    the construct uses.
    """
    path = Path(__file__).resolve().parents[3] / BASE_IMAGE_LOCK_MODULE
    spec = importlib.util.spec_from_file_location("_medialake_base_image_lock", path)
    if spec is None or spec.loader is None:  # pragma: no cover — a missing file is a repo bug
        raise FileNotFoundError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: Paths excluded from the source asset, and therefore from the content hash that
#: becomes the image tag.
#:
#: WHY THIS MATTERS MORE THAN IT LOOKS
#: ----------------------------------
#: The tag is ``src-<asset hash>`` and is documented below as identifying the
#: SOURCE. Without these exclusions it did not: ``s3_assets.Asset`` hashes every
#: file under the path and does not read ``.gitignore``, so ``src/__pycache__``,
#: ``tests/__pycache__`` and ``.pytest_cache`` — all gitignored, all machine-local,
#: all produced merely by RUNNING THE TESTS — were part of it. Two developers at
#: the same commit therefore computed different tags, and running the agent's test
#: suite was enough to invent a new "version" of unchanged source.
#:
#: The consequence was not just a redundant rebuild. Each rebuild re-resolves the
#: container's dependencies from PyPI, so a cache-driven tag change silently
#: shipped a different dependency set than the last deploy of the same commit —
#: which is how one environment ended up with an `mcp` release that broke the
#: Gateway while another, on the same commit, was fine. The pins in
#: ``requirements.txt`` close that hole; this closes the one that opened it.
#:
#: ``tests`` is excluded as well: it is not copied into the image (see the
#: Dockerfile, which copies only ``requirements.txt`` and ``src/``), so including
#: it made test-only edits reissue the runtime's image tag and force AgentCore to
#: replace a Runtime whose contents had not changed.
_AGENT_SOURCE_EXCLUDES = [
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "tests",
]


@dataclass
class AgentImageBuildProps:
    """Properties for :class:`AgentImageBuild`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Short resource prefix for physical names.
        repository: ECR repository to push the built image to.
        image_tag: Image tag to push (must match the Runtime's image tag).
    """

    environment: str
    resource_prefix: str
    repository: ecr.IRepository
    image_tag: str | None = None
    #: The agent under ``extensions/agents/`` whose latest version is built.
    agent_id: str = "interface-agent"


class AgentImageBuild(Construct):
    """Builds the interface agent ARM64 image and pushes it to ECR."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AgentImageBuildProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        stack = Stack.of(self)

        # Repo root is four levels up from this file:
        # infra/constructs/domain/agent_image_build.py -> repo root
        repo_root = Path(__file__).parent.parent.parent.parent
        source_path = repo_root / (
            _AGENT_SOURCE_RELPATH
            if props.agent_id == "interface-agent"
            else agent_source_relpath(props.agent_id)
        )

        self._source_asset = s3_assets.Asset(
            self,
            "AgentImageSource",
            path=str(source_path),
            # See _AGENT_SOURCE_EXCLUDES: without this the "source content hash"
            # also hashes local pytest/pycache artifacts, so it is not a source
            # hash at all.
            exclude=_AGENT_SOURCE_EXCLUDES,
        )

        # The external bases the Dockerfile names, pinned to the digests in
        # layers/build_config/base-images.lock.json. The build pulls each pinned
        # digest and tags it as the reference the Dockerfile names, so `docker
        # build` (no --pull) builds on exactly that base.
        lock_module = _base_image_lock()
        dockerfile = source_path / "Dockerfile"
        self._base_image_pins: list[tuple[str, str]] = lock_module.pins_for(
            dockerfile, lock_module.load_lock()
        )
        final_ref = lock_module.final_ref(dockerfile)
        final_pinned = dict(self._base_image_pins).get(final_ref, "")

        # The build hash covers the source AND the pinned bases: a lock refresh
        # that moves this agent's base changes it even though no source file did.
        pin_lines = "".join(f"{ref} {pinned}\n" for ref, pinned in self._base_image_pins)
        self._build_hash = hashlib.sha256(
            f"{self._source_asset.asset_hash}\n{pin_lines}".encode()
        ).hexdigest()

        # Tag the image with the build hash by default so that any change to the
        # agent source or its pinned base produces a new image tag. This makes the
        # Runtime's image reference change (and thus CloudFormation update the
        # Runtime), since AgentCore pins the image at create time and would not
        # otherwise pick up a new image pushed under the same tag.
        self._image_tag = props.image_tag or f"src-{self._build_hash}"

        self._project = codebuild.Project(
            self,
            "BuildProject",
            project_name=f"{props.resource_prefix}-{props.environment}-{props.agent_id}-image",
            description=f"Builds and pushes the Media Lake {props.agent_id} container image",
            # ARM build image so `docker build` produces an arm64 image natively;
            # privileged is required to run the Docker daemon.
            environment=codebuild.BuildEnvironment(
                # Amazon Linux 2023 ARM standard image (AL2 standard images are
                # aging out). The buildspec only uses docker + aws cli, both
                # present on AL2023, so the upgrade is behaviour-preserving.
                build_image=codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
                compute_type=codebuild.ComputeType.SMALL,
                privileged=True,
            ),
            source=codebuild.Source.s3(
                bucket=self._source_asset.bucket,
                path=self._source_asset.s3_object_key,
            ),
            environment_variables={
                "ECR_REPO_URI": codebuild.BuildEnvironmentVariable(
                    value=props.repository.repository_uri
                ),
                "IMAGE_TAG": codebuild.BuildEnvironmentVariable(value=self._image_tag),
                "AWS_ACCOUNT_ID": codebuild.BuildEnvironmentVariable(value=stack.account),
                "AWS_DEFAULT_REGION": codebuild.BuildEnvironmentVariable(value=stack.region),
                # Space-separated `<ref>|<repo>@<digest>` pairs the build pulls and
                # tags before `docker build`.
                "BASE_IMAGE_PINS": codebuild.BuildEnvironmentVariable(
                    value=" ".join(f"{ref}|{pinned}" for ref, pinned in self._base_image_pins)
                ),
                # The pinned (`<repo>@<digest>`) base of the final stage; the build
                # fails unless the image's first layers are its layers.
                "BASE_IMAGE_FINAL_REF": codebuild.BuildEnvironmentVariable(value=final_pinned),
            },
            build_spec=codebuild.BuildSpec.from_object(self._buildspec()),
            # 50, below the trigger's asynchronous waiter ceiling
            # (ASYNC_WAIT_MAX_MINUTES = 60): a docker build must be able to run
            # past Lambda's 900s, and the CodeBuild default of 60 min would tie
            # the build timeout to the waiter ceiling instead of sitting under it.
            timeout=Duration.minutes(50),
        )

        # Allow the build to authenticate to ECR and push the image.
        props.repository.grant_pull_push(self._project)
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="EcrAuthToken",
                actions=["ecr:GetAuthorizationToken"],
                resources=["*"],
            )
        )
        self._source_asset.grant_read(self._project)

    @staticmethod
    def _buildspec() -> dict:
        """Inline buildspec: ECR login → pinned bases → docker build (arm64) → verify → push."""
        return {
            "version": "0.2",
            "phases": {
                "pre_build": {
                    "commands": [
                        "echo '=== Interface agent image build ==='",
                        'echo "Repo: $ECR_REPO_URI  Tag: $IMAGE_TAG"',
                        "aws ecr get-login-password --region $AWS_DEFAULT_REGION | "
                        "docker login --username AWS --password-stdin "
                        "$(echo $ECR_REPO_URI | cut -d'/' -f1)",
                    ],
                },
                "build": {
                    "commands": [
                        "echo '=== pinned base images ==='",
                        # Pull each base at its locked digest and tag it as the
                        # reference the Dockerfile names; no --pull below, so FROM
                        # resolves to this local image.
                        'for PAIR in $BASE_IMAGE_PINS; do REF="${PAIR%%|*}"; PINNED="${PAIR#*|}"; '
                        'docker pull --platform linux/arm64 "$PINNED" && '
                        'docker tag "$PINNED" "$REF" || exit 1; done',
                        "echo '=== docker build (linux/arm64) ==='",
                        'docker build --platform linux/arm64 -t "$ECR_REPO_URI:$IMAGE_TAG" .',
                        # Prove the image sits on the pinned base: its first layers
                        # must be the base's layers.
                        'if [ -n "$BASE_IMAGE_FINAL_REF" ]; then '
                        "BASE_LAYERS=$(docker image inspect -f '{{json .RootFS.Layers}}' "
                        '"$BASE_IMAGE_FINAL_REF") && '
                        "docker image inspect -f '{{json .RootFS.Layers}}' "
                        '"$ECR_REPO_URI:$IMAGE_TAG" | '
                        "jq -e --argjson b \"$BASE_LAYERS\" '.[0:($b|length)] == $b' >/dev/null "
                        '|| { echo "ERROR: image is not built on $BASE_IMAGE_FINAL_REF"; exit 1; }; fi',
                    ],
                },
                "post_build": {
                    "commands": [
                        "echo '=== docker push ==='",
                        'docker push "$ECR_REPO_URI:$IMAGE_TAG"',
                        "echo '=== push complete ==='",
                    ],
                },
            },
        }

    @property
    def project(self) -> codebuild.Project:
        """The CodeBuild project that builds the agent image."""
        return self._project

    @property
    def image_tag(self) -> str:
        """The resolved image tag the build pushes (content-hash by default)."""
        return self._image_tag

    @property
    def project_name(self) -> str:
        """Name of the CodeBuild project."""
        return self._project.project_name

    @property
    def source_asset_hash(self) -> str:
        """Hash of the agent source asset alone."""
        return self._source_asset.asset_hash

    @property
    def build_hash(self) -> str:
        """sha256 of the source asset hash and the pinned base images: drives the
        build re-trigger and the default image tag, so a source change or a lock
        refresh that moves this agent's base rebuilds the image."""
        return self._build_hash

    @property
    def base_image_pins(self) -> list[tuple[str, str]]:
        """``[(ref, "<repo>@<digest>")]`` the build pulls and tags before building."""
        return list(self._base_image_pins)
