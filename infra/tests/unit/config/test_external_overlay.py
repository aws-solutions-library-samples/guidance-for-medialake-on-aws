"""The external deploy config wins over the local one on every setting."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

import config as config_pkg
from config import ConfigManager
from config.errors import ConfigurationError
from config.external_overlay import ENV_FIELD_TO_MERGED_PATH, apply_external_overlay
from config.models.yaml_models import EnvironmentConfig

INFRA_ROOT = Path(config_pkg.__file__).resolve().parent.parent
USER = {"first_name": "Local", "last_name": "Admin", "email": "local@example.com"}


def _local(**env: object) -> dict:
    base_env: dict = {"aws_region": "us-east-1", "cognito": {"initial_user": dict(USER)}}
    base_env.update(env)
    return {"resource_prefix": "ml2", "environments": {"dev": base_env}}


def _dev(effective: dict) -> dict:
    return effective["environments"]["dev"]


def test_map_names_every_environment_field():
    assert set(ENV_FIELD_TO_MERGED_PATH) == set(EnvironmentConfig.model_fields)


def test_external_beats_local_typed_block():
    local = _local(connector_sync={"intake_reserved_concurrency": 250, "lookup_concurrency": 8})
    ext = {"environments": {"dev": {"connector_sync": {"intake_reserved_concurrency": 9}}}}
    effective, _ = apply_external_overlay(local, ext)
    assert _dev(effective)["connector_sync"] == {
        "intake_reserved_concurrency": 9,
        "lookup_concurrency": 8,
    }


def test_external_beats_local_config_overrides_and_keeps_the_rest():
    local = _local(
        config_overrides={
            "connector_sync": {"intake_reserved_concurrency": 7, "lookup_concurrency": 3}
        }
    )
    ext = {"environments": {"dev": {"connector_sync": {"intake_reserved_concurrency": 9}}}}
    effective, report = apply_external_overlay(local, ext)
    assert _dev(effective)["config_overrides"] == {"connector_sync": {"lookup_concurrency": 3}}
    assert report.pruned == [
        "environments.dev.config_overrides.connector_sync.intake_reserved_concurrency"
    ]


def test_local_override_scalar_at_an_ancestor_is_pruned():
    local = _local(config_overrides={"network": {"endpoints": False}})
    ext = {"environments": {"dev": {"network": {"endpoints": {"s3": False}}}}}
    effective, report = apply_external_overlay(local, ext)
    assert "config_overrides" not in _dev(effective)
    assert report.pruned == ["environments.dev.config_overrides.network.endpoints"]


def test_renamed_section_is_pruned_under_its_merged_name():
    # cloudfront in deploy-config.yaml is cloudfront_edge in the merged config.
    local = _local(config_overrides={"cloudfront_edge": {"waf": {"enabled": True}}})
    ext = {"environments": {"dev": {"cloudfront": {"waf": {"enabled": False}}}}}
    effective, _ = apply_external_overlay(local, ext)
    assert "config_overrides" not in _dev(effective)
    assert _dev(effective)["cloudfront"]["waf"]["enabled"] is False


def test_external_config_overrides_win_too():
    local = _local(config_overrides={"audit": {"cloudwatch_logs_retention_days": 14}})
    ext = {
        "environments": {
            "dev": {"config_overrides": {"audit": {"cloudwatch_logs_retention_days": 90}}}
        }
    }
    effective, _ = apply_external_overlay(local, ext)
    assert _dev(effective)["config_overrides"]["audit"]["cloudwatch_logs_retention_days"] == 90


def test_lists_replace_whole():
    local = _local(tags={"a": "1"}, config_overrides={"batch_gpu": {"instance_types": ["g5"]}})
    ext = {"environments": {"dev": {"config_overrides": {"batch_gpu": {"instance_types": ["g6"]}}}}}
    effective, _ = apply_external_overlay(local, ext)
    assert _dev(effective)["config_overrides"]["batch_gpu"]["instance_types"] == ["g6"]


@pytest.mark.parametrize(
    ("ext", "path"),
    [
        ({"resource_prefix": None}, "resource_prefix"),
        ({"environments": {"dev": {"alarm_email": None}}}, "environments.dev.alarm_email"),
        ({"environments": {"dev": {"tags": {"x": None}}}}, "environments.dev.tags.x"),
    ],
)
def test_null_is_rejected_with_its_path(ext, path):
    with pytest.raises(ConfigurationError) as info:
        apply_external_overlay(_local(), ext)
    assert path in str(info.value)


def test_new_environment_is_rejected():
    ext = {"environments": {"prod": {"aws_region": "us-west-2"}}}
    with pytest.raises(ConfigurationError, match="prod"):
        apply_external_overlay(_local(), ext)


def test_top_level_only_external_is_allowed():
    effective, _ = apply_external_overlay(_local(), {"tags": {"team": "media"}})
    assert _dev(effective)["tags"] == {"team": "media"}


def test_external_top_level_prefix_and_tags_beat_local_environment_values():
    local = _local(resource_prefix="mlenv", tags={"team": "local", "keep": "yes"})
    ext = {"resource_prefix": "ext", "tags": {"team": "s3"}}
    effective, _ = apply_external_overlay(local, ext)
    assert _dev(effective)["resource_prefix"] == "ext"
    assert _dev(effective)["tags"] == {"team": "s3", "keep": "yes"}


def test_external_environment_prefix_beats_its_own_top_level():
    ext = {"resource_prefix": "top", "environments": {"dev": {"resource_prefix": "envp"}}}
    effective, _ = apply_external_overlay(_local(), ext)
    assert _dev(effective)["resource_prefix"] == "envp"


@pytest.mark.parametrize("side", ["local", "external"])
def test_prefix_in_config_overrides_is_folded_into_the_environment(side):
    holder = {"config_overrides": {"deployment": {"resource_prefix": "fold"}}}
    local = _local(**holder) if side == "local" else _local()
    ext = {"environments": {"dev": copy.deepcopy(holder)}} if side == "external" else {}
    effective, _ = apply_external_overlay(local, ext)
    assert _dev(effective)["resource_prefix"] == "fold"
    assert "config_overrides" not in _dev(effective)


def test_external_region_and_account_win():
    ext = {"environments": {"dev": {"aws_region": "eu-west-1", "account_id": "111122223333"}}}
    effective, _ = apply_external_overlay(_local(), ext)
    assert _dev(effective)["aws_region"] == "eu-west-1"
    assert _dev(effective)["account_id"] == "111122223333"


def test_initial_user_falls_back_per_field():
    ext = {"environments": {"dev": {"cognito": {"initial_user": {"email": "s3@example.com"}}}}}
    effective, _ = apply_external_overlay(_local(), ext)
    assert _dev(effective)["cognito"]["initial_user"] == {**USER, "email": "s3@example.com"}


def test_initial_user_from_external_only():
    local = _local()
    del local["environments"]["dev"]["cognito"]
    ext = {"environments": {"dev": {"cognito": {"initial_user": dict(USER)}}}}
    effective, _ = apply_external_overlay(local, ext)
    assert _dev(effective)["cognito"]["initial_user"] == USER


def test_initial_user_missing_in_both_stops():
    local = _local()
    local["environments"]["dev"]["cognito"]["initial_user"] = {"email": "a@example.com"}
    with pytest.raises(ConfigurationError, match="first_name, last_name"):
        apply_external_overlay(local, {})


def test_report_lists_paths_not_values():
    ext = {"environments": {"dev": {"alarm_email": "secret-ops@example.com"}}}
    _, report = apply_external_overlay(_local(), ext)
    assert report.changed == ["environments.dev.alarm_email"]
    assert "secret-ops" not in repr(report)


def test_inputs_are_not_mutated():
    local = _local(config_overrides={"connector_sync": {"intake_reserved_concurrency": 7}})
    ext = {"environments": {"dev": {"connector_sync": {"intake_reserved_concurrency": 9}}}}
    before = (copy.deepcopy(local), copy.deepcopy(ext))
    apply_external_overlay(local, ext)
    assert (local, ext) == before


def test_effective_file_wins_through_the_real_config_manager(tmp_path, monkeypatch):
    """End to end: the CDK app's own precedence sees the external values."""
    local = _local(
        connector_sync={"intake_reserved_concurrency": 250},
        config_overrides={
            "connector_sync": {"intake_reserved_concurrency": 7},
            "deployment": {"resource_prefix": "zzz"},
        },
    )
    ext = {
        "resource_prefix": "ext",
        "environments": {"dev": {"connector_sync": {"intake_reserved_concurrency": 9}}},
    }
    effective, _ = apply_external_overlay(local, ext)
    path = tmp_path / "deploy-config.yaml"
    path.write_text(yaml.safe_dump(effective), encoding="utf-8")
    monkeypatch.setenv("MEDIALAKE_DEPLOY_CONFIG", str(path))

    merged = ConfigManager(INFRA_ROOT).get_config("dev")
    assert merged.connector_sync.intake_reserved_concurrency == 9
    assert merged.deployment.resource_prefix == "ext"
