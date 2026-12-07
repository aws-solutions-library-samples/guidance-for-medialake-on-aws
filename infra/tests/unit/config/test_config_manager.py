"""Integration tests for ConfigManager.

Tests the full configuration loading pipeline including
loading, merging, and validation.

"""

import json
import tempfile
from pathlib import Path

import pytest
import yaml

from config.config_manager import ConfigManager
from config.errors import SourceNotFoundError, ValidationError


def create_deploy_config(
    env_name: str = "dev",
    region: str = "us-west-2",
    config_bucket: str | None = None,
) -> dict:
    """Create a valid deploy-config.yaml content."""
    config = {
        "environments": {
            env_name: {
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
    if config_bucket:
        config["config_bucket"] = config_bucket
    return config


def create_base_config() -> dict:
    """Create a valid base-config.json content."""
    return {
        "deployment": {
            "name": "medialake",
            "prefix": "ml",
            "resource_prefix": "medialake",
            "short_prefix": "ml-",
            "environment": "dev",
            "enable_encryption": True,
            "enable_versioning": True,
            "enable_cloudtrail": True,
        },
        "infrastructure": {
            "opensearch": {
                "engine_version": "3.3",
                "node_count": 2,
                "node_type": "t3.medium.elasticsearch",
                "volume_size_gb": 100,
            },
            "rds": {
                "engine": "postgres",
                "engine_version": "15.3",
                "allocated_storage": 100,
                "backup_retention_days": 7,
            },
            "lambda": {
                "memory_mb": 256,
                "timeout_seconds": 60,
            },
        },
        "audit": {
            "cloudtrail_retention_days": 90,
            "cloudwatch_logs_retention_days": 30,
            "s3_access_logs_retention_days": 90,
        },
        "pipelines": {
            "ingestion": {
                "batch_size": 100,
                "parallelism": 4,
                "timeout_seconds": 300,
            },
            "processing": {
                "batch_size": 50,
                "parallelism": 2,
                "timeout_seconds": 600,
            },
        },
        "agents": {
            "metadata_extraction": {
                "model_version": "v1.0",
                "confidence_threshold": 0.8,
            },
            "analysis": {
                "model_version": "v1.0",
            },
        },
    }


class TestConfigManagerIntegration:
    """Integration tests for ConfigManager."""

    def test_full_configuration_loading_pipeline(self):
        """Test full configuration loading with all layers."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml
            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            # Create base-config.json
            base_config = create_base_config()
            (project_root / "base-config.json").write_text(
                json.dumps(base_config), encoding="utf-8"
            )

            # Create environment override
            env_dir = project_root / "dev" / "base-config"
            env_dir.mkdir(parents=True)
            env_override = {"deployment": {"prefix": "dev"}}
            (env_dir / "config.json").write_text(json.dumps(env_override), encoding="utf-8")

            # Create pipeline override
            pipelines_dir = project_root / "dev" / "pipelines"
            pipelines_dir.mkdir(parents=True)
            pipeline_override = {"ingestion": {"batch_size": 200}}
            (pipelines_dir / "ingestion.json").write_text(
                json.dumps(pipeline_override), encoding="utf-8"
            )

            # Load configuration
            manager = ConfigManager(project_root)
            config = manager.get_config("dev")

            # Verify merge order
            assert config.deployment.name == "medialake"  # From base-config.json
            assert config.deployment.prefix == "dev"  # From environment override
            assert config.pipelines.ingestion.batch_size == 200  # From pipeline override
            assert config.infrastructure.opensearch.node_count == 2  # From base-config.json

    def test_environment_not_found_error(self):
        """Test that non-existent environment raises ValidationError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml with only 'dev'
            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            with pytest.raises(ValidationError) as exc_info:
                manager.get_config("prod")

            assert "prod" in str(exc_info.value)
            assert "dev" in str(exc_info.value)  # Should list available environments

    def test_validation_failure_prevents_synthesis(self):
        """Test that validation failure raises ValidationError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml
            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            # Create invalid base-config.json with invalid values (not just missing)
            invalid_base = {
                "deployment": {
                    "name": "test",
                    "prefix": "ml",
                    "environment": "dev",
                },
                "infrastructure": {
                    "opensearch": {
                        "node_count": 0,  # Invalid: must be >= 1
                    },
                    "lambda": {
                        "memory_mb": 50,  # Invalid: must be >= 128
                    },
                },
            }
            (project_root / "base-config.json").write_text(
                json.dumps(invalid_base), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            with pytest.raises(ValidationError):
                manager.get_config("dev")

    def test_missing_deploy_config_raises_error(self):
        """Test that missing deploy-config.yaml raises SourceNotFoundError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            manager = ConfigManager(project_root)

            with pytest.raises(SourceNotFoundError):
                _ = manager.environments

    def test_environments_property(self):
        """Test environments property returns sorted list."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml with multiple environments
            deploy_config = {
                "environments": {
                    "prod": {
                        "aws_region": "us-east-1",
                        "cognito": {
                            "initial_user": {
                                "first_name": "Prod",
                                "last_name": "User",
                                "email": "prod@example.com",
                            }
                        },
                    },
                    "dev": {
                        "aws_region": "us-west-2",
                        "cognito": {
                            "initial_user": {
                                "first_name": "Dev",
                                "last_name": "User",
                                "email": "dev@example.com",
                            }
                        },
                    },
                    "staging": {
                        "aws_region": "us-west-2",
                        "cognito": {
                            "initial_user": {
                                "first_name": "Staging",
                                "last_name": "User",
                                "email": "staging@example.com",
                            }
                        },
                    },
                }
            }
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            assert manager.environments == ["dev", "prod", "staging"]

    def test_config_mode_local(self):
        """Test config_mode returns 'local' when no bucket configured."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            assert manager.config_mode == "local"

    def test_config_mode_s3(self):
        """Test config_mode returns 's3' when bucket configured."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev", config_bucket="my-config-bucket")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            assert manager.config_mode == "s3"
            assert manager.config_bucket == "my-config-bucket"

    def test_get_environment_region(self):
        """Test get_environment_region returns correct region."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev", region="eu-west-1")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            assert manager.get_environment_region("dev") == "eu-west-1"

    def test_get_cognito_config(self):
        """Test get_cognito_config returns correct config."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)
            cognito = manager.get_cognito_config("dev")

            assert cognito.initial_user.first_name == "Test"
            assert cognito.initial_user.email == "test@example.com"

    def test_config_caching(self):
        """Test that configurations are cached."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            base_config = create_base_config()
            (project_root / "base-config.json").write_text(
                json.dumps(base_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            # First call loads config
            config1 = manager.get_config("dev")
            # Second call returns cached config
            config2 = manager.get_config("dev")

            assert config1 is config2

    def test_clear_cache(self):
        """Test that clear_cache clears cached configurations."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            base_config = create_base_config()
            (project_root / "base-config.json").write_text(
                json.dumps(base_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)

            # Load config
            config1 = manager.get_config("dev")

            # Clear cache
            manager.clear_cache()

            # Load again - should be new instance
            config2 = manager.get_config("dev")

            assert config1 is not config2

    def test_validate_all_environments(self):
        """Test validate_all_environments validates all environments."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml with two environments
            deploy_config = {
                "environments": {
                    "dev": {
                        "aws_region": "us-west-2",
                        "cognito": {
                            "initial_user": {
                                "first_name": "Dev",
                                "last_name": "User",
                                "email": "dev@example.com",
                            }
                        },
                    },
                    "prod": {
                        "aws_region": "us-east-1",
                        "cognito": {
                            "initial_user": {
                                "first_name": "Prod",
                                "last_name": "User",
                                "email": "prod@example.com",
                            }
                        },
                    },
                }
            }
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            # Create valid base-config.json
            base_config = create_base_config()
            (project_root / "base-config.json").write_text(
                json.dumps(base_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)
            results = manager.validate_all_environments()

            # Both should pass
            assert results["dev"] == []
            assert results["prod"] == []

    def test_code_defaults_used_when_no_base_config(self):
        """Test that code defaults are used when base-config.json is missing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml only (no base-config.json)
            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)
            config = manager.get_config("dev")

            # Should use code defaults
            assert config.deployment.name == "medialake"
            assert config.infrastructure.lambda_config.memory_mb == 256

    def test_environment_updates_deployment_environment(self):
        """Test that deployment.environment is set to target environment."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("prod", region="us-east-1")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)
            config = manager.get_config("prod")

            # deployment.environment should match target environment
            assert config.deployment.environment == "prod"


class TestResourcePrefixPrecedence:
    """resource_prefix precedence: per-env override > global deploy-config >
    base-config.json > code defaults."""

    def test_global_prefix_overrides_base_config(self):
        """A top-level resource_prefix in deploy-config.yaml wins over base-config.json."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            deploy_config["resource_prefix"] = "mydam"
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )
            # Minimal base config that sets only the prefix (defaults fill the rest)
            (project_root / "base-config.json").write_text(
                json.dumps({"deployment": {"resource_prefix": "frombase"}}),
                encoding="utf-8",
            )

            manager = ConfigManager(project_root)
            config = manager.get_config("dev")

            assert config.deployment.resource_prefix == "mydam"

    def test_per_environment_prefix_overrides_global(self):
        """A per-environment resource_prefix wins over the top-level one."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            deploy_config["resource_prefix"] = "mydam"
            deploy_config["environments"]["dev"]["resource_prefix"] = "mydev"
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )

            manager = ConfigManager(project_root)
            config = manager.get_config("dev")

            assert config.deployment.resource_prefix == "mydev"

    def test_base_config_used_when_prefix_omitted(self):
        """Without a deploy-config prefix, base-config.json still applies."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            deploy_config = create_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml.dump(deploy_config), encoding="utf-8"
            )
            # Minimal base config that sets only the prefix (defaults fill the rest)
            (project_root / "base-config.json").write_text(
                json.dumps({"deployment": {"resource_prefix": "frombase"}}),
                encoding="utf-8",
            )

            manager = ConfigManager(project_root)
            config = manager.get_config("dev")

            # From base-config.json; code default is "mlake"
            assert config.deployment.resource_prefix == "frombase"


class TestConfigOverridesLayer:
    """``environments.<env>.config_overrides`` is deep-merged last, over every layer.

    ConfigManager replaces whole sections (connector_sync, cognito, neptune, ...) with the
    deploy-config blocks, so an override written into base-config.json or the
    environment config.json never reached them: an account where only one unit of
    Lambda concurrency can be reserved still got intake_reserved_concurrency 300.
    """

    @staticmethod
    def _config(tmp_path: Path, overrides: dict, env_block: dict | None = None, base=None):
        deploy_config = create_deploy_config("dev")
        deploy_config["environments"]["dev"].update(env_block or {})
        deploy_config["environments"]["dev"]["config_overrides"] = overrides
        (tmp_path / "deploy-config.yaml").write_text(yaml.dump(deploy_config), encoding="utf-8")
        if base is not None:
            (tmp_path / "base-config.json").write_text(json.dumps(base), encoding="utf-8")
        return ConfigManager(tmp_path).get_config("dev")

    def test_reaches_a_section_filled_from_deploy_config(self, tmp_path):
        config = self._config(tmp_path, {"connector_sync": {"intake_reserved_concurrency": 1}})
        assert config.connector_sync.intake_reserved_concurrency == 1
        # Deep merge: the section's other fields keep their defaults.
        assert config.connector_sync.consumer_max_concurrency == 100

    def test_wins_over_the_deploy_config_block_it_targets(self, tmp_path):
        config = self._config(
            tmp_path,
            {"connector_sync": {"intake_reserved_concurrency": 1}},
            env_block={"connector_sync": {"intake_reserved_concurrency": 50}},
        )
        assert config.connector_sync.intake_reserved_concurrency == 1

    def test_wins_over_base_config_and_the_resource_prefix(self, tmp_path):
        config = self._config(
            tmp_path,
            {
                "deployment": {"resource_prefix": "fromov"},
                "audit": {"cloudtrail_retention_days": 7},
            },
            env_block={"resource_prefix": "fromdeploy"},
            base={
                "deployment": {"resource_prefix": "frombase"},
                "audit": {"cloudtrail_retention_days": 90, "cloudwatch_logs_retention_days": 30},
            },
        )
        assert config.deployment.resource_prefix == "fromov"
        assert config.audit.cloudtrail_retention_days == 7
        # Untouched base-config keys survive the deep merge.
        assert config.audit.cloudwatch_logs_retention_days == 30

    def test_wins_over_the_environment_config_file(self, tmp_path):
        env_dir = tmp_path / "config" / "environments" / "dev"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(
            json.dumps({"audit": {"cloudtrail_retention_days": 60}}), encoding="utf-8"
        )
        config = self._config(tmp_path, {"audit": {"cloudtrail_retention_days": 7}})
        assert config.audit.cloudtrail_retention_days == 7

    def test_an_unknown_top_level_key_fails(self, tmp_path):
        with pytest.raises(ValidationError):
            self._config(tmp_path, {"connector_synk": {"intake_reserved_concurrency": 1}})

    def test_an_unknown_nested_key_fails(self, tmp_path):
        with pytest.raises(ValidationError):
            self._config(tmp_path, {"connector_sync": {"intake_reserved_concurency": 1}})

    def test_empty_overrides_change_nothing(self, tmp_path):
        with_empty = self._config(tmp_path, {})
        (tmp_path / "deploy-config.yaml").write_text(
            yaml.dump(create_deploy_config("dev")), encoding="utf-8"
        )
        without = ConfigManager(tmp_path).get_config("dev")
        assert with_empty.model_dump() == without.model_dump()
