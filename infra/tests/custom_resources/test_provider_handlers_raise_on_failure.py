"""Every CDK Provider-framework handler must RAISE when its work fails.

The Provider framework strips ``ResponseURL`` and answers CloudFormation itself:
SUCCESS for any normal return, FAILED only for an exception. A handler that
catches a failure and returns, whether ``{"Status": "FAILED"}``, a warning, or an
empty value written as if real, leaves a green stack with the work undone.
a test deployment, Oct 31 2026: the default search profile seed failed on a missing table,
returned FAILED, and the environment came up with no profile in Config.

The test runs each real handler (its own source, its own domain packages) in a
subprocess and replaces every AWS call:

1. **Success run.** Every call succeeds (``{}`` or a canned response). The handler
   must return; this proves the inputs reach the code that does the work, and
   records which AWS operations it makes.
2. **One failure per operation.** For each recorded operation, that one operation
   fails with ``AccessDeniedException`` and the handler must raise.

So a new ``except Exception: logger.warning(...)`` around any AWS call in any of
these handlers fails here. ``TOLERATED`` lists the calls a handler is allowed to
survive, each with its reason. Completeness against the synthesized app (every
Provider on-event Lambda is listed here or in ``EXEMPT``) is checked in
``tests/test_deploy_time_contracts.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import cache
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_REPO = _INFRA.parent
_RUNNER = Path(__file__).with_name("_run_handler.py")
_SHARED = str(_REPO / "layers" / "shared-utilities" / "python")

_API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
_FN_ARN = "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-worker"

#: Domain events and the hydration health metric are fire-and-forget across the
#: platform (shared_utilities.events.publish_event logs and continues; the metric is
#: documented best-effort in its handler). Failing a seed because the bus or
#: CloudWatch hiccupped would roll back rows that were written correctly.
_BEST_EFFORT = {
    "events.PutEvents": "domain events are fire-and-forget platform-wide (publish_event)",
    "cloudwatch.PutMetricData": "hydration health metric, best-effort by design",
}


def _inline(code: str, name: str, tmp_dir: Path) -> str:
    path = tmp_dir / f"{name}.py"
    path.write_text(code)
    return str(path)


def _inline_sources() -> dict[str, str]:
    """Inline (ZipFile) Provider handlers, taken from the constructs that ship them."""
    sys.path.insert(0, str(_INFRA))
    from constructs.compute import pre_deployment_validation as _pdv
    from constructs.domain.deprovision import DeprovisionService
    from constructs.edge import api_deployment
    from constructs.edge.automated_ui_deployment import AutomatedUIDeployment
    from constructs.edge.codebuild_trigger import CodeBuildTriggerConstruct

    return {
        "aws_exports": AutomatedUIDeployment._get_aws_exports_lambda_code(None),  # noqa: SLF001
        "api_deployment": api_deployment._HANDLER_CODE,  # noqa: SLF001
        "codebuild_trigger": CodeBuildTriggerConstruct._get_handler_code(),  # noqa: SLF001
        "pre_deployment_validation": _pdv.PreDeploymentValidationConstruct._get_provider_handler_code(
            None
        ),  # noqa: SLF001
        "deprovision": DeprovisionService._get_provider_handler_code(None),  # noqa: SLF001
    }


_ONE_INDEX = {
    "indexes": [
        {
            "backend": "opensearch",
            "description": "Marengo 3.0 visual clip embeddings for video \u2014 'find this moment'.",
            "embedding_space": "marengo-3.0",
            "expected_models": [
                {
                    "model_id": "twelvelabs.marengo-embed-3-0-v1:0",
                    "model_version": "3.0",
                    "provider_id": "bedrock",
                }
            ],
            "geometry": {
                "dimension": 512,
                "engine": "faiss",
                "method": "hnsw",
                "parameters": {"ef_construction": 256, "ef_search": 512, "m": 16},
                "similarity_metric": "cosine",
            },
            "granularity": "segment",
            "index_id": "vidx-video-visual-segment",
            "is_system": True,
            "modality": "video",
            "name": "Video \u00b7 Visual \u00b7 Segment",
            "opensearch": {
                "concrete_index": "vec-osm-0001-r001",
                "read_alias": "vec-osm-0001-read",
                "refresh_interval": "5s",
                "replicas": 1,
                "shards": 2,
                "write_alias": "vec-osm-0001-write",
            },
            "ordinal": 1,
            "provisioning_mode": "system",
            "representation": "visual",
            "revision": 1,
            "slug": "video-visual-segment",
            "status": "declared",
            "tenant_id": "default",
        }
    ],
    "routes": [
        {
            "alias": "video-visual-segment",
            "dimension": 512,
            "embedding_space": "marengo-3.0",
            "granularity": "segment",
            "is_default": True,
            "modality": "video",
            "name": "Video \u00b7 Visual \u00b7 Segment",
            "query_strategy": "single",
            "representation": "visual",
            "route_id": "vroute-video-visual-segment",
            "status": "active",
            "targets": [
                {
                    "index_id": "vidx-video-visual-segment",
                    "read_target": "vec-osm-0001-read",
                    "role": "read_write",
                    "target_kind": "opensearch_alias",
                    "weight": 1.0,
                    "write_target": "vec-osm-0001-write",
                }
            ],
            "tenant_id": "default",
            "write_index_id": "vidx-video-visual-segment",
        }
    ],
    "search_indexes": [],
}

#: id -> how to run it. ``file`` is repo-relative, or ``inline:<name>``.
HANDLERS: dict[str, dict] = {
    "seed_search_profile": {
        "file": "infra/custom_resources/seed_search_profile/handler.py",
        "env": {
            "SEARCH_CONFIG_TABLE_NAME": "ml2-dev-search-config",
            "CONFIG_TABLE_NAME": "ml2-dev-config",
        },
        "props": {"TenantId": "default", "SeedRevision": "1"},
    },
    "seed_tenant_resources": {
        "file": "infra/custom_resources/seed_tenant_resources/handler.py",
        "props": {
            "DefaultTenantId": "default",
            "DefinitionsHash": "h",
            "CONFIG_TABLE_NAME": "ml2-dev-config",
        },
    },
    "seed_dashboard": {
        "file": "infra/custom_resources/seed_dashboard/handler.py",
        "props": {"TableName": "ml2-dev-dashboard", "DefinitionsHash": "h"},
    },
    "seed_bedrock_provider": {
        "file": "infra/custom_resources/seed_bedrock_provider/handler.py",
        "props": {
            "TableName": "ml2-dev-models",
            "DefaultTenantId": "default",
            "Region": "us-east-1",
            "CatalogSyncFunctionName": "ml2-dev-models-catalog-sync",
            "SeedInternalProvider": "true",
            "SeedRevision": "2",
            "InternalCatalogDigest": "d",
        },
    },
    "seed_permission_sets": {
        "file": "infra/custom_resources/seed_permission_sets/handler.py",
        "props": {
            "TableName": "ml2-dev-permissions",
            "DefaultTenantId": "default",
            "DefinitionsHash": "h",
        },
    },
    "seed_platform_templates": {
        "file": "infra/custom_resources/seed_platform_templates/handler.py",
        "sys_path": ["backend/src/templates"],
        # Its manifests and bodies are generated at synth (git-ignored), so the test
        # builds them into a private copy of the handler directory.
        "bundle": "platform_templates",
        "props": {
            "TableName": "ml2-dev-templates",
            "ArtifactsBucketName": "ml2-dev-templates-artifacts",
        },
        # Empty HeadObject/GetItem answers read as "already published", so the success
        # run publishes nothing; a 404 on HeadObject is what a fresh install sees.
        "canned": {},
        "success_may_raise": "artifact already exists",
    },
    "agents_client_secret_copy": {
        "file": "infra/custom_resources/agents_client_secret_copy/handler.py",
        "props": {
            "UserPoolId": "us-east-1_abc",
            "ClientId": "client-1",
            "SecretArn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml2-dev-x",
        },
        "canned": {
            "cognito-idp.DescribeUserPoolClient": {"UserPoolClient": {"ClientSecret": "s3cr3t"}}
        },
    },
    "seed_managed_intake": {
        "file": "infra/custom_resources/seed_managed_intake/handler.py",
        "props": {
            "UploadAliasesTableName": "ml2-dev-upload-aliases",
            "UploadsBucketName": "ml2-dev-uploads",
            "DefaultTenantId": "default",
            "SeedRevision": "4",
        },
    },
    "seed_managed_connector": {
        "file": "infra/custom_resources/seed_managed_connector/handler.py",
        "props": {
            "UploadsBucketName": "ml2-dev-uploads",
            "BucketRegion": "us-east-1",
            "DefaultTenantId": "default",
            "ProvisioningWorkerArn": _FN_ARN,
            "SeedRevision": "1",
        },
    },
    "seed_initial_user_tenant": {
        "file": "infra/custom_resources/seed_initial_user_tenant/handler.py",
        "props": {
            "TableName": "ml2-dev-users",
            "UserPoolId": "us-east-1_pool",
            "InitialUserEmail": "admin@example.com",
            "DefaultTenantId": "default",
        },
        "canned": {
            "cognito-idp.AdminGetUser": {"UserAttributes": [{"Name": "sub", "Value": "sub-1"}]}
        },
    },
    "seed_face_indexes": {
        "file": "infra/custom_resources/seed_face_indexes/handler.py",
        "env": {"PLATFORM_API_BASE_URL": _API},
        "props": {"WorkerFunctionName": "ml2-dev-entities-face-index"},
        "canned": {
            "http": {"data": {"items": [{"tenantId": "default", "status": "active"}]}},
            "lambda.Invoke": {"StatusCode": 200, "Payload": {"__bytes__": "{}"}},
        },
    },
    "write_home_location": {
        "file": "infra/custom_resources/write_home_location/handler.py",
        "props": {
            "TableName": "ml2-dev-models-runtime",
            "Partition": "aws",
            "AccountId": "123456789012",
            "Region": "us-east-1",
            "NetworkProfile": {
                "subnetIds": ["subnet-a", "subnet-b"],
                "securityGroupId": "sg-model",
                "routeTableIds": ["rtb-a", "rtb-b"],
            },
            "ArtifactBucket": "ml2-dev-modelctl-artifacts-1234567-us-east-1",
            "ImageRepository": "ml2-dev-modelctl-images",
            "KmsKeyArn": "arn:aws:kms:us-east-1:123456789012:key/k",
            "EnabledDrivers": ["sagemaker-async"],
            "DriverVersionRange": ">=1 <2",
        },
    },
    # Existing-VPC lookup (design existing-vpc.md 5.1-5.6). A swallowed describe
    # failure would let CoreStack import a VPC nothing checked.
    "network_lookup": {
        "file": "infra/custom_resources/network_lookup/handler.py",
        "sys_path": ["infra"],
        "props": {
            "Action": "lookup",
            "Region": "us-east-1",
            "VpcId": "vpc-0123456789abcdef0",
            "PrivateSubnetIds": ["subnet-0aaaaaaaaaaaaaaa1", "subnet-0aaaaaaaaaaaaaaa2"],
            "ModelSubnetIds": [],
            "ModelSubnetCidrs": [],
            "ModelSubnetMask": "24",
            "Endpoints": [],
            "ResourcePrefix": "ml2",
            "Environment": "dev",
        },
        "canned": {
            "ec2.DescribeVpcs": {
                "Vpcs": [
                    {
                        "VpcId": "vpc-0123456789abcdef0",
                        "CidrBlock": "10.60.0.0/16",
                        "DhcpOptionsId": "default",
                    }
                ]
            },
            "ec2.DescribeVpcAttribute": {
                "EnableDnsSupport": {"Value": True},
                "EnableDnsHostnames": {"Value": True},
            },
            "ec2.DescribeSubnets": {
                "Subnets": [
                    {
                        "SubnetId": "subnet-0public000000001",
                        "AvailabilityZone": "us-east-1a",
                        "CidrBlock": "10.60.0.0/24",
                    },
                    {
                        "SubnetId": "subnet-0aaaaaaaaaaaaaaa1",
                        "AvailabilityZone": "us-east-1a",
                        "CidrBlock": "10.60.10.0/24",
                    },
                    {
                        "SubnetId": "subnet-0aaaaaaaaaaaaaaa2",
                        "AvailabilityZone": "us-east-1b",
                        "CidrBlock": "10.60.11.0/24",
                    },
                ]
            },
            "ec2.DescribeRouteTables": {
                "RouteTables": [
                    {
                        "RouteTableId": "rtb-public",
                        "Associations": [{"SubnetId": "subnet-0public000000001"}],
                        "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-1"}],
                    },
                    {
                        "RouteTableId": "rtb-private",
                        "Associations": [
                            {"SubnetId": "subnet-0aaaaaaaaaaaaaaa1"},
                            {"SubnetId": "subnet-0aaaaaaaaaaaaaaa2"},
                            {"Main": True},
                        ],
                        "Routes": [{"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1"}],
                    },
                ]
            },
            "ec2.DescribeNatGateways": {
                "NatGateways": [
                    {
                        "NatGatewayId": "nat-1",
                        "State": "available",
                        "SubnetId": "subnet-0public000000001",
                    }
                ]
            },
            "ec2.DescribeNetworkAcls": {
                "NetworkAcls": [
                    {
                        "NetworkAclId": "acl-1",
                        "IsDefault": True,
                        "Entries": [
                            {
                                "RuleNumber": 100,
                                "Egress": True,
                                "Protocol": "-1",
                                "RuleAction": "allow",
                                "CidrBlock": "0.0.0.0/0",
                            },
                            {
                                "RuleNumber": 100,
                                "Egress": False,
                                "Protocol": "-1",
                                "RuleAction": "allow",
                                "CidrBlock": "0.0.0.0/0",
                            },
                        ],
                    }
                ]
            },
        },
    },
    "network_lookup_probe": {
        "file": "infra/custom_resources/network_lookup/handler.py",
        "sys_path": ["infra"],
        "props": {
            "Action": "probe",
            "VpcId": "vpc-0123456789abcdef0",
            "PrivateSubnetIds": ["subnet-0aaaaaaaaaaaaaaa1"],
            "ProbeFunctions": ["ml2-dev-egress-probe-1"],
            "Hosts": ["sts.us-east-1.amazonaws.com"],
        },
        "canned": {
            "lambda.Invoke": {
                "StatusCode": 200,
                "Payload": {"__bytes__": '{"sts.us-east-1.amazonaws.com": {"ok": true}}'},
            }
        },
    },
    "seed_v2_intake_cors": {
        "file": "infra/custom_resources/intake_bucket_cors/handler.py",
        "props": {"BucketName": "ml2-dev-uploads", "AllowedOrigins": ["https://app.example.com"]},
    },
    "mcp_client_callbacks": {
        # Registers the app domain's /oauth/callback on each MCP client family's Cognito
        # client (read-modify-write). A swallowed failure here leaves a family whose
        # sign-in ends on "did not start here" with a green UIStack.
        "file": "infra/custom_resources/mcp_client_callbacks/handler.py",
        "props": {
            "UserPoolId": "us-east-1_pool",
            "ClientIds": ["client-a", "client-b"],
            "CallbackUrls": ["https://app.example.com/oauth/callback"],
        },
        "canned": {
            "cognito-idp.DescribeUserPoolClient": {
                "UserPoolClient": {
                    "ClientId": "client-a",
                    "UserPoolId": "us-east-1_pool",
                    "ClientName": "ml2-dev-mcp-claude",
                    "CallbackURLs": ["https://api.example.com/prod/oauth/callback"],
                    "AllowedOAuthFlows": ["code"],
                }
            }
        },
    },
    "instantiate_default_pipelines": {
        "file": "infra/custom_resources/instantiate_default_pipelines/handler.py",
        "env": {"PLATFORM_API_BASE_URL": _API, "ENVIRONMENT": "dev"},
        "props": {
            "EntriesJson": json.dumps(
                [
                    {
                        "plane": "internal_template",
                        "entry_id": "default-image-pipeline",
                        "version": "1.6.6",
                        "variables": {"pipeline_name": "Default-Image-Pipeline"},
                        "tenant_id": "default",
                    }
                ]
            )
        },
        # One body answers both the hydrate POST and the job poll GET.
        "canned": {
            "http": {"data": {"job": {"jobId": "job-1"}, "settled": True, "state": "completed"}}
        },
        "tolerated": {"cloudwatch.PutMetricData"},
    },
    "bootstrap_indexes": {
        "file": "backend/src/indexes/workers/bootstrap_indexes/handler.py",
        # One real declaration (the first system index and its route) from the synthesized app.
        "props": {
            "CONFIG_TABLE_NAME": "ml2-dev-config",
            "Version": "1",
            "Declarations": json.dumps(_ONE_INDEX),
        },
    },
    "nodes_seed_catalog": {
        "file": "backend/src/nodes/workers/seed_catalog/handler.py",
        "env": {
            "NODES_TABLE_NAME": "ml2-dev-nodes",
            "RESOURCE_PREFIX": "ml2",
            "ENVIRONMENT": "dev",
            "NODES_CONTENT_BUCKET": "ml2-dev-artifacts",
            "NODES_CONTENT_PREFIX": "nodes-content/nodes/",
            "BLOCKS_CONTENT_PREFIX": "nodes-content/blocks/",
            "OPENSEARCH_ENDPOINT": "search.example.com",
            "OPENSEARCH_REGION": "us-east-1",
        },
        "props": {
            "NodesTableName": "ml2-dev-nodes",
            "ContentBucket": "ml2-dev-artifacts",
            "ContentPrefix": "nodes-content/nodes/",
            "Version": "1",
        },
    },
    "schema_catalog_seeder": {
        # Wired by NAME: PipelineHydrationStack imports SchemaServiceStack's function.
        "file": "backend/src/schema/workers/seed_catalog/handler.py",
        "env": {
            "SCHEMA_TABLE_NAME": "ml2-dev-schema",
            "EVENT_BUS_NAME": "ml2-dev-events",
            "ENVIRONMENT": "dev",
        },
        "props": {"CatalogFingerprint": "f"},
        "tolerated": {"events.PutEvents"},
    },
    "media_signing_key": {
        "file": "backend/src/media/workers/signing_key_provisioner/handler.py",
        "function": "on_event",
        "props": {
            "SecretArn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml2-dev-signing",
            "PublicKeyName": "ml2-dev-media-signing",
            "KeyGroupName": "ml2-dev-media-keygroup",
        },
        "canned": {
            "cloudfront.CreatePublicKey": {"PublicKey": {"Id": "K1"}, "ETag": "e1"},
            "cloudfront.CreateKeyGroup": {"KeyGroup": {"Id": "G1"}, "ETag": "e2"},
        },
    },
    "cold_tier_glue_catalog": {
        "file": "infra/constructs/data/cold_tier/provisioner/handler.py",
        "props": {
            "Action": "GlueCatalog",
            "CatalogName": "s3tablescatalog",
            "FederatedIdentifier": "arn:aws:s3tables:us-east-1:123456789012:bucket/*",
        },
    },
    # The live-source line's two one-shot migrations (async: on_event starts the work,
    # is_complete polls it; the same file, so one entry covers both functions).
    "service_identity_migration": {
        "file": "infra/custom_resources/service_identity_migration/handler.py",
        "function": "on_event",
        "env": {
            "AUTH_TABLE_NAME": "ml2-dev-auth",
            "CONNECTORS_TABLE_NAME": "ml2-dev-connectors",
            "RESOURCE_PREFIX": "ml2",
            "ENVIRONMENT": "dev",
            "FLEET_REDEPLOY_FN_ARN": _FN_ARN,
            "CONNECTOR_PROVISIONING_FN_ARN": _FN_ARN,
            "S3_TARGET_VERSION": "4.2.0",
        },
        "props": {"Revision": "1", "S3TargetVersion": "4.2.0"},
        "canned": {
            "lambda.Invoke": {"StatusCode": 200, "Payload": {"__bytes__": "{}"}},
        },
    },
    "connector_settings_migration": {
        "file": "infra/custom_resources/connector_settings_migration/handler.py",
        "function": "on_event",
        "env": {
            "CONNECTORS_TABLE_NAME": "ml2-dev-connectors",
            "CONNECTOR_PROVISIONING_FN_ARN": _FN_ARN,
            "S3_TARGET_VERSION": "4.2.0",
        },
        "props": {"Revision": "1", "S3TargetVersion": "4.2.0"},
        "canned": {
            "lambda.Invoke": {"StatusCode": 200, "Payload": {"__bytes__": "{}"}},
        },
    },
    "agents_transaction_search": {
        # Ensures CloudWatch Transaction Search before the agent runtimes' trace
        # deliveries. A swallowed failure would surface later, and less clearly,
        # as the AWS::Logs::Delivery failure this resource exists to prevent.
        "file": "infra/custom_resources/transaction_search/handler.py",
        "props": {
            "Account": "123456789012",
            "Region": "us-east-1",
            "Partition": "aws",
            "PolicyName": "TransactionSearchXRayAccess",
            "SpansLogGroup": "aws/spans",
            "ApplicationSignalsLogGroup": "/aws/application-signals/data",
            "Revision": "1",
        },
        "canned": {
            "xray.GetTraceSegmentDestination": {"Destination": "XRay", "Status": "ACTIVE"},
            "xray.UpdateTraceSegmentDestination": {
                "Destination": "CloudWatchLogs",
                "Status": "ACTIVE",
            },
        },
    },
    "lambda_published_version": {
        # Publishes the version a warm Lambda's ``live`` alias serves. A swallowed
        # failure would leave the alias on a stale version, or fail later and less
        # clearly when CloudFormation reads a Version attribute that is not there.
        "file": "infra/custom_resources/publish_function_version/handler.py",
        "props": {
            "FunctionName": "ml2-dev-warm",
            "ConfigurationDigest": "0" * 64,
            "DeployTimeInputs": [],
        },
        "canned": {
            "lambda.GetFunctionConfiguration": {
                "State": "Active",
                "LastUpdateStatus": "Successful",
            },
            "lambda.PublishVersion": {"Version": "3"},
        },
    },
    # --- inline (ZipFile) handlers ---------------------------------------------
    "aws_exports": {
        "file": "inline:aws_exports",
        "env": {
            "REGION": "us-east-1",
            "BUCKET_NAME": "ml2-dev-ui",
            "SSM_USER_POOL_ID": "/ml2/dev/auth/user-pool-id",
            "SSM_USER_POOL_CLIENT_ID": "/ml2/dev/auth/user-pool-client-id",
            "SSM_IDENTITY_POOL_ID": "/ml2/dev/auth/identity-pool-id",
            "SSM_COGNITO_DOMAIN": "/ml2/dev/auth/cognito-domain",
            "API_ENDPOINT": _API,
            "DISTRIBUTION_ID": "E2EXAMPLE",
        },
        "canned": {"ssm.GetParameter": {"Parameter": {"Value": "us-east-1_value"}}},
    },
    "api_deployment": {
        "file": "inline:api_deployment",
        "props": {"RestApiId": "abc123", "StageName": "v1"},
        "canned": {"apigateway.CreateDeployment": {"id": "dep1"}},
    },
    "codebuild_trigger_sync": {
        "file": "inline:codebuild_trigger",
        "props": {"ProjectName": "ml2-dev-layer-build"},
        "canned": {
            "codebuild.StartBuild": {"build": {"id": "ml2-dev-layer-build:1"}},
            "codebuild.BatchGetBuilds": {
                "builds": [{"id": "ml2-dev-layer-build:1", "buildStatus": "SUCCEEDED"}]
            },
        },
    },
    "codebuild_trigger_async_start": {
        "file": "inline:codebuild_trigger",
        "function": "on_event",
        "props": {"ProjectName": "ml2-dev-layer-build"},
        "canned": {"codebuild.StartBuild": {"build": {"id": "ml2-dev-layer-build:1"}}},
    },
    "pre_deployment_validation": {
        "file": "inline:pre_deployment_validation",
        "env": {
            "STATE_MACHINE_ARN": "arn:aws:states:us-east-1:123456789012:stateMachine:ml2-dev-validation"
        },
        "props": {"ResourcePrefix": "ml2", "Environment": "dev"},
        "canned": {
            "stepfunctions.StartExecution": {
                "executionArn": "arn:aws:states:us-east-1:123456789012:execution:x:1"
            },
            "stepfunctions.DescribeExecution": {"status": "SUCCEEDED", "output": "{}"},
        },
    },
    # Acts only on Delete: a failed sweep must fail the stack delete, or the runtime
    # resources it could not remove are left behind with the stack reported deleted.
    "deprovision": {
        "file": "inline:deprovision",
        "request_type": "Delete",
        "env": {"SWEEPER_FUNCTION_NAME": "ml2-dev-deprovision-sweeper"},
        "props": {"Environment": "dev", "ResourcePrefix": "ml2"},
        "canned": {"lambda.Invoke": {"Payload": {"__bytes__": '{"status": "success"}'}}},
    },
}

#: Provider handlers deliberately NOT held to "raise on failure", with the reason.
#: Keys are matched against the synthesized app in test_deploy_time_contracts.py.
EXEMPT: dict[str, str] = {
    "infra/custom_resources/connector_settings_migration/handler.py": (
        "a connector whose migration fails is recorded in the progress item and the logs "
        "and left for an operator, by design: one bad record must not fail the deploy. "
        "Its own suite pins that and what does fail the resource "
        "(tests/unit/custom_resources/test_connector_settings_migration.py)"
    ),
    "infra/custom_resources/platform_seeder/handler.py": (
        "the Fabric seed reads back what it writes, which these stubs cannot fake; its "
        "own moto suite pins the contract "
        "(tests/unit/custom_resources/test_platform_seeder.py::"
        "test_a_failed_aws_call_fails_the_resource)"
    ),
    "infra/constructs/data/opensearch/provisioner/handler.py": (
        "talks to OpenSearch over opensearch-py, not botocore, so this injection cannot "
        "reach it; its own suite pins the contract "
        "(provisioner/tests/test_handler_dispatch.py::test_failure_RAISES_so_the_deploy_fails)"
    ),
    "backend/src/indexes/workers/content_index_reconcile/deploy_handler.py": (
        "its work is OpenSearch calls over opensearch-py, which this botocore injection "
        "cannot reach; its own suite pins the contract "
        "(backend/tests/indexes/workers/test_content_index_reconcile.py::"
        "TestDeployHandler::test_a_failed_mapping_fails_the_resource)"
    ),
    "inline:codebuild_trigger.is_complete": (
        "an is_complete poller: an unreadable status returns IsComplete=False and is "
        "polled again; the Provider's total_timeout fails the resource"
    ),
}


@cache
def _platform_templates_bundle(tmp_dir: Path) -> Path:
    """A copy of seed_platform_templates/ with the synth-time bundle written into it.

    ``catalog-manifest.json``, ``hydration-manifest.json``, ``catalog/`` and
    ``templates/`` are produced by PlatformTemplateSeeder on every synth and are
    git-ignored, so a checkout that has not synthesized (CI) does not have them.
    A private directory also keeps this test from racing a concurrent synth that
    rewrites the real one.
    """
    import shutil

    sys.path.insert(0, str(_INFRA))
    from constructs.domain.platform_template_seeder import PlatformTemplateSeeder

    source = _INFRA / "custom_resources" / "seed_platform_templates"
    target = tmp_dir / "bundles" / "seed_platform_templates"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("handler.py", "__init__.py"):
        shutil.copy2(source / name, target / name)
    # Neither writer reads instance state; the construct only supplies the paths.
    PlatformTemplateSeeder._write_bundle(None, _REPO, target, target / "templates")  # noqa: SLF001
    PlatformTemplateSeeder._write_catalog_bundle(None, target)  # noqa: SLF001
    return target


def _cfg(handler_id: str, fail: str | None, tmp_dir: Path) -> dict:
    spec = HANDLERS[handler_id]
    file = spec["file"]
    if spec.get("bundle") == "platform_templates":
        path = str(_platform_templates_bundle(tmp_dir) / "handler.py")
        sys_path = [str(Path(path).parent), _SHARED]
    elif file.startswith("inline:"):
        name = file.split(":", 1)[1]
        path = _inline(_inline_sources()[name], name, tmp_dir)
        sys_path = [str(tmp_dir)]
    else:
        path = str(_REPO / file)
        sys_path = [str(Path(path).parent), _SHARED]
        if file.startswith("backend/src/"):
            sys_path.append(str(_REPO / "backend" / "src" / file.split("/")[2]))
    sys_path += [str(_REPO / p) for p in spec.get("sys_path", [])]
    return {
        "file": path,
        "function": spec.get("function", "handler"),
        "env": spec.get("env", {}),
        "props": spec.get("props", {}),
        "canned": spec.get("canned", {}),
        "request_type": spec.get("request_type", "Create"),
        "sys_path": sys_path,
        "fail": fail,
    }


def _run(handler_id: str, fail: str | None, tmp_dir: Path) -> dict:
    proc = subprocess.run(
        [sys.executable, str(_RUNNER), json.dumps(_cfg(handler_id, fail, tmp_dir))],
        capture_output=True,
        text=True,
        timeout=180,
        env={k: v for k, v in os.environ.items() if not k.startswith("AWS_")},
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
    assert lines, f"{handler_id}: runner produced no result\n{proc.stderr[-3000:]}"
    return json.loads(lines[-1][len("RESULT ") :])


@cache
def _success(handler_id: str, tmp: str) -> dict:
    return _run(handler_id, None, Path(tmp))


@pytest.fixture(scope="module")
def tmp_dir(tmp_path_factory) -> str:
    return str(tmp_path_factory.mktemp("cr_handlers"))


@pytest.mark.parametrize("handler_id", sorted(HANDLERS))
def test_a_failed_aws_call_fails_the_custom_resource(handler_id, tmp_dir):
    spec = HANDLERS[handler_id]
    ok = _success(handler_id, tmp_dir)
    allowed = spec.get("success_may_raise")
    if ok["outcome"] != "returned":
        assert allowed and allowed in ok.get("error", ""), (
            f"{handler_id}: the all-success run should return, so the injected failures "
            f"below are what make it raise. Fix the inputs in HANDLERS.\n{ok.get('traceback')}"
        )
    operations = list(dict.fromkeys(c for c in ok["calls"] if c != "network.connect"))
    assert operations, (
        f"{handler_id}: the handler made no AWS call; the inputs never reach its work"
    )
    assert "network.connect" not in ok["calls"], f"{handler_id}: tried to open a socket"

    tolerated = spec.get("tolerated", set())
    unknown = tolerated - set(_BEST_EFFORT)
    assert not unknown, f"{handler_id}: tolerated calls need a reason in _BEST_EFFORT: {unknown}"

    swallowed = []
    for op in operations:
        if op in tolerated:
            continue
        result = _run(handler_id, op, Path(tmp_dir))
        # The success run proved the inputs work, so a raise here comes from the
        # injected failure (an HTTP failure surfaces as a status code, not a message).
        if result["outcome"] != "raised":
            swallowed.append(
                f"{op}: {result['outcome']} {result.get('error', result.get('returned', ''))[:200]}"
            )
    assert not swallowed, (
        f"{handler_id} was told {len(swallowed)} AWS call(s) failed and still answered "
        "the Provider framework normally, which CloudFormation records as SUCCESS. "
        "Raise instead:\n  " + "\n  ".join(swallowed)
    )


def test_every_handler_dir_under_custom_resources_is_covered():
    """A new custom resource directory has to be added to HANDLERS (or EXEMPT)."""
    listed = {
        Path(spec["file"]).parent.name
        for spec in HANDLERS.values()
        if not spec["file"].startswith("inline:")
    }
    not_custom_resources = {"agent_gateway_interceptor"}  # an AgentCore Gateway interceptor
    # Pinned by its own suite over moto (read-after-write the stubs here cannot fake):
    # tests/unit/custom_resources/test_platform_seeder.py::test_a_failed_aws_call_fails_the_resource
    own_suite = {"platform_seeder", "connector_settings_migration"}
    dirs = {
        p.name
        for p in (_INFRA / "custom_resources").iterdir()
        if p.is_dir() and (p / "handler.py").exists() and not p.name.startswith("__")
    }
    missing = dirs - listed - not_custom_resources - own_suite
    assert not missing, f"custom resources with no failure-contract coverage: {sorted(missing)}"
