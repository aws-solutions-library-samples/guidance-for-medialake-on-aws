"""Main configuration manager for CDK integration.

This module provides the ConfigManager class, which is the primary interface
for loading, merging, and validating configuration for CDK deployments.

Classes:
    ConfigManager: Main configuration manager for CDK integration

Example:
    from pathlib import Path
    from config import ConfigManager

    config_manager = ConfigManager(project_root=Path.cwd())

    # Get list of available environments
    print(config_manager.environments)

    # Get validated configuration for an environment
    config = config_manager.get_config("dev")

    # Use in CDK stack
    stack = MyStack(app, "MyStack", config=config)
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from config.defaults import get_code_defaults
from config.errors import ValidationError
from config.loader import ConfigLoader
from config.merger import ConfigMerger
from config.validator import ConfigValidator

if TYPE_CHECKING:
    from config.models.merged_models import MergedConfig
    from config.models.yaml_models import CognitoConfig, DeploymentConfigYAML


class ConfigManager:
    """Main configuration manager for CDK integration.

    Provides a high-level interface for loading, merging, and validating
    configuration from the 3-layer hierarchy:
    1. Code defaults (from defaults.py)
    2. Shared base (base-config.json)
    3. Environment overrides ({env}/base-config/config.json)

    Plus additional layers for pipelines and agents.

    Attributes:
        project_root: Root directory of the project

    Example:
        config_manager = ConfigManager(project_root=Path.cwd())
        config = config_manager.get_config("dev")

        # Access typed configuration
        print(config.deployment.resource_prefix)
        print(config.infrastructure.lambda_config.memory_mb)
    """

    def __init__(self, project_root: Path | None = None) -> None:
        """Initialize ConfigManager.

        Args:
            project_root: Root directory of the project.
                         Defaults to current working directory.
        """
        self.project_root = project_root or Path.cwd()
        self._loader = ConfigLoader(self.project_root)
        self._merger = ConfigMerger()
        self._validator = ConfigValidator()
        self._deploy_config: DeploymentConfigYAML | None = None
        self._configs: dict[str, MergedConfig] = {}

    @property
    def deploy_config(self) -> DeploymentConfigYAML:
        """Get the deployment configuration (lazy loaded).

        Loads and validates deploy-config.yaml on first access.

        Returns:
            Validated DeploymentConfigYAML instance

        Raises:
            SourceNotFoundError: If deploy-config.yaml doesn't exist
            YAMLParseError: If YAML parsing fails
            ValidationError: If validation fails
        """
        if self._deploy_config is None:
            self._deploy_config = self._loader.load_deploy_config()
        return self._deploy_config

    @property
    def environments(self) -> list[str]:
        """Get list of configured environment names.

        Returns:
            Sorted list of environment names from deploy-config.yaml
        """
        return sorted(self.deploy_config.environments.keys())

    @property
    def config_mode(self) -> str:
        """Get configuration mode: 's3' or 'local'.

        Returns:
            's3' if config_bucket is set, 'local' otherwise
        """
        if self.deploy_config.config_bucket:
            return "s3"
        return "local"

    @property
    def config_bucket(self) -> str | None:
        """Get the S3 config bucket name if configured.

        Returns:
            S3 bucket name or None for local mode
        """
        return self.deploy_config.config_bucket

    def get_config(self, environment: str) -> MergedConfig:
        """Get validated configuration for an environment.

        Loads, merges, and validates all configuration layers for the
        specified environment. Results are cached for subsequent calls.

        Args:
            environment: Environment name (e.g., "dev", "prod")

        Returns:
            Validated MergedConfig instance

        Raises:
            ValidationError: If environment not found or validation fails
            SourceNotFoundError: If required config files are missing
            YAMLParseError: If YAML parsing fails
        """
        # Return cached config if available
        if environment in self._configs:
            return self._configs[environment]

        # Validate environment exists
        self._validator.validate_environment_exists(self.deploy_config, environment)

        # Get environment-specific settings
        env_config = self.deploy_config.environments[environment]
        config_bucket = self.deploy_config.config_bucket

        # Load all configuration layers
        code_defaults = get_code_defaults()
        shared_base = self._loader.load_base_config()
        environment_base = self._loader.load_environment_config(environment, config_bucket)
        pipelines = self._loader.load_pipelines(environment, config_bucket)
        agents = self._loader.load_agents(environment, config_bucket)

        # Merge all layers
        merged = self._merger.merge_all(
            code_defaults=code_defaults,
            shared_base=shared_base,
            environment_base=environment_base,
            pipelines=pipelines,
            agents=agents,
        )

        # Add cognito config from deploy-config.yaml
        merged["cognito"] = env_config.cognito.model_dump()

        # Per-environment edge/logging toggles from deploy-config.yaml.
        # These carry their own defaults (S3 logging on, WAF on, geo off), so an
        # environment that omits them still gets the secure default.
        merged["s3_access_logging"] = env_config.s3_access_logging.model_dump()
        merged["cloudfront_edge"] = env_config.cloudfront.model_dump()
        # Search-telemetry retention, same contract: its own defaults (30d rollover / 90d delete),
        # so an environment that omits the block still gets a bounded stream rather than one that
        # never expires.
        merged["search_telemetry"] = env_config.search_telemetry.model_dump()
        merged["webhooks"] = env_config.webhooks.model_dump()
        merged["mcp_access"] = env_config.mcp_access.model_dump()
        merged["entities"] = env_config.entities.model_dump()
        # Neptune sizing: profile + overrides, defaulting to the dev profile. Kept as the
        # user wrote it (exclude_none) so the merged model re-validates the same input.
        merged["neptune"] = env_config.neptune.model_dump(exclude_none=True)
        # Asset downloads: zip retention/tiering, URL lifetime, restore defaults, limits.
        merged["downloads"] = env_config.downloads.model_dump()
        # Asset version retention: the deploy-wide default connectors inherit.
        merged["asset_versions"] = env_config.asset_versions.model_dump()
        # MediaConvert queue: concurrent Inference feeds (bounded by the account quota).
        merged["mediaconvert"] = env_config.mediaconvert.model_dump()
        merged["connectors"] = env_config.connectors.model_dump()
        merged["connector_sync"] = env_config.connector_sync.model_dump()
        # Social reframing / smart crop on or off (and with it the MediaConvert queues).
        merged["reframe"] = env_config.reframe.model_dump()
        # Existing VPC, endpoints and flow logs. Dumped with exclude_unset so the merged
        # model re-validates exactly what the user wrote (endpoints/flow_logs without an
        # existing_vpc stay an error there too).
        merged["network"] = env_config.network.model_dump(exclude_unset=True)

        # Resource tags. Precedence, lowest first: code defaults and the environment's
        # config.json, then the top-level deploy-config tags, then the environment's own
        # tags block. Merged per key so an operator adds tags without restating the
        # committed ones, and can override any one of them.
        merged["tags"] = {
            **(merged.get("tags") or {}),
            **(self.deploy_config.tags or {}),
            **(env_config.tags or {}),
        }

        # Update deployment.environment to match the target environment
        if "deployment" in merged:
            merged["deployment"]["environment"] = environment

        # Resource prefix from deploy-config.yaml (user config) wins over the
        # merged file layers. Precedence: per-environment override >
        # top-level deploy-config value > base-config.json > code defaults.
        resource_prefix = env_config.resource_prefix or self.deploy_config.resource_prefix
        if resource_prefix:
            merged.setdefault("deployment", {})["resource_prefix"] = resource_prefix

        # Optional per-environment credential CMK from deploy-config.yaml. The
        # deployer owns the key, so this value only ever comes from their file —
        # there is no repo-committed default beyond "" (AWS-managed key).
        # Explicit ``is not None`` rather than truthiness: an operator setting
        # ``integrations_cmk_arn: ""`` is deliberately clearing an inherited key, and a
        # truthiness check would silently ignore that and keep encrypting with it.
        if env_config.integrations_cmk_arn is not None:
            merged.setdefault("integrations", {})["cmk_arn"] = env_config.integrations_cmk_arn

        # The agents live-check fixtures and the alarm e-mail come only from the
        # local deploy config; no committed file sets either.
        if env_config.agents_live_check_fixtures_enabled is not None:
            merged.setdefault("agents", {})["live_check_fixtures_enabled"] = (
                env_config.agents_live_check_fixtures_enabled
            )
        if env_config.alarm_email:
            merged.setdefault("deployment", {})["alarm_email"] = env_config.alarm_email
        # Optional per-environment interface-agent model from deploy-config.yaml.
        # Same ownership as the CMK above: the deployer chooses the region, so the
        # deployer's file may name the geo-scoped profile that region can serve.
        if env_config.interface_agent_model_id is not None:
            merged.setdefault("agents", {})["interface_agent_model_id"] = (
                env_config.interface_agent_model_id
            )
        # The default Claude model and the Bedrock geography follow the same
        # ownership: the deployer's file chooses them for the Region it deploys to.
        if env_config.default_claude_model is not None:
            merged.setdefault("agents", {})["default_claude_model"] = (
                env_config.default_claude_model
            )
        if env_config.bedrock_geography is not None:
            merged.setdefault("agents", {})["bedrock_geography"] = env_config.bedrock_geography

        # Operator overrides, the last layer. Applied after every assignment above,
        # because those REPLACE whole sections (connector_sync, cognito, neptune, ...)
        # from this file's typed blocks: an override written into base-config.json or
        # the environment config.json never reached those sections. Keys are in the
        # merged shape; the merged model below rejects an unknown one.
        if env_config.config_overrides:
            merged = self._merger.deep_merge(merged, env_config.config_overrides)

        # Validate merged configuration
        validated = self._validator.validate_merged_config(merged)

        # Cache and return
        self._configs[environment] = validated
        return validated

    def get_environment_region(self, environment: str) -> str:
        """Get AWS region for an environment.

        Args:
            environment: Environment name

        Returns:
            AWS region string (e.g., "us-west-2")

        Raises:
            ValidationError: If environment not found
        """
        self._validator.validate_environment_exists(self.deploy_config, environment)
        return self.deploy_config.environments[environment].aws_region

    def get_environment_account(self, environment: str) -> str | None:
        """Get the AWS account an environment is bound to, or None if unbound."""
        self._validator.validate_environment_exists(self.deploy_config, environment)
        return self.deploy_config.environments[environment].account_id

    def get_cognito_config(self, environment: str) -> CognitoConfig:
        """Get Cognito configuration for an environment.

        Args:
            environment: Environment name

        Returns:
            CognitoConfig instance with initial user settings

        Raises:
            ValidationError: If environment not found
        """
        self._validator.validate_environment_exists(self.deploy_config, environment)
        return self.deploy_config.environments[environment].cognito

    def clear_cache(self) -> None:
        """Clear cached configurations.

        Useful when configuration files have changed and need to be reloaded.
        """
        self._deploy_config = None
        self._configs.clear()

    def validate_all_environments(self) -> dict[str, list[str]]:
        """Validate configuration for all environments.

        Attempts to load and validate configuration for each environment,
        collecting any errors encountered.

        Returns:
            Dictionary mapping environment names to lists of error messages.
            Empty list means validation passed.
        """
        results: dict[str, list[str]] = {}

        for env in self.environments:
            try:
                self.get_config(env)
                results[env] = []
            except ValidationError as e:
                results[env] = [str(e)]
            except Exception as e:
                results[env] = [f"Unexpected error: {e}"]

        return results
