"""Reusable CDK constructs for Media Lake infrastructure.

This package shadows the pip 'constructs' package. To resolve this:
1. We load the real pip 'constructs' package and cache it as '_real_constructs'
2. We forward attribute lookups for pip constructs (Construct, IConstruct, etc.)
3. We lazily import local construct submodules to avoid circular deps with aws_cdk
"""

import importlib as _importlib
import importlib.util as _importlib_util
import os as _os
import sys as _sys

# ---------------------------------------------------------------------------
# Load the REAL pip 'constructs' package from site-packages
# ---------------------------------------------------------------------------
_real_constructs = None

for _p in _sys.path:
    if "site-packages" not in _p:
        continue
    _real_init = _os.path.join(_p, "constructs", "__init__.py")
    _real_dir = _os.path.join(_p, "constructs")
    if not _os.path.isfile(_real_init):
        continue

    # First, load _jsii submodule (aws_cdk needs it via 'import constructs._jsii')
    for _submod in ("_jsii", "_private"):
        _fqn = f"constructs.{_submod}"
        if _fqn in _sys.modules:
            continue
        _sub_dir = _os.path.join(_real_dir, _submod)
        _sub_init = _os.path.join(_sub_dir, "__init__.py")
        if _os.path.isdir(_sub_dir) and _os.path.isfile(_sub_init):
            _sub_spec = _importlib_util.spec_from_file_location(
                _fqn, _sub_init, submodule_search_locations=[_sub_dir]
            )
            if _sub_spec and _sub_spec.loader:
                _sub_mod = _importlib_util.module_from_spec(_sub_spec)
                _sys.modules[_fqn] = _sub_mod
                _sub_spec.loader.exec_module(_sub_mod)

    # Now load the real constructs __init__.py under a private name
    _real_spec = _importlib_util.spec_from_file_location(
        "constructs._real_pip_constructs",
        _real_init,
        submodule_search_locations=[_real_dir],
    )
    if _real_spec and _real_spec.loader:
        _real_constructs = _importlib_util.module_from_spec(_real_spec)
        _sys.modules["constructs._real_pip_constructs"] = _real_constructs
        _real_spec.loader.exec_module(_real_constructs)
    break


# ---------------------------------------------------------------------------
# Lazy imports for local construct submodules
# ---------------------------------------------------------------------------

# Mapping: exported name -> (relative module, attribute name)
_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    # compute/api_lambda
    "ApiLambdaConstruct": (".compute.api_lambda", "ApiLambdaConstruct"),
    "ApiLambdaProps": (".compute.api_lambda", "ApiLambdaProps"),
    "CorsConfig": (".compute.api_lambda", "CorsConfig"),
    "RestApiStackProps": (".compute.api_lambda", "RestApiStackProps"),
    "create_api_lambdas": (".compute.api_lambda", "create_api_lambdas"),
    # compute/authorizer_deps_layer
    "AuthorizerDepsLayerConstruct": (
        ".compute.authorizer_deps_layer",
        "AuthorizerDepsLayerConstruct",
    ),
    "AuthorizerDepsLayerProps": (".compute.authorizer_deps_layer", "AuthorizerDepsLayerProps"),
    # edge/automated_ui_deployment
    "AutomatedUIDeployment": (".edge.automated_ui_deployment", "AutomatedUIDeployment"),
    "AutomatedUIDeploymentProps": (".edge.automated_ui_deployment", "AutomatedUIDeploymentProps"),
    # edge/rest_api (was base_api_gateway)
    "ApiGatewayLookup": (".edge.rest_api", "ApiGatewayLookup"),
    "BaseApiGateway": (".edge.rest_api", "BaseApiGateway"),
    "BaseApiGatewayProps": (".edge.rest_api", "BaseApiGatewayProps"),
    # compute/base_lambda
    "BaseLambdaConstruct": (".compute.base_lambda", "BaseLambdaConstruct"),
    "BaseLambdaProps": (".compute.base_lambda", "BaseLambdaProps"),
    "VpcConfig": (".compute.base_lambda", "VpcConfig"),
    # compute/node_lambda
    "NodeLambdaConstruct": (".compute.node_lambda", "NodeLambdaConstruct"),
    "NodeLambdaProps": (".compute.node_lambda", "NodeLambdaProps"),
    # compute/python_lambda
    "PythonLambdaConstruct": (".compute.python_lambda", "PythonLambdaConstruct"),
    "PythonLambdaProps": (".compute.python_lambda", "PythonLambdaProps"),
    # data/centralized_logs_bucket
    "CentralizedLogsBucket": (".data.centralized_logs_bucket", "CentralizedLogsBucket"),
    "CentralizedLogsBucketProps": (".data.centralized_logs_bucket", "CentralizedLogsBucketProps"),
    # edge/frontend_site (was cloudfront_distribution)
    "CloudFrontDistribution": (".edge.frontend_site", "CloudFrontDistribution"),
    "CloudFrontDistributionProps": (".edge.frontend_site", "CloudFrontDistributionProps"),
    # edge/codebuild_trigger
    "CodeBuildTriggerConstruct": (".edge.codebuild_trigger", "CodeBuildTriggerConstruct"),
    "CodeBuildTriggerProps": (".edge.codebuild_trigger", "CodeBuildTriggerProps"),
    # domain/connector_build_project
    "ConnectorBuildProjectConstruct": (
        ".domain.connector_build_project",
        "ConnectorBuildProjectConstruct",
    ),
    "ConnectorBuildProjectProps": (".domain.connector_build_project", "ConnectorBuildProjectProps"),
    # data/connector_table
    "ConnectorTableConstruct": (".data.connector_table", "ConnectorTableConstruct"),
    "ConnectorTableProps": (".data.connector_table", "ConnectorTableProps"),
    # domain/connector_versioning
    "ConnectorVersioningConstruct": (
        ".domain.connector_versioning",
        "ConnectorVersioningConstruct",
    ),
    "ConnectorVersioningProps": (".domain.connector_versioning", "ConnectorVersioningProps"),
    # compute/custom_resource_provider
    "AwsCustomResourceWithLogGroup": (
        ".compute.custom_resource_provider",
        "AwsCustomResourceWithLogGroup",
    ),
    "AwsCustomResourceWithLogGroupProps": (
        ".compute.custom_resource_provider",
        "AwsCustomResourceWithLogGroupProps",
    ),
    "CustomResourceProvider": (".compute.custom_resource_provider", "CustomResourceProvider"),
    "CustomResourceProviderProps": (
        ".compute.custom_resource_provider",
        "CustomResourceProviderProps",
    ),
    # data/tables (was dynamodb_table)
    "DynamoDBTable": (".data.tables", "DynamoDBTable"),
    "DynamoDBTableProps": (".data.tables", "DynamoDBTableProps"),
    "EncryptionType": (".data.tables", "EncryptionType"),
    "GSIConfig": (".data.tables", "GSIConfig"),
    "ProjectionType": (".data.tables", "ProjectionType"),
    "TableClass": (".data.tables", "TableClass"),
    # data/infrastructure_bucket
    "InfrastructureBucketConstruct": (
        ".data.infrastructure_bucket",
        "InfrastructureBucketConstruct",
    ),
    "InfrastructureBucketProps": (".data.infrastructure_bucket", "InfrastructureBucketProps"),
    # compute/lambda_bundler
    "BundleType": (".compute.lambda_bundler", "BundleType"),
    "LambdaBuildConfig": (".compute.lambda_bundler", "LambdaBuildConfig"),
    "LambdaBundlerConstruct": (".compute.lambda_bundler", "LambdaBundlerConstruct"),
    "LambdaBundlerProps": (".compute.lambda_bundler", "LambdaBundlerProps"),
    "LayerBundlerConstruct": (".compute.lambda_bundler", "LayerBundlerConstruct"),
    # compute/lambda_eventbridge
    "EventRuleLambdaConstruct": (".compute.lambda_eventbridge", "EventRuleLambdaConstruct"),
    "EventRuleLambdaProps": (".compute.lambda_eventbridge", "EventRuleLambdaProps"),
    "ScheduledLambdaConstruct": (".compute.lambda_eventbridge", "ScheduledLambdaConstruct"),
    "ScheduledLambdaProps": (".compute.lambda_eventbridge", "ScheduledLambdaProps"),
    "ScheduleExpressions": (".compute.lambda_eventbridge", "ScheduleExpressions"),
    # compute/lambda_profiles
    "LambdaProfile": (".compute.lambda_profiles", "LambdaProfile"),
    "LambdaProfiles": (".compute.lambda_profiles", "LambdaProfiles"),
    "LambdaProfileType": (".compute.lambda_profiles", "LambdaProfileType"),
    # compute/layer_build_config
    "LayerBuildConfig": (".compute.layer_build_config", "LayerBuildConfig"),
    # compute/layer_build_matrix
    "LayerBuildMatrixConstruct": (".compute.layer_build_matrix", "LayerBuildMatrixConstruct"),
    "LayerBuildMatrixOutput": (".compute.layer_build_matrix", "LayerBuildMatrixOutput"),
    "LayerBuildMatrixProps": (".compute.layer_build_matrix", "LayerBuildMatrixProps"),
    # compute/layer_build_project
    "LayerBuildProjectConstruct": (".compute.layer_build_project", "LayerBuildProjectConstruct"),
    "LayerBuildProjectProps": (".compute.layer_build_project", "LayerBuildProjectProps"),
    # compute/layer_lookup
    "LayerLookupConstruct": (".compute.layer_lookup", "LayerLookupConstruct"),
    "LayerLookupProps": (".compute.layer_lookup", "LayerLookupProps"),
    # compute/layer_storage
    "LayerStorageConstruct": (".compute.layer_storage", "LayerStorageConstruct"),
    "LayerStorageProps": (".compute.layer_storage", "LayerStorageProps"),
    # data/event_bus (was notification_event_bus)
    "NotificationEventBus": (".data.event_bus", "NotificationEventBus"),
    "NotificationEventBusProps": (".data.event_bus", "NotificationEventBusProps"),
    # data/notification_table
    "NotificationTable": (".data.notification_table", "NotificationTable"),
    "NotificationTableProps": (".data.notification_table", "NotificationTableProps"),
    # compute/pre_deployment_validation
    "PreDeploymentValidationConstruct": (
        ".compute.pre_deployment_validation",
        "PreDeploymentValidationConstruct",
    ),
    "PreDeploymentValidationProps": (
        ".compute.pre_deployment_validation",
        "PreDeploymentValidationProps",
    ),
    # data/buckets (was s3_bucket)
    "SecureS3Bucket": (".data.buckets", "SecureS3Bucket"),
    "SecureS3BucketProps": (".data.buckets", "SecureS3BucketProps"),
    # compute/shared_utilities_layer
    "SharedUtilitiesLayerConstruct": (
        ".compute.shared_utilities_layer",
        "SharedUtilitiesLayerConstruct",
    ),
    "SharedUtilitiesLayerProps": (".compute.shared_utilities_layer", "SharedUtilitiesLayerProps"),
    # data/sync_job_table
    "SyncJobTableConstruct": (".data.sync_job_table", "SyncJobTableConstruct"),
    "SyncJobTableProps": (".data.sync_job_table", "SyncJobTableProps"),
    # edge/websocket_api
    "WebSocketApi": (".edge.websocket_api", "WebSocketApi"),
    "WebSocketApiProps": (".edge.websocket_api", "WebSocketApiProps"),
}


def __getattr__(name: str):
    # Local construct lazy imports
    if name in _LAZY_IMPORTS:
        module_path, attr_name = _LAZY_IMPORTS[name]
        module = _importlib.import_module(module_path, __package__)
        return getattr(module, attr_name)

    # Forward to the real pip 'constructs' package (Construct, IConstruct, Node, etc.)
    if _real_constructs is not None:
        try:
            return getattr(_real_constructs, name)
        except AttributeError:
            pass

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = list(_LAZY_IMPORTS.keys())
