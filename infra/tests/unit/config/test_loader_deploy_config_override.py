"""``ConfigLoader.load_deploy_config`` honours the ``MEDIALAKE_DEPLOY_CONFIG`` override.

The multi-Region synth test points the real app at a generated deploy config
through this variable, so the override has to load the named file, refuse a
missing one loudly, and leave the default path alone when it is unset.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from config.errors import SourceNotFoundError
from config.loader import ConfigLoader
from constants import DeployConfig


def _write_config(path: Path, region: str) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "environments": {
                    "dev": {
                        "aws_region": region,
                        "cognito": {
                            "initial_user": {
                                "first_name": "Test",
                                "last_name": "User",
                                "email": "test@example.com",
                            }
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def test_override_loads_the_named_file(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    _write_config(root / "deploy-config.yaml", "us-east-1")
    override = _write_config(tmp_path / "other.yaml", "eu-west-1")
    monkeypatch.setenv(DeployConfig.PATH_ENV, str(override))

    config = ConfigLoader(root).load_deploy_config()

    assert config.environments["dev"].aws_region == "eu-west-1"


def test_default_path_is_used_when_unset(tmp_path, monkeypatch):
    _write_config(tmp_path / "deploy-config.yaml", "us-west-2")
    monkeypatch.delenv(DeployConfig.PATH_ENV, raising=False)

    config = ConfigLoader(tmp_path).load_deploy_config()

    assert config.environments["dev"].aws_region == "us-west-2"


@pytest.mark.parametrize("value", ["missing.yaml", "/does/not/exist/deploy-config.yaml"])
def test_override_that_names_no_file_raises(tmp_path, monkeypatch, value):
    _write_config(tmp_path / "deploy-config.yaml", "us-east-1")
    monkeypatch.setenv(DeployConfig.PATH_ENV, value)

    with pytest.raises(SourceNotFoundError) as excinfo:
        ConfigLoader(tmp_path).load_deploy_config()

    assert excinfo.value.field_path == DeployConfig.PATH_ENV
