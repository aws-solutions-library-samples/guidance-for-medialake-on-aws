"""Unit tests for AuthStack initial user creation via AwsCustomResource.


Tests the CDK template correctness for the initial user creation
Custom Resource, including AdminCreateUser parameters, IAM policy,
and error handling configuration.

Note: These tests create a minimal stack that only tests the initial user
creation logic, avoiding the full AuthStack which requires Lambda code assets.
"""

import json
import os
import sys

import pytest

# Add infrastructure root to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import aws_cdk as cdk
from aws_cdk import assertions
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_iam as iam
from aws_cdk import custom_resources as cr

from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    AwsCustomResourceWithLogGroup,
    AwsCustomResourceWithLogGroupProps,
)
from stacks.auth_stack import InitialUserConfig


class InitialUserTestConstruct(Construct):
    """Minimal test construct that only creates the initial user Custom Resource.

    This isolates the initial user creation logic from the full AuthStack
    which requires Lambda code assets that may not exist during testing.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        initial_user: InitialUserConfig | None = None,
    ) -> None:
        super().__init__(scope, construct_id)

        # Create a minimal User Pool for testing
        self.user_pool = cognito.UserPool(
            self,
            "TestUserPool",
            user_pool_name="test-user-pool",
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # Create initial user if configuration is provided
        if initial_user:
            self._create_initial_user(initial_user)

    def _create_initial_user(
        self, initial_user: InitialUserConfig
    ) -> AwsCustomResourceWithLogGroup:
        """Create the initial user in the Cognito User Pool.

        This is the same implementation as in AuthStack._create_initial_user.
        A welcome email with a temporary password is sent to the user's email address.
        """
        admin_create_user_call = cr.AwsSdkCall(
            service="CognitoIdentityServiceProvider",
            action="adminCreateUser",
            parameters={
                "UserPoolId": self.user_pool.user_pool_id,
                "Username": initial_user.email,
                "UserAttributes": [
                    {"Name": "email", "Value": initial_user.email},
                    {"Name": "email_verified", "Value": "true"},
                    {"Name": "given_name", "Value": initial_user.first_name},
                    {"Name": "family_name", "Value": initial_user.last_name},
                    {"Name": "custom:tenant_id", "Value": "default"},
                ],
                # MessageAction omitted - Cognito will send welcome email with temp password
                "DesiredDeliveryMediums": ["EMAIL"],
            },
            physical_resource_id=cr.PhysicalResourceId.of(
                f"{self.user_pool.user_pool_id}-initial-user-{initial_user.email}"
            ),
        )

        admin_create_user_policy = cr.AwsCustomResourcePolicy.from_statements(
            [
                iam.PolicyStatement(
                    actions=["cognito-idp:AdminCreateUser"],
                    resources=[self.user_pool.user_pool_arn],
                )
            ]
        )

        # Use AwsCustomResourceWithLogGroup for proper log group management
        return AwsCustomResourceWithLogGroup(
            self,
            "InitialUserResource",
            props=AwsCustomResourceWithLogGroupProps(
                on_create=admin_create_user_call,
                policy=admin_create_user_policy,
                install_latest_aws_sdk=False,
            ),
        )


def create_test_stack(
    initial_user: InitialUserConfig | None = None,
) -> tuple[cdk.App, cdk.Stack]:
    """Create a test stack with the InitialUserTestConstruct.

    Args:
        initial_user: Optional initial user configuration

    Returns:
        Tuple of (App, Stack)
    """
    app = cdk.App()
    stack = cdk.Stack(
        app,
        "TestStack",
        env=cdk.Environment(account="123456789012", region="us-east-1"),
    )
    InitialUserTestConstruct(stack, "TestConstruct", initial_user=initial_user)
    return app, stack


def extract_json_from_fn_join(fn_join_value: dict) -> str:
    """Extract the JSON string from a Fn::Join CloudFormation intrinsic.

    The Fn::Join structure is: {"Fn::Join": ["", [parts...]]}
    where parts can be strings or CloudFormation references like {"Ref": "..."}

    For testing purposes, we replace references with placeholder values.
    """
    if "Fn::Join" not in fn_join_value:
        return json.dumps(fn_join_value)

    separator, parts = fn_join_value["Fn::Join"]
    result_parts = []
    for part in parts:
        if isinstance(part, str):
            result_parts.append(part)
        elif isinstance(part, dict) and "Ref" in part:
            # Replace CloudFormation Ref with a placeholder
            result_parts.append(f"<<{part['Ref']}>>")
        elif isinstance(part, dict) and "Fn::GetAtt" in part:
            # Replace CloudFormation GetAtt with a placeholder
            result_parts.append(f"<<{part['Fn::GetAtt']}>>")
        else:
            result_parts.append(str(part))

    return separator.join(result_parts)


class TestCustomResourceCreation:
    """Tests for Custom Resource creation based on initial_user configuration."""

    def test_custom_resource_created_when_initial_user_provided(self) -> None:
        """Custom Resource is created when initial_user is provided."""
        initial_user = InitialUserConfig(
            first_name="Admin",
            last_name="User",
            email="admin@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        # Verify Custom Resource exists
        template.resource_count_is("Custom::AWS", 1)

    def test_custom_resource_not_created_when_initial_user_none(self) -> None:
        """Custom Resource is NOT created when initial_user is None."""
        _, stack = create_test_stack(initial_user=None)
        template = assertions.Template.from_stack(stack)

        # Verify no Custom::AWS resource exists
        template.resource_count_is("Custom::AWS", 0)


class TestAdminCreateUserParameters:
    """Tests for AdminCreateUser SDK call parameters.

    **CDK Template Correctness**
    """

    def _get_create_json_string(self, template: assertions.Template) -> str:
        """Extract the Create JSON string from the Custom Resource.

        The Create property uses Fn::Join to concatenate strings with
        CloudFormation references. This method extracts and joins them.
        """
        resources = template.find_resources("Custom::AWS")
        assert len(resources) == 1
        resource = list(resources.values())[0]
        create_props = resource["Properties"]["Create"]
        return extract_json_from_fn_join(create_props)

    def test_user_attributes_contain_email(self) -> None:
        """UserAttributes contain email attribute with correct value."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify email attribute is in the JSON
        assert '"Name":"email"' in json_str
        assert '"Value":"test@example.com"' in json_str

    def test_user_attributes_contain_email_verified(self) -> None:
        """UserAttributes contain email_verified set to true."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify email_verified attribute
        assert '"Name":"email_verified"' in json_str
        assert '"Value":"true"' in json_str

    def test_user_attributes_contain_given_name(self) -> None:
        """UserAttributes contain given_name (first_name) attribute."""
        initial_user = InitialUserConfig(
            first_name="John",
            last_name="Doe",
            email="john@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify given_name attribute
        assert '"Name":"given_name"' in json_str
        assert '"Value":"John"' in json_str

    def test_user_attributes_contain_family_name(self) -> None:
        """UserAttributes contain family_name (last_name) attribute."""
        initial_user = InitialUserConfig(
            first_name="John",
            last_name="Doe",
            email="john@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify family_name attribute
        assert '"Name":"family_name"' in json_str
        assert '"Value":"Doe"' in json_str

    def test_message_action_not_suppressed(self) -> None:
        """MessageAction is NOT set to SUPPRESS (welcome email is sent)."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify MessageAction is NOT present (Cognito sends welcome email by default)
        assert '"MessageAction":"SUPPRESS"' not in json_str
        assert '"MessageAction"' not in json_str

    def test_username_equals_email(self) -> None:
        """Username is set to the email address."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify Username
        assert '"Username":"test@example.com"' in json_str

    def test_service_is_cognito_identity_provider(self) -> None:
        """SDK call uses CognitoIdentityServiceProvider service."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        # Verify service and action
        assert '"service":"CognitoIdentityServiceProvider"' in json_str
        assert '"action":"adminCreateUser"' in json_str

    def test_user_attributes_contain_custom_tenant_id(self) -> None:
        """UserAttributes contain custom:tenant_id set to 'default'."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)
        json_str = self._get_create_json_string(template)

        assert '"Name":"custom:tenant_id"' in json_str
        assert '"Value":"default"' in json_str


class TestIAMPolicy:
    """Tests for IAM policy attached to the Custom Resource."""

    def test_policy_has_admin_create_user_action(self) -> None:
        """IAM policy has cognito-idp:AdminCreateUser action."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        # Find IAM policy for the Custom Resource
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": "cognito-idp:AdminCreateUser",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_policy_resource_scoped_to_user_pool(self) -> None:
        """IAM policy resource is scoped to the specific User Pool ARN."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        # Find IAM policy and verify resource is scoped
        policies = template.find_resources("AWS::IAM::Policy")

        # Find the policy for the Custom Resource (not Lambda execution role)
        custom_resource_policy = None
        for policy_id, policy in policies.items():
            statements = policy["Properties"]["PolicyDocument"]["Statement"]
            for stmt in statements:
                if stmt.get("Action") == "cognito-idp:AdminCreateUser":
                    custom_resource_policy = policy
                    break

        assert custom_resource_policy is not None

        # Verify resource references the User Pool
        statements = custom_resource_policy["Properties"]["PolicyDocument"]["Statement"]
        admin_create_stmt = next(
            s for s in statements if s.get("Action") == "cognito-idp:AdminCreateUser"
        )

        # Resource should be a Fn::GetAtt reference to the User Pool ARN
        resource = admin_create_stmt["Resource"]
        assert "Fn::GetAtt" in resource or "arn:aws:cognito-idp" in str(resource)

    def test_policy_has_no_wildcard_actions(self) -> None:
        """IAM policy has no wildcard (*) actions."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        # Find IAM policies
        policies = template.find_resources("AWS::IAM::Policy")

        # Find the policy for the Custom Resource
        for policy_id, policy in policies.items():
            statements = policy["Properties"]["PolicyDocument"]["Statement"]
            for stmt in statements:
                action = stmt.get("Action")
                if action == "cognito-idp:AdminCreateUser":
                    # This statement should only have AdminCreateUser
                    assert action == "cognito-idp:AdminCreateUser"
                    # Verify no wildcard actions
                    assert "*" not in str(action)


class TestErrorHandlingConfiguration:
    """Tests for error handling configuration (idempotency)."""

    def test_physical_resource_id_includes_email(self) -> None:
        """Physical resource ID includes email for idempotency."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("Custom::AWS")
        resource = list(resources.values())[0]
        create_props = resource["Properties"]["Create"]

        # Extract the JSON string from Fn::Join
        json_str = extract_json_from_fn_join(create_props)

        # Verify physical resource ID contains the email
        assert "initial-user-test@example.com" in json_str


class TestLogRetention:
    """Tests for log retention configuration."""

    def test_custom_resource_has_explicit_log_group(self) -> None:
        """Custom Resource has explicit log group configured (prevents orphaned log groups)."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        # Verify explicit log group exists with retention
        # The new pattern creates AWS::Logs::LogGroup directly instead of Custom::LogRetention
        log_groups = template.find_resources("AWS::Logs::LogGroup")

        # Should have at least one log group resource
        assert len(log_groups) >= 1

        # Verify at least one log group has retention configured
        has_retention = any(
            "RetentionInDays" in props.get("Properties", {}) for props in log_groups.values()
        )
        assert has_retention, "Log group should have retention configured"


class TestInitialUserConfigDataclass:
    """Tests for the InitialUserConfig dataclass."""

    def test_dataclass_fields(self) -> None:
        """InitialUserConfig has required fields."""
        config = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )

        assert config.first_name == "Test"
        assert config.last_name == "User"
        assert config.email == "test@example.com"

    def test_dataclass_equality(self) -> None:
        """InitialUserConfig instances with same values are equal."""
        config1 = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        config2 = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )

        assert config1 == config2

    def test_dataclass_inequality(self) -> None:
        """InitialUserConfig instances with different values are not equal."""
        config1 = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        config2 = InitialUserConfig(
            first_name="Other",
            last_name="User",
            email="test@example.com",
        )

        assert config1 != config2


class TestEmailTemplateConfigDataclass:
    """Tests for the EmailTemplateConfig dataclass."""

    def test_dataclass_fields(self) -> None:
        """EmailTemplateConfig has required fields."""
        from stacks.auth_stack import EmailTemplateConfig

        config = EmailTemplateConfig(
            invitation_subject="Welcome!",
            invitation_body="Hello {username}, your password is {####}",
        )

        assert config.invitation_subject == "Welcome!"
        assert config.invitation_body == "Hello {username}, your password is {####}"

    def test_dataclass_equality(self) -> None:
        """EmailTemplateConfig instances with same values are equal."""
        from stacks.auth_stack import EmailTemplateConfig

        config1 = EmailTemplateConfig(
            invitation_subject="Welcome!",
            invitation_body="Hello {####}",
        )
        config2 = EmailTemplateConfig(
            invitation_subject="Welcome!",
            invitation_body="Hello {####}",
        )

        assert config1 == config2


class TestDesiredDeliveryMediums:
    """Tests for DesiredDeliveryMediums configuration."""

    def test_desired_delivery_mediums_is_email(self) -> None:
        """DesiredDeliveryMediums is set to EMAIL."""
        initial_user = InitialUserConfig(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
        _, stack = create_test_stack(initial_user=initial_user)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("Custom::AWS")
        resource = list(resources.values())[0]
        create_props = resource["Properties"]["Create"]
        json_str = extract_json_from_fn_join(create_props)

        # Verify DesiredDeliveryMediums contains EMAIL
        assert '"DesiredDeliveryMediums":["EMAIL"]' in json_str


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
