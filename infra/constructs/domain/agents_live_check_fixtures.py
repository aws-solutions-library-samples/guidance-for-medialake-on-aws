"""Dev-only live-check fixtures.

Built only when ``agents.live_check_fixtures_enabled`` is true, which no
committed environment file sets. What it builds:

* two MCP fixture functions from ``workers/live_check_mcp`` (echo and fault),
  each with a function URL and reserved concurrency
  ``LIVE_CHECK_FIXTURE_RESERVED_CONCURRENCY``, through a second
  ``LambdaFactory`` with ``enable_function_alarms=False``, because the live check
  throttles the fault function on purpose;
* the fixture key secret, with a CloudFormation-generated name and value;
* the fixture OAuth client on the imported user pool;
* their SSM values.

EXPOSURE. The function URLs have ``auth_type`` ``NONE``: a gateway MCP server
target calls with an API key or an OAuth bearer, not SigV4. The handler's
credential check is the only gate, and it refuses everything without the
fixture's credential (``401``, nothing echoed). Anyone on the internet who holds
the fixture key, or a token from the fixture client, can call ``echo_headers``,
which returns no credential value. Reserved concurrency caps what a flood can
draw. The switch exists so this is never deployed by accident.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm

from constants import AgentsServiceConstants, SSMPaths

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.authorizer_deps_layer import AuthorizerDepsLayerConstruct
from ..compute.lambda_profiles import LambdaProfiles

#: The OAuth client's one callback. The live check never completes a consent
#: on this client, so the callback is never used.
OAUTH_CALLBACK = "http://localhost/agents-live-check"


@dataclass
class LiveCheckFixturesProps:
    environment: str
    resource_prefix: str
    event_bus_name: str
    cognito_user_pool_id: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class LiveCheckFixtures(Construct):
    def __init__(
        self, scope: Construct, construct_id: str, *, props: LiveCheckFixturesProps
    ) -> None:
        super().__init__(scope, construct_id)
        prefix, env = props.resource_prefix, props.environment

        self.key_secret = secretsmanager.Secret(
            self,
            "FixtureKey",
            description="Live-check fixture API key (dev only; generated, never in a template)",
            removal_policy=props.removal_policy,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                exclude_punctuation=True, password_length=48
            ),
        )

        pool = cognito.UserPool.from_user_pool_id(self, "Pool", props.cognito_user_pool_id)
        self.oauth_client = pool.add_client(
            "FixtureOAuthClient",
            user_pool_client_name=f"{prefix}-{env}-agents-live-check-3lo",
            generate_secret=True,
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID],
                callback_urls=[OAUTH_CALLBACK],
            ),
            auth_flows=cognito.AuthFlow(),
            prevent_user_existence_errors=True,
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
        )

        factory = LambdaFactory(
            self,
            "FixtureFactory",
            props=LambdaFactoryProps(
                environment=env,
                resource_prefix=prefix,
                event_bus_name=props.event_bus_name,
                # The live check throttles the fault function on purpose; no
                # -errors or -throttles alarm may fire on that.
                enable_function_alarms=False,
            ),
        )
        jwt_layer = AuthorizerDepsLayerConstruct.from_ssm_lookup(
            self, "AuthorizerDepsLayer", environment=env, resource_prefix=prefix
        )

        self.functions: dict[str, lambda_.IFunction] = {}
        self.urls: dict[str, lambda_.FunctionUrl] = {}
        for key, name in (
            ("echo", "agents-live-check-mcp"),
            ("fault", "agents-live-check-mcp-fault"),
        ):
            construct = factory.worker_function(
                f"Fixture{key.title()}Fn",
                entry="backend/src/agents/workers/live_check_mcp",
                handler="handler.handler",
                function_name=name,
                description=f"Dev-only live-check MCP fixture ({key})",
                profile=LambdaProfiles.API,
                include_shared_utilities_layer=False,
                layers_extra=[jwt_layer],
                reserved_concurrent_executions=(
                    AgentsServiceConstants.LIVE_CHECK_FIXTURE_RESERVED_CONCURRENCY
                ),
                environment_variables={
                    "LIVE_CHECK_FIXTURE_KEY_SECRET_ARN": self.key_secret.secret_arn,
                    "COGNITO_USER_POOL_ID": props.cognito_user_pool_id,
                    "LIVE_CHECK_OAUTH_CLIENT_ID": self.oauth_client.user_pool_client_id,
                },
            )
            fn = construct.function
            # Exactly GetSecretValue on the fixture key.
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    sid="ReadFixtureKey",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[self.key_secret.secret_arn],
                )
            )
            url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)
            self.functions[key] = fn
            self.urls[key] = url
            ssm.StringParameter(
                self,
                f"Fixture{key.title()}UrlParam",
                parameter_name=SSMPaths.agents_live_check(prefix, env, f"{key}-url"),
                string_value=url.url,
                description=f"Live-check fixture MCP server URL ({key})",
            )
            CfnOutput(self, f"Fixture{key.title()}Url", value=url.url)

        ssm.StringParameter(
            self,
            "FixtureKeySecretArnParam",
            parameter_name=SSMPaths.agents_live_check(prefix, env, "key-secret-arn"),
            string_value=self.key_secret.secret_arn,
            description="ARN of the live-check fixture key secret",
        )
        ssm.StringParameter(
            self,
            "FixtureOAuthClientIdParam",
            parameter_name=SSMPaths.agents_live_check(prefix, env, "oauth-client-id"),
            string_value=self.oauth_client.user_pool_client_id,
            description="Client id of the live-check fixture OAuth client",
        )


def publish_fixtures_switch(
    scope: Construct, *, resource_prefix: str, environment: str, enabled: bool
) -> None:
    """``/{prefix}/{env}/agents/live-check/fixtures-enabled``, written on every deploy."""
    ssm.StringParameter(
        scope,
        "LiveCheckFixturesEnabledParam",
        parameter_name=SSMPaths.agents_live_check_fixtures_enabled(resource_prefix, environment),
        string_value="true" if enabled else "false",
        description="Whether the dev-only live-check fixtures are deployed",
    )
