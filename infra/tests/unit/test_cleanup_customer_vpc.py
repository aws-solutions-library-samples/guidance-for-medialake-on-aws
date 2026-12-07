"""The cleanup never tears down a customer VPC (design existing-vpc.md section 8).

Runs ``cleanup_vpc_dependencies`` / ``count_orphan_vpcs`` from
cicd/medialake-cleanup.yaml against a stub EC2 client holding:

* ``vpc-own``: created by m2v-dev-CoreStack (aws:cloudformation:stack-name), the
  only VPC that may be torn down;
* ``vpc-cust``: a customer VPC Media Lake was deployed into, untagged, holding
  Media Lake's tagged security group, endpoint, model subnet and route table next to
  the customer's own subnet, NAT gateway and route table;
* ``vpc-tagged``: a customer VPC someone tagged media_lake_resource_prefix=m2v.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)

ML = [{"Key": "media_lake_resource_prefix", "Value": "m2v"}]


def _cfn(stack: str) -> list[dict]:
    return [{"Key": "aws:cloudformation:stack-name", "Value": stack}, *ML]


class _Ec2:
    def __init__(self) -> None:
        self.vpcs = {
            "vpc-own": {"VpcId": "vpc-own", "Tags": _cfn("m2v-dev-CoreStack")},
            "vpc-cust": {"VpcId": "vpc-cust", "Tags": [{"Key": "Name", "Value": "customer"}]},
            "vpc-tagged": {"VpcId": "vpc-tagged", "Tags": ML},
            # Another deployment whose prefix starts with m2v: never ours.
            "vpc-other": {
                "VpcId": "vpc-other",
                "Tags": [{"Key": "aws:cloudformation:stack-name", "Value": "m2vx-dev-CoreStack"}],
            },
        }
        self.security_groups = [
            {"GroupId": "sg-ml", "VpcId": "vpc-cust", "Tags": ML, "IpPermissions": [{"x": 1}]},
            {"GroupId": "sg-cust", "VpcId": "vpc-cust", "Tags": []},
            {"GroupId": "sg-own", "VpcId": "vpc-own", "Tags": _cfn("m2v-dev-CoreStack")},
        ]
        self.subnets = [
            {"SubnetId": "subnet-ml-model", "VpcId": "vpc-cust", "Tags": ML},
            {"SubnetId": "subnet-cust", "VpcId": "vpc-cust", "Tags": []},
            {"SubnetId": "subnet-own", "VpcId": "vpc-own", "Tags": _cfn("m2v-dev-CoreStack")},
        ]
        self.route_tables = [
            {
                "RouteTableId": "rtb-ml-model",
                "VpcId": "vpc-cust",
                "Tags": ML,
                "Associations": [{"RouteTableAssociationId": "rtbassoc-1"}],
            },
            {"RouteTableId": "rtb-cust", "VpcId": "vpc-cust", "Tags": []},
        ]
        self.endpoints = [
            {"VpcEndpointId": "vpce-ml", "VpcId": "vpc-cust", "Tags": ML, "State": "available"},
            {"VpcEndpointId": "vpce-cust", "VpcId": "vpc-cust", "Tags": [], "State": "available"},
        ]
        self.enis = [
            {"NetworkInterfaceId": "eni-ml", "Groups": [{"GroupId": "sg-ml"}], "VpcId": "vpc-cust"},
            {
                "NetworkInterfaceId": "eni-cust",
                "Groups": [{"GroupId": "sg-cust"}],
                "VpcId": "vpc-cust",
            },
        ]
        self.calls: list[tuple[str, dict]] = []

    # ---- helpers --------------------------------------------------------------------
    @staticmethod
    def _match(item: dict, filters: list[dict]) -> bool:
        for f in filters or []:
            name, values = f["Name"], f["Values"]
            if name.startswith("tag:"):
                if not any(
                    t.get("Key") == name[4:] and t.get("Value") in values
                    for t in item.get("Tags", [])
                ):
                    return False
            elif name == "vpc-id":
                if item.get("VpcId") not in values:
                    return False
            elif name == "group-id":
                if not {g["GroupId"] for g in item.get("Groups", [])} & set(values):
                    return False
            elif name == "status":
                continue
            elif name == "attachment.vpc-id":
                return False
        return True

    def _record(self, op: str, **kw) -> None:
        self.calls.append((op, kw))

    def deleted(self, op: str) -> list[str]:
        return [next(iter(kw.values())) for o, kw in self.calls if o == op]

    # ---- describe -------------------------------------------------------------------
    def describe_vpcs(self, Filters=None, VpcIds=None):  # noqa: N803
        vpcs = [v for v in self.vpcs.values() if self._match(v, Filters)]
        if VpcIds:
            vpcs = [v for v in vpcs if v["VpcId"] in VpcIds]
        return {"Vpcs": vpcs}

    def describe_security_groups(self, Filters=None):  # noqa: N803
        return {"SecurityGroups": [g for g in self.security_groups if self._match(g, Filters)]}

    def describe_subnets(self, Filters=None):  # noqa: N803
        return {"Subnets": [s for s in self.subnets if self._match(s, Filters)]}

    def describe_route_tables(self, Filters=None):  # noqa: N803
        return {"RouteTables": [r for r in self.route_tables if self._match(r, Filters)]}

    def describe_vpc_endpoints(self, Filters=None):  # noqa: N803
        return {"VpcEndpoints": [e for e in self.endpoints if self._match(e, Filters)]}

    def describe_network_interfaces(self, Filters=None):  # noqa: N803
        return {"NetworkInterfaces": [e for e in self.enis if self._match(e, Filters)]}

    def describe_nat_gateways(self, Filter=None, NatGatewayIds=None):  # noqa: N803
        return {"NatGateways": []}

    def describe_internet_gateways(self, Filters=None):  # noqa: N803
        return {"InternetGateways": []}

    # ---- mutate ---------------------------------------------------------------------
    def delete_vpc_endpoints(self, VpcEndpointIds):  # noqa: N803
        for eid in VpcEndpointIds:
            self._record("delete_vpc_endpoint", id=eid)
        self.endpoints = [e for e in self.endpoints if e["VpcEndpointId"] not in VpcEndpointIds]

    def delete_network_interface(self, NetworkInterfaceId):  # noqa: N803
        self._record("delete_network_interface", id=NetworkInterfaceId)

    def revoke_security_group_ingress(self, GroupId, IpPermissions):  # noqa: N803
        self._record("revoke_ingress", id=GroupId)

    def revoke_security_group_egress(self, GroupId, IpPermissions):  # noqa: N803
        self._record("revoke_egress", id=GroupId)

    def delete_security_group(self, GroupId):  # noqa: N803
        self._record("delete_security_group", id=GroupId)
        self.security_groups = [g for g in self.security_groups if g["GroupId"] != GroupId]

    def delete_subnet(self, SubnetId):  # noqa: N803
        self._record("delete_subnet", id=SubnetId)
        self.subnets = [s for s in self.subnets if s["SubnetId"] != SubnetId]

    def disassociate_route_table(self, AssociationId):  # noqa: N803
        self._record("disassociate_route_table", id=AssociationId)

    def delete_route_table(self, RouteTableId):  # noqa: N803
        self._record("delete_route_table", id=RouteTableId)
        self.route_tables = [r for r in self.route_tables if r["RouteTableId"] != RouteTableId]

    def delete_vpc(self, VpcId):  # noqa: N803
        self._record("delete_vpc", id=VpcId)
        self.vpcs.pop(VpcId, None)

    def delete_nat_gateway(self, NatGatewayId):  # noqa: N803
        self._record("delete_nat_gateway", id=NatGatewayId)

    def detach_internet_gateway(self, **kw):
        self._record("detach_internet_gateway", **kw)

    def delete_internet_gateway(self, **kw):
        self._record("delete_internet_gateway", **kw)

    def release_address(self, AllocationId):  # noqa: N803
        self._record("release_address", id=AllocationId)


def _namespace(ec2: _Ec2) -> dict:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = doc["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: ec2
    fake.session = types.SimpleNamespace(
        Session=lambda: types.SimpleNamespace(region_name="us-east-1")
    )
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    ns: dict = {}
    try:
        exec(compile(code, "cleanup", "exec"), ns)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)
    ns["make_client"] = lambda service: ec2
    ns["has_time_budget"] = lambda context: False
    ns["budget_sleep"] = lambda attempt: False
    return ns


@pytest.fixture
def ec2() -> _Ec2:
    return _Ec2()


@pytest.fixture
def ns(ec2):
    return _namespace(ec2)


class TestOwnership:
    def test_only_a_core_stack_created_vpc_is_ours(self, ns, ec2):
        own = ns["is_own_vpc"]
        assert own(ec2.vpcs["vpc-own"], "m2v")
        assert not own(ec2.vpcs["vpc-cust"], "m2v")
        assert not own(ec2.vpcs["vpc-tagged"], "m2v")
        assert not own(ec2.vpcs["vpc-other"], "m2v")

    def test_another_stack_of_the_deployment_does_not_count(self, ns):
        vpc = {
            "Tags": [{"Key": "aws:cloudformation:stack-name", "Value": "m2v-dev-DataPlaneStack"}]
        }
        assert not ns["is_own_vpc"](vpc, "m2v")


class TestSweep:
    def test_own_vpc_is_torn_down_and_customer_vpcs_are_kept(self, ns, ec2):
        cleaned, errors = ns["cleanup_vpc_dependencies"]("m2v")
        assert ec2.deleted("delete_vpc") == ["vpc-own"]
        assert "vpc-kept:vpc-tagged (not created by Media Lake)" in cleaned
        assert "vpc-cust" in ec2.vpcs and "vpc-tagged" in ec2.vpcs

    def test_only_media_lake_resources_leave_the_customer_vpc(self, ns, ec2):
        ns["cleanup_vpc_dependencies"]("m2v")
        assert ec2.deleted("delete_vpc_endpoint") == ["vpce-ml"]
        assert "sg-ml" in ec2.deleted("delete_security_group")
        assert "sg-cust" not in ec2.deleted("delete_security_group")
        assert "eni-cust" not in ec2.deleted("delete_network_interface")
        assert "eni-ml" in ec2.deleted("delete_network_interface")
        assert "subnet-ml-model" in ec2.deleted("delete_subnet")
        assert "subnet-cust" not in ec2.deleted("delete_subnet")
        assert ec2.deleted("delete_route_table") == ["rtb-ml-model"]
        assert {g["GroupId"] for g in ec2.security_groups} == {"sg-cust"}
        assert {s["SubnetId"] for s in ec2.subnets} == {"subnet-cust"}

    def test_customer_nat_and_gateways_are_never_touched(self, ns, ec2):
        ns["cleanup_vpc_dependencies"]("m2v")
        for op in ("delete_nat_gateway", "detach_internet_gateway", "delete_internet_gateway"):
            assert not ec2.deleted(op), op

    def test_remaining_ignores_customer_vpcs(self, ns, ec2):
        # Before: our VPC plus four Media Lake resources in the customer VPC.
        assert ns["count_orphan_vpcs"]("m2v") == 5
        ns["cleanup_vpc_dependencies"]("m2v")
        assert ns["count_orphan_vpcs"]("m2v") == 0

    def test_no_media_lake_resources_means_nothing_to_do(self, ns, ec2):
        ec2.vpcs = {"vpc-cust": ec2.vpcs["vpc-cust"]}
        ec2.security_groups = [g for g in ec2.security_groups if not g.get("Tags")]
        ec2.subnets = [s for s in ec2.subnets if not s.get("Tags")]
        ec2.route_tables = [r for r in ec2.route_tables if not r.get("Tags")]
        ec2.endpoints = [e for e in ec2.endpoints if not e.get("Tags")]
        cleaned, errors = ns["cleanup_vpc_dependencies"]("m2v")
        assert (cleaned, errors) == ([], [])
        assert ec2.calls == []
        assert ns["count_orphan_vpcs"]("m2v") == 0


class TestStackDeleteBreaker:
    def test_dependency_breaker_starts_only_from_a_vpc_the_stack_created(self):
        """``break_vpc_dependencies`` clears a whole VPC, so it must only ever receive a
        VPC that is a resource of the failing stack. An imported (customer) VPC is not a
        stack resource, so an existing-VPC CoreStack never reaches it."""
        doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
        code = doc["Resources"]["ForceDeleteStacksFunction"]["Properties"]["Code"]["ZipFile"]
        start = code.index("def find_vpc_id_in_stack")
        body = code[start : code.index("\ndef ", start + 1)]
        assert "r['ResourceType'] == 'AWS::EC2::VPC'" in body
        assert code.count("break_vpc_dependencies(") == 2  # definition + the one call
        call = code.index(
            "break_vpc_dependencies(vpc_id)", code.index("def break_vpc_dependencies") + 40
        )
        assert "vpc_id = find_vpc_id_in_stack(name)" in code[call - 200 : call]
