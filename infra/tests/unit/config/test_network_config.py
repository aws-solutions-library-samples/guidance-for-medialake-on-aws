"""``network`` in deploy-config.yaml: deploying into an existing VPC.

Existing-VPC design. These pin the shape rules that
need no AWS access; account checks live in ``network_lookup/checks.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError as PydanticValidationError

from config.config_manager import ConfigManager
from config.models.network_models import (
    ENDPOINT_SERVICES,
    EXTRA_ENDPOINT_SERVICES,
    EndpointsConfig,
    NetworkConfig,
)
from config.models.yaml_models import DeploymentConfigYAML
from constants import Regions, VpcEndpoints
from tests.unit.config.test_config_manager import create_deploy_config

INFRA = Path(__file__).resolve().parents[3]

VPC = "vpc-0123456789abcdef0"
P = ["subnet-0aaaaaaaaaaaaaaa1", "subnet-0aaaaaaaaaaaaaaa2", "subnet-0aaaaaaaaaaaaaaa3"]
M = ["subnet-0bbbbbbbbbbbbbbb1", "subnet-0bbbbbbbbbbbbbbb2", "subnet-0bbbbbbbbbbbbbbb3"]


def _net(**kw) -> NetworkConfig:
    return NetworkConfig.model_validate(kw)


def _existing(**kw) -> dict:
    return {"vpc_id": VPC, "private_subnet_ids": P, **kw}


class TestDefault:
    def test_omitted_network_means_a_created_vpc(self):
        net = NetworkConfig()
        assert not net.uses_existing_vpc
        assert net.subnet_count == 3
        assert net.flow_logs_enabled
        assert net.endpoints.enabled() == list(ENDPOINT_SERVICES)

    def test_environment_defaults_to_no_existing_vpc(self):
        parsed = DeploymentConfigYAML.model_validate(create_deploy_config("dev"))
        assert not parsed.environments["dev"].network.uses_existing_vpc

    @pytest.mark.parametrize("key", ["endpoints", "flow_logs"])
    def test_endpoints_and_flow_logs_need_an_existing_vpc(self, key):
        with pytest.raises(PydanticValidationError, match="only apply with network.existing_vpc"):
            _net(**{key: False})


class TestExistingVpc:
    def test_three_private_subnets_created_model_subnets(self):
        net = _net(existing_vpc=_existing())
        assert net.uses_existing_vpc
        assert net.subnet_count == 3
        assert net.existing_vpc.creates_model_subnets
        assert net.existing_vpc.model_subnet_mask == 24
        assert net.flow_logs_enabled is False

    def test_two_subnets_with_supplied_model_subnets(self):
        net = _net(existing_vpc=_existing(private_subnet_ids=P[:2], model_subnet_ids=M[:2]))
        assert net.subnet_count == 2
        assert not net.existing_vpc.creates_model_subnets

    def test_flow_logs_opt_in(self):
        assert _net(existing_vpc=_existing(), flow_logs=True).flow_logs_enabled

    @pytest.mark.parametrize("count", [1, 4])
    def test_private_subnet_count_must_be_two_or_three(self, count):
        ids = [f"subnet-0ccccccccccccccc{i}" for i in range(count)]
        with pytest.raises(PydanticValidationError, match="needs 2 or 3 subnets"):
            _net(existing_vpc=_existing(private_subnet_ids=ids))

    def test_model_subnets_must_match_private_count(self):
        with pytest.raises(PydanticValidationError, match="one subnet per private subnet AZ"):
            _net(existing_vpc=_existing(model_subnet_ids=M[:2]))

    @pytest.mark.parametrize(
        ("field", "value"),
        [("vpc_id", "vpc-xyz"), ("vpc_id", "subnet-0123456789abcdef0")],
    )
    def test_bad_vpc_id(self, field, value):
        with pytest.raises(PydanticValidationError, match="vpc_id must look like"):
            _net(existing_vpc=_existing(**{field: value}))

    def test_bad_subnet_id(self):
        with pytest.raises(PydanticValidationError, match="not subnet ids"):
            _net(existing_vpc=_existing(private_subnet_ids=[P[0], "sn-123"]))

    def test_duplicate_subnet(self):
        with pytest.raises(PydanticValidationError, match="twice"):
            _net(existing_vpc=_existing(private_subnet_ids=[P[0], P[0]]))

    def test_subnet_in_both_lists(self):
        with pytest.raises(PydanticValidationError, match="both a private and a model"):
            _net(existing_vpc=_existing(model_subnet_ids=[P[0], M[1], M[2]]))

    def test_unknown_key_rejected(self):
        with pytest.raises(PydanticValidationError):
            _net(existing_vpc=_existing(public_subnet_ids=P))


class TestModelSubnetCidrs:
    def test_accepted_one_per_private_subnet(self):
        cidrs = ["10.60.100.0/24", "10.60.101.0/24", "10.60.102.0/24"]
        net = _net(existing_vpc=_existing(model_subnet_cidrs=cidrs))
        assert net.existing_vpc.model_subnet_cidrs == cidrs

    def test_rejected_with_supplied_model_subnets(self):
        with pytest.raises(PydanticValidationError, match="only used when Media Lake creates"):
            _net(existing_vpc=_existing(model_subnet_ids=M, model_subnet_cidrs=["10.0.1.0/24"] * 3))

    def test_count_must_match(self):
        with pytest.raises(PydanticValidationError, match="one CIDR per private subnet"):
            _net(existing_vpc=_existing(model_subnet_cidrs=["10.60.100.0/24"]))

    def test_overlap_rejected(self):
        with pytest.raises(PydanticValidationError, match="overlap"):
            _net(
                existing_vpc=_existing(
                    model_subnet_cidrs=["10.60.100.0/24", "10.60.100.128/25", "10.60.102.0/24"]
                )
            )

    @pytest.mark.parametrize("bad", ["10.60.100.1/24", "not-a-cidr", "10.0.0.0/29"])
    def test_invalid_cidr(self, bad):
        with pytest.raises(PydanticValidationError, match="model_subnet_cidrs"):
            _net(
                existing_vpc=_existing(model_subnet_cidrs=[bad, "10.60.101.0/24", "10.60.102.0/24"])
            )

    @pytest.mark.parametrize("mask", [23, 29])
    def test_mask_bounds(self, mask):
        with pytest.raises(PydanticValidationError):
            _net(existing_vpc=_existing(model_subnet_mask=mask))

    def test_smallest_mask_is_28(self):
        existing = _net(existing_vpc=_existing(model_subnet_mask=28)).existing_vpc
        assert existing.model_subnet_mask == 28


class TestModelsUsePrivateSubnets:
    def test_off_by_default(self):
        assert not _net(existing_vpc=_existing()).existing_vpc.models_use_private_subnets

    def test_on_creates_no_model_subnets(self):
        existing = _net(existing_vpc=_existing(models_use_private_subnets=True)).existing_vpc
        assert existing.models_use_private_subnets
        assert not existing.creates_model_subnets

    @pytest.mark.parametrize(
        "extra",
        [
            {"model_subnet_ids": M},
            {"model_subnet_cidrs": ["10.60.100.0/24", "10.60.101.0/24", "10.60.102.0/24"]},
            {"model_subnet_mask": 24},
        ],
    )
    def test_model_subnet_settings_are_rejected_beside_it(self, extra):
        with pytest.raises(PydanticValidationError, match="models_use_private_subnets"):
            _net(existing_vpc=_existing(models_use_private_subnets=True, **extra))


class TestEndpoints:
    def test_true_is_every_endpoint(self):
        assert EndpointsConfig.model_validate(True).enabled() == list(ENDPOINT_SERVICES)

    def test_false_is_none(self):
        assert EndpointsConfig.model_validate(False).enabled() == []

    def test_mapping_left_out_service_is_created(self):
        cfg = EndpointsConfig.model_validate({"s3": False})
        assert cfg.enabled() == [s for s in ENDPOINT_SERVICES if s != "s3"]

    def test_three_forms_normalize_to_the_same_map(self):
        full = dict.fromkeys(ENDPOINT_SERVICES, True)
        assert (
            EndpointsConfig.model_validate(True)
            == EndpointsConfig.model_validate(full)
            == EndpointsConfig.model_validate({})
        )

    def test_unknown_service_rejected(self):
        with pytest.raises(PydanticValidationError, match="unknown service"):
            EndpointsConfig.model_validate({"kafka": True})

    def test_through_network_config(self):
        net = _net(existing_vpc=_existing(), endpoints={"s3": False, "dynamodb": False})
        assert net.endpoints.enabled() == ["secrets_manager", "eventbridge", "eventbridge_v2"]


class TestAdditionalEndpoints:
    """The additional interface endpoints: off by default, ``all`` or one by one."""

    def test_table_is_the_constants_table(self):
        assert list(EXTRA_ENDPOINT_SERVICES) == list(VpcEndpoints.EXTRA)
        assert not set(EXTRA_ENDPOINT_SERVICES) & set(ENDPOINT_SERVICES)

    @pytest.mark.parametrize("value", [True, False, {}, {"s3": False}])
    def test_off_by_default_in_every_existing_form(self, value):
        assert EndpointsConfig.model_validate(value).enabled_extra() == []

    @pytest.mark.parametrize("value", ["all", "ALL", {"all": True}])
    def test_all_turns_every_one_on_and_keeps_the_standard_ones(self, value):
        cfg = EndpointsConfig.model_validate(value)
        assert cfg.enabled_extra() == list(EXTRA_ENDPOINT_SERVICES)
        assert cfg.enabled() == list(ENDPOINT_SERVICES)

    def test_all_with_overrides(self):
        cfg = EndpointsConfig.model_validate({"all": True, "cost_explorer": False, "s3": False})
        assert cfg.enabled_extra() == [s for s in EXTRA_ENDPOINT_SERVICES if s != "cost_explorer"]
        assert "s3" not in cfg.enabled()

    def test_chosen_one_by_one(self):
        cfg = EndpointsConfig.model_validate({"kms": True, "sqs": True, "sts": False})
        assert cfg.enabled_extra() == ["sqs", "kms"]  # table order
        assert cfg.enabled() == list(ENDPOINT_SERVICES)

    def test_value_must_be_a_bool(self):
        with pytest.raises(PydanticValidationError, match="must be true or false"):
            EndpointsConfig.model_validate({"sqs": "yes"})

    @pytest.mark.parametrize("value", ["all", {"all": True, "ecs": False}, {"sqs": True}])
    def test_allowed_in_a_created_vpc(self, value):
        net = _net(endpoints=value)
        assert not net.uses_existing_vpc
        assert net.endpoints.enabled_extra()

    @pytest.mark.parametrize("value", [True, False, {"s3": False, "sqs": True}])
    def test_a_created_vpc_cannot_configure_the_standard_endpoints(self, value):
        with pytest.raises(PydanticValidationError, match="only apply with network.existing_vpc"):
            _net(endpoints=value)

    def test_in_an_existing_vpc_beside_the_standard_ones(self):
        net = _net(existing_vpc=_existing(), endpoints={"s3": False, "all": True, "kms": False})
        assert "s3" not in net.endpoints.enabled()
        assert "kms" not in net.endpoints.enabled_extra()
        assert "sqs" in net.endpoints.enabled_extra()

    def test_survives_the_merge_round_trip(self):
        net = _net(endpoints={"all": True, "ecs": False})
        again = NetworkConfig.model_validate(net.model_dump(exclude_unset=True))
        assert again.endpoints.enabled_extra() == net.endpoints.enabled_extra()


class TestEndpointRegions:
    """``VpcEndpoints``: where each additional endpoint service is offered."""

    def test_every_gap_names_a_known_key_and_a_deployable_region(self):
        for table in (VpcEndpoints.NOT_OFFERED, VpcEndpoints.ONLY_IN):
            assert set(table) <= set(VpcEndpoints.EXTRA)
            for regions in table.values():
                assert set(regions) <= set(Regions.DEPLOYABLE)

    def test_offered_follows_the_tables(self):
        assert VpcEndpoints.offered("sqs", "eu-west-1")
        assert not VpcEndpoints.offered("rekognition", "eu-west-3")
        assert VpcEndpoints.offered("cost_explorer", "us-east-1")
        assert not VpcEndpoints.offered("cost_explorer", "eu-west-1")

    def test_an_unknown_region_or_a_token_offers_nothing(self):
        assert not VpcEndpoints.offered("sqs", "xx-nowhere-1")
        assert not VpcEndpoints.offered("sqs", "${Token[AWS.Region.4]}")

    def test_split_by_offer_keeps_table_order(self):
        offered, skipped = VpcEndpoints.split_by_offer(
            ["rekognition", "kms", "sqs", "cost_explorer"], "eu-west-3"
        )
        assert offered == ["sqs", "kms"]
        assert skipped == ["rekognition", "cost_explorer"]

    def test_no_endpoint_that_would_break_the_platform(self):
        # execute-api: private DNS stops calls to the public REST API. cognito-idp:
        # does not serve a user pool that has a domain.
        assert not {"execute-api", "cognito-idp"} & set(VpcEndpoints.EXTRA.values())


class TestMergedConfig:
    def _write(self, tmp_path: Path, network: dict, opensearch_az: int | None = None) -> Path:
        data = create_deploy_config("dev")
        data["environments"]["dev"]["network"] = network
        (tmp_path / "deploy-config.yaml").write_text(yaml.dump(data), encoding="utf-8")
        base = INFRA / "base-config.json"
        text = base.read_text()
        if opensearch_az is not None:
            import json

            cfg = json.loads(text)
            os_cfg = cfg["infrastructure"]["opensearch"]
            os_cfg["availability_zone_count"] = opensearch_az
            os_cfg["data_node_count"] = 6
            text = json.dumps(cfg)
        (tmp_path / "base-config.json").write_text(text, encoding="utf-8")
        return tmp_path

    def test_network_reaches_the_merged_config(self, tmp_path: Path):
        root = self._write(tmp_path, {"existing_vpc": _existing(), "endpoints": {"s3": False}})
        merged = ConfigManager(root).get_config("dev")
        assert merged.network.existing_vpc.vpc_id == VPC
        assert merged.network.endpoints.s3 is False

    def test_default_merged_config_has_a_created_vpc(self, tmp_path: Path):
        data = create_deploy_config("dev")
        (tmp_path / "deploy-config.yaml").write_text(yaml.dump(data), encoding="utf-8")
        (tmp_path / "base-config.json").write_text(
            (INFRA / "base-config.json").read_text(), encoding="utf-8"
        )
        assert not ConfigManager(tmp_path).get_config("dev").network.uses_existing_vpc

    def test_opensearch_zones_cannot_exceed_private_subnets(self, tmp_path: Path):
        root = self._write(
            tmp_path, {"existing_vpc": _existing(private_subnet_ids=P[:2])}, opensearch_az=3
        )
        with pytest.raises(Exception, match="availability_zone_count"):
            ConfigManager(root).get_config("dev")
