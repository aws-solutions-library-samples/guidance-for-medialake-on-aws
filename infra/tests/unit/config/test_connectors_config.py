"""The ``connectors`` deploy-config block: account-level switches for connector types.

``outbound_identity_federation`` (default off) turns on AWS IAM outbound identity federation
for the account, for connector types that sign in to the customer's cloud with an AWS-issued
token.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import MergedConfig
from config.models.yaml_models import ConnectorsConfig


def test_the_switch_is_off_by_default() -> None:
    cfg = ConnectorsConfig()

    assert cfg.outbound_identity_federation is False
    assert MergedConfig.model_fields["connectors"].default_factory() == cfg


def test_it_can_be_turned_on() -> None:
    assert ConnectorsConfig(outbound_identity_federation=True).outbound_identity_federation


def _merged(tmp_path, block: dict | None):
    import yaml

    from config.config_manager import ConfigManager
    from tests.unit.config.test_config_manager import create_deploy_config

    deploy_config = create_deploy_config("dev")
    if block is not None:
        deploy_config["environments"]["dev"]["connectors"] = block
    (tmp_path / "deploy-config.yaml").write_text(yaml.dump(deploy_config), encoding="utf-8")
    return ConfigManager(tmp_path).get_config("dev")


def test_the_deploy_config_block_reaches_the_merged_config(tmp_path) -> None:
    config = _merged(tmp_path, {"outbound_identity_federation": True})

    assert config.connectors.outbound_identity_federation is True


def test_a_deploy_config_without_the_block_leaves_it_off(tmp_path) -> None:
    assert _merged(tmp_path, None).connectors.outbound_identity_federation is False


def test_an_unknown_key_in_the_deploy_config_block_fails_the_load(tmp_path) -> None:
    with pytest.raises(Exception, match="outbound_identity_federaton|extra"):
        _merged(tmp_path, {"outbound_identity_federaton": True})


def test_an_unknown_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        ConnectorsConfig(outbound_identity_federaton=True)  # type: ignore[call-arg]


def test_a_value_that_is_not_a_boolean_is_refused() -> None:
    with pytest.raises(ValidationError):
        ConnectorsConfig(outbound_identity_federation="sometimes")  # type: ignore[arg-type]
