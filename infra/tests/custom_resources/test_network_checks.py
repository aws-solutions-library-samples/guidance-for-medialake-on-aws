"""Network checks shared by the deploy-time lookup and ``make validate-config``.

Existing-VPC design. Each test builds a
small VPC as EC2 describe-call shapes, so the same fixtures exercise exactly what
boto3 and the AWS CLI return.
"""

from __future__ import annotations

import json

import pytest

from config.models.network_models import ENDPOINT_SERVICES
from constants import VpcEndpoints
from custom_resources.network_lookup import checks
from custom_resources.network_lookup.checks import (
    FAIL,
    PASS,
    WARN,
    NetworkFacts,
    NetworkInputs,
    collect,
    evaluate,
    free_blocks,
)

REGION = "us-east-1"
VPC_ID = "vpc-0123456789abcdef0"
AZS = ["use1-az1", "use1-az2", "use1-az4"]
AZ_NAMES = ["us-east-1a", "us-east-1b", "us-east-1c"]
PRIVATE = ["subnet-0aaaaaaaaaaaaaaa1", "subnet-0aaaaaaaaaaaaaaa2", "subnet-0aaaaaaaaaaaaaaa3"]
MODEL = ["subnet-0bbbbbbbbbbbbbbb1", "subnet-0bbbbbbbbbbbbbbb2", "subnet-0bbbbbbbbbbbbbbb3"]
PUBLIC = "subnet-0ccccccccccccccc1"
NAT = "nat-0123456789abcdef0"
IGW = "igw-0123456789abcdef0"
OWN_TAGS = {"media_lake_resource_prefix": "m2v", "media_lake_env": "dev"}
OWN_MODEL_TAGS = {**OWN_TAGS, "medialake:model-subnet": "true"}


class Vpc:
    """Builds ``NetworkFacts`` for a customer-style VPC: 10.60.0.0/16, one public subnet
    with a NAT gateway, three private subnets routed to it, optional isolated subnets."""

    def __init__(self, cidr: str = "10.60.0.0/16") -> None:
        self.facts = NetworkFacts(
            vpc={
                "VpcId": VPC_ID,
                "CidrBlock": cidr,
                "CidrBlockAssociationSet": [
                    {"CidrBlock": cidr, "CidrBlockState": {"State": "associated"}}
                ],
                "DhcpOptionsId": "dopt-1",
            },
        )
        self.facts.network_acls = [
            {
                "NetworkAclId": "acl-default",
                "IsDefault": True,
                "Associations": [],
                "Entries": [
                    {
                        "RuleNumber": 100,
                        "Egress": True,
                        "Protocol": "-1",
                        "RuleAction": "allow",
                        "CidrBlock": "0.0.0.0/0",
                    },
                    {
                        "RuleNumber": 100,
                        "Egress": False,
                        "Protocol": "-1",
                        "RuleAction": "allow",
                        "CidrBlock": "0.0.0.0/0",
                    },
                ],
            }
        ]
        self.route_table("rtb-main", routes=[], main=True)
        self.subnet(PUBLIC, AZ_NAMES[0], "10.60.0.0/24")
        self.route_table(
            "rtb-public", [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": IGW}], [PUBLIC]
        )
        self.facts.nat_gateways = [
            {
                "NatGatewayId": NAT,
                "State": "available",
                "SubnetId": PUBLIC,
                "ConnectivityType": "public",
            }
        ]
        for i, subnet_id in enumerate(PRIVATE):
            self.subnet(subnet_id, AZ_NAMES[i], f"10.60.{10 + i}.0/24")
            self.route_table(
                f"rtb-private-{i}",
                [{"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": NAT}],
                [subnet_id],
            )

    def subnet(
        self, subnet_id: str, az: str, cidr: str, tags: dict[str, str] | None = None
    ) -> None:
        self.facts.subnets.append(
            {
                "SubnetId": subnet_id,
                "AvailabilityZone": az,
                "CidrBlock": cidr,
                "VpcId": VPC_ID,
                "Tags": [{"Key": k, "Value": v} for k, v in (tags or {}).items()],
            }
        )

    def route_table(
        self, rt_id: str, routes: list[dict], subnets: list[str] | None = None, main: bool = False
    ) -> None:
        local = {
            "DestinationCidrBlock": self.facts.vpc["CidrBlock"],
            "GatewayId": "local",
            "State": "active",
        }
        assoc = [{"SubnetId": s} for s in subnets or []]
        if main:
            assoc.append({"Main": True})
        self.facts.route_tables.append(
            {"RouteTableId": rt_id, "Routes": [local, *routes], "Associations": assoc}
        )

    def private_routes(self, i: int, routes: list[dict]) -> None:
        rt = next(r for r in self.facts.route_tables if r["RouteTableId"] == f"rtb-private-{i}")
        rt["Routes"] = [rt["Routes"][0], *routes]

    def isolated_model_subnets(self, n: int = 3) -> None:
        for i in range(n):
            self.subnet(MODEL[i], AZ_NAMES[i], f"10.60.{20 + i}.0/24")
            self.route_table(f"rtb-model-{i}", [], [MODEL[i]])

    def endpoint(
        self,
        service: str,
        kind: str,
        route_tables=(),
        private_dns=False,
        ep_id="vpce-existing",
        tags: dict[str, str] | None = None,
        groups: list[str] | None = None,
        policy: dict | None = None,
    ) -> None:
        self.facts.vpc_endpoints.append(
            {
                "Groups": [{"GroupId": g} for g in groups or []],
                **({"PolicyDocument": json.dumps(policy)} if policy else {}),
                "Tags": [{"Key": k, "Value": v} for k, v in (tags or {}).items()],
                "VpcEndpointId": ep_id,
                "ServiceName": f"com.amazonaws.{REGION}.{service}",
                "VpcEndpointType": kind,
                "State": "available",
                "RouteTableIds": list(route_tables),
                "PrivateDnsEnabled": private_dns,
            }
        )

    def security_group(self, group_id: str, *rules: dict) -> None:
        self.facts.security_groups[group_id] = {"GroupId": group_id, "IpPermissions": list(rules)}


def https_from(*cidrs: str, protocol: str = "tcp") -> dict:
    return {
        "IpProtocol": protocol,
        "FromPort": 443,
        "ToPort": 443,
        "IpRanges": [{"CidrIp": c} for c in cidrs],
    }


def inputs(**kw) -> NetworkInputs:
    base = {
        "region": REGION,
        "vpc_id": VPC_ID,
        "private_subnet_ids": PRIVATE,
        "endpoints": list(ENDPOINT_SERVICES),
        "resource_prefix": "m2v",
        "environment": "dev",
    }
    base.update(kw)
    return NetworkInputs(**base)


def levels(report, check: str) -> list[str]:
    return [f.level for f in report.findings if f.check == check]


def messages(report) -> str:
    return "\n".join(f"{f.level} {f.check} {f.subject}: {f.message}" for f in report.findings)


def full_vpc() -> Vpc:
    """A /22 whose four /24s are all taken: no room for model subnets."""
    vpc = Vpc(cidr="10.60.0.0/22")
    vpc.facts.subnets = [s for s in vpc.facts.subnets if s["SubnetId"] != PUBLIC]
    for i, s in enumerate(vpc.facts.subnets):
        s["CidrBlock"] = f"10.60.{i}.0/24"
    vpc.subnet(PUBLIC, AZ_NAMES[0], "10.60.3.0/24")
    return vpc


class TestHappyPath:
    def test_nat_vpc_passes_and_resolves_subnets_in_config_order(self):
        report = evaluate(inputs(), Vpc().facts)
        assert report.ok, messages(report)
        assert [p["subnet_id"] for p in report.private] == PRIVATE
        assert [p["az"] for p in report.private] == AZ_NAMES
        assert [p["route_table_id"] for p in report.private] == [
            f"rtb-private-{i}" for i in range(3)
        ]
        assert levels(report, "egress") == [PASS] * 3

    def test_supplied_isolated_model_subnets_pass(self):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        report = evaluate(inputs(model_subnet_ids=MODEL), vpc.facts)
        assert report.ok, messages(report)
        assert [m["route_table_id"] for m in report.model] == [f"rtb-model-{i}" for i in range(3)]
        assert report.model_cidrs == []

    def test_endpoint_and_service_tables_list_the_same_keys(self):
        assert set(checks.ENDPOINT_SERVICE_NAMES) == set(ENDPOINT_SERVICES)


class TestVpcAndSubnets:
    def test_missing_vpc_fails_alone(self):
        report = evaluate(inputs(), NetworkFacts(vpc=None))
        assert [f.check for f in report.failed] == ["vpc"]

    def test_subnet_from_another_vpc(self):
        report = evaluate(
            inputs(private_subnet_ids=[PRIVATE[0], "subnet-0fffffffffffffff9"]), Vpc().facts
        )
        assert any(f.check == "subnet" and "not in VPC" in f.message for f in report.failed)

    def test_two_private_subnets_in_one_az(self):
        vpc = Vpc()
        vpc.facts.subnets[2]["AvailabilityZone"] = AZ_NAMES[0]
        report = evaluate(inputs(), vpc.facts)
        assert levels(report, "subnet-az") == [FAIL]

    def test_ipv6_only_subnet(self):
        vpc = Vpc()
        vpc.facts.subnets[1]["CidrBlock"] = None
        vpc.facts.subnets[1]["Ipv6Native"] = True
        report = evaluate(inputs(), vpc.facts)
        assert any("IPv4" in f.message for f in report.failed)

    def test_subnet_without_association_uses_the_main_route_table(self):
        vpc = Vpc()
        for rt in vpc.facts.route_tables:
            if rt["RouteTableId"] == "rtb-private-0":
                rt["Associations"] = []
        main = next(r for r in vpc.facts.route_tables if r["RouteTableId"] == "rtb-main")
        main["Routes"].append({"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": NAT})
        report = evaluate(inputs(), vpc.facts)
        assert report.private[0]["route_table_id"] == "rtb-main"
        assert report.ok, messages(report)


class TestDns:
    def test_dns_support_off_fails(self):
        vpc = Vpc()
        vpc.facts.dns_support = False
        assert FAIL in levels(evaluate(inputs(), vpc.facts), "dns")

    def test_dns_support_off_with_custom_dns_warns(self):
        vpc = Vpc()
        vpc.facts.dns_support = False
        vpc.facts.custom_dns = True
        report = evaluate(inputs(endpoints=["s3", "dynamodb"]), vpc.facts)
        assert levels(report, "dns") == [WARN]

    def test_hostnames_off_fails_only_with_interface_endpoints(self):
        vpc = Vpc()
        vpc.facts.dns_hostnames = False
        assert FAIL in levels(evaluate(inputs(), vpc.facts), "dns")
        assert levels(evaluate(inputs(endpoints=["s3"]), vpc.facts), "dns") == []


class TestEgress:
    """One case per row of the design's route target table."""

    @pytest.mark.parametrize(
        ("route", "expected"),
        [
            ({"NatGatewayId": NAT}, PASS),
            ({"GatewayId": "vpce-0firewall0000000"}, PASS),
            ({"CoreNetworkArn": "arn:aws:networkmanager::1:core-network/core-network-1"}, WARN),
            ({"NetworkInterfaceId": "eni-0appliance000000"}, WARN),
            ({"InstanceId": "i-0natinstance00000"}, WARN),
            ({"GatewayId": "vgw-0onprem000000000"}, WARN),
            ({"GatewayId": IGW}, FAIL),
            ({"VpcPeeringConnectionId": "pcx-0peer0000000000"}, FAIL),
            ({"NatGatewayId": NAT, "State": "blackhole"}, FAIL),
        ],
    )
    def test_default_route_target(self, route, expected):
        vpc = Vpc()
        vpc.private_routes(0, [{"DestinationCidrBlock": "0.0.0.0/0", **route}])
        report = evaluate(inputs(), vpc.facts)
        assert levels(report, "egress")[0] == expected, messages(report)

    def test_no_default_route_fails(self):
        vpc = Vpc()
        vpc.private_routes(1, [])
        report = evaluate(inputs(), vpc.facts)
        assert levels(report, "egress")[1] == FAIL

    def test_ipv6_only_default_route_fails(self):
        vpc = Vpc()
        vpc.private_routes(
            0, [{"DestinationIpv6CidrBlock": "::/0", "EgressOnlyInternetGatewayId": "eigw-1"}]
        )
        assert levels(evaluate(inputs(), vpc.facts), "egress")[0] == FAIL

    def test_split_default_routes_pass(self):
        vpc = Vpc()
        vpc.private_routes(
            0,
            [
                {"DestinationCidrBlock": "0.0.0.0/1", "NatGatewayId": NAT},
                {"DestinationCidrBlock": "128.0.0.0/1", "NatGatewayId": NAT},
            ],
        )
        assert levels(evaluate(inputs(), vpc.facts), "egress")[0] == PASS

    def test_half_covered_split_route_fails(self):
        vpc = Vpc()
        vpc.private_routes(0, [{"DestinationCidrBlock": "0.0.0.0/1", "NatGatewayId": NAT}])
        assert levels(evaluate(inputs(), vpc.facts), "egress")[0] == FAIL

    def test_specific_route_to_peering_overrides_default_for_aws_ranges(self):
        vpc = Vpc()
        vpc.private_routes(
            0,
            [
                {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": NAT},
                {
                    "DestinationCidrBlock": "52.0.0.0/8",
                    "VpcPeeringConnectionId": "pcx-0peer0000000000",
                },
            ],
        )
        report = evaluate(inputs(), vpc.facts)
        assert levels(report, "egress")[0] == FAIL
        assert "peering" in report.failed[0].message

    def test_nat_gateway_not_available(self):
        vpc = Vpc()
        vpc.facts.nat_gateways[0]["State"] = "deleted"
        assert levels(evaluate(inputs(), vpc.facts), "egress") == [FAIL] * 3

    def test_nat_gateway_in_a_subnet_without_an_internet_gateway(self):
        vpc = Vpc()
        public_rt = next(r for r in vpc.facts.route_tables if r["RouteTableId"] == "rtb-public")
        public_rt["Routes"] = public_rt["Routes"][:1]
        report = evaluate(inputs(), vpc.facts)
        assert levels(report, "egress") == [FAIL] * 3
        assert "no internet gateway route" in report.failed[0].message

    def test_private_nat_gateway_warns(self):
        vpc = Vpc()
        vpc.facts.nat_gateways[0]["ConnectivityType"] = "private"
        assert levels(evaluate(inputs(), vpc.facts), "egress") == [WARN] * 3

    @pytest.mark.parametrize(
        ("state", "expected"),
        [("active", PASS), ("blackhole", FAIL), ("none", FAIL), ("unreadable", WARN)],
    )
    def test_transit_gateway(self, state, expected):
        vpc = Vpc()
        vpc.private_routes(
            0, [{"DestinationCidrBlock": "0.0.0.0/0", "TransitGatewayId": "tgw-0central00000000"}]
        )
        vpc.facts.tgw_routes = {"tgw-0central00000000": state}
        assert levels(evaluate(inputs(), vpc.facts), "egress")[0] == expected


class TestNetworkAcl:
    def _acl(self, vpc: Vpc, entries: list[dict]) -> None:
        vpc.facts.network_acls.append(
            {
                "NetworkAclId": "acl-custom",
                "IsDefault": False,
                "Associations": [{"SubnetId": PRIVATE[0]}],
                "Entries": entries,
            }
        )

    def test_default_acl_passes(self):
        assert levels(evaluate(inputs(), Vpc().facts), "network-acl") == []

    def test_outbound_https_denied(self):
        vpc = Vpc()
        self._acl(
            vpc,
            [
                {
                    "RuleNumber": 100,
                    "Egress": True,
                    "Protocol": "6",
                    "RuleAction": "deny",
                    "CidrBlock": "0.0.0.0/0",
                    "PortRange": {"From": 443, "To": 443},
                },
                {
                    "RuleNumber": 200,
                    "Egress": True,
                    "Protocol": "-1",
                    "RuleAction": "allow",
                    "CidrBlock": "0.0.0.0/0",
                },
                {
                    "RuleNumber": 100,
                    "Egress": False,
                    "Protocol": "-1",
                    "RuleAction": "allow",
                    "CidrBlock": "0.0.0.0/0",
                },
            ],
        )
        report = evaluate(inputs(), vpc.facts)
        assert levels(report, "network-acl") == [FAIL]
        assert "outbound TCP 443" in report.failed[0].message

    def test_return_traffic_denied(self):
        vpc = Vpc()
        self._acl(
            vpc,
            [
                {
                    "RuleNumber": 100,
                    "Egress": True,
                    "Protocol": "-1",
                    "RuleAction": "allow",
                    "CidrBlock": "0.0.0.0/0",
                },
                {
                    "RuleNumber": 100,
                    "Egress": False,
                    "Protocol": "6",
                    "RuleAction": "allow",
                    "CidrBlock": "0.0.0.0/0",
                    "PortRange": {"From": 443, "To": 443},
                },
            ],
        )
        report = evaluate(inputs(), vpc.facts)
        assert "return traffic" in report.failed[0].message


class TestSuppliedModelSubnets:
    def _vpc(self) -> Vpc:
        vpc = Vpc()
        vpc.isolated_model_subnets()
        return vpc

    def test_default_route_on_a_model_subnet(self):
        vpc = self._vpc()
        rt = next(r for r in vpc.facts.route_tables if r["RouteTableId"] == "rtb-model-1")
        rt["Routes"].append({"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": NAT})
        report = evaluate(inputs(model_subnet_ids=MODEL), vpc.facts)
        assert levels(report, "model-subnet") == [PASS, FAIL, PASS]
        assert "default route" in report.failed[0].message

    def test_gateway_endpoint_on_a_model_route_table(self):
        vpc = self._vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-model-0"])
        report = evaluate(inputs(model_subnet_ids=MODEL, endpoints=[]), vpc.facts)
        assert "gateway endpoint" in report.failed[0].message

    def test_shared_route_table_with_a_private_subnet(self):
        vpc = Vpc()
        for i in range(3):
            vpc.subnet(MODEL[i], AZ_NAMES[i], f"10.60.{20 + i}.0/24")
        rt = next(r for r in vpc.facts.route_tables if r["RouteTableId"] == "rtb-private-0")
        rt["Associations"].append({"SubnetId": MODEL[0]})
        for i in (1, 2):
            vpc.route_table(f"rtb-model-{i}", [], [MODEL[i]])
        report = evaluate(inputs(model_subnet_ids=MODEL), vpc.facts)
        assert any("shares route table" in f.message for f in report.failed)

    def test_model_subnets_in_other_azs(self):
        vpc = self._vpc()
        vpc.facts.subnets[-1]["AvailabilityZone"] = "us-east-1d"
        report = evaluate(inputs(model_subnet_ids=MODEL), vpc.facts)
        assert any("same availability zones" in f.fix for f in report.failed)


ALL_BUT = lambda *skip: [e for e in ENDPOINT_SERVICES if e not in skip]  # noqa: E731
FULL = {
    "Version": "2008-10-17",
    "Statement": [{"Effect": "Allow", "Principal": "*", "Action": "*", "Resource": "*"}],
}


class TestSharedSubnetSize:
    def test_constant_matches_the_infra_constant(self):
        from constants import VPC

        assert checks.SHARED_SUBNET_SMALLEST_MASK == VPC.SHARED_SUBNET_SMALLEST_MASK

    def test_supplied_model_subnet_of_28_passes(self):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        vpc.facts.subnets[-1]["CidrBlock"] = "10.60.22.0/28"
        assert evaluate(inputs(model_subnet_ids=MODEL), vpc.facts).ok

    def test_shared_private_subnet_of_26_passes(self):
        vpc = Vpc()
        vpc.facts.subnets[2]["CidrBlock"] = "10.60.11.0/26"
        assert evaluate(inputs(models_use_private_subnets=True), vpc.facts).ok


class TestModelsUsePrivateSubnets:
    def test_passes_with_no_model_subnets_or_cidrs(self):
        report = evaluate(inputs(models_use_private_subnets=True), Vpc().facts)
        assert report.ok, messages(report)
        assert report.model == []
        assert report.model_cidrs == []
        assert levels(report, "model-cidr") == []
        assert levels(report, "model-subnet") == [PASS, PASS, PASS, WARN]

    def test_warning_says_what_is_lost(self):
        report = evaluate(inputs(models_use_private_subnets=True), Vpc().facts)
        warning = next(f for f in report.warnings if f.check == "model-subnet")
        assert "no restricted model S3 endpoint" in warning.message

    def test_full_vpc_is_not_a_failure(self):
        """The reason for the flag: no free space for model subnets."""
        report = evaluate(inputs(models_use_private_subnets=True), full_vpc().facts)
        assert report.ok, messages(report)

    def test_private_subnet_smaller_than_26_fails(self):
        vpc = Vpc()
        vpc.facts.subnets[2]["CidrBlock"] = "10.60.11.0/27"
        report = evaluate(inputs(models_use_private_subnets=True), vpc.facts)
        assert [f.subject for f in report.failed] == [PRIVATE[1]]
        assert "/26 or larger" in report.failed[0].message

    def test_existing_s3_gateway_endpoint_on_private_route_tables_is_used(self):
        vpc = Vpc()
        vpc.endpoint(
            "s3", "Gateway", route_tables=[f"rtb-private-{i}" for i in range(3)], policy=FULL
        )
        report = evaluate(
            inputs(models_use_private_subnets=True, endpoints=ALL_BUT("s3")), vpc.facts
        )
        assert report.ok, messages(report)


class TestCustomerEndpoints:
    """Media Lake skips a service and uses the customer's endpoint for it."""

    def _sm(self, vpc: Vpc, *rules: dict, policy: dict | None = None) -> None:
        vpc.security_group("sg-cust", *rules)
        vpc.endpoint(
            "secretsmanager", "Interface", private_dns=True, groups=["sg-cust"], policy=policy
        )

    def _report(self, vpc: Vpc, skip=("secrets_manager",)):
        return evaluate(inputs(endpoints=ALL_BUT(*skip)), vpc.facts)

    def test_group_allowing_the_vpc_cidr_passes(self):
        vpc = Vpc()
        self._sm(vpc, https_from("10.60.0.0/16"))
        report = self._report(vpc)
        assert report.ok, messages(report)
        assert levels(report, "endpoint") == [PASS]

    def test_all_traffic_rule_passes(self):
        vpc = Vpc()
        self._sm(vpc, {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "10.60.0.0/16"}]})
        assert self._report(vpc).ok

    def test_group_missing_one_private_subnet_fails_naming_it(self):
        vpc = Vpc()
        self._sm(vpc, https_from("10.60.10.0/24", "10.60.11.0/24"))
        report = self._report(vpc)
        assert levels(report, "endpoint") == [FAIL]
        assert PRIVATE[2] in report.failed[0].message
        assert PRIVATE[0] not in report.failed[0].message

    def test_wrong_port_fails(self):
        vpc = Vpc()
        self._sm(vpc, {**https_from("10.60.0.0/16"), "FromPort": 80, "ToPort": 80})
        assert levels(self._report(vpc), "endpoint") == [FAIL]

    def test_security_group_reference_does_not_cover_media_lake(self):
        vpc = Vpc()
        self._sm(
            vpc,
            {
                "IpProtocol": "tcp",
                "FromPort": 443,
                "ToPort": 443,
                "UserIdGroupPairs": [{"GroupId": "sg-app"}],
            },
        )
        assert levels(self._report(vpc), "endpoint") == [FAIL]

    def test_prefix_list_rule_warns(self):
        vpc = Vpc()
        self._sm(
            vpc,
            {
                "IpProtocol": "tcp",
                "FromPort": 443,
                "ToPort": 443,
                "PrefixListIds": [{"PrefixListId": "pl-1"}],
            },
        )
        report = self._report(vpc)
        assert report.ok
        assert levels(report, "endpoint") == [WARN]

    def test_custom_policy_warns(self):
        vpc = Vpc()
        narrow = {
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "secretsmanager:GetSecretValue",
                    "Resource": "*",
                }
            ]
        }
        self._sm(vpc, https_from("10.60.0.0/16"), policy=narrow)
        report = self._report(vpc)
        assert report.ok
        assert levels(report, "endpoint") == [PASS, WARN]
        assert "custom endpoint policy" in report.warnings[0].message

    @pytest.mark.parametrize(
        "policy",
        [
            FULL,
            {
                "Statement": {
                    "Effect": "Allow",
                    "Principal": {"AWS": "*"},
                    "Action": ["*"],
                    "Resource": ["*"],
                }
            },
        ],
    )
    def test_full_access_policy_forms_pass(self, policy):
        vpc = Vpc()
        self._sm(vpc, https_from("10.60.0.0/16"), policy=policy)
        assert levels(self._report(vpc), "endpoint") == [PASS]

    def test_condition_makes_a_policy_custom(self):
        vpc = Vpc()
        policy = {
            "Statement": [
                {
                    **FULL["Statement"][0],
                    "Condition": {"StringEquals": {"aws:PrincipalAccount": "1"}},
                }
            ]
        }
        self._sm(vpc, https_from("10.60.0.0/16"), policy=policy)
        assert WARN in levels(self._report(vpc), "endpoint")

    def test_customer_gateway_endpoint_policy_is_checked(self):
        vpc = Vpc()
        narrow = {
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "s3:*",
                    "Resource": "arn:aws:s3:::corp-*",
                }
            ]
        }
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-private-0"], policy=narrow)
        report = self._report(vpc, skip=("s3",))
        assert report.ok
        assert [f.subject for f in report.warnings] == ["s3"]

    def test_customer_endpoint_without_private_dns_is_not_used(self):
        vpc = Vpc()
        vpc.security_group("sg-cust")  # allows nothing, but nothing resolves to it
        vpc.endpoint("secretsmanager", "Interface", private_dns=False, groups=["sg-cust"])
        report = self._report(vpc)
        assert report.ok
        assert "with private DNS exists" in report.warnings[0].message

    def test_customer_gateway_endpoint_off_the_private_route_tables_is_not_used(self):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-public"])
        report = self._report(vpc, skip=("s3",))
        assert "route tables" in report.warnings[0].message


class TestEndpoints:
    def test_existing_gateway_endpoint_on_private_route_tables_clashes(self):
        vpc = Vpc()
        vpc.endpoint(
            "s3", "Gateway", route_tables=["rtb-private-0", "rtb-private-1", "rtb-private-2"]
        )
        report = evaluate(inputs(), vpc.facts)
        assert [f.subject for f in report.failed] == ["s3"]
        assert "network.endpoints.s3: false" in report.failed[0].fix

    def test_existing_gateway_endpoint_elsewhere_does_not_clash(self):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-public"])
        assert evaluate(inputs(), vpc.facts).ok

    def test_skipping_an_existing_endpoint_passes(self):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-private-0"])
        endpoints = [e for e in ENDPOINT_SERVICES if e != "s3"]
        report = evaluate(inputs(endpoints=endpoints), vpc.facts)
        assert report.ok
        assert levels(report, "endpoint") == []

    def test_existing_interface_endpoint_with_private_dns_clashes(self):
        vpc = Vpc()
        vpc.endpoint("secretsmanager", "Interface", private_dns=True)
        report = evaluate(inputs(), vpc.facts)
        assert [f.subject for f in report.failed] == ["secrets_manager"]

    def test_existing_interface_endpoint_without_private_dns_does_not_clash(self):
        vpc = Vpc()
        vpc.endpoint("secretsmanager", "Interface", private_dns=False)
        assert evaluate(inputs(), vpc.facts).ok

    # ---- additional endpoints (off by default) ----

    def test_additional_tables_match_the_constants(self):
        assert checks.EXTRA_ENDPOINT_SERVICE_NAMES == VpcEndpoints.EXTRA
        for key in VpcEndpoints.EXTRA:
            assert checks.endpoint_attribute(key) == VpcEndpoints.attribute(key)

    def test_an_additional_endpoint_not_asked_for_is_not_a_finding(self):
        vpc = Vpc()
        vpc.endpoint("sqs", "Interface", private_dns=True)
        report = evaluate(inputs(), vpc.facts)
        assert report.ok
        assert levels(report, "endpoint") == []

    def test_an_additional_endpoint_clashes_with_one_that_has_private_dns(self):
        vpc = Vpc()
        vpc.endpoint("sqs", "Interface", private_dns=True)
        vpc.endpoint("kms", "Interface", private_dns=False)
        report = evaluate(inputs(endpoints=[*ENDPOINT_SERVICES, "sqs", "kms"]), vpc.facts)
        assert [f.subject for f in report.failed] == ["sqs"]
        assert "network.endpoints.sqs: false" in report.failed[0].fix

    def test_an_additional_endpoint_needs_dns_hostnames(self):
        vpc = Vpc()
        vpc.facts.dns_hostnames = False
        report = evaluate(inputs(endpoints=["s3", "sqs"]), vpc.facts)
        assert levels(report, "dns") == [FAIL]


class TestEndpointSubnets:
    """Which private subnets an additional endpoint can be placed in."""

    SUBNETS = [
        {"SubnetId": "subnet-a", "AvailabilityZone": "us-east-1a"},
        {"SubnetId": "subnet-b", "AvailabilityZone": "us-east-1b"},
        {"SubnetId": "subnet-c", "AvailabilityZone": "us-east-1c"},
    ]

    @staticmethod
    def _detail(suffix: str, zones: list[str], kind: str = "Interface") -> dict:
        return {
            "ServiceName": f"com.amazonaws.us-east-1.{suffix}",
            "ServiceType": [{"ServiceType": kind}],
            "AvailabilityZones": zones,
        }

    def test_only_the_zones_the_service_is_offered_in(self):
        services = {
            "sqs": "com.amazonaws.us-east-1.sqs",
            "s3_vectors": "com.amazonaws.us-east-1.s3vectors",
        }
        offered = [
            self._detail("sqs", ["us-east-1a", "us-east-1b", "us-east-1c", "us-east-1d"]),
            self._detail("s3vectors", ["us-east-1a", "us-east-1c"]),
        ]
        placed, problems = checks.endpoint_subnets(services, self.SUBNETS, offered)
        assert problems == []
        assert placed == {
            "sqs": ["subnet-a", "subnet-b", "subnet-c"],
            "s3_vectors": ["subnet-a", "subnet-c"],
        }

    def test_a_service_the_region_does_not_offer_is_a_problem(self):
        placed, problems = checks.endpoint_subnets(
            {"rekognition": "com.amazonaws.us-east-1.rekognition"}, self.SUBNETS, []
        )
        assert placed == {}
        assert "network.endpoints.rekognition: false" in problems[0]

    def test_a_service_in_none_of_the_subnet_zones_is_a_problem(self):
        placed, problems = checks.endpoint_subnets(
            {"sqs": "com.amazonaws.us-east-1.sqs"},
            self.SUBNETS,
            [self._detail("sqs", ["us-east-1f"])],
        )
        assert placed == {}
        assert "us-east-1a, us-east-1b, us-east-1c" in problems[0]

    def test_a_gateway_service_of_the_same_name_does_not_count(self):
        placed, problems = checks.endpoint_subnets(
            {"sqs": "com.amazonaws.us-east-1.sqs"},
            self.SUBNETS,
            [self._detail("sqs", ["us-east-1a"], kind="Gateway")],
        )
        assert placed == {} and len(problems) == 1

    def test_our_own_endpoints_from_an_earlier_run_do_not_clash(self):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-private-0"], tags=OWN_TAGS)
        vpc.endpoint(
            "secretsmanager", "Interface", private_dns=True, ep_id="vpce-own2", tags=OWN_TAGS
        )
        assert evaluate(inputs(), vpc.facts).ok

    def test_our_model_runtime_endpoint_does_not_fail_supplied_model_subnets(self):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        vpc.endpoint(
            "s3", "Gateway", route_tables=["rtb-model-0"], ep_id="vpce-model", tags=OWN_TAGS
        )
        assert evaluate(inputs(model_subnet_ids=MODEL), vpc.facts).ok

    def test_skipped_and_absent_endpoint_warns(self):
        report = evaluate(inputs(endpoints=[]), Vpc().facts)
        assert report.ok
        assert levels(report, "endpoint") == [WARN] * len(ENDPOINT_SERVICES)


class TestModelCidrAllocation:
    def test_lowest_free_blocks_in_az_order(self):
        report = evaluate(inputs(), Vpc().facts)
        # 10.60.0.0/24 (public) and 10.60.10-12.0/24 (private) are taken.
        assert report.model_cidrs == ["10.60.1.0/24", "10.60.2.0/24", "10.60.3.0/24"]

    def test_deterministic(self):
        assert (
            evaluate(inputs(), Vpc().facts).model_cidrs
            == evaluate(inputs(), Vpc().facts).model_cidrs
        )

    def test_smaller_mask(self):
        report = evaluate(inputs(model_subnet_mask=28), Vpc().facts)
        assert report.model_cidrs == ["10.60.1.0/28", "10.60.1.16/28", "10.60.1.32/28"]

    def test_full_vpc_fix_names_the_shared_option(self):
        report = evaluate(inputs(), full_vpc().facts)
        cidr = next(f for f in report.failed if f.check == "model-cidr")
        assert "up to 28" in cidr.fix
        assert "models_use_private_subnets" in cidr.fix

    def test_existing_own_subnets_keep_their_cidrs(self):
        vpc = Vpc()
        vpc.subnet(
            "subnet-0own000000000001",
            AZ_NAMES[0],
            "10.60.200.0/24",
            OWN_MODEL_TAGS,
        )
        vpc.subnet(
            "subnet-0own000000000002",
            AZ_NAMES[1],
            "10.60.201.0/24",
            OWN_MODEL_TAGS,
        )
        report = evaluate(inputs(), vpc.facts)
        assert report.model_cidrs[:2] == ["10.60.200.0/24", "10.60.201.0/24"]
        assert report.model_cidrs[2] == "10.60.1.0/24"

    def test_another_deployments_subnets_are_taken_space(self):
        vpc = Vpc()
        vpc.subnet(
            "subnet-0oth000000000001",
            AZ_NAMES[0],
            "10.60.1.0/24",
            {**OWN_MODEL_TAGS, checks.OWNER_PREFIX_TAG: "other"},
        )
        assert evaluate(inputs(), vpc.facts).model_cidrs[0] == "10.60.2.0/24"

    def test_full_vpc_fails(self):
        vpc = Vpc(cidr="10.60.0.0/22")
        vpc.facts.subnets = [s for s in vpc.facts.subnets if s["SubnetId"] != PUBLIC]
        for i, s in enumerate(vpc.facts.subnets):
            s["CidrBlock"] = f"10.60.{i}.0/24"
        vpc.subnet(PUBLIC, AZ_NAMES[0], "10.60.3.0/24")
        report = evaluate(inputs(), vpc.facts)
        assert [f.check for f in report.failed] == ["model-cidr"]
        assert report.model_cidrs == []

    def test_secondary_cidr_is_used(self):
        vpc = Vpc(cidr="10.60.0.0/22")
        vpc.facts.subnets = [s for s in vpc.facts.subnets if s["SubnetId"] != PUBLIC]
        for i, s in enumerate(vpc.facts.subnets):
            s["CidrBlock"] = f"10.60.{i}.0/24"
        vpc.subnet(PUBLIC, AZ_NAMES[0], "10.60.3.0/24")
        vpc.facts.vpc["CidrBlockAssociationSet"].append(
            {"CidrBlock": "100.64.0.0/24", "CidrBlockState": {"State": "associated"}}
        )
        report = evaluate(inputs(model_subnet_mask=26), vpc.facts)
        assert report.model_cidrs == ["100.64.0.0/26", "100.64.0.64/26", "100.64.0.128/26"]

    def test_explicit_cidrs_checked(self):
        report = evaluate(
            inputs(model_subnet_cidrs=["10.60.50.0/24", "10.60.10.0/24", "192.168.0.0/24"]),
            Vpc().facts,
        )
        msgs = [f.message for f in report.failed]
        assert any("overlaps existing subnet" in m for m in msgs)
        assert any("outside the VPC" in m for m in msgs)
        assert report.model_cidrs == []

    def test_explicit_cidrs_accepted(self):
        cidrs = ["10.60.50.0/24", "10.60.51.0/24", "10.60.52.0/24"]
        assert evaluate(inputs(model_subnet_cidrs=cidrs), Vpc().facts).model_cidrs == cidrs

    def test_tags_from_another_environment_are_not_ours(self):
        vpc = Vpc()
        vpc.subnet(
            "subnet-0oth000000000002",
            AZ_NAMES[0],
            "10.60.1.0/24",
            {**OWN_MODEL_TAGS, checks.OWNER_ENV_TAG: "prod"},
        )
        assert evaluate(inputs(), vpc.facts).model_cidrs[0] == "10.60.2.0/24"

    def test_free_blocks(self):
        assert free_blocks(["10.60.0.0/22"], ["10.60.0.0/24"], 24) == 3


class TestCollect:
    def _call(self, vpc: Vpc, fail: set[str] | None = None):
        facts = vpc.facts
        calls: list[str] = []

        def call(op: str, params: dict) -> dict:
            calls.append(op)
            if fail and op in fail:
                raise RuntimeError(f"AccessDenied for {op}")
            return {
                "DescribeVpcs": {"Vpcs": [facts.vpc]},
                "DescribeVpcAttribute": {
                    "EnableDnsSupport": {"Value": True},
                    "EnableDnsHostnames": {"Value": False},
                },
                "DescribeDhcpOptions": {
                    "DhcpOptions": [
                        {
                            "DhcpConfigurations": [
                                {"Key": "domain-name-servers", "Values": [{"Value": "10.0.0.2"}]}
                            ]
                        }
                    ]
                },
                "DescribeSubnets": {"Subnets": facts.subnets},
                "DescribeRouteTables": {"RouteTables": facts.route_tables},
                "DescribeVpcEndpoints": {"VpcEndpoints": facts.vpc_endpoints},
                "DescribeNatGateways": {"NatGateways": facts.nat_gateways},
                "DescribeNetworkAcls": {"NetworkAcls": facts.network_acls},
                "DescribeSecurityGroups": {"SecurityGroups": list(facts.security_groups.values())},
                "DescribeTransitGatewayAttachments": {
                    "TransitGatewayAttachments": [
                        {"Association": {"TransitGatewayRouteTableId": "tgw-rtb-1"}}
                    ]
                },
                "SearchTransitGatewayRoutes": {
                    "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "State": "active"}]
                },
            }[op]

        return call, calls

    def test_reads_interface_endpoint_security_groups(self):
        vpc = Vpc()
        vpc.security_group("sg-cust", https_from("10.60.0.0/16"))
        vpc.endpoint("secretsmanager", "Interface", private_dns=True, groups=["sg-cust"])
        call, calls = self._call(vpc)
        facts = collect(call, VPC_ID)
        assert set(facts.security_groups) == {"sg-cust"}
        assert "DescribeSecurityGroups" in calls

    def test_no_security_group_call_without_interface_endpoints(self):
        call, calls = self._call(Vpc())
        collect(call, VPC_ID)
        assert "DescribeSecurityGroups" not in calls

    def test_reads_everything_evaluate_needs(self):
        vpc = Vpc()
        vpc.private_routes(0, [{"DestinationCidrBlock": "0.0.0.0/0", "TransitGatewayId": "tgw-1"}])
        call, calls = self._call(vpc)
        facts = collect(call, VPC_ID)
        assert facts.dns_support and not facts.dns_hostnames
        assert facts.custom_dns
        assert facts.tgw_routes == {"tgw-1": "active"}
        assert len(facts.subnets) == 4
        assert "SearchTransitGatewayRoutes" in calls

    def test_unreadable_transit_gateway(self):
        vpc = Vpc()
        vpc.private_routes(0, [{"DestinationCidrBlock": "0.0.0.0/0", "TransitGatewayId": "tgw-1"}])
        call, _ = self._call(vpc, fail={"DescribeTransitGatewayAttachments"})
        assert collect(call, VPC_ID).tgw_routes == {"tgw-1": "unreadable"}

    def test_missing_vpc(self):
        def call(op, params):
            raise RuntimeError(
                "An error occurred (InvalidVpcID.NotFound) when calling DescribeVpcs"
            )

        assert collect(call, VPC_ID).vpc is None

    def test_permission_error_propagates(self):
        call, _ = self._call(Vpc(), fail={"DescribeSubnets"})
        with pytest.raises(RuntimeError, match="AccessDenied"):
            collect(call, VPC_ID)
