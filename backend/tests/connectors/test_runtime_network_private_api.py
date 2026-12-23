"""network.private_deployment: a connector's run-time functions join the VPC to reach the API.

The connector service creates each connector's functions with ``lambda:CreateFunction``.
With a private API they must be attached to the VPC (``shared_utilities.runtime_network``)
and their role must be able to make network interfaces. With a public API nothing changes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_API = Path(__file__).resolve().parents[2] / "src" / "connectors" / "api"
if str(_API) not in sys.path:
    sys.path.insert(0, str(_API))

import provisioner  # noqa: E402

from shared_utilities import runtime_network as rn  # noqa: E402

_PLANS = Path(__file__).resolve().parents[2] / "src" / "connectors" / "infra" / "connector_plans.py"
_DOC = json.dumps({"Version": "2012-10-17", "Statement": [{"Sid": "A", "Effect": "Allow"}]})


@pytest.fixture
def private(monkeypatch):
    monkeypatch.setenv(rn.SUBNETS_ENV, "subnet-a,subnet-b")
    monkeypatch.setenv(rn.SECURITY_GROUPS_ENV, "sg-1")


@pytest.fixture
def public(monkeypatch):
    monkeypatch.delenv(rn.SUBNETS_ENV, raising=False)
    monkeypatch.delenv(rn.SECURITY_GROUPS_ENV, raising=False)


def test_public_api_leaves_the_role_policy_as_it_was(public):
    assert provisioner._with_runtime_network(_DOC) == _DOC


def test_private_api_adds_network_interface_rights(private):
    statements = json.loads(provisioner._with_runtime_network(_DOC))["Statement"]
    assert statements[0]["Sid"] == "A"
    (net,) = [s for s in statements if s.get("Sid") == "RuntimeVpcNetworkInterfaces"]
    assert "ec2:CreateNetworkInterface" in net["Action"]
    assert "ec2:DeleteNetworkInterface" in net["Action"]


def test_every_role_policy_the_provisioner_builds_goes_through_the_network_helper():
    """Each connector shape (queue, poll, landing) has one policy builder, and each one's
    answer passes through ``_with_runtime_network``: a shape left out would get functions in
    the VPC that cannot make their network interfaces."""
    source = (_API / "provisioner.py").read_text()
    builders = [
        "_connector_role_policy_document",
        "_poll_role_policy_document",
        "_landing_role_policy_document",
    ]
    for name in builders:
        start = source.index(f"def {name}(")
        end = source.index("\n    def ", start + 1)
        assert "return _with_runtime_network(" in source[start:end], name


def test_every_create_function_goes_through_the_network_helper():
    """No connector function is created outside ``with_runtime_network``."""
    source = _PLANS.read_text()
    calls = source.count("lambda_client.create_function(")
    wrapped = (
        source.count("lambda_client.create_function(\n            **with_runtime_network(")
        + source.count("lambda_client.create_function(\n        **with_runtime_network(")
        + source.count("lambda_client.create_function(\n                **with_runtime_network(")
    )
    assert calls >= 3
    assert wrapped == calls
