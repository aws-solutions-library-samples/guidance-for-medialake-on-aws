"""CDK assertion tests for WebhooksServiceStack."""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from config.models.yaml_models import CloudFrontCustomDomainConfig, WebhooksConfig
from stacks.webhooks_service_stack import (
    WebhooksServiceStack,
    WebhooksServiceStackProps,
    resolve_hooks_domain,
)
from tests._consumer_routes import consumer_template

ENV = Environment(account="123456789012", region="us-east-1")


def _template(webhooks: WebhooksConfig | None = None, app_domain=None) -> Template:
    stack = WebhooksServiceStack(
        App(),
        "Webhooks-dev",
        props=WebhooksServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            webhooks=webhooks or WebhooksConfig(),
            app_domain=app_domain,
        ),
        env=ENV,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template() -> Template:
    return _template()


def test_hooks_api_is_regional_unauthorized_post_only(template):
    template.has_resource_properties(
        "AWS::ApiGateway::RestApi",
        {
            "Name": "mlake-dev-hooks",
            "EndpointConfiguration": {"Types": ["REGIONAL"]},
            "BinaryMediaTypes": ["*/*"],
        },
    )
    methods = template.find_resources("AWS::ApiGateway::Method")
    hooks_methods = [
        m
        for m in methods.values()
        if "HooksApi" in json.dumps(m["Properties"].get("RestApiId"))
        and m["Properties"].get("HttpMethod") != "OPTIONS"
    ]
    assert [m["Properties"]["HttpMethod"] for m in hooks_methods] == ["POST"]
    assert hooks_methods[0]["Properties"]["AuthorizationType"] == "NONE"


def test_stage_throttles_and_never_logs_payloads(template):
    template.has_resource_properties(
        "AWS::ApiGateway::Stage",
        {
            "StageName": "v1",
            "MethodSettings": Match.array_with(
                [Match.object_like({"DataTraceEnabled": False, "ThrottlingRateLimit": 500})]
            ),
        },
    )


def test_regional_waf_with_rate_limit_is_attached(template):
    template.has_resource_properties(
        "AWS::WAFv2::WebACL",
        {
            "Scope": "REGIONAL",
            "Rules": Match.array_with(
                [
                    Match.object_like(
                        {
                            "Name": "HooksPerIpRateLimit",
                            "Statement": {"RateBasedStatement": Match.object_like({"Limit": 6000})},
                        }
                    )
                ]
            ),
        },
    )
    template.resource_count_is("AWS::WAFv2::WebACLAssociation", 1)


def _hooks_acl_rules(template) -> dict[str, dict]:
    (acl,) = template.find_resources("AWS::WAFv2::WebACL").values()
    return {rule["Name"]: rule for rule in acl["Properties"]["Rules"]}


def test_waf_lets_azure_event_grid_in_without_a_user_agent_and_nobody_else(template):
    # Seen on a real Azure deployment: Event Grid sends no User-Agent, the Common Rule
    # Set's NoUserAgent_HEADER answered 403 to its subscription check, and the customer's
    # template failed. The managed rule is counted (its label stays) and a rule of the
    # ACL's own blocks every labelled request that is not an Event Grid delivery.
    rules = _hooks_acl_rules(template)
    common = rules["AWSManagedRulesCommonRuleSet"]["Statement"]["ManagedRuleGroupStatement"]
    counted = {
        o["Name"] for o in common["RuleActionOverrides"] if o["ActionToUse"] == {"Count": {}}
    }
    assert "NoUserAgent_HEADER" in counted

    own = rules["HooksNoUserAgent"]
    assert own["Action"] == {"Block": {}}
    assert own["Priority"] > rules["AWSManagedRulesCommonRuleSet"]["Priority"]
    label, unless = own["Statement"]["AndStatement"]["Statements"]
    assert label == {
        "LabelMatchStatement": {
            "Scope": "LABEL",
            "Key": "awswaf:managed:aws:core-rule-set:NoUserAgent_Header",
        }
    }
    header = unless["NotStatement"]["Statement"]["SizeConstraintStatement"]
    assert header["FieldToMatch"] == {"SingleHeader": {"Name": "aeg-event-type"}}
    assert (header["ComparisonOperator"], header["Size"]) == ("GT", 0)


def test_waf_priorities_are_unique(template):
    priorities = [rule["Priority"] for rule in _hooks_acl_rules(template).values()]
    assert len(priorities) == len(set(priorities))


def test_waf_can_be_disabled():
    _template(WebhooksConfig(waf_enabled=False)).resource_count_is("AWS::WAFv2::WebACL", 0)


def test_table_has_both_indexes_and_ttl(template):
    template.has_resource_properties(
        "AWS::DynamoDB::GlobalTable",
        {
            "TableName": "mlake-dev-webhooks",
            "TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True},
            "GlobalSecondaryIndexes": Match.array_with(
                [
                    Match.object_like({"IndexName": "GSI1"}),
                    Match.object_like({"IndexName": "GSI2"}),
                ]
            ),
        },
    )


def test_the_stack_owns_the_body_key_and_no_bucket(template):
    """Bodies live under ``webhooks/`` in the runtime-data bucket (DataPlaneStack)."""
    template.resource_count_is("AWS::S3::Bucket", 0)
    template.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})
    envs = [
        r["Properties"]["Environment"]["Variables"]
        for r in template.find_resources("AWS::Lambda::Function").values()
        if "WEBHOOKS_BODY_BUCKET" in json.dumps(r["Properties"].get("Environment", {}))
    ]
    assert envs
    for env in envs:
        assert "WEBHOOKS_BODY_KMS_KEY_ARN" in env


def test_ingress_may_put_but_not_read_bodies_and_only_under_webhooks(template):
    statements = _policies_of(template, "IngressRole")
    object_statements = [s for s in statements if "PutObject" in json.dumps(s.get("Action"))]
    assert object_statements
    for statement in object_statements:
        assert statement["Sid"] == "PutWebhookBodies"
        assert sorted(statement["Action"]) == ["s3:PutObject", "s3:PutObjectTagging"]
        assert json.dumps(statement["Resource"]).endswith('/webhooks/*"]]}')
    assert not [s for s in statements if "s3:GetObject" in json.dumps(s.get("Action"))]


def test_the_management_api_reads_bodies_only_under_webhooks(template):
    statements = [
        s
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for s in policy["Properties"]["PolicyDocument"]["Statement"]
        if s.get("Sid") == "ReadWebhookBodies"
    ]
    assert len(statements) == 1
    assert statements[0]["Action"] == "s3:GetObject"
    assert json.dumps(statements[0]["Resource"]).endswith('/webhooks/*"]]}')


def _policies_of(template: Template, role_fragment: str) -> list[dict]:
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = json.dumps(policy["Properties"].get("Roles", []))
        if role_fragment in roles:
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def test_ingress_reads_secrets_only_under_the_webhook_path(template):
    statements = _policies_of(template, "IngressRole")
    (secret_stmt,) = [s for s in statements if s.get("Sid") == "ReadEndpointSecrets"]
    assert secret_stmt["Action"] == "secretsmanager:GetSecretValue"
    resource = json.dumps(secret_stmt["Resource"])
    assert "mlake-dev/*/webhook/*" in resource
    # The ingress never writes or deletes secrets.
    for statement in statements:
        actions = json.dumps(statement.get("Action"))
        for verb in ("CreateSecret", "PutSecretValue", "UpdateSecret", "DeleteSecret"):
            assert f"secretsmanager:{verb}" not in actions


def test_ingress_has_a_stable_role_name_the_key_secret_policies_match():
    """Connector key secrets deny GetSecretValue to every principal but the worker role
    and this role, by ARN string; a CDK-generated name would break that on re-creation."""
    from constants import WebhooksService

    assert WebhooksService.ingress_role_name("mlake", "dev") == "mlake-dev-webhooks-ingress"
    template = _template()
    roles = {
        rid: r["Properties"]
        for rid, r in template.find_resources("AWS::IAM::Role").items()
        if r["Properties"].get("RoleName") == "mlake-dev-webhooks-ingress"
    }
    assert len(roles) == 1, roles
    (role_id,) = roles
    ingress = [
        f["Properties"]
        for f in template.find_resources("AWS::Lambda::Function").values()
        if f["Properties"].get("FunctionName") == "mlake-dev-webhooks-ingress"
    ]
    assert len(ingress) == 1
    assert ingress[0]["Role"] == {"Fn::GetAtt": [role_id, "Arn"]}
    assert "AWSLambdaBasicExecutionRole" in json.dumps(roles[role_id]["ManagedPolicyArns"])


def test_ingress_may_read_connector_keys_and_send_only_to_connector_hooks_queues(template):
    statements = _policies_of(template, "IngressRole")
    (keys,) = [s for s in statements if s.get("Sid") == "ReadConnectorWebhookKeys"]
    assert keys["Action"] == "secretsmanager:GetSecretValue"
    assert "secret:mlake-dev/*/connector/*/webhook-key-*" in json.dumps(keys["Resource"])
    (send,) = [s for s in statements if s.get("Sid") == "SendConnectorHints"]
    assert send["Action"] == "sqs:SendMessage"
    assert ":mlake-dev-connector-*-hooks.fifo" in json.dumps(send["Resource"])
    # No other SQS action, and SendMessage nowhere else.
    sqs = [s for s in statements if "sqs:" in json.dumps(s.get("Action"))]
    assert sqs == [send]


def test_ingress_reads_only_box_integration_secrets_among_integration_secrets(template):
    statements = _policies_of(template, "IngressRole")
    (box,) = [s for s in statements if s.get("Sid") == "ReadBoxIntegrationSecrets"]
    assert box["Action"] == "secretsmanager:GetSecretValue"
    assert "secret:mlake-dev/*/integration/*" in json.dumps(box["Resource"])
    assert box["Condition"] == {
        "StringEquals": {"secretsmanager:ResourceTag/integration_provider": "box"}
    }
    # No unconditioned grant reaches the integration secrets.
    for statement in statements:
        if statement.get("Sid") != "ReadBoxIntegrationSecrets":
            assert "/integration/" not in json.dumps(statement.get("Resource"))


def test_waf_logs_redact_the_key_and_bearer_headers(template):
    template.has_resource_properties(
        "AWS::WAFv2::LoggingConfiguration",
        {
            "RedactedFields": [
                {"SingleHeader": {"Name": "x-api-key"}},
                {"SingleHeader": {"Name": "authorization"}},
                # The Azure connector's event key: a real delivery logged it in clear.
                {"SingleHeader": {"Name": "x-medialake-key"}},
            ]
        },
    )


def test_management_api_knows_the_account_for_connector_endpoint_validation(template):
    functions = [
        f["Properties"]
        for f in template.find_resources("AWS::Lambda::Function").values()
        if "WEBHOOKS_BASE_URL" in f["Properties"].get("Environment", {}).get("Variables", {})
    ]
    assert len(functions) == 1
    env = functions[0]["Environment"]["Variables"]
    assert env["AWS_ACCOUNT_ID"] == "123456789012"
    assert env["RESOURCE_PREFIX"] == "mlake" and env["ENVIRONMENT"] == "dev"


def test_events_worker_rules(template):
    template.has_resource_properties(
        "AWS::Events::Rule",
        {
            "EventPattern": {
                "source": ["media-lake.pipelines"],
                "detail-type": ["PipelineDeployed", "PipelineToggled", "PipelineDeleted"],
            }
        },
    )
    template.has_resource_properties(
        "AWS::Events::Rule",
        {
            "EventPattern": {
                "source": ["media-lake.pipelines"],
                "detail-type": ["ExecutionStarted", "TriggerRejected"],
                "detail": {"trigger_source": ["media-lake.webhooks/WebhookReceived"]},
            }
        },
    )


def test_base_url_published_to_ssm(template):
    template.has_resource_properties(
        "AWS::SSM::Parameter", {"Name": "/mlake/dev/webhooks/base-url"}
    )


def test_custom_domain_with_zone_issues_regional_cert_and_alias():
    t = _template(
        WebhooksConfig(),
        CloudFrontCustomDomainConfig(
            domain_name="appexample.com",
            hosted_zone_id="Z123",
            hosted_zone_name="appexample.com",
        ),
    )
    t.has_resource_properties(
        "AWS::ApiGateway::DomainName",
        {
            "DomainName": "hooks.appexample.com",
            "EndpointConfiguration": {"Types": ["REGIONAL"]},
            "SecurityPolicy": "TLS_1_2",
        },
    )
    t.has_resource_properties(
        "AWS::CertificateManager::Certificate", {"DomainName": "hooks.appexample.com"}
    )
    t.has_resource_properties("AWS::Route53::RecordSet", {"Name": "hooks.appexample.com."})
    t.has_resource_properties(
        "AWS::SSM::Parameter",
        {"Name": "/mlake/dev/webhooks/base-url", "Value": "https://hooks.appexample.com"},
    )


class TestResolveDomain:
    def test_explicit_wins(self):
        cfg = WebhooksConfig.model_validate(
            {
                "custom_domain": {
                    "domain_name": "in.example.org",
                    "certificate_arn": "arn:aws:acm:eu-west-1:123456789012:certificate/abc",
                }
            }
        )
        assert resolve_hooks_domain(cfg, None).domain_name == "in.example.org"

    def test_app_domain_without_zone_does_not_derive(self):
        app = CloudFrontCustomDomainConfig(
            domain_name="appexample.com",
            certificate_arn="arn:aws:acm:us-east-1:123456789012:certificate/x",
        )
        assert resolve_hooks_domain(WebhooksConfig(), app) is None

    def test_derivation_can_be_turned_off(self):
        app = CloudFrontCustomDomainConfig(
            domain_name="appexample.com", hosted_zone_id="Z", hosted_zone_name="appexample.com"
        )
        assert resolve_hooks_domain(WebhooksConfig(derive_domain_from_app=False), app) is None


def test_config_rejects_unknown_verifier_and_oversize_body():
    with pytest.raises(ValueError):
        WebhooksConfig(allowed_verifiers=["made-up"])
    with pytest.raises(ValueError):
        WebhooksConfig(max_body_bytes=10 * 1024 * 1024)


def test_platform_limits_json_matches_the_domain_model():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend" / "src"))
    sys.path.insert(
        0, str(Path(__file__).resolve().parents[3] / "layers" / "shared-utilities" / "python")
    )
    try:
        from webhooks.domain.models import PlatformWebhookLimits
    except ImportError:
        pytest.skip("backend domain not importable from the infra venv")
    limits = PlatformWebhookLimits.model_validate_json(WebhooksConfig().platform_limits_json())
    assert "jwt" in limits.allowed_verifiers
    assert (
        limits.connector_rate_per_endpoint_rps,
        limits.connector_rate_per_tenant_rps,
        limits.connector_max_body_bytes,
    ) == (200, 400, 65_536)
    custom = WebhooksConfig(
        connector_rate_per_endpoint_rps=150,
        connector_rate_per_tenant_rps=300,
        connector_max_body_bytes=32_768,
    )
    limits = PlatformWebhookLimits.model_validate_json(custom.platform_limits_json())
    assert limits.connector_rate_per_endpoint_rps == 150
    assert limits.connector_max_body_bytes == 32_768


def test_connector_limits_defaults_and_bounds():
    cfg = WebhooksConfig()
    assert (
        cfg.connector_rate_per_endpoint_rps,
        cfg.connector_rate_per_tenant_rps,
        cfg.connector_max_body_bytes,
    ) == (200, 400, 65_536)
    # The defaults are estimates pending the live burst measurement; the description
    # says so, so nobody mistakes them for a measured value.
    description = WebhooksConfig.model_fields["connector_rate_per_endpoint_rps"].description
    assert "not a measurement" in description and "T17" in description
    with pytest.raises(ValueError):
        WebhooksConfig(connector_max_body_bytes=512)
    with pytest.raises(ValueError):
        WebhooksConfig(connector_rate_per_endpoint_rps=0)
