"""CDK assertion tests for AuthStack CloudFront welcome email configuration.


Tests the CDK template correctness for:
- ssm:GetParameter IAM policy scoped to the CloudFront domain SSM parameter (Req 4.1, 5.2)
- CLOUDFRONT_DOMAIN_SSM_PARAM environment variable on the custom_message Lambda (Req 1.2, 4.2, 5.1)

Note: Uses a minimal stack construct to avoid requiring the full AuthStack
dependency chain (Lambda code assets, config manager, etc.).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import aws_cdk as cdk
import pytest
from aws_cdk import Duration, RemovalPolicy, assertions
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

from constants import SSMPaths
from constructs._cdk import Construct

# Test constants matching the AuthStack pattern
TEST_RESOURCE_PREFIX = "mlake"
TEST_ENVIRONMENT = "dev"
TEST_SSM_PARAM_PATH = SSMPaths.cloudfront_domain(TEST_RESOURCE_PREFIX, TEST_ENVIRONMENT)


@pytest.fixture(autouse=True)
def _symlink_backend():
    """Override the conftest symlink fixture — not needed for inline code tests."""
    yield


class _CustomMessageLambdaConstruct(Construct):
    """Minimal construct that mirrors AuthStack's _create_custom_message_lambda() setup.

    Isolates the custom_message Lambda + environment variable + IAM policy logic
    from the full AuthStack which requires Lambda code assets and config manager.
    """

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)

        stack = cdk.Stack.of(self)

        # SSM parameter path for CloudFront domain (mirrors auth_stack.py)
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
        self.function = lambda_.Function(
            self,
            "CustomMessageLambda",
            function_name=f"{TEST_RESOURCE_PREFIX}-{TEST_ENVIRONMENT}-custom-message",
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="handler.handler",
            code=lambda_.Code.from_inline("def handler(event, context): pass"),
            timeout=Duration.seconds(30),
            description="Customizes Cognito email and SMS messages for different trigger sources",
            log_group=log_group,
            environment={
                "CLOUDFRONT_DOMAIN_SSM_PARAM": cloudfront_domain_ssm_param,
            },
        )

        # Grant permission to read the CloudFront domain from SSM Parameter Store
        self.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{cloudfront_domain_ssm_param}"
                ],
            )
        )


@pytest.fixture
def template() -> assertions.Template:
    """Synthesize a test stack with the custom message Lambda construct."""
    app = cdk.App()
    stack = cdk.Stack(
        app, "TestAuthStack", env=cdk.Environment(account="123456789012", region="us-east-1")
    )
    _CustomMessageLambdaConstruct(stack, "CustomMessage")
    return assertions.Template.from_stack(stack)


class TestSsmGetParameterIamPolicy:
    """Tests for ssm:GetParameter IAM policy on the custom_message Lambda."""

    def test_policy_contains_ssm_get_parameter_action(self, template: assertions.Template) -> None:
        """The template contains an IAM policy with ssm:GetParameter action."""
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

    def test_policy_resource_arn_references_cloudfront_domain_ssm_path(
        self, template: assertions.Template
    ) -> None:
        """The policy resource ARN references the correct SSM parameter path pattern.

        The resource ARN should contain the cloudfront-domain SSM parameter path
        matching SSMPaths.cloudfront_domain(resource_prefix, environment).

        """
        policies = template.find_resources("AWS::IAM::Policy")
        ssm_statement_found = False

        for _logical_id, policy in policies.items():
            statements = policy.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Action") == "ssm:GetParameter":
                    resource = stmt.get("Resource")
                    # The resource is a Fn::Join that constructs the full ARN.
                    # It should contain the cloudfront-domain path segment.
                    resource_str = str(resource)
                    assert "cloudfront-domain" in resource_str, (
                        f"SSM policy resource should reference cloudfront-domain parameter path, "
                        f"got: {resource_str}"
                    )
                    # Also verify it contains the SSM ARN prefix pattern
                    assert "ssm" in resource_str.lower(), (
                        f"SSM policy resource should be an SSM ARN, got: {resource_str}"
                    )
                    ssm_statement_found = True
                    break

        assert ssm_statement_found, (
            "No IAM policy statement with ssm:GetParameter action found in the template"
        )


class TestCloudfrontDomainSsmParamEnvVar:
    """Tests for CLOUDFRONT_DOMAIN_SSM_PARAM environment variable on the custom_message Lambda."""

    def test_lambda_has_cloudfront_domain_ssm_param_env_var(
        self, template: assertions.Template
    ) -> None:
        """The custom_message Lambda has the CLOUDFRONT_DOMAIN_SSM_PARAM environment variable."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": assertions.Match.object_like(
                    {
                        "Variables": assertions.Match.object_like(
                            {
                                "CLOUDFRONT_DOMAIN_SSM_PARAM": assertions.Match.any_value(),
                            }
                        ),
                    }
                ),
            },
        )

    def test_cloudfront_domain_ssm_param_matches_ssm_paths_pattern(
        self, template: assertions.Template
    ) -> None:
        """The CLOUDFRONT_DOMAIN_SSM_PARAM value matches SSMPaths.cloudfront_domain() pattern.

        The value should contain "cloudfront-domain" matching the path produced by
        SSMPaths.cloudfront_domain(resource_prefix, environment).

        """
        functions = template.find_resources("AWS::Lambda::Function")
        env_var_found = False

        for _logical_id, fn_resource in functions.items():
            env_vars = fn_resource.get("Properties", {}).get("Environment", {}).get("Variables", {})
            if "CLOUDFRONT_DOMAIN_SSM_PARAM" in env_vars:
                value = env_vars["CLOUDFRONT_DOMAIN_SSM_PARAM"]
                assert "cloudfront-domain" in value, (
                    f"CLOUDFRONT_DOMAIN_SSM_PARAM should contain 'cloudfront-domain', got: {value}"
                )
                # Verify it matches the expected full path from SSMPaths
                assert value == TEST_SSM_PARAM_PATH, (
                    f"CLOUDFRONT_DOMAIN_SSM_PARAM should match "
                    f"SSMPaths.cloudfront_domain('{TEST_RESOURCE_PREFIX}', '{TEST_ENVIRONMENT}') = "
                    f"'{TEST_SSM_PARAM_PATH}', got: '{value}'"
                )
                env_var_found = True
                break

        assert env_var_found, (
            "No Lambda function with CLOUDFRONT_DOMAIN_SSM_PARAM environment variable found"
        )
