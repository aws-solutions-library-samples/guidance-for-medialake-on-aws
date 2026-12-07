"""MediaLake Configuration System.

A Python-based CDK deployment orchestrator that enables single AWS account,
multi-region deployments with flexible configuration management.

Features:
- 3-layer configuration hierarchy (code defaults → shared base → environment overrides)
- Support for local file-based and S3-backed configuration sources
- Strict Pydantic validation in STRICT mode
- Deep merge of configuration layers
- Typed configuration interface for CDK stacks

Usage:
    from config import ConfigManager

    config_manager = ConfigManager(project_root=Path.cwd())
    config = config_manager.get_config("dev")

    # Use in CDK stack
    stack = MyStack(app, "MyStack", config=config)
"""

from config.config_manager import ConfigManager
from config.defaults import get_code_defaults
from config.errors import (
    ConfigurationError,
    SourceNotFoundError,
    ValidationError,
    YAMLParseError,
)
from config.loader import ConfigLoader, ConfigSource, LocalConfigSource, S3ConfigSource
from config.merger import ConfigMerger
from config.models.merged_models import (
    AgentConfig,
    AgentsSection,
    ApiSection,
    AuditSection,
    DeploymentSection,
    InfrastructureSection,
    LambdaConfig,
    MergedConfig,
    OpenSearchConfig,
    PipelineConfig,
    PipelinesSection,
)
from config.models.yaml_models import (
    CognitoConfig,
    CognitoInitialUser,
    DeploymentConfigYAML,
    EnvironmentConfig,
)
from config.validator import ConfigValidator

__all__ = [
    # Main interface
    "ConfigManager",
    # Errors
    "ConfigurationError",
    "YAMLParseError",
    "ValidationError",
    "SourceNotFoundError",
    # Loader
    "ConfigSource",
    "LocalConfigSource",
    "S3ConfigSource",
    "ConfigLoader",
    # Merger
    "ConfigMerger",
    # Validator
    "ConfigValidator",
    # Defaults
    "get_code_defaults",
    # YAML Models
    "CognitoInitialUser",
    "CognitoConfig",
    "EnvironmentConfig",
    "DeploymentConfigYAML",
    # Merged Models
    "DeploymentSection",
    "OpenSearchConfig",
    "LambdaConfig",
    "InfrastructureSection",
    "AuditSection",
    "ApiSection",
    "PipelineConfig",
    "PipelinesSection",
    "AgentConfig",
    "AgentsSection",
    "MergedConfig",
]
