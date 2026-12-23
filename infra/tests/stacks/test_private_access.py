"""``network.private_deployment``: what the switch builds.

Synthesizes the pieces in isolation: the REST API construct, the endpoints CoreStack
creates, LambdaFactory's VPC decision and the private UI's load balancer. Public mode
is pinned too, because "off by default" is the property that matters most.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment, Stack, assertions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3

from constants import ApiGateway, EnvVars
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.core import private_access as pa
from constructs.edge.private_ui import (
    STATIC_PATH_GROUPS,
    STATIC_PATHS,
    PrivateApiRoute,
    PrivateRuntimeRoute,
    PrivateUiSite,
    PrivateUiSiteProps,
)
from constructs.edge.rest_api import BaseApiGateway, BaseApiGatewayProps
from stacks.core_stack import CoreStack, CoreStackProps

ENV = Environment(account="123456789012", region="us-east-1")
INFRA = Path(__file__).resolve().parents[2]
PREFIX, NAME = "mlake", "dev"
CERT = "arn:aws:acm:us-east-1:123456789012:certificate/12345678-1234-1234-1234-123456789012"


@pytest.fixture(autouse=True)
def _reset_registry():
    pa._REGISTERED.clear()
    yield
    pa._REGISTERED.clear()


def _of_type(template: assertions.Template, type_: str) -> dict[str, dict]:
    return template.find_resources(type_)


def _condition(rule: dict, field: str, config: str) -> list[str]:
    """The values of one condition of a listener rule's properties, or []."""
    for condition in rule["Conditions"]:
        if condition["Field"] == field:
            return list(condition[config]["Values"])
    return []


def _paths(rule: dict) -> list[str]:
    return _condition(rule, "path-pattern", "PathPatternConfig")


def _hosts(rule: dict) -> list[str]:
    return _condition(rule, "host-header", "HostHeaderConfig")


class TestRegistry:
    def test_unregistered_means_off(self):
        assert pa.private_deployment(resource_prefix=PREFIX, environment=NAME) is False

    def test_the_switch_is_kept_per_environment(self):
        pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=True)
        assert pa.private_deployment(resource_prefix=PREFIX, environment=NAME)
        assert not pa.private_deployment(resource_prefix=PREFIX, environment="prod")


class TestPrivateApiConstruct:
    @staticmethod
    def _api(**kw) -> assertions.Template:
        app = App()
        stack = Stack(app, "ApiStack", env=ENV)
        BaseApiGateway(
            stack,
            "Api",
            BaseApiGatewayProps(
                environment=NAME,
                resource_prefix=PREFIX,
                app_name=PREFIX,
                deploy_api=True,
                enable_waf=False,
                **kw,
            ),
        )
        return assertions.Template.from_stack(stack)

    def test_public_is_still_regional(self):
        api = next(
            iter(_of_type(self._api(endpoint_type="REGIONAL"), "AWS::ApiGateway::RestApi").values())
        )
        assert api["Properties"]["EndpointConfiguration"] == {"Types": ["REGIONAL"]}
        # An allow-only policy, never none: CloudFormation keeps an old deny policy when
        # the property is removed, which broke the API after private_api went off.
        statements = api["Properties"]["Policy"]["Statement"]
        assert [s["Effect"] for s in statements] == ["Allow"]
        assert "Condition" not in statements[0]

    def test_private_admits_one_endpoint_and_denies_the_rest(self):
        template = self._api(endpoint_type=ApiGateway.PRIVATE, vpc_endpoint_id="vpce-0abc")
        api = next(iter(_of_type(template, "AWS::ApiGateway::RestApi").values()))
        assert api["Properties"]["EndpointConfiguration"] == {
            "Types": ["PRIVATE"],
            "VpcEndpointIds": ["vpce-0abc"],
        }
        statements = api["Properties"]["Policy"]["Statement"]
        effects = {s["Effect"]: s for s in statements}
        assert set(effects) == {"Allow", "Deny"}
        assert effects["Deny"]["Condition"] == {"StringNotEquals": {"aws:SourceVpce": "vpce-0abc"}}
        assert "Condition" not in effects["Allow"]

    def test_a_private_api_needs_its_endpoint(self):
        with pytest.raises(ValueError, match="needs vpc_endpoint_id"):
            self._api(endpoint_type=ApiGateway.PRIVATE)

    def test_a_public_api_refuses_an_endpoint(self):
        with pytest.raises(ValueError, match="only a"):
            self._api(endpoint_type="REGIONAL", vpc_endpoint_id="vpce-0abc")

    def test_the_published_url_is_the_apis_usual_name(self):
        """Found on the first deploy: callers must keep ``<api-id>.execute-api...``.

        The endpoint-specific name (``<api-id>-<vpce-id>``) made every service call
        fail with 401, because ``caller_proof`` binds a proof to the first label of
        the host and the authorizer expects the bare API id.
        """
        template = self._api(endpoint_type=ApiGateway.PRIVATE, vpc_endpoint_id="vpce-0abc")
        values = [
            p["Properties"]["Value"]
            for p in _of_type(template, "AWS::SSM::Parameter").values()
            if p["Properties"].get("Description") == "REST API endpoint URL"
        ]
        assert len(values) == 1
        rendered = str(values[0])
        assert "vpce-0abc" not in rendered
        assert ".execute-api." in rendered


class TestPrivateApiHostAlias:
    @staticmethod
    def _template() -> assertions.Template:
        stack = Stack(App(), "Api", env=ENV)
        pa.alias_private_api_host(
            stack, rest_api_id="abc123", resource_prefix=PREFIX, environment=NAME
        )
        return assertions.Template.from_stack(stack)

    def test_a_private_zone_holds_exactly_the_apis_name(self):
        (zone,) = _of_type(self._template(), "AWS::Route53::HostedZone").values()
        assert "abc123.execute-api." in str(zone["Properties"]["Name"])
        # Private: attached to a VPC. A zone for the whole execute-api domain would
        # hide every public API in the Region from the VPC.
        assert len(zone["Properties"]["VPCs"]) == 1
        assert "vpce" not in str(zone["Properties"]["Name"])

    def test_the_name_is_an_alias_to_the_endpoint(self):
        (record,) = _of_type(self._template(), "AWS::Route53::RecordSet").values()
        assert record["Properties"]["Type"] == "A"
        assert "abc123.execute-api." in str(record["Properties"]["Name"])
        alias = record["Properties"]["AliasTarget"]
        assert "vpc-endpoint-dns-entry" in str(self._template().to_json()["Parameters"])
        assert set(alias) == {"DNSName", "HostedZoneId", "EvaluateTargetHealth"}

    def test_the_host_does_not_change_with_the_endpoint(self):
        assert "vpce" not in pa.api_host("abc123")
        assert pa.api_host("abc123").startswith("abc123.execute-api.")


class TestCoreStackEndpoints:
    @staticmethod
    def _core(**kw) -> assertions.Template:
        app = App()
        stack = CoreStack(
            app,
            "Core",
            props=CoreStackProps(environment=NAME, resource_prefix=PREFIX, **kw),
            env=ENV,
        )
        return assertions.Template.from_stack(stack)

    @staticmethod
    def _services(template: assertions.Template) -> list[str]:
        return [
            str(r["Properties"].get("ServiceName"))
            for r in _of_type(template, "AWS::EC2::VPCEndpoint").values()
        ]

    def test_off_by_default(self):
        services = self._services(self._core())
        assert not any("execute-api" in s for s in services)
        assert sum("s3" in s for s in services) == 1  # the gateway endpoint only

    def test_a_private_deployment_adds_the_three_interface_endpoints(self):
        template = self._core(private_deployment=True)
        endpoints = list(_of_type(template, "AWS::EC2::VPCEndpoint").values())

        api = [e for e in endpoints if "execute-api" in str(e["Properties"]["ServiceName"])]
        assert len(api) == 1
        assert api[0]["Properties"]["PrivateDnsEnabled"] is False
        assert api[0]["Properties"]["VpcEndpointType"] == "Interface"

        s3_endpoints = [e for e in endpoints if "s3" in str(e["Properties"]["ServiceName"])]
        interface = [
            e for e in s3_endpoints if e["Properties"].get("VpcEndpointType") == "Interface"
        ]
        assert len(s3_endpoints) == 2 and len(interface) == 1  # the gateway one stays
        assert interface[0]["Properties"]["PrivateDnsEnabled"] is False

        # The AI assistant's stream (/runtimes/*): the data plane, private DNS off so an
        # endpoint from network.endpoints.bedrock_agentcore can keep the name.
        agentcore = [
            e
            for e in endpoints
            if e["Properties"]["ServiceName"] == f"com.amazonaws.{ENV.region}.bedrock-agentcore"
        ]
        assert len(agentcore) == 1
        assert agentcore[0]["Properties"]["PrivateDnsEnabled"] is False
        assert agentcore[0]["Properties"]["VpcEndpointType"] == "Interface"

    def test_the_api_endpoint_admits_the_vpc_only(self):
        """Networks outside the VPC reach the API through the load balancer's /v1 rule,
        never at the endpoint: no security group here names an outside range."""
        template = self._core(private_deployment=True)
        (api,) = [
            e
            for e in _of_type(template, "AWS::EC2::VPCEndpoint").values()
            if "execute-api" in str(e["Properties"]["ServiceName"])
        ]
        assert len(api["Properties"]["SecurityGroupIds"]) == 1
        descriptions = [
            g["Properties"]["GroupDescription"]
            for g in _of_type(template, "AWS::EC2::SecurityGroup").values()
        ]
        assert not any("allowed networks" in d for d in descriptions)

    def test_only_a_private_deployment_asks_for_its_service_linked_roles(self):
        """A fresh account has no load balancer role, and dev10 had neither AgentCore
        network role (VPC runtimes, Lattice gateway targets)."""

        def _asked(template: assertions.Template) -> str:
            return str(
                [r["Properties"].get("Create") for r in _of_type(template, "Custom::AWS").values()]
            )

        private = _asked(self._core(private_deployment=True))
        public = _asked(self._core())
        for principal in (
            "elasticloadbalancing.amazonaws.com",
            "network.bedrock-agentcore.amazonaws.com",
            "bedrock-agentcore.amazonaws.com",
        ):
            assert f'"AWSServiceName":"{principal}"' in private
            assert f'"AWSServiceName":"{principal}"' not in public

    def test_the_endpoint_ids_reach_ssm(self):
        template = self._core(private_deployment=True)
        names = {
            p["Properties"]["Name"]
            for p in _of_type(template, "AWS::SSM::Parameter").values()
            if "Name" in p["Properties"]
        }
        for suffix in (
            "/api-gateway/private/vpc-endpoint-id",
            "/api-gateway/private/vpc-endpoint-eni-ids",
            "/ui/private/s3-endpoint-id",
            "/ui/private/s3-endpoint-eni-ids",
            "/ui/private/agentcore-endpoint-id",
            "/ui/private/agentcore-endpoint-eni-ids",
        ):
            assert f"/{PREFIX}/{NAME}{suffix}" in names


class TestRuntimeNetworkEnvironment:
    """Functions created at run time (connectors, pipeline nodes) learn where the VPC is."""

    @staticmethod
    def _env(private_api: bool) -> dict:
        pa.register_private_deployment(
            resource_prefix=PREFIX, environment=NAME, enabled=private_api
        )
        stack = Stack(App(), "Creator", env=ENV)
        return stack.resolve(
            pa.runtime_network_environment(stack, resource_prefix=PREFIX, environment=NAME)
        )

    def test_public_api_adds_nothing(self):
        assert self._env(private_api=False) == {}

    def test_private_api_names_subnets_and_security_group(self):
        env = self._env(private_api=True)
        assert set(env) == {"RUNTIME_LAMBDA_SUBNET_IDS", "RUNTIME_LAMBDA_SECURITY_GROUP_IDS"}
        # The names the backend helper reads (shared_utilities.runtime_network).
        helper = (
            INFRA.parent
            / "layers"
            / "shared-utilities"
            / "python"
            / "shared_utilities"
            / "runtime_network.py"
        ).read_text()
        for name in env:
            assert f'"{name}"' in helper
        assert env["RUNTIME_LAMBDA_SUBNET_IDS"]
        assert env["RUNTIME_LAMBDA_SECURITY_GROUP_IDS"]

    def test_infra_and_backend_agree_on_the_network_interface_actions(self):
        """The boundary (infra) must allow every action the role policy (backend) grants,
        and the connector boundary file lists the same ones."""
        helper = (
            INFRA.parent
            / "layers"
            / "shared-utilities"
            / "python"
            / "shared_utilities"
            / "runtime_network.py"
        ).read_text()
        backend = set(re.findall(r'"(ec2:[A-Za-z]+)"', helper))
        assert backend == set(pa.VPC_ACCESS_ACTIONS)
        boundary = json.loads(
            (
                INFRA.parent
                / "backend"
                / "src"
                / "connectors"
                / "api"
                / "connector_role_boundary.json"
            ).read_text()
        )
        (net,) = [s for s in boundary["Statement"] if s.get("Sid") == "RuntimeVpcNetworkInterfaces"]
        assert set(net["Action"]) == set(pa.VPC_ACCESS_ACTIONS)

    def test_the_creator_may_describe_the_network(self):
        assert set(pa.RUNTIME_VPC_CREATOR_ACTIONS) == {
            "ec2:DescribeSecurityGroups",
            "ec2:DescribeSubnets",
            "ec2:DescribeVpcs",
        }


class TestLambdaFactoryVpcDecision:
    @staticmethod
    def _function_vpc(env: dict[str, str], *, vpc: bool = False, private_api: bool) -> dict | None:
        pa.register_private_deployment(
            resource_prefix=PREFIX, environment=NAME, enabled=private_api
        )
        app = App()
        stack = Stack(app, "Svc", env=ENV)
        factory = LambdaFactory(
            stack,
            "Factory",
            LambdaFactoryProps(environment=NAME, resource_prefix=PREFIX, event_bus_name="bus"),
        )
        # Only the decision is under test, not the function it would build.
        config = factory._vpc_config_for(vpc, env)
        return None if config is None else {"vpc": config.vpc, "sg": config.security_groups}

    def test_a_function_without_the_api_url_stays_outside(self):
        assert self._function_vpc({"OTHER": "x"}, private_api=True) is None

    def test_with_a_public_api_nothing_moves(self):
        assert self._function_vpc({EnvVars.PLATFORM_API_BASE_URL: "u"}, private_api=False) is None

    @pytest.mark.parametrize("key", sorted(EnvVars.API_ADDRESS_ENV_KEYS))
    def test_every_api_url_name_pulls_a_function_into_the_vpc(self, key):
        config = self._function_vpc({key: "u"}, private_api=True)
        assert config is not None and config["sg"]

    def test_a_function_with_its_own_role_gets_the_network_interface_policy(self):
        """Found on the first deploy: CDK adds the policy only to roles it creates.

        A function on a shared role that was moved into the VPC failed to create with
        "The provided execution role does not have permissions to call
        CreateNetworkInterface on EC2".
        """
        pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=True)
        stack = Stack(App(), "Svc", env=ENV)
        factory = LambdaFactory(
            stack,
            "Factory",
            LambdaFactoryProps(environment=NAME, resource_prefix=PREFIX, event_bus_name="bus"),
        )
        role = factory.role_class("workers")
        env = {EnvVars.PLATFORM_API_BASE_URL: "u"}
        assert factory._vpc_config_for(False, env, role) is not None
        # A second function on the same role must not add the policy twice.
        assert factory._vpc_config_for(False, env, role) is not None
        template = assertions.Template.from_stack(stack)
        (made,) = _of_type(template, "AWS::IAM::Role").values()
        arns = [str(arn) for arn in made["Properties"]["ManagedPolicyArns"]]
        assert sum("AWSLambdaVPCAccessExecutionRole" in arn for arn in arns) == 1

    def test_a_shared_role_is_untouched_while_the_api_is_public(self):
        pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=False)
        stack = Stack(App(), "Svc", env=ENV)
        factory = LambdaFactory(
            stack,
            "Factory",
            LambdaFactoryProps(environment=NAME, resource_prefix=PREFIX, event_bus_name="bus"),
        )
        role = factory.role_class("workers")
        assert factory._vpc_config_for(False, {EnvVars.PLATFORM_API_BASE_URL: "u"}, role) is None
        template = assertions.Template.from_stack(stack)
        (made,) = _of_type(template, "AWS::IAM::Role").values()
        assert "AWSLambdaVPCAccessExecutionRole" not in str(made["Properties"]["ManagedPolicyArns"])

    def test_a_function_that_asked_for_the_vpc_keeps_it_either_way(self):
        pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=False)
        stack = Stack(App(), "Svc", env=ENV)
        vpc = ec2.Vpc.from_vpc_attributes(
            stack, "V", vpc_id="vpc-1", availability_zones=["a"], private_subnet_ids=["subnet-1"]
        )
        factory = LambdaFactory(
            stack,
            "Factory",
            LambdaFactoryProps(
                environment=NAME,
                resource_prefix=PREFIX,
                event_bus_name="bus",
                vpc=vpc,
                lambda_sg=ec2.SecurityGroup.from_security_group_id(stack, "S", "sg-1"),
            ),
        )
        assert factory._vpc_config_for(True, {}) is not None


class TestPrivateUiSite:
    @staticmethod
    def _site(api_route: PrivateApiRoute | None = None, **kw) -> assertions.Template:
        app = App()
        stack = Stack(app, "Ui", env=ENV)
        vpc = ec2.Vpc.from_vpc_attributes(
            stack,
            "Vpc",
            vpc_id="vpc-1",
            availability_zones=["us-east-1a", "us-east-1b"],
            private_subnet_ids=["subnet-1", "subnet-2"],
        )
        bucket = s3.Bucket(stack, "Bucket", bucket_name="medialake.corp.example.com")
        PrivateUiSite(
            stack,
            "Site",
            PrivateUiSiteProps(
                environment=NAME,
                resource_prefix=PREFIX,
                bucket=bucket,
                vpc=vpc,
                domain_name="medialake.corp.example.com",
                certificate_arn=CERT,
                allowed_cidrs=["10.20.0.0/16"],
                s3_endpoint_id="vpce-s3",
                s3_network_interface_ids=["eni-1", "eni-2"],
                api_route=api_route,
                **kw,
            ),
        )
        return assertions.Template.from_stack(stack)

    def test_the_load_balancer_is_internal(self):
        lb = next(
            iter(_of_type(self._site(), "AWS::ElasticLoadBalancingV2::LoadBalancer").values())
        )
        assert lb["Properties"]["Scheme"] == "internal"

    def test_security_headers_are_listener_attributes(self):
        """Found on a deploy: the load balancer refuses these keys; the listener takes them."""
        template = self._site()
        (lb,) = _of_type(template, "AWS::ElasticLoadBalancingV2::LoadBalancer").values()
        lb_keys = {a["Key"] for a in lb["Properties"].get("LoadBalancerAttributes", [])}
        assert not any(key.startswith("routing.http.response.") for key in lb_keys)
        (https_listener,) = (
            listener["Properties"]
            for listener in _of_type(template, "AWS::ElasticLoadBalancingV2::Listener").values()
            if listener["Properties"]["Port"] == 443
        )
        attributes = {a["Key"]: a["Value"] for a in https_listener["ListenerAttributes"]}
        assert attributes["routing.http.response.strict_transport_security.header_value"]
        assert attributes["routing.http.response.x_content_type_options.header_value"] == "nosniff"
        assert attributes["routing.http.response.server.enabled"] == "false"
        csp = attributes["routing.http.response.content_security_policy.header_value"]
        assert "default-src 'self'" in csp
        # The load balancer caps a header value at 1,024 bytes.
        assert len(csp.encode()) <= 1024

    def test_only_the_allowed_networks_reach_it(self):
        groups = _of_type(self._site(), "AWS::EC2::SecurityGroup").values()
        ingress = [i for g in groups for i in g["Properties"].get("SecurityGroupIngress", [])]
        assert {i["CidrIp"] for i in ingress} == {"10.20.0.0/16"}
        assert {i["FromPort"] for i in ingress} == {80, 443}

    def test_the_bucket_serves_only_the_endpoint(self):
        policy = next(iter(_of_type(self._site(), "AWS::S3::BucketPolicy").values()))
        mine = [
            s
            for s in policy["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "PrivateUiReadThroughTheEndpoint"
        ]
        assert len(mine) == 1
        assert mine[0]["Condition"] == {"StringEquals": {"aws:SourceVpce": "vpce-s3"}}
        assert mine[0]["Action"] == "s3:GetObject"

    def test_the_file_list_is_the_cloudfront_functions_list(self):
        """Both fronts must agree on what is a file and what is a page of the app.

        In particular ``/assets/<id>`` is a page: only a path ending in a file extension
        is a file, so there is no ``/assets/*`` rule.
        """
        source = (INFRA / "constructs" / "edge" / "frontend_site.py").read_text()
        match = re.search(r"STATIC = /\\\\\.\(\?:([^)]+)\)\$/i", source)
        assert match, "the STATIC expression in the CloudFront function moved"
        extensions: set[str] = set()
        for part in match.group(1).split("|"):
            if "?" not in part:
                extensions.add(part)
                continue
            # "jpe?g" and "woff2?": the letter before "?" is optional, so two names.
            at = part.index("?")
            extensions.update({part[: at - 1] + part[at + 1 :], part[:at] + part[at + 1 :]})
        ours = {p[2:] for p in STATIC_PATHS if p.startswith("*.")}
        assert ours == extensions
        assert {p for p in STATIC_PATHS if not p.startswith("*.")} == {
            "/.well-known/*",
            "/downloads/*",
        }
        assert not any(p.startswith("/assets") for p in STATIC_PATHS)

    def test_files_pass_through_and_routes_become_index_html(self):
        rules = list(_of_type(self._site(), "AWS::ElasticLoadBalancingV2::ListenerRule").values())
        by_priority = {r["Properties"]["Priority"]: r["Properties"] for r in rules}
        assert sorted(by_priority) == [*range(20, 20 + len(STATIC_PATH_GROUPS)), 100]
        for index, group in enumerate(STATIC_PATH_GROUPS):
            rule = by_priority[20 + index]
            assert _paths(rule) == list(group)
            # A file keeps its path; only Host changes.
            assert [t["Type"] for t in rule["Transforms"]] == ["host-header-rewrite"]
            # Five condition values per rule in all: the host and at most four paths.
            assert len(group) + len(_hosts(rule)) <= 5
        spa = by_priority[100]
        assert _paths(spa) == ["/*"]
        kinds = {t["Type"]: t for t in spa["Transforms"]}
        assert set(kinds) == {"host-header-rewrite", "url-rewrite"}
        rewrite = kinds["url-rewrite"]["UrlRewriteConfig"]["Rewrites"][0]
        assert rewrite["Replace"] == "/index.html"

    def test_every_s3_rule_names_the_bucket_as_host(self):
        """S3 finds the bucket from Host, and the bucket keeps its platform name.

        The AWS post names the bucket after the domain instead. That would put the UI
        bucket outside the name pattern every wildcard S3 grant excludes
        (``PlatformBuckets``), so a role meant for customer media could write the UI.
        """
        template = self._site()
        (bucket,) = _of_type(template, "AWS::S3::Bucket").values()
        assert "BucketName" in bucket["Properties"]
        rules = _of_type(template, "AWS::ElasticLoadBalancingV2::ListenerRule").values()
        assert rules
        for rule in rules:
            host = next(
                t for t in rule["Properties"]["Transforms"] if t["Type"] == "host-header-rewrite"
            )
            replace = host["HostHeaderRewriteConfig"]["Rewrites"][0]["Replace"]
            assert "RegionalDomainName" in str(replace), replace

    def test_no_api_route_without_a_private_api(self):
        rules = _of_type(self._site(), "AWS::ElasticLoadBalancingV2::ListenerRule").values()
        assert not any(_paths(r["Properties"]) == ["/v1/*"] for r in rules)

    def test_only_the_sites_own_name_is_served(self):
        """A request under any other Host falls through to the listener's 404.

        Found on a deploy: the rules rewrote any Host, so the site answered on the load
        balancer's bare address.
        """
        route = PrivateApiRoute(network_interface_ids=["eni-a", "eni-b"], host="h.example")
        template = self._site(api_route=route)
        rules = _of_type(template, "AWS::ElasticLoadBalancingV2::ListenerRule").values()
        assert rules
        for rule in rules:
            assert _hosts(rule["Properties"]) == ["medialake.corp.example.com"]
        (https_listener,) = (
            listener["Properties"]
            for listener in _of_type(template, "AWS::ElasticLoadBalancingV2::Listener").values()
            if listener["Properties"]["Port"] == 443
        )
        (default,) = https_listener["DefaultActions"]
        assert default["Type"] == "fixed-response"
        assert default["FixedResponseConfig"]["StatusCode"] == "404"

    def test_a_private_api_gets_a_v1_route_with_its_host(self):
        route = PrivateApiRoute(network_interface_ids=["eni-a", "eni-b"], host="api-vpce.example")
        rules = _of_type(
            self._site(api_route=route), "AWS::ElasticLoadBalancingV2::ListenerRule"
        ).values()
        api = [r["Properties"] for r in rules if _paths(r["Properties"]) == ["/v1/*"]]
        assert len(api) == 1 and api[0]["Priority"] == 10
        (transform,) = api[0]["Transforms"]  # the path is kept: the stage is already v1
        assert transform["Type"] == "host-header-rewrite"
        assert transform["HostHeaderRewriteConfig"]["Rewrites"][0]["Replace"] == "api-vpce.example"

    def test_the_assistant_stream_goes_to_agentcore_before_the_file_rules(self):
        """/runtimes/<arn>/invocations reaches the bedrock-agentcore endpoint whole."""
        route = PrivateRuntimeRoute(
            network_interface_ids=["eni-r1", "eni-r2"],
            host="bedrock-agentcore.us-east-1.amazonaws.com",
        )
        rules = _of_type(
            self._site(runtime_route=route), "AWS::ElasticLoadBalancingV2::ListenerRule"
        ).values()
        (runtime,) = [r["Properties"] for r in rules if _paths(r["Properties"]) == ["/runtimes/*"]]
        assert runtime["Priority"] == 12 < 20
        (transform,) = runtime["Transforms"]  # the data plane's own path is kept
        assert transform["Type"] == "host-header-rewrite"
        replace = transform["HostHeaderRewriteConfig"]["Rewrites"][0]["Replace"]
        assert replace == "bedrock-agentcore.us-east-1.amazonaws.com"

    def test_no_runtime_route_unless_given(self):
        rules = _of_type(self._site(), "AWS::ElasticLoadBalancingV2::ListenerRule").values()
        assert not any(_paths(r["Properties"]) == ["/runtimes/*"] for r in rules)

    def test_a_long_assistant_turn_keeps_its_connection(self):
        """A stream can be quiet through a tool call; 60 s cut it off."""
        (lb,) = _of_type(self._site(), "AWS::ElasticLoadBalancingV2::LoadBalancer").values()
        attributes = {a["Key"]: a["Value"] for a in lb["Properties"]["LoadBalancerAttributes"]}
        assert attributes["idle_timeout.timeout_seconds"] == "900"

    @staticmethod
    def _gate_site() -> assertions.Template:
        app = App()
        stack = Stack(app, "UiGate", env=ENV)
        vpc = ec2.Vpc.from_vpc_attributes(
            stack,
            "Vpc",
            vpc_id="vpc-1",
            availability_zones=["us-east-1a", "us-east-1b"],
            private_subnet_ids=["subnet-1", "subnet-2"],
        )
        gate = lambda_.Function(
            stack,
            "Gate",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="x.handler",
            code=lambda_.Code.from_inline("def handler(e, c): pass"),
        )
        PrivateUiSite(
            stack,
            "Site",
            PrivateUiSiteProps(
                environment=NAME,
                resource_prefix=PREFIX,
                bucket=s3.Bucket(stack, "Bucket"),
                vpc=vpc,
                domain_name="medialake.corp.example.com",
                certificate_arn=CERT,
                allowed_cidrs=["10.20.0.0/16"],
                s3_endpoint_id="vpce-s3",
                s3_network_interface_ids=["eni-1", "eni-2"],
                media_gate=gate,
            ),
        )
        return assertions.Template.from_stack(stack)

    def test_media_goes_to_the_gate_before_the_file_rules(self):
        """``/media/thumb/x.jpg`` ends in a file extension; the gate must see it first."""
        template = self._gate_site()
        rules = [
            r["Properties"]
            for r in _of_type(template, "AWS::ElasticLoadBalancingV2::ListenerRule").values()
        ]
        (media,) = [r for r in rules if _paths(r) == ["/media/*"]]
        assert media["Priority"] < min(
            r["Priority"] for r in rules if r is not media and _paths(r) != ["/v1/*"]
        )
        assert _hosts(media) == ["medialake.corp.example.com"]
        # The gate takes the request as it came: no Host or URL rewrite.
        assert "Transforms" not in media
        (group,) = [
            g["Properties"]
            for g in _of_type(template, "AWS::ElasticLoadBalancingV2::TargetGroup").values()
            if g["Properties"].get("TargetType") == "lambda"
        ]
        attrs = {a["Key"]: a["Value"] for a in group.get("TargetGroupAttributes", [])}
        assert attrs["lambda.multi_value_headers.enabled"] == "true"
        perms = _of_type(template, "AWS::Lambda::Permission").values()
        assert any(
            p["Properties"]["Principal"] == "elasticloadbalancing.amazonaws.com" for p in perms
        )

    def test_the_web_acl_has_cloudfronts_rate_limits(self):
        """The ALB ACL carries the same per-IP limits as the CloudFront ACL, including
        the password-reset one: the reset routes are unauthenticated."""
        (acl,) = _of_type(self._site(), "AWS::WAFv2::WebACL").values()
        rules = {r["Name"]: r for r in acl["Properties"]["Rules"]}
        assert {"RateLimitRule", "PasswordResetRateLimit"} <= set(rules)
        reset = rules["PasswordResetRateLimit"]["Statement"]["RateBasedStatement"]
        assert reset["Limit"] == 20
        assert "/v1/password-reset/" in json.dumps(reset["ScopeDownStatement"])
        priorities = [r["Priority"] for r in acl["Properties"]["Rules"]]
        assert len(priorities) == len(set(priorities))

    def test_no_media_rule_without_a_gate(self):
        rules = _of_type(self._site(), "AWS::ElasticLoadBalancingV2::ListenerRule").values()
        assert not any(_paths(r["Properties"]) == ["/media/*"] for r in rules)

    def test_a_web_acl_guards_the_load_balancer(self):
        template = self._site()
        assert len(_of_type(template, "AWS::WAFv2::WebACL")) == 1
        assert len(_of_type(template, "AWS::WAFv2::WebACLAssociation")) == 1
        assert not _of_type(self._site(enable_waf=False), "AWS::WAFv2::WebACL")

    def test_the_address_lookup_returns_only_the_addresses(self):
        """Found on a deploy: the full answer made CloudFormation refuse the response.

        "Response object is too long": a custom resource may return 4 KB, and
        DescribeNetworkInterfaces returns several per interface.
        """
        (lookup,) = _of_type(self._site(), "Custom::AWS").values()
        create = str(lookup["Properties"]["Create"])
        assert '"outputPaths":["NetworkInterfaces.0.PrivateIpAddress"' in create
        assert "NetworkInterfaces.1.PrivateIpAddress" in create

    def test_targets_are_the_network_interface_addresses(self):
        # One address lookup per endpoint: S3 always, the API's only when routed.
        assert len(_of_type(self._site(), "Custom::AWS")) == 1
        route = PrivateApiRoute(network_interface_ids=["eni-a", "eni-b"], host="h.example")
        routed = self._site(api_route=route)
        assert len(_of_type(routed, "Custom::AWS")) == 2
        groups = _of_type(routed, "AWS::ElasticLoadBalancingV2::TargetGroup").values()
        assert len(groups) == 2
        assert all(g["Properties"]["TargetType"] == "ip" for g in groups)

    def test_no_rule_lets_the_world_in(self):
        """The listener default opens its port to 0.0.0.0/0; ``open=False`` must hold."""
        groups = _of_type(self._site(), "AWS::EC2::SecurityGroup").values()
        ingress = [i for g in groups for i in g["Properties"].get("SecurityGroupIngress", [])]
        assert ingress and all(i.get("CidrIp") != "0.0.0.0/0" for i in ingress)
        assert not _of_type(self._site(), "AWS::EC2::SecurityGroupIngress")
