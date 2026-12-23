"""Tests for runtime_network: VPC placement of functions created at run time."""

from __future__ import annotations

import pytest
from shared_utilities import runtime_network as rn


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(rn.SUBNETS_ENV, raising=False)
    monkeypatch.delenv(rn.SECURITY_GROUPS_ENV, raising=False)


def test_public_api_means_no_vpc():
    assert rn.runtime_vpc_config() is None
    assert rn.with_runtime_network({"FunctionName": "f"}) == {"FunctionName": "f"}


def test_private_api_attaches_the_function(monkeypatch):
    monkeypatch.setenv(rn.SUBNETS_ENV, "subnet-a, subnet-b")
    monkeypatch.setenv(rn.SECURITY_GROUPS_ENV, "sg-1")
    assert rn.runtime_vpc_config() == {
        "SubnetIds": ["subnet-a", "subnet-b"],
        "SecurityGroupIds": ["sg-1"],
    }
    kwargs = {"FunctionName": "f"}
    out = rn.with_runtime_network(kwargs)
    assert out["VpcConfig"]["SubnetIds"] == ["subnet-a", "subnet-b"]
    assert "VpcConfig" not in kwargs


@pytest.mark.parametrize("subnets,groups", [("subnet-a", ""), ("", "sg-1"), (" , ", "sg-1")])
def test_half_set_means_no_vpc(monkeypatch, subnets, groups):
    monkeypatch.setenv(rn.SUBNETS_ENV, subnets)
    monkeypatch.setenv(rn.SECURITY_GROUPS_ENV, groups)
    assert rn.runtime_vpc_config() is None


def test_policy_arn():
    assert (
        rn.vpc_access_policy_arn()
        == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    )
    assert rn.vpc_access_policy_arn("aws-cn").startswith("arn:aws-cn:")
