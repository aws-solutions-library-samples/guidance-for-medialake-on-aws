"""CoreStack in existing-VPC mode (existing-VPC design).

The default (Media Lake-created VPC) template is pinned separately: it must not change
when no ``existing_network`` is given.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.core_stack import CoreStack, CoreStackProps, ExistingNetworkProps

VPC_ID = "vpc-0123456789abcdef0"
P = ["subnet-0aaaaaaaaaaaaaaa1", "subnet-0aaaaaaaaaaaaaaa2", "subnet-0aaaaaaaaaaaaaaa3"]
M = ["subnet-0bbbbbbbbbbbbbbb1", "subnet-0bbbbbbbbbbbbbbb2", "subnet-0bbbbbbbbbbbbbbb3"]
ALL_ENDPOINTS = ["s3", "dynamodb", "secrets_manager", "eventbridge", "eventbridge_v2"]


def _template(
    region: str = "us-east-1", extra_endpoints: tuple[str, ...] = (), **existing
) -> Template:
    kwargs = {"vpc_id": VPC_ID, "private_subnet_ids": P, "endpoints": ALL_ENDPOINTS}
    kwargs.update(existing)
    stack = CoreStack(
        App(),
        "m2v-dev-CoreStack",
        props=CoreStackProps(
            environment="dev",
            resource_prefix="m2v",
            existing_network=ExistingNetworkProps(**kwargs),
            extra_endpoints=list(extra_endpoints),
        ),
        env=Environment(account="123456789012", region=region),
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def created_model() -> Template:
    return _template()


@pytest.fixture(scope="module")
def supplied_model() -> Template:
    return _template(model_subnet_ids=M, endpoints=["dynamodb"], flow_logs=True)


def _ssm(template: Template, suffix: str):
    for res in template.find_resources("AWS::SSM::Parameter").values():
        if str(res["Properties"]["Name"]).endswith(suffix):
            return res["Properties"]["Value"]
    raise AssertionError(suffix)


class TestNothingOfTheCustomersIsCreated:
    @pytest.mark.parametrize(
        "resource_type",
        [
            "AWS::EC2::VPC",
            "AWS::EC2::NatGateway",
            "AWS::EC2::InternetGateway",
            "AWS::EC2::EIP",
            "AWS::EC2::Route",
        ],
    )
    def test_no_vpc_level_resources(self, created_model, resource_type):
        created_model.resource_count_is(resource_type, 0)

    def test_no_flow_log_by_default(self, created_model):
        created_model.resource_count_is("AWS::EC2::FlowLog", 0)

    def test_flow_log_when_asked(self, supplied_model):
        supplied_model.has_resource_properties(
            "AWS::EC2::FlowLog", {"ResourceId": VPC_ID, "ResourceType": "VPC"}
        )


class TestLookup:
    def test_lookup_gets_the_config(self, created_model):
        created_model.has_resource_properties(
            "Custom::MediaLakeNetworkLookup",
            {
                "Action": "lookup",
                "VpcId": VPC_ID,
                "PrivateSubnetIds": P,
                "ModelSubnetIds": [],
                "Endpoints": ALL_ENDPOINTS,
                "ResourcePrefix": "m2v",
                "Environment": "dev",
            },
        )

    def test_security_groups_wait_for_the_lookup(self, created_model):
        groups = created_model.find_resources("AWS::EC2::SecurityGroup")
        assert groups
        for logical_id, res in groups.items():
            assert "NetworkLookup" in res.get("DependsOn", []), logical_id

    def test_retained_resources_wait_for_the_lookup(self, created_model):
        """A failed lookup or egress probe rolls the stack back; a Retain resource
        created beside it would survive and block the next deploy with "already
        exists"."""
        resources = created_model.to_json()["Resources"]
        retained = {
            k: r
            for k, r in resources.items()
            if r.get("DeletionPolicy") in ("Retain", "RetainExceptOnCreate")
        }
        assert retained
        for logical_id, res in retained.items():
            assert "NetworkLookup" in res.get("DependsOn", []), logical_id
            assert "EgressProbe" in res.get("DependsOn", []), logical_id

    def test_eventsv2_endpoint_dropped_where_the_region_lacks_it(self):
        template = _template(region="sa-east-1")
        props = next(iter(template.find_resources("Custom::MediaLakeNetworkLookup").values()))
        assert "eventbridge_v2" not in props["Properties"]["Endpoints"]


class TestModelSubnets:
    def test_created_one_per_private_az_with_a_local_only_route_table(self, created_model):
        created_model.resource_count_is("AWS::EC2::Subnet", 3)
        created_model.resource_count_is("AWS::EC2::RouteTable", 3)
        created_model.resource_count_is("AWS::EC2::SubnetRouteTableAssociation", 3)
        created_model.has_resource_properties(
            "AWS::EC2::Subnet",
            {
                "VpcId": VPC_ID,
                "MapPublicIpOnLaunch": False,
                "CidrBlock": {"Fn::GetAtt": ["NetworkLookup", "ModelCidr0"]},
                "AvailabilityZone": {"Fn::GetAtt": ["NetworkLookup", "PrivateAz0"]},
                "Tags": Match.array_with([{"Key": "medialake:model-subnet", "Value": "true"}]),
            },
        )
        assert _ssm(created_model, "/core/network/model-subnets") == "created"

    def test_supplied_ones_are_used_as_they_are(self, supplied_model):
        supplied_model.resource_count_is("AWS::EC2::Subnet", 0)
        supplied_model.resource_count_is("AWS::EC2::RouteTable", 0)
        assert _ssm(supplied_model, "/core/model-subnet-ids") == ",".join(M)
        assert _ssm(supplied_model, "/core/network/model-subnets") == "existing"

    def test_shared_private_subnets_create_nothing_and_name_the_private_ones(self):
        shared = _template(models_use_private_subnets=True)
        shared.resource_count_is("AWS::EC2::Subnet", 0)
        shared.resource_count_is("AWS::EC2::RouteTable", 0)
        assert _ssm(shared, "/core/model-subnet-ids") == ",".join(P)
        assert _ssm(shared, "/core/network/model-subnets") == "shared"
        routes = _ssm(shared, "/core/model-route-table-ids")
        assert {"Fn::GetAtt": ["NetworkLookup", "PrivateRouteTable2"]} in routes["Fn::Join"][1]
        shared.has_resource_properties(
            "Custom::MediaLakeNetworkLookup", {"ModelsUsePrivateSubnets": "true"}
        )

    def test_flag_is_off_in_the_lookup_by_default(self, created_model):
        created_model.has_resource_properties(
            "Custom::MediaLakeNetworkLookup", {"ModelsUsePrivateSubnets": "false"}
        )

    def test_model_route_tables_come_from_the_lookup(self, supplied_model):
        value = _ssm(supplied_model, "/core/model-route-table-ids")
        assert {"Fn::GetAtt": ["NetworkLookup", "ModelRouteTable2"]} in value["Fn::Join"][1]


class TestEndpoints:
    def test_every_endpoint_when_all_are_on(self, created_model):
        created_model.resource_count_is("AWS::EC2::VPCEndpoint", 5)

    def test_gateway_endpoints_on_private_route_tables_only(self, created_model):
        created_model.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {
                "VpcEndpointType": "Gateway",
                "RouteTableIds": [
                    {"Fn::GetAtt": ["NetworkLookup", f"PrivateRouteTable{i}"]} for i in range(3)
                ],
            },
        )

    def test_interface_endpoints_in_private_subnets_with_their_own_group(self, created_model):
        created_model.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {"VpcEndpointType": "Interface", "SubnetIds": P, "PrivateDnsEnabled": True},
        )
        created_model.has_resource_properties(
            "AWS::EC2::SecurityGroup",
            {
                "GroupDescription": Match.string_like_regexp("interface endpoints"),
                "SecurityGroupIngress": Match.array_with(
                    [
                        Match.object_like(
                            {"CidrIp": {"Fn::GetAtt": ["NetworkLookup", "PrivateCidr0"]}}
                        )
                    ]
                ),
            },
        )

    def test_only_the_chosen_endpoints(self, supplied_model):
        supplied_model.resource_count_is("AWS::EC2::VPCEndpoint", 1)
        supplied_model.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {
                "ServiceName": {
                    "Fn::Join": ["", ["com.amazonaws.", {"Ref": "AWS::Region"}, ".dynamodb"]]
                }
            },
        )

    def test_none(self):
        template = _template(endpoints=[])
        template.resource_count_is("AWS::EC2::VPCEndpoint", 0)


class TestAdditionalEndpoints:
    """``network.endpoints`` additional endpoints in a customer VPC."""

    @pytest.fixture(scope="class")
    def with_extras(self) -> Template:
        return _template(extra_endpoints=("sqs", "kms"))

    def test_none_by_default(self, created_model):
        created_model.resource_count_is("Custom::MediaLakeEndpointSubnets", 0)
        created_model.resource_count_is("AWS::EC2::VPCEndpoint", 5)

    def test_created_beside_the_standard_ones_in_the_same_group(self, with_extras):
        with_extras.resource_count_is("AWS::EC2::VPCEndpoint", 7)
        groups = with_extras.find_resources(
            "AWS::EC2::SecurityGroup",
            {"Properties": {"GroupDescription": Match.string_like_regexp("interface endpoints")}},
        )
        assert len(groups) == 1
        with_extras.has_resource_properties(
            "AWS::EC2::VPCEndpoint",
            {
                "ServiceName": "com.amazonaws.us-east-1.kms",
                "VpcId": VPC_ID,
                "SubnetIds": {"Fn::Split": [",", {"Fn::GetAtt": ["EndpointSubnets0", "Kms"]}]},
            },
        )

    def test_the_vpc_lookup_checks_them_too(self, with_extras):
        with_extras.has_resource_properties(
            "Custom::MediaLakeNetworkLookup",
            {"Endpoints": [*ALL_ENDPOINTS, "sqs", "kms"]},
        )

    def test_placed_only_after_the_vpc_lookup_has_passed(self, with_extras):
        placement = with_extras.find_resources("Custom::MediaLakeEndpointSubnets")
        assert len(placement) == 1
        assert "NetworkLookup" in next(iter(placement.values()))["DependsOn"]
        with_extras.has_resource_properties("Custom::MediaLakeEndpointSubnets", {"SubnetIds": P})

    def test_without_standard_interface_endpoints_the_group_still_exists(self):
        template = _template(endpoints=["s3"], extra_endpoints=("sqs",))
        template.resource_count_is("AWS::EC2::VPCEndpoint", 2)
        template.has_resource_properties(
            "AWS::EC2::SecurityGroup",
            {"GroupDescription": Match.string_like_regexp("interface endpoints")},
        )


class TestEgressProbe:
    def test_one_probe_per_private_subnet(self, created_model):
        functions = created_model.find_resources(
            "AWS::Lambda::Function", {"Properties": {"Handler": "probe.handler"}}
        )
        assert len(functions) == 3
        subnets = sorted(f["Properties"]["VpcConfig"]["SubnetIds"][0] for f in functions.values())
        assert subnets == sorted(P)

    def test_probe_resource_names_the_functions_and_hosts(self, created_model):
        resource = next(iter(created_model.find_resources("Custom::MediaLakeEgressProbe").values()))
        props = resource["Properties"]
        assert props["Action"] == "probe"
        assert props["Hosts"] == ["sts.us-east-1.amazonaws.com", "checkip.amazonaws.com"]
        # Refs, so the probe runs only after its functions exist.
        assert [list(f) for f in props["ProbeFunctions"]] == [["Ref"]] * 3
        names = sorted(
            f["Properties"]["FunctionName"]
            for f in created_model.find_resources(
                "AWS::Lambda::Function", {"Properties": {"Handler": "probe.handler"}}
            ).values()
        )
        assert names == [f"m2v-dev-egress-probe-{i}" for i in (1, 2, 3)]

    def test_two_subnets_two_probes(self):
        template = _template(private_subnet_ids=P[:2])
        functions = template.find_resources(
            "AWS::Lambda::Function", {"Properties": {"Handler": "probe.handler"}}
        )
        assert len(functions) == 2
        template.resource_count_is("AWS::EC2::Subnet", 2)


class TestSsmContract:
    def test_private_subnets_and_azs_index_aligned(self, created_model):
        assert _ssm(created_model, "/core/private-subnet-ids") == ",".join(P)
        azs = _ssm(created_model, "/core/private-subnet-azs")["Fn::Join"][1]
        assert [a for a in azs if a != ","] == [
            {"Fn::GetAtt": ["NetworkLookup", f"PrivateAz{i}"]} for i in range(3)
        ]

    def test_network_mode_recorded(self, created_model):
        assert _ssm(created_model, "/core/network/mode") == "existing"
        assert _ssm(created_model, "/core/vpc-id") == VPC_ID


class TestDefaultVpcIsUnchanged:
    def test_no_lookup_and_no_mode_parameters(self):
        stack = CoreStack(
            App(),
            "m2-dev-CoreStack",
            props=CoreStackProps(environment="dev", resource_prefix="m2"),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        template = Template.from_stack(stack)
        template.resource_count_is("AWS::EC2::VPC", 1)
        template.resource_count_is("AWS::EC2::FlowLog", 1)
        template.resource_count_is("Custom::MediaLakeNetworkLookup", 0)
        names = [
            r["Properties"]["Name"] for r in template.find_resources("AWS::SSM::Parameter").values()
        ]
        assert not [n for n in names if "/core/network/" in str(n)]
