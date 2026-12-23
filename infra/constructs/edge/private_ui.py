"""The private web front: S3 behind an internal Application Load Balancer.

This is the pattern AWS describes in "Hosting Internal HTTPS Static Websites with ALB,
S3, and PrivateLink", built for the Media Lake single-page app. It replaces the
CloudFront distribution when ``network.private_deployment`` is on::

    browser (private network) -> internal ALB (TLS, ACM certificate, WAF)
        -> S3 interface endpoint (IP targets) -> UI bucket
        -> /v1/*  -> execute-api interface endpoint -> private REST API
        -> /runtimes/* -> bedrock-agentcore interface endpoint -> agent runtimes (stream)

What the pattern requires, and what each part here does about it:

* S3 reads the bucket from the ``Host`` header. The AWS post names the bucket after the
  site's domain, because a load balancer could not change ``Host`` when it was written.
  It can now (listener-rule transforms), so each rule rewrites ``Host`` to the bucket's
  own S3 name and the UI bucket keeps its platform name. That matters: every wildcard
  S3 grant in the platform excludes platform buckets *by name pattern*
  (``constants.PlatformBuckets``), and a bucket named after a domain would fall outside
  it, letting a role meant for customer media write the UI.
* A load balancer can only target addresses, so the S3 *interface* endpoint's
  network interface addresses are the targets. A custom resource reads them.
* The bucket serves only that endpoint (``aws:SourceVpce``): a condition on an
  allow, not a public grant, and Block Public Access stays on.
* S3 cannot be health-checked as a site through the endpoint: the ALB sends the
  target's IP as ``Host``. The check is a connectivity check on port 80 and accepts any
  answer below 500, as the post advises; monitor the site itself from inside the VPC.
* The S3 REST endpoint has no index document, so a request for ``/`` or for a route of
  the single-page app is rewritten to ``/index.html`` by a listener-rule URL rewrite.
  Files (assets, downloads, JSON, images, fonts) are forwarded as they are. This is what
  the CloudFront function in ``frontend_site.py`` does for the public site.

* ``/media/*`` goes to the media gate Lambda (``media.workers.media_gate``). In public
  mode CloudFront checks the ``CloudFront-*`` signed cookies; a load balancer cannot, so
  the gate does the same check and returns the object from the Derived or Display
  bucket in pieces of at most 700 KB (the load balancer's Lambda reply limit is 1 MB).
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, Fn
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_elasticloadbalancingv2 as elbv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_route53_targets as route53_targets
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_wafv2 as wafv2
from aws_cdk import custom_resources as cr

from constants import Edge

from .._cdk import Construct
from . import waf_rules
from .frontend_site import CONTENT_SECURITY_POLICY

#: Paths that are files in the bucket and are forwarded as they are. Everything else is
#: a route of the single-page app and is served ``/index.html``.
#:
#: The same list as the ``STATIC`` expression in the CloudFront function
#: (``frontend_site.py``), which is the web-asset extensions the build emits plus the two
#: prefixes that hold files without one. There is deliberately no ``/assets/*`` prefix:
#: ``/assets/<id>`` is a page of the app, and only a path that ends in a file extension
#: is a file. A test keeps the two lists equal.
STATIC_PATHS: tuple[str, ...] = (
    "/.well-known/*",
    "/downloads/*",
    *(
        f"*.{extension}"
        for extension in (
            "js",
            "mjs",
            "css",
            "map",
            "json",
            "txt",
            "xml",
            "ico",
            "png",
            "jpg",
            "jpeg",
            "gif",
            "svg",
            "webp",
            "avif",
            "bmp",
            "woff",
            "woff2",
            "ttf",
            "otf",
            "eot",
            "wasm",
            "webmanifest",
            "pdf",
        )
    ),
)

#: A load balancer rule holds at most five condition values in all. One is the site's
#: host name (every rule requires it), which leaves four paths.
_VALUES_PER_RULE = 4
STATIC_PATH_GROUPS: tuple[tuple[str, ...], ...] = tuple(
    STATIC_PATHS[i : i + _VALUES_PER_RULE] for i in range(0, len(STATIC_PATHS), _VALUES_PER_RULE)
)

#: Listener-rule priorities. The API rule comes first so ``/v1/x.json`` is an API call.
#: The media rule comes before the static-file rules so ``/media/thumb/x.jpg`` reaches
#: the gate and not the UI bucket.
_API_PRIORITY = 10
_RUNTIME_PRIORITY = 12
_MEDIA_PRIORITY = 15

#: The AI assistant's stream is one long response (server-sent events). A load balancer
#: closes a connection that sends nothing for ``idle_timeout``, and a tool call or a long
#: model turn can be quiet for minutes. AgentCore keeps a request open for up to 15
#: minutes, so the site waits as long.
_IDLE_TIMEOUT = Duration.minutes(15)
_STATIC_PRIORITY = 20
_SPA_PRIORITY = 100

#: Response headers the ALB can set. It cannot set Referrer-Policy, Permissions-Policy or
#: X-XSS-Protection, which the CloudFront response headers policy does.
_RESPONSE_HEADERS = {
    "routing.http.response.strict_transport_security.header_value": (
        "max-age=31536000; includeSubDomains"
    ),
    "routing.http.response.x_content_type_options.header_value": "nosniff",
    "routing.http.response.x_frame_options.header_value": "DENY",
    "routing.http.response.content_security_policy.header_value": CONTENT_SECURITY_POLICY,
    "routing.http.response.server.enabled": "false",
}


@dataclass
class PrivateApiRoute:
    """Where the ALB sends ``/v1/*`` when the REST API is private.

    ``network_interface_ids`` are the execute-api endpoint's, one per private subnet.
    ``host`` is the API's name on that endpoint, written into the ``Host`` header so
    API Gateway can tell which API the request is for.
    """

    network_interface_ids: list[str]
    host: str


@dataclass
class PrivateRuntimeRoute:
    """Where the ALB sends ``/runtimes/*``: the AI assistant's stream.

    The browser cannot reach the public AgentCore data plane from a private network,
    so the agents API hands it a stream URL on this site (``run_catalog``), and the
    ALB forwards it to the ``bedrock-agentcore`` interface endpoint. ``host`` is the
    service's regional name (``bedrock-agentcore.<region>.amazonaws.com``), which the
    endpoint's private DNS is off for. The path is the data plane's own
    (``/runtimes/<arn>/invocations``), so it is forwarded as it is.
    """

    network_interface_ids: list[str]
    host: str


@dataclass
class PrivateUiSiteProps:
    """Properties for :class:`PrivateUiSite`."""

    environment: str
    resource_prefix: str
    bucket: s3.IBucket
    vpc: ec2.IVpc
    domain_name: str
    certificate_arn: str
    allowed_cidrs: list[str]
    #: The S3 interface endpoint's id and network interface ids (CoreStack publishes both).
    s3_endpoint_id: str
    s3_network_interface_ids: list[str]
    hosted_zone_id: str | None = None
    hosted_zone_name: str | None = None
    api_route: PrivateApiRoute | None = None
    runtime_route: PrivateRuntimeRoute | None = None
    #: The Lambda that serves ``/media/*`` (the signed-cookie check CloudFront does in
    #: public mode). None leaves ``/media/*`` to the single-page app rule, as before.
    media_gate: lambda_.IFunction | None = None
    enable_waf: bool = True


class PrivateUiSite(Construct):
    """Internal ALB, listener rules, WAF and DNS for the private UI.

    Stands where ``CloudFrontDistribution`` stands: ``AutomatedUIDeployment`` uses the
    same four read-only names (``domain_name``, ``url``, ``distribution_id`` and
    ``distribution_domain_name``) from whichever it built.
    """

    def __init__(self, scope: Construct, construct_id: str, props: PrivateUiSiteProps) -> None:
        super().__init__(scope, construct_id)
        self._domain = props.domain_name

        self._allow_bucket_from_endpoint(props)

        alb_sg = ec2.SecurityGroup(
            self,
            "AlbSg",
            vpc=props.vpc,
            description="Media Lake private UI load balancer - HTTPS from the allowed networks",
        )
        for cidr in props.allowed_cidrs:
            peer = ec2.Peer.ipv4(cidr)
            alb_sg.add_ingress_rule(
                peer, ec2.Port.tcp(443), "network.private_deployment.allowed_cidrs"
            )
            alb_sg.add_ingress_rule(peer, ec2.Port.tcp(80), "redirect to HTTPS")

        self.alb = elbv2.ApplicationLoadBalancer(
            self,
            "Alb",
            vpc=props.vpc,
            internet_facing=False,
            vpc_subnets=ec2.SubnetSelection(subnets=props.vpc.private_subnets),
            security_group=alb_sg,
            drop_invalid_header_fields=True,
            idle_timeout=_IDLE_TIMEOUT,
        )

        listener = self.alb.add_listener(
            "Https",
            port=443,
            # open=False: the listener's default opens its port to 0.0.0.0/0. Only the
            # allowed networks, added to the security group above, may reach it.
            open=False,
            protocol=elbv2.ApplicationProtocol.HTTPS,
            certificates=[elbv2.ListenerCertificate.from_arn(props.certificate_arn)],
            ssl_policy=elbv2.SslPolicy.RECOMMENDED_TLS,
            default_action=elbv2.ListenerAction.fixed_response(
                404, content_type="text/plain", message_body="Not found"
            ),
        )
        # Response headers are attributes of the listener, not of the load balancer (a
        # deploy refused them there). The L2 listener has no setter, so the L1 carries them.
        cfn_listener = listener.node.default_child
        cfn_listener.listener_attributes = [
            elbv2.CfnListener.ListenerAttributeProperty(key=name, value=value)
            for name, value in _RESPONSE_HEADERS.items()
        ]
        self.alb.add_redirect(
            open=False,
            source_protocol=elbv2.ApplicationProtocol.HTTP,
            source_port=80,
            target_protocol=elbv2.ApplicationProtocol.HTTPS,
            target_port=443,
        )

        s3_group = self._target_group(
            "S3Targets",
            props.vpc,
            props.s3_network_interface_ids,
            health=elbv2.HealthCheck(
                protocol=elbv2.Protocol.HTTP,
                port="80",
                path="/",
                healthy_http_codes="200-499",
                interval=Duration.seconds(30),
            ),
        )

        if props.api_route is not None:
            api_group = self._target_group(
                "ApiTargets",
                props.vpc,
                props.api_route.network_interface_ids,
                health=elbv2.HealthCheck(
                    protocol=elbv2.Protocol.HTTPS,
                    path="/",
                    healthy_http_codes="200-499",
                    interval=Duration.seconds(30),
                ),
            )
            self._rule(
                "ApiRule",
                listener,
                _API_PRIORITY,
                api_group,
                ["/v1/*"],
                host=props.api_route.host,
            )

        if props.runtime_route is not None:
            runtime_group = self._target_group(
                "RuntimeTargets",
                props.vpc,
                props.runtime_route.network_interface_ids,
                health=elbv2.HealthCheck(
                    protocol=elbv2.Protocol.HTTPS,
                    path="/",
                    healthy_http_codes="200-499",
                    interval=Duration.seconds(30),
                ),
            )
            self._rule(
                "RuntimeRule",
                listener,
                _RUNTIME_PRIORITY,
                runtime_group,
                ["/runtimes/*"],
                host=props.runtime_route.host,
            )

        if props.media_gate is not None:
            from aws_cdk.aws_elasticloadbalancingv2_targets import LambdaTarget

            # A Lambda target group grants the load balancer invoke on the function.
            media_group = elbv2.ApplicationTargetGroup(
                self,
                "MediaGateTargets",
                target_type=elbv2.TargetType.LAMBDA,
                targets=[LambdaTarget(props.media_gate)],
            )
            # Every cookie header the browser sends must reach the gate whole.
            media_group.set_attribute("lambda.multi_value_headers.enabled", "true")
            self._rule(
                "MediaRule",
                listener,
                _MEDIA_PRIORITY,
                media_group,
                ["/media/*"],
                host=None,
            )

        # S3 finds the bucket from the Host header, so every S3 rule names the bucket.
        bucket_host = props.bucket.bucket_regional_domain_name
        for index, paths in enumerate(STATIC_PATH_GROUPS):
            self._rule(
                f"StaticRule{index + 1}",
                listener,
                _STATIC_PRIORITY + index,
                s3_group,
                list(paths),
                host=bucket_host,
            )
        self._rule(
            "SpaRule",
            listener,
            _SPA_PRIORITY,
            s3_group,
            ["/*"],
            host=bucket_host,
            path="/index.html",
        )

        if props.enable_waf:
            self._web_acl(props)

        if props.hosted_zone_id and props.hosted_zone_name:
            zone = route53.HostedZone.from_hosted_zone_attributes(
                self,
                "Zone",
                hosted_zone_id=props.hosted_zone_id,
                zone_name=props.hosted_zone_name,
            )
            route53.ARecord(
                self,
                "Alias",
                zone=zone,
                record_name=props.domain_name,
                target=route53.RecordTarget.from_alias(
                    route53_targets.LoadBalancerTarget(self.alb)
                ),
            )

    # ------------------------------------------------------------------
    # Parts
    # ------------------------------------------------------------------

    @staticmethod
    def _allow_bucket_from_endpoint(props: PrivateUiSiteProps) -> None:
        """Let the S3 interface endpoint read the UI bucket, and nothing else.

        An allow with a condition, as the AWS post gives it. No other principal is
        named, and the bucket keeps all four Block Public Access settings.
        """
        props.bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="PrivateUiReadThroughTheEndpoint",
                effect=iam.Effect.ALLOW,
                principals=[iam.AnyPrincipal()],
                actions=["s3:GetObject"],
                resources=[props.bucket.arn_for_objects("*")],
                conditions={"StringEquals": {"aws:SourceVpce": props.s3_endpoint_id}},
            )
        )

    def _addresses(self, construct_id: str, network_interface_ids: list[str]) -> list[str]:
        """The private IPv4 address of each network interface, read at deploy time.

        A load balancer registers addresses, and an interface endpoint publishes
        network interface ids, so one ``DescribeNetworkInterfaces`` call turns the
        second into the first. Re-reads when the ids change.
        """
        call = cr.AwsSdkCall(
            service="EC2",
            action="describeNetworkInterfaces",
            parameters={"NetworkInterfaceIds": network_interface_ids},
            physical_resource_id=cr.PhysicalResourceId.of(
                Fn.join("-", [construct_id, *network_interface_ids])
            ),
            # Only the addresses. The whole answer is several kilobytes per interface,
            # and a custom resource may return 4 KB: without this the deploy fails with
            # "Response object is too long".
            output_paths=[
                f"NetworkInterfaces.{index}.PrivateIpAddress"
                for index in range(len(network_interface_ids))
            ],
        )
        lookup = cr.AwsCustomResource(
            self,
            f"{construct_id}Addresses",
            on_create=call,
            on_update=call,
            # DescribeNetworkInterfaces does not support resource-level permissions.
            policy=cr.AwsCustomResourcePolicy.from_statements(
                [iam.PolicyStatement(actions=["ec2:DescribeNetworkInterfaces"], resources=["*"])]
            ),
            install_latest_aws_sdk=False,
        )
        return [
            lookup.get_response_field(f"NetworkInterfaces.{index}.PrivateIpAddress")
            for index in range(len(network_interface_ids))
        ]

    def _target_group(
        self,
        construct_id: str,
        vpc: ec2.IVpc,
        network_interface_ids: list[str],
        *,
        health: elbv2.HealthCheck,
    ) -> elbv2.ApplicationTargetGroup:
        from aws_cdk.aws_elasticloadbalancingv2_targets import IpTarget

        return elbv2.ApplicationTargetGroup(
            self,
            construct_id,
            vpc=vpc,
            target_type=elbv2.TargetType.IP,
            protocol=elbv2.ApplicationProtocol.HTTPS,
            port=443,
            targets=[
                IpTarget(address)
                for address in self._addresses(construct_id, network_interface_ids)
            ],
            health_check=health,
        )

    def _rule(
        self,
        construct_id: str,
        listener: elbv2.ApplicationListener,
        priority: int,
        target_group: elbv2.ApplicationTargetGroup,
        paths: list[str],
        *,
        host: str | None,
        path: str | None = None,
    ) -> None:
        """One forward rule on a path condition, rewriting ``Host`` and optionally the path.

        ``host`` replaces the browser's ``Host`` header with the name the target knows
        itself by: the bucket's S3 name, or the API's. ``path`` replaces the whole path
        (the single-page app's routes all become ``/index.html``). A rule takes at most
        one rewrite of each kind. The L2 listener has no transform support, so the rule
        is the L1 resource.
        """
        rule = elbv2.CfnListenerRule(
            self,
            construct_id,
            listener_arn=listener.listener_arn,
            priority=priority,
            conditions=[
                # Only the site's own name is served. A request that reaches the load
                # balancer under any other name (its address, its AWS name, a name an
                # attacker points at it) falls through to the listener's 404.
                elbv2.CfnListenerRule.RuleConditionProperty(
                    field="host-header",
                    host_header_config=elbv2.CfnListenerRule.HostHeaderConfigProperty(
                        values=[self._domain]
                    ),
                ),
                elbv2.CfnListenerRule.RuleConditionProperty(
                    field="path-pattern",
                    path_pattern_config=elbv2.CfnListenerRule.PathPatternConfigProperty(
                        values=paths
                    ),
                ),
            ],
            actions=[
                elbv2.CfnListenerRule.ActionProperty(
                    type="forward", target_group_arn=target_group.target_group_arn
                )
            ],
        )

        def _everything_becomes(
            replacement: str,
        ) -> elbv2.CfnListenerRule.RewriteConfigObjectProperty:
            return elbv2.CfnListenerRule.RewriteConfigObjectProperty(
                rewrites=[
                    elbv2.CfnListenerRule.RewriteConfigProperty(regex="^.*$", replace=replacement)
                ]
            )

        # ``host`` None: the target takes the request as it came (the media gate Lambda,
        # which checks the site's name itself).
        transforms = []
        if host is not None:
            transforms.append(
                elbv2.CfnListenerRule.TransformProperty(
                    type="host-header-rewrite", host_header_rewrite_config=_everything_becomes(host)
                )
            )
        if path is not None:
            transforms.append(
                elbv2.CfnListenerRule.TransformProperty(
                    type="url-rewrite", url_rewrite_config=_everything_becomes(path)
                )
            )
        if transforms:
            rule.transforms = transforms
        # A rule is only valid once its target group is attached to the load balancer.
        rule.node.add_dependency(target_group.load_balancer_attached)

    def _web_acl(self, props: PrivateUiSiteProps) -> None:
        """The AWS managed baseline, the one the CloudFront and API ACLs use."""
        name = f"{props.resource_prefix}-{props.environment}-private-ui-waf"
        web_acl = wafv2.CfnWebACL(
            self,
            "WebAcl",
            name=name,
            scope="REGIONAL",
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            visibility_config=waf_rules.web_acl_visibility("PrivateUiWebACL"),
            rules=[
                *waf_rules.managed_baseline_rules(metric_suffix="PrivateUi"),
                # The same two per-IP limits the CloudFront ACL applies (EdgeStack). The
                # load balancer sees the client's own address, as CloudFront does.
                waf_rules.rate_limit_rule("RateLimitRule", 6, Edge.CLOUDFRONT_RATE_LIMIT_PER_5MIN),
                waf_rules.rate_limit_rule(
                    "PasswordResetRateLimit",
                    7,
                    Edge.PASSWORD_RESET_RATE_LIMIT_PER_5MIN,
                    path_prefix=Edge.PASSWORD_RESET_PATH_PREFIX,
                    block_response=waf_rules.throttle_response(),
                ),
            ],
        )
        wafv2.CfnWebACLAssociation(
            self,
            "WebAclAssociation",
            resource_arn=self.alb.load_balancer_arn,
            web_acl_arn=web_acl.attr_arn,
        )

    # ------------------------------------------------------------------
    # The names AutomatedUIDeployment reads from its edge
    # ------------------------------------------------------------------

    @property
    def domain_name(self) -> str:
        return self._domain

    @property
    def distribution_domain_name(self) -> str:
        return self._domain

    @property
    def url(self) -> str:
        return f"https://{self._domain}"

    @property
    def distribution_id(self) -> str:
        """There is no distribution. A fixed word, because SSM and CodeBuild refuse ''."""
        return "none-private-ui"


__all__ = [
    "STATIC_PATH_GROUPS",
    "PrivateApiRoute",
    "PrivateRuntimeRoute",
    "PrivateUiSite",
    "PrivateUiSiteProps",
]
