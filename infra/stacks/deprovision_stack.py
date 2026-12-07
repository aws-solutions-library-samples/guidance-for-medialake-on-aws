"""Deprovision Stack for Media Lake.

Owns the runtime resource sweeper. This stack is created LAST in the app and
depends on every other stack, so CloudFormation tears it down FIRST on
``cdk destroy``. On teardown its Custom Resource invokes the sweeper, which
reads runtime-resource records from each service DynamoDB table and deletes the
underlying AWS resources that CloudFormation does not manage (per-pipeline IAM
roles, runtime Lambdas, queues, rules, etc.). After the sweep, CloudFormation
removes the sweeper's own resources and then the rest of the stacks.

This stack is intentionally decoupled at the resource level — it references no
other stack's resources directly; it reads service tables by NAME. The
``add_dependency`` wiring in ``app.py`` is what guarantees teardown ordering.

"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import Deprovision
from constructs._cdk import Construct
from constructs.domain.deprovision import DeprovisionService, DeprovisionServiceProps


@dataclass
class DeprovisionStackProps:
    """Properties for :class:`DeprovisionStack`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix for naming (e.g., "mlake").
        removal_policy: Removal policy for owned resources.
        log_retention: CloudWatch log retention for the sweeper Lambda.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    log_retention: logs.RetentionDays | None = None


class DeprovisionStack(Stack):
    """CDK Stack for runtime resource deprovision.

    IMPORTANT: This stack MUST depend on every other stack (set in app.py via
    ``deprovision_stack.add_dependency(other)``) so it deploys last and
    destroys first.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: DeprovisionStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if props is None:
            raise ValueError("DeprovisionStackProps is required")

        self._props = props

        self._deprovision = DeprovisionService(
            self,
            "Deprovision",
            props=DeprovisionServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                log_retention=props.log_retention,
            ),
        )

        self._create_ssm_parameters()
        self._create_outputs()

    def _create_ssm_parameters(self) -> None:
        """Expose the sweeper Lambda ARN for on-demand invocation."""
        ssm.StringParameter(
            self,
            "SweeperLambdaArnParam",
            parameter_name=Deprovision.SSMPaths.sweeper_lambda_arn(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=self._deprovision.sweeper_lambda.function_arn,
            description=f"Runtime resource sweeper Lambda ARN ({self._props.environment})",
        )

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs for monitoring."""
        CfnOutput(
            self,
            "SweeperLambdaArn",
            value=self._deprovision.sweeper_lambda.function_arn,
            description="Runtime resource sweeper Lambda ARN",
        )

    @property
    def deprovision_construct(self) -> DeprovisionService:
        """Get the deprovision construct."""
        return self._deprovision
