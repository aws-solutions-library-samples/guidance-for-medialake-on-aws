"""Configuration merger for deep merging configuration layers.

This module provides the ConfigMerger class for recursively merging
configuration dictionaries following the 3-layer hierarchy:
code defaults → shared base → environment overrides → pipelines → agents

Classes:
    ConfigMerger: Deep merge configuration dictionaries

Example:
    merger = ConfigMerger()
    merged = merger.merge_all(
        code_defaults={"deployment": {"resource_prefix": "mlake"}},
        shared_base={"deployment": {"resource_prefix": "ml2"}},
        environment_base={"deployment": {"environment": "dev"}},
        pipelines={"ingestion": {"batch_size": 100}},
        agents={"metadata_extraction": {"model_version": "v1.0"}},
    )
    # Result: deployment.resource_prefix = "ml2", deployment.environment = "dev"
"""

from __future__ import annotations

from typing import Any


class ConfigMerger:
    """Deep merge configuration dictionaries.

    Performs recursive merging of configuration layers where:
    - Later values override earlier values for the same key
    - Nested dictionaries are merged recursively (deep merge)
    - Lists are replaced entirely (not merged element-by-element)
    - None values in overrides DO replace existing values (an empty YAML key
      blanks the setting it names), so callers that must not blank a value
      reject None before merging
    """

    @staticmethod
    def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        """Deep merge two dictionaries.

        Later values (override) take precedence over earlier values (base).
        Nested dictionaries are merged recursively.
        Lists and other types are replaced entirely.

        Args:
            base: Base dictionary (lower priority)
            override: Override dictionary (higher priority)

        Returns:
            New dictionary with merged values

        Example:
            >>> ConfigMerger.deep_merge(
            ...     {"a": 1, "b": {"c": 2, "d": 3}},
            ...     {"b": {"c": 10}, "e": 5}
            ... )
            {'a': 1, 'b': {'c': 10, 'd': 3}, 'e': 5}
        """
        if not base:
            return dict(override) if override else {}
        if not override:
            return dict(base)

        result = dict(base)

        for key, override_value in override.items():
            if key not in result:
                # New key from override
                result[key] = (
                    ConfigMerger._deep_copy(override_value)
                    if isinstance(override_value, dict)
                    else override_value
                )
            elif isinstance(result[key], dict) and isinstance(override_value, dict):
                # Both are dicts - merge recursively
                result[key] = ConfigMerger.deep_merge(result[key], override_value)
            else:
                # Override replaces base (including lists)
                result[key] = (
                    ConfigMerger._deep_copy(override_value)
                    if isinstance(override_value, dict)
                    else override_value
                )

        return result

    @staticmethod
    def _deep_copy(d: dict[str, Any]) -> dict[str, Any]:
        """Create a deep copy of a dictionary.

        Args:
            d: Dictionary to copy

        Returns:
            Deep copy of the dictionary
        """
        result = {}
        for key, value in d.items():
            if isinstance(value, dict):
                result[key] = ConfigMerger._deep_copy(value)
            elif isinstance(value, list):
                result[key] = list(value)  # type: ignore[assignment]
            else:
                result[key] = value
        return result

    def merge_all(
        self,
        code_defaults: dict[str, Any],
        shared_base: dict[str, Any],
        environment_base: dict[str, Any],
        pipelines: dict[str, Any],
        agents: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge all configuration layers in order.

        Layers are merged in this order (later overrides earlier):
        1. code_defaults - Hardcoded defaults in Python
        2. shared_base - base-config.json at project root
        3. environment_base - {env}/base-config/config.json
        4. pipelines - Merged from {env}/pipelines/*.json
        5. agents - Merged from {env}/agents/*.json

        Args:
            code_defaults: Hardcoded default values
            shared_base: Shared base configuration (base-config.json)
            environment_base: Environment-specific overrides
            pipelines: Pipeline configurations (merged into 'pipelines' key)
            agents: Agent configurations (merged into 'agents' key)

        Returns:
            Fully merged configuration dictionary
        """
        # Start with code defaults
        result = self.deep_merge({}, code_defaults)

        # Merge shared base
        result = self.deep_merge(result, shared_base)

        # Merge environment-specific base
        result = self.deep_merge(result, environment_base)

        # Merge pipelines into the 'pipelines' section
        if pipelines:
            pipelines_section = result.get("pipelines", {})
            result["pipelines"] = self.deep_merge(pipelines_section, pipelines)

        # Merge agents into the 'agents' section
        if agents:
            agents_section = result.get("agents", {})
            result["agents"] = self.deep_merge(agents_section, agents)

        return result
