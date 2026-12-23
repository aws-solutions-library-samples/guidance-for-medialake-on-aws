#!/usr/bin/env python3
"""
AWS CDK application entry point for Media Lake infrastructure.

This application deploys the Media Lake infrastructure for ALL environments
defined in deploy-config.yaml. Each environment gets its own set of stacks
with environment-specific naming using prefixes from config (e.g., medialake-dev-AuthStack).

Configuration:
    The application uses a 3-layer configuration hierarchy:
    1. Code defaults (config/defaults.py)
    2. Shared base (base-config.json)
    3. Environment overrides ({env}/base-config/config.json)

    Environment definitions are in deploy-config.yaml.
    Stack naming uses resource_prefix from deployment config (e.g., "ml2").

Usage:
    # Deploy all stacks for all environments
    cdk deploy --all

    # Deploy specific environment stacks
    cdk deploy "medialake-dev-*"
    cdk deploy "medialake-prod-*"

    # Deploy specific stack for specific environment
    cdk deploy medialake-dev-UIStack
    cdk deploy medialake-prod-AuthStack

    # Only some environments (comma-separated; default: every environment)
    cdk deploy --all -c environment=dev

    Custom domains and WAF are configured PER ENVIRONMENT in deploy-config.yaml
    (cloudfront.custom_domain, cloudfront.waf). Each environment gets a
    {prefix}-{env}-EdgeStack in us-east-1 for its CloudFront WAF WebACL and
    certificate, whatever its aws_region — so us-east-1 must be CDK-bootstrapped.

Context Parameters:
    environment: Comma-separated environment names to synthesize (optional)
    cognito_user_pool_id: Cognito User Pool ID (optional, overrides per-env config)
    cognito_user_pool_client_id: Cognito User Pool Client ID (optional)
    cognito_identity_pool_id: Cognito Identity Pool ID (optional)
    api_endpoint: API Gateway endpoint URL (optional)
    (custom_domain_name, hosted_zone_id, hosted_zone_name, certificate_arn and
    web_acl_arn are no longer accepted: set cloudfront.custom_domain and
    cloudfront.waf in deploy-config.yaml.)
"""

# ruff: noqa: E402
#   ^ This module's import ORDER is load-bearing (see normalize_cwd() below), so
#     imports deliberately follow a statement. E402 would flag every one of them.

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

# MUST run before `import aws_cdk`: importing the CDK spawns the jsii Node
# kernel as a CHILD PROCESS, and asset staging (Code.from_asset, entry=...) is
# resolved over there, against the cwd the child inherited at spawn time. A
# chdir after this import would fix Python's cwd and leave the kernel resolving
# ~116 repo-root-relative asset paths against the invocation directory —
# "Cannot find asset at <cwd>/layers". Anchoring first is what makes `cdk`
# work from any directory. See infra/repo_paths.py.
from repo_paths import REPO_ROOT, normalize_cwd

normalize_cwd()

# isort: split
# ^ pins the boundary: without it the import sorter hoists `aws_cdk` above the
# anchor above, which would silently reinstate the bug for anyone invoking cdk
# from outside the repo root. tests/test_repo_paths.py asserts the order too.
import aws_cdk as cdk
import jsii
from aws_cdk import IAspect
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs

import connector_versions
from config import ConfigManager
from config.deploy_selection import (
    CloudFrontInputs,
    resolve_cloudfront_inputs,
    resolve_environment_account,
    select_environments,
)
from config.errors import ConfigurationError

# Import configuration system
from config.limits import DeploymentLimits
from config.models.merged_models import MergedConfig
from config.models.yaml_models import (
    AssetVersionsConfig,
    ConnectorsConfig,
    ConnectorSyncConfig,
    DownloadsConfig,
    MediaConvertConfig,
    NeptuneConfig,
    ReframeConfig,
    WebhooksConfig,
)
from config.source_info import resolve_source_info
from constants import (
    VPC,
    ApiGateway,
    BedrockModels,
    CloudWatch,
    ConnectorBuild,
    Edge,
    EnvVars,
    EventsV2,
    Regions,
    ServiceIdentity,
    VpcEndpoints,
)
from constants import OpenSearch as OsConst
from constructs import IConstruct
from constructs.access_logging import ServerAccessLoggingAspect
from constructs.compute.lambda_settings import LambdaSettings
from constructs.compute.platform_api_address import (
    hand_out_api_address,
    register_api_address_handout,
)
from constructs.compute.sdk_retry import SdkRetryDefaults
from constructs.compute.service_caller_tags import ServiceCallerTags
from constructs.core.domain_tags import DomainTagAspect
from constructs.core.private_access import register_private_deployment
from constructs.core.vpc_import import register_subnet_count
from constructs.data.eventsv2 import EventsV2PublishGrantMirror
from nag import apply_nag
from space_sync import spaces_exclude_examples, sync_spaces
from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
from stacks.api_stack import ApiStack, ApiStackProps
from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.audit_service_stack import AuditServiceStack, AuditServiceStackProps
from stacks.auth_api_service_stack import AuthApiServiceStack, AuthApiServiceStackProps
from stacks.auth_stack import (
    AuthStack,
    AuthStackProps,
    EmailTemplateConfig,
    FederatedIdPProps,
    InitialUserConfig,
)
from stacks.authorization_stack import AuthorizationStack, AuthorizationStackProps
from stacks.collections_service_stack import (
    CollectionsServiceStack,
    CollectionsServiceStackProps,
)
from stacks.config_service_stack import ConfigServiceStack, ConfigServiceStackProps
from stacks.conformed_view_stack import ConformedViewStack, ConformedViewStackProps
from stacks.connector_build_stack import ConnectorBuildStack, ConnectorBuildStackProps
from stacks.connector_service_stack import ConnectorServiceStack, ConnectorServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps, ExistingNetworkProps
from stacks.dashboard_service_stack import DashboardServiceStack, DashboardServiceStackProps
from stacks.data_plane_stack import DataPlaneStack, DataPlaneStackProps
from stacks.deprovision_stack import DeprovisionStack, DeprovisionStackProps
from stacks.edge_stack import EdgeStack, EdgeStackProps
from stacks.entity_service_stack import EntityServiceStack, EntityServiceStackProps
from stacks.index_service_stack import IndexServiceStack, IndexServiceStackProps
from stacks.initial_user_stack import InitialUserStack, InitialUserStackProps
from stacks.integration_service_stack import IntegrationServiceStack, IntegrationServiceStackProps
from stacks.layer_build_stack import LayerBuildStack, LayerBuildStackProps
from stacks.mcp_access_stack import McpAccessStack, McpAccessStackProps
from stacks.model_runtime_stack import ModelRuntimeStack, ModelRuntimeStackProps
from stacks.models_service_stack import ModelsServiceStack, ModelsServiceStackProps
from stacks.node_build_stack import NodeBuildStack, NodeBuildStackProps, NodeLambdaBuildDef
from stacks.nodes_service_stack import NodesServiceStack, NodesServiceStackProps
from stacks.notifications_api_service_stack import (
    NotificationsApiServiceStack,
    NotificationsApiServiceStackProps,
)
from stacks.notifications_stack import NotificationsStack, NotificationsStackProps
from stacks.permissions_service_stack import PermissionsServiceStack, PermissionsServiceStackProps
from stacks.pipeline_hydration_stack import (
    PipelineHydrationStack,
    PipelineHydrationStackProps,
)
from stacks.pipeline_node_build_stack import (
    PipelineNodeBuildStack,
    PipelineNodeBuildStackProps,
)
from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps
from stacks.platform_console_service_stack import (
    PlatformConsoleServiceStack,
    PlatformConsoleServiceStackProps,
)
from stacks.pre_deployment_validation_stack import (
    PreDeploymentValidationStack,
    PreDeploymentValidationStackProps,
)
from stacks.prompts_service_stack import PromptsServiceStack, PromptsServiceStackProps
from stacks.review_service_stack import ReviewServiceStack, ReviewServiceStackProps
from stacks.schema_service_stack import SchemaServiceStack, SchemaServiceStackProps
from stacks.search_service_stack import SearchServiceStack, SearchServiceStackProps
from stacks.teams_service_stack import TeamsServiceStack, TeamsServiceStackProps
from stacks.templates_service_stack import TemplatesServiceStack, TemplatesServiceStackProps
from stacks.tenants_service_stack import TenantsServiceStack, TenantsServiceStackProps
from stacks.uploads_service_stack import UploadsServiceStack, UploadsServiceStackProps
from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps
from stacks.users_service_stack import UsersServiceStack, UsersServiceStackProps
from stacks.webhooks_service_stack import WebhooksServiceStack, WebhooksServiceStackProps
from stacks.websocket_transport_stack import (
    WebsocketTransportStack,
    WebsocketTransportStackProps,
)
from synthesizer import build_stack_synthesizer
from synthesizer import describe as describe_synthesizer


def _discover_connector_versions(connector_type: str, limit: int) -> list[str]:
    """Discover the most-recent connector source versions to build (newest-first, capped).

    Scans ``extensions/connectors/<type>/`` for ``MAJOR.MINOR.PATCH`` version dirs and returns
    the ``limit`` newest by semver. This keeps the last N versions as deployable artifacts so the
    upgrade/rollback API has real targets, while the cap (ConnectorBuild.MAX_RETAINED_VERSIONS)
    prevents the artifact bucket/catalog from growing unbounded. Controlled via the repo: add or
    remove a version dir and it's built (or drops out) on the next deploy.

    A version dir without ``template.yaml`` is skipped with a warning, and one with it but
    missing other build inputs fails synth (``connector_versions.py``), so neither reaches
    the CodeBuild job.
    """
    base = Path(__file__).parent.parent / "extensions" / "connectors" / connector_type
    return connector_versions.discover(base, limit)


@dataclass
class EnvironmentStacks:
    """Container for all stacks in an environment."""

    validation: PreDeploymentValidationStack
    layer_build: LayerBuildStack
    connector_build: ConnectorBuildStack
    node_build: NodeBuildStack
    pipeline_node_build: PipelineNodeBuildStack
    connector_service: ConnectorServiceStack
    auth: AuthStack
    authorization: AuthorizationStack
    api: ApiStack
    users_service: UsersServiceStack
    config_service: ConfigServiceStack
    notifications: NotificationsStack
    ui: UserInterfaceStack
    core: CoreStack
    data_plane: DataPlaneStack
    audit_service: AuditServiceStack
    asset_service: AssetServiceStack
    entity_service: EntityServiceStack
    search_service: SearchServiceStack
    pipelines_service: PipelinesServiceStack
    permissions_service: PermissionsServiceStack
    tenants_service: TenantsServiceStack
    teams_service: TeamsServiceStack
    prompts_service: PromptsServiceStack
    templates_service: TemplatesServiceStack
    schema_service: SchemaServiceStack
    index_service: IndexServiceStack
    integration_service: IntegrationServiceStack
    platform_console_service: PlatformConsoleServiceStack
    dashboard_service: DashboardServiceStack
    models_service: ModelsServiceStack | None = None
    model_runtime: ModelRuntimeStack | None = None
    nodes_service: NodesServiceStack | None = None
    agents_service: AgentsServiceStack | None = None
    pipeline_hydration: PipelineHydrationStack | None = None
    deprovision: DeprovisionStack | None = None
    initial_user: InitialUserStack | None = None
    review_service: ReviewServiceStack | None = None
    edge: EdgeStack | None = None
    webhooks_service: WebhooksServiceStack | None = None


def _existing_network_props(config: "MergedConfig | None") -> ExistingNetworkProps | None:
    """``network.existing_vpc`` as CoreStack's plain props, or None for a created VPC."""
    if config is None or config.network.existing_vpc is None:
        return None
    existing = config.network.existing_vpc
    return ExistingNetworkProps(
        vpc_id=existing.vpc_id,
        private_subnet_ids=list(existing.private_subnet_ids),
        model_subnet_ids=list(existing.model_subnet_ids),
        model_subnet_cidrs=list(existing.model_subnet_cidrs),
        model_subnet_mask=existing.model_subnet_mask,
        models_use_private_subnets=existing.models_use_private_subnets,
        endpoints=config.network.endpoints.enabled(),
        flow_logs=config.network.flow_logs_enabled,
    )


def create_environment_stacks(
    app: cdk.App,
    environment: str,
    region: str,
    resource_prefix: str,
    cloudfront_inputs: CloudFrontInputs,
    initial_user: InitialUserConfig | None,
    email_template: EmailTemplateConfig | None,
    config: "MergedConfig | None" = None,
    lambda_log_retention: "logs.RetentionDays | None" = None,
    vpc_flow_log_retention: "logs.RetentionDays | None" = None,
    federated_idps: "list[FederatedIdPProps] | None" = None,
    account: str | None = None,
) -> EnvironmentStacks:
    """Create all stacks for a single environment.

    Args:
        app: CDK App instance
        environment: Environment name (dev, stg, prod)
        region: AWS region for this environment
        resource_prefix: Resource prefix for naming (e.g., "ml2")
        cloudfront_inputs: Per-environment custom domain / BYO WAF ACL
        initial_user: Optional initial user configuration for Cognito
        email_template: Optional email template configuration for Cognito invitation emails
        config: Validated MergedConfig for this environment (used for OpenSearch sizing, etc.)
        lambda_log_retention: CloudWatch log retention for Lambda log groups (from config)
        vpc_flow_log_retention: CloudWatch log retention for VPC flow logs (from config)
        account: AWS account for every stack (bound account_id or the caller's)

    Returns:
        EnvironmentStacks containing all created stacks
    """
    # Private/model subnet count for this deployment: VPC.AZ_COUNT for a created
    # VPC, the configured 2 or 3 for an existing one. Registered before any stack
    # exists so CoreStack and every consumer read the same number.
    register_subnet_count(
        resource_prefix=resource_prefix,
        environment=environment,
        count=config.network.subnet_count if config else VPC.AZ_COUNT,
    )
    # The private-deployment switch (network.private_deployment): the REST API and the
    # web UI go private together. Registered the same way, for the same reason: a
    # private API changes how every
    # function that calls the shared API is attached to the VPC.
    private_on = bool(config and config.network.private_deployment.enabled)
    register_private_deployment(
        resource_prefix=resource_prefix,
        environment=environment,
        enabled=private_on,
    )
    # Every function that can read a release flag is handed the shared API's address.
    # Registered here, before any stack exists, so LambdaFactory gives it to each
    # function it builds; the per-stack loop below covers the functions it does not.
    register_api_address_handout(resource_prefix=resource_prefix, environment=environment)
    # Stack name prefix: {resource_prefix}-{environment} (e.g., "mlake-dev")

    stack_prefix = f"{resource_prefix}-{environment}"

    # Lambda concurrency settings for every LambdaFactory in this environment's
    # stacks (constructs/compute/lambda_settings.py).
    if config is not None:
        LambdaSettings(
            app,
            resource_prefix=resource_prefix,
            environment=environment,
            lambda_config=config.infrastructure.lambda_config,
        )

    # Event bus name for cross-service event publishing
    event_bus_name = f"{resource_prefix}-{environment}-events"

    # Count limits, one carrier for every stack that enforces one.
    deployment_limits = (
        DeploymentLimits.from_deployment(config.deployment) if config else DeploymentLimits()
    )

    # Create CDK environment
    env = cdk.Environment(account=account, region=region)
    custom_domain = cloudfront_inputs.custom_domain
    custom_domain_name = cloudfront_inputs.domain_name

    # Create the Pre-Deployment Validation stack FIRST
    # This stack cleans up conflicting CloudWatch Log Groups before deployment
    # All other stacks MUST depend on this stack
    validation_stack = PreDeploymentValidationStack(
        app,
        f"{stack_prefix}-deployment-validation",
        props=PreDeploymentValidationStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            log_retention=lambda_log_retention,
        ),
        env=env,
        description=f"Media Lake pre-deployment validation ({environment})",
    )

    # Create the Layer Build stack
    layer_build_stack = LayerBuildStack(
        app,
        f"{stack_prefix}-LayerBuildStack",
        props=LayerBuildStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
        description=f"Media Lake Lambda layer build infrastructure ({environment})",
    )
    layer_build_stack.add_dependency(validation_stack)

    # Create the Core stack (VPC, security groups, KMS)
    core_stack = CoreStack(
        app,
        f"{stack_prefix}-CoreStack",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            vpc_flow_log_retention=vpc_flow_log_retention,
            alarm_email=(config.deployment.alarm_email if config else None),
            existing_network=_existing_network_props(config),
            extra_endpoints=config.network.endpoints.enabled_extra() if config else [],
            private_deployment=private_on,
        ),
        env=env,
        description=f"Media Lake core infrastructure ({environment})",
    )
    core_stack.add_dependency(validation_stack)
    # LayerBuildStack writes its layers into the `artifacts` bucket that CoreStack owns,
    # and finds it by DETERMINISTIC NAME (never a CloudFormation reference), so CDK cannot
    # see the edge and would schedule the two stacks in parallel: on a fresh account the
    # layer builds then fail on a bucket that does not exist yet, and `cdk deploy --all`
    # abandons the 40+ stacks queued behind them. The same name-only lookup is why the
    # logs bucket (also CoreStack) has to exist before any bucket with access logging.
    #
    # Declared AFTER core_stack exists (a dependency needs both ends). Asserted by
    # tests/unit/test_layer_build_logging_ordering.py — the edge is invisible to CDK,
    # so nothing but that test stops a future cleanup from removing it and breaking
    # every greenfield deploy again.
    layer_build_stack.add_dependency(core_stack)

    # Create the Data Plane stack (EventBridge, OpenSearch)
    os_config = config.infrastructure.opensearch if config else None
    # No config (bare synth) → the default `dev` profile.
    neptune_config = config.neptune if config else NeptuneConfig()
    # No config (bare synth) → the shipped download defaults (5-day zips, 1 h URLs).
    downloads_config = config.downloads if config else DownloadsConfig()
    # No config (bare synth) → keep 10 source versions.
    asset_versions_env = (config.asset_versions if config else AssetVersionsConfig()).lambda_env()
    # No config (bare synth) → 2 concurrent Inference feeds, the account quota floor.
    mediaconvert_config = config.mediaconvert if config else MediaConvertConfig()
    # No config (bare synth) → reframing on, the shipped behaviour.
    reframe_enabled = (config.reframe if config else ReframeConfig()).enabled
    # No config (bare synth) → webhooks on, with the default retention.
    webhooks_config = config.webhooks if config else WebhooksConfig()
    data_plane_stack = DataPlaneStack(
        app,
        f"{stack_prefix}-DataPlaneStack",
        props=DataPlaneStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            core=core_stack,
            working_artifact_expiration_days=(
                config.infrastructure.s3.working_artifact_expiration_days if config else None
            ),
            webhook_retention_days=(
                webhooks_config.delivery_retention_days if webhooks_config.enabled else None
            ),
            downloads_zip_retention_days=downloads_config.zip_retention_days,
            downloads_zip_transitions=tuple(
                (t.storage_class, t.after_days) for t in downloads_config.zip_transitions
            ),
            downloads_abort_incomplete_multipart_days=(
                downloads_config.abort_incomplete_multipart_days
            ),
            mediaconvert_max_concurrent_feeds=mediaconvert_config.max_concurrent_feeds,
            reframe_enabled=reframe_enabled,
            data_node_count=os_config.data_node_count if os_config else 1,
            data_node_type=os_config.data_node_type if os_config else "t3.medium.search",
            master_node_count=os_config.master_node_count or 0 if os_config else 0,
            master_node_type=os_config.master_node_type if os_config else None,
            volume_size_gb=os_config.volume_size_gb if os_config else 100,
            availability_zone_count=os_config.availability_zone_count if os_config else 1,
            # Neptune Serverless sizing from the environment's `neptune` block
            # (profile + overrides).
            neptune_sizing=neptune_config.resolve(),
            neptune_engine_version=neptune_config.engine_version,
            # Warm-tier cost-fact lifecycle. Config-driven so dev keeps days
            # where production keeps months.
            cost_warm_hot_days=(config.cost_retention.warm_hot_days if config else 30),
            cost_warm_total_days=(config.cost_retention.warm_total_days if config else 90),
            # Invocations fast tier lifecycle. Separate from the cost windows: cost
            # aggregates stay searchable for a chargeback cycle, while an invocation
            # list is a live operational view whose long tail lives in Iceberg.
            invocations_warm_hot_days=(
                config.cost_retention.invocations_warm_hot_days if config else 30
            ),
            invocations_warm_total_days=(
                config.cost_retention.invocations_warm_total_days if config else 90
            ),
            # Account-level singleton; see CostRetentionSection.register_glue_catalog.
            # Without it Athena cannot read the cold tier at all, and the cold-tier
            # provisioner cannot evolve a schema either. The resource adopts an
            # existing catalog rather than failing, so it is safe in every
            # environment.
            register_cold_tier_glue_catalog=(
                config.cost_retention.register_glue_catalog if config else True
            ),
            # Search-telemetry retention. Config-driven for the same
            # reason as the cost tiers, plus one specific to this stream: fine-tuning a ranking
            # model on implicit judgements wants a far longer history than measuring quality does.
            search_telemetry_hot_days=(
                config.search_telemetry.retention_hot_days
                if config
                else OsConst.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS
            ),
            search_telemetry_total_days=(
                config.search_telemetry.retention_total_days
                if config
                else OsConst.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS
            ),
            # Audit retention is a compliance choice per deployment (``audit`` config).
            audit_index_hot_days=(
                config.audit.index_hot_days if config else OsConst.ACTIVITY_EVENTS_DEFAULT_HOT_DAYS
            ),
            audit_index_retention_days=(
                config.audit.index_retention_days
                if config
                else OsConst.ACTIVITY_EVENTS_DEFAULT_TOTAL_DAYS
            ),
        ),
        env=env,
        description=f"Media Lake data plane ({environment})",
    )
    data_plane_stack.add_dependency(core_stack)
    data_plane_stack.add_dependency(validation_stack)
    data_plane_stack.add_dependency(layer_build_stack)

    # Create the Pipeline Node Build stack (CodeBuild project that packages
    # pipeline-node handlers into per-node ``handler.zip`` artifacts plus the
    # five SSM parameters per node version consumed by the NodeCatalogSeeder
    # custom resource in NodesServiceStack). The CodeBuild trigger custom
    # resource must report SUCCEEDED before the seeder runs.
    pipeline_node_build_stack = PipelineNodeBuildStack(
        app,
        f"{stack_prefix}-PipelineNodeBuildStack",
        props=PipelineNodeBuildStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
        description=f"Media Lake pipeline-node CodeBuild infrastructure ({environment})",
    )
    pipeline_node_build_stack.add_dependency(data_plane_stack)
    pipeline_node_build_stack.add_dependency(layer_build_stack)

    # Create the Connector Build stack
    connector_build_stack = ConnectorBuildStack(
        app,
        f"{stack_prefix}-ConnectorBuildStack",
        props=ConnectorBuildStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            trigger_builds=True,
            connector_versions={
                ct: versions
                for ct in ConnectorBuild.CONNECTOR_TYPES
                if (
                    versions := _discover_connector_versions(
                        ct, ConnectorBuild.MAX_RETAINED_VERSIONS
                    )
                )
            },
            log_retention=lambda_log_retention,
        ),
        env=env,
        description=f"Media Lake connector build infrastructure ({environment})",
    )
    connector_build_stack.add_dependency(validation_stack)
    # Same race as LayerBuildStack: it writes into the `artifacts` bucket created in
    # CoreStack (resolved by name, not by CloudFormation reference), so CoreStack must
    # deploy first.
    connector_build_stack.add_dependency(core_stack)

    # Create the Node.js Lambda Build stack
    node_build_stack = NodeBuildStack(
        app,
        f"{stack_prefix}-NodeBuildStack",
        props=NodeBuildStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            lambda_builds=[
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="models-api",
                    source_path="backend/src/models",
                    entry_point="api/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="catalog-sync",
                    source_path="backend/src/models",
                    entry_point="workers/catalog-sync/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="async-job-worker",
                    source_path="backend/src/models",
                    entry_point="workers/async-job-worker/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="cost-aggregator",
                    source_path="backend/src/models",
                    entry_point="workers/cost-aggregator/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="async-job-dlq",
                    source_path="backend/src/models",
                    entry_point="workers/async-job-dlq/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="async-job-sweeper",
                    source_path="backend/src/models",
                    entry_point="workers/async-job-sweeper/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="async-job-wake",
                    source_path="backend/src/models",
                    entry_point="workers/async-job-wake/index",
                ),
                NodeLambdaBuildDef(
                    service_name="models",
                    function_name="transfer-broker",
                    source_path="backend/src/models",
                    entry_point="workers/transfer-broker/index",
                ),
            ],
            trigger_builds=True,
            log_retention=lambda_log_retention,
        ),
        env=env,
        description=f"Media Lake Node.js Lambda build infrastructure ({environment})",
    )
    node_build_stack.add_dependency(data_plane_stack)
    node_build_stack.add_dependency(validation_stack)
    # Same name-only lookup of the CoreStack `artifacts` bucket as above.
    node_build_stack.add_dependency(core_stack)

    # Create the authentication stack
    auth_stack = AuthStack(
        app,
        f"{stack_prefix}-AuthStack",
        props=AuthStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            custom_domain_name=custom_domain_name,
            initial_user=initial_user,
            email_template=email_template,
            log_retention=lambda_log_retention,
            federated_idps=federated_idps,
            mfa=config.cognito.mfa,
            password_min_length=config.cognito.password_min_length,
            waf_enabled=config.cognito.waf.enabled,
            waf_rate_limit_per_5min=config.cognito.waf.rate_limit_per_5min,
            waf_logging_enabled=config.cognito.waf.logging.enabled,
            waf_log_retention_days=config.cognito.waf.logging.retention_days,
        ),
        env=env,
        description=f"Media Lake authentication infrastructure ({environment})",
    )
    auth_stack.add_dependency(validation_stack)
    auth_stack.add_dependency(layer_build_stack)

    # Create the authorization stack
    authorization_stack = AuthorizationStack(
        app,
        f"{stack_prefix}-AuthorizationStack",
        props=AuthorizationStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            enable_avp=True,
        ),
        env=env,
        description=f"Media Lake authorization with AVP ({environment})",
    )
    authorization_stack.add_dependency(validation_stack)
    authorization_stack.add_dependency(auth_stack)

    # Create the API Gateway stack (thin — gateway, WAF, authorizer only)
    authorizer_provisioned_concurrency = (
        config.infrastructure.lambda_config.provisioned_concurrency.resolve(
            "custom-authorizer", "authorizer"
        )
        if config
        else ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY
    )
    authorizer_reserved_concurrency = (
        config.infrastructure.lambda_config.reserved_concurrency.resolve(
            "custom-authorizer", "authorizer"
        )
        if config
        else None
    )
    api_stack = ApiStack(
        app,
        f"{stack_prefix}-ApiStack",
        props=ApiStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            enable_waf=True,
            deploy_api=True,
            use_custom_authorizer=True,
            # AVP policy store ID is resolved from SSM inside ApiStack (published
            # by AuthorizationStack) — no direct cross-stack ref / export needed.
            enable_avp=authorization_stack.policy_store is not None,
            # AC #3: the authorizer emits authorization-decision audit
            # events to the shared bus (name is deterministic, matches the bus
            # created by DataPlaneStack).
            event_bus_name=event_bus_name,
            # Per-environment metering switch (api.rate_limiting_enabled), off
            # by default. Metering is a capacity backstop, not part of the
            # security boundary — enable per environment once traffic is known.
            rate_limiting_enabled=(config.api.rate_limiting_enabled if config else False),
            caller_proof_required=(tuple(config.api.caller_proof_required) if config else ("*",)),
            # Authorizer concurrency from the provisioned- and reserved-concurrency
            # hierarchies (infrastructure.lambda.*_concurrency, category "authorizer").
            authorizer_provisioned_concurrency=authorizer_provisioned_concurrency,
            authorizer_reserved_concurrency=authorizer_reserved_concurrency,
        ),
        env=env,
        description=f"Media Lake API Gateway ({environment})",
    )
    api_stack.add_dependency(validation_stack)
    api_stack.add_dependency(auth_stack)
    api_stack.add_dependency(authorization_stack)
    api_stack.add_dependency(layer_build_stack)

    # Create the Config Service stack (owns /config resources + config DynamoDB table)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    # Cross-stack table names use deterministic ResourceNames.table_name()
    config_service_stack = ConfigServiceStack(
        app,
        f"{stack_prefix}-ConfigServiceStack",
        props=ConfigServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Configuration Service ({environment})",
    )
    config_service_stack.add_dependency(validation_stack)
    config_service_stack.add_dependency(api_stack)
    config_service_stack.add_dependency(layer_build_stack)

    # Create the Index Service stack (owns /indexes API + 3 workers + EventBridge rules)
    # SSM-based lookups from: api_stack (authorizer, REST API), core (VPC, SGs),
    # data_plane (OpenSearch, S3 Vectors, EventBridge), layer_build (shared-utils, opensearch-client)
    # Cross-stack table names (config) use deterministic ResourceNames.table_name()
    index_service_stack = IndexServiceStack(
        app,
        f"{stack_prefix}-IndexServiceStack",
        props=IndexServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Index Service ({environment})",
    )
    index_service_stack.add_dependency(validation_stack)
    index_service_stack.add_dependency(data_plane_stack)
    index_service_stack.add_dependency(api_stack)
    index_service_stack.add_dependency(layer_build_stack)
    index_service_stack.add_dependency(core_stack)
    index_service_stack.add_dependency(config_service_stack)

    # Create the Users Service stack (owns /users and /me resources)
    # SSM-based lookups from: api_stack (authorizer, REST API), auth (Cognito)
    # Cross-stack table names (config) use deterministic ResourceNames.table_name()
    users_service_stack = UsersServiceStack(
        app,
        f"{stack_prefix}-UsersServiceStack",
        props=UsersServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            log_retention=lambda_log_retention,
        ),
        env=env,
        # (SO9598) is the AWS Guidance solution id, used for usage tracking.
        description=f"Media Lake Users Service ({environment}) (SO9598)",
    )
    users_service_stack.add_dependency(validation_stack)
    users_service_stack.add_dependency(api_stack)
    users_service_stack.add_dependency(layer_build_stack)
    users_service_stack.add_dependency(auth_stack)
    # Owns managed queues, whose dead-letter event source mappings target the
    # DLQ escalator in DataPlaneStack — the target function must exist first.
    users_service_stack.add_dependency(data_plane_stack)
    # NOTE: UsersServiceStack also depends on InitialUserStack for the
    # initial user email SSM parameter. This dependency is added after
    # InitialUserStack is created (below UIStack).

    # Create the Connector Service stack (owns /connectors resources + DynamoDB tables)
    connector_service_stack = ConnectorServiceStack(
        app,
        f"{stack_prefix}-ConnectorServiceStack",
        props=ConnectorServiceStackProps(
            environment=environment,
            event_bus_name=event_bus_name,
            resource_prefix=resource_prefix,
            log_retention=lambda_log_retention,
            # A poll connector's role decrypts its integration secret with this key.
            integrations_cmk_arn=(config.integrations.cmk_arn if config else ""),
            connector_sync=config.connector_sync if config else ConnectorSyncConfig(),
            connectors=config.connectors if config else ConnectorsConfig(),
            asset_versions_env=asset_versions_env,
        ),
        env=env,
        description=f"Media Lake Connector Service ({environment})",
    )
    connector_service_stack.add_dependency(validation_stack)
    connector_service_stack.add_dependency(api_stack)
    connector_service_stack.add_dependency(connector_build_stack)
    # Owns managed queues, whose dead-letter event source mappings target the
    # DLQ escalator in DataPlaneStack — the target function must exist first.
    connector_service_stack.add_dependency(data_plane_stack)

    # Create the shared WebSocket transport stack. Owns the WS API,
    # the websocket-connections table, and the RealtimePublishRequested
    # envelope fan-out. It publishes the WS endpoint at the SAME SSM path
    # NotificationsStack used, so consumers (UI, uploads, connectors) are
    # unchanged.
    #
    # Not created with network.private_deployment: an API Gateway WebSocket API cannot be
    # private, so it would be the one front door of a private deployment that
    # answers on the internet. The web app polls instead (it is built with no
    # WebSocket endpoint), and RealtimePublishRequested events have no consumer.
    websocket_transport_stack: WebsocketTransportStack | None = None
    if not private_on:
        websocket_transport_stack = WebsocketTransportStack(
            app,
            f"{stack_prefix}-WebsocketTransportStack",
            props=WebsocketTransportStackProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=event_bus_name,
                log_retention=lambda_log_retention,
            ),
            env=env,
            description=f"Media Lake WebSocket transport ({environment})",
        )
        websocket_transport_stack.add_dependency(validation_stack)
        websocket_transport_stack.add_dependency(auth_stack)
        websocket_transport_stack.add_dependency(data_plane_stack)
        # The WS stage enables access logging, which API Gateway refuses to create
        # until the account-level CloudWatch Logs role exists — provisioned only by
        # ApiStack. This edge is load-bearing on a brand-new account/region (see the
        # long note formerly on NotificationsStack).
        websocket_transport_stack.add_dependency(api_stack)

    # Create the notifications stack
    notifications_stack = NotificationsStack(
        app,
        f"{stack_prefix}-NotificationsStack",
        props=NotificationsStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            log_retention=lambda_log_retention,
        ),
        env=env,
        description=f"Media Lake notifications ({environment})",
    )
    notifications_stack.add_dependency(validation_stack)
    notifications_stack.add_dependency(auth_stack)
    notifications_stack.add_dependency(data_plane_stack)
    # The WebSocket stage enables ACCESS LOGGING (constructs/edge/websocket_api.py sets
    # CfnStage.access_log_settings for cdk-nag AwsSolutions-APIG1), and for a WebSocket
    # API — unlike an HTTP API — API Gateway refuses to create a stage with logging until
    # the ACCOUNT-LEVEL CloudWatch Logs role ARN is set:
    #
    #   CloudWatch Logs role ARN must be set in account settings to enable logging
    #   (Service: ApiGatewayV2, Status Code: 400)
    #
    # That account setting (AWS::ApiGateway::Account) is a per-account, per-REGION
    # singleton, and the one place this app provisions it is ApiStack, via
    # `cloud_watch_role=True` on the RestApi in constructs/edge/rest_api.py. Note
    # cdk.json sets `@aws-cdk/aws-apigateway:disableCloudWatchRole: true`, so nothing
    # creates it implicitly — that explicit True is the only source.
    #
    # Without this edge NotificationsStack became eligible off the three dependencies
    # above and ran BEFORE ApiStack. Measured on a dev account
    # (us-east-2, 2026-08-28): AuthorizationStack CREATE_COMPLETE 16:53:30,
    # NotificationsStack ROLLBACK_COMPLETE 16:53:51, <prefix>-dev-ApiStack did not exist at
    # all — the deploy aborted with it still queued — and `apigateway get-account` in
    # that region reported no cloudwatchRoleArn.
    #
    # It only reproduces on an account+region that has never had the setting written.
    # Once ApiStack has run once the value persists (deleting the stack does not clear
    # it), which is why every established environment deploys this stack happily and a
    # brand-new account does not.
    notifications_stack.add_dependency(api_stack)

    # The environment's us-east-1 edge: the CLOUDFRONT-scope WAF WebACL (AWS only
    # allows it in us-east-1) and, when a hosted zone but no certificate is
    # configured, a DNS-validated certificate (CloudFront only reads us-east-1 certs).
    # Created for every environment, whatever its aws_region, so there is one path.
    waf_config = config.cloudfront_edge.waf
    # MCP client access (Claude Desktop, Claude Code, Amazon Quick): the OAuth front and
    # the family app clients.
    from config.models.yaml_models import McpAccessConfig  # noqa: PLC0415

    mcp_access_config = config.mcp_access if config else McpAccessConfig()
    edge_props = EdgeStackProps(
        environment=environment,
        resource_prefix=resource_prefix,
        home_region=region,
        create_waf=waf_config.enabled and not cloudfront_inputs.web_acl_arn,
        rate_limit_per_5min=waf_config.rate_limit_per_5min,
        password_reset_rate_limit_per_5min=waf_config.password_reset_rate_limit_per_5min,
        waf_logging_enabled=waf_config.logging.enabled,
        waf_log_retention_days=waf_config.logging.retention_days,
        certificate_domain_name=(
            custom_domain.domain_name
            if custom_domain and not custom_domain.certificate_arn
            else None
        ),
        hosted_zone_id=custom_domain.hosted_zone_id if custom_domain else None,
        hosted_zone_name=custom_domain.hosted_zone_name if custom_domain else None,
        mcp_vendor_cidrs=tuple(mcp_access_config.vendor_cidrs) if mcp_access_config.enabled else (),
    )
    edge_stack = None
    # network.private_deployment replaces CloudFront, so there is no CLOUDFRONT-scope ACL or
    # us-east-1 certificate to make.
    if edge_props.has_resources and not private_on:
        edge_stack = EdgeStack(
            app,
            Edge.stack_name(resource_prefix, environment),
            props=edge_props,
            env=cdk.Environment(account=account, region=Edge.REGION),
            description=f"Media Lake us-east-1 CloudFront edge (WAF, certificate) ({environment})",
        )
        edge_stack.add_dependency(validation_stack)

    # Copy the Spaces into the UI source folder BEFORE the UI stack creates its source asset:
    # the asset packages and hashes ``frontend/`` as it is at that moment, so the copy is what
    # makes a changed Space change the hash and trigger the UI build. Every deploy path ends in
    # ``cdk synth``, so this covers all of them. A bad manifest fails the synth.
    sync_spaces(
        str(REPO_ROOT / "frontend"),
        exclude_examples=spaces_exclude_examples(
            app.node.try_get_context("spaces_exclude_examples"),
            config.deployment.spaces_exclude_examples if config else None,
        ),
    )

    # Create the user interface stack
    ui_stack = UserInterfaceStack(
        app,
        f"{stack_prefix}-UIStack",
        props=UserInterfaceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            friendly_name=config.deployment.friendly_name,
            ui_debounce_ms=config.deployment.ui_debounce_ms,
            poster_frame_seconds=config.deployment.poster_frame_seconds,
            max_review_subjects=deployment_limits.max_review_subjects,
            entity_trash_retention_days=(
                config.entities.trash.retention_days if config and config.entities else 30
            ),
            reframe_enabled=reframe_enabled,
            cognito_user_pool_id=app.node.try_get_context("cognito_user_pool_id"),
            cognito_user_pool_client_id=app.node.try_get_context("cognito_user_pool_client_id"),
            cognito_identity_pool_id=app.node.try_get_context("cognito_identity_pool_id"),
            api_endpoint=app.node.try_get_context("api_endpoint"),
            custom_domain_name=custom_domain_name,
            hosted_zone_id=custom_domain.hosted_zone_id if custom_domain else None,
            hosted_zone_name=custom_domain.hosted_zone_name if custom_domain else None,
            certificate_arn=custom_domain.certificate_arn if custom_domain else None,
            # BYO ACL when configured; WAF disabled attaches nothing. Otherwise the
            # ACL EdgeStack created is read from its us-east-1 SSM parameter.
            web_acl_arn=cloudfront_inputs.web_acl_arn if waf_config.enabled else None,
            mcp_access_enabled=mcp_access_config.enabled,
            private_deployment=config.network.private_deployment if private_on else None,
            websocket_enabled=websocket_transport_stack is not None,
            edge_web_acl_arn_parameter=(
                Edge.SSMPaths.cloudfront_waf_acl_arn(resource_prefix, environment)
                if edge_props.create_waf and not private_on
                else None
            ),
            edge_certificate_arn_parameter=(
                Edge.SSMPaths.cloudfront_certificate_arn(resource_prefix, environment)
                if edge_props.create_certificate and not private_on
                else None
            ),
            edge_region=Edge.REGION,
            edge_fingerprint=edge_props.fingerprint(),
            price_class=config.infrastructure.cloudfront.price_class,
            static_ttls=(
                config.infrastructure.cloudfront.default_ttl_seconds,
                config.infrastructure.cloudfront.min_ttl_seconds,
                config.infrastructure.cloudfront.max_ttl_seconds,
            ),
            enable_access_logging=True,
            # CoreStack now owns the centralized logs bucket; UIStack resolves it
            # by deterministic name (SSM/naming) rather than creating a duplicate.
            use_existing_logs_bucket=True,
            # CloudFront geo restriction (cdk-nag CFR1): off unless configured.
            geo_restriction_locations=(
                config.cloudfront_edge.geo_restriction.countries
                if config.cloudfront_edge.geo_restriction.enabled
                else None
            ),
            geo_restriction_type=config.cloudfront_edge.geo_restriction.restriction_type,
        ),
        env=env,
        description=f"Media Lake UI ({environment})",
    )
    ui_stack.add_dependency(validation_stack)
    ui_stack.add_dependency(auth_stack)
    ui_stack.add_dependency(api_stack)
    # UIStack resolves /{prefix}/{env}/notifications/websocket-endpoint at
    # CloudFormation deploy time (value_for_string_parameter). WebsocketTransportStack
    # now creates that SSM parameter (at the same path), so it must deploy first —
    # otherwise the dynamic reference fails with "Unable to fetch parameters".
    if websocket_transport_stack is not None:
        ui_stack.add_dependency(websocket_transport_stack)
    # The ACL/certificate ARNs are read from EdgeStack's SSM parameters, which
    # creates no CloudFormation edge — order it explicitly. It also makes
    # `cdk destroy` remove UIStack (releasing the ACL) before EdgeStack.
    if edge_stack is not None:
        ui_stack.add_dependency(edge_stack)

    # Create the Initial User stack (deploys AFTER UIStack so the CloudFront
    # domain SSM parameter exists when AdminCreateUser triggers the Custom
    # Message Lambda, ensuring the welcome email includes the login URL)
    initial_user_stack = None
    if initial_user:
        initial_user_stack = InitialUserStack(
            app,
            f"{stack_prefix}-InitialUserStack",
            props=InitialUserStackProps(
                environment=environment,
                resource_prefix=resource_prefix,
                initial_user=initial_user,
            ),
            env=env,
            description=f"Media Lake initial user provisioning ({environment})",
        )
        initial_user_stack.add_dependency(ui_stack)
        initial_user_stack.add_dependency(auth_stack)
        # UsersServiceStack reads initial user email from SSM (written by this stack)
        users_service_stack.add_dependency(initial_user_stack)

    # Create the Audit Service stack
    audit_service_stack = AuditServiceStack(
        app,
        f"{stack_prefix}-AuditServiceStack",
        props=AuditServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            record_retention_days=(
                config.audit.record_retention_days
                if config
                else OsConst.AUDIT_RECORD_DEFAULT_RETENTION_DAYS
            ),
            tenant_deletion=config.audit.tenant_deletion if config else "erase",
        ),
        env=env,
        description=f"Media Lake Audit Service ({environment})",
    )
    audit_service_stack.add_dependency(data_plane_stack)
    audit_service_stack.add_dependency(core_stack)
    audit_service_stack.add_dependency(api_stack)
    audit_service_stack.add_dependency(layer_build_stack)
    audit_service_stack.add_dependency(validation_stack)

    # Create the Review Service stack (owns /reviews API + async workers).
    # Self-contained: SSM lookups from api_stack (authorizer, REST API), core
    # (VPC, KMS, SGs), and data_plane (reviews table name/stream ARN, OpenSearch
    # endpoint + reviews category role). No cross-domain stack dependency.
    review_service_stack = ReviewServiceStack(
        app,
        f"{stack_prefix}-ReviewServiceStack",
        props=ReviewServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            limits=deployment_limits,
        ),
        env=env,
        description=f"Media Lake Review Service ({environment})",
    )
    review_service_stack.add_dependency(validation_stack)
    review_service_stack.add_dependency(core_stack)
    review_service_stack.add_dependency(data_plane_stack)
    review_service_stack.add_dependency(api_stack)
    review_service_stack.add_dependency(layer_build_stack)

    # Create the Asset Service stack (owns /assets resources + DynamoDB table + workers)
    # SSM-based lookups from: api_stack (authorizer, REST API), core (KMS key),
    # pipelines (executions-table-name, resolved at deploy time — see dependency below)
    asset_service_stack = AssetServiceStack(
        app,
        f"{stack_prefix}-AssetServiceStack",
        props=AssetServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            integrations_cmk_arn=(config.integrations.cmk_arn if config else ""),
            limits=deployment_limits,
            downloads_env=downloads_config.lambda_env(),
            asset_versions_env=asset_versions_env,
            reframe_enabled=reframe_enabled,
        ),
        env=env,
        description=f"Media Lake Asset Service ({environment})",
    )
    asset_service_stack.add_dependency(validation_stack)
    asset_service_stack.add_dependency(core_stack)
    asset_service_stack.add_dependency(data_plane_stack)
    asset_service_stack.add_dependency(api_stack)
    asset_service_stack.add_dependency(layer_build_stack)

    # Create the Entity Service stack (owns /entities API + Neptune graph access)
    # SSM-based lookups from: api_stack (authorizer, REST API), core (VPC, LambdaSG),
    # data_plane (Neptune endpoints, read/write roles), layer_build (neptune-client, domain-entities)
    entity_service_stack = EntityServiceStack(
        app,
        f"{stack_prefix}-EntityServiceStack",
        props=EntityServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            # The Entity Service is the single publisher of the
            # identity feature flags (it owns the domain and enforces them on the
            # request path), so it is the only stack that needs all three blocks.
            faces=config.faces if config else None,
            shots=config.shots if config else None,
            onnx=config.onnx if config else None,
            # Entity table retention/protection and Trash timing; model defaults when absent.
            **({"entities": config.entities} if config else {}),
            # AI view generation. Empty unless an operator names an alias in
            # their environment config, and empty means the path is not offered rather
            # than offered-and-always-falling-back.
            entity_view_model_alias=(config.agents.entity_view_model_alias if config else ""),
        ),
        env=env,
        description=f"Media Lake Entity Service ({environment})",
    )
    entity_service_stack.add_dependency(validation_stack)
    entity_service_stack.add_dependency(core_stack)
    entity_service_stack.add_dependency(data_plane_stack)
    entity_service_stack.add_dependency(api_stack)
    entity_service_stack.add_dependency(layer_build_stack)

    # Create the Search Service stack (owns the read-only /search API)
    # SSM-based lookups from: api_stack (authorizer, REST API), core (VPC, LambdaSG),
    # data_plane (OpenSearch endpoint + search FGAC role), layer_build (opensearch-client,
    # domain-search). Read-only — no datastore, no indexer (reads the assets-0001 index
    # projected by the Asset Service).
    search_service_stack = SearchServiceStack(
        app,
        f"{stack_prefix}-SearchServiceStack",
        props=SearchServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            intent_router_enabled=bool(config and config.intent_router.consult_on_query),
            capture_channel_ranks=bool(config and config.intent_router.capture_channel_ranks),
            intent_router_budget_ms=(config.intent_router.budget_ms if config else 8000),
        ),
        env=env,
        description=f"Media Lake Search Service ({environment})",
    )
    search_service_stack.add_dependency(validation_stack)
    search_service_stack.add_dependency(core_stack)
    search_service_stack.add_dependency(data_plane_stack)
    search_service_stack.add_dependency(api_stack)
    search_service_stack.add_dependency(layer_build_stack)
    # Deploy ordering only (no cross-stack reference): the default-search-profile
    # seed writes into the CONFIG table, looked up by name. With no edge between the
    # two stacks they deployed in parallel, and on a fresh install the seed ran
    # three minutes before the config table existed (test deployment, Oct 31 2026) — the
    # deploy succeeded with no default profile in Config, so Settings > Search and
    # the publish gate saw none.
    search_service_stack.add_dependency(config_service_stack)

    # Create the Platform Console / Service Health stack (owns /platform API)
    # SSM-based lookups from: api_stack (authorizer, REST API), core (VPC, LambdaSG),
    # data_plane (OpenSearch endpoint, Neptune read endpoint, console role),
    # layer_build (neptune-client, opensearch-client). Read-only by default.
    platform_console_service_stack = PlatformConsoleServiceStack(
        app,
        f"{stack_prefix}-PlatformConsoleServiceStack",
        props=PlatformConsoleServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Platform Console / Service Health ({environment})",
    )
    platform_console_service_stack.add_dependency(validation_stack)
    platform_console_service_stack.add_dependency(core_stack)
    platform_console_service_stack.add_dependency(data_plane_stack)
    platform_console_service_stack.add_dependency(api_stack)
    platform_console_service_stack.add_dependency(layer_build_stack)

    # Create the Pipelines Service stack (owns pipelines + executions DynamoDB tables)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    pipelines_service_stack = PipelinesServiceStack(
        app,
        f"{stack_prefix}-PipelinesServiceStack",
        props=PipelinesServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            limits=deployment_limits,
            step_log_retention_days=(config.pipelines.step_log_retention_days if config else None),
            sfn_logging_enabled=(config.pipelines.sfn_logging_enabled if config else None),
            # The deploy worker gates review_mode on
            # unattended_identities and injects the rest into node Lambdas.
            faces=config.faces if config else None,
            shots=config.shots if config else None,
            onnx=config.onnx if config else None,
            batch_gpu=config.batch_gpu if config else None,
            # Pipeline-state validation reads the bucket's expiration (overflow rule).
            working_artifact_expiration_days=(
                config.infrastructure.s3.working_artifact_expiration_days if config else None
            ),
        ),
        env=env,
        description=f"Media Lake Pipelines Service ({environment})",
    )
    pipelines_service_stack.add_dependency(validation_stack)
    pipelines_service_stack.add_dependency(core_stack)
    pipelines_service_stack.add_dependency(data_plane_stack)
    pipelines_service_stack.add_dependency(api_stack)
    pipelines_service_stack.add_dependency(layer_build_stack)

    # AssetServiceStack and EntityServiceStack both resolve
    # /{prefix}/{env}/pipelines/executions-table-name at CloudFormation deploy time
    # (value_for_string_parameter). PipelinesServiceStack creates that SSM parameter,
    # so it must deploy first — otherwise the dynamic reference fails with
    # "Unable to fetch parameters [...] from parameter store". Both consumer stacks are
    # defined earlier; the edges are declared here so the producer is already in scope,
    # matching the convention used elsewhere in this file.
    asset_service_stack.add_dependency(pipelines_service_stack)
    entity_service_stack.add_dependency(pipelines_service_stack)

    # Create the Permissions Service stack (owns /permissions API + DynamoDB table + worker)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    permissions_service_stack = PermissionsServiceStack(
        app,
        f"{stack_prefix}-PermissionsServiceStack",
        props=PermissionsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Permissions Service ({environment})",
    )
    permissions_service_stack.add_dependency(validation_stack)
    permissions_service_stack.add_dependency(api_stack)
    permissions_service_stack.add_dependency(layer_build_stack)
    # Owns managed queues, whose dead-letter event source mappings target the
    # DLQ escalator in DataPlaneStack — the target function must exist first.
    permissions_service_stack.add_dependency(data_plane_stack)
    # The initial-user seed (UsersServiceStack) grants platform-operators in the
    # Permissions table, so that table and its seeded sets must exist first.
    users_service_stack.add_dependency(permissions_service_stack)

    # Create the Auth API Service stack (owns /auth/api-keys management API)
    # SSM-based lookups from: api_stack (authorizer, REST API, api-keys table)
    auth_api_service_stack = AuthApiServiceStack(
        app,
        f"{stack_prefix}-AuthApiServiceStack",
        props=AuthApiServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Auth API Service ({environment})",
    )
    auth_api_service_stack.add_dependency(validation_stack)
    auth_api_service_stack.add_dependency(api_stack)
    auth_api_service_stack.add_dependency(layer_build_stack)
    # Owns a managed queue (the access projection's), whose dead-letter event source
    # mapping targets the DLQ escalator in DataPlaneStack — it must exist first.
    auth_api_service_stack.add_dependency(data_plane_stack)

    # Create the Tenants Service stack (owns /tenants API resource)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    # Cross-stack table names (config, users) use deterministic ResourceNames.table_name()
    tenants_service_stack = TenantsServiceStack(
        app,
        f"{stack_prefix}-TenantsServiceStack",
        props=TenantsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Tenants Service ({environment})",
    )
    tenants_service_stack.add_dependency(validation_stack)
    tenants_service_stack.add_dependency(api_stack)
    tenants_service_stack.add_dependency(layer_build_stack)

    # Collections Service stack — owns /collections + /collection-types plus the
    # indexer, relay, path-rewrite, saved-match, lifecycle, purge and erasure workers.
    # The collections table (its indexes and stream) lives in DataPlaneStack and is
    # resolved from SSM, so the dependency below is ordering-only.
    collections_service_stack = CollectionsServiceStack(
        app,
        f"{stack_prefix}-CollectionsServiceStack",
        props=CollectionsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Collections Service ({environment})",
    )
    collections_service_stack.add_dependency(validation_stack)
    collections_service_stack.add_dependency(api_stack)
    collections_service_stack.add_dependency(layer_build_stack)
    collections_service_stack.add_dependency(data_plane_stack)

    # Uploads Service stack (owns /uploads API + asset-uploads table). Wires the
    # consolidated Uploads API onto the shared REST API behind the single custom
    # authorizer, replacing the dead standalone HTTP-API-v2 upload system.
    uploads_service_stack = UploadsServiceStack(
        app,
        f"{stack_prefix}-UploadsServiceStack",
        props=UploadsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Uploads Service ({environment})",
    )
    uploads_service_stack.add_dependency(validation_stack)
    uploads_service_stack.add_dependency(api_stack)
    uploads_service_stack.add_dependency(layer_build_stack)
    # Seeds the managed intake connector into the connectors table and fires the
    # connector provisioning worker — both must exist before the seeder runs, and
    # the intake bucket it watches comes from DataPlaneStack.
    uploads_service_stack.add_dependency(connector_service_stack)
    uploads_service_stack.add_dependency(data_plane_stack)

    # Notifications API Service stack (owns the /notifications REST resource on
    # the shared API + single authorizer). The table + event workers + WebSocket
    # API stay in NotificationsStack; this adds only the REST request surface.
    notifications_api_service_stack = NotificationsApiServiceStack(
        app,
        f"{stack_prefix}-NotificationsApiServiceStack",
        props=NotificationsApiServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Notifications API Service ({environment})",
    )
    notifications_api_service_stack.add_dependency(validation_stack)
    notifications_api_service_stack.add_dependency(api_stack)
    notifications_api_service_stack.add_dependency(layer_build_stack)

    # Create the Integration Service stack (owns /integrations API + DynamoDB table + workers)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    integration_service_stack = IntegrationServiceStack(
        app,
        f"{stack_prefix}-IntegrationServiceStack",
        props=IntegrationServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            # Credential secrets are created by the API Lambda at request time, so
            # CDK's stack-level tags never reach them — pass the same tag set
            # through so a runtime secret is tagged like every other resource.
            secret_resource_tags={
                # Operator tags first so the built-in identity tags cannot be
                # overridden: a stray ``media_lake_env`` in config.tags would
                # otherwise mislabel every credential secret's environment.
                **(config.tags if config and config.tags else {}),
                "media_lake_resource_prefix": resource_prefix,
                "media_lake_env": environment,
            },
            cmk_arn=(config.integrations.cmk_arn if config else ""),
        ),
        env=env,
        description=f"Media Lake Integration Service ({environment})",
    )
    integration_service_stack.add_dependency(validation_stack)
    integration_service_stack.add_dependency(api_stack)
    integration_service_stack.add_dependency(layer_build_stack)
    # Owns managed queues, whose dead-letter event source mappings target the
    # DLQ escalator in DataPlaneStack — the target function must exist first.
    integration_service_stack.add_dependency(data_plane_stack)

    # Webhooks Service: the dedicated inbound hooks API (own gateway + WAF, optional
    # hooks.<domain>), the /webhooks management API on the shared API, and the events
    # worker that follows pipeline deploy/toggle/delete. Off with webhooks.enabled=false.
    webhooks_service_stack: WebhooksServiceStack | None = None
    if webhooks_config.enabled:
        webhooks_service_stack = WebhooksServiceStack(
            app,
            f"{stack_prefix}-WebhooksServiceStack",
            props=WebhooksServiceStackProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=event_bus_name,
                webhooks=webhooks_config,
                app_domain=custom_domain,
            ),
            env=env,
            description=f"Media Lake Webhooks Service ({environment})",
        )
        webhooks_service_stack.add_dependency(validation_stack)
        webhooks_service_stack.add_dependency(api_stack)
        webhooks_service_stack.add_dependency(layer_build_stack)
        webhooks_service_stack.add_dependency(data_plane_stack)

    # Create the Teams Service stack (owns /teams API resource)
    # SSM-based lookups from: api_stack (authorizer, REST API), auth (Cognito)
    # Owns dedicated teams DynamoDB table — no cross-stack table imports
    teams_service_stack = TeamsServiceStack(
        app,
        f"{stack_prefix}-TeamsServiceStack",
        props=TeamsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Teams Service ({environment})",
    )
    teams_service_stack.add_dependency(validation_stack)
    teams_service_stack.add_dependency(api_stack)
    teams_service_stack.add_dependency(layer_build_stack)
    teams_service_stack.add_dependency(auth_stack)
    # Owns managed queues, whose dead-letter event source mappings target the
    # DLQ escalator in DataPlaneStack — the target function must exist first.
    teams_service_stack.add_dependency(data_plane_stack)

    # Create the Prompts Service stack (owns /prompts API + prompts/executions tables + workers)
    # SSM-based lookups from: api_stack (authorizer, REST API), auth (Cognito), data_plane (bus)
    # Owns dedicated prompts + prompt-executions DynamoDB tables — no cross-stack table imports
    prompts_service_stack = PromptsServiceStack(
        app,
        f"{stack_prefix}-PromptsServiceStack",
        props=PromptsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            # Retention follows the invocation lifecycle as a whole.
            execution_retention_days=(
                config.cost_retention.invocations_warm_total_days if config else 90
            ),
            usage_rollup_days=(config.cost_retention.prompt_usage_rollup_days if config else 400),
        ),
        env=env,
        description=f"Media Lake Prompts Service ({environment})",
    )
    prompts_service_stack.add_dependency(validation_stack)
    prompts_service_stack.add_dependency(api_stack)
    prompts_service_stack.add_dependency(layer_build_stack)
    prompts_service_stack.add_dependency(data_plane_stack)

    # Create the Templates Service stack (owns /templates API + templates DynamoDB table + workers)
    # SSM-based lookups from: api_stack (authorizer, REST API), data_plane (OpenSearch, EventBridge),
    # core_stack (VPC, SG), layer_build_stack (domain layer, opensearch-client layer)
    templates_service_stack = TemplatesServiceStack(
        app,
        f"{stack_prefix}-TemplatesServiceStack",
        props=TemplatesServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Templates Service ({environment})",
    )
    templates_service_stack.add_dependency(validation_stack)
    templates_service_stack.add_dependency(api_stack)
    templates_service_stack.add_dependency(core_stack)
    templates_service_stack.add_dependency(data_plane_stack)
    templates_service_stack.add_dependency(layer_build_stack)
    # Templates-API instantiates pipelines from templates by invoking the
    # pipelines-api Lambda — depend on PipelinesService so its api-lambda-arn
    # SSM parameter exists before the templates stack resolves it.
    templates_service_stack.add_dependency(pipelines_service_stack)

    # Create the Schema Service stack (owns /schemas API + schema DynamoDB table)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    # Owns dedicated schema DynamoDB table — no cross-stack table imports
    schema_service_stack = SchemaServiceStack(
        app,
        f"{stack_prefix}-SchemaServiceStack",
        props=SchemaServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Schema Service ({environment})",
    )
    schema_service_stack.add_dependency(validation_stack)
    schema_service_stack.add_dependency(api_stack)
    schema_service_stack.add_dependency(layer_build_stack)
    # Kept as plain ordering edges. The schema stack no longer reads the OpenSearch
    # endpoint, the schema FGAC role or the core VPC parameters (its API Lambda left the
    # VPC with the `schema-0001` index).
    schema_service_stack.add_dependency(data_plane_stack)
    schema_service_stack.add_dependency(core_stack)
    # No edge to EntityServiceStack: nothing on this stack's deploy publishes into the
    # entity-type projection any more. The one catalog seeder runs from
    # PipelineHydrationStack, which is ordered after every consumer of its
    # BlockVersionPublished announcements.

    # Create the Dashboard Service stack (owns /dashboards API + dashboard DynamoDB table)
    # SSM-based lookups from: api_stack (authorizer, REST API)
    # Owns dedicated dashboard DynamoDB table — no cross-stack table imports
    dashboard_service_stack = DashboardServiceStack(
        app,
        f"{stack_prefix}-DashboardServiceStack",
        props=DashboardServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Dashboard Service ({environment})",
    )
    dashboard_service_stack.add_dependency(validation_stack)
    dashboard_service_stack.add_dependency(api_stack)
    dashboard_service_stack.add_dependency(layer_build_stack)

    # Create the Models Service stack (owns /models API + DynamoDB tables + workers)
    # SSM-based lookups from: api_stack (authorizer, REST API), data_plane (OpenSearch, EventBridge)
    # Node.js Lambdas use pre-built artifacts from NodeBuildStack
    # Every model — ONNX embedding, Lambda audio, the decider and the search intent
    # router — is a runtime model installed after deploy through the runtime API.
    # No stack deploys one.
    models_service_stack = ModelsServiceStack(
        app,
        f"{stack_prefix}-ModelsServiceStack",
        props=ModelsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            working_artifact_expiration_days=(
                config.infrastructure.s3.working_artifact_expiration_days if config else None
            ),
            event_bus_name=event_bus_name,
            log_retention=lambda_log_retention,
            deploy_api=True,
            # Models resolves provider credentials by reading Integration Service
            # secrets directly, so it needs use of the same optional CMK.
            integrations_cmk_arn=(config.integrations.cmk_arn if config else ""),
        ),
        env=env,
        description=f"Media Lake Models Service ({environment})",
    )
    models_service_stack.add_dependency(core_stack)
    models_service_stack.add_dependency(data_plane_stack)
    models_service_stack.add_dependency(layer_build_stack)
    models_service_stack.add_dependency(node_build_stack)
    models_service_stack.add_dependency(api_stack)
    # No model-stack edge: SageMaker models are runtime models, resolved from the
    # models-runtime table at request time.

    # ── Model runtime control plane ────────
    # The only place model resources come from. It reads everything it needs
    # from SSM: the isolated model network and the core KMS key (CoreStack), the runtime-data and derived bucket names (DataPlaneStack), the
    # REST API and authorizer (ApiStack), the `/models` resource id it mounts
    # `/models/runtime` beneath (ModelsServiceStack), and the layer ARNs its Lambdas
    # attach (LayerBuildStack). The edges below order those deploy-time reads.
    #
    # The edge to ModelsServiceStack points ONE way: ModelsServiceStack never depends on
    # this stack (it will read only the runtime table name).
    #
    # `models.runtime.*` config. The stack, not the config, refuses experimental drivers
    # in a production environment (one config file may serve both).
    model_runtime_config = config.models.runtime if config else None
    model_runtime_stack = ModelRuntimeStack(
        app,
        f"{stack_prefix}-ModelRuntimeStack",
        props=ModelRuntimeStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            log_retention=lambda_log_retention,
            experimental_drivers=(
                tuple(model_runtime_config.experimental_drivers) if model_runtime_config else ()
            ),
            hub_admin_import=bool(config and config.models.huggingface.admin_import),
            residency_jurisdictions=(
                tuple(model_runtime_config.home_location.residency.jurisdictions)
                if model_runtime_config
                else ()
            ),
            residency_tags=(
                tuple(model_runtime_config.home_location.residency.tags)
                if model_runtime_config
                else ()
            ),
            location_accounts=(
                tuple(model_runtime_config.locations.accounts) if model_runtime_config else ()
            ),
            location_organization_id=(
                model_runtime_config.locations.organization_id if model_runtime_config else None
            ),
            models_use_private_subnets=bool(
                config
                and config.network.existing_vpc
                and config.network.existing_vpc.models_use_private_subnets
            ),
        ),
        env=env,
        description=f"Media Lake model runtime control plane ({environment})",
    )
    model_runtime_stack.add_dependency(validation_stack)
    model_runtime_stack.add_dependency(core_stack)
    model_runtime_stack.add_dependency(data_plane_stack)
    model_runtime_stack.add_dependency(layer_build_stack)
    model_runtime_stack.add_dependency(api_stack)
    model_runtime_stack.add_dependency(models_service_stack)

    # Create the Nodes Service stack (owns /nodes API resource + nodes DynamoDB table)
    # SSM-based lookups from: api_stack (authorizer, REST API), data_plane (OpenSearch, EventBridge)
    # layer_build (opensearch-client layer)
    nodes_service_stack = NodesServiceStack(
        app,
        f"{stack_prefix}-NodesServiceStack",
        props=NodesServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
        description=f"Media Lake Nodes Service ({environment})",
    )
    nodes_service_stack.add_dependency(data_plane_stack)
    nodes_service_stack.add_dependency(layer_build_stack)
    nodes_service_stack.add_dependency(api_stack)
    nodes_service_stack.add_dependency(pipeline_node_build_stack)
    # The deploy worker (PipelinesServiceStack) resolves every node's definition,
    # compute tier included, from the catalog this stack seeds, and a node patch
    # published here is adopted into deployed pipelines and redeployed at once
    # (adopt_node_patch). Deploy the worker first, so no redeploy reads new catalog
    # rows with a worker from the previous release: one that took the tier from the
    # newest version started a pinned Lambda image as a Fargate task.
    nodes_service_stack.add_dependency(pipelines_service_stack)

    # Create the Agents Service stack (owns /agents API + agents DynamoDB table
    # + interface agent AgentCore Runtime/Memory + 2 workers)
    # SSM-based lookups from: api_stack (authorizer, REST API), auth (Cognito),
    # data_plane (OpenSearch endpoint + agents FGAC role), layer_build (domain layer)
    agents_service_stack = AgentsServiceStack(
        app,
        f"{stack_prefix}-AgentsServiceStack",
        props=AgentsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            interface_agent_model_id=(config.agents.interface_agent_model_id if config else None),
            default_claude_model=(
                config.agents.default_claude_model if config else BedrockModels.DEFAULT_CLAUDE_MODEL
            ),
            bedrock_geography=(config.agents.bedrock_geography if config else None),
            cost_fact_ttl_days=(config.cost_retention.hot_days if config else 7),
            runtime_tracing_enabled=(config.agents.runtime_tracing_enabled if config else True),
            record_run_content=(config.agents.record_run_content if config else True),
            live_check_fixtures_enabled=(
                config.agents.live_check_fixtures_enabled if config else False
            ),
            mcp_access_enabled=mcp_access_config.enabled,
            private_site_domain=(
                config.network.private_deployment.domain_name if config and private_on else None
            ),
        ),
        env=env,
        description=f"Media Lake Agents Service ({environment})",
    )
    agents_service_stack.add_dependency(core_stack)
    agents_service_stack.add_dependency(data_plane_stack)
    agents_service_stack.add_dependency(layer_build_stack)
    agents_service_stack.add_dependency(api_stack)
    agents_service_stack.add_dependency(auth_stack)

    # MCP client access: the OAuth front (an interim adapter that lets MCP clients sign
    # in through Cognito) and one public Cognito app client per client family. Deploys
    # after AuthStack and ApiStack (pool, domain, X-Origin-Verify secret) and before the
    # Gateway (which admits the family clients) and the UI (which routes /mcp and
    # /oauth/* on its domain). Off with mcp_access.enabled=false.
    mcp_access_stack: McpAccessStack | None = None
    if mcp_access_config.enabled:
        mcp_access_stack = McpAccessStack(
            app,
            f"{stack_prefix}-McpAccessStack",
            props=McpAccessStackProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=event_bus_name,
                mcp_access=mcp_access_config,
                deployment_name=config.deployment.friendly_name if config else "Media Lake",
            ),
            env=env,
            description=f"Media Lake MCP client access — OAuth front and client families ({environment})",
        )
        mcp_access_stack.add_dependency(validation_stack)
        mcp_access_stack.add_dependency(auth_stack)
        mcp_access_stack.add_dependency(api_stack)
        agents_service_stack.add_dependency(mcp_access_stack)
        ui_stack.add_dependency(mcp_access_stack)

    # The UI deploys after the agents stack, so the chat routes it calls exist
    # when the new frontend goes live. (aws-exports.json no longer carries the
    # runtime ARN: the browser takes the stream URL from RunStart.)
    ui_stack.add_dependency(agents_service_stack)

    # Create the cross-domain conformed invocation view. Its own stack because a view
    # fails to create if a table it references does not exist yet, and stack
    # dependencies are the only thing that orders that reliably — it must come after
    # every domain that publishes an invocation export.
    #
    # It takes no CloudFormation exports on those stacks: the namespaces and tables are
    # derived from the same ColdTier helpers the domain stacks use. An export would
    # couple four stacks together such that none could change a table without a
    # cross-stack update, and CloudFormation refuses to delete an exported value still
    # consumed — which is how a stack becomes impossible to roll back.
    conformed_view_stack = ConformedViewStack(
        app,
        f"{stack_prefix}-ConformedViewStack",
        props=ConformedViewStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
        description="Cross-domain conformed invocation view over the per-domain exports",
    )
    conformed_view_stack.add_dependency(models_service_stack)
    conformed_view_stack.add_dependency(agents_service_stack)
    conformed_view_stack.add_dependency(pipelines_service_stack)

    # Create the Pipeline Hydration stack — seeds every platform pipeline
    # template (TemplatesService.HYDRATED_PIPELINE_TEMPLATES) and
    # live-instantiates each into a running default pipeline the first time.
    # Must deploy after TemplatesServiceStack (DynamoDB table + templates-api
    # Lambda) and PipelinesServiceStack (pipelines-api Lambda), and BEFORE
    # DeprovisionStack.
    pipeline_hydration_stack = PipelineHydrationStack(
        app,
        f"{stack_prefix}-PipelineHydrationStack",
        props=PipelineHydrationStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            log_retention=lambda_log_retention,
            reframe_enabled=reframe_enabled,
        ),
        env=env,
        description=f"Media Lake pipeline hydration — default pipeline seeding + instantiation ({environment})",
    )
    pipeline_hydration_stack.add_dependency(templates_service_stack)
    pipeline_hydration_stack.add_dependency(pipelines_service_stack)
    # The V2 catalog seeder function lives in SchemaServiceStack and is FIRED from the
    # hydration stack, so the function must exist first. Imported by name there rather than by
    # export, so this ordering dependency is the only thing holding the two together.
    pipeline_hydration_stack.add_dependency(schema_service_stack)
    # Node artifacts (zip → S3+SSM, container → ECR+SSM) must be published
    # before the instantiate CR deploys pipelines that reference them. The
    # PipelineNodeBuildStack's trigger CRs actively wait for CodeBuild
    # completion, so depending on the stack guarantees the artifacts exist.
    pipeline_hydration_stack.add_dependency(pipeline_node_build_stack)
    # The deploy worker resolves node definitions from the nodes-service
    # catalog (seeded by its CustomResource), so the catalog must be hydrated
    # before pipeline instantiation.
    pipeline_hydration_stack.add_dependency(nodes_service_stack)
    # Hydration imports shipped prompts (TemplatesService.HYDRATED_PROMPTS) through
    # the templates import path, which lands them via POST /prompts — so the
    # prompts-api and its /v1 routes must be live before hydration runs.
    pipeline_hydration_stack.add_dependency(prompts_service_stack)
    # The two hydrated entity views (TemplatesService.HYDRATED_ENTITY_VIEWS —
    # person-entity-view, location-entity-view) are imported through the
    # `entity-views` destination, i.e. POST /entity-views, which is served by
    # EntityServiceStack's views_api. That route refuses a view bound to a type it
    # cannot confirm, and the type it must confirm here is a SYSTEM entity type
    # (`person`, `location`) seeded by this stack's own `CatalogSeederCR` (the
    # function lives in SchemaServiceStack) and projected into the entities table as an
    # ENTITYTYPE# row by EntityServiceStack's project_schema_types worker.
    #
    # Neither edge existed, and both hydrated entity views failed on a test deployment
    # (2026-08-28) with `created nothing (state=failed): <id>: no detail` — a
    # `cdk deploy --concurrency 2` is free to run this stack alongside or ahead of
    # the stacks that own the seed, the projection and the route. The pipeline
    # entries in the same run all succeeded, and every one of their preconditions
    # is ordered by an edge above; these two had none.
    #
    # An edge is necessary but NOT sufficient: the catalog seeder returning means it
    # emitted BlockVersionPublished, not that the projection has been written and is
    # visible to an eventually-consistent Query.
    # That residual lag is what `destination_retry` in templates_service_stack.py
    # buys 93s for, and what the definition gate's authoritative fallback
    # (entities/infra/entity_type_authority.py) exists to answer. This edge closes
    # the far larger "the seed/projection/route does not exist yet" window that no
    # retry budget can cover.
    pipeline_hydration_stack.add_dependency(schema_service_stack)
    pipeline_hydration_stack.add_dependency(entity_service_stack)
    # The catalog seeder's CR (`CatalogSeederCR`, this stack) announces every seeded
    # major as BlockVersionPublished, and EventBridge drops an event no rule matches and
    # never replays it. Every consumer's rule must therefore exist first: entities
    # (type catalog, above) and assets (`project_namespace_eligibility`: metadata and
    # segment-lane eligibility). Without the second a fresh deploy can seed a catalog
    # whose segment lanes never open. The indexes reconciler also consumes the
    # announcement, and its 15-minute sweep maps whatever it missed; search derives its
    # bindings from the reconciler's runs and is ordered here for its seeded profiles.
    pipeline_hydration_stack.add_dependency(asset_service_stack)
    pipeline_hydration_stack.add_dependency(search_service_stack)
    # Hydration imports the starter agents and skills through the `agents` and
    # `skills` destinations (POST /agents, POST /agents/skills), served by
    # AgentsServiceStack's agents API. Without this edge a concurrent deploy ran
    # hydration first (test deployment, 2026-11-12: starter-skill-pack "created nothing",
    # http_404 on POST agents/skills). test_deploy_time_contracts.py derives the
    # stack behind every destination route and asserts each is upstream of this one.
    pipeline_hydration_stack.add_dependency(agents_service_stack)

    # Create the Product Shot Enrichment stack (golden-path seeding) —
    # seeds the platform template and live-instantiates it into a running
    # pipeline the first time. Must deploy after TemplatesServiceStack
    # (DynamoDB table + templates-api Lambda) and PipelinesServiceStack
    # (pipelines-api Lambda). It additionally depends on ModelsServiceStack and
    # ── Platform observability ordering ──────────────────────────────────────────
    # Every stack that builds a Lambda through LambdaFactory reads the platform alarm
    # topic ARN from SSM, and every stack that owns a ManagedQueue also reads the DLQ
    # escalator ARN. Both are deploy-time reads (``value_for_string_parameter``), which
    # compile to an ``AWS::SSM::Parameter::Value<String>`` template parameter that
    # CloudFormation resolves when it builds the changeset — *before* the first resource
    # event. If the producer has not deployed yet the whole stack aborts immediately
    # with "Unable to fetch parameters [...] from parameter store" and no failed
    # resource to point at, which is what makes this failure mode so opaque.
    #
    # CoreStack writes the alarm topic; DataPlaneStack writes the escalator ARN. Both
    # are declared as blanket edges rather than per-stack ones on purpose: the reads are
    # injected by shared constructs (LambdaFactory, ManagedQueue), so a stack acquires
    # the dependency simply by adding a Lambda or a queue — with no line in this file to
    # remind anyone. Nine stacks had drifted this way already. Depending on the two
    # producers here makes the ordering structural, so the next stack to add a Lambda
    # cannot reintroduce the bug. Neither producer reads any in-app SSM parameter, so
    # these edges cannot cycle. ``tests/test_ssm_deploy_order.py`` proves the invariant
    # against the synthesized templates.
    # Derived from the construct tree rather than a hand-written list, because a
    # hand-written list is exactly what drifted. Anything the producers themselves
    # depend on (transitively) is excluded, or the edge would be a cycle:
    # LayerBuildStack is upstream of DataPlaneStack, so it cannot also be downstream.
    _observability_producers = [core_stack, data_plane_stack]

    def _upstream_of(stack: cdk.Stack) -> set[cdk.Stack]:
        """The stack's transitive dependencies, including itself."""
        seen = {stack}
        for dep in stack.dependencies:
            if dep not in seen:
                seen |= _upstream_of(dep)
        return seen

    _excluded: set[cdk.Stack] = set()
    for _producer in _observability_producers:
        _excluded |= _upstream_of(_producer)

    for _node in app.node.children:
        if not isinstance(_node, cdk.Stack) or _node in _excluded:
            continue
        # Only this environment's stacks; the app may hold several environments.
        if not _node.node.id.startswith(f"{stack_prefix}-"):
            continue
        for _producer in _observability_producers:
            _node.add_dependency(_producer)

    # Create the Deprovision stack LAST. It depends on EVERY other stack so
    # that CloudFormation tears it down FIRST on `cdk destroy`. On Delete its
    # Custom Resource invokes the sweeper Lambda, which reads runtime-resource
    # records from each service DynamoDB table (by name) and deletes the
    # underlying AWS resources that CloudFormation does not manage (per-pipeline
    # IAM roles, runtime Lambdas, queues, rules, etc.) before the rest of the
    # stacks are destroyed.
    deprovision_stack = DeprovisionStack(
        app,
        f"{stack_prefix}-DeprovisionStack",
        props=DeprovisionStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            log_retention=lambda_log_retention,
        ),
        env=env,
        description=f"Media Lake runtime resource deprovision ({environment})",
    )
    # Depend on every other stack so this deploys last / destroys first.
    _all_other_stacks = [
        validation_stack,
        layer_build_stack,
        connector_build_stack,
        node_build_stack,
        pipeline_node_build_stack,
        connector_service_stack,
        auth_stack,
        authorization_stack,
        api_stack,
        users_service_stack,
        config_service_stack,
        notifications_stack,
        # None with network.private_deployment (no WebSocket in a private deployment).
        *([websocket_transport_stack] if websocket_transport_stack is not None else []),
        ui_stack,
        core_stack,
        data_plane_stack,
        audit_service_stack,
        asset_service_stack,
        search_service_stack,
        pipelines_service_stack,
        permissions_service_stack,
        tenants_service_stack,
        teams_service_stack,
        index_service_stack,
        integration_service_stack,
        platform_console_service_stack,
        schema_service_stack,
        templates_service_stack,
        dashboard_service_stack,
        models_service_stack,
        model_runtime_stack,
        nodes_service_stack,
        agents_service_stack,
        pipeline_hydration_stack,
        review_service_stack,
        *([webhooks_service_stack] if webhooks_service_stack else []),
    ]
    for _stack in _all_other_stacks:
        deprovision_stack.add_dependency(_stack)

    # With network.private_deployment on, LambdaFactory attaches every function that calls the
    # API to the core VPC, reading its ids from SSM at deploy time, so each of those
    # stacks must deploy after CoreStack. Derived the same way, from the construct tree.
    if private_on:
        for _node in app.node.children:
            if (
                isinstance(_node, cdk.Stack)
                and _node is not core_stack
                and _node.node.id.startswith(f"{stack_prefix}-")
                and core_stack not in _node.dependencies
                and _node not in core_stack.dependencies
                and not _node.node.id.endswith(("-ValidationStack", "-EdgeStack"))
            ):
                _node.add_dependency(core_stack)

    return EnvironmentStacks(
        validation=validation_stack,
        layer_build=layer_build_stack,
        connector_build=connector_build_stack,
        node_build=node_build_stack,
        pipeline_node_build=pipeline_node_build_stack,
        connector_service=connector_service_stack,
        auth=auth_stack,
        authorization=authorization_stack,
        api=api_stack,
        users_service=users_service_stack,
        config_service=config_service_stack,
        notifications=notifications_stack,
        ui=ui_stack,
        core=core_stack,
        data_plane=data_plane_stack,
        audit_service=audit_service_stack,
        asset_service=asset_service_stack,
        entity_service=entity_service_stack,
        search_service=search_service_stack,
        pipelines_service=pipelines_service_stack,
        permissions_service=permissions_service_stack,
        tenants_service=tenants_service_stack,
        teams_service=teams_service_stack,
        prompts_service=prompts_service_stack,
        templates_service=templates_service_stack,
        schema_service=schema_service_stack,
        index_service=index_service_stack,
        integration_service=integration_service_stack,
        platform_console_service=platform_console_service_stack,
        dashboard_service=dashboard_service_stack,
        models_service=models_service_stack,
        model_runtime=model_runtime_stack,
        nodes_service=nodes_service_stack,
        agents_service=agents_service_stack,
        pipeline_hydration=pipeline_hydration_stack,
        deprovision=deprovision_stack,
        initial_user=initial_user_stack,
        review_service=review_service_stack,
        edge=edge_stack,
        webhooks_service=webhooks_service_stack,
    )


# Main application
@jsii.implements(IAspect)
class CustomTagsEnvAspect:
    """Inject the custom-tags env var into every Lambda function in a stack.

    Runtime provisioners (pipelines deploy worker, connector provisioning)
    read ``EnvVars.CUSTOM_RESOURCE_TAGS`` via ``shared_utilities.custom_tags``
    and propagate the user-configured tags to the AWS resources they create.
    Injecting at the app level keeps the contract independent of which stack
    hosts a provisioner Lambda.
    """

    def __init__(self, tags_json: str) -> None:
        self._tags_json = tags_json

    def visit(self, node: IConstruct) -> None:
        if isinstance(node, lambda_.Function):
            node.add_environment(EnvVars.CUSTOM_RESOURCE_TAGS, self._tags_json)


# Initialize configuration manager. Read before the App exists: the stack synthesizer
# is an App-level choice (deploy-config.yaml `deployment_options`). ConfigManager only
# reads the local file here; it makes no AWS calls.
project_root = Path(__file__).parent
config_manager = ConfigManager(project_root)
try:
    deployment_options = config_manager.deploy_config.deployment_options
except ConfigurationError as e:
    print(f"❌ Configuration error: {e}", file=sys.stderr)
    sys.exit(1)

app = cdk.App(default_stack_synthesizer=build_stack_synthesizer(deployment_options))

# Load and validate configuration
try:
    print(f"✓ Config mode: {config_manager.config_mode}")
    print(
        f"✓ Found {len(config_manager.environments)} environment(s): {', '.join(config_manager.environments)}"
    )
    # `-c environment=dev[,prod]` limits synthesis to those environments; without it
    # every configured environment is synthesized (and `cdk deploy --all` deploys
    # them all, across however many regions they span).
    requested_environments = app.node.try_get_context("environment")
    selected_environments = select_environments(config_manager.environments, requested_environments)
    if requested_environments:
        print(f"✓ Selected via -c environment: {', '.join(selected_environments)}")
    caller_account = os.environ.get("CDK_DEFAULT_ACCOUNT")
    source = resolve_source_info()
    print(f"✓ AWS account: {caller_account or 'unknown (no credentials)'}")
    print(f"✓ CLI default region: {os.environ.get('CDK_DEFAULT_REGION') or 'not set'}")
    print(f"✓ Synthesizer: {describe_synthesizer(deployment_options)}")
    print(f"✓ Source: {source.revision} ({source.source})")
    print()

    # Create stacks for each environment
    all_stacks: dict[str, EnvironmentStacks] = {}
    #: Classic app-bus names, for the EventsV2 publish-grant mirror (below).
    app_bus_names: set[str] = set()

    for environment in selected_environments:
        account, skip_reason = resolve_environment_account(
            environment,
            config_manager.get_environment_account(environment),
            caller_account,
            explicitly_requested=bool(requested_environments),
        )
        if skip_reason:
            print(f"⚠ Skipping {skip_reason}")
            print()
            continue

        # Get validated configuration for this environment
        config = config_manager.get_config(environment)
        region = config_manager.get_environment_region(environment)
        cloudfront_inputs = resolve_cloudfront_inputs(config, app.node.try_get_context)

        # Get prefix from deployment config
        resource_prefix = config.deployment.resource_prefix

        # Extract initial user configuration if present
        initial_user = None
        if config.cognito and config.cognito.initial_user:
            initial_user = InitialUserConfig(
                first_name=config.cognito.initial_user.first_name,
                last_name=config.cognito.initial_user.last_name,
                email=config.cognito.initial_user.email,
            )

        # Extract enterprise federation IdP configuration if present.
        # Mirror the initial_user assembly: translate the validated Pydantic config
        # into the stack-layer dataclass so the stack carries no Pydantic dep.
        federated_idps = None
        if config.cognito and config.cognito.federation and config.cognito.federation.idps:
            federated_idps = [
                FederatedIdPProps(
                    idp_id=idp.idp_id,
                    type=idp.type,
                    tenant_id=idp.tenant_id,
                    metadata_url=idp.metadata_url,
                    issuer=idp.issuer,
                    client_id=idp.client_id,
                    client_secret_ssm=idp.client_secret_ssm,
                    attribute_mapping=idp.attribute_mapping,
                    group_mapping=idp.group_mapping,
                    default_teams=idp.default_teams,
                    jit_provisioning=idp.jit_provisioning,
                )
                for idp in config.cognito.federation.idps
            ]

        # Extract email template configuration if present (from base-config.json)
        email_template = None
        if config.cognito_email_template:
            email_template = EmailTemplateConfig(
                invitation_subject=config.cognito_email_template.invitation_subject,
                invitation_body=config.cognito_email_template.invitation_body,
            )

        # Resolve Lambda log retention from audit config
        lambda_log_retention = CloudWatch.days_to_retention(
            config.audit.cloudwatch_logs_retention_days
        )

        # Resolve VPC flow log retention with tiered fallback:
        # vpc_flow_log_retention_days → infra_retention_days → DEFAULT_INFRA_RETENTION_DAYS
        if config.audit.vpc_flow_log_retention_days is not None:
            vpc_flow_log_days = config.audit.vpc_flow_log_retention_days
        elif config.audit.infra_retention_days is not None:
            vpc_flow_log_days = config.audit.infra_retention_days
        else:
            vpc_flow_log_days = CloudWatch.DEFAULT_INFRA_RETENTION_DAYS
        vpc_flow_log_retention = CloudWatch.days_to_retention(vpc_flow_log_days)

        print(f"Creating stacks for environment: {environment}")
        print(f"  Region: {region} (CloudFront edge: {Edge.REGION})")
        for feature in Regions.unavailable_features(region):
            print(f"  ⚠ {feature} is not available in {region}; it deploys inert")
        extra_endpoints = config.network.endpoints.enabled_extra()
        if extra_endpoints:
            offered, skipped = VpcEndpoints.split_by_offer(extra_endpoints, region)
            print(f"  Additional VPC endpoints: {len(offered)}")
            for key in skipped:
                print(f"  ⚠ the {key} VPC endpoint is not offered in {region}; it is not created")
        print(f"  Stack prefix: {resource_prefix}-{environment}")
        print(f"  Log retention: {config.audit.cloudwatch_logs_retention_days} days")
        if initial_user:
            print(f"  Initial user: {initial_user.email}")
        if email_template:
            print("  Email template: custom")
        else:
            print("  Email template: default")

        # Create all stacks for this environment
        stacks = create_environment_stacks(
            app=app,
            environment=environment,
            region=region,
            resource_prefix=resource_prefix,
            cloudfront_inputs=cloudfront_inputs,
            initial_user=initial_user,
            email_template=email_template,
            config=config,
            lambda_log_retention=lambda_log_retention,
            vpc_flow_log_retention=vpc_flow_log_retention,
            federated_idps=federated_idps,
            account=account,
        )
        all_stacks[environment] = stacks

        # Apply resource tags to all stacks in this environment.
        # Custom tags from config apply to every taggable CDK resource
        # (buckets included, S3 objects are never tagged) and are also
        # injected into every Lambda so runtime provisioners can propagate
        # them to the resources they create (pipelines, connectors).
        custom_tags_aspect = (
            CustomTagsEnvAspect(json.dumps(config.tags, sort_keys=True)) if config.tags else None
        )
        # Partitioned S3 server access logging (cdk-nag AwsSolutions-S1), on by
        # default, opt-out per environment via s3_access_logging.enabled. The
        # aspect points every bucket without its own logging config at the
        # centralized logs bucket (created in CoreStack, resolved by name).
        access_logging_aspect = (
            ServerAccessLoggingAspect(environment=environment, resource_prefix=resource_prefix)
            if config.s3_access_logging.enabled
            else None
        )
        app_bus_names.add(EventsV2.bus_name(resource_prefix, environment))
        # Every stack of this environment, from the construct tree rather than the
        # EnvironmentStacks fields: several stacks (uploads, collections, the
        # notifications API, the migrations) are created outside that dataclass, and
        # iterating it left their roles without the deployment tags and
        # medialake:service-ids, so the authorizer refused every signed call they made.
        _env_prefix = f"{resource_prefix}-{environment}-"
        _env_stacks = [
            node
            for node in app.node.children
            if isinstance(node, cdk.Stack) and node.node.id.startswith(_env_prefix)
        ]
        for stack in _env_stacks:
            if stack is not None:
                cdk.Tags.of(stack).add("media_lake_resource_prefix", resource_prefix)
                cdk.Tags.of(stack).add("media_lake_env", environment)
                for tag_key, tag_value in config.tags.items():
                    cdk.Tags.of(stack).add(tag_key, tag_value)
                # The service identities this stack's roles may act as (signed
                # caller identity, signed service identity). The two tags
                # above double as the authorizer's deployment binding. Every stack
                # that deploys after the API carries at least the release flags reader.
                service_ids = ServiceIdentity.ids_for_stack(type(stack).__name__)
                if service_ids:
                    cdk.Tags.of(stack).add(
                        ServiceIdentity.SERVICE_IDS_TAG,
                        ServiceIdentity.tag_value(service_ids),
                        include_resource_types=["AWS::IAM::Role"],
                    )
                # The other half of a flag read: the API address, for the functions
                # LambdaFactory did not build (it hands the address to its own).
                hand_out_api_address(
                    stack, resource_prefix=resource_prefix, environment=environment
                )
                if custom_tags_aspect is not None:
                    cdk.Aspects.of(stack).add(custom_tags_aspect)
                if access_logging_aspect is not None:
                    cdk.Aspects.of(stack).add(
                        access_logging_aspect,
                        priority=cdk.AspectPriority.MUTATING,
                    )

        env_stack_count = sum(1 for stack in vars(stacks).values() if stack is not None)
        print(f"  ✓ Created {env_stack_count} stacks for {environment}")
        print()

    total_stacks = sum(
        1 for stacks in all_stacks.values() for stack in vars(stacks).values() if stack is not None
    )
    print(f"✓ Total stacks created: {total_stacks}")

except ConfigurationError as e:
    print(f"❌ Configuration error: {e}", file=sys.stderr)
    sys.exit(1)

# Every Lambda and alarm carries `medialake:domain` so the platform health page can
# attribute errors and alarm markers to a service row. Strict: a stack with no
# entry in PlatformObservability.STACK_DOMAINS fails synth here rather than
# vanishing from the health page.
# cdk.Aspects.of(app).add(DomainTagAspect())
domain_tag_aspect = DomainTagAspect()

for env_stacks in all_stacks.values():
    for stack in vars(env_stacks).values():
        if stack is not None:
            domain_tag_aspect._plumbing_paths(stack)

cdk.Aspects.of(app).add(domain_tag_aspect)

# Every classic app-bus publish grant also covers the EventsV2 bus (in Regions that
# have it). On the app root, not per environment stack: several stacks are created
# outside EnvironmentStacks and a per-stack aspect silently missed their grants.
# MUTATING: it adds policy statements. See constructs/data/eventsv2.py.
cdk.Aspects.of(app).add(
    EventsV2PublishGrantMirror(app_bus_names), priority=cdk.AspectPriority.MUTATING
)

# One AWS SDK retry policy (mode, attempts) for every Lambda function, from its
# timeout. On the app root for the same reason as the mirror above: functions are
# built several ways and all of them create AWS clients. See
# constructs/compute/sdk_retry.py.
cdk.Aspects.of(app).add(SdkRetryDefaults(), priority=cdk.AspectPriority.MUTATING)

# Every Lambda execution role is tagged a platform service caller, which is what
# the authorizer requires of a service's caller proof (service-caller-proof design,
# section 9). On the app root so a function built any way is covered. See
# constructs/compute/service_caller_tags.py.
cdk.Aspects.of(app).add(ServiceCallerTags(), priority=cdk.AspectPriority.MUTATING)

# cdk-nag (opt-in via `-c nag=true` or CDK_NAG=1). No-op for normal deploys.
apply_nag(app)

app.synth()
