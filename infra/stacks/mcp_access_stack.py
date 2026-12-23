"""McpAccessStack — the OAuth front and the Cognito app clients for MCP client families.

An interim component: it makes Cognito usable as an MCP authorization
server for Claude Desktop, Claude Code and Amazon Quick. Removable without touching the
Gateway, the user pool or the UI once Cognito supports MCP client registration itself.

What it owns:

* one **public Cognito app client per enabled family** (auth code + PKCE, rotation on,
  revocation on). At creation their callback is the front's own API URL, because the
  public (CloudFront) host does not exist yet; UIStack registers
  ``https://<domain>/oauth/callback`` on each once it does, and that is the callback the
  front uses (the sign-in cookie is bound to the public host);
* two **KMS keys**: HMAC for state/DCR ids/CSRF, symmetric for wrapping authorization codes;
* the **front Lambda** behind a REGIONAL REST API with no authorizer. Every request must
  carry ``X-Origin-Verify`` from CloudFront (checked in the handler), so the API URL is not
  a second front door — except ``/oauth/callback``, which the handler exempts from the
  origin check because the creation-time Cognito callback names the API URL;
* SSM parameters: the API hostname (UIStack routes ``/oauth/*`` and
  ``/.well-known/oauth-*`` to it), the family→client-id map (the Lambda's config), and the
  same ids as CSV (the Gateway's ``allowedClients``).

Deploy order: after AuthStack (pool, domain, X-Origin-Verify secret from ApiStack), before
AgentsServiceStack (reads the client ids) and UIStack (reads the API hostname).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm

from config.models.yaml_models import McpAccessConfig
from constants import SSMPaths
from constructs import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.core.managed_login_branding import add_managed_login_branding
from constructs.core.managed_queue import import_alarm_topic

#: Hosted callbacks per family, in addition to the front's own callback registered on
#: every family client. Cognito only ever redirects to the front; these are documented
#: here because the front's redirect policy (domain/families.py) is the thing that
#: decides where a client may be sent.
FAMILY_DISPLAY = {
    "claude": "Claude",
    "claude-code": "Claude Code",
    "quick": "Amazon Quick",
    "chatgpt": "ChatGPT",
}

_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "**/.pytest_cache"]


@dataclass
class McpAccessStackProps:
    environment: str
    resource_prefix: str
    event_bus_name: str
    mcp_access: McpAccessConfig
    deployment_name: str = "Media Lake"
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class McpAccessStack(Stack):
    #: API stage. UIStack uses it as the origin path; the Cognito callback URL includes it.
    STAGE = "prod"

    def __init__(
        self, scope: Construct, construct_id: str, props: McpAccessStackProps, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props
        prefix, env = props.resource_prefix, props.environment

        user_pool_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.cognito_user_pool_id(prefix, env)
        )
        cognito_domain = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.cognito_domain(prefix, env)
        )
        origin_verify_secret = secretsmanager.Secret.from_secret_complete_arn(
            self,
            "XOriginVerifySecret",
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.x_origin_verify_secret_arn(prefix, env)
            ),
        )
        user_pool = cognito.UserPool.from_user_pool_id(self, "UserPool", user_pool_id)

        self._api = self._create_front_api()
        api_host = cdk.Fn.join(
            "", [self._api.rest_api_id, ".execute-api.", self.region, ".amazonaws.com"]
        )
        # Creation-time callback: the API's own URL (stage included), because the public
        # CloudFront domain does not exist yet. UIStack adds https://<domain>/oauth/callback
        # once it does (custom_resources/mcp_client_callbacks), and that is the one the
        # front actually uses: the sign-in cookie lives on the public host.
        callback_url = cdk.Fn.join("", ["https://", api_host, f"/{self.STAGE}/oauth/callback"])
        self._clients = self._create_family_clients(user_pool, callback_url)
        self._mac_key, self._wrap_key = self._create_keys()

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=env, resource_prefix=prefix, event_bus_name=props.event_bus_name
            ),
        )
        client_ids_json = cdk.Fn.join(
            "",
            ["{"]
            + sum(
                (
                    (
                        [",", f'"{fam}":"', c.user_pool_client_id, '"']
                        if i
                        else [f'"{fam}":"', c.user_pool_client_id, '"']
                    )
                    for i, (fam, c) in enumerate(self._clients.items())
                ),
                [],
            )
            + ["}"],
        )
        self._front = factory.custom_function(
            "OAuthFrontFn",
            entry="backend/src/mcp_oauth_front",
            handler="api.handler.handler",
            function_name="mcp-oauth-front",
            profile=LambdaProfiles.API,
            memory_size_mb=512,
            # Claude gives discovery and token calls 10 s; one KMS + one Cognito call each.
            timeout=Duration.seconds(10),
            description="OAuth front for MCP clients — discovery, CIMD/DCR, consent, relay to Cognito",
            exclude=_EXCLUDE,
            environment_variables={
                "MCP_FRONT_HOST_SSM_PARAM": SSMPaths.cloudfront_domain(prefix, env),
                "COGNITO_DOMAIN": cognito_domain,
                "COGNITO_CLIENT_IDS": client_ids_json,
                "ENABLED_FAMILIES": ",".join(props.mcp_access.clients),
                "KMS_MAC_KEY_ID": self._mac_key.key_id,
                "KMS_WRAP_KEY_ID": self._wrap_key.key_id,
                "DEPLOYMENT_NAME": props.deployment_name,
                "X_ORIGIN_VERIFY_SECRET_ARN": origin_verify_secret.secret_arn,
            },
        )
        fn = self._front.function
        self._mac_key.grant(fn, "kms:GenerateMac", "kms:VerifyMac")
        self._wrap_key.grant_encrypt_decrypt(fn)
        origin_verify_secret.grant_read(fn)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter{SSMPaths.cloudfront_domain(prefix, env)}"
                ],
            )
        )
        self._wire_routes()
        self._publish(client_ids_json)
        self._alarms(prefix, env, props.mcp_access)

    # --- alarms ------------------------------------------------------------------
    def _alarms(self, prefix: str, env: str, cfg: McpAccessConfig) -> None:
        """Refresh reuse and token-endpoint faults.

        ``Outcome_refresh_rejected`` counts refresh grants Cognito refused with
        ``invalid_grant``. A sign-out followed by one stale retry produces one; a rotated
        token being replayed produces a run of them. Cognito does not revoke the family
        on reuse (A.3), so this alarm is the detection. Per family rather than per user:
        the front never sees who a refresh token belongs to (it is opaque to it), and
        decoding it would mean handling the token beyond forwarding it.
        """
        topic = import_alarm_topic(self, "AlarmTopic", resource_prefix=prefix, environment=env)
        for family in cfg.clients:
            metric = cloudwatch.Metric(
                namespace="MediaLake/McpOAuthFront",
                metric_name="Outcome_refresh_rejected",
                dimensions_map={"service": "mcp-oauth-front", "family": family},
                statistic="Sum",
                period=Duration.minutes(15),
            )
            alarm = cloudwatch.Alarm(
                self,
                f"RefreshReuse{family.title().replace('-', '')}",
                alarm_name=f"{prefix}-{env}-mcp-front-refresh-reuse-{family}",
                alarm_description=(
                    f"Refresh tokens for the {family} MCP client family refused by Cognito: a "
                    "rotated token is being replayed, or sessions are being revoked under "
                    "clients. Check the front's logs (outcome=refresh_rejected) and, if it "
                    "persists, revoke the family's sessions."
                ),
                metric=metric,
                threshold=3,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(cw_actions.SnsAction(topic))
        faults = cloudwatch.Alarm(
            self,
            "FrontFaults",
            alarm_name=f"{prefix}-{env}-mcp-front-faults",
            alarm_description=(
                "The MCP OAuth front is failing (Lambda errors). Sign-in and token refresh "
                "for every MCP client are affected."
            ),
            metric=self._front.function.metric_errors(period=Duration.minutes(5), statistic="Sum"),
            threshold=5,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        faults.add_alarm_action(cw_actions.SnsAction(topic))

    # --- Cognito clients ------------------------------------------------------
    def _create_family_clients(
        self, user_pool: cognito.IUserPool, callback_url: str
    ) -> dict[str, cognito.UserPoolClient]:
        clients: dict[str, cognito.UserPoolClient] = {}
        for fam in self._props.mcp_access.clients:
            client = cognito.UserPoolClient(
                self,
                f"McpClient-{fam}",
                user_pool=user_pool,
                user_pool_client_name=f"{self._props.resource_prefix}-{self._props.environment}-mcp-{fam}",
                generate_secret=False,
                # Rotation requires the refresh-token explicit flow to be absent (Cognito
                # rejects the combination), and the front never uses InitiateAuth anyway.
                auth_flows=cognito.AuthFlow(),
                o_auth=cognito.OAuthSettings(
                    flows=cognito.OAuthFlows(authorization_code_grant=True),
                    scopes=[
                        cognito.OAuthScope.OPENID,
                        cognito.OAuthScope.EMAIL,
                        cognito.OAuthScope.PROFILE,
                    ],
                    callback_urls=[callback_url],
                ),
                prevent_user_existence_errors=True,
                enable_token_revocation=True,
                access_token_validity=Duration.minutes(60),
                id_token_validity=Duration.minutes(60),
                refresh_token_validity=Duration.days(30),
            )
            cfn = client.node.default_child
            assert isinstance(cfn, cognito.CfnUserPoolClient)
            cfn.refresh_token_rotation = cognito.CfnUserPoolClient.RefreshTokenRotationProperty(
                feature="ENABLED", retry_grace_period_seconds=0
            )
            # The explicit-flows list must not be empty either; Cognito's own default.
            cfn.explicit_auth_flows = ["ALLOW_USER_SRP_AUTH"]
            # The hosted sign-in pages' style: with managed login a client that has
            # none has no pages (see ``managed_login_branding``).
            add_managed_login_branding(
                self, f"McpClient-{fam}-ManagedLoginBranding", user_pool=user_pool, client=client
            )
            clients[fam] = client
        return clients

    # --- KMS -------------------------------------------------------------------
    def _create_keys(self) -> tuple[kms.Key, kms.Key]:
        p = self._props
        mac = kms.Key(
            self,
            "StateMacKey",
            alias=f"alias/{p.resource_prefix}-{p.environment}-mcp-oauth-front-mac",
            description="OAuth front: HMAC for relay state, DCR client ids and consent CSRF",
            key_spec=kms.KeySpec.HMAC_256,
            key_usage=kms.KeyUsage.GENERATE_VERIFY_MAC,
            removal_policy=p.removal_policy,
        )
        wrap = kms.Key(
            self,
            "CodeWrapKey",
            alias=f"alias/{p.resource_prefix}-{p.environment}-mcp-oauth-front-code",
            description="OAuth front: wraps Cognito authorization codes bound to one client and redirect",
            enable_key_rotation=True,
            removal_policy=p.removal_policy,
        )
        return mac, wrap

    # --- API -------------------------------------------------------------------
    def _create_front_api(self) -> apigateway.RestApi:
        p = self._props
        access_logs = logs.LogGroup(
            self,
            "FrontAccessLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        return apigateway.RestApi(
            self,
            "OAuthFrontApi",
            rest_api_name=f"{p.resource_prefix}-{p.environment}-mcp-oauth-front",
            description="OAuth front for MCP clients — reached through CloudFront (X-Origin-Verify)",
            endpoint_types=[apigateway.EndpointType.REGIONAL],
            cloud_watch_role=False,
            # No stage prefix in the path: clients fetch /.well-known/... at the root.
            deploy_options=apigateway.StageOptions(
                stage_name=self.STAGE,
                throttling_rate_limit=50,
                throttling_burst_limit=100,
                access_log_destination=apigateway.LogGroupLogDestination(access_logs),
                access_log_format=apigateway.AccessLogFormat.json_with_standard_fields(
                    caller=False,
                    http_method=True,
                    ip=True,
                    protocol=True,
                    request_time=True,
                    resource_path=True,
                    response_length=True,
                    status=True,
                    user=False,
                ),
                # Query strings and bodies carry codes and tokens: never trace them.
                data_trace_enabled=False,
                logging_level=apigateway.MethodLoggingLevel.ERROR,
                metrics_enabled=True,
            ),
        )

    def _wire_routes(self) -> None:
        integration = apigateway.LambdaIntegration(self._front.function, proxy=True)
        none = apigateway.AuthorizationType.NONE
        root = self._api.root
        wk = root.add_resource(".well-known")
        prm = wk.add_resource("oauth-protected-resource")
        prm.add_method("GET", integration, authorization_type=none)
        prm.add_resource("mcp").add_method("GET", integration, authorization_type=none)
        wk.add_resource("oauth-authorization-server").add_method(
            "GET", integration, authorization_type=none
        )
        oauth = root.add_resource("oauth")
        for name, method in (
            ("register", "POST"),
            ("authorize", "GET"),
            ("callback", "GET"),
            ("consent", "POST"),
            ("token", "POST"),
            ("revoke", "POST"),
        ):
            oauth.add_resource(name).add_method(method, integration, authorization_type=none)

    # --- SSM -------------------------------------------------------------------
    def _publish(self, client_ids_json: str) -> None:
        p = self._props
        ssm.StringParameter(
            self,
            "FrontApiDomainParam",
            parameter_name=SSMPaths.mcp_front_api_domain(p.resource_prefix, p.environment),
            string_value=cdk.Fn.join(
                "", [self._api.rest_api_id, ".execute-api.", self.region, ".amazonaws.com"]
            ),
            description=f"OAuth front API hostname; UIStack origin (path /{self.STAGE}) for /oauth/* and /.well-known/oauth-*",
        )
        ssm.StringParameter(
            self,
            "ClientIdsParam",
            parameter_name=SSMPaths.mcp_client_ids(p.resource_prefix, p.environment),
            string_value=client_ids_json,
            description="MCP client families -> Cognito app client ids",
        )
        ssm.StringParameter(
            self,
            "ClientIdsCsvParam",
            parameter_name=SSMPaths.mcp_client_ids_csv(p.resource_prefix, p.environment),
            string_value=cdk.Fn.join(",", [c.user_pool_client_id for c in self._clients.values()]),
            description="MCP client Cognito app client ids, for the Gateway's allowedClients",
        )
        cdk.CfnOutput(self, "OAuthFrontApiUrl", value=self._api.url)
        cdk.CfnOutput(self, "McpClientFamilies", value=json.dumps(p.mcp_access.clients))

    @property
    def front_api(self) -> apigateway.RestApi:
        return self._api
