"""Property-based tests for configuration loader.

Tests the correctness properties of the configuration loader,
including missing layer graceful handling.

"""

import json
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from config.errors import SourceNotFoundError, YAMLParseError
from config.loader import ConfigLoader, LocalConfigSource

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid environment names
environment_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=1,
    max_size=20,
).filter(lambda x: x and not x.startswith("-") and not x.endswith("-"))


def create_minimal_deploy_config(env_name: str = "dev") -> dict:
    """Create a minimal valid deploy-config.yaml content."""
    return {
        "environments": {
            env_name: {
                "aws_region": "us-west-2",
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


def create_base_config() -> dict:
    """Create a minimal valid base-config.json content."""
    return {
        "deployment": {
            "name": "medialake",
            "prefix": "ml",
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


# =============================================================================
# Missing Layer Graceful Handling
# =============================================================================


class TestMissingLayerHandling:
    """Missing Layer Graceful Handling.

    For any environment where optional configuration layers (environment base,
    pipelines, agents) are missing, the Config_Manager SHALL successfully
    merge remaining layers without error and use defaults from base config.

    **Missing Layer Graceful Handling**
    """

    @settings(max_examples=50)
    @given(env_name=environment_strategy)
    def test_missing_environment_config_returns_empty(self, env_name: str):
        """Missing environment config returns empty dict without error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml only
            deploy_config = create_minimal_deploy_config(env_name)
            (project_root / "deploy-config.yaml").write_text(
                json.dumps(deploy_config), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)

            # Should return empty dict, not raise error
            result = loader.load_environment_config(env_name, config_bucket=None)
            assert result == {}

    @settings(max_examples=50)
    @given(env_name=environment_strategy)
    def test_missing_pipelines_returns_empty(self, env_name: str):
        """Missing pipelines directory returns empty dict without error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml only
            deploy_config = create_minimal_deploy_config(env_name)
            (project_root / "deploy-config.yaml").write_text(
                json.dumps(deploy_config), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)

            # Should return empty dict, not raise error
            result = loader.load_pipelines(env_name, config_bucket=None)
            assert result == {}

    @settings(max_examples=50)
    @given(env_name=environment_strategy)
    def test_missing_agents_returns_empty(self, env_name: str):
        """Missing agents directory returns empty dict without error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml only
            deploy_config = create_minimal_deploy_config(env_name)
            (project_root / "deploy-config.yaml").write_text(
                json.dumps(deploy_config), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)

            # Should return empty dict, not raise error
            result = loader.load_agents(env_name, config_bucket=None)
            assert result == {}

    def test_missing_base_config_returns_empty(self):
        """Missing base-config.json returns empty dict without error."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml only
            deploy_config = create_minimal_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                json.dumps(deploy_config), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)

            # Should return empty dict, not raise error
            result = loader.load_base_config()
            assert result == {}

    def test_existing_environment_config_loaded(self):
        """Existing environment config is loaded correctly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create deploy-config.yaml
            deploy_config = create_minimal_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                json.dumps(deploy_config), encoding="utf-8"
            )

            # Create environment config
            env_dir = project_root / "config" / "environments" / "dev"
            env_dir.mkdir(parents=True)
            env_config = {"deployment": {"name": "custom-name"}}
            (env_dir / "config.json").write_text(json.dumps(env_config), encoding="utf-8")

            loader = ConfigLoader(project_root)
            result = loader.load_environment_config("dev", config_bucket=None)

            assert result == {"deployment": {"name": "custom-name"}}

    def test_existing_pipelines_loaded(self):
        """Existing pipeline configs are loaded and merged."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create pipelines directory with multiple files
            pipelines_dir = project_root / "dev" / "pipelines"
            pipelines_dir.mkdir(parents=True)

            (pipelines_dir / "ingestion.json").write_text(
                json.dumps({"ingestion": {"batch_size": 200}}), encoding="utf-8"
            )
            (pipelines_dir / "processing.json").write_text(
                json.dumps({"processing": {"parallelism": 8}}), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)
            result = loader.load_pipelines("dev", config_bucket=None)

            assert "ingestion" in result
            assert "processing" in result
            assert result["ingestion"]["batch_size"] == 200
            assert result["processing"]["parallelism"] == 8


# =============================================================================
# LocalConfigSource Tests
# =============================================================================


class TestLocalConfigSource:
    """Tests for LocalConfigSource."""

    def test_load_yaml_file(self):
        """YAML files are loaded correctly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            # Create YAML file
            yaml_content = "key: value\nnested:\n  inner: data"
            (project_root / "test.yaml").write_text(yaml_content, encoding="utf-8")

            result = source.load("test.yaml")
            assert result == {"key": "value", "nested": {"inner": "data"}}

    def test_load_json_file(self):
        """JSON files are loaded correctly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            # Create JSON file
            json_content = {"key": "value", "nested": {"inner": "data"}}
            (project_root / "test.json").write_text(json.dumps(json_content), encoding="utf-8")

            result = source.load("test.json")
            assert result == json_content

    def test_missing_file_raises_error(self):
        """Missing file raises SourceNotFoundError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            with pytest.raises(SourceNotFoundError) as exc_info:
                source.load("nonexistent.yaml")

            assert "not found" in str(exc_info.value).lower()

    def test_invalid_yaml_raises_error(self):
        """Invalid YAML raises YAMLParseError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            # Create truly invalid YAML - unclosed bracket
            (project_root / "invalid.yaml").write_text("key: [unclosed", encoding="utf-8")

            with pytest.raises(YAMLParseError) as exc_info:
                source.load("invalid.yaml")

            assert "yaml" in str(exc_info.value).lower()

    def test_exists_returns_true_for_existing_file(self):
        """exists() returns True for existing files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            (project_root / "exists.json").write_text("{}", encoding="utf-8")

            assert source.exists("exists.json") is True

    def test_exists_returns_false_for_missing_file(self):
        """exists() returns False for missing files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            assert source.exists("missing.json") is False

    def test_list_files_matches_pattern(self):
        """list_files() returns files matching pattern."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source = LocalConfigSource(project_root)

            # Create directory structure
            pipelines_dir = project_root / "dev" / "pipelines"
            pipelines_dir.mkdir(parents=True)
            (pipelines_dir / "a.json").write_text("{}", encoding="utf-8")
            (pipelines_dir / "b.json").write_text("{}", encoding="utf-8")
            (pipelines_dir / "c.txt").write_text("", encoding="utf-8")

            result = source.list_files("dev/pipelines/*.json")

            assert len(result) == 2
            assert "dev/pipelines/a.json" in result
            assert "dev/pipelines/b.json" in result
            assert "dev/pipelines/c.txt" not in result


# =============================================================================
# ConfigLoader Tests
# =============================================================================


class TestConfigLoader:
    """Tests for ConfigLoader."""

    def test_load_deploy_config_success(self):
        """load_deploy_config() loads and validates deploy-config.yaml."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create valid deploy-config.yaml
            import yaml as yaml_lib

            deploy_config = create_minimal_deploy_config("dev")
            (project_root / "deploy-config.yaml").write_text(
                yaml_lib.dump(deploy_config), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)
            result = loader.load_deploy_config()

            assert "dev" in result.environments
            assert result.environments["dev"].aws_region == "us-west-2"

    def test_load_deploy_config_missing_raises_error(self):
        """load_deploy_config() raises error when file is missing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            loader = ConfigLoader(project_root)

            with pytest.raises(SourceNotFoundError):
                loader.load_deploy_config()

    def test_load_base_config_success(self):
        """load_base_config() loads base-config.json."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create base-config.json
            base_config = create_base_config()
            (project_root / "base-config.json").write_text(
                json.dumps(base_config), encoding="utf-8"
            )

            loader = ConfigLoader(project_root)
            result = loader.load_base_config()

            assert result["deployment"]["name"] == "medialake"
            assert result["infrastructure"]["opensearch"]["node_count"] == 2
