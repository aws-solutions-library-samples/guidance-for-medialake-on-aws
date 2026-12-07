"""UserInterfaceStack — the intake bucket's browser-upload CORS rule.

storage-and-media-delivery requires the intake bucket's CORS to be locked
to known app origins (no ``*``). The bucket is created in DataPlaneStack before
the distribution exists, so the rule is written from here through a custom
resource whose origins are the distribution domain (+ custom domain).
"""

import os

import pytest
from aws_cdk import App, Environment, assertions

from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps


@pytest.fixture(scope="module")
def templates(tmp_path_factory):
    # A real-looking UI source dir so the asset bundling has something to zip.
    ui = tmp_path_factory.mktemp("ui")
    (ui / "index.html").write_text("<html></html>")
    (ui / "package.json").write_text("{}")
    os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
    os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")

    def make(custom_domain: str | None):
        app = App()
        stack = UserInterfaceStack(
            app,
            f"TestUI{'Custom' if custom_domain else 'Default'}",
            props=UserInterfaceStackProps(
                environment="dev",
                resource_prefix="medialake",
                ui_source_path=str(ui),
                custom_domain_name=custom_domain,
                hosted_zone_id="Z123456789" if custom_domain else None,
                hosted_zone_name="example.com" if custom_domain else None,
                certificate_arn=(
                    "arn:aws:acm:us-east-1:123456789012:certificate/abc" if custom_domain else None
                ),
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        return assertions.Template.from_stack(stack)

    return {"default": make(None), "custom": make("media.example.com")}


def _cors_resource(template):
    res = template.find_resources("AWS::CloudFormation::CustomResource")
    match = [v for k, v in res.items() if k.startswith("IntakeBucketCors")]
    assert len(match) == 1, "exactly one IntakeBucketCors custom resource"
    return match[0]["Properties"]


def test_the_rule_names_the_distribution_domain_and_never_a_wildcard(templates):
    props = _cors_resource(templates["default"])
    origins = props["AllowedOrigins"]
    assert len(origins) == 1
    # The default domain is a deploy-time token on the distribution.
    assert "GetAtt" in str(origins[0]) and "DomainName" in str(origins[0])
    assert "*" not in str(origins)


def test_a_custom_domain_is_added_beside_the_distribution(templates):
    props = _cors_resource(templates["custom"])
    origins = props["AllowedOrigins"]
    assert len(origins) == 2
    assert "https://media.example.com" in origins


def test_the_function_may_only_manage_cors_on_the_intake_bucket(templates):
    t = templates["default"]
    policies = t.find_resources("AWS::IAM::Policy")
    stmts = [
        s
        for p in policies.values()
        if "IntakeBucketCors" in str(p["Properties"].get("Roles"))
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]
    cors = [s for s in stmts if "s3:PutBucketCORS" in s["Action"]]
    assert len(cors) == 1
    assert set(cors[0]["Action"]) == {"s3:PutBucketCORS", "s3:GetBucketCORS", "s3:DeleteBucketCORS"}
    assert "uploads/bucket-name" in str(t.to_json()["Parameters"])


def test_the_agents_oauth_identity_returns_only_to_the_landing_route(templates):
    """UIStack owns the domain, so it creates the
    agents workload identity and writes its return URL to SSM for the agents API."""
    import json

    (identity,) = (
        templates["custom"].find_resources("AWS::BedrockAgentCore::WorkloadIdentity").values()
    )
    assert identity["Properties"]["Name"] == "medialake-dev-agents-oauth"
    assert identity["Properties"]["AllowedResourceOauth2ReturnUrls"] == [
        "https://media.example.com/oauth/callback"
    ]
    params = [
        p["Properties"]
        for p in templates["custom"].find_resources("AWS::SSM::Parameter").values()
        if p["Properties"].get("Name") == "/medialake/dev/agents/oauth/return-url"
    ]
    assert params and params[0]["Value"] == "https://media.example.com/oauth/callback"
    (default,) = (
        templates["default"].find_resources("AWS::BedrockAgentCore::WorkloadIdentity").values()
    )
    assert json.dumps(default["Properties"]["AllowedResourceOauth2ReturnUrls"]).endswith(
        '/oauth/callback"]]}]'
    )
