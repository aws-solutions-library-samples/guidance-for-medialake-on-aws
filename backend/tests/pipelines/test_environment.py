"""Unit tests for the pipeline environment manager."""

from __future__ import annotations

import pytest
from domain.environment import (
    DEFAULT_ENVIRONMENTS,
    EnvironmentConfig,
    EnvironmentError,
    EnvironmentManager,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def manager() -> EnvironmentManager:
    """Manager with default environments."""
    return EnvironmentManager()


@pytest.fixture
def custom_manager() -> EnvironmentManager:
    """Manager with custom environments."""
    return EnvironmentManager(
        environments={
            "dev": EnvironmentConfig(
                slug="dev",
                name="Dev",
                promotion_source=[],
            ),
            "staging": EnvironmentConfig(
                slug="staging",
                name="Staging",
                promotion_source=["dev"],
            ),
            "prod": EnvironmentConfig(
                slug="prod",
                name="Production",
                promotion_source=["staging"],
            ),
        }
    )


# ---------------------------------------------------------------------------
# EnvironmentConfig dataclass
# ---------------------------------------------------------------------------


class TestEnvironmentConfig:
    def test_basic_creation(self):
        config = EnvironmentConfig(slug="test", name="Test Env")
        assert config.slug == "test"
        assert config.name == "Test Env"
        assert config.description == ""
        assert config.promotion_source == []

    def test_with_promotion_source(self):
        config = EnvironmentConfig(
            slug="prod",
            name="Production",
            promotion_source=["staging"],
        )
        assert config.promotion_source == ["staging"]


# ---------------------------------------------------------------------------
# Default environments
# ---------------------------------------------------------------------------


class TestDefaultEnvironments:
    def test_three_defaults_exist(self):
        assert len(DEFAULT_ENVIRONMENTS) == 3
        assert "development" in DEFAULT_ENVIRONMENTS
        assert "staging" in DEFAULT_ENVIRONMENTS
        assert "production" in DEFAULT_ENVIRONMENTS

    def test_promotion_chain(self):
        assert DEFAULT_ENVIRONMENTS["development"].promotion_source == []
        assert DEFAULT_ENVIRONMENTS["staging"].promotion_source == ["development"]
        assert DEFAULT_ENVIRONMENTS["production"].promotion_source == ["staging"]


# ---------------------------------------------------------------------------
# get_environment
# ---------------------------------------------------------------------------


class TestGetEnvironment:
    def test_get_existing_environment(self, manager: EnvironmentManager):
        env = manager.get_environment("development")
        assert env.slug == "development"
        assert env.name == "Development"

    def test_get_nonexistent_raises_env_001(self, manager: EnvironmentManager):
        with pytest.raises(EnvironmentError) as exc_info:
            manager.get_environment("nonexistent")
        assert exc_info.value.code == "ENV_001"

    def test_get_custom_environment(self, custom_manager: EnvironmentManager):
        env = custom_manager.get_environment("dev")
        assert env.slug == "dev"


# ---------------------------------------------------------------------------
# validate_promotion
# ---------------------------------------------------------------------------


class TestValidatePromotion:
    def test_valid_promotion(self, manager: EnvironmentManager):
        # development → staging is allowed
        manager.validate_promotion("development", "staging")

    def test_valid_promotion_staging_to_prod(self, manager: EnvironmentManager):
        manager.validate_promotion("staging", "production")

    def test_invalid_promotion_raises_env_002(self, manager: EnvironmentManager):
        # development → production is NOT allowed (must go through staging)
        with pytest.raises(EnvironmentError) as exc_info:
            manager.validate_promotion("development", "production")
        assert exc_info.value.code == "ENV_002"

    def test_promotion_to_nonexistent_target_raises_env_001(self, manager: EnvironmentManager):
        with pytest.raises(EnvironmentError) as exc_info:
            manager.validate_promotion("development", "nonexistent")
        assert exc_info.value.code == "ENV_001"

    def test_promotion_from_nonexistent_source_raises_env_001(self, manager: EnvironmentManager):
        with pytest.raises(EnvironmentError) as exc_info:
            manager.validate_promotion("nonexistent", "staging")
        assert exc_info.value.code == "ENV_001"

    def test_promotion_to_env_with_no_sources(self, manager: EnvironmentManager):
        # Nothing can promote to development
        with pytest.raises(EnvironmentError) as exc_info:
            manager.validate_promotion("staging", "development")
        assert exc_info.value.code == "ENV_002"


# ---------------------------------------------------------------------------
# resolve_variable_value — 4-layer hierarchy
# ---------------------------------------------------------------------------


class TestResolveVariableValue:
    def test_runtime_override_wins(self, custom_manager: EnvironmentManager):
        value, source = custom_manager.resolve_variable_value(
            "api_key",
            "dev",
            runtime_overrides={"api_key": "runtime-val"},
            pipeline_env_overrides={"dev": {"api_key": "pipeline-val"}},
            workspace_env_overrides={"api_key": "workspace-val"},
            default_value="default-val",
        )
        assert value == "runtime-val"
        assert source == "runtime"

    def test_pipeline_env_second_priority(self, custom_manager: EnvironmentManager):
        value, source = custom_manager.resolve_variable_value(
            "api_key",
            "dev",
            pipeline_env_overrides={"dev": {"api_key": "pipeline-val"}},
            workspace_env_overrides={"api_key": "workspace-val"},
            default_value="default-val",
        )
        assert value == "pipeline-val"
        assert source == "pipeline_env"

    def test_workspace_env_third_priority(self, custom_manager: EnvironmentManager):
        value, source = custom_manager.resolve_variable_value(
            "api_key",
            "dev",
            workspace_env_overrides={"api_key": "workspace-val"},
            default_value="default-val",
        )
        assert value == "workspace-val"
        assert source == "workspace_env"

    def test_default_value_lowest_priority(self, custom_manager: EnvironmentManager):
        value, source = custom_manager.resolve_variable_value(
            "api_key",
            "dev",
            default_value="default-val",
        )
        assert value == "default-val"
        assert source == "default"

    def test_no_value_returns_none(self, custom_manager: EnvironmentManager):
        value, source = custom_manager.resolve_variable_value("api_key", "dev")
        assert value is None
        assert source == "none"

    def test_nonexistent_env_raises_env_001(self, custom_manager: EnvironmentManager):
        with pytest.raises(EnvironmentError) as exc_info:
            custom_manager.resolve_variable_value("api_key", "nonexistent")
        assert exc_info.value.code == "ENV_001"

    def test_pipeline_env_only_matches_current_env(self, custom_manager: EnvironmentManager):
        """Pipeline env overrides for a different env slug should not match."""
        value, source = custom_manager.resolve_variable_value(
            "api_key",
            "dev",
            pipeline_env_overrides={"staging": {"api_key": "staging-val"}},
            default_value="default-val",
        )
        assert value == "default-val"
        assert source == "default"


# ---------------------------------------------------------------------------
# add_environment / remove_environment
# ---------------------------------------------------------------------------


class TestEnvironmentCRUD:
    def test_add_environment(self, manager: EnvironmentManager):
        manager.add_environment(
            EnvironmentConfig(slug="qa", name="QA", promotion_source=["development"])
        )
        env = manager.get_environment("qa")
        assert env.slug == "qa"

    def test_remove_environment(self, manager: EnvironmentManager):
        manager.remove_environment("development")
        with pytest.raises(EnvironmentError) as exc_info:
            manager.get_environment("development")
        assert exc_info.value.code == "ENV_001"

    def test_remove_nonexistent_raises_env_001(self, manager: EnvironmentManager):
        with pytest.raises(EnvironmentError) as exc_info:
            manager.remove_environment("nonexistent")
        assert exc_info.value.code == "ENV_001"

    def test_environments_property_returns_copy(self, manager: EnvironmentManager):
        envs = manager.environments
        envs["new"] = EnvironmentConfig(slug="new", name="New")
        assert "new" not in manager.environments
