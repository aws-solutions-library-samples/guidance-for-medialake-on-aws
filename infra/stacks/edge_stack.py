"""EdgeStack — the environment's us-east-1 resources for CloudFront.

A CLOUDFRONT-scope WAF WebACL and the ACM certificate attached to a distribution can
only be created in us-east-1. Every other stack of an environment deploys to the
environment's ``aws_region``, so these two live here, in ``{prefix}-{env}-EdgeStack``,
pinned to us-east-1 for EVERY environment (including a us-east-1 one, so there is a
single code path).

Hand-off to ``UIStack`` is by SSM parameter written here, in us-east-1:

* same region  -> UIStack resolves it as a normal ``AWS::SSM::Parameter::Value``;
* other region -> UIStack reads it through ``CrossRegionSsmValue`` (an SDK call with
  ``region: us-east-1``), keyed by :attr:`EdgeStack.fingerprint` so a replaced ACL or
  certificate re-triggers the read. The v1 implementation of this pattern read once
  and never again, so a replaced ACL left CloudFront pointing at a deleted one.

CDK ``cross_region_references`` was rejected: its writer refuses to update a value a
consumer still uses, which deadlocks a replacement exactly like a CloudFormation
export does.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack, Tags, Token
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_logs as logs
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_wafv2 as wafv2

from constants import CloudWatch, Edge
from constructs._cdk import Construct
from constructs.edge import waf_rules


@dataclass
class EdgeStackProps:
    """Properties for EdgeStack.

    Attributes:
        environment: Environment name.
        resource_prefix: Resource naming prefix.
        home_region: The environment's ``aws_region`` (recorded as a tag so a
            teardown of one region never deletes another region's edge).
        create_waf: Create the CLOUDFRONT-scope WebACL.
        rate_limit_per_5min: Per-source-IP limit for the rate-based rule.
        password_reset_rate_limit_per_5min: Per-source-IP limit on the public
            password-reset routes (``Edge.PASSWORD_RESET_PATH_PREFIX``).
        waf_logging_enabled: Log WAF requests to ``aws-waf-logs-{prefix}-{env}-cloudfront``.
        waf_log_retention_days: Retention for that log group.
        certificate_domain_name: When set, issue a DNS-validated certificate for it.
        hosted_zone_id: Route 53 zone used for certificate DNS validation.
        hosted_zone_name: Name of that zone.
    """

    environment: str
    resource_prefix: str
    home_region: str
    create_waf: bool = True
    rate_limit_per_5min: int = Edge.CLOUDFRONT_RATE_LIMIT_PER_5MIN
    password_reset_rate_limit_per_5min: int = Edge.PASSWORD_RESET_RATE_LIMIT_PER_5MIN
    waf_logging_enabled: bool = True
    waf_log_retention_days: int = Edge.DEFAULT_WAF_LOG_RETENTION_DAYS
    certificate_domain_name: str | None = None
    hosted_zone_id: str | None = None
    hosted_zone_name: str | None = None
    #: Egress CIDRs of hosted MCP clients, exempted from the rate rule on the MCP and OAuth
    #: paths (mcp_access.vendor_cidrs). Empty disables the rule.
    mcp_vendor_cidrs: tuple[str, ...] = ()

    @property
    def create_certificate(self) -> bool:
        return bool(self.certificate_domain_name and self.hosted_zone_id)

    @property
    def has_resources(self) -> bool:
        """False when there is nothing to create (WAF off/BYO and no certificate)."""
        return self.create_waf or self.create_certificate

    def fingerprint(self) -> str:
        """Identity of the edge resources, as UIStack must see it.

        Changes exactly when an ARN the UI consumes can change: the ACL's name/scope
        (a replacement) or the certificate's domain. Rule edits update the ACL in
        place and keep its ARN, so they deliberately do NOT change the fingerprint.
        """
        identity = {
            "acl": Edge.cloudfront_waf_acl_name(self.resource_prefix, self.environment)
            if self.create_waf
            else None,
            "scope": "CLOUDFRONT",
            "certificate": self.certificate_domain_name if self.create_certificate else None,
        }
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]


class EdgeStack(Stack):
    """us-east-1 edge resources for one environment's CloudFront distribution."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: EdgeStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        if not Token.is_unresolved(self.region) and self.region != Edge.REGION:
            raise ValueError(
                f"EdgeStack must deploy to {Edge.REGION} (CloudFront-scope WAF and "
                f"certificates exist only there), got {self.region}"
            )

        self._props = props
        self._web_acl: wafv2.CfnWebACL | None = None
        self._certificate: acm.Certificate | None = None
        self._waf_log_group: logs.LogGroup | None = None

        Tags.of(self).add(Edge.HOME_REGION_TAG, props.home_region)

        if props.create_waf:
            self._web_acl = self._create_web_acl(props)
            ssm.StringParameter(
                self,
                "CloudFrontWafAclArnParam",
                parameter_name=Edge.SSMPaths.cloudfront_waf_acl_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._web_acl.attr_arn,
                description=f"CloudFront WAF WebACL ARN for {props.environment} (EdgeStack)",
            )
            CfnOutput(self, "CloudFrontWebAclArn", value=self._web_acl.attr_arn)

        if props.create_certificate:
            hosted_zone_id = props.hosted_zone_id
            hosted_zone_name = props.hosted_zone_name
            certificate_domain_name = props.certificate_domain_name
            if not (hosted_zone_id and hosted_zone_name and certificate_domain_name):
                raise ValueError(
                    "certificate_domain_name, hosted_zone_id and hosted_zone_name "
                    "must all be set to create the CloudFront certificate"
                )
            zone = route53.HostedZone.from_hosted_zone_attributes(
                self,
                "HostedZone",
                hosted_zone_id=hosted_zone_id,
                zone_name=hosted_zone_name,
            )
            self._certificate = acm.Certificate(
                self,
                "CloudFrontCertificate",
                domain_name=certificate_domain_name,
                validation=acm.CertificateValidation.from_dns(zone),
            )
            ssm.StringParameter(
                self,
                "CloudFrontCertificateArnParam",
                parameter_name=Edge.SSMPaths.cloudfront_certificate_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._certificate.certificate_arn,
                description=f"CloudFront certificate ARN for {props.environment} (EdgeStack)",
            )
            CfnOutput(self, "CloudFrontCertificateArn", value=self._certificate.certificate_arn)

    def _create_web_acl(self, props: EdgeStackProps) -> wafv2.CfnWebACL:
        """The CLOUDFRONT-scope ACL: managed baseline + per-IP rate limit.

        The baseline comes from waf_rules.py, shared with the regional API Gateway
        ACL — an API request crosses both, so their overrides must be identical.
        """
        web_acl = wafv2.CfnWebACL(
            self,
            "CloudFrontWebAcl",
            name=Edge.cloudfront_waf_acl_name(props.resource_prefix, props.environment),
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            scope="CLOUDFRONT",
            # Metric names match what the ACL published when it lived in UIStack.
            visibility_config=waf_rules.web_acl_visibility("CloudFrontWebACL"),
            rules=[
                *waf_rules.managed_baseline_rules(
                    common_excluded_paths=waf_rules.CLOUDFRONT_COMMON_RULE_SET_EXCLUDED_PATHS
                ),
                # 4-5: vendor allow rules (when configured) run before the rate rule at 6.
                *self._mcp_vendor_rules(props),
                waf_rules.rate_limit_rule("RateLimitRule", 6, props.rate_limit_per_5min),
                # The public password-reset routes: a far lower per-IP limit, here
                # because only this ACL sees the client's own IP (the regional API
                # ACL sees CloudFront's). The Lambda rejects requests that did not
                # come through CloudFront, so this limit cannot be bypassed. The
                # vendor allow rules only match the MCP and OAuth paths, so they never
                # exempt these routes.
                waf_rules.rate_limit_rule(
                    "PasswordResetRateLimit",
                    7,
                    props.password_reset_rate_limit_per_5min,
                    path_prefix=Edge.PASSWORD_RESET_PATH_PREFIX,
                    block_response=waf_rules.throttle_response(),
                ),
            ],
        )

        if props.waf_logging_enabled:
            # A CLOUDFRONT-scope ACL can only log to a destination in us-east-1, which
            # is why this log group is here and not in the environment's region.
            self._waf_log_group = logs.LogGroup(
                self,
                "CloudFrontWafLogGroup",
                log_group_name=Edge.cloudfront_waf_log_group_name(
                    props.resource_prefix, props.environment
                ),
                retention=CloudWatch.days_to_retention(props.waf_log_retention_days),
                removal_policy=RemovalPolicy.DESTROY,
            )
            wafv2.CfnLoggingConfiguration(
                self,
                "CloudFrontWafLogging",
                resource_arn=web_acl.attr_arn,
                log_destination_configs=[self._waf_log_group.log_group_arn],
            )
        return web_acl

    def _mcp_vendor_rules(self, props: EdgeStackProps) -> list[wafv2.CfnWebACL.RuleProperty]:
        """The vendor-egress allow rule for /mcp and the OAuth paths, when ranges are configured."""
        if not props.mcp_vendor_cidrs:
            return []
        v4 = [c for c in props.mcp_vendor_cidrs if ":" not in c]
        v6 = [c for c in props.mcp_vendor_cidrs if ":" in c]
        rules: list[wafv2.CfnWebACL.RuleProperty] = []
        # Priorities 4 (v4) and 5 (v6): after the managed baseline (1-3), before the rate
        # rule (6). An ALLOW here terminates evaluation, which is the point.
        for i, (cidrs, ver) in enumerate(((v4, "IPV4"), (v6, "IPV6"))):
            if not cidrs:
                continue
            ip_set = wafv2.CfnIPSet(
                self,
                f"McpVendorIpSet{ver}",
                name=f"{props.resource_prefix}-{props.environment}-mcp-vendors-{ver.lower()}",
                scope="CLOUDFRONT",
                ip_address_version=ver,
                addresses=list(cidrs),
                # WAFv2 limits Description to letters, digits, spaces and =:#@/-,.+ (no
                # underscore), so the config key is not spelled out here.
                description="Egress ranges of hosted MCP clients, from the MCP access vendor CIDRs",
            )
            rules.append(
                waf_rules.mcp_vendor_allow_rule(f"McpVendorAllow{ver}", 4 + i, ip_set.attr_arn)
            )
        return rules

    @property
    def web_acl(self) -> wafv2.CfnWebACL | None:
        return self._web_acl

    @property
    def certificate(self) -> acm.Certificate | None:
        return self._certificate

    @property
    def fingerprint(self) -> str:
        return self._props.fingerprint()
