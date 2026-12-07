"""``deployment_options.use_cli_credentials`` in deploy-config.yaml.

v1 offered the same switch (``deployment_options.use_cli_credentials`` in config.json):
some organizations block the CDK bootstrap roles, so the stacks must deploy with the
caller's own credentials through ``CliCredentialsStackSynthesizer``.
"""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
import pytest
import yaml
from pydantic import ValidationError as PydanticValidationError

from config.config_manager import ConfigManager
from config.models.yaml_models import DeploymentConfigYAML, DeploymentOptionsConfig
from synthesizer import build_stack_synthesizer, describe
from tests.unit.config.test_config_manager import create_deploy_config

INFRA = Path(__file__).resolve().parents[3]


def _config(**top) -> dict:
    data = create_deploy_config("dev")
    data.update(top)
    return data


class TestSchema:
    def test_defaults_to_bootstrap_roles(self):
        parsed = DeploymentConfigYAML.model_validate(_config())
        assert parsed.deployment_options.use_cli_credentials is False

    def test_accepts_cli_credentials(self):
        parsed = DeploymentConfigYAML.model_validate(
            _config(deployment_options={"use_cli_credentials": True})
        )
        assert parsed.deployment_options.use_cli_credentials is True

    def test_rejects_unknown_keys(self):
        with pytest.raises(PydanticValidationError):
            DeploymentConfigYAML.model_validate(
                _config(deployment_options={"use_cli_credential": True})
            )

    def test_is_not_a_per_environment_setting(self):
        data = create_deploy_config("dev")
        data["environments"]["dev"]["deployment_options"] = {"use_cli_credentials": True}
        with pytest.raises(PydanticValidationError):
            DeploymentConfigYAML.model_validate(data)

    def test_example_config_still_validates(self):
        example = yaml.safe_load((INFRA / "deploy-config.example.yaml").read_text())
        DeploymentConfigYAML.model_validate(example)

    def test_config_manager_reads_it_from_the_file(self, tmp_path: Path):
        data = _config(deployment_options={"use_cli_credentials": True})
        (tmp_path / "deploy-config.yaml").write_text(yaml.dump(data), encoding="utf-8")
        options = ConfigManager(tmp_path).deploy_config.deployment_options
        assert options.use_cli_credentials is True


class TestSynthesizer:
    def test_default_uses_cdk_default(self):
        assert build_stack_synthesizer(DeploymentOptionsConfig()) is None

    def test_cli_credentials_skip_the_bootstrap_roles(self, tmp_path: Path):
        synthesizer = build_stack_synthesizer(DeploymentOptionsConfig(use_cli_credentials=True))
        assert isinstance(synthesizer, cdk.CliCredentialsStackSynthesizer)

        app = cdk.App(default_stack_synthesizer=synthesizer, outdir=str(tmp_path))
        env = cdk.Environment(account="111122223333", region="us-east-1")
        stack = cdk.Stack(app, "Probe", env=env)
        cdk.aws_s3_assets.Asset(stack, "File", path=__file__)
        assembly = app.synth()

        assert assembly.get_stack_artifact("Probe").assume_role_arn is None
        manifest = Path(assembly.directory, "Probe.assets.json").read_text()
        assert "assumeRoleArn" not in manifest
        assert "cdk-hnb659fds-assets-111122223333-us-east-1" in manifest

    def test_describe_names_the_synthesizer(self):
        assert "CliCredentials" in describe(DeploymentOptionsConfig(use_cli_credentials=True))
        assert "bootstrap roles" in describe(DeploymentOptionsConfig())
