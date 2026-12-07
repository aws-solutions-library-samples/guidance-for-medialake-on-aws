"""Pipeline environment management — pure Python, no AWS imports.

Manages user-defined environments with promotion guards and 4-layer
variable resolution hierarchy.

Error codes:
    ENV_001 — Environment not found
    ENV_002 — Promotion not allowed (source not in target's promotion_source)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Error types
# ---------------------------------------------------------------------------


class EnvironmentError(Exception):
    """Raised for environment-related errors."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class EnvironmentConfig:
    """Configuration for a single deployment environment."""

    slug: str  # "production", "staging", "development"
    name: str  # Human-readable display name
    description: str = ""
    promotion_source: list[str] = field(default_factory=list)  # Envs allowed to promote here


# ---------------------------------------------------------------------------
# Default environments
# ---------------------------------------------------------------------------

DEFAULT_ENVIRONMENTS: dict[str, EnvironmentConfig] = {
    "development": EnvironmentConfig(
        slug="development",
        name="Development",
        description="Development environment",
        promotion_source=[],
    ),
    "staging": EnvironmentConfig(
        slug="staging",
        name="Staging",
        description="Staging environment",
        promotion_source=["development"],
    ),
    "production": EnvironmentConfig(
        slug="production",
        name="Production",
        description="Production environment",
        promotion_source=["staging"],
    ),
}


# ---------------------------------------------------------------------------
# Environment Manager
# ---------------------------------------------------------------------------


class EnvironmentManager:
    """Manages environment configurations and promotion workflows.

    Supports user-defined environments with promotion guard enforcement
    and 4-layer variable resolution hierarchy.
    """

    def __init__(
        self,
        environments: dict[str, EnvironmentConfig] | None = None,
    ) -> None:
        self._environments: dict[str, EnvironmentConfig] = (
            dict(environments) if environments else dict(DEFAULT_ENVIRONMENTS)
        )

    @property
    def environments(self) -> dict[str, EnvironmentConfig]:
        """Return all registered environments."""
        return dict(self._environments)

    def get_environment(self, slug: str) -> EnvironmentConfig:
        """Get an environment configuration by slug.

        Raises:
            EnvironmentError: ENV_001 if environment not found.
        """
        env = self._environments.get(slug)
        if env is None:
            raise EnvironmentError(
                code="ENV_001",
                message=f"Environment '{slug}' not found",
            )
        return env

    def validate_promotion(self, source_env: str, target_env: str) -> None:
        """Validate that promotion from source to target is allowed.

        Raises:
            EnvironmentError: ENV_001 if either environment not found.
            EnvironmentError: ENV_002 if source not in target's promotion_source.
        """
        # Validate both environments exist
        self.get_environment(source_env)
        target = self.get_environment(target_env)

        if source_env not in target.promotion_source:
            raise EnvironmentError(
                code="ENV_002",
                message=f"Promotion from '{source_env}' to '{target_env}' not allowed. "
                f"Allowed sources: {target.promotion_source}",
            )

    def resolve_variable_value(
        self,
        var_name: str,
        env_slug: str,
        *,
        runtime_overrides: dict[str, Any] | None = None,
        pipeline_env_overrides: dict[str, dict[str, Any]] | None = None,
        workspace_env_overrides: dict[str, Any] | None = None,
        default_value: Any = None,
    ) -> tuple[Any, str]:
        """Resolve a variable value using the 4-layer hierarchy.

        Priority (highest to lowest):
        1. Runtime override
        2. Pipeline-level environment override
        3. Workspace-level environment override
        4. Default value from variable definition

        Returns:
            Tuple of (resolved_value, source_layer) where source_layer is one of
            "runtime", "pipeline_env", "workspace_env", "default".

        Raises:
            EnvironmentError: ENV_001 if environment not found.
        """
        # Validate environment exists
        self.get_environment(env_slug)

        # Layer 1: Runtime override
        if runtime_overrides and var_name in runtime_overrides:
            return runtime_overrides[var_name], "runtime"

        # Layer 2: Pipeline-level environment override
        if pipeline_env_overrides:
            env_vars = pipeline_env_overrides.get(env_slug, {})
            if var_name in env_vars:
                return env_vars[var_name], "pipeline_env"

        # Layer 3: Workspace-level environment override
        if workspace_env_overrides and var_name in workspace_env_overrides:
            return workspace_env_overrides[var_name], "workspace_env"

        # Layer 4: Default value
        if default_value is not None:
            return default_value, "default"

        return None, "none"

    def add_environment(self, config: EnvironmentConfig) -> None:
        """Register a new environment configuration."""
        self._environments[config.slug] = config

    def remove_environment(self, slug: str) -> None:
        """Remove an environment configuration.

        Raises:
            EnvironmentError: ENV_001 if environment not found.
        """
        if slug not in self._environments:
            raise EnvironmentError(
                code="ENV_001",
                message=f"Environment '{slug}' not found",
            )
        del self._environments[slug]
