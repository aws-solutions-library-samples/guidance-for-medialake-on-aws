"""Neptune Serverless sizing from deploy-config.yaml (``environments.<env>.neptune``).

An environment picks a named profile (``dev`` or ``production``) and may override single
fields, or uses ``custom`` and states every field. What has to hold:

* an omitted block resolves to the cheap ``dev`` shape, never to an HA cluster nobody
  asked to pay for;
* ``production`` is HA (a reader) and protected against deletion;
* an override changes only the field it names;
* ``custom`` refuses to guess a missing field;
* Neptune's own limits fail at config load rather than at deploy time;
* the block survives the ConfigManager merge into ``MergedConfig``.

"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from config.config_manager import ConfigManager
from config.models.yaml_models import EnvironmentConfig, NeptuneConfig
from constants import NeptuneServerlessProfiles as Profiles

_COGNITO = {"initial_user": {"first_name": "A", "last_name": "B", "email": "a@example.com"}}

_CUSTOM = {
    "profile": "custom",
    "min_capacity_ncu": 2.0,
    "max_capacity_ncu": 16.0,
    "reader_count": 2,
    "backup_retention_days": 7,
    "deletion_protection": True,
    "route_reads_to_readers": True,
}


class TestProfiles:
    def test_an_omitted_block_is_the_dev_profile(self):
        env = EnvironmentConfig(aws_region="us-east-1", cognito=_COGNITO)
        assert env.neptune.profile == "dev"
        assert env.neptune.resolve() == Profiles.BY_NAME["dev"]

    def test_dev_is_writer_only_and_unprotected(self):
        sizing = NeptuneConfig(profile="dev").resolve()
        assert sizing.reader_count == 0
        assert sizing.route_reads_to_readers is False
        assert sizing.deletion_protection is False
        assert sizing.min_capacity_ncu == Profiles.MIN_CAPACITY_FLOOR_NCU

    def test_production_is_ha_and_protected(self):
        sizing = NeptuneConfig(profile="production").resolve()
        assert sizing.reader_count >= 1
        assert sizing.route_reads_to_readers is True
        assert sizing.deletion_protection is True
        assert sizing.backup_retention_days >= 7

    def test_an_unknown_profile_is_rejected(self):
        with pytest.raises(ValidationError, match="not one of"):
            NeptuneConfig(profile="staging")


class TestOverrides:
    def test_an_override_changes_only_the_field_it_names(self):
        sizing = NeptuneConfig(profile="production", max_capacity_ncu=32).resolve()
        expected = Profiles.BY_NAME["production"]
        assert sizing.max_capacity_ncu == 32.0
        assert sizing.min_capacity_ncu == expected.min_capacity_ncu
        assert sizing.reader_count == expected.reader_count
        assert sizing.deletion_protection == expected.deletion_protection

    def test_an_explicit_false_overrides_a_true_profile_value(self):
        """``False`` is a value, not "unset": it must not fall back to the profile."""
        sizing = NeptuneConfig(profile="production", deletion_protection=False).resolve()
        assert sizing.deletion_protection is False

    def test_an_override_that_breaks_the_profile_is_caught_at_load(self):
        # dev's ceiling is 8 NCU, so a 16 NCU floor cannot resolve.
        with pytest.raises(ValidationError, match="must not exceed"):
            NeptuneConfig(profile="dev", min_capacity_ncu=16)

    def test_removing_production_readers_requires_unrouting_reads(self):
        with pytest.raises(ValidationError, match="route_reads_to_readers"):
            NeptuneConfig(profile="production", reader_count=0)
        sizing = NeptuneConfig(
            profile="production", reader_count=0, route_reads_to_readers=False
        ).resolve()
        assert sizing.reader_count == 0


class TestCustom:
    def test_custom_with_every_field_resolves_to_exactly_those_values(self):
        sizing = NeptuneConfig(**_CUSTOM).resolve()
        assert sizing.min_capacity_ncu == 2.0
        assert sizing.max_capacity_ncu == 16.0
        assert sizing.reader_count == 2
        assert sizing.backup_retention_days == 7

    @pytest.mark.parametrize("missing", ["min_capacity_ncu", "reader_count", "deletion_protection"])
    def test_custom_refuses_a_missing_field(self, missing):
        fields = {k: v for k, v in _CUSTOM.items() if k != missing}
        with pytest.raises(ValidationError, match=missing):
            NeptuneConfig(**fields)


class TestServiceLimits:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("min_capacity_ncu", 0.5),  # floor is 1.0
            ("min_capacity_ncu", 129),
            ("max_capacity_ncu", 2.0),  # a maximum below 2.5 is not allowed
            ("max_capacity_ncu", 256),
            ("reader_count", 16),
            ("reader_count", -1),
            ("backup_retention_days", 0),
            ("backup_retention_days", 36),
        ],
    )
    def test_out_of_range_values_are_rejected(self, field, value):
        with pytest.raises(ValidationError):
            NeptuneConfig(profile="production", **{field: value})

    def test_capacity_must_be_in_half_ncu_steps(self):
        with pytest.raises(ValidationError, match="multiple of 0.5"):
            NeptuneConfig(profile="production", max_capacity_ncu=10.25)
        assert NeptuneConfig(profile="production", max_capacity_ncu=10.5).resolve()

    @pytest.mark.parametrize("version", ["1.4", "latest", "1.4.8.1 ", "v1.4.8.1"])
    def test_engine_version_must_be_a_full_release_number(self, version):
        """The parameter group family is derived from it, so a malformed value fails here."""
        with pytest.raises(ValidationError):
            NeptuneConfig(profile="dev", engine_version=version)

    def test_unknown_keys_are_rejected(self):
        with pytest.raises(ValidationError):
            NeptuneConfig(profile="dev", min_ncu=1)


class TestMergedConfig:
    """The block must reach ``MergedConfig`` unchanged through the ConfigManager merge."""

    @staticmethod
    def _manager(tmp: Path, neptune: dict | None) -> ConfigManager:
        env: dict = {"aws_region": "us-east-1", "cognito": _COGNITO}
        if neptune is not None:
            env["neptune"] = neptune
        (tmp / "deploy-config.yaml").write_text(
            yaml.dump({"environments": {"dev": env}}), encoding="utf-8"
        )
        (tmp / "base-config.json").write_text(json.dumps({}), encoding="utf-8")
        return ConfigManager(tmp)

    def test_an_environment_without_the_block_merges_to_dev(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._manager(Path(tmp), None).get_config("dev")
        assert config.neptune.resolve() == Profiles.BY_NAME["dev"]

    def test_profile_and_overrides_survive_the_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._manager(
                Path(tmp), {"profile": "production", "max_capacity_ncu": 24}
            ).get_config("dev")
        sizing = config.neptune.resolve()
        assert config.neptune.profile == "production"
        assert sizing.max_capacity_ncu == 24.0
        assert sizing.reader_count == Profiles.BY_NAME["production"].reader_count
