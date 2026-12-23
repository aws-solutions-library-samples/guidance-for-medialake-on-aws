"""The wizard's advanced networking section (``make deploy-configure``).

Existing-VPC design. Answers are fed through
``input``; AWS discovery runs on a stubbed ``AwsCli`` built from the shared VPC fixture,
and the written file is validated with the CDK app's config model.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

from config.models.yaml_models import DeploymentConfigYAML
from tests.custom_resources.test_network_checks import MODEL, PRIVATE, VPC_ID, Vpc
from tests.unit.test_validate_config_scripts import Account, awscli

REPO = Path(__file__).resolve().parents[3]


def _wizard():
    spec = importlib.util.spec_from_file_location(
        "deploy_configure", REPO / "scripts" / "deploy-configure.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["deploy_configure"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def wizard(monkeypatch):
    module = _wizard()
    monkeypatch.setattr(module, "explain", lambda *a: None)
    return module


def _answers(monkeypatch, answers: list[str]) -> list[str]:
    remaining = list(answers)

    def fake_input(prompt: str = "") -> str:
        if not remaining:
            raise AssertionError(f"wizard asked for more input: {prompt!r}")
        return remaining.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    return remaining


def _stub_discovery(monkeypatch, wizard, vpc: Vpc):
    account = Account(vpc)
    discover = wizard._discovery()

    class _Stub(awscli.AwsCli):
        def run(self, service, operation, params=None, *, region=None, timeout=60):
            return account.run(service, operation, params, region=region or self.region)

    monkeypatch.setattr(discover, "AwsCli", _Stub)
    monkeypatch.setattr(wizard, "_discovery", lambda: discover)


def _env_yaml(wizard, network: dict) -> dict:
    env = {
        "aws_region": "us-east-1",
        "cognito": {
            "initial_user": {"first_name": "A", "last_name": "B", "email": "a@example.com"}
        },
        "network": network,
    }
    text = wizard.render_yaml({"dev": env}, "m2v", None, set())
    return DeploymentConfigYAML.model_validate(yaml.safe_load(text)).environments["dev"].network


class TestDiscoveredVpc:
    def test_defaults_pick_suggested_subnets_and_create_model_subnets(self, wizard, monkeypatch):
        _stub_discovery(monkeypatch, wizard, Vpc())
        # VPC 1, private subnets (default), models in the private subnets (default n),
        # endpoints (default all), flow logs (default n). No isolated subnets exist, so
        # the own-model-subnets question is not asked.
        left = _answers(monkeypatch, ["", "", "", "", ""])
        network = wizard.collect_network("dev", "us-east-1", None)
        assert left == []
        net = _env_yaml(wizard, network)
        assert net.existing_vpc.vpc_id == VPC_ID
        assert net.existing_vpc.private_subnet_ids == PRIVATE
        assert net.existing_vpc.creates_model_subnets
        assert not net.existing_vpc.models_use_private_subnets
        assert len(net.endpoints.enabled()) == 5
        assert net.flow_logs_enabled is False

    def test_models_in_the_private_subnets(self, wizard, monkeypatch):
        _stub_discovery(monkeypatch, wizard, Vpc())
        left = _answers(monkeypatch, ["", "", "y", "", ""])
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert left == []
        assert net.existing_vpc.models_use_private_subnets
        assert not net.existing_vpc.creates_model_subnets

    def test_two_subnets_own_model_subnets_and_flow_logs(self, wizard, monkeypatch):
        vpc = Vpc()
        vpc.isolated_model_subnets()
        _stub_discovery(monkeypatch, wizard, vpc)
        # No isolated-subnet question is asked unless isolated subnets exist in those AZs.
        _answers(monkeypatch, ["1", "1,2", "y", "1,2", "1", "y"])
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert net.existing_vpc.private_subnet_ids == PRIVATE[:2]
        assert net.existing_vpc.model_subnet_ids == MODEL[:2]
        assert net.flow_logs_enabled

    def test_existing_endpoint_defaults_to_custom_and_skips_it(self, wizard, monkeypatch, capsys):
        vpc = Vpc()
        vpc.endpoint("s3", "Gateway", route_tables=["rtb-private-0"])
        _stub_discovery(monkeypatch, wizard, vpc)
        # VPC, subnets, own model subnets? (no isolated subnets -> not asked), models in
        # the private subnets, endpoints menu default (custom), five per-service
        # defaults, flow logs.
        _answers(monkeypatch, ["", "", "", "", "", "", "", "", "", ""])
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert net.endpoints.s3 is False
        assert net.endpoints.enabled() == [
            "dynamodb",
            "secrets_manager",
            "eventbridge",
            "eventbridge_v2",
        ]
        assert "already has endpoints" in capsys.readouterr().out

    def test_same_az_pick_is_rejected_and_asked_again(self, wizard, monkeypatch):
        vpc = Vpc()
        vpc.facts.subnets[2]["AvailabilityZone"] = "us-east-1a"
        _stub_discovery(monkeypatch, wizard, vpc)
        rows = wizard._discovery().classify(vpc.facts)
        private = [r for r in rows if r["kind"] == "private"]
        same = [i + 1 for i, r in enumerate(private) if r["az"] == "us-east-1a"]
        other = next(i + 1 for i, r in enumerate(private) if r["az"] != "us-east-1a")
        _answers(
            monkeypatch,
            ["1", ",".join(map(str, same)), f"{same[0]},{other}", "", "", ""],
        )
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert len(net.existing_vpc.private_subnet_ids) == 2


class TestFallbacks:
    def test_aws_failure_falls_back_to_typed_ids(self, wizard, monkeypatch):
        def broken():
            raise awscli.AwsCliError("ec2 describe-vpcs", "UnauthorizedOperation", "denied")

        monkeypatch.setattr(wizard, "_discovery", broken)
        _answers(
            monkeypatch,
            ["vpc-bad", VPC_ID, f"{PRIVATE[0]}", f"{PRIVATE[0]},{PRIVATE[1]}", "n", "n", "2", "n"],
        )
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert net.existing_vpc.private_subnet_ids == PRIVATE[:2]
        assert net.endpoints.enabled() == []

    def test_typed_ids_with_models_in_the_private_subnets(self, wizard, monkeypatch):
        def broken():
            raise awscli.AwsCliError("ec2 describe-vpcs", "UnauthorizedOperation", "denied")

        monkeypatch.setattr(wizard, "_discovery", broken)
        _answers(monkeypatch, [VPC_ID, f"{PRIVATE[0]},{PRIVATE[1]}", "n", "y", "1", "n"])
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert net.existing_vpc.models_use_private_subnets

    def test_vpc_without_private_subnets_falls_back(self, wizard, monkeypatch):
        vpc = Vpc()
        for i in range(3):
            vpc.private_routes(i, [])
        _stub_discovery(monkeypatch, wizard, vpc)
        _answers(
            monkeypatch,
            ["1", VPC_ID, f"{PRIVATE[0]},{PRIVATE[1]}", "y", f"{MODEL[0]},{MODEL[1]}", "1", "n"],
        )
        net = _env_yaml(wizard, wizard.collect_network("dev", "us-east-1", None))
        assert net.existing_vpc.model_subnet_ids == MODEL[:2]


class TestRendering:
    def test_no_network_block_without_advanced_networking(self, wizard):
        env = {
            "aws_region": "us-east-1",
            "cognito": {"initial_user": {"first_name": "A", "last_name": "B", "email": "a@x.com"}},
        }
        text = wizard.render_yaml({"dev": env}, "m2v", None, set())
        assert "network:" not in text

    @pytest.mark.parametrize("endpoints", [True, False, {"s3": False, "dynamodb": True}])
    def test_every_endpoints_form_validates(self, wizard, endpoints):
        network = {
            "existing_vpc": {"vpc_id": VPC_ID, "private_subnet_ids": PRIVATE},
            "endpoints": endpoints,
            "flow_logs": False,
        }
        net = _env_yaml(wizard, network)
        if endpoints is True:
            assert len(net.endpoints.enabled()) == 5
        elif endpoints is False:
            assert net.endpoints.enabled() == []
        else:
            assert net.endpoints.s3 is False
