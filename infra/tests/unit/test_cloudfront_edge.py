"""CloudFront edge in us-east-1 for environments in any region.

Covers

* EdgeStack owns the CLOUDFRONT-scope WebACL (named, logged in us-east-1, ARN in SSM),
  and refuses any region but us-east-1.
* UIStack-side reader: same region -> plain SSM template parameter; another region ->
  one SDK-call custom resource with ``region: us-east-1``, IAM scoped to the one
  parameter, and the producer fingerprint in its physical id (so a replaced ACL is
  re-read — the v1 defect).
* The CloudFront and regional ACLs share one rule builder: identical baselines and no
  terminating Allow override anywhere.
"""

from __future__ import annotations

import json
import os
import sys

import aws_cdk as cdk
import pytest
from aws_cdk import assertions

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from constants import Edge
from constructs.edge.cross_region_ssm import CrossRegionSsmValue
from constructs.edge.rest_api import BaseApiGateway, BaseApiGatewayProps
from stacks.edge_stack import EdgeStack, EdgeStackProps

ACCOUNT = "123456789012"
PREFIX, ENV = "ml2", "euw"


def _edge(app: cdk.App, **overrides) -> EdgeStack:
    props = EdgeStackProps(
        environment=ENV, resource_prefix=PREFIX, home_region="eu-west-1", **overrides
    )
    return EdgeStack(
        app,
        Edge.stack_name(PREFIX, ENV),
        props=props,
        env=cdk.Environment(account=ACCOUNT, region="us-east-1"),
    )


class TestEdgeStack:
    def test_cloudfront_acl_named_with_prefix(self):
        template = assertions.Template.from_stack(_edge(cdk.App()))
        template.resource_count_is("AWS::WAFv2::WebACL", 1)
        template.has_resource_properties(
            "AWS::WAFv2::WebACL",
            {"Scope": "CLOUDFRONT", "Name": f"{PREFIX}-{ENV}-cloudfront-waf"},
        )

    def test_rate_limit_is_configurable(self):
        template = assertions.Template.from_stack(_edge(cdk.App(), rate_limit_per_5min=4321))
        rules = next(iter(template.find_resources("AWS::WAFv2::WebACL").values()))["Properties"][
            "Rules"
        ]
        rate = [r for r in rules if r["Name"] == "RateLimitRule"]
        assert rate[0]["Statement"]["RateBasedStatement"]["Limit"] == 4321

    def test_acl_logs_to_us_east_1_log_group(self):
        template = assertions.Template.from_stack(_edge(cdk.App()))
        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {"LogGroupName": f"aws-waf-logs-{PREFIX}-{ENV}-cloudfront", "RetentionInDays": 30},
        )
        template.resource_count_is("AWS::WAFv2::LoggingConfiguration", 1)

    def test_logging_can_be_disabled(self):
        template = assertions.Template.from_stack(_edge(cdk.App(), waf_logging_enabled=False))
        template.resource_count_is("AWS::WAFv2::LoggingConfiguration", 0)

    def test_acl_arn_published_to_ssm(self):
        template = assertions.Template.from_stack(_edge(cdk.App()))
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Edge.SSMPaths.cloudfront_waf_acl_arn(PREFIX, ENV)},
        )

    def test_home_region_tag(self):
        template = assertions.Template.from_stack(_edge(cdk.App()))
        template.has_resource_properties(
            "AWS::WAFv2::WebACL",
            {
                "Tags": assertions.Match.array_with(
                    [{"Key": Edge.HOME_REGION_TAG, "Value": "eu-west-1"}]
                )
            },
        )

    def test_refuses_other_regions(self):
        with pytest.raises(ValueError, match="us-east-1"):
            EdgeStack(
                cdk.App(),
                "Wrong",
                props=EdgeStackProps(environment=ENV, resource_prefix=PREFIX, home_region="x"),
                env=cdk.Environment(account=ACCOUNT, region="eu-west-1"),
            )

    def test_certificate_issued_when_zone_but_no_certificate(self):
        template = assertions.Template.from_stack(
            _edge(
                cdk.App(),
                create_waf=False,
                certificate_domain_name="app.example.com",
                hosted_zone_id="Z123",
                hosted_zone_name="example.com",
            )
        )
        template.resource_count_is("AWS::WAFv2::WebACL", 0)
        template.has_resource_properties(
            "AWS::CertificateManager::Certificate", {"DomainName": "app.example.com"}
        )
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Edge.SSMPaths.cloudfront_certificate_arn(PREFIX, ENV)},
        )

    def test_fingerprint_tracks_identity_not_rules(self):
        base = EdgeStackProps(environment=ENV, resource_prefix=PREFIX, home_region="eu-west-1")
        same_identity = EdgeStackProps(
            environment=ENV, resource_prefix=PREFIX, home_region="eu-west-1", rate_limit_per_5min=5
        )
        other_env = EdgeStackProps(environment="prod", resource_prefix=PREFIX, home_region="x")
        with_cert = EdgeStackProps(
            environment=ENV,
            resource_prefix=PREFIX,
            home_region="eu-west-1",
            certificate_domain_name="app.example.com",
            hosted_zone_id="Z1",
            hosted_zone_name="example.com",
        )
        assert base.fingerprint() == same_identity.fingerprint()
        assert base.fingerprint() != other_env.fingerprint()
        assert base.fingerprint() != with_cert.fingerprint()

    def test_nothing_to_create(self):
        assert not EdgeStackProps(
            environment=ENV, resource_prefix=PREFIX, home_region="x", create_waf=False
        ).has_resources

    def test_mcp_vendor_ip_set_descriptions_pass_wafv2_validation(self):
        """AWS::WAFv2::IPSet Description has a character pattern (no underscore).

        A description outside it is reported as a template-validation failure on every
        EdgeStack update (cfn-lint E3031).
        """
        import re

        pattern = re.compile(
            r"^[a-zA-Z0-9=:#@/\-,.][a-zA-Z0-9+=:#@/\-,.\s]+[a-zA-Z0-9+=:#@/\-,.]{1,256}$"
        )
        template = assertions.Template.from_stack(
            _edge(cdk.App(), mcp_vendor_cidrs=("192.0.2.0/24", "2001:db8::/32"))
        )
        ip_sets = template.find_resources("AWS::WAFv2::IPSet")
        assert len(ip_sets) == 2
        for resource in ip_sets.values():
            assert pattern.match(resource["Properties"]["Description"])


class TestCrossRegionSsmValue:
    PARAM = "/ml2/euw/edge/cloudfront-waf-acl-arn"

    def _stack(self, region: str, fingerprint: str = "fp1") -> assertions.Template:
        app = cdk.App()
        stack = cdk.Stack(app, "Consumer", env=cdk.Environment(account=ACCOUNT, region=region))
        value = CrossRegionSsmValue(
            stack, "Acl", parameter_name=self.PARAM, region="us-east-1", fingerprint=fingerprint
        ).value
        cdk.CfnOutput(stack, "Out", value=value)
        return assertions.Template.from_stack(stack)

    def test_same_region_uses_plain_ssm_parameter(self):
        template = self._stack("us-east-1")
        assert not template.find_resources("Custom::AWS")
        params = template.to_json().get("Parameters", {})
        assert any(p.get("Default") == self.PARAM for p in params.values())

    def test_other_region_reads_us_east_1(self):
        template = self._stack("eu-west-1")
        resources = template.find_resources("Custom::AWS")
        assert len(resources) == 1
        create = json.dumps(next(iter(resources.values()))["Properties"]["Create"])
        assert '\\"region\\":\\"us-east-1\\"' in create
        assert "fp1" in create, "fingerprint must be part of the physical id"

    def test_other_region_iam_scoped_to_parameter(self):
        template = self._stack("eu-west-1")
        policies = template.find_resources("AWS::IAM::Policy")
        statements = [
            st for p in policies.values() for st in p["Properties"]["PolicyDocument"]["Statement"]
        ]
        ssm = [st for st in statements if st["Action"] == "ssm:GetParameter"]
        assert ssm, statements
        resource = json.dumps(ssm[0]["Resource"])
        assert (
            "us-east-1" in resource and "parameter/ml2/euw/edge/cloudfront-waf-acl-arn" in resource
        )
        assert '"*"' not in resource

    def test_fingerprint_change_changes_resource(self):
        a = json.dumps(self._stack("eu-west-1", "fp1").find_resources("Custom::AWS"))
        b = json.dumps(self._stack("eu-west-1", "fp2").find_resources("Custom::AWS"))
        assert a != b


def _rules_by_name(template: assertions.Template) -> dict[str, dict]:
    acl = next(iter(template.find_resources("AWS::WAFv2::WebACL").values()))
    return {r["Name"]: r for r in acl["Properties"]["Rules"]}


class TestSharedWafRules:
    def _regional(self) -> assertions.Template:
        app = cdk.App()
        stack = cdk.Stack(app, "Api", env=cdk.Environment(account=ACCOUNT, region="eu-west-1"))
        BaseApiGateway(
            stack,
            "Api",
            BaseApiGatewayProps(
                resource_prefix=PREFIX,
                app_name="medialake",
                environment=ENV,
                enable_waf=True,
                deploy_api=False,
            ),
        )
        return assertions.Template.from_stack(stack)

    def test_baselines_identical_across_scopes(self):
        """Identical, except the one documented CloudFront-only delta.

        The CloudFront Common Rule Set carries a scope-down that excludes the two OAuth
        paths: OAuth is URLs in query strings, which GenericRFI and EC2MetaDataSSRF
        misread, and the OAuth front validates those values itself. The OAuth paths exist
        only behind CloudFront, so the regional ACL has no scope-down; everything else,
        including the Count overrides, must stay identical.
        """
        from constructs.edge import waf_rules

        cloudfront = _rules_by_name(assertions.Template.from_stack(_edge(cdk.App())))
        regional = _rules_by_name(self._regional())
        for name in (
            "AWSManagedRulesCommonRuleSet",
            "AWSManagedRulesKnownBadInputsRuleSet",
            "AWSManagedRulesSQLiRuleSet",
        ):
            assert cloudfront[name]["Priority"] == regional[name]["Priority"], name
            cf_stmt = dict(cloudfront[name]["Statement"]["ManagedRuleGroupStatement"])
            rg_stmt = dict(regional[name]["Statement"]["ManagedRuleGroupStatement"])
            scope_down = cf_stmt.pop("ScopeDownStatement", None)
            assert "ScopeDownStatement" not in rg_stmt, name
            assert cf_stmt == rg_stmt, name
            if name == "AWSManagedRulesCommonRuleSet":
                paths = {
                    st["ByteMatchStatement"]["SearchString"]
                    for st in scope_down["NotStatement"]["Statement"]["OrStatement"]["Statements"]
                }
                assert paths == set(waf_rules.CLOUDFRONT_COMMON_RULE_SET_EXCLUDED_PATHS)
                assert paths == {"/oauth/authorize", "/oauth/token"}
            else:
                assert scope_down is None, name

    @pytest.mark.parametrize("which", ["cloudfront", "regional"])
    def test_no_terminating_allow_override(self, which):
        template = (
            assertions.Template.from_stack(_edge(cdk.App()))
            if which == "cloudfront"
            else self._regional()
        )
        for rule in _rules_by_name(template).values():
            overrides = (
                rule["Statement"]
                .get("ManagedRuleGroupStatement", {})
                .get("RuleActionOverrides", [])
            )
            for override in overrides:
                assert "Allow" not in override["ActionToUse"], (
                    f"{rule['Name']}/{override['Name']} overrides to Allow, which terminates "
                    "evaluation and skips every later rule"
                )


class TestPasswordResetRateLimit:
    """The public password-reset routes get their own per-IP limit at CloudFront.

    Only this ACL sees the client's IP (the regional API ACL sees CloudFront's), and
    the reset Lambda rejects requests that bypass CloudFront.
    """

    def _rule(self, **overrides) -> dict:
        return _rules_by_name(assertions.Template.from_stack(_edge(cdk.App(), **overrides)))[
            "PasswordResetRateLimit"
        ]

    def test_limits_the_reset_routes_per_ip(self):
        rate = self._rule()["Statement"]["RateBasedStatement"]
        assert rate["Limit"] == Edge.PASSWORD_RESET_RATE_LIMIT_PER_5MIN
        assert rate["AggregateKeyType"] == "IP"
        match = rate["ScopeDownStatement"]["ByteMatchStatement"]
        assert match["SearchString"] == "/v1/password-reset/"
        assert match["PositionalConstraint"] == "STARTS_WITH"

    def test_answers_429(self):
        assert self._rule()["Action"]["Block"]["CustomResponse"]["ResponseCode"] == 429

    def test_limit_is_configurable(self):
        rule = self._rule(password_reset_rate_limit_per_5min=50)
        assert rule["Statement"]["RateBasedStatement"]["Limit"] == 50

    @pytest.mark.parametrize("limit", [5, 3_000_000_000])
    def test_config_validates_the_limit(self, limit):
        from config.models.yaml_models import CloudFrontWafConfig

        with pytest.raises(ValueError):
            CloudFrontWafConfig(password_reset_rate_limit_per_5min=limit)
