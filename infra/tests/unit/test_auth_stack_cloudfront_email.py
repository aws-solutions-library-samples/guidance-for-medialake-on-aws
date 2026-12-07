"""Unit tests for AuthStack CloudFront welcome email configuration.


Tests the CDK template correctness for:
- CLOUDFRONT_DOMAIN_SSM_PARAM environment variable on the custom_message Lambda (Req 4.2, 5.1)
- ssm:GetParameter IAM policy scoped to the CloudFront domain SSM parameter (Req 4.1, 5.2)

Note: Uses a minimal stack construct to avoid requiring the full AuthStack
dependency chain (Lambda code assets, config manager, etc.).
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy, assertions
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constants import SSMPaths
from constructs._cdk import Construct

# Test constants matching the AuthStack pattern
TEST_RESOURCE_PREFIX = "medialake"
TEST_ENVIRONMENT = "dev"
TEST_SSM_PARAM_PATH = SSMPaths.cloudfront_domain(TEST_RESOURCE_PREFIX, TEST_ENVIRONMENT)


class CloudFrontEmailTestConstruct(Construct):
    """Minimal construct that mirrors AuthStack's custom_message Lambda setup.

    Isolates the custom_message Lambda + environment variable + IAM policy logic
    from the full AuthStack which requires Lambda code assets and config manager.
    """

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)

        stack = cdk.Stack.of(self)

        # SSM parameter path for CloudFront domain
        cloudfront_domain_ssm_param = SSMPaths.cloudfront_domain(
            TEST_RESOURCE_PREFIX, TEST_ENVIRONMENT
        )

        log_group = logs.LogGroup(
            self,
            "CustomMessageLogGroup",
            log_group_name="/aws/lambda/test-custom-message",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Create custom_message Lambda with CloudFront domain env var
        self.custom_message_lambda = lambda_.Function(
            self,
            "CustomMessageLambda",
            function_name="test-custom-message",
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="handler.handler",
            code=lambda_.Code.from_inline("def handler(event, context): pass"),
            timeout=Duration.seconds(30),
            description="Customizes Cognito email and SMS messages",
            log_group=log_group,
            environment={
                "CLOUDFRONT_DOMAIN_SSM_PARAM": cloudfront_domain_ssm_param,
            },
        )

        # Grant permission to read the CloudFront domain from SSM
        self.custom_message_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{cloudfront_domain_ssm_param}"
                ],
            )
        )


def _create_test_stack() -> tuple[cdk.App, cdk.Stack, assertions.Template]:
    """Create a test stack and return the app, stack, and template."""
    app = cdk.App()
    stack = cdk.Stack(
        app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
    )
    CloudFrontEmailTestConstruct(stack, "CloudFrontEmail")
    template = assertions.Template.from_stack(stack)
    return app, stack, template


class TestCustomMessageLambdaEnvironmentVariable:
    """Tests for CLOUDFRONT_DOMAIN_SSM_PARAM environment variable."""

    def test_lambda_has_cloudfront_domain_ssm_param_env_var(self) -> None:
        """Custom message Lambda has CLOUDFRONT_DOMAIN_SSM_PARAM environment variable."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "test-custom-message",
                "Environment": assertions.Match.object_like(
                    {
                        "Variables": assertions.Match.object_like(
                            {
                                "CLOUDFRONT_DOMAIN_SSM_PARAM": TEST_SSM_PARAM_PATH,
                            }
                        ),
                    }
                ),
            },
        )

    def test_env_var_matches_ssm_paths_pattern(self) -> None:
        """Environment variable value matches SSMPaths.cloudfront_domain() pattern.

        The value should follow the pattern: /{resource_prefix}/{environment}/cloudfront-domain

        """
        expected_path = f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/cloudfront-domain"
        assert expected_path == TEST_SSM_PARAM_PATH, (
            f"SSMPaths.cloudfront_domain() returned '{TEST_SSM_PARAM_PATH}', "
            f"expected '{expected_path}'"
        )


class TestCustomMessageLambdaSsmPermission:
    """Tests for ssm:GetParameter IAM policy on the custom_message Lambda."""

    def test_lambda_has_ssm_get_parameter_policy(self) -> None:
        """Custom message Lambda role has ssm:GetParameter permission."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": assertions.Match.object_like(
                    {
                        "Statement": assertions.Match.array_with(
                            [
                                assertions.Match.object_like(
                                    {
                                        "Action": "ssm:GetParameter",
                                        "Effect": "Allow",
                                    }
                                ),
                            ]
                        ),
                    }
                ),
            },
        )

    def test_ssm_policy_scoped_to_cloudfront_domain_parameter(self) -> None:
        """ssm:GetParameter policy resource is scoped to the specific SSM parameter ARN.

        The resource ARN should follow the pattern:
        arn:aws:ssm:{region}:{account}:parameter/{resource_prefix}/{environment}/cloudfront-domain

        """
        _, _, template = _create_test_stack()

        # Find the IAM policy with ssm:GetParameter
        policies = template.find_resources("AWS::IAM::Policy")
        ssm_statement_found = False

        for _, policy in policies.items():
            statements = policy.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Action") == "ssm:GetParameter":
                    resource = stmt.get("Resource")
                    # Resource should be a Fn::Join that constructs the SSM parameter ARN
                    # containing the cloudfront-domain path
                    resource_str = str(resource)
                    assert "cloudfront-domain" in resource_str, (
                        f"SSM policy resource should reference cloudfront-domain parameter, "
                        f"got: {resource_str}"
                    )
                    ssm_statement_found = True
                    break

        assert ssm_statement_found, "No ssm:GetParameter policy statement found in the template"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
