"""Operator resource tags from deploy-config.yaml.

Tags were only settable in the committed ``infra/config/environments/<env>/config.json``,
so a deployer could not label their own deployment without editing a shared file (the
a test deployment validation deploy carried another deployment's ``media_lake_deploy_purpose``).
``deploy-config.yaml`` now accepts a top-level and a per-environment ``tags`` block,
merged per key over the committed tags.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError as PydanticValidationError

from config.config_manager import ConfigManager
from config.models.yaml_models import DeploymentConfigYAML, EnvironmentConfig
from tests.unit.config.test_config_manager import create_deploy_config


def _env(**extra) -> dict:
    env = create_deploy_config("dev")["environments"]["dev"]
    env.update(extra)
    return env


def _manager(tmp_path: Path, deploy: dict, committed_tags: dict | None = None) -> ConfigManager:
    (tmp_path / "deploy-config.yaml").write_text(yaml.dump(deploy), encoding="utf-8")
    # Code defaults supply every other section; only the layer under test is written.
    base: dict = {}
    if committed_tags is not None:
        base["tags"] = committed_tags
    (tmp_path / "base-config.json").write_text(json.dumps(base), encoding="utf-8")
    return ConfigManager(tmp_path)


class TestValidation:
    def test_tags_are_optional(self):
        assert EnvironmentConfig.model_validate(_env()).tags is None

    def test_accepts_aws_tag_characters(self):
        tags = {"cost_center": "1234", "owner": "media team", "path": "a/b:c=d+e@f.g-h"}
        assert EnvironmentConfig.model_validate(_env(tags=tags)).tags == tags

    @pytest.mark.parametrize(
        ("tags", "message"),
        [
            ({"aws:owner": "x"}, "reserved 'aws:' prefix"),
            ({"media_lake_env": "prod"}, "set by the platform"),
            ({"media_lake_resource_prefix": "x"}, "set by the platform"),
            ({"k" * 129: "x"}, "1-128 characters"),
            ({"k": "v" * 257}, "at most 256"),
            ({"bad*key": "x"}, "may contain only"),
            ({"k": 5}, "valid string"),
            ({f"k{i}": "v" for i in range(41)}, "at most 40"),
        ],
    )
    def test_rejects_invalid_tags(self, tags, message):
        with pytest.raises(PydanticValidationError, match=message):
            EnvironmentConfig.model_validate(_env(tags=tags))

    def test_top_level_tags_are_validated_too(self):
        deploy = create_deploy_config("dev")
        deploy["tags"] = {"media_lake_env": "prod"}
        with pytest.raises(PydanticValidationError, match="set by the platform"):
            DeploymentConfigYAML.model_validate(deploy)


class TestMerge:
    def test_without_deploy_config_tags_the_committed_tags_apply(self, tmp_path):
        manager = _manager(tmp_path, create_deploy_config("dev"), {"team": "media"})
        assert manager.get_config("dev").tags == {"team": "media"}

    def test_precedence_is_committed_then_top_level_then_environment(self, tmp_path):
        deploy = create_deploy_config("dev")
        deploy["tags"] = {"purpose": "global", "project": "media-lake"}
        deploy["environments"]["dev"]["tags"] = {
            "purpose": "refactor-neptune-validation",
            "branch": "refactor/neptune",
        }
        manager = _manager(tmp_path, deploy, {"purpose": "committed", "team": "media"})
        assert manager.get_config("dev").tags == {
            "team": "media",
            "project": "media-lake",
            "purpose": "refactor-neptune-validation",
            "branch": "refactor/neptune",
        }

    def test_no_tags_anywhere_is_empty(self, tmp_path):
        manager = _manager(tmp_path, create_deploy_config("dev"))
        assert manager.get_config("dev").tags == {}
