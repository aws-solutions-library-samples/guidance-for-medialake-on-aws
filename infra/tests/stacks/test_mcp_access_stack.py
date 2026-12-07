"""CDK assertion tests for McpAccessStack and the MCP CloudFront behaviors."""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from config.models.yaml_models import McpAccessConfig
from stacks.mcp_access_stack import McpAccessStack, McpAccessStackProps

ENV = Environment(account="123456789012", region="us-east-1")


def _template(cfg: McpAccessConfig | None = None) -> Template:
    stack = McpAccessStack(
        App(),
        "Mcp-dev",
        props=McpAccessStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            mcp_access=cfg or McpAccessConfig(),
            deployment_name="Example News",
        ),
        env=ENV,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> Template:
    return _template()


def test_one_public_rotating_client_per_enabled_family(template):
    template.resource_count_is("AWS::Cognito::UserPoolClient", 2)
    template.has_resource_properties(
        "AWS::Cognito::UserPoolClient",
        {
            "ClientName": "mlake-dev-mcp-claude",
            "GenerateSecret": False,
            "AllowedOAuthFlows": ["code"],
            "AllowedOAuthScopes": Match.array_with(["openid", "email", "profile"]),
            "EnableTokenRevocation": True,
            "RefreshTokenRotation": {"Feature": "ENABLED", "RetryGracePeriodSeconds": 0},
            # Rotation forbids ALLOW_REFRESH_TOKEN_AUTH; the front never uses InitiateAuth.
            "ExplicitAuthFlows": Match.not_(Match.array_with(["ALLOW_REFRESH_TOKEN_AUTH"])),
            # The only callback is the front's own API URL: Cognito never depends on the
            # public (CloudFront) host name.
            "CallbackURLs": Match.array_with(
                [
                    Match.object_like(
                        {
                            "Fn::Join": Match.array_with(
                                [
                                    Match.array_with(
                                        [Match.string_like_regexp(".*/prod/oauth/callback")]
                                    )
                                ]
                            )
                        }
                    )
                ]
            ),
        },
    )


def test_quick_family_is_opt_in():
    t = _template(McpAccessConfig(clients=["claude", "claude-code", "quick"]))
    t.resource_count_is("AWS::Cognito::UserPoolClient", 3)
    t.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Environment": {
                "Variables": Match.object_like({"ENABLED_FAMILIES": "claude,claude-code,quick"})
            }
        },
    )


def test_keys_are_hmac_and_symmetric(template):
    template.has_resource_properties(
        "AWS::KMS::Key", {"KeySpec": "HMAC_256", "KeyUsage": "GENERATE_VERIFY_MAC"}
    )
    template.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})
    template.resource_count_is("AWS::KMS::Key", 2)


def test_front_api_is_regional_unauthorized_and_never_traces_payloads(template):
    template.has_resource_properties(
        "AWS::ApiGateway::RestApi", {"EndpointConfiguration": {"Types": ["REGIONAL"]}}
    )
    methods = template.find_resources("AWS::ApiGateway::Method")
    assert len(methods) == 9
    assert all(m["Properties"]["AuthorizationType"] == "NONE" for m in methods.values())
    template.has_resource_properties(
        "AWS::ApiGateway::Stage",
        {
            "StageName": "prod",
            "MethodSettings": Match.array_with(
                [Match.object_like({"DataTraceEnabled": False, "LoggingLevel": "ERROR"})]
            ),
        },
    )


def test_front_lambda_env_and_least_privilege(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "api.handler.handler",
            "Timeout": 10,
            "Environment": {
                "Variables": Match.object_like(
                    {
                        "MCP_FRONT_HOST_SSM_PARAM": "/mlake/dev/cloudfront-domain",
                        "DEPLOYMENT_NAME": "Example News",
                        "ENABLED_FAMILIES": "claude,claude-code",
                    }
                )
            },
        },
    )
    policies = template.find_resources("AWS::IAM::Policy")
    actions = {
        a
        for p in policies.values()
        for st in p["Properties"]["PolicyDocument"]["Statement"]
        for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])
    }
    assert {
        "kms:GenerateMac",
        "kms:VerifyMac",
        "kms:Decrypt",
        "kms:Encrypt",
        "ssm:GetParameter",
    } <= actions
    assert not any(a.startswith("cognito-idp:") for a in actions), (
        "the front needs no Cognito admin API"
    )


def test_publishes_the_three_parameters(template):
    names = {
        p["Properties"]["Name"] for p in template.find_resources("AWS::SSM::Parameter").values()
    }
    assert names == {
        "/mlake/dev/mcp/oauth-front/api-domain",
        "/mlake/dev/mcp/oauth-front/client-ids",
        "/mlake/dev/mcp/oauth-front/client-ids-csv",
    }


def test_config_rejects_duplicates_and_bad_cidrs():
    with pytest.raises(ValueError):
        McpAccessConfig(clients=["claude", "claude"])
    with pytest.raises(ValueError):
        McpAccessConfig(vendor_cidrs=["160.79.104.0/33"])
    with pytest.raises(ValueError):
        McpAccessConfig(clients=["cursor"])  # type: ignore[list-item]


def test_refresh_reuse_and_fault_alarms(template):
    """A rejected refresh is the signature of a replayed rotated token."""
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    by_name = {a["Properties"]["AlarmName"]: a["Properties"] for a in alarms.values()}
    reuse = [n for n in by_name if "refresh-reuse" in n]
    assert sorted(reuse) == sorted(
        f"mlake-dev-mcp-front-refresh-reuse-{f}" for f in ("claude", "claude-code")
    )
    a = by_name["mlake-dev-mcp-front-refresh-reuse-claude"]
    assert (
        a["MetricName"] == "Outcome_refresh_rejected"
        and a["Namespace"] == "MediaLake/McpOAuthFront"
    )
    assert {d["Name"]: d["Value"] for d in a["Dimensions"]} == {
        "service": "mcp-oauth-front",
        "family": "claude",
    }
    assert a["Threshold"] == 3 and a["Period"] == 900 and a["TreatMissingData"] == "notBreaching"
    assert a["AlarmActions"], "the alarm must notify the platform topic"
    assert "mlake-dev-mcp-front-faults" in by_name
