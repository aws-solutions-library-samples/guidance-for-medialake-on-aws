"""CDK construct for the node-attachable Lambda layers.

Builds every layer in ``LambdaLayers.NODE_ATTACHABLE_LAYERS`` and publishes the
allowlist itself to SSM.

**One construct for all of them, rather than one per layer.** The existing
per-layer constructs (``NeptuneClientLayerConstruct``,
``OpenSearchClientLayerConstruct``, …) each exist because each carries
layer-specific knowledge — a bespoke buildspec, a source tree to copy, a
different description. These do not: they are deps-only members of the layers
workspace built by the same shared ``build-layer.yml`` path, and the only thing
that differs between them is the name. Adding a third node-attachable layer
should be one entry in a dict, not a 200-line copy of this file.

**The allowlist is published, not just built.** ``NodeVersionDefinition`` is
backend domain code running in a Lambda and cannot import ``infra/constants/`` —
that package is not deployed with the function. So the domain model validates
*shape* and the seeder validates *membership* against the StringList this
construct writes to ``/{prefix}/{env}/layers/node-attachable``. Publishing it here
rather than from the nodes stack keeps one writer: the stack that owns the layers
owns the statement of which layers a node may name.

"""

from dataclasses import dataclass
from typing import Literal

from aws_cdk import RemovalPolicy
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm

from constants import LambdaLayers
from repo_paths import repo_path

from .._cdk import Construct
from .layer_build_matrix import LayerBuildMatrixConstruct, LayerBuildMatrixProps
from .layer_lookup import LayerLookupConstruct
from .layer_storage import LayerStorageConstruct, LayerStorageProps


@dataclass
class NodeAttachableLayersProps:
    """Properties for :class:`NodeAttachableLayersConstruct`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g. ``ml2``).
        removal_policy: Removal policy for resources.
        artifact_bucket: Optional S3 bucket for build artifacts.
        layers_source_path: Path to the layers source directory.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    artifact_bucket: s3.IBucket | None = None
    layers_source_path: str = repo_path(
        "layers"
    )  # absolute: `"layers"` silently required cwd==repo root


class NodeAttachableLayersConstruct(Construct):
    """Build + publish the layers a node manifest may declare."""

    #: Mirrors what ``LayerBuildMatrixConstruct`` actually generates
    #: (``LayerBuildConfig.generate_all_variants``), so ``build_projects`` and the
    #: placeholder parameters cannot claim a variant that was never built. Node
    #: Lambdas are provisioned arm64/python3.13 and resolve the ARN on exactly that
    #: pair; the x86_64 variant exists because the shared matrix builds it, not
    #: because a node consumes it.
    PYTHON_VERSIONS = LambdaLayers.PYTHON_VERSIONS
    ARCHITECTURES = LambdaLayers.ARCHITECTURES

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NodeAttachableLayersProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._layer_names = sorted(LambdaLayers.NODE_ATTACHABLE_LAYERS)

        if props.artifact_bucket:
            self._artifact_bucket = props.artifact_bucket
        else:
            storage = LayerStorageConstruct(
                self,
                "Storage",
                props=LayerStorageProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    removal_policy=props.removal_policy,
                ),
            )
            self._artifact_bucket = storage.artifact_bucket

        self._source_asset = s3_assets.Asset(
            self,
            "LayerSourceAsset",
            path=props.layers_source_path,
            exclude=[
                "__pycache__",
                "*.pyc",
                ".pytest_cache",
                ".hypothesis",
                ".ruff_cache",
                ".mypy_cache",
                "*.egg-info",
                ".git",
                ".venv",
            ],
        )

        self._build_matrix = LayerBuildMatrixConstruct(
            self,
            "BuildMatrix",
            props=LayerBuildMatrixProps(
                layer_names=self._layer_names,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=self._artifact_bucket,
                source_asset=self._source_asset,
                layers_source_path=props.layers_source_path,
            ),
        )

        self._placeholder_params: dict[str, list[ssm.StringParameter]] = {}
        self._create_ssm_parameters()
        self._publish_allowlist()

    def _create_ssm_parameters(self) -> None:
        """Placeholder layer-ARN parameters so ``cdk synth`` works pre-build.

        CodeBuild overwrites each with the real ARN. The placeholder matters more
        for these layers than for most: a node declaring ``imaging-python``
        resolves this parameter at PROVISION time, and a missing parameter is a
        hard error in ``middleware_layer_arns`` (never a silent drop) — so on a
        fresh deployment the difference between "not built yet" and "misspelled"
        must be a real ARN-shaped placeholder rather than an absent key.
        """
        for layer_name in self._layer_names:
            safe_layer = layer_name.replace("-", "")
            params = self._placeholder_params.setdefault(layer_name, [])
            for python_version in self.PYTHON_VERSIONS:
                py_short = python_version.replace(".", "")
                for architecture in self.ARCHITECTURES:
                    arch_safe = architecture.replace("_", "")
                    param = ssm.StringParameter(
                        self,
                        f"LayerArnParam-{safe_layer}-py{py_short}-{arch_safe}",
                        parameter_name=LambdaLayers.SSMPaths.layer_arn(
                            resource_prefix=self._props.resource_prefix,
                            layer_name=layer_name,
                            python_version=python_version,
                            architecture=architecture,
                            environment=self._props.environment,
                        ),
                        string_value="arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1",
                        description=(
                            f"{layer_name} layer ARN "
                            f"(Python {python_version}, {architecture}) — "
                            f"{LambdaLayers.NODE_ATTACHABLE_LAYERS[layer_name]}"
                        ),
                    )
                    params.append(param)

    def _publish_allowlist(self) -> None:
        """Publish the allowlisted names as a StringList for the node seeder.

        A StringList so the seeder reads a list without parsing a convention of
        ours. Sorted so the parameter's value is stable across synths — an
        unordered set would produce a spurious CloudFormation diff on every deploy.
        """
        ssm.StringListParameter(
            self,
            "NodeAttachableAllowlist",
            parameter_name=LambdaLayers.SSMPaths.node_attachable_layers(
                self._props.resource_prefix, self._props.environment
            ),
            string_list_value=self._layer_names,
            description=(
                "Layer names a node manifest may declare in its `layers` field "
                "(PersonaIdentity). A name absent here is a seed-time failure."
            ),
        )

    def placeholder_parameters_for(self, layer_name: str) -> list[ssm.StringParameter]:
        """The seeded placeholder SSM parameters for one node-attachable layer.

        Exposed so ``LayerBuildStack`` can order the build trigger after them.
        Without that edge CloudFormation may write the placeholder AFTER CodeBuild
        published the real ARN, stranding the parameter on
        ``arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1`` — and it stays there,
        because the placeholder's template value never changes so CloudFormation
        never rewrites it, and the trigger only re-fires when the ``layers/`` asset
        hash moves. The node then fails to provision on an ARN Lambda rejects.

        These layers are the worst place for that to happen: a node declaring
        ``ffmpeg-python`` resolves this parameter at PROVISION time, so the whole
        pipeline is refused rather than one function failing.
        """
        return list(self._placeholder_params.get(layer_name, []))

    @property
    def layer_names(self) -> list[str]:
        """The allowlisted layer names, sorted."""
        return list(self._layer_names)

    @property
    def build_projects(self) -> dict[str, codebuild.IProject]:
        """Every CodeBuild project, keyed ``{layer}-py{ver}-{arch}``."""
        result: dict[str, codebuild.IProject] = {}
        for layer_name in self._layer_names:
            for python_version in self.PYTHON_VERSIONS:
                py_short = python_version.replace(".", "")
                for architecture in self.ARCHITECTURES:
                    project = self._build_matrix.get_project(
                        layer_name=layer_name,
                        python_version=python_version,
                        architecture=architecture,
                    )
                    if project:
                        result[f"{layer_name}-py{py_short}-{architecture}"] = project
        return result

    @property
    def artifact_bucket(self) -> s3.IBucket:
        """The artifact bucket."""
        return self._artifact_bucket

    @property
    def source_asset_hash(self) -> str:
        """Source asset hash — changes when layer source files change."""
        return self._source_asset.asset_hash

    def get_build_project(
        self,
        layer_name: str,
        python_version: str = "3.13",
        architecture: str = "arm64",
    ) -> codebuild.IProject | None:
        """Get one CodeBuild project."""
        return self._build_matrix.get_project(
            layer_name=layer_name,
            python_version=python_version,
            architecture=architecture,
        )

    @staticmethod
    def get_ssm_parameter_path(
        resource_prefix: str,
        environment: str,
        layer_name: str,
        python_version: str = "3.13",
        architecture: str = "arm64",
    ) -> str:
        """SSM parameter path for one node-attachable layer's ARN."""
        return LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=resource_prefix,
            layer_name=layer_name,
            python_version=python_version,
            architecture=architecture,
            environment=environment,
        )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
        layer_name: str,
        python_version: Literal["3.13"] = "3.13",
        architecture: Literal["x86_64", "arm64"] = "arm64",
    ) -> lambda_.ILayerVersion:
        """Look up a node-attachable layer from SSM.

        For a CDK-defined Lambda that wants one of these. Node Lambdas do NOT come
        through here — they are created at runtime by the pipeline provisioner,
        which resolves the same SSM path itself.
        """
        return LayerLookupConstruct.from_ssm(
            scope=scope,
            construct_id=construct_id,
            layer_name=layer_name,
            python_version=python_version,
            architecture=architecture,
            environment=environment,
            resource_prefix=resource_prefix,
        )
