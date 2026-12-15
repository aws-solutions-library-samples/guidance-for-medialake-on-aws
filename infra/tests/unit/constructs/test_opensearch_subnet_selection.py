"""OpenSearchPlatform places an N-zone domain in exactly N subnets, one per AZ.

OpenSearch rejects a VPC domain whose subnet count differs from its zone count
("You must specify exactly two subnets because you've set zone count to two"),
so a VPC with three private subnets cannot host a two-zone domain unless the
construct picks two of them.
"""

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_kms as kms
from aws_cdk.assertions import Template

from constructs.data.search_platform import OpenSearchPlatform, OpenSearchPlatformProps

ENV = Environment(account="123456789012", region="us-east-1")
AZS = ["us-east-1a", "us-east-1b", "us-east-1c"]


def _build(
    vpc_factory,
    *,
    az_count: int,
    data_nodes: int,
    master_nodes: int = 0,
) -> Template:
    stack = Stack(App(), "TestStack", env=ENV)
    vpc = vpc_factory(stack)
    props = OpenSearchPlatformProps(
        vpc=vpc,
        opensearch_sg=ec2.SecurityGroup(stack, "OsSg", vpc=vpc),
        lambda_sg=ec2.SecurityGroup(stack, "LambdaSg", vpc=vpc),
        kms_key=kms.Key(stack, "Key"),
        environment="dev",
        resource_prefix="ml2",
        data_node_count=data_nodes,
        master_node_count=master_nodes,
        master_node_type="m6g.large.search" if master_nodes else None,
        availability_zone_count=az_count,
        removal_policy=RemovalPolicy.DESTROY,
    )
    OpenSearchPlatform(stack, "SP", props=props)
    return Template.from_stack(stack)


def _created_vpc(stack: Stack) -> ec2.IVpc:
    # What a standard install gets: max_azs=3, so three private subnets.
    return ec2.Vpc(stack, "Vpc", max_azs=3)


def _existing_vpc(subnet_count: int):
    def factory(stack: Stack) -> ec2.IVpc:
        return ec2.Vpc.from_vpc_attributes(
            stack,
            "Vpc",
            vpc_id="vpc-0123456789abcdef0",
            availability_zones=AZS[:subnet_count],
            private_subnet_ids=[f"subnet-0000000000000000{i}" for i in range(subnet_count)],
        )

    return factory


def _domain_vpc_options(template: Template) -> dict:
    domains = template.find_resources("AWS::OpenSearchService::Domain")
    assert len(domains) == 1
    return next(iter(domains.values()))["Properties"]["VPCOptions"]


def _subnet_azs(template: Template, subnet_ids: list) -> list[str]:
    """AZ of each created subnet the domain references (Ref -> logical id)."""
    subnets = template.find_resources("AWS::EC2::Subnet")
    return [subnets[s["Ref"]]["Properties"]["AvailabilityZone"] for s in subnet_ids]


@pytest.mark.parametrize(
    ("az_count", "data_nodes"),
    [(1, 1), (2, 2), (3, 3)],
    ids=["small", "medium", "large"],
)
def test_created_vpc_domain_gets_exactly_az_count_subnets_in_distinct_azs(az_count, data_nodes):
    template = _build(_created_vpc, az_count=az_count, data_nodes=data_nodes)

    subnet_ids = _domain_vpc_options(template)["SubnetIds"]
    assert len(subnet_ids) == az_count
    # The VPC itself still has three private subnets.
    assert len(template.find_resources("AWS::EC2::Subnet")) == 6
    azs = _subnet_azs(template, subnet_ids)
    assert len(set(azs)) == az_count


@pytest.mark.parametrize("subnet_count", [2, 3], ids=["two-subnets", "three-subnets"])
def test_existing_vpc_medium_gets_exactly_two_subnets(subnet_count):
    template = _build(_existing_vpc(subnet_count), az_count=2, data_nodes=2)

    subnet_ids = _domain_vpc_options(template)["SubnetIds"]
    assert subnet_ids == [f"subnet-0000000000000000{i}" for i in range(2)]


def test_existing_vpc_large_uses_all_three_subnets():
    template = _build(_existing_vpc(3), az_count=3, data_nodes=3)

    assert len(_domain_vpc_options(template)["SubnetIds"]) == 3


def test_zone_awareness_and_node_config_are_unchanged_for_medium():
    template = _build(_created_vpc, az_count=2, data_nodes=2, master_nodes=3)

    template.has_resource_properties(
        "AWS::OpenSearchService::Domain",
        {
            "ClusterConfig": {
                "ZoneAwarenessEnabled": True,
                "ZoneAwarenessConfig": {"AvailabilityZoneCount": 2},
                "InstanceCount": 2,
                "DedicatedMasterEnabled": True,
                "DedicatedMasterCount": 3,
            }
        },
    )


def test_single_az_has_no_zone_awareness():
    template = _build(_created_vpc, az_count=1, data_nodes=1)

    cluster = next(iter(template.find_resources("AWS::OpenSearchService::Domain").values()))[
        "Properties"
    ]["ClusterConfig"]
    assert "ZoneAwarenessConfig" not in cluster


def test_fewer_distinct_azs_than_zones_fails_instead_of_reducing_zone_count():
    with pytest.raises(ValueError, match="2 distinct Availability Zones"):
        _build(_existing_vpc(1), az_count=2, data_nodes=2)
