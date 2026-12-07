"""Placeholder SSM parameters for the node-middleware Lambda layers.

Mirrors the ``_create_ssm_parameters()`` pattern used by
:class:`SharedUtilitiesLayerConstruct` and
:class:`DomainLayerBuildConstruct`: writes SSM parameters with a synthetic
placeholder ARN so that ``cdk deploy`` succeeds on fresh environments
(downstream stacks resolve these paths with
``ssm.StringParameter.value_for_string_parameter``). A later CodeBuild step
— not part of this construct — overwrites the placeholder values with the
real ``arn:aws:lambda:...:layer:...:<version>`` after the layer is built and
published.

This keeps the node-middleware layer wiring consistent with every other
layer in the project: CDK creates the parameter, the build pipeline
populates the value. Service stacks never have to look up from Parameter
Store before a deployment exists.

SSM paths (defined in :mod:`constants`):

* ``/{resource_prefix}/{environment}/pipelines/node-middleware-python-layer-arn``
* ``/{resource_prefix}/{environment}/pipelines/node-middleware-js-layer-arn``
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import aws_ssm as ssm

from constants import PipelinesService

from .._cdk import Construct

#: Placeholder ARN used until CodeBuild publishes the real layer version.
#: Follows the same convention as ``SharedUtilitiesLayerConstruct``.
_PLACEHOLDER_ARN = "arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1"


@dataclass(frozen=True)
class NodeMiddlewareLayerPlaceholdersProps:
    """Properties for :class:`NodeMiddlewareLayerPlaceholders`.

    Attributes:
        environment: Deployment environment (``dev``, ``staging``, ``prod``).
        resource_prefix: Resource prefix (e.g., "ml2").
    """

    environment: str
    resource_prefix: str


class NodeMiddlewareLayerPlaceholders(Construct):
    """Creates placeholder SSM parameters for the two node-middleware layers.

    The node-middleware Python and JavaScript layers are consumed at runtime
    by the Pipelines Deploy Lambda when it provisions per-pipeline node
    Lambdas. Their ARNs are resolved via SSM at deploy time
    (``value_for_string_parameter``), so the parameters must exist before
    ``PipelinesServiceStack`` deploys — even on a brand-new environment
    where the real layers have not been built yet.

    This construct writes the parameters with a placeholder value during
    ``cdk deploy`` of :class:`LayerBuildStack`. The downstream layer build
    (CodeBuild) overwrites the value with the real ARN on every rebuild.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: NodeMiddlewareLayerPlaceholdersProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._python_param = ssm.StringParameter(
            self,
            "NodeMiddlewarePythonLayerArnParam",
            parameter_name=PipelinesService.SSMPaths.node_middleware_python_layer_arn(
                props.resource_prefix, props.environment
            ),
            string_value=_PLACEHOLDER_ARN,
            description=(
                "Python node-middleware Lambda layer ARN. Populated by the "
                "layer build pipeline; placeholder until first build."
            ),
        )
        self._js_param = ssm.StringParameter(
            self,
            "NodeMiddlewareJsLayerArnParam",
            parameter_name=PipelinesService.SSMPaths.node_middleware_js_layer_arn(
                props.resource_prefix, props.environment
            ),
            string_value=_PLACEHOLDER_ARN,
            description=(
                "JavaScript node-middleware Lambda layer ARN. Populated by "
                "the layer build pipeline; placeholder until first build."
            ),
        )

    @property
    def python_layer_arn_param(self) -> ssm.StringParameter:
        """SSM parameter for the Python node-middleware layer ARN."""
        return self._python_param

    @property
    def js_layer_arn_param(self) -> ssm.StringParameter:
        """SSM parameter for the JavaScript node-middleware layer ARN."""
        return self._js_param
