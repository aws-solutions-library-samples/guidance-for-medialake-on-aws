"""CDK tests for CoreStack.

Tests that the Core stack correctly:
- Creates a VPC with three subnet tiers and VPC endpoints
- Creates Lambda and OpenSearch security groups
- Creates a KMS key with rotation and alias
- Publishes five SSM parameters for cross-stack references
- Works across all environments

"""

import json
from functools import lru_cache

import pytest
from aws_cdk import App, Environment, assertions
from aws_cdk.assertions import Match
from hypothesis import given, settings
from hypothesis import strategies as st

from constants import VpcEndpoints
from stacks.core_stack import CoreStack, CoreStackProps


@lru_cache(maxsize=8)
def _create_template(
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> assertions.Template:
    """Cached helper: synthesize CoreStack once per unique config."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = CoreStack(
        app,
        f"TestCore-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    return assertions.Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_template()


class TestVpc:
    """The Core stack SHALL create a VPC with three subnet tiers across 3 AZs and endpoints."""

    def test_vpc_has_three_subnet_tiers(self, template):
        """VPC has 9 subnets (public, private, model-isolated × 3 AZs)."""

        subnets = template.find_resources("AWS::EC2::Subnet")
        assert len(subnets) == 9, f"Expected 9 subnets (3 tiers × 3 AZs), got {len(subnets)}"

    def test_vpc_has_two_nat_gateways(self, template):
        """VPC has exactly two NAT gateways."""

        template.resource_count_is("AWS::EC2::NatGateway", 2)

    def test_vpc_has_s3_gateway_endpoint(self, template):
        """VPC has an S3 gateway endpoint."""

        endpoints = template.find_resources("AWS::EC2::VPCEndpoint")
        s3_gw = [
            e
            for e in endpoints.values()
            if e.get("Properties", {}).get("VpcEndpointType") == "Gateway"
            and "s3" in str(e.get("Properties", {}).get("ServiceName", "")).lower()
        ]
        assert len(s3_gw) >= 1, "Expected an S3 gateway endpoint"

    def test_vpc_has_dynamodb_gateway_endpoint(self, template):
        """VPC has a DynamoDB gateway endpoint."""

        endpoints = template.find_resources("AWS::EC2::VPCEndpoint")
        dynamo_gw = [
            e
            for e in endpoints.values()
            if e.get("Properties", {}).get("VpcEndpointType") == "Gateway"
            and "dynamodb" in str(e.get("Properties", {}).get("ServiceName", "")).lower()
        ]
        assert len(dynamo_gw) >= 1, "Expected a DynamoDB gateway endpoint"

    def test_vpc_has_secrets_manager_interface_endpoint(self, template):
        """VPC has a Secrets Manager interface endpoint with private DNS."""

        template.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {"ServiceName": Match.string_like_regexp("secretsmanager"), "PrivateDnsEnabled": True},
        )

    def test_vpc_has_eventbridge_interface_endpoint(self, template):
        """VPC has an EventBridge interface endpoint with private DNS."""

        template.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {"ServiceName": Match.string_like_regexp("events"), "PrivateDnsEnabled": True},
        )


def _extra_endpoints_template(region: str, *keys: str) -> tuple[assertions.Template, CoreStack]:
    stack = CoreStack(
        App(),
        "TestCoreExtraEndpoints",
        props=CoreStackProps(
            environment="dev",
            resource_prefix="mlake",
            extra_endpoints=list(keys),
        ),
        env=Environment(account="123456789012", region=region),
    )
    return assertions.Template.from_stack(stack), stack


class TestAdditionalEndpoints:
    """The additional interface endpoints (``network.endpoints``) are off by default."""

    def test_none_by_default(self, template):
        template.resource_count_is("Custom::MediaLakeEndpointSubnets", 0)
        template.resource_count_is("Custom::MediaLakeNetworkLookup", 0)
        services = [
            str(e["Properties"]["ServiceName"])
            for e in template.find_resources("AWS::EC2::VPCEndpoint").values()
        ]
        assert not [s for s in services if ".sqs" in s or ".kms" in s]

    def test_every_one_in_a_region_that_offers_them_all(self):
        template, stack = _extra_endpoints_template("us-east-1", *VpcEndpoints.EXTRA)
        assert stack.skipped_endpoints == []
        endpoints = template.find_resources(
            "AWS::EC2::VPCEndpoint", {"Properties": {"VpcEndpointType": "Interface"}}
        )
        names = {e["Properties"]["ServiceName"] for e in endpoints.values()}
        for key in VpcEndpoints.EXTRA:
            assert VpcEndpoints.service_name(key, "us-east-1") in names
        # Three lookups of at most 11 endpoints: a custom resource answer is at most 4 KB.
        lookups = template.find_resources("Custom::MediaLakeEndpointSubnets")
        assert len(lookups) == 3
        assert max(len(r["Properties"]["Services"]) for r in lookups.values()) <= 11

    def test_an_endpoint_is_placed_by_the_deploy_time_lookup(self):
        template, _ = _extra_endpoints_template("us-east-1", "sqs")
        template.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {
                "ServiceName": "com.amazonaws.us-east-1.sqs",
                "VpcEndpointType": "Interface",
                "PrivateDnsEnabled": True,
                "SubnetIds": {"Fn::Split": [",", {"Fn::GetAtt": ["EndpointSubnets0", "Sqs"]}]},
            },
        )
        template.has_resource_properties(
            "Custom::MediaLakeEndpointSubnets",
            {
                "Action": "endpoint-subnets",
                "Services": {"sqs": "com.amazonaws.us-east-1.sqs"},
            },
        )

    def test_the_endpoints_share_one_closed_security_group(self):
        template, _ = _extra_endpoints_template("us-east-1", "sqs", "kms")
        groups = template.find_resources(
            "AWS::EC2::SecurityGroup",
            {"Properties": {"GroupDescription": assertions.Match.string_like_regexp("interface")}},
        )
        assert len(groups) == 1
        props = next(iter(groups.values()))["Properties"]
        # HTTPS from the three private subnets only, and no way out.
        assert [(r["CidrIp"], r["FromPort"]) for r in props["SecurityGroupIngress"]] == [
            ("10.0.4.0/22", 443),
            ("10.0.8.0/22", 443),
            ("10.0.12.0/22", 443),
        ]
        assert props["SecurityGroupEgress"][0]["CidrIp"] == "255.255.255.255/32"
        template.has_resource_properties(
            "AWS::EC2::SecurityGroupIngress",
            {"Description": "Media Lake Lambdas", "FromPort": 443, "ToPort": 443},
        )

    def test_the_lookup_may_only_describe(self):
        template, _ = _extra_endpoints_template("us-east-1", "sqs")
        statements = [
            statement
            for name, policy in template.find_resources("AWS::IAM::Policy").items()
            if name.startswith("NetworkLookupFn")
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert len(statements) == 1
        assert statements[0]["Effect"] == "Allow"
        assert set(statements[0]["Action"]) == {
            "ec2:DescribeSubnets",
            "ec2:DescribeVpcEndpointServices",
        }

    def test_one_the_region_does_not_offer_is_left_out(self):
        template, stack = _extra_endpoints_template("eu-west-3", "sqs", "rekognition")
        assert stack.skipped_endpoints == ["rekognition"]
        names = [
            str(e["Properties"]["ServiceName"])
            for e in template.find_resources("AWS::EC2::VPCEndpoint").values()
        ]
        assert "com.amazonaws.eu-west-3.sqs" in names
        assert not [n for n in names if "rekognition" in n]

    def test_nothing_is_created_when_the_region_offers_none_of_them(self):
        template, stack = _extra_endpoints_template("eu-west-1", "cost_explorer")
        assert stack.skipped_endpoints == ["cost_explorer"]
        template.resource_count_is("Custom::MediaLakeEndpointSubnets", 0)


class TestSecurityGroups:
    """The Core stack SHALL create Lambda and OpenSearch security groups."""

    def test_lambda_sg_has_no_inbound_rules(self, template):
        """Lambda SG has no inbound rules."""

        sgs = template.find_resources("AWS::EC2::SecurityGroup")
        lambda_sgs = [
            sg
            for sg in sgs.values()
            if "Media Lake Lambdas" in sg.get("Properties", {}).get("GroupDescription", "")
        ]
        assert len(lambda_sgs) == 1, "Expected exactly one Lambda SG"
        ingress = lambda_sgs[0].get("Properties", {}).get("SecurityGroupIngress", [])
        assert ingress == [] or ingress is None, f"Expected no inbound rules, got {ingress}"

    def test_opensearch_sg_has_one_inbound_rule(self, template):
        """OpenSearch SG allows exactly one ingress: HTTPS (443) from Lambda SG."""

        # Find the logical IDs of both security groups
        all_sgs = template.find_resources("AWS::EC2::SecurityGroup")
        lambda_sg_id = next(
            lid
            for lid, sg in all_sgs.items()
            if "Media Lake Lambdas" in sg.get("Properties", {}).get("GroupDescription", "")
        )
        opensearch_sg_id = next(
            lid
            for lid, sg in all_sgs.items()
            if "OpenSearch" in sg.get("Properties", {}).get("GroupDescription", "")
        )

        # Find all SecurityGroupIngress resources targeting the OpenSearch SG
        ingress_resources = template.find_resources(
            "AWS::EC2::SecurityGroupIngress",
            {
                "Properties": {
                    "GroupId": {"Fn::GetAtt": [opensearch_sg_id, "GroupId"]},
                    "SourceSecurityGroupId": {"Fn::GetAtt": [lambda_sg_id, "GroupId"]},
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                },
            },
        )
        assert len(ingress_resources) == 1, (
            f"Expected exactly 1 ingress rule from Lambda SG to OpenSearch SG on 443, "
            f"got {len(ingress_resources)}"
        )

        # Also verify no other ingress rules exist for the OpenSearch SG
        all_ingress = template.find_resources("AWS::EC2::SecurityGroupIngress")
        os_ingress = [
            r
            for r in all_ingress.values()
            if r.get("Properties", {}).get("GroupId")
            == {"Fn::GetAtt": [opensearch_sg_id, "GroupId"]}
        ]
        assert len(os_ingress) == 1, (
            f"Expected exactly 1 total ingress rule on OpenSearch SG, got {len(os_ingress)}"
        )

    def test_opensearch_sg_has_no_outbound(self, template):
        """OpenSearch SG has no outbound rules (allow_all_outbound=False)."""

        sgs = template.find_resources("AWS::EC2::SecurityGroup")
        os_sgs = [
            sg
            for sg in sgs.values()
            if "OpenSearch" in sg.get("Properties", {}).get("GroupDescription", "")
        ]
        assert len(os_sgs) == 1, "Expected exactly one OpenSearch SG"
        egress = os_sgs[0].get("Properties", {}).get("SecurityGroupEgress", [])
        # CDK adds a deny-all egress rule when allow_all_outbound=False
        for rule in egress:
            cidr = rule.get("CidrIp", "")
            assert cidr == "255.255.255.255/32", f"Expected only deny-all egress, got {rule}"


class TestKmsKey:
    """The Core stack SHALL create a KMS key with rotation."""

    def test_kms_key_rotation_enabled(self, template):
        """KMS key has automatic rotation enabled."""

        template.has_resource_properties(
            "AWS::KMS::Key",
            {"EnableKeyRotation": True},
        )

    def test_kms_key_alias_created(self, template):
        """KMS key alias follows the {prefix}-{environment} naming convention.

        The environment segment keeps two environments sharing an account from
        colliding on the alias name.
        """

        template.has_resource_properties(
            "AWS::KMS::Alias",
            {"AliasName": "alias/mlake-dev-key"},
        )

    def test_cloudwatch_alarms_may_use_the_key_from_this_account(self, template):
        """CloudWatch cannot publish to a topic encrypted with this key unless the
        key policy lets it; without this every alarm action on it fails."""
        (key,) = template.find_resources("AWS::KMS::Key").values()
        statements = key["Properties"]["KeyPolicy"]["Statement"]
        (statement,) = [
            s
            for s in statements
            if s.get("Sid") == "AllowCloudWatchAlarmsToPublishToEncryptedTopics"
        ]
        assert statement["Principal"] == {"Service": "cloudwatch.amazonaws.com"}
        assert sorted(statement["Action"]) == ["kms:Decrypt", "kms:GenerateDataKey*"]
        assert statement["Condition"] == {"StringEquals": {"aws:SourceAccount": "123456789012"}}


class TestSsmParameters:
    """The Core stack SHALL publish five SSM parameters."""

    def test_vpc_id_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/core/vpc-id"},
        )

    def test_private_subnet_ids_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/core/private-subnet-ids"},
        )

    def test_lambda_sg_id_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/core/lambda-sg-id"},
        )

    def test_opensearch_sg_id_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/core/opensearch-sg-id"},
        )

    def test_kms_key_arn_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/core/kms-key-arn"},
        )

    def test_five_core_ssm_parameters_total(self, template):
        """At least 5 SSM parameters with /core/ in the name."""

        params = template.find_resources("AWS::SSM::Parameter")
        core_params = [
            p for p in params.values() if "/core/" in p.get("Properties", {}).get("Name", "")
        ]
        assert len(core_params) >= 5, (
            f"Expected at least 5 /core/ SSM params, got {len(core_params)}"
        )


class TestPlatformAlarmTopic:
    """The Core stack SHALL own the one topic every platform alarm publishes to.

    Before it existed, the only SNS topic anywhere in the platform was the connector
    health topic — which is a large part of why 22 dead-letter queues had no alarm.
    There was nowhere for one to go. Service stacks import the ARN from SSM rather
    than taking a construct reference, so this parameter is the whole contract.

    """

    def test_the_topic_exists_with_a_deterministic_name(self, template):
        template.has_resource_properties(
            "AWS::SNS::Topic",
            {"TopicName": "mlake-dev-platform-alarms"},
        )

    def test_the_topic_is_encrypted_with_the_core_key(self, template):
        """An alarm body names the queue and the service, so it is not nothing."""
        topics = template.find_resources(
            "AWS::SNS::Topic", {"Properties": {"TopicName": "mlake-dev-platform-alarms"}}
        )
        assert len(topics) == 1
        assert "KmsMasterKeyId" in next(iter(topics.values()))["Properties"]

    def test_the_topic_is_tls_only_and_cloudwatch_may_publish(self, template):
        (policy,) = template.find_resources("AWS::SNS::TopicPolicy").values()
        statements = policy["Properties"]["PolicyDocument"]["Statement"]
        assert any(
            s["Effect"] == "Deny"
            and s.get("Condition") == {"Bool": {"aws:SecureTransport": "false"}}
            for s in statements
        )
        (publish,) = [
            s for s in statements if s.get("Principal") == {"Service": "cloudwatch.amazonaws.com"}
        ]
        assert publish["Action"] == "sns:Publish"
        assert publish["Condition"] == {"StringEquals": {"aws:SourceAccount": "123456789012"}}

    def test_the_arn_is_published_to_ssm(self, template):
        """The only way ~20 service stacks reach the topic without making CoreStack a
        build-time dependency of all of them."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/observability/alarm-topic-arn"},
        )

    def test_the_stack_exposes_the_topic_for_same_tier_stacks(self):
        """DataPlaneStack takes a direct reference (it already depends on CoreStack for
        the VPC and KMS key), so the attribute has to exist."""
        app = App()
        stack = CoreStack(
            app,
            "TestCoreAttr",
            props=CoreStackProps(environment="dev", resource_prefix="mlake"),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        assert stack.alarm_topic is not None
        assert stack.alarm_topic.topic_arn


class TestEnvironmentVariability:
    """The Core stack SHALL work across all environments."""

    @settings(max_examples=3, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_ssm_paths_vary_by_environment(self, environment: str):
        """SSM parameter names contain the environment string."""
        template = _create_template(environment=environment)

        params = template.find_resources("AWS::SSM::Parameter")
        core_params = [
            p for p in params.values() if "/core/" in p.get("Properties", {}).get("Name", "")
        ]
        for p in core_params:
            name = p["Properties"]["Name"]
            assert environment in name, f"Expected '{environment}' in SSM param name '{name}'"

    @settings(max_examples=3, deadline=None)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_kms_alias_uses_resource_prefix(self, environment: str):
        """KMS alias name contains the resource_prefix."""
        template = _create_template(environment=environment, resource_prefix="mlake")

        template.has_resource_properties(
            "AWS::KMS::Alias",
            {"AliasName": Match.string_like_regexp("mlake")},
        )


class TestLocationBasemap:
    """The Core stack SHALL provision an Amazon Location basemap for the map card."""

    def test_creates_a_location_map(self, template):
        template.resource_count_is("AWS::Location::Map", 1)

    def test_map_uses_a_vector_style(self, template):
        template.has_resource_properties(
            "AWS::Location::Map",
            {"Configuration": {"Style": "VectorEsriNavigation"}},
        )

    def test_does_not_create_an_api_key(self, template):
        """API keys are blocked by SCP — tiles are served via the entities API proxy."""
        template.resource_count_is("AWS::Location::APIKey", 0)

    def test_does_not_publish_the_map_name_to_ssm(self, template):
        """The name is a deterministic constant with no runtime reader.

        The entity service stack derives the same ``{prefix}-{env}-basemap``
        string directly for the API Lambda's environment, and the browser talks
        only to the fixed same-origin proxy — the SSM param this asserted into
        existence fed the retired ``maps`` block in aws-exports.json, so
        re-provisioning it would be re-growing a constant's fourth home.
        """
        params = template.find_resources(
            "AWS::SSM::Parameter",
            {"Properties": {"Name": "/mlake/dev/location/map-name"}},
        )
        assert params == {}, f"Expected no location SSM param, got {list(params)}"


class TestServiceLinkedRoles:
    """CoreStack must create the account's service-linked roles.

    Placement matters as much as presence: CoreStack is the root of the stack
    graph (``data_plane_stack.add_dependency(core_stack)``), so creating them
    here is what guarantees OpenSearch's role exists before DataPlaneStack tries
    to put a domain in the VPC. A fresh account without it rolls that stack back.
    """

    def test_service_linked_roles_are_created(self, template):
        resources = template.find_resources("Custom::AWS")
        creates = [
            json.loads(r["Properties"]["Create"])
            for r in resources.values()
            if "Create" in r["Properties"]
        ]
        slr_calls = [c for c in creates if c.get("action") == "createServiceLinkedRole"]
        assert slr_calls, "CoreStack creates no service-linked roles"
        principals = {c["parameters"]["AWSServiceName"] for c in slr_calls}
        assert "opensearchservice.amazonaws.com" in principals

    def test_existing_roles_do_not_fail_the_deploy(self, template):
        """The property that makes a redeploy into a used account safe."""
        resources = template.find_resources("Custom::AWS")
        for r in resources.values():
            create = json.loads(r["Properties"].get("Create", "{}"))
            if create.get("action") == "createServiceLinkedRole":
                assert create["ignoreErrorCodesMatching"] == "InvalidInput"
