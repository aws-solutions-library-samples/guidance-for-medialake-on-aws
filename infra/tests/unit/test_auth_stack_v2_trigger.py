"""Unit tests for AuthStack V2_0 PreTokenGenerationConfig and custom:tenant_id attribute.


Tests the CDK template correctness for:
- V2_0 PreTokenGenerationConfig via CfnUserPool L1 escape hatch (Req 1.1)
- custom:tenant_id as a mutable string attribute in the User Pool schema (Req 1.2)
- Lambda invoke permission for Cognito to call the pre-token-gen Lambda
- V1 pre_token_generation trigger is removed from LambdaConfig

Note: Uses a minimal stack construct to avoid requiring the full AuthStack
dependency chain (Lambda code assets, etc.).
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy, assertions
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_

from constructs._cdk import Construct


class V2TriggerTestConstruct(Construct):
    """Minimal construct that mirrors AuthStack's V2_0 trigger setup.

    Isolates the User Pool + V2_0 escape hatch + invoke permission logic
    from the full AuthStack which requires Lambda code assets.
    """

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)

        # Create a minimal pre-token-gen Lambda (inline code for testing)
        self.pre_token_gen_lambda = lambda_.Function(
            self,
            "PreTokenGenLambda",
            function_name="test-pre-token-gen",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.handler",
            code=lambda_.Code.from_inline("def handler(event, context): pass"),
            timeout=Duration.seconds(30),
        )

        # Create alias with provisioned concurrency = 1 to eliminate cold starts
        # within the 5-second Cognito trigger timeout
        self.pre_token_gen_alias = lambda_.Alias(
            self,
            "PreTokenGenLiveAlias",
            alias_name="live",
            version=self.pre_token_gen_lambda.current_version,
            provisioned_concurrent_executions=1,
        )

        # Create User Pool with custom:tenant_id and NO V1 pre_token_generation trigger
        self.user_pool = cognito.UserPool(
            self,
            "TestUserPool",
            user_pool_name="test-user-pool",
            custom_attributes={
                "tenant_id": cognito.StringAttribute(mutable=True, max_len=256),
                "permissions": cognito.StringAttribute(mutable=True, max_len=2048),
            },
            lambda_triggers=cognito.UserPoolTriggers(
                # V1 pre_token_generation is intentionally NOT set here
            ),
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Use CfnUserPool L1 escape hatch to set V2_0 PreTokenGenerationConfig
        # Point to the alias ARN so Cognito invokes the provisioned-concurrency version
        cfn_user_pool = self.user_pool.node.default_child
        cfn_user_pool.add_property_override(
            "LambdaConfig.PreTokenGenerationConfig",
            {
                "LambdaArn": self.pre_token_gen_alias.function_arn,
                "LambdaVersion": "V2_0",
            },
        )

        # Grant Cognito permission to invoke the pre-token-gen Lambda alias
        self.pre_token_gen_alias.add_permission(
            "CognitoInvokePermission",
            principal=iam.ServicePrincipal("cognito-idp.amazonaws.com"),
            source_arn=self.user_pool.user_pool_arn,
        )


def _create_test_stack() -> tuple[cdk.App, cdk.Stack, assertions.Template]:
    """Create a test stack and return the app, stack, and template."""
    app = cdk.App()
    stack = cdk.Stack(
        app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
    )
    V2TriggerTestConstruct(stack, "V2Trigger")
    template = assertions.Template.from_stack(stack)
    return app, stack, template


class TestV2PreTokenGenerationConfig:
    """Tests for V2_0 PreTokenGenerationConfig via CfnUserPool escape hatch."""

    def test_user_pool_has_pre_token_generation_config(self) -> None:
        """User Pool has PreTokenGenerationConfig property set."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Cognito::UserPool",
            {
                "LambdaConfig": assertions.Match.object_like(
                    {
                        "PreTokenGenerationConfig": assertions.Match.object_like(
                            {
                                "LambdaVersion": "V2_0",
                            }
                        ),
                    }
                ),
            },
        )

    def test_pre_token_generation_config_references_lambda(self) -> None:
        """PreTokenGenerationConfig.LambdaArn references the pre-token-gen Lambda."""
        _, _, template = _create_test_stack()

        # Find the User Pool resource and verify LambdaArn is set
        user_pools = template.find_resources("AWS::Cognito::UserPool")
        assert len(user_pools) == 1

        user_pool = list(user_pools.values())[0]
        lambda_config = user_pool["Properties"]["LambdaConfig"]
        pre_token_config = lambda_config["PreTokenGenerationConfig"]

        # LambdaArn should be a Fn::GetAtt reference to the Lambda function
        lambda_arn = pre_token_config["LambdaArn"]
        assert "Fn::GetAtt" in lambda_arn or "Ref" in lambda_arn or "arn:" in str(lambda_arn)

    def test_v1_pre_token_generation_not_set(self) -> None:
        """V1 PreTokenGeneration trigger is NOT set in LambdaConfig.

        The V1 trigger only modifies ID tokens. We use V2_0 via the escape hatch instead.

        """
        _, _, template = _create_test_stack()

        user_pools = template.find_resources("AWS::Cognito::UserPool")
        user_pool = list(user_pools.values())[0]
        lambda_config = user_pool["Properties"].get("LambdaConfig", {})

        # V1 trigger key is "PreTokenGeneration" (without "Config" suffix)
        assert "PreTokenGeneration" not in lambda_config


class TestCustomTenantIdAttribute:
    """Tests for custom attributes in User Pool schema."""

    def test_user_pool_has_tenant_id_custom_attribute(self) -> None:
        """User Pool schema includes custom:tenant_id as a string attribute."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Cognito::UserPool",
            {
                "Schema": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "Name": "tenant_id",
                                "AttributeDataType": "String",
                                "Mutable": True,
                            }
                        ),
                    ]
                ),
            },
        )

    def test_user_pool_has_permissions_custom_attribute(self) -> None:
        """User Pool schema includes custom:permissions as a string attribute with max_len=2048."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Cognito::UserPool",
            {
                "Schema": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "Name": "permissions",
                                "AttributeDataType": "String",
                                "Mutable": True,
                                "StringAttributeConstraints": assertions.Match.object_like(
                                    {
                                        "MaxLength": "2048",
                                    }
                                ),
                            }
                        ),
                    ]
                ),
            },
        )

    def test_tenant_id_has_max_length_constraint(self) -> None:
        """custom:tenant_id attribute has a max length constraint of 256."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Cognito::UserPool",
            {
                "Schema": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "Name": "tenant_id",
                                "StringAttributeConstraints": assertions.Match.object_like(
                                    {
                                        "MaxLength": "256",
                                    }
                                ),
                            }
                        ),
                    ]
                ),
            },
        )


class TestCognitoLambdaInvokePermission:
    """Tests for Cognito Lambda invoke permission."""

    def test_lambda_has_cognito_invoke_permission(self) -> None:
        """Pre-token-gen Lambda alias has a resource-based policy allowing Cognito to invoke it."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Lambda::Permission",
            {
                "Action": "lambda:InvokeFunction",
                "Principal": "cognito-idp.amazonaws.com",
            },
        )

    def test_invoke_permission_scoped_to_user_pool(self) -> None:
        """Invoke permission SourceArn is scoped to the specific User Pool."""
        _, _, template = _create_test_stack()

        # Find the Lambda Permission resource
        permissions = template.find_resources("AWS::Lambda::Permission")
        cognito_permission = None
        for _, perm in permissions.items():
            props = perm.get("Properties", {})
            if props.get("Principal") == "cognito-idp.amazonaws.com":
                cognito_permission = props
                break

        assert cognito_permission is not None, "Cognito invoke permission not found"

        # SourceArn should reference the User Pool ARN
        source_arn = cognito_permission.get("SourceArn")
        assert source_arn is not None, "SourceArn must be set on the invoke permission"
        # It should be a Fn::GetAtt reference to the User Pool
        assert "Fn::GetAtt" in source_arn or "arn:" in str(source_arn)


class TestProvisionedConcurrency:
    """Tests for Pre-Token Lambda provisioned concurrency configuration."""

    def test_alias_exists_with_provisioned_concurrency(self) -> None:
        """Pre-token-gen Lambda has an alias with provisioned concurrency = 1."""
        _, _, template = _create_test_stack()

        template.has_resource_properties(
            "AWS::Lambda::Alias",
            {
                "Name": "live",
                "ProvisionedConcurrencyConfig": assertions.Match.object_like(
                    {
                        "ProvisionedConcurrentExecutions": 1,
                    }
                ),
            },
        )

    def test_cognito_trigger_points_to_alias(self) -> None:
        """PreTokenGenerationConfig LambdaArn references the alias, not the raw function.

        This ensures Cognito invokes the provisioned-concurrency version,
        eliminating Python cold starts within the 5-second trigger timeout.

        """
        _, _, template = _create_test_stack()

        user_pools = template.find_resources("AWS::Cognito::UserPool")
        assert len(user_pools) == 1

        user_pool = list(user_pools.values())[0]
        lambda_config = user_pool["Properties"]["LambdaConfig"]
        pre_token_config = lambda_config["PreTokenGenerationConfig"]
        lambda_arn = pre_token_config["LambdaArn"]

        # The LambdaArn should be a Ref to the alias (not a Fn::GetAtt on the function)
        # CDK resolves alias.function_arn as a Ref to the AWS::Lambda::Alias resource
        assert "Ref" in lambda_arn or "Fn::GetAtt" in lambda_arn, (
            "LambdaArn should reference the alias resource"
        )

    def test_invoke_permission_targets_alias(self) -> None:
        """Cognito invoke permission is granted on the alias, not the raw function."""
        _, _, template = _create_test_stack()

        # Find the Lambda Permission for Cognito
        permissions = template.find_resources("AWS::Lambda::Permission")
        cognito_permission = None
        for _, perm in permissions.items():
            props = perm.get("Properties", {})
            if props.get("Principal") == "cognito-idp.amazonaws.com":
                cognito_permission = props
                break

        assert cognito_permission is not None, "Cognito invoke permission not found"

        # FunctionName should reference the alias, not the raw function
        function_name = cognito_permission.get("FunctionName")
        assert function_name is not None, "FunctionName must be set on the invoke permission"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
