"""Tests for the ``models.runtime`` configuration block (runtime-models task 1.1b).

The block feeds ``ModelRuntimeStack``: ``experimental_drivers`` decides whether the home
location lists ``sagemaker-async`` and what the deploy worker may install, and
``home_location.residency`` is written into ``LOCATION#home``. Production is NOT refused
here — the stack drops the list there, because one config file may serve both.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from config.defaults import MODEL_RUNTIME_DEFAULTS, get_code_defaults
from config.models.merged_models import MergedConfig, ModelRuntimeConfig, ModelsConfig

_INFRA = Path(__file__).resolve().parents[3]


class TestDefaults:
    def test_no_experimental_driver_and_no_residency_claim(self):
        cfg = ModelRuntimeConfig()
        assert cfg.experimental_drivers == []
        assert cfg.home_location.residency.jurisdictions == []
        assert cfg.home_location.residency.tags == []

    def test_defaults_dict_and_model_agree(self):
        assert ModelRuntimeConfig(**MODEL_RUNTIME_DEFAULTS).model_dump() == MODEL_RUNTIME_DEFAULTS

    def test_code_defaults_carry_the_group(self):
        defaults = get_code_defaults()
        assert ModelsConfig(**defaults["models"]) == ModelsConfig()
        # Deep-copied: one environment's override must not mutate the next one's defaults.
        defaults["models"]["runtime"]["experimental_drivers"].append("x")
        assert get_code_defaults()["models"]["runtime"]["experimental_drivers"] == []

    def test_merged_config_defaults_the_group(self):
        assert "models" in MergedConfig.model_fields
        assert MergedConfig.model_fields["models"].default_factory() == ModelsConfig()


class TestOverride:
    def test_experimental_driver_and_residency(self):
        cfg = ModelsConfig(
            runtime={
                "experimental_drivers": ["sagemaker-async"],
                "home_location": {"residency": {"jurisdictions": ["eu"], "tags": ["gdpr"]}},
            }
        ).runtime
        assert cfg.experimental_drivers == ["sagemaker-async"]
        assert cfg.home_location.residency.jurisdictions == ["eu"]
        assert cfg.home_location.residency.tags == ["gdpr"]

    def test_dev_environment_flags_no_driver(self):
        # Both home drivers are accepted and need no flag.
        data = json.loads((_INFRA / "config/environments/dev/config.json").read_text())
        runtime = data.get("models", {}).get("runtime", {})
        assert not runtime.get("experimental_drivers")

    def test_prod_environment_lists_no_experimental_driver(self):
        data = json.loads((_INFRA / "config/environments/prod/config.json").read_text())
        runtime = data.get("models", {}).get("runtime", {})
        assert not runtime.get("experimental_drivers")


class TestValidation:
    def test_duplicate_driver_is_refused(self):
        with pytest.raises(ValidationError, match="duplicate"):
            ModelRuntimeConfig(experimental_drivers=["sagemaker-async", "sagemaker-async"])

    @pytest.mark.parametrize("bad", ["", " sagemaker-async", "SageMaker-Async", "a_b", "-a"])
    def test_non_slug_driver_is_refused(self, bad):
        with pytest.raises(ValidationError, match="driver ids"):
            ModelRuntimeConfig(experimental_drivers=[bad])

    def test_duplicate_residency_label_is_refused(self):
        with pytest.raises(ValidationError, match="duplicate"):
            ModelRuntimeConfig(home_location={"residency": {"jurisdictions": ["eu", "eu"]}})

    @pytest.mark.parametrize("bad", ["", " eu"])
    def test_empty_or_padded_residency_label_is_refused(self, bad):
        with pytest.raises(ValidationError, match="non-empty"):
            ModelRuntimeConfig(home_location={"residency": {"tags": [bad]}})

    def test_unknown_keys_are_refused(self):
        with pytest.raises(ValidationError):
            ModelsConfig(runtime={"experimental_driver": ["sagemaker-async"]})
        with pytest.raises(ValidationError):
            ModelsConfig(other={})


def test_location_accounts_are_twelve_digits_and_unique():
    """``models.runtime.locations``."""
    import pytest
    from pydantic import ValidationError

    from config.models.merged_models import ModelRuntimeLocations

    assert ModelRuntimeLocations(accounts=["777788889999"]).accounts == ["777788889999"]
    for bad in (["12345"], ["777788889999", "777788889999"]):
        with pytest.raises(ValidationError):
            ModelRuntimeLocations(accounts=bad)
    with pytest.raises(ValidationError):
        ModelRuntimeLocations(organization_id="not-an-org")
    assert ModelRuntimeLocations(organization_id="o-abcdefghij").organization_id == "o-abcdefghij"
