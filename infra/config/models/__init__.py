"""Pydantic models for configuration validation.

This package contains all Pydantic models used for configuration validation:

- yaml_models: Models for deploy-config.yaml validation
- merged_models: Models for the final merged configuration

All models use Pydantic v2 with STRICT mode (extra="forbid") to catch
unexpected fields early.
"""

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
    VALID_AWS_REGIONS,
    CognitoConfig,
    CognitoInitialUser,
    DeploymentConfigYAML,
    EnvironmentConfig,
)

__all__ = [
    # YAML models
    "CognitoInitialUser",
    "CognitoConfig",
    "EnvironmentConfig",
    "DeploymentConfigYAML",
    "VALID_AWS_REGIONS",
    # Merged models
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
