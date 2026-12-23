"""Lambda Layer Build Stack for Media Lake.

Creates CodeBuild infrastructure for building Lambda layers:
- Shared Utilities Layer (shared_utilities source + requests — via CodeBuild)
- Authorizer Dependencies Layer (pydantic, pyjwt, cryptography, requests, cachetools)
- OpenSearchClientLayer: CodeBuild-built layer with opensearch-py + requests-aws4auth

This stack automatically triggers CodeBuild to build layers during deployment,
ensuring SSM parameters are populated with real layer ARNs before dependent
stacks deploy.

"""

from collections.abc import Sequence
from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_ssm as ssm

from constants import BuildPlaceholders, LambdaLayers
from constructs._cdk import Construct
from constructs.compute.authorizer_deps_layer import (
    AuthorizerDepsLayerConstruct,
    AuthorizerDepsLayerProps,
)
from constructs.compute.domain_layer_build import (
    DomainLayerBuildConstruct,
    DomainLayerBuildProps,
)
from constructs.compute.layer_storage import LayerStorageConstruct, LayerStorageProps
from constructs.compute.neptune_client_layer import (
    NeptuneClientLayerConstruct,
    NeptuneClientLayerProps,
)
from constructs.compute.node_attachable_layers import (
    NodeAttachableLayersConstruct,
    NodeAttachableLayersProps,
)
from constructs.compute.node_middleware_layer_build import (
    NodeMiddlewareJsLayerBuild,
    NodeMiddlewareLayerBuildProps,
    NodeMiddlewarePythonLayerBuild,
)
from constructs.compute.node_middleware_layer_placeholders import (
    NodeMiddlewareLayerPlaceholders,
    NodeMiddlewareLayerPlaceholdersProps,
)
from constructs.compute.opensearch_client_layer import (
    OpenSearchClientLayerConstruct,
    OpenSearchClientLayerProps,
)
from constructs.compute.opensearch_provisioner_layer import (
    OpenSearchProvisionerLayerConstruct,
    OpenSearchProvisionerLayerProps,
)
from constructs.compute.service_deps_layers import (
    ServiceDepsLayersConstruct,
    ServiceDepsLayersProps,
)
from constructs.compute.shared_utilities_layer import (
    SharedUtilitiesLayerConstruct,
    SharedUtilitiesLayerProps,
)
from constructs.edge.codebuild_trigger import (
    CodeBuildTriggerConstruct,
    CodeBuildTriggerProps,
)


@dataclass
class LayerBuildStackProps:
    """Properties for LayerBuildStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for resources (default: DESTROY)
        trigger_builds: Whether to trigger CodeBuild during deployment (default: True)
        default_python_version: Default Python version for triggered builds (default: "3.13")
        default_architecture: Default architecture for triggered builds (default: "arm64")

    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    trigger_builds: bool = True
    default_python_version: str = "3.13"
    default_architecture: str = "arm64"


class LayerBuildStack(Stack):
    """CDK Stack for Lambda Layer build infrastructure.

    Creates CodeBuild projects for building and publishing Lambda layers.
    Layers are published directly to Lambda and their ARNs stored in SSM.

    Includes:
    - SharedUtilitiesLayer: CodeBuild-built layer with source modules + requests
    - AuthorizerDepsLayer: CodeBuild-built layer with native dependencies
    - OpenSearchClientLayer: CodeBuild-built layer with opensearch-py + requests-aws4auth

    When trigger_builds=True (default), CodeBuild projects are automatically
    triggered during deployment, ensuring SSM parameters contain real layer
    ARNs before dependent stacks deploy.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LayerBuildStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if props is None:
            raise ValueError("LayerBuildStackProps is required")
        self._props = props

        # Create shared storage (S3 bucket + DynamoDB table) ONCE for all layers
        self._storage = LayerStorageConstruct(
            self,
            "LayerStorage",
            props=LayerStorageProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # Create Shared Utilities Layer (CodeBuild — bundles source + requests)
        self._shared_utilities = SharedUtilitiesLayerConstruct(
            self,
            "SharedUtilitiesLayer",
            props=SharedUtilitiesLayerProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                artifact_bucket=self._storage.artifact_bucket,
            ),
        )

        # Create Authorizer Dependencies Layer build infrastructure
        self._authorizer_deps = AuthorizerDepsLayerConstruct(
            self,
            "AuthorizerDepsLayer",
            props=AuthorizerDepsLayerProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                artifact_bucket=self._storage.artifact_bucket,
            ),
        )

        # Create OpenSearch Client Layer build infrastructure
        self._opensearch_client = OpenSearchClientLayerConstruct(
            self,
            "OpenSearchClientLayer",
            props=OpenSearchClientLayerProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                artifact_bucket=self._storage.artifact_bucket,
            ),
        )

        # Create OpenSearch Provisioner Layer build infrastructure
        self._opensearch_provisioner = OpenSearchProvisionerLayerConstruct(
            self,
            "OpenSearchProvisionerLayer",
            props=OpenSearchProvisionerLayerProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                artifact_bucket=self._storage.artifact_bucket,
            ),
        )

        # Create Neptune Client Layer build infrastructure
        self._neptune_client = NeptuneClientLayerConstruct(
            self,
            "NeptuneClientLayer",
            props=NeptuneClientLayerProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                artifact_bucket=self._storage.artifact_bucket,
            ),
        )

        # Node-attachable layers: the layers a node
        # manifest may name in its `layers` field. One construct for all of them —
        # they are deps-only workspace members built by the shared build-layer.yml
        # path, so the only thing that differs between them is the name. It also
        # publishes the allowlist itself to SSM, which is how the node seeder
        # validates membership without importing infra/constants (not deployed
        # with the Lambda).
        self._node_attachable_layers = NodeAttachableLayersConstruct(
            self,
            "NodeAttachableLayers",
            props=NodeAttachableLayersProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                artifact_bucket=self._storage.artifact_bucket,
            ),
        )

        # Service deps layers (LambdaLayers.SERVICE_DEPS_LAYERS): deps-only members a
        # CDK-defined Lambda attaches by SSM ARN, e.g. `models-runtime` on modelctl-api
        # and deploy_model. Same build path as the node-attachable layers, no allowlist.
        self._service_deps_layers = ServiceDepsLayersConstruct(
            self,
            "ServiceDepsLayers",
            props=ServiceDepsLayersProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=self._storage.artifact_bucket,
                removal_policy=props.removal_policy,
                python_version=props.default_python_version,
                architecture=props.default_architecture,
            ),
        )

        # Create Domain Layer build infrastructure (placeholder SSM params + CodeBuild)
        # This ensures cdk synth works on fresh deployments before layers are built.
        # Only build the single variant that is actually triggered and consumed
        # (Python 3.13 / arm64 — every lookup_domain_layer() consumer and the
        # build trigger use these defaults). Building the full 2x2 matrix per
        # domain was pure dead weight (~3 unused CodeBuild projects + roles +
        # policies + SSM params per domain) and pushed this stack past the
        # CloudFormation 500-resource limit.
        self._domain_layers = DomainLayerBuildConstruct(
            self,
            "DomainLayers",
            props=DomainLayerBuildProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=self._storage.artifact_bucket,
                python_versions=[props.default_python_version],
                architectures=[props.default_architecture],
            ),
        )

        # Create placeholder SSM parameters for the node-middleware layers
        # (Python + JS). These are consumed by the Pipelines Deploy Lambda
        # via ``value_for_string_parameter`` and must exist on a fresh
        # deploy. The layer build pipeline overwrites them with real layer
        # ARNs once the layers are built.
        self._node_middleware_placeholders = NodeMiddlewareLayerPlaceholders(
            self,
            "NodeMiddlewareLayerPlaceholders",
            props=NodeMiddlewareLayerPlaceholdersProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
            ),
        )

        # Build + publish the node-middleware layers (Python + JS) and
        # overwrite the placeholder SSM ARNs seeded above with the real ARNs.
        # Without this, the Pipelines Deploy worker attaches a placeholder layer
        # ARN to every node Lambda and CreateFunction fails — so NO pipeline can
        # deploy until these run.
        self._node_middleware_python_build = NodeMiddlewarePythonLayerBuild(
            self,
            "NodeMiddlewarePythonLayerBuild",
            props=NodeMiddlewareLayerBuildProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=self._storage.artifact_bucket,
                architecture=props.default_architecture,
                python_version=props.default_python_version,
            ),
        )
        self._node_middleware_js_build = NodeMiddlewareJsLayerBuild(
            self,
            "NodeMiddlewareJsLayerBuild",
            props=NodeMiddlewareLayerBuildProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                artifact_bucket=self._storage.artifact_bucket,
                architecture=props.default_architecture,
            ),
        )

        # Trigger CodeBuild to build layers during deployment
        self._authorizer_deps_trigger: CodeBuildTriggerConstruct | None = None
        self._node_middleware_python_trigger: CodeBuildTriggerConstruct | None = None
        self._node_middleware_js_trigger: CodeBuildTriggerConstruct | None = None
        self._shared_utilities_trigger: CodeBuildTriggerConstruct | None = None
        self._opensearch_client_trigger: CodeBuildTriggerConstruct | None = None
        self._opensearch_provisioner_trigger: CodeBuildTriggerConstruct | None = None
        self._neptune_client_trigger: CodeBuildTriggerConstruct | None = None
        if props.trigger_builds:
            self._trigger_layer_builds()

        # Create outputs
        self._create_outputs()

    def _trigger_layer_builds(self) -> None:
        """Trigger CodeBuild projects to build layers during deployment.

        Every trigger is ordered AFTER its layer's placeholder SSM parameters
        via :meth:`_order_after_placeholders`. That edge is load-bearing — see
        the method's docstring for the failure it prevents.
        """
        # Trigger Authorizer Dependencies layer build
        authorizer_project = self._authorizer_deps.get_build_project(
            python_version=self._props.default_python_version,
            architecture=self._props.default_architecture,
        )

        if authorizer_project:
            self._authorizer_deps_trigger = CodeBuildTriggerConstruct(
                self,
                "AuthorizerDepsBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=authorizer_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._authorizer_deps.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._authorizer_deps_trigger, self._authorizer_deps.placeholder_parameters
            )

        # Trigger Shared Utilities layer build
        shared_utils_project = self._shared_utilities.get_build_project(
            python_version=self._props.default_python_version,
            architecture=self._props.default_architecture,
        )

        if shared_utils_project:
            self._shared_utilities_trigger = CodeBuildTriggerConstruct(
                self,
                "SharedUtilitiesBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=shared_utils_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._shared_utilities.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._shared_utilities_trigger, self._shared_utilities.placeholder_parameters
            )

        # Trigger OpenSearch Client layer build
        opensearch_project = self._opensearch_client.get_build_project(
            python_version=self._props.default_python_version,
            architecture=self._props.default_architecture,
        )

        if opensearch_project:
            self._opensearch_client_trigger = CodeBuildTriggerConstruct(
                self,
                "OpenSearchClientBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=opensearch_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._opensearch_client.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._opensearch_client_trigger, self._opensearch_client.placeholder_parameters
            )

        # Trigger OpenSearch Provisioner layer build
        provisioner_project = self._opensearch_provisioner.get_build_project(
            python_version=self._props.default_python_version,
            architecture=self._props.default_architecture,
        )

        if provisioner_project:
            self._opensearch_provisioner_trigger = CodeBuildTriggerConstruct(
                self,
                "OpenSearchProvisionerBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=provisioner_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._opensearch_provisioner.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._opensearch_provisioner_trigger,
                self._opensearch_provisioner.placeholder_parameters,
            )

        # Trigger Neptune Client layer build
        neptune_client_project = self._neptune_client.get_build_project(
            python_version=self._props.default_python_version,
            architecture=self._props.default_architecture,
        )

        if neptune_client_project:
            self._neptune_client_trigger = CodeBuildTriggerConstruct(
                self,
                "NeptuneClientBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=neptune_client_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._neptune_client.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._neptune_client_trigger, self._neptune_client.placeholder_parameters
            )

        # Trigger node-middleware layer builds (Python + JS). These overwrite
        # the placeholder SSM ARNs so the Pipelines Deploy worker can attach
        # real layers to provisioned node Lambdas.
        nm_python_project = self._node_middleware_python_build.get_build_project()
        if nm_python_project:
            self._node_middleware_python_trigger = CodeBuildTriggerConstruct(
                self,
                "NodeMiddlewarePythonBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=nm_python_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._node_middleware_python_build.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._node_middleware_python_trigger,
                [self._node_middleware_placeholders.python_layer_arn_param],
            )

        nm_js_project = self._node_middleware_js_build.get_build_project()
        if nm_js_project:
            self._node_middleware_js_trigger = CodeBuildTriggerConstruct(
                self,
                "NodeMiddlewareJsBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=nm_js_project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._node_middleware_js_build.source_asset_hash,
                ),
            )
            self._order_after_placeholders(
                self._node_middleware_js_trigger,
                [self._node_middleware_placeholders.js_layer_arn_param],
            )

        # Trigger NODE-ATTACHABLE layer builds.
        #
        # These were the one family whose projects were created and never triggered, and
        # the failure is silent right up to the moment a node needs one: the SSM ARN keeps
        # its `arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1` seed value, and the
        # Pipelines deploy worker then REFUSES the pipeline with "declares a layer whose
        # ARN could not be resolved (resolved list: [''])". Nothing before that point
        # complains — the allowlist parameter is published, the projects exist, and
        # `LambdaLayers` lists the names in both places the parity test checks. The
        # missing piece was never a name, it was the trigger.
        #
        # Found on a live deployment: `extract-frames` declares `ffmpeg-python`, and
        # `shot-detection-pipeline` could not deploy because that layer had zero builds
        # ever. Only the default python/arch variant is triggered, matching every other
        # layer here and matching the single variant the provisioner looks up.
        self._node_attachable_layer_triggers: dict[str, CodeBuildTriggerConstruct] = {}
        for layer_name in self._node_attachable_layers.layer_names:
            project = self._node_attachable_layers.get_build_project(
                layer_name=layer_name,
                python_version=self._props.default_python_version,
                architecture=self._props.default_architecture,
            )
            if not project:
                continue
            safe_name = layer_name.replace("-", "").title()
            trigger = CodeBuildTriggerConstruct(
                self,
                f"NodeAttachableLayerBuildTrigger{safe_name}",
                props=CodeBuildTriggerProps(
                    project_name=project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    # 15 is the ceiling, not a preference: this value becomes the TRIGGER
                    # LAMBDA's timeout, and Lambda refuses anything above 900 s
                    # ("Value '1500' at 'timeout' failed to satisfy constraint"). Every
                    # other trigger here uses 15 for the same reason.
                    timeout_minutes=15,
                    source_hash=self._node_attachable_layers.source_asset_hash,
                ),
            )
            self._node_attachable_layer_triggers[layer_name] = trigger
            self._order_after_placeholders(
                trigger, self._node_attachable_layers.placeholder_parameters_for(layer_name)
            )

        # Trigger SERVICE DEPS layer builds. A project with no trigger never runs, and a
        # consumer then attaches the PLACEHOLDER ARN, which CreateFunction rejects.
        self._service_deps_layer_triggers: dict[str, CodeBuildTriggerConstruct] = {}
        for layer_name in self._service_deps_layers.layer_names:
            project = self._service_deps_layers.get_build_project(
                layer_name=layer_name,
                python_version=self._props.default_python_version,
                architecture=self._props.default_architecture,
            )
            if not project:
                continue
            safe_name = layer_name.replace("-", "").title()
            trigger = CodeBuildTriggerConstruct(
                self,
                f"ServiceDepsLayerBuildTrigger{safe_name}",
                props=CodeBuildTriggerProps(
                    project_name=project.project_name,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    timeout_minutes=15,  # the trigger Lambda's 900 s ceiling
                    source_hash=self._service_deps_layers.source_asset_hash,
                ),
            )
            self._service_deps_layer_triggers[layer_name] = trigger
            self._order_after_placeholders(
                trigger, self._service_deps_layers.placeholder_parameters_for(layer_name)
            )

        # Trigger Domain Layer builds (one per domain × default python/arch)
        self._domain_layer_triggers: dict[str, CodeBuildTriggerConstruct] = {}
        for layer_name in LambdaLayers.DOMAIN_LAYER_NAMES:
            domain_project = self._domain_layers.get_project(
                layer_name=layer_name,
                python_version=self._props.default_python_version,
                architecture=self._props.default_architecture,
            )
            if domain_project:
                safe_name = layer_name.replace("-", "").title()
                trigger = CodeBuildTriggerConstruct(
                    self,
                    f"{safe_name}BuildTrigger",
                    props=CodeBuildTriggerProps(
                        project_name=domain_project.project_name,
                        environment=self._props.environment,
                        resource_prefix=self._props.resource_prefix,
                        timeout_minutes=15,
                        source_hash=self._domain_layers.source_asset_hash,
                        # Written to SSM by the build once the layer is published; every
                        # consuming stack's Rule compares it with its own synth.
                        environment_variables={
                            "SOURCE_DIGEST": self._domain_layers.source_digest_for(layer_name)
                        },
                    ),
                )
                self._domain_layer_triggers[layer_name] = trigger
                self._order_after_placeholders(
                    trigger, self._domain_layers.placeholder_parameters_for(layer_name)
                )

    def _order_after_placeholders(
        self,
        trigger: CodeBuildTriggerConstruct,
        placeholders: Sequence[ssm.IParameter],
    ) -> None:
        """Force a layer's build trigger to run AFTER its placeholder SSM writes,
        and make it read back the placeholders its build overwrites.

        The read-back (see :meth:`_written_by_triggered_build`) fails the deploy
        when the build succeeded but a parameter still holds its seed.

        Both the placeholder ``AWS::SSM::Parameter`` resources and the trigger
        custom resource live in this stack with no natural data dependency
        between them, so CloudFormation was free to order them either way. When
        it picked "trigger first", the sequence became:

            CodeBuild publishes the layer and writes the REAL ARN
              → CloudFormation then creates the placeholder parameter
              → the real ARN is overwritten with
                ``arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1``

        and the parameter stays that way, because the placeholder's template
        value never changes (so CloudFormation never rewrites it) and the trigger
        only re-fires when the ``layers/`` asset hash changes. Any consumer then
        resolves the placeholder and fails at ``CreateFunction`` with an opaque
        Lambda 400 about the ``layers`` member not matching the ARN pattern —
        which is how <prefix>-dev's DataPlaneStack lost its two Neptune graph workers.

        Seeding first is the correct order: the placeholder exists only so a
        consumer has *something* to resolve before the first build, and the build
        is what makes it real.
        """
        for placeholder in placeholders:
            trigger.node.add_dependency(placeholder)
        trigger.require_written(self._written_by_triggered_build(placeholders))

    def _written_by_triggered_build(self, placeholders: Sequence[ssm.IParameter]) -> list[str]:
        """Names of the seeded placeholders the triggered build must overwrite.

        Kept: parameters seeded with a forbidden placeholder value (the layer ARN; the
        "pending" source digest and other seeds are not checked). Of the per-variant
        ``/layers/<name>/python<v>/<arch>/`` paths, only the default variant: that is
        the one project each trigger starts, and the other variants stay seeded until
        something builds them.
        """
        variant = f"/python{self._props.default_python_version}/{self._props.default_architecture}/"
        names: list[str] = []
        for placeholder in placeholders:
            cfn = placeholder.node.default_child
            name = getattr(cfn, "name", None)
            value = getattr(cfn, "value", None)
            if not isinstance(name, str) or not isinstance(value, str):
                continue
            if not value.startswith(BuildPlaceholders.FORBIDDEN_PREFIXES):
                continue
            if "/layers/" in name and variant not in name:
                continue
            names.append(name)
        return names

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs for CodeBuild project names."""
        # Output Shared Utilities CodeBuild project names
        for key, project in self._shared_utilities.build_projects.items():
            safe_key = key.replace("_", "")
            CfnOutput(
                self,
                f"SharedUtilitiesProject{safe_key}",
                value=project.project_name,
                description=f"CodeBuild project for shared-utilities layer ({key})",
            )

        # Output Authorizer Deps CodeBuild project names
        for key, project in self._authorizer_deps.build_projects.items():
            safe_key = key.replace("_", "")
            CfnOutput(
                self,
                f"AuthorizerDepsProject{safe_key}",
                value=project.project_name,
                description=f"CodeBuild project for authorizer-deps layer ({key})",
            )

        # Output artifact bucket name
        CfnOutput(
            self,
            "ArtifactBucketName",
            value=self._storage.artifact_bucket.bucket_name,
            description="S3 bucket for layer build artifacts",
        )

        # Output SSM parameter paths for authorizer-deps
        for py_version in LambdaLayers.PYTHON_VERSIONS:
            for arch in LambdaLayers.ARCHITECTURES:
                py_short = py_version.replace(".", "")
                arch_safe = arch.replace("_", "")
                param_path = AuthorizerDepsLayerConstruct.get_ssm_parameter_path(
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    python_version=py_version,
                    architecture=arch,
                )
                CfnOutput(
                    self,
                    f"AuthorizerDepsSSMPathpy{py_short}{arch_safe}",
                    value=param_path,
                    description=f"SSM parameter path for authorizer-deps layer ARN (Python {py_version}, {arch})",
                )

        # Output SSM parameter paths for shared-utilities
        for py_version in LambdaLayers.PYTHON_VERSIONS:
            for arch in LambdaLayers.ARCHITECTURES:
                py_short = py_version.replace(".", "")
                arch_safe = arch.replace("_", "")
                param_path = SharedUtilitiesLayerConstruct.get_ssm_parameter_path(
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                    python_version=py_version,
                    architecture=arch,
                )
                CfnOutput(
                    self,
                    f"SharedUtilitiesSSMPathpy{py_short}{arch_safe}",
                    value=param_path,
                    description=f"SSM parameter path for shared-utilities layer ARN (Python {py_version}, {arch})",
                )

        # Output OpenSearch Client CodeBuild project names
        for key, project in self._opensearch_client.build_projects.items():
            safe_key = key.replace("_", "")
            CfnOutput(
                self,
                f"OpenSearchClientProject{safe_key}",
                value=project.project_name,
                description=f"CodeBuild project for opensearch-client layer ({key})",
            )

        # Output SSM parameter paths for opensearch-client
        for py_version in LambdaLayers.PYTHON_VERSIONS:
            for arch in LambdaLayers.ARCHITECTURES:
                py_short = py_version.replace(".", "")
                arch_safe = arch.replace("_", "")
                param_path = OpenSearchClientLayerConstruct.get_ssm_parameter_path(
                    self._props.resource_prefix, self._props.environment, py_version, arch
                )
                CfnOutput(
                    self,
                    f"OpenSearchClientSSMPathpy{py_short}{arch_safe}",
                    value=param_path,
                    description=f"SSM parameter path for opensearch-client layer ARN (Python {py_version}, {arch})",
                )

        # Output OpenSearch Provisioner CodeBuild project names
        for key, project in self._opensearch_provisioner.build_projects.items():
            safe_key = key.replace("_", "")
            CfnOutput(
                self,
                f"OpenSearchProvisionerProject{safe_key}",
                value=project.project_name,
                description=f"CodeBuild project for opensearch-provisioner layer ({key})",
            )

        # Output SSM parameter paths for opensearch-provisioner
        for py_version in LambdaLayers.PYTHON_VERSIONS:
            for arch in LambdaLayers.ARCHITECTURES:
                py_short = py_version.replace(".", "")
                arch_safe = arch.replace("_", "")
                param_path = OpenSearchProvisionerLayerConstruct.get_ssm_parameter_path(
                    self._props.resource_prefix, self._props.environment, py_version, arch
                )
                CfnOutput(
                    self,
                    f"OpenSearchProvisionerSSMPathpy{py_short}{arch_safe}",
                    value=param_path,
                    description=f"SSM parameter path for opensearch-provisioner layer ARN (Python {py_version}, {arch})",
                )

        # Output Neptune Client CodeBuild project names
        for key, project in self._neptune_client.build_projects.items():
            safe_key = key.replace("_", "")
            CfnOutput(
                self,
                f"NeptuneClientProject{safe_key}",
                value=project.project_name,
                description=f"CodeBuild project for neptune-client layer ({key})",
            )

        # Output SSM parameter paths for neptune-client
        for py_version in LambdaLayers.PYTHON_VERSIONS:
            for arch in LambdaLayers.ARCHITECTURES:
                py_short = py_version.replace(".", "")
                arch_safe = arch.replace("_", "")
                param_path = NeptuneClientLayerConstruct.get_ssm_parameter_path(
                    self._props.resource_prefix, self._props.environment, py_version, arch
                )
                CfnOutput(
                    self,
                    f"NeptuneClientSSMPathpy{py_short}{arch_safe}",
                    value=param_path,
                    description=f"SSM parameter path for neptune-client layer ARN (Python {py_version}, {arch})",
                )

    @property
    def shared_utilities_layer(self) -> SharedUtilitiesLayerConstruct:
        """Get the Shared Utilities Layer construct."""
        return self._shared_utilities

    @property
    def authorizer_deps_layer(self) -> AuthorizerDepsLayerConstruct:
        """Get the Authorizer Dependencies Layer construct."""
        return self._authorizer_deps

    @property
    def opensearch_client_layer(self) -> OpenSearchClientLayerConstruct:
        """Get the OpenSearch Client Layer construct."""
        return self._opensearch_client

    @property
    def opensearch_provisioner_layer(self) -> OpenSearchProvisionerLayerConstruct:
        """Get the OpenSearch Provisioner Layer construct."""
        return self._opensearch_provisioner

    @property
    def neptune_client_layer(self) -> NeptuneClientLayerConstruct:
        """Get the Neptune Client Layer construct."""
        return self._neptune_client

    @property
    def service_deps_layers(self) -> ServiceDepsLayersConstruct:
        """Get the service deps layers construct (``LambdaLayers.SERVICE_DEPS_LAYERS``)."""
        return self._service_deps_layers

    @property
    def domain_layers(self) -> DomainLayerBuildConstruct:
        """Get the Domain Layers build construct."""
        return self._domain_layers
