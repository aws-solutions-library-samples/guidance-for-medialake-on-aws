"""Authentication and parameter-store path constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# SSM Parameter Paths
# =============================================================================


class SSMPaths:
    """SSM parameter paths for cross-stack references.

    All paths follow the pattern: /{resource_prefix}/{environment}/...
    Example: /ml2/dev/opensearch/endpoint
    """

    # Logs bucket paths
    @staticmethod
    def logs_bucket_name(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/logs/bucket-name"

    @staticmethod
    def logs_bucket_arn(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/logs/bucket-arn"

    # Artifacts bucket paths (layers, connectors, node lambdas, node content)
    @staticmethod
    def artifacts_bucket_name(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/artifacts/bucket-name"

    @staticmethod
    def artifacts_bucket_arn(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/artifacts/bucket-arn"

    # UI paths
    @staticmethod
    def cloudfront_domain(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/cloudfront-domain"

    @staticmethod
    def cloudfront_distribution_id(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/cloudfront-distribution-id"

    @staticmethod
    def ui_url(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/ui-url"

    # Deployed-source provenance (branch/commit of the tree that was deployed).
    # Written by PreDeploymentValidationStack from config.source_info; lets
    # tooling answer "what is deployed here?" from the account alone.
    @staticmethod
    def source_branch(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/source/branch"

    @staticmethod
    def source_commit(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/source/commit"

    @staticmethod
    def source_revision(resource_prefix: str, environment: str) -> str:
        """Human-readable ``branch@shortsha`` (plus ``-dirty``) for display."""
        return f"/{resource_prefix}/{environment}/source/revision"

    @staticmethod
    def external_config(resource_prefix: str, environment: str) -> str:
        """The external deploy config applied by scripts/resolve-deploy-config.py.

        ``s3://bucket/key@<version> sha256:<12 hex>``, or ``none``.
        """
        return f"/{resource_prefix}/{environment}/source/external-config"

    @staticmethod
    def ui_bucket_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the UI hosting S3 bucket name.

        Written by the UI deployment construct; consumed by tooling
        (e.g. ``make fetch-aws-exports``) to locate aws-exports.json.
        """
        return f"/{resource_prefix}/{environment}/ui-bucket-name"

    # Auth paths (Cognito) - shared across environments
    @staticmethod
    def cognito_user_pool_id(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/auth/user-pool-id"

    @staticmethod
    def cognito_user_pool_client_id(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/auth/user-pool-client-id"

    @staticmethod
    def cognito_identity_pool_id(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/auth/identity-pool-id"

    @staticmethod
    def cognito_domain(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/auth/cognito-domain"

    # MCP client access (OAuth front) paths, written by McpAccessStack
    @staticmethod
    def mcp_front_api_domain(resource_prefix: str, environment: str) -> str:
        """Hostname of the OAuth front's HTTP API; UIStack routes /oauth/* and /.well-known/oauth-* to it."""
        return f"/{resource_prefix}/{environment}/mcp/oauth-front/api-domain"

    @staticmethod
    def mcp_client_ids(resource_prefix: str, environment: str) -> str:
        """JSON object {family: Cognito app client id} for the enabled MCP client families."""
        return f"/{resource_prefix}/{environment}/mcp/oauth-front/client-ids"

    @staticmethod
    def mcp_client_ids_csv(resource_prefix: str, environment: str) -> str:
        """The same client ids as a comma-separated list, for the Gateway's allowedClients."""
        return f"/{resource_prefix}/{environment}/mcp/oauth-front/client-ids-csv"

    @staticmethod
    def cognito_federated_idps(resource_prefix: str, environment: str) -> str:
        """SSM path for the enabled enterprise federation IdP list.

        Written by AuthStack as a JSON array of ``{name, label}`` objects (never
        secrets); consumed by the ``aws-exports.json`` generator so the deployed
        frontend can offer each configured IdP on the sign-in surface.
        """
        return f"/{resource_prefix}/{environment}/auth/federated-idps"

    # Amazon Verified Permissions (AVP) paths
    @staticmethod
    def avp_policy_store_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the AVP Policy Store ID.

        Written by AuthorizationStack; consumed by ApiStack to configure the
        custom authorizer Lambda (AVP_POLICY_STORE_ID) and its IAM grant.
        """
        return f"/{resource_prefix}/{environment}/auth/avp-policy-store-id"

    @staticmethod
    def avp_identity_source_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the AVP Identity Source ID (Cognito federation)."""
        return f"/{resource_prefix}/{environment}/auth/avp-identity-source-id"

    @staticmethod
    def initial_user_email(resource_prefix: str, environment: str) -> str:
        """Get SSM path for the initial user email (for DynamoDB tenant seeding)."""
        return f"/{resource_prefix}/{environment}/auth/initial-user-email"

    # Agents paths
    @staticmethod
    def interface_agent_runtime_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the interface agent (AgentCore Runtime) ARN.

        Written by AgentsServiceStack; consumed by the UI's aws-exports.json
        generator and by scripts/setup-frontend-env.sh for local development.
        """
        return f"/{resource_prefix}/{environment}/agents/interface-agent-runtime-arn"

    @staticmethod
    def workflow_runtime_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the IAM-inbound (workflow) runtime's ARN.

        Written by AgentsServiceStack; read by the rollback runbook and the
        live-check preflight.
        """
        return f"/{resource_prefix}/{environment}/agents/workflow-runtime-arn"

    @staticmethod
    def agents_client_id(resource_prefix: str, environment: str, client: str) -> str:
        """SSM path for an agents Cognito client id.

        ``client`` is one of ``runtime``, ``gateway``, ``external-gateway`` or
        ``external-public``.
        """
        return f"/{resource_prefix}/{environment}/agents/clients/{client}/client-id"

    @staticmethod
    def agents_client_secret_arn(resource_prefix: str, environment: str, client: str) -> str:
        """SSM path for the ARN of an agents client's platform secret."""
        return f"/{resource_prefix}/{environment}/agents/clients/{client}/secret-arn"

    @staticmethod
    def agents_oauth_return_url(resource_prefix: str, environment: str) -> str:
        """SSM path for the OAuth landing route's URL (written by UIStack)."""
        return f"/{resource_prefix}/{environment}/agents/oauth/return-url"

    @staticmethod
    def agents_external_gateway_url(resource_prefix: str, environment: str) -> str:
        """SSM path for the external gateway's MCP URL."""
        return f"/{resource_prefix}/{environment}/agents/external-gateway/mcp-url"

    @staticmethod
    def agents_run_archive(resource_prefix: str, environment: str, key: str) -> str:
        """SSM path for one run-archive catalog value (``key``: table, namespace, workgroup)."""
        return f"/{resource_prefix}/{environment}/agents/run-archive/{key}"

    @staticmethod
    def agents_live_check(resource_prefix: str, environment: str, key: str) -> str:
        """SSM path under the live-check fixtures prefix (written only when enabled)."""
        return f"/{resource_prefix}/{environment}/agents/live-check/{key}"

    @staticmethod
    def agents_live_check_fixtures_enabled(resource_prefix: str, environment: str) -> str:
        """SSM path of the fixtures switch, written on every deploy as true or false.

        It gates the live-check identity bootstrap and holds no secret.
        """
        return f"/{resource_prefix}/{environment}/agents/live-check/fixtures-enabled"

    # Upload API paths
    @staticmethod
    def upload_api_endpoint(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/upload-api/endpoint"

    # Infrastructure bucket paths
    @staticmethod
    def infrastructure_bucket_name(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/infrastructure/bucket-name"

    @staticmethod
    def infrastructure_bucket_arn(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/infrastructure/bucket-arn"

    # Reports bucket paths
    @staticmethod
    def reports_bucket_name(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/reports/bucket-name"

    @staticmethod
    def reports_bucket_arn(resource_prefix: str, environment: str) -> str:
        return f"/{resource_prefix}/{environment}/reports/bucket-arn"

    # Runtime data bucket paths
    @staticmethod
    def runtime_data_bucket_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the runtime-data S3 bucket name."""
        return f"/{resource_prefix}/{environment}/runtime-data/bucket-name"

    @staticmethod
    def runtime_data_bucket_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the runtime-data S3 bucket ARN."""
        return f"/{resource_prefix}/{environment}/runtime-data/bucket-arn"

    # Playback journal bucket paths (dedicated bucket,
    # independent lifecycle; NEVER the runtime-data bucket's 90-day expiry)
    @staticmethod
    def playback_journal_bucket_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the Playback event-journal S3 bucket name."""
        return f"/{resource_prefix}/{environment}/pipelines/playback-journal-bucket-name"

    @staticmethod
    def playback_journal_bucket_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the Playback event-journal S3 bucket ARN."""
        return f"/{resource_prefix}/{environment}/pipelines/playback-journal-bucket-arn"

    # Managed media buckets (Derived = proxies/thumbnails; Display = UI/app artifacts)
    @staticmethod
    def downloads_bucket_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the asset-downloads (zips + job scratch) S3 bucket name."""
        return f"/{resource_prefix}/{environment}/assets/downloads-bucket-name"

    @staticmethod
    def downloads_bucket_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the asset-downloads S3 bucket ARN."""
        return f"/{resource_prefix}/{environment}/assets/downloads-bucket-arn"

    @staticmethod
    def derived_bucket_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the Derived (managed proxy/thumbnail) S3 bucket name."""
        return f"/{resource_prefix}/{environment}/media/derived-bucket-name"

    @staticmethod
    def derived_bucket_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the Derived S3 bucket ARN."""
        return f"/{resource_prefix}/{environment}/media/derived-bucket-arn"

    @staticmethod
    def display_bucket_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the Display (UI/app artifacts) S3 bucket name."""
        return f"/{resource_prefix}/{environment}/media/display-bucket-name"

    @staticmethod
    def display_bucket_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the Display S3 bucket ARN."""
        return f"/{resource_prefix}/{environment}/media/display-bucket-arn"

    # Media delivery (CloudFront signed cookies/URLs). The media plane reuses the
    # single distribution (cloudfront_domain / cloudfront_distribution_id); only
    # the signing key material is media-specific.
    @staticmethod
    def media_signing_key_pair_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the CloudFront public-key id used as the cookie/URL Key-Pair-Id."""
        return f"/{resource_prefix}/{environment}/media/signing-key-pair-id"

    @staticmethod
    def media_signing_key_secret_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the Secrets Manager ARN holding the CloudFront signing private key."""
        return f"/{resource_prefix}/{environment}/media/signing-key-secret-arn"

    # Pipeline node artifact paths
    @staticmethod
    def pipeline_node_artifact_s3_key(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a pipeline node's content-addressed artifact S3 key."""
        return (
            f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-s3-key"
        )

    @staticmethod
    def pipeline_trigger_artifact_s3_key(
        resource_prefix: str,
        environment: str,
        version: str = "v1.0.0",
    ) -> str:
        """SSM path for the shared pipeline trigger Lambda artifact S3 key."""
        return f"/{resource_prefix}/{environment}/pipeline-trigger/{version}/artifact-s3-key"

    @staticmethod
    def pipeline_trigger_artifact_hash(
        resource_prefix: str,
        environment: str,
        version: str = "v1.0.0",
    ) -> str:
        """SSM path for the pipeline trigger Lambda artifact SHA-256 hash."""
        return f"/{resource_prefix}/{environment}/pipeline-trigger/{version}/artifact-hash"

    @staticmethod
    def pipeline_node_artifact_hash(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a pipeline node's artifact SHA-256 hash."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-hash"

    @staticmethod
    def pipeline_node_built_at(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a pipeline node's build timestamp (ISO 8601 UTC)."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/built-at"

    @staticmethod
    def pipeline_node_runtime(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a pipeline node's runtime (e.g. ``python3.13``)."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/runtime"

    @staticmethod
    def pipeline_node_source_hash(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a pipeline node's source-directory hash."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/source-hash"

    @staticmethod
    def pipeline_node_image_uri(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a container-packaged pipeline node's ECR image URI.

        Written by the pipeline-node image build (CodeBuild → ECR) for nodes
        whose manifest declares ``packaging: "container"``. The value is a
        digest-pinned reference (``<repo>@sha256:...``) so the deploy worker
        provisions the exact image that was built, mirroring the content-
        addressed ``artifact-s3-key`` used for zip-packaged nodes.
        """
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/image-uri"

    @staticmethod
    def pipeline_node_image_digest(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a container-packaged pipeline node's image digest (sha256:...)."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/image-digest"

    # Shared/base container images. A DIFFERENT namespace from `pipeline-nodes`:
    # these images are not nodes and are not deployed per node — one image serves
    # every consumer (`onnx-inference` serves every registered ONNX model), so
    # keying them by node id would have implied a per-node image, which is the
    # thing the shared-image design exists to avoid.
    @staticmethod
    def pipeline_image_uri(
        resource_prefix: str,
        environment: str,
        image_id: str,
        version: str,
    ) -> str:
        """SSM path for a shared/base image's digest-pinned ECR URI.

        Written by ``buildspec-pipeline-node-images.yml``. Digest-pinned
        (``<repo>@sha256:...``) rather than a mutable tag because a consumer that
        pins by tag can have what it executes moved by an unrelated rebuild.
        """
        return f"/{resource_prefix}/{environment}/pipeline-images/{image_id}/{version}/image-uri"

    @staticmethod
    def pipeline_image_digest(
        resource_prefix: str,
        environment: str,
        image_id: str,
        version: str,
    ) -> str:
        """SSM path for a shared/base image's digest (``sha256:...``)."""
        return f"/{resource_prefix}/{environment}/pipeline-images/{image_id}/{version}/image-digest"

    @staticmethod
    def pipeline_node_packaging(
        resource_prefix: str,
        environment: str,
        node_id: str,
        version: str,
    ) -> str:
        """SSM path for a pipeline node's packaging (``zip`` or ``container``).

        Written only by the container image build; absence implies ``zip``.
        """
        return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/packaging"

    @staticmethod
    def pipeline_node_image_repository_uri(
        resource_prefix: str,
        environment: str,
    ) -> str:
        """SSM path for the shared pipeline-node container image ECR repository URI."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/image-repository-uri"

    @staticmethod
    def pipeline_node_image_repository_arn(
        resource_prefix: str,
        environment: str,
    ) -> str:
        """SSM path for the shared pipeline-node container image ECR repository ARN."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/image-repository-arn"

    # ECS Fargate node execution tier (EcsNodeCluster construct)
    @staticmethod
    def ecs_node_cluster_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the ECS cluster running pipeline node Fargate tasks."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/ecs/cluster-arn"

    @staticmethod
    def ecs_node_security_group_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the security group pipeline node Fargate tasks run with."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/ecs/security-group-id"

    @staticmethod
    def ecs_node_execution_role_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the pipeline node Fargate task EXECUTION role ARN."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/ecs/execution-role-arn"

    @staticmethod
    def ecs_node_log_group(resource_prefix: str, environment: str) -> str:
        """SSM path for the shared log group pipeline node Fargate tasks write to."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/ecs/log-group"

    # AWS Batch GPU node execution tier (BatchGpuNodeCompute construct)
    @staticmethod
    def batch_gpu_job_queue_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the AWS Batch job queue pipeline node GPU jobs are submitted to."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/batch-gpu/job-queue-arn"

    @staticmethod
    def batch_gpu_compute_environment_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the AWS Batch GPU compute environment ARN."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/batch-gpu/compute-environment-arn"

    @staticmethod
    def batch_gpu_instance_types(resource_prefix: str, environment: str) -> str:
        """SSM path for the comma-separated GPU instance types the tier may launch."""
        return f"/{resource_prefix}/{environment}/pipeline-nodes/batch-gpu/instance-types"

    # Base API Gateway paths
    @staticmethod
    def api_gateway_rest_api_id(resource_prefix: str, environment: str) -> str:
        """Get SSM path for REST API ID."""
        return f"/{resource_prefix}/{environment}/api-gateway/rest-api-id"

    @staticmethod
    def api_gateway_deployment_service_token(resource_prefix: str, environment: str) -> str:
        """SSM path for the shared API Gateway deployment custom resource's ServiceToken.

        Written by ApiStack (``ApiDeploymentProvider``), read by every service stack's
        ``ApiDeploymentTrigger``.
        """
        return f"/{resource_prefix}/{environment}/api-gateway/deployment-service-token"

    @staticmethod
    def api_gateway_rest_api_endpoint(resource_prefix: str, environment: str) -> str:
        """Get SSM path for REST API endpoint URL."""
        return f"/{resource_prefix}/{environment}/api-gateway/rest-api-endpoint"

    @staticmethod
    def api_gateway_stage_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for API Gateway stage ARN."""
        return f"/{resource_prefix}/{environment}/api-gateway/stage-arn"

    # Private API (network.private_deployment). Written by CoreStack only in that mode.
    @staticmethod
    def private_api_vpc_endpoint_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the ``execute-api`` interface endpoint the private API answers on."""
        return f"/{resource_prefix}/{environment}/api-gateway/private/vpc-endpoint-id"

    @staticmethod
    def private_api_vpc_endpoint_eni_ids(resource_prefix: str, environment: str) -> str:
        """SSM path for the endpoint's network interface ids (comma-separated).

        One per private subnet, so a consumer can split it with the registered
        subnet count (``constructs.core.vpc_import.subnet_count``).
        """
        return f"/{resource_prefix}/{environment}/api-gateway/private/vpc-endpoint-eni-ids"

    @staticmethod
    def private_api_vpc_endpoint_dns_entry(resource_prefix: str, environment: str) -> str:
        """SSM path for the endpoint's regional DNS entry, ``<hosted zone id>:<dns name>``.

        ApiStack aliases the private API's own host name to it in a private hosted zone,
        so callers in the VPC keep using ``<api-id>.execute-api.<region>.amazonaws.com``.
        """
        return f"/{resource_prefix}/{environment}/api-gateway/private/vpc-endpoint-dns-entry"

    # Private UI (network.private_deployment). Written by CoreStack only in that mode.
    @staticmethod
    def private_ui_s3_endpoint_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the S3 interface endpoint the UI load balancer forwards to."""
        return f"/{resource_prefix}/{environment}/ui/private/s3-endpoint-id"

    @staticmethod
    def private_ui_s3_endpoint_eni_ids(resource_prefix: str, environment: str) -> str:
        """SSM path for that endpoint's network interface ids (comma-separated)."""
        return f"/{resource_prefix}/{environment}/ui/private/s3-endpoint-eni-ids"

    @staticmethod
    def private_ui_agentcore_endpoint_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the ``bedrock-agentcore`` endpoint behind the UI's ``/runtimes/*``."""
        return f"/{resource_prefix}/{environment}/ui/private/agentcore-endpoint-id"

    @staticmethod
    def private_ui_agentcore_endpoint_eni_ids(resource_prefix: str, environment: str) -> str:
        """SSM path for that endpoint's network interface ids (comma-separated)."""
        return f"/{resource_prefix}/{environment}/ui/private/agentcore-endpoint-eni-ids"

    @staticmethod
    def api_gateway_waf_acl_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for WAF Web ACL ARN."""
        return f"/{resource_prefix}/{environment}/api-gateway/waf-acl-arn"

    @staticmethod
    def api_gateway_root_resource_id(resource_prefix: str, environment: str) -> str:
        """Get SSM path for REST API root resource ID."""
        return f"/{resource_prefix}/{environment}/api-gateway/root-resource-id"

    @staticmethod
    def api_gateway_authorizer_id(resource_prefix: str, environment: str) -> str:
        """Get SSM path for the API Gateway authorizer ID."""
        return f"/{resource_prefix}/{environment}/api-gateway/authorizer-id"

    @staticmethod
    def api_gateway_authorizer_type(resource_prefix: str, environment: str) -> str:
        """Get SSM path for the API Gateway authorizer type."""
        return f"/{resource_prefix}/{environment}/api-gateway/authorizer-type"

    @staticmethod
    def api_gateway_authorizer_lambda_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for the custom authorizer Lambda function ARN."""
        return f"/{resource_prefix}/{environment}/api-gateway/authorizer-lambda-arn"

    @staticmethod
    def x_origin_verify_secret_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for X-Origin-Verify secret ARN."""
        return f"/{resource_prefix}/{environment}/api-gateway/x-origin-verify-secret-arn"

    @staticmethod
    def api_key_hmac_secret_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the API-key HMAC secret ARN.

        The secret is auto-generated by AuthStack at deploy time — there is no
        operator step. Consumers (the custom authorizer and the auth-API Lambda)
        resolve the ARN from here, are granted read on it, and fetch the value at
        runtime. The plaintext is never placed in a Lambda environment variable.
        """
        return f"/{resource_prefix}/{environment}/auth/api-key-hmac-secret-arn"

    @staticmethod
    def cloudfront_api_url(resource_prefix: str, environment: str) -> str:
        """Get SSM path for CloudFront API URL (domain + /v1)."""
        return f"/{resource_prefix}/{environment}/cloudfront-api-url"

    # OpenSearch paths
    @staticmethod
    def opensearch_endpoint(resource_prefix: str, environment: str) -> str:
        """Get SSM path for OpenSearch domain endpoint."""
        return f"/{resource_prefix}/{environment}/opensearch/endpoint"

    @staticmethod
    def opensearch_domain_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for OpenSearch domain ARN."""
        return f"/{resource_prefix}/{environment}/opensearch/domain-arn"

    @staticmethod
    def opensearch_category_role_arn(resource_prefix: str, environment: str, category: str) -> str:
        """Get SSM path for OpenSearch FGAC category role ARN."""
        return f"/{resource_prefix}/{environment}/opensearch/roles/{category}-role-arn"

    # EventBridge paths
    @staticmethod
    def eventbus_name(resource_prefix: str, environment: str) -> str:
        """Get SSM path for EventBridge bus name."""
        return f"/{resource_prefix}/{environment}/eventbus/name"

    # DynamoDB paths
    @staticmethod
    def dynamo_table_name(resource_prefix: str, environment: str, domain: str) -> str:
        """Get SSM path for a DynamoDB table name by domain."""
        return f"/{resource_prefix}/{environment}/dynamo/{domain}/table-name"

    # SQS paths
    @staticmethod
    def sqs_queue_url(resource_prefix: str, environment: str, queue_name: str) -> str:
        """Get SSM path for an SQS queue URL."""
        return f"/{resource_prefix}/{environment}/sqs/{queue_name}/url"

    @staticmethod
    def sqs_queue_arn(resource_prefix: str, environment: str, queue_name: str) -> str:
        """Get SSM path for an SQS queue ARN."""
        return f"/{resource_prefix}/{environment}/sqs/{queue_name}/arn"

    # Core infrastructure paths
    @staticmethod
    def core_vpc_id(resource_prefix: str, environment: str) -> str:
        """Get SSM path for core VPC ID."""
        return f"/{resource_prefix}/{environment}/core/vpc-id"

    @staticmethod
    def core_private_subnet_ids(resource_prefix: str, environment: str) -> str:
        """Get SSM path for core private subnet IDs (comma-separated)."""
        return f"/{resource_prefix}/{environment}/core/private-subnet-ids"

    @staticmethod
    def core_private_subnet_azs(resource_prefix: str, environment: str) -> str:
        """SSM path for the private subnets' AZs (comma-separated).

        Emitted in the SAME ORDER as :meth:`core_private_subnet_ids`, so consumers
        can pair each subnet with the AZ it is actually in instead of assuming
        ``<region>a``/``<region>b``.
        """
        return f"/{resource_prefix}/{environment}/core/private-subnet-azs"

    @staticmethod
    def core_lambda_sg_id(resource_prefix: str, environment: str) -> str:
        """Get SSM path for core Lambda security group ID."""
        return f"/{resource_prefix}/{environment}/core/lambda-sg-id"

    @staticmethod
    def core_opensearch_sg_id(resource_prefix: str, environment: str) -> str:
        """Get SSM path for core OpenSearch security group ID."""
        return f"/{resource_prefix}/{environment}/core/opensearch-sg-id"

    @staticmethod
    def core_model_subnet_ids(resource_prefix: str, environment: str) -> str:
        """SSM path for the isolated runtime-model subnet IDs (comma-separated)."""
        return f"/{resource_prefix}/{environment}/core/model-subnet-ids"

    @staticmethod
    def core_model_subnet_azs(resource_prefix: str, environment: str) -> str:
        """SSM path for the model subnets' AZs (comma-separated).

        SAME ORDER as :meth:`core_model_subnet_ids`; consumers pair them by index.
        """
        return f"/{resource_prefix}/{environment}/core/model-subnet-azs"

    @staticmethod
    def core_model_route_table_ids(resource_prefix: str, environment: str) -> str:
        """SSM path for the model subnets' route table IDs (comma-separated).

        SAME ORDER as :meth:`core_model_subnet_ids`. ModelRuntimeStack attaches its
        restricted S3 gateway endpoint to exactly these route tables.
        """
        return f"/{resource_prefix}/{environment}/core/model-route-table-ids"

    @staticmethod
    def core_model_sg_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the runtime-model security group ID (443 to S3 only)."""
        return f"/{resource_prefix}/{environment}/core/model-sg-id"

    @staticmethod
    def core_network_mode(resource_prefix: str, environment: str) -> str:
        """SSM path: ``created`` (Media Lake's own VPC) or ``existing`` (a customer VPC)."""
        return f"/{resource_prefix}/{environment}/core/network/mode"

    @staticmethod
    def core_network_model_subnets(resource_prefix: str, environment: str) -> str:
        """SSM path: ``created`` (Media Lake made the model subnets) or ``existing``."""
        return f"/{resource_prefix}/{environment}/core/network/model-subnets"

    @staticmethod
    def core_kms_key_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for core KMS key ARN."""
        return f"/{resource_prefix}/{environment}/core/kms-key-arn"

    # Model runtime control plane
    @staticmethod
    def models_runtime_ssm_prefix(resource_prefix: str, environment: str) -> str:
        """SSM prefix under which ``ModelRuntimeStack`` publishes the runtime table."""
        return f"/{resource_prefix}/{environment}/models/runtime"

    @staticmethod
    def models_runtime_table_name(resource_prefix: str, environment: str) -> str:
        """SSM path for the ``models-runtime`` table name (the Models Service reads it)."""
        return f"{SSMPaths.models_runtime_ssm_prefix(resource_prefix, environment)}/table-name"

    @staticmethod
    def models_api_resource_id(resource_prefix: str, environment: str) -> str:
        """SSM path for the id of the shared API's ``/models`` resource.

        Written by ``ModelsServiceStack`` (which creates ``/models``) and read by
        ``ModelRuntimeStack``, which mounts ``/models/runtime`` beneath it. API Gateway
        refuses a second ``/models`` sibling, so the child stack must attach to the
        existing resource rather than create its own.
        """
        return f"/{resource_prefix}/{environment}/models/api/resource-id"

    @staticmethod
    def models_gateway_invoker_role_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the role that invokes location gateways (runtime-models F9 = A).

        Written by ``ModelsServiceStack``: the async job worker's execution role, which is the
        only principal a location gateway's resource policy admits. Read at run time by the
        runtime's location worker, so neither stack depends on the other.
        """
        return f"/{resource_prefix}/{environment}/models/gateway-invoker-role-arn"

    # S3 Vector Bucket paths
    @staticmethod
    def s3_vector_bucket_name(resource_prefix: str, environment: str) -> str:
        """Get SSM path for S3 Vector Bucket name."""
        return f"/{resource_prefix}/{environment}/s3-vectors/bucket-name"

    @staticmethod
    def s3_vector_bucket_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for S3 Vector Bucket ARN."""
        return f"/{resource_prefix}/{environment}/s3-vectors/bucket-arn"

    # Satellite management paths
    @staticmethod
    def satellite_manager_role_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for Satellite Region Manager IAM role ARN."""
        return f"/{resource_prefix}/{environment}/satellite/manager-role-arn"

    @staticmethod
    def satellite_manager_state_machine_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for Satellite Region Manager Step Functions state machine ARN."""
        return f"/{resource_prefix}/{environment}/satellite/manager-state-machine-arn"

    # MediaConvert paths
    @staticmethod
    def mediaconvert_endpoint_url(resource_prefix: str, environment: str) -> str:
        """Get SSM path for MediaConvert API endpoint URL."""
        return f"/{resource_prefix}/{environment}/mediaconvert/endpoint-url"

    @staticmethod
    def mediaconvert_execution_role_arn(resource_prefix: str, environment: str) -> str:
        """Get SSM path for MediaConvert execution role ARN."""
        return f"/{resource_prefix}/{environment}/mediaconvert/execution-role-arn"

    @staticmethod
    def mediaconvert_queue_arn(resource_prefix: str, environment: str) -> str:
        """SSM path for the pipeline MediaConvert queue ARN (2.4.0 reframing)."""
        return f"/{resource_prefix}/{environment}/mediaconvert/queue-arn"
