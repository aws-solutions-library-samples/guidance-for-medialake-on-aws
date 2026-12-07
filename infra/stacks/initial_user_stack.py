"""Initial User Provisioning stack.

Creates the initial platform administrator user in Cognito AFTER the UIStack
has deployed. This ensures the Custom Message Lambda can read the CloudFront
domain from SSM and include the login URL in the welcome email.

Deployment order: AuthStack → UIStack → InitialUserStack → UsersServiceStack
"""

from dataclasses import dataclass

from aws_cdk import Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from constants import SSMPaths
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    AwsCustomResourceWithLogGroup,
    AwsCustomResourceWithLogGroupProps,
)
from stacks.auth_stack import InitialUserConfig


@dataclass
class InitialUserStackProps:
    """Properties for InitialUserStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix for naming (e.g., "ml2")
        initial_user: Configuration for the initial user to create
    """

    environment: str
    resource_prefix: str
    initial_user: InitialUserConfig


class InitialUserStack(Stack):
    """CDK Stack for provisioning the initial platform administrator.

    This stack is separated from AuthStack to ensure it deploys AFTER
    the UIStack writes the CloudFront domain to SSM. This way, when
    AdminCreateUser triggers the Custom Message Lambda, the Lambda can
    read the CloudFront URL and include it in the welcome email.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: InitialUserStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # Look up User Pool ID from SSM (written by AuthStack)
        user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.cognito_user_pool_id(props.resource_prefix, props.environment)
        )

        # Construct User Pool ARN for IAM permissions
        user_pool_arn = f"arn:aws:cognito-idp:{self.region}:{self.account}:userpool/{user_pool_id}"

        # Provision the initial user
        self._provision_initial_user(user_pool_id, user_pool_arn, props.initial_user)

    def _provision_initial_user(
        self,
        user_pool_id: str,
        user_pool_arn: str,
        initial_user: InitialUserConfig,
    ) -> None:
        """Provision the initial user's Cognito account.

        Creates the Cognito user via AdminCreateUser (AwsCustomResource). No
        Cognito group is involved: groups are never authority. The user's access
        is seeded by UsersServiceStack (which owns the Users table and depends on
        this stack): an admin membership of ``default`` plus a direct
        ``platform-operators`` grant. The initial user email is stored in SSM for
        UsersServiceStack to pick up.

        The user is created on Create AND Update. Create-only would mean a change
        to ``cognito.initial_user.email`` (or a replaced user pool) silently
        provisions nothing: the SSM parameter below is a real CFN resource so it
        updates, but a Create-only AwsCustomResource gets an Update event it
        ignores. That drift is invisible until something downstream needs the
        user. The call swallows the "already exists" error code, so re-running
        it is a no-op — and no duplicate invitation email goes out.
        """

        # Create the Cognito user.
        #
        # The physical resource id embeds the email, so changing the configured
        # initial user makes CloudFormation treat this as a replacement and send
        # a Delete for the old physical id. There is no on_delete, so that is a
        # no-op: the previous administrator keeps their account. Deprovisioning a human is an operator decision, not a
        # side effect of editing deploy-config.yaml.
        create_user_call = cr.AwsSdkCall(
            service="CognitoIdentityServiceProvider",
            action="adminCreateUser",
            parameters={
                "UserPoolId": user_pool_id,
                "Username": initial_user.email,
                "UserAttributes": [
                    {"Name": "email", "Value": initial_user.email},
                    {"Name": "email_verified", "Value": "true"},
                    {"Name": "given_name", "Value": initial_user.first_name},
                    {"Name": "family_name", "Value": initial_user.last_name},
                    {"Name": "custom:tenant_id", "Value": "default"},
                ],
                "DesiredDeliveryMediums": ["EMAIL"],
            },
            physical_resource_id=cr.PhysicalResourceId.of(f"initial-user-{initial_user.email}"),
            # Capture the user sub from the response for downstream steps
            output_paths=["User.Attributes"],
            ignore_error_codes_matching="UsernameExistsException",
        )

        AwsCustomResourceWithLogGroup(
            self,
            "InitialUserResource",
            props=AwsCustomResourceWithLogGroupProps(
                on_create=create_user_call,
                on_update=create_user_call,
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=["cognito-idp:AdminCreateUser"],
                            resources=[user_pool_arn],
                        )
                    ]
                ),
                install_latest_aws_sdk=False,
            ),
        )

        # Store initial user email in SSM so UsersServiceStack can seed
        # the DynamoDB Users table after the table is created.
        ssm.StringParameter(
            self,
            "InitialUserEmailParam",
            parameter_name=SSMPaths.initial_user_email(
                self._props.resource_prefix, self._props.environment
            ),
            string_value=initial_user.email,
            description="Initial user email for DynamoDB tenant seeding",
        )
