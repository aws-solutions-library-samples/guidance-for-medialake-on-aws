"""Container-image Lambda construct for Media Lake.

Provides :class:`ContainerLambdaConstruct`, a container-image variant of the
shared :class:`BaseLambdaConstruct`. It implements the three base hooks:

- ``_get_runtime()`` → ``lambda_.Runtime.FROM_IMAGE``
- ``_build_layers()`` → ``[]`` (layers are not permitted on image functions)
- ``_resolve_code()`` → ``lambda_.Code.from_ecr_image(repository, tag_or_digest=...)``

The image is **never built locally**. It is produced by a CodeBuild project that
pushes a semantically-versioned image to ECR (mirroring the existing node/layer
CodeBuild pattern); this construct only *references* that pre-built image by
repository + tag/digest. Callers are responsible for wiring a build dependency
(e.g. via ``CodeBuildTriggerConstruct``) so the image exists before the function
is created.

By reusing :class:`BaseLambdaConstruct`, container Lambdas inherit the same
managed log group, Powertools/observability env vars, X-Ray tracing, VPC,
execution-role, reserved/provisioned-concurrency and profile (memory/timeout)
handling as zip Lambdas — the only differences are packaging-specific.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_lambda as lambda_

from .._cdk import Construct
from .base_lambda import BaseLambdaConstruct, BaseLambdaProps


@dataclass
class ContainerLambdaProps(BaseLambdaProps):
    """Properties for :class:`ContainerLambdaConstruct`.

    Extends :class:`BaseLambdaProps` with the ECR image reference and optional
    container overrides. ``repository`` is logically required (validated in the
    construct) but carries a ``None`` default so dataclass field ordering stays
    valid after the inherited defaulted fields.

    Attributes:
        repository: ECR repository holding the pre-built (CodeBuild-pushed) image.
        image_tag: Image tag or digest to deploy — a semantic version
            (e.g. ``"1.0.0"``) or a digest-pinned reference. Passed to
            ``Code.from_ecr_image(tag_or_digest=...)``.
        image_command: Optional CMD override for the container.
        image_entrypoint: Optional ENTRYPOINT override for the container.
        image_working_directory: Optional WORKDIR override for the container.
    """

    repository: ecr.IRepository | None = None
    image_tag: str = "latest"
    image_command: list[str] | None = None
    image_entrypoint: list[str] | None = None
    image_working_directory: str | None = None
    # Image functions cannot use SnapStart.
    snap_start: bool = field(default=False)


class ContainerLambdaConstruct(BaseLambdaConstruct):
    """Container-image Lambda construct implementing the BaseLambdaConstruct hooks.

    Creates an image-packaged Lambda from an ECR repository + tag/digest. The
    base construct swaps the handler to ``Handler.FROM_IMAGE`` and drops layers
    when it detects the ``Runtime.FROM_IMAGE`` returned here.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ContainerLambdaProps,
    ) -> None:
        if props.repository is None:
            raise ValueError(
                "ContainerLambdaConstruct requires 'repository' in props — the "
                "ECR repository holding the CodeBuild-pushed image."
            )
        super().__init__(scope, construct_id, props)

    # ------------------------------------------------------------------
    # Hook implementations
    # ------------------------------------------------------------------

    def _get_runtime(self) -> lambda_.Runtime:
        """Return the sentinel runtime that marks this as an image function."""
        return lambda_.Runtime.FROM_IMAGE

    def _is_image_package(self) -> bool:
        """Mark this construct as container-image packaged."""
        return True

    def _build_layers(self) -> list[lambda_.ILayerVersion]:
        """Image functions bundle their dependencies; no layers are attached."""
        return []

    def _resolve_code(self) -> lambda_.Code:
        """Reference the pre-built ECR image by tag/digest (never built locally)."""
        props: ContainerLambdaProps = self._props  # type: ignore[assignment]
        return lambda_.Code.from_ecr_image(
            props.repository,
            tag_or_digest=props.image_tag,
            cmd=props.image_command,
            entrypoint=props.image_entrypoint,
            working_directory=props.image_working_directory,
        )
