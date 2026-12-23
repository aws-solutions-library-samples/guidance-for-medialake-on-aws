"""Pre-Deployment Validation Stack for Media Lake.

Creates infrastructure for validating and cleaning up resources before
deployment, ensuring no conflicting CloudWatch Log Groups exist.

This stack MUST be deployed before all other stacks to ensure cleanup
happens before any resource creation.

"""

import os
from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from config.external_source import applied_external_config
from config.source_info import resolve_source_info
from constants import DeployConfig, PreDeploymentValidation, SSMPaths
from constructs._cdk import Construct
from constructs.compute.pre_deployment_validation import (
    PreDeploymentValidationConstruct,
    PreDeploymentValidationProps,
)

#: The deploy config the app reads when ``DeployConfig.PATH_ENV`` is unset.
_DEFAULT_DEPLOY_CONFIG = Path(__file__).resolve().parent.parent / "deploy-config.yaml"


def _applied_external_config() -> str:
    """Identity of the S3 deploy config overlaid on the file this synth reads.

    Same file choice as ``ConfigLoader.load_deploy_config``. ``none`` when no
    overlay was applied, or when the file changed after the resolver stamped it.
    """
    override = os.environ.get(DeployConfig.PATH_ENV)
    return applied_external_config(Path(override) if override else _DEFAULT_DEPLOY_CONFIG)


@dataclass
class PreDeploymentValidationStackProps:
    """Properties for PreDeploymentValidationStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix for naming (e.g., "mlake")
        removal_policy: Removal policy for resources (default: DESTROY)
        timeout_minutes: Maximum time for cleanup operation (default: 5)

    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    timeout_minutes: int = PreDeploymentValidation.CLEANUP_TIMEOUT_MINUTES
    log_retention: logs.RetentionDays | None = None


class PreDeploymentValidationStack(Stack):
    """CDK Stack for pre-deployment validation.

    This stack creates a Step Function and Custom Resource that automatically
    cleans up conflicting CloudWatch Log Groups before deployment.

    IMPORTANT: This stack MUST be deployed before all other stacks.
    All other stacks should add a dependency on this stack using:
        other_stack.add_dependency(validation_stack)

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PreDeploymentValidationStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if props is None:
            raise ValueError("PreDeploymentValidationStackProps is required")

        self._props = props

        # Create the validation construct
        self._validation = PreDeploymentValidationConstruct(
            self,
            "Validation",
            props=PreDeploymentValidationProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                timeout_minutes=props.timeout_minutes,
                removal_policy=props.removal_policy,
                log_retention=props.log_retention,
            ),
        )

        # Create CloudFormation outputs
        self._create_outputs()

        # Publish which source tree produced this deployment
        self._create_source_parameters()

    def _create_source_parameters(self) -> None:
        """Publish the deployed branch/commit to SSM.

        Lives in this stack because every other stack depends on it, so it is
        deployed FIRST on every ``cdk deploy`` that includes dependencies
        (``make deploy``, ``make deploy-clean``, or ``cdk deploy <stack>``
        without ``--exclusively``), and the recorded provenance reflects the
        deploy in flight whichever stacks are selected. ``cdk deploy
        --exclusively`` skips dependencies: such a deploy must also list
        ``<prefix>-<env>-deployment-validation``, or ``/<prefix>/<env>/source/*``
        keeps naming the previous deploy.

        Values come from :func:`config.source_info.resolve_source_info`, which
        works for local git deploys, CI pipelines, and ``.git``-less source
        bundles (see that module for the resolution order). No timestamp is
        recorded — it would make these parameters churn on every synth; use the
        stack's ``LastUpdatedTime`` instead.

        """
        source = resolve_source_info()
        prefix = self._props.resource_prefix
        environment = self._props.environment

        for name, parameter_name, value, description in (
            (
                "SourceBranchParam",
                SSMPaths.source_branch(prefix, environment),
                source.branch,
                "Git branch of the source tree that deployed this environment",
            ),
            (
                "SourceCommitParam",
                SSMPaths.source_commit(prefix, environment),
                source.commit,
                "Git commit SHA of the source tree that deployed this environment",
            ),
            (
                "SourceRevisionParam",
                SSMPaths.source_revision(prefix, environment),
                source.revision,
                f"Deployed revision (resolved from: {source.source})",
            ),
            (
                "ExternalConfigParam",
                SSMPaths.external_config(prefix, environment),
                _applied_external_config(),
                "External deploy config (S3) overlaid by scripts/resolve-deploy-config.py",
            ),
        ):
            ssm.StringParameter(
                self,
                name,
                parameter_name=parameter_name,
                string_value=value,
                description=description,
            )

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs for monitoring."""
        # Output the state machine ARN for monitoring
        CfnOutput(
            self,
            "StateMachineArn",
            value=self._validation.state_machine.state_machine_arn,
            description="Pre-deployment validation Step Function ARN",
        )

        # Output the cleanup Lambda ARN
        CfnOutput(
            self,
            "CleanupLambdaArn",
            value=self._validation.cleanup_lambda.function_arn,
            description="Pre-deployment validation cleanup Lambda ARN",
        )

        # Output the SSM parameter paths for reference
        CfnOutput(
            self,
            "StateMachineArnSSMPath",
            value=PreDeploymentValidation.SSMPaths.state_machine_arn(
                self._props.resource_prefix, self._props.environment
            ),
            description="SSM parameter path for state machine ARN",
        )

    @property
    def validation_construct(self) -> PreDeploymentValidationConstruct:
        """Get the validation construct."""
        return self._validation
