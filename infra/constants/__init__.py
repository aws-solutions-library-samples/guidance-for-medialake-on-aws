"""Constants used throughout the Media Lake CDK application.

Infrastructure patterns, naming conventions, and AWS-specific constants.
For configurable values (sizes, timeouts, retention), see base-config.json.
All CDK constructs and stacks should import patterns from this file.

This package was split from a single ``constants.py`` module. Every symbol is
re-exported here, so ``from constants import X`` keeps working unchanged. The
definitions live in private submodules grouped by domain:

    _core            Application, Environment, ResourceNames, DEFAULT_TAGS
    _infrastructure  Lambda, S3, CloudFront, IAM, ApiGateway, DynamoDB, ...
    _auth            SSMPaths
    _layers          BuildPlaceholders, LifecycleConfig, LambdaLayers
    _notifications   Notifications, WebSocket
    _deploy          NodeLambdaBuild, ConnectorBuild, DeployConfig, PreDeploymentValidation,
                     Deprovision
    _bedrock         BedrockModels (model standards, inference-profile table)
    _services/*      one module per service domain
"""

from __future__ import annotations

from constants._auth import (
    SSMPaths,
)
from constants._bedrock import BedrockModels
from constants._core import (
    DEFAULT_TAGS,
    SYNTH_ACCOUNT_ENV_VAR,
    Application,
    Environment,
    ResourceNames,
    is_unresolved_cdk_token,
    naming_account,
)
from constants._deploy import (
    ArtifactsBucket,
    ConnectorBuild,
    DeployConfig,
    Deprovision,
    NodeLambdaBuild,
    PreDeploymentValidation,
)
from constants._edge import Edge
from constants._events import EventsV2
from constants._infrastructure import (
    IAM,
    S3,
    VPC,
    ApiGateway,
    AssetStaging,
    CloudFront,
    CloudWatch,
    CodeBuild,
    DynamoDB,
    EnvVars,
    Lambda,
    LambdaPublishedVersion,
    VpcEndpoints,
)
from constants._layers import (
    BuildPlaceholders,
    LambdaLayers,
    LifecycleConfig,
)
from constants._notifications import (
    Notifications,
    WebSocket,
)
from constants._regions import Regions
from constants._services.agents import (
    AgentsServiceConstants,
)
from constants._services.assets import AssetService
from constants._services.cold_tier import (
    ColdTier,
)
from constants._services.collections import (
    CollectionsService,
)
from constants._services.config import ConfigService
from constants._services.connectors import (
    ConnectorService,
)
from constants._services.content_index import (
    ContentIndex,
)
from constants._services.dashboard import (
    DashboardServiceConstants,
)
from constants._services.entity_views import EntityViewDrift
from constants._services.identity_features import (
    IdentityFeatures,
)
from constants._services.integration import (
    IntegrationService,
)
from constants._services.model_runtime import (
    ModelRuntime,
)
from constants._services.models import (
    ModelsServiceConstants,
)
from constants._services.neptune import (
    NeptuneClusterSizing,
    NeptuneGraph,
    NeptuneServerlessProfiles,
)
from constants._services.nodes import (
    NodesService,
)
from constants._services.observability import (
    PlatformObservability,
)
from constants._services.opensearch import (
    OpenSearch,
)
from constants._services.permissions import (
    PermissionsService,
)
from constants._services.pipelines import (
    PipelinesService,
)
from constants._services.platform import (
    PlatformConsole,
    PlatformCost,
)
from constants._services.platform_buckets import PlatformBuckets
from constants._services.prompts import (
    PromptsService,
)
from constants._services.reports import Reports
from constants._services.reviews import (
    ReviewService,
)
from constants._services.schema import (
    SchemaService,
)
from constants._services.search import SearchService
from constants._services.service_identity import ServiceIdentity
from constants._services.templates import (
    TemplatesService,
)
from constants._services.tenants import (
    Tenants,
)
from constants._services.vectors import (
    Vectors,
)
from constants._services.web_search_features import (
    WebSearchFeatures,
)
from constants._services.webhooks import (
    WebhooksService,
)

__all__ = [
    "AgentsServiceConstants",
    "ApiGateway",
    "Application",
    "ArtifactsBucket",
    "AssetStaging",
    "BedrockModels",
    "BuildPlaceholders",
    "CloudFront",
    "CloudWatch",
    "CodeBuild",
    "ColdTier",
    "CollectionsService",
    "ConnectorBuild",
    "ConnectorService",
    "ContentIndex",
    "DEFAULT_TAGS",
    "DashboardServiceConstants",
    "DeployConfig",
    "Deprovision",
    "DynamoDB",
    "Edge",
    "EventsV2",
    "EnvVars",
    "Environment",
    "IAM",
    "IdentityFeatures",
    "IntegrationService",
    "WebhooksService",
    "Lambda",
    "LambdaLayers",
    "LambdaPublishedVersion",
    "LifecycleConfig",
    "ModelRuntime",
    "ModelsServiceConstants",
    "NeptuneClusterSizing",
    "NeptuneGraph",
    "NeptuneServerlessProfiles",
    "NodeLambdaBuild",
    "NodesService",
    "Notifications",
    "OpenSearch",
    "PermissionsService",
    "PipelinesService",
    "PlatformConsole",
    "PlatformCost",
    "PlatformObservability",
    "PreDeploymentValidation",
    "PromptsService",
    "Regions",
    "PlatformBuckets",
    "Reports",
    "ResourceNames",
    "ReviewService",
    "S3",
    "SSMPaths",
    "ConfigService",
    "AssetService",
    "SearchService",
    "ServiceIdentity",
    "SchemaService",
    "EntityViewDrift",
    "TemplatesService",
    "Tenants",
    "VPC",
    "Vectors",
    "VpcEndpoints",
    "WebSearchFeatures",
    "WebSocket",
    "is_unresolved_cdk_token",
    "naming_account",
    "SYNTH_ACCOUNT_ENV_VAR",
]
