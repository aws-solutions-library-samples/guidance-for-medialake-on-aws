"""The network lookup / egress probe handler and the probe function.

Existing-VPC design. The failure contract
(every AWS failure raises) is in test_provider_handlers_raise_on_failure.py; these pin
the outputs CoreStack reads and the probe's pass/fail decisions.
"""

from __future__ import annotations

import io
import json
import socket
import ssl

import pytest

from custom_resources.network_lookup import handler, probe
from tests.custom_resources.test_network_checks import PRIVATE, Vpc


class _Ec2:
    """Answers the describe calls ``checks.collect`` makes from a ``Vpc`` fixture."""

    def __init__(self, vpc: Vpc) -> None:
        f = vpc.facts
        self._answers = {
            "describe_vpcs": {"Vpcs": [f.vpc]},
            "describe_vpc_attribute": {
                "EnableDnsSupport": {"Value": True},
                "EnableDnsHostnames": {"Value": True},
            },
            "describe_dhcp_options": {"DhcpOptions": []},
            "describe_subnets": {"Subnets": f.subnets},
            "describe_route_tables": {"RouteTables": f.route_tables},
            "describe_vpc_endpoints": {"VpcEndpoints": f.vpc_endpoints},
            "describe_nat_gateways": {"NatGateways": f.nat_gateways},
            "describe_network_acls": {"NetworkAcls": f.network_acls},
        }

    def can_paginate(self, method: str) -> bool:
        return False

    def __getattr__(self, method: str):
        return lambda **params: self._answers[method]


def _props(**kw) -> dict:
    return {
        "Action": "lookup",
        "Region": "us-east-1",
        "VpcId": "vpc-0123456789abcdef0",
        "PrivateSubnetIds": PRIVATE,
        "ModelSubnetIds": [],
        "ModelSubnetCidrs": [],
        "ModelSubnetMask": "24",
        "Endpoints": ["s3", "dynamodb"],
        "ResourcePrefix": "m2v",
        "Environment": "dev",
        **kw,
    }


class TestLookup:
    def test_returns_index_aligned_attributes(self):
        result = handler.lookup(_props(), _Ec2(Vpc()))
        data = result["Data"]
        assert [data[f"PrivateAz{i}"] for i in range(3)] == [
            "us-east-1a",
            "us-east-1b",
            "us-east-1c",
        ]
        assert [data[f"PrivateRouteTable{i}"] for i in range(3)] == [
            "rtb-private-0",
            "rtb-private-1",
            "rtb-private-2",
        ]
        assert [data[f"ModelCidr{i}"] for i in range(3)] == [
            "10.60.1.0/24",
            "10.60.2.0/24",
            "10.60.3.0/24",
        ]
        assert data["VpcCidr"] == "10.60.0.0/16"
        assert result["PhysicalResourceId"] == "network-lookup-vpc-0123456789abcdef0"

    def test_shared_private_subnets_return_no_model_attributes(self):
        data = handler.lookup(_props(ModelsUsePrivateSubnets="true"), _Ec2(Vpc()))["Data"]
        assert "PrivateRouteTable2" in data
        assert not [k for k in data if k.startswith("Model")]

    @pytest.mark.parametrize(
        ("value", "expected"), [("true", True), ("false", False), (None, False)]
    )
    def test_models_use_private_subnets_property(self, value, expected):
        props = _props() if value is None else _props(ModelsUsePrivateSubnets=value)
        assert handler.inputs_from(props).models_use_private_subnets is expected

    def test_csv_properties_are_accepted(self):
        result = handler.lookup(_props(PrivateSubnetIds=",".join(PRIVATE)), _Ec2(Vpc()))
        assert "PrivateAz2" in result["Data"]

    def test_failure_lists_every_problem(self):
        vpc = Vpc()
        vpc.private_routes(0, [])
        vpc.private_routes(1, [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-1"}])
        with pytest.raises(RuntimeError) as err:
            handler.lookup(_props(), _Ec2(vpc))
        text = str(err.value)
        assert "2 problem(s)" in text
        assert PRIVATE[0] in text and PRIVATE[1] in text
        assert "Fix:" in text

    def test_delete_does_nothing(self):
        event = {"RequestType": "Delete", "PhysicalResourceId": "network-lookup-vpc-1"}
        assert handler.handler(event, None) == {"PhysicalResourceId": "network-lookup-vpc-1"}


class _Lambda:
    def __init__(self, results: dict | None = None, error: str | None = None, not_ready: int = 0):
        self._results = results or {}
        self._error = error
        self._not_ready = not_ready
        self.calls: list[str] = []

    def invoke(self, FunctionName: str, Payload: bytes):  # noqa: N803 - boto3 casing
        self.calls.append(FunctionName)
        if self._not_ready:
            self._not_ready -= 1
            raise RuntimeError("ResourceNotReadyException: function is Pending")
        resp = {"Payload": io.BytesIO(json.dumps(self._results).encode())}
        if self._error:
            resp["FunctionError"] = self._error
        return resp


def _probe_props(n: int = 2) -> dict:
    return {
        "Action": "probe",
        "VpcId": "vpc-1",
        "PrivateSubnetIds": PRIVATE[:n],
        "ProbeFunctions": [f"m2v-dev-egress-probe-{i + 1}" for i in range(n)],
        "Hosts": ["sts.us-east-1.amazonaws.com", "checkip.amazonaws.com"],
    }


class _EndpointEc2:
    """Answers the two describe calls the ``endpoint-subnets`` action makes."""

    def __init__(self, zones: dict[str, list[str]]) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._details = [
            {
                "ServiceName": f"com.amazonaws.us-east-1.{suffix}",
                "ServiceType": [{"ServiceType": "Interface"}],
                "AvailabilityZones": names,
            }
            for suffix, names in zones.items()
        ]

    def can_paginate(self, method: str) -> bool:
        return False

    def describe_subnets(self, **params):
        self.calls.append(("describe_subnets", params))
        zones = ["us-east-1a", "us-east-1b", "us-east-1c"]
        # Answered out of order: the handler keeps the order it was given.
        return {
            "Subnets": [
                {"SubnetId": subnet, "AvailabilityZone": zone}
                for subnet, zone in reversed(list(zip(PRIVATE, zones, strict=True)))
            ]
        }

    def describe_vpc_endpoint_services(self, **params):
        self.calls.append(("describe_vpc_endpoint_services", params))
        return {"ServiceDetails": self._details}


class TestEndpointSubnets:
    PROPS = {
        "Action": "endpoint-subnets",
        "Name": "endpoint-subnets-0",
        "SubnetIds": PRIVATE,
        "Services": {
            "sqs": "com.amazonaws.us-east-1.sqs",
            "step_functions": "com.amazonaws.us-east-1.states",
        },
    }

    def test_returns_the_subnets_each_endpoint_can_use(self):
        ec2 = _EndpointEc2(
            {
                "sqs": ["us-east-1a", "us-east-1b", "us-east-1c"],
                "states": ["us-east-1a", "us-east-1c"],
            }
        )
        result = handler.endpoint_subnets(self.PROPS, ec2)
        assert result["PhysicalResourceId"] == "endpoint-subnets-0"
        assert result["Data"] == {
            "Sqs": ",".join(PRIVATE),
            "StepFunctions": f"{PRIVATE[0]},{PRIVATE[2]}",
        }
        assert ec2.calls[1][1]["Filters"] == [
            {
                "Name": "service-name",
                "Values": ["com.amazonaws.us-east-1.sqs", "com.amazonaws.us-east-1.states"],
            }
        ]

    def test_a_service_with_no_usable_subnet_fails_the_deploy(self):
        ec2 = _EndpointEc2({"sqs": ["us-east-1a"], "states": ["us-east-1f"]})
        with pytest.raises(RuntimeError, match="network.endpoints.step_functions: false"):
            handler.endpoint_subnets(self.PROPS, ec2)

    def test_the_handler_routes_the_action(self, monkeypatch):
        ec2 = _EndpointEc2({"sqs": ["us-east-1a"], "states": ["us-east-1a"]})

        class _Session:
            def client(self, name, config=None):
                assert name == "ec2"
                return ec2

        monkeypatch.setattr(handler.boto3.session, "Session", _Session)
        result = handler.handler({"RequestType": "Create", "ResourceProperties": self.PROPS}, None)
        assert result["Data"] == {"Sqs": PRIVATE[0], "StepFunctions": PRIVATE[0]}


class TestProbeOrchestration:
    OK = {"sts.us-east-1.amazonaws.com": {"ok": True}, "checkip.amazonaws.com": {"ok": True}}

    def test_all_reachable_passes(self):
        lam = _Lambda(self.OK)
        handler.probe(_probe_props(), lam)
        assert lam.calls == ["m2v-dev-egress-probe-1", "m2v-dev-egress-probe-2"]

    def test_one_unreachable_host_fails_naming_subnet_and_stage(self):
        results = {
            **self.OK,
            "checkip.amazonaws.com": {"ok": False, "stage": "connect", "error": "timeout"},
        }
        with pytest.raises(RuntimeError) as err:
            handler.probe(_probe_props(1), _Lambda(results))
        assert PRIVATE[0] in str(err.value)
        assert "checkip.amazonaws.com" in str(err.value)
        assert "connect: timeout" in str(err.value)

    def test_missing_result_fails(self):
        with pytest.raises(RuntimeError, match="no result"):
            handler.probe(_probe_props(1), _Lambda({}))

    def test_function_error_fails(self):
        with pytest.raises(RuntimeError, match="errored"):
            handler.probe(_probe_props(1), _Lambda(self.OK, error="Unhandled"))

    def test_waits_for_a_pending_function(self, monkeypatch):
        monkeypatch.setattr(handler.time, "sleep", lambda s: None)
        lam = _Lambda(self.OK, not_ready=2)
        handler.probe(_probe_props(1), lam)
        assert len(lam.calls) == 3


class TestProbeFunction:
    def test_dns_failure(self, monkeypatch):
        def fail(*a, **k):
            raise socket.gaierror("Name or service not known")

        monkeypatch.setattr(probe.socket, "getaddrinfo", fail)
        assert probe.check("example.invalid") == {
            "ok": False,
            "stage": "dns",
            "error": "gaierror: Name or service not known",
        }

    def test_connect_timeout(self, monkeypatch):
        monkeypatch.setattr(
            probe.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("52.94.0.1", 443))]
        )

        def timeout(*a, **k):
            raise TimeoutError("timed out")

        monkeypatch.setattr(probe.socket, "create_connection", timeout)
        result = probe.check("sts.us-east-1.amazonaws.com")
        assert result["ok"] is False
        assert result["stage"] == "connect"
        assert result["address"] == "52.94.0.1"

    def test_success(self, monkeypatch):
        class _Sock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Ctx:
            def wrap_socket(self, sock, server_hostname):
                assert server_hostname == "checkip.amazonaws.com"
                return _Sock()

        monkeypatch.setattr(
            probe.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("3.5.0.1", 443))]
        )
        monkeypatch.setattr(probe.socket, "create_connection", lambda *a, **k: _Sock())
        monkeypatch.setattr(probe.ssl, "create_default_context", lambda: _Ctx())
        result = probe.check("checkip.amazonaws.com")
        assert result["ok"] is True

    def test_tls_failure_is_a_connect_failure(self, monkeypatch):
        class _Sock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Ctx:
            def wrap_socket(self, sock, server_hostname):
                raise ssl.SSLError("certificate verify failed")

        monkeypatch.setattr(
            probe.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("3.5.0.1", 443))]
        )
        monkeypatch.setattr(probe.socket, "create_connection", lambda *a, **k: _Sock())
        monkeypatch.setattr(probe.ssl, "create_default_context", lambda: _Ctx())
        assert probe.check("checkip.amazonaws.com")["stage"] == "connect"

    def test_handler_checks_every_host(self, monkeypatch):
        monkeypatch.setattr(probe, "check", lambda host: {"ok": True, "host": host})
        out = probe.handler({"hosts": ["a", "b"]}, None)
        assert set(out) == {"a", "b"}
