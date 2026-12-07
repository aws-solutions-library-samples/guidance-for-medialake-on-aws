"""CoreStack network foundation for runtime models.

The model subnets are the enforcing control that keeps model containers off the
internet: no NAT or internet-gateway route, no general S3/DynamoDB gateway
endpoint (whose broad policy would reach any bucket), and a security group whose
only egress is HTTPS to the S3 managed prefix list. ModelRuntimeStack later
attaches a restricted S3 endpoint to the published route tables; CoreStack must
leave them empty.

"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment, Stack, assertions

from constants import VPC, SSMPaths
from constructs.core import core_model_subnet_attributes
from stacks.core_stack import CoreStack, CoreStackProps


@pytest.fixture(scope="module")
def template() -> dict:
    app = App()
    stack = CoreStack(
        app,
        "CoreModelNet-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack).to_json()


def _resources(template: dict, type_: str) -> dict[str, dict]:
    return {k: v for k, v in template["Resources"].items() if v["Type"] == type_}


def _tags(resource: dict) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in resource["Properties"].get("Tags", [])}


def _model_subnets(template: dict) -> dict[str, dict]:
    return {
        k: v
        for k, v in _resources(template, "AWS::EC2::Subnet").items()
        if _tags(v).get("aws-cdk:subnet-name") == VPC.MODEL_SUBNET_GROUP_NAME
    }


def _model_route_table_ids(template: dict) -> set[str]:
    subnet_ids = set(_model_subnets(template))
    return {
        a["Properties"]["RouteTableId"]["Ref"]
        for a in _resources(template, "AWS::EC2::SubnetRouteTableAssociation").values()
        if a["Properties"]["SubnetId"]["Ref"] in subnet_ids
    }


def _model_sg(template: dict) -> tuple[str, dict]:
    matches = [
        (k, v)
        for k, v in _resources(template, "AWS::EC2::SecurityGroup").items()
        if k.startswith("ModelSg")
    ]
    assert len(matches) == 1, f"expected exactly one ModelSg, got {[k for k, _ in matches]}"
    return matches[0]


class TestModelSubnets:
    def test_at_least_two_isolated_model_subnets(self, template):
        subnets = _model_subnets(template)
        assert len(subnets) >= 2
        assert len(subnets) == VPC.AZ_COUNT
        for subnet in subnets.values():
            assert _tags(subnet)["aws-cdk:subnet-type"] == "Isolated"
            assert subnet["Properties"]["MapPublicIpOnLaunch"] is False

    def test_model_subnets_are_in_distinct_azs(self, template):
        azs = [
            json.dumps(s["Properties"]["AvailabilityZone"])
            for s in _model_subnets(template).values()
        ]
        assert len(set(azs)) == len(azs)

    def test_cidr_plan_fits_the_vpc_without_overlap(self, template):
        import ipaddress

        vpc_net = ipaddress.ip_network(VPC.CIDR_BLOCK)
        nets = [
            ipaddress.ip_network(s["Properties"]["CidrBlock"])
            for s in _resources(template, "AWS::EC2::Subnet").values()
        ]
        assert len(nets) == 3 * VPC.AZ_COUNT
        assert all(n.subnet_of(vpc_net) for n in nets)
        for i, a in enumerate(nets):
            for b in nets[i + 1 :]:
                assert not a.overlaps(b), f"{a} overlaps {b}"
        model = [
            ipaddress.ip_network(s["Properties"]["CidrBlock"])
            for s in _model_subnets(template).values()
        ]
        assert all(n.prefixlen == VPC.MODEL_SUBNET_MASK for n in model)

    def test_model_route_tables_have_no_routes(self, template):
        """No NAT, no IGW, and nothing else: CoreStack adds no route at all."""
        model_rts = _model_route_table_ids(template)
        assert len(model_rts) == len(_model_subnets(template))
        offending = [
            (k, r["Properties"])
            for k, r in _resources(template, "AWS::EC2::Route").items()
            if r["Properties"]["RouteTableId"]["Ref"] in model_rts
        ]
        assert offending == []

    def test_no_route_anywhere_targets_a_model_table_via_nat_or_igw(self, template):
        """Belt and braces over the above: every NAT/IGW route is on a non-model table."""
        model_rts = _model_route_table_ids(template)
        for route in _resources(template, "AWS::EC2::Route").values():
            props = route["Properties"]
            if "NatGatewayId" in props or "GatewayId" in props:
                assert props["RouteTableId"]["Ref"] not in model_rts


class TestGeneralGatewayEndpoints:
    @pytest.mark.parametrize("service", ["s3", "dynamodb"])
    def test_endpoint_excludes_every_model_route_table(self, template, service):
        model_rts = _model_route_table_ids(template)
        endpoints = [
            e
            for e in _resources(template, "AWS::EC2::VPCEndpoint").values()
            if e["Properties"].get("VpcEndpointType") == "Gateway"
            and service in json.dumps(e["Properties"]["ServiceName"]).lower()
        ]
        assert len(endpoints) == 1
        attached = {rt["Ref"] for rt in endpoints[0]["Properties"]["RouteTableIds"]}
        assert attached, "the general endpoint must still serve the other tiers"
        assert attached.isdisjoint(model_rts)
        # Still on every public and private route table (3 + 3).
        assert len(attached) == 2 * VPC.AZ_COUNT

    def test_no_gateway_endpoint_in_core_touches_model_route_tables(self, template):
        model_rts = _model_route_table_ids(template)
        for e in _resources(template, "AWS::EC2::VPCEndpoint").values():
            for rt in e["Properties"].get("RouteTableIds", []):
                assert rt["Ref"] not in model_rts

    def test_interface_endpoints_are_not_in_model_subnets(self, template):
        model_subnets = set(_model_subnets(template))
        for e in _resources(template, "AWS::EC2::VPCEndpoint").values():
            for s in e["Properties"].get("SubnetIds", []):
                assert s["Ref"] not in model_subnets


class TestModelSecurityGroup:
    def test_no_ingress(self, template):
        sg_id, sg = _model_sg(template)
        assert not sg["Properties"].get("SecurityGroupIngress")
        standalone = [
            r
            for r in _resources(template, "AWS::EC2::SecurityGroupIngress").values()
            if r["Properties"]["GroupId"] == {"Fn::GetAtt": [sg_id, "GroupId"]}
        ]
        assert standalone == []

    def test_exactly_one_inline_egress_tcp_443_to_a_prefix_list(self, template):
        """Inline is load-bearing: with no inline egress, EC2 keeps its default
        allow-all egress rule even when a standalone egress resource exists."""
        sg_id, sg = _model_sg(template)
        egress = sg["Properties"].get("SecurityGroupEgress")
        assert isinstance(egress, list) and len(egress) == 1
        rule = egress[0]
        assert rule["IpProtocol"] == "tcp"
        assert rule["FromPort"] == 443
        assert rule["ToPort"] == 443
        assert "DestinationPrefixListId" in rule
        assert "CidrIp" not in rule and "CidrIpv6" not in rule
        assert "DestinationSecurityGroupId" not in rule
        standalone = [
            r
            for r in _resources(template, "AWS::EC2::SecurityGroupEgress").values()
            if r["Properties"]["GroupId"] == {"Fn::GetAtt": [sg_id, "GroupId"]}
        ]
        assert standalone == []

    def test_prefix_list_is_the_regional_s3_managed_list(self, template):
        _, sg = _model_sg(template)
        ref = sg["Properties"]["SecurityGroupEgress"][0]["DestinationPrefixListId"]
        lookup_id = ref["Fn::GetAtt"][0]
        lookup = template["Resources"][lookup_id]
        assert lookup["Type"] == "Custom::AWS"
        create = json.loads(lookup["Properties"]["Create"])
        assert create["service"] == "EC2"
        assert create["action"] == "describeManagedPrefixLists"
        assert create["parameters"]["Filters"] == [
            {"Name": "prefix-list-name", "Values": ["com.amazonaws.us-east-1.s3"]}
        ]


class TestModelSsmParameters:
    @pytest.mark.parametrize(
        "path_fn",
        [
            SSMPaths.core_model_subnet_ids,
            SSMPaths.core_model_subnet_azs,
            SSMPaths.core_model_route_table_ids,
            SSMPaths.core_model_sg_id,
        ],
    )
    def test_parameter_exists(self, template, path_fn):
        name = path_fn("mlake", "dev")
        assert name.startswith("/mlake/dev/core/model-")
        params = [
            p
            for p in _resources(template, "AWS::SSM::Parameter").values()
            if p["Properties"]["Name"] == name
        ]
        assert len(params) == 1, name

    def test_csv_lists_have_one_entry_per_model_subnet(self, template):
        def members(value) -> list:
            if isinstance(value, str):
                return value.split(",")
            return [m for m in value["Fn::Join"][1] if m != ","]

        by_name = {
            p["Properties"]["Name"]: p["Properties"]["Value"]
            for p in _resources(template, "AWS::SSM::Parameter").values()
        }
        n = len(_model_subnets(template))
        ids = members(by_name[SSMPaths.core_model_subnet_ids("mlake", "dev")])
        rts = members(by_name[SSMPaths.core_model_route_table_ids("mlake", "dev")])
        azs = members(by_name[SSMPaths.core_model_subnet_azs("mlake", "dev")])
        assert len(ids) == len(rts) == len(azs) == n
        # Same order: route table i belongs to subnet i.
        assoc = {
            a["Properties"]["SubnetId"]["Ref"]: a["Properties"]["RouteTableId"]["Ref"]
            for a in _resources(template, "AWS::EC2::SubnetRouteTableAssociation").values()
        }
        assert [assoc[s["Ref"]] for s in ids] == [r["Ref"] for r in rts]


class TestConsumerHelper:
    def test_helper_returns_index_aligned_lists_and_sg(self):
        stack = Stack(
            App(), "Consumer", env=Environment(account="123456789012", region="us-east-1")
        )
        attrs = core_model_subnet_attributes(stack, resource_prefix="mlake", environment="dev")
        assert set(attrs) == {
            "subnet_ids",
            "availability_zones",
            "route_table_ids",
            "security_group_id",
        }
        for key in ("subnet_ids", "availability_zones", "route_table_ids"):
            assert len(attrs[key]) == VPC.AZ_COUNT
        assert attrs["security_group_id"]

    def test_helper_reads_the_published_paths(self):
        stack = Stack(
            App(), "Consumer", env=Environment(account="123456789012", region="us-east-1")
        )
        core_model_subnet_attributes(stack, resource_prefix="mlake", environment="dev")
        rendered = json.dumps(assertions.Template.from_stack(stack).to_json())
        for path_fn in (
            SSMPaths.core_model_subnet_ids,
            SSMPaths.core_model_subnet_azs,
            SSMPaths.core_model_route_table_ids,
            SSMPaths.core_model_sg_id,
        ):
            assert path_fn("mlake", "dev") in rendered
