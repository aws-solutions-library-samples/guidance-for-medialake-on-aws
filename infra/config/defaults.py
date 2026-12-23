"""Default configuration values for MediaLake.

This module defines the code-level defaults that form the base layer
of the configuration hierarchy. These values are used when not
overridden by base-config.json or environment-specific configurations.

The defaults follow the 3-layer configuration hierarchy:
1. Code defaults (this file) - lowest priority
2. Shared base (base-config.json) - medium priority
3. Environment overrides ({env}/base-config/config.json) - highest priority
"""

from __future__ import annotations

import copy
from typing import Any

from config.limits import LIMIT_BOUNDS
from constants import BedrockModels

# Default deployment configuration
DEPLOYMENT_DEFAULTS: dict[str, Any] = {
    "resource_prefix": "ml",  # Used for resource naming: {resource_prefix}-{environment}-{name}
    # Note: 'environment' is set dynamically by ConfigManager.get_config(env)
    "friendly_name": "Media Lake",  # Display name surfaced in the UI (e.g. "{friendly_name} Health")
    # Debounce applied to UI inputs that drive a server fetch (search boxes, facet
    # text fields). Deployment-tunable because the right value depends on how far
    # the deployment sits from its API and how expensive its list queries are: a
    # local dev stack wants it low for responsiveness, a deployment with a slow
    # search tier or metered query costs wants it higher. Absent → the frontend's
    # own 300ms default.
    "ui_debounce_ms": 300,
    # Seconds into a video of the still the UI shows before it plays. Looked up from
    # the asset's scrub track at display time (so it can be changed later without
    # reprocessing); the pipeline's poster.jpg is the fallback when that lookup finds
    # nothing. Absent -> the frontend's own default of 3.
    "poster_frame_seconds": 3,
    # Leave the example Spaces (manifest "example": true) out of the UI build. On by
    # default so a configuration that says nothing ships none; dev opts in.
    "spaces_exclude_examples": True,
    "enable_encryption": True,
    "enable_versioning": True,
    "enable_cloudtrail": True,
    # Count limits. Defaults and bounds live in config.limits so the
    # model, this table and the stacks cannot disagree.
    **{name: default for name, (default, _lo, _hi) in LIMIT_BOUNDS.items()},
}

# Default OpenSearch configuration
OPENSEARCH_DEFAULTS: dict[str, Any] = {
    "engine_version": "3.6",
    "data_node_count": 2,
    "data_node_type": "t3.medium.search",
    "volume_size_gb": 100,
    "availability_zone_count": 2,
}

# Default Lambda configuration
LAMBDA_DEFAULTS: dict[str, Any] = {
    "default_memory_mb": 256,
    "default_timeout_seconds": 60,
    "long_running_timeout_seconds": 900,
    "api_timeout_seconds": 35,
    "background_memory_mb": 1024,
    "background_timeout_seconds": 300,
    "log_level": "INFO",
    "log_retention_days": 30,
    "debug_mode": False,
    "enable_tracing": True,
    "metrics_namespace": "MediaLake",
}

# Default CloudFront configuration
CLOUDFRONT_DEFAULTS: dict[str, Any] = {
    "price_class": "PriceClass_100",
    "default_ttl_seconds": 86400,
    "min_ttl_seconds": 0,
    "max_ttl_seconds": 31536000,
}

# Default S3 configuration
S3_DEFAULTS: dict[str, Any] = {
    "default_expiration_days": 90,
    "logs_expiration_days": 365,
    # How long a WORKING artifact survives — a pipeline execution's intermediate
    # data, and the media a model generated before anyone chose to keep it.
    #
    # One value for both because they are the same kind of thing: output the
    # platform produced, useful for a while, not the system of record. They had
    # drifted apart (pipeline data 90 days, generated media 7) which meant a
    # generated clip could expire while the pipeline data from the same week was
    # still there, and a user who came back to save something found it gone.
    #
    # Distinct from `default_expiration_days` above, which is a dormant generic
    # key: naming a "default for all buckets" and then honouring it in exactly two
    # would misdescribe it. The asset buckets deliberately have no expiry.
    "working_artifact_expiration_days": 90,
}

# Default DynamoDB configuration
DYNAMODB_DEFAULTS: dict[str, Any] = {
    "pitr_max_recovery_days": 30,  # Max days for point-in-time recovery (AWS max: 35)
    "enable_encryption": True,
    "encryption_type": "AWS_MANAGED",  # AWS_MANAGED, DYNAMO_OWNED, or CUSTOMER_MANAGED
}

# Default media-delivery configuration.
# Managed media (Derived/Display buckets) is served via CloudFront with
# tenant-scoped signed cookies (view/stream) + signed URLs (download).
MEDIA_DELIVERY_DEFAULTS: dict[str, Any] = {
    "signed_cookie_ttl_seconds": 3600,  # session cookie lifetime (view/stream)
    "signed_url_ttl_seconds": 300,  # download URL lifetime
    "display_orphan_expiration_days": 30,  # lifecycle for superseded display objects
    "derived_intelligent_tiering": True,  # automatic tiers only (no archive — preserves instant playback)
    "media_path_prefix": "/media",  # CloudFront path behaviors live under here
}

# Default infrastructure configuration
INFRASTRUCTURE_DEFAULTS: dict[str, Any] = {
    "opensearch": OPENSEARCH_DEFAULTS,
    "lambda": LAMBDA_DEFAULTS,
    "media_delivery": MEDIA_DELIVERY_DEFAULTS,
}

# Default audit configuration
AUDIT_DEFAULTS: dict[str, Any] = {
    "cloudtrail_retention_days": 90,
    "cloudwatch_logs_retention_days": 30,
    "s3_access_logs_retention_days": 90,
}

# Default pipeline configurations
PIPELINE_INGESTION_DEFAULTS: dict[str, Any] = {
    "batch_size": 100,
    "parallelism": 4,
    "timeout_seconds": 300,
}

PIPELINE_PROCESSING_DEFAULTS: dict[str, Any] = {
    "batch_size": 50,
    "parallelism": 2,
    "timeout_seconds": 600,
}

# Retention applied to per-pipeline node/trigger Lambda log groups, and the
# value the step-logs API reports so it can say "these logs aged out" instead
# of rendering an expired step as silent. 0 means never expire.
PIPELINE_STEP_LOG_RETENTION_DAYS_DEFAULT = 30

# Whether each pipeline's state machine logs its execution history to a
# per-pipeline vended CloudWatch log group (the source the per-step lifecycle
# ingest subscribes to). Attaching a logging configuration is the only part of
# provisioning that can fail CreateStateMachine, so this stays a switch: false
# restores the previous deploy path with no code change.
PIPELINE_SFN_LOGGING_ENABLED_DEFAULT = True

PIPELINES_DEFAULTS: dict[str, Any] = {
    "ingestion": PIPELINE_INGESTION_DEFAULTS,
    "processing": PIPELINE_PROCESSING_DEFAULTS,
    "step_log_retention_days": PIPELINE_STEP_LOG_RETENTION_DAYS_DEFAULT,
    "sfn_logging_enabled": PIPELINE_SFN_LOGGING_ENABLED_DEFAULT,
}

# Cost-fact retention, per tier.
#
# Each domain records the cost of what IT consumed into ITS OWN store, then
# publishes to its own Iceberg namespace for the conformed cross-domain views.
# The durations below drive that tiering, so a dev environment can keep days
# where production keeps months. Every one flows through the normal 3-layer
# config hierarchy (defaults -> base-config.json -> per-env -> deploy-config).
#
# The hot window is deliberately short: it exists for the live UI and for the
# per-invocation detail an operator drills into, not as the system of record.
# The DURABLE record is the cold tier, which is why hot expiry must never be the
# only copy of a cost — the archiver writes cold BEFORE the hot row is deleted.
COST_RETENTION_DEFAULTS: dict[str, Any] = {
    # DynamoDB TTL on per-invocation cost facts (the live UI reads this).
    "hot_days": 7,
    # OpenSearch ISM: searchable/aggregatable window before rollover to warm.
    "warm_hot_days": 30,
    # ISM: additional days in the warm state before the index is deleted.
    "warm_total_days": 90,
    # ISM windows for the model-invocations fast tier. Separate from the cost
    # windows: cost aggregates stay searchable for a chargeback cycle, while an
    # invocation list is a live operational view whose long tail lives in Iceberg.
    "invocations_warm_hot_days": 30,
    "invocations_warm_total_days": 90,
    # Prompt execution records and their S3 payloads keep
    # ``invocations_warm_total_days``; the per-prompt and per-tenant usage rollups
    # built from them keep this long. Rollups outlive the records
    # they were built from, so a usage report can span a period whose individual
    # executions have expired.
    "prompt_usage_rollup_days": 400,
    # Iceberg cold tier. 0 means never expire — cost history is the audit trail
    # for chargeback, so expiring it silently is not a default anyone should
    # inherit. Set a value explicitly if a retention policy requires one.
    "cold_days": 0,
    # S3 Tables storage class for cold tables. INTELLIGENT_TIERING moves files
    # Frequent -> Infrequent (30 days unaccessed) -> Archive Instant Access (90
    # days) at millisecond latency with no retrieval fees, and confines compaction
    # cost to the Frequent tier — which is what makes both the few-logs and the
    # many-logs tenant cheap.
    #
    # IMMUTABLE per table: there is no PutTableStorageClass, so a table created
    # STANDARD can only change by being recreated.
    "cold_storage_class": "INTELLIGENT_TIERING",
    # Partition granularity for cold exports, and the unit the retention DELETE
    # works in. Applied by the Spark writer, because neither s3tables:CreateTable
    # (schema only) nor Athena's Iceberg DDL (no partition evolution) can express
    # it. 'day' suits the current volume; 'hour' only pays off under heavy write.
    "cold_partition_granularity": "day",
    # Compaction strategy for Spark-written cold tables. A new table defaults to
    # `auto`, which resolves to `binpack` when no sort order is declared — packing
    # by file size and ignoring the columns queries filter on. 'sort' additionally
    # requires a sort order, which only the Spark writer can declare.
    "cold_compaction_strategy": "sort",
    # Target compacted file size in MB, 64-512. S3 Tables defaults to 512. Files
    # under 128 KB are not eligible for Intelligent-Tiering auto-tiering at all,
    # so compacting up is what makes the tiering apply.
    "cold_compaction_target_file_size_mb": 512,
    # Ensure the account-level s3tablescatalog federated Glue catalog exists. ON
    # by default: Athena cannot read the cold tier without it, and the cold-tier
    # provisioner cannot evolve a schema either (it uses Athena DDL). It is an
    # account SINGLETON, but the resource behind it ADOPTS an existing catalog
    # rather than failing, so several environments per account deploy fine.
    "register_glue_catalog": True,
}

# Whether the custom authorizer meters every request against the shared
# DynamoDB rate-limit counters.
#
# OFF by default. Metering is a capacity control rather than an authorization
# decision, and the limits it enforces (per-key ``rateLimit``, and the JWT/IAM
# figures) are deliberately permissive backstops against runaway callers, not
# part of the security boundary. Defaulting off keeps a new or load-testing
# environment from throttling itself, and keeps the counter writes off the hot
# path until an operator opts in.
#
# Enabling it changes nothing about who may call what: authentication, route
# capabilities, API-key IP allowlists and API-key resource scopes apply either
# way. Turn it on per environment once expected traffic is understood.
API_RATE_LIMITING_ENABLED_DEFAULT = False

API_DEFAULTS: dict[str, Any] = {
    "rate_limiting_enabled": API_RATE_LIMITING_ENABLED_DEFAULT,
}

# Default agent configurations
AGENT_METADATA_EXTRACTION_DEFAULTS: dict[str, Any] = {
    "model_version": "v1.0",
    "confidence_threshold": 0.8,
}

AGENT_ANALYSIS_DEFAULTS: dict[str, Any] = {
    "model_version": "v1.0",
}

AGENTS_DEFAULTS: dict[str, Any] = {
    "metadata_extraction": AGENT_METADATA_EXTRACTION_DEFAULTS,
    "analysis": AGENT_ANALYSIS_DEFAULTS,
    # No interface_agent_model_id: unset means the bare id of default_claude_model,
    # resolved per Region by AgentsService.
    "default_claude_model": BedrockModels.DEFAULT_CLAUDE_MODEL,
}

# Face-recognition feature flags. Six independent decisions,
# not one switch, because they are made by different people for different reasons.
#
# `suggestion_enabled`, `enrollment_enabled` and `unattended_identities` all
# default to TRUE: the feature is OPT-OUT. A deployment that wants face
# recognition gets the whole working path — read the collection, store vectors,
# name unattended — without having to discover three flags, which is what the
# opt-in posture cost in practice: the shipped `person-identity-pipeline` template
# will not deploy at all unless all three are on, so "default" and "usable" were
# different configurations.
#
# What that means, stated plainly: an environment that inherits these defaults
# STORES FACE VECTORS and lets a machine name people with no human review. An
# environment that must not do that opts out by setting all three to false —
# a PARTIAL opt-out is refused at synth, because the validator repairs nothing
# and the flags it would need are still inherited true. `prod` and `euw` both
# carry the explicit three; see infra/config/environments/ and FacesConfig.
FACES_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "suggestion_enabled": True,
    "auto_accept_matches": True,
    "enrollment_enabled": True,
    "unattended_identities": True,
    "celebrity_naming_enabled": True,
    # Voiceprint storage: OPT-IN, unlike faces. A tenant's
    # `identity.voiceprints: persistent` is refused while this is false.
    "voice_enrollment_enabled": False,
    # The artifact prefix's own retention clock, not the bucket's
    # 90-day lifecycle. It holds face crops.
    "run_artifact_ttl_days": 30,
}

# Shot detection. Its own block rather than a face setting, because the `shots`
# lane is a general structural signal useful to a deployment that never runs face
# recognition. Requires `onnx.enabled` (the embed step invokes the runtime).
SHOTS_DEFAULTS: dict[str, Any] = {
    "enabled": True,
}

# ONNX inference runtime — a platform capability with consumers beyond faces.
ONNX_DEFAULTS: dict[str, Any] = {
    "enabled": True,
}

# AWS Batch GPU node tier (aws_batch execution pattern; the RED RAW pipeline's
# REDline decode). OFF by default: GPU instance-hours are the most expensive
# compute in the platform and the tier's only consumer needs a licence-gated
# bring-your-own binary. Enable per environment in deploy-config.yaml.
BATCH_GPU_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "instance_types": ["g6.2xlarge", "g5.2xlarge", "g4dn.2xlarge"],
    "max_vcpus": 64,
    "spot": False,
    "root_volume_gib": 500,
}

# Search intent router: how Search uses the router once it is installed (it is a
# runtime model, task 4.4). Not consulted until `consult_on_query` says so.
INTENT_ROUTER_DEFAULTS: dict[str, Any] = {
    "consult_on_query": False,
    "capture_channel_ranks": False,
    "budget_ms": 8000,
}


# Runtime-model control plane. No experimental driver
# and no residency claim by default: a nonprod environment opts into an `experimental`
# driver by naming it, and ModelRuntimeStack ignores the list in production. Accepted
# drivers (`sagemaker-async`) need no flag.
MODEL_RUNTIME_DEFAULTS: dict[str, Any] = {
    "experimental_drivers": [],
    "home_location": {"residency": {"jurisdictions": [], "tags": []}},
    # Accounts home's location manager may enter; none by default.
    "locations": {"accounts": [], "organization_id": None},
}


def get_code_defaults() -> dict[str, Any]:
    """Get the complete code defaults dictionary.

    Returns:
        Dictionary containing all default configuration values
        structured to match the MergedConfig model.
    """
    return {
        "deployment": DEPLOYMENT_DEFAULTS.copy(),
        "infrastructure": {
            "opensearch": OPENSEARCH_DEFAULTS.copy(),
            "lambda": LAMBDA_DEFAULTS.copy(),
            "cloudfront": CLOUDFRONT_DEFAULTS.copy(),
            "s3": S3_DEFAULTS.copy(),
            "dynamodb": DYNAMODB_DEFAULTS.copy(),
        },
        "audit": AUDIT_DEFAULTS.copy(),
        "pipelines": {
            "ingestion": PIPELINE_INGESTION_DEFAULTS.copy(),
            "processing": PIPELINE_PROCESSING_DEFAULTS.copy(),
            "step_log_retention_days": PIPELINE_STEP_LOG_RETENTION_DAYS_DEFAULT,
            "sfn_logging_enabled": PIPELINE_SFN_LOGGING_ENABLED_DEFAULT,
        },
        "cost_retention": COST_RETENTION_DEFAULTS.copy(),
        "api": API_DEFAULTS.copy(),
        "agents": {
            "metadata_extraction": AGENT_METADATA_EXTRACTION_DEFAULTS.copy(),
            "analysis": AGENT_ANALYSIS_DEFAULTS.copy(),
            "default_claude_model": BedrockModels.DEFAULT_CLAUDE_MODEL,
            # Agent Fabric deploy-config keys.
            "run_retention_days": 90,
            "session_retention_days": 90,
            "record_run_content": True,
            "runtime_tracing_enabled": True,
            "live_check_fixtures_enabled": False,
        },
        # Identity feature blocks. Deep-copied per section (the ONNX
        # `models` list would otherwise be shared across every call, so one
        # environment's override would mutate the defaults every later environment
        # merges from).
        "faces": FACES_DEFAULTS.copy(),
        "shots": SHOTS_DEFAULTS.copy(),
        "onnx": dict(ONNX_DEFAULTS),
        "batch_gpu": {
            **BATCH_GPU_DEFAULTS,
            "instance_types": list(BATCH_GPU_DEFAULTS["instance_types"]),
        },
        "intent_router": dict(INTENT_ROUTER_DEFAULTS),
        "models": {"runtime": copy.deepcopy(MODEL_RUNTIME_DEFAULTS)},
        # Custom resource tags (key/value) applied to every CDK stack and to
        # runtime-provisioned resources (pipelines, connectors). Override in
        # base-config.json or the per-environment config. S3 objects are never tagged.
        "tags": {},
        # Integration Service. ``cmk_arn`` is an OPTIONAL operator-supplied KMS key
        # used to encrypt integration credential secrets. Empty = the AWS-managed
        # ``aws/secretsmanager`` key. When set, the Integration Service Lambdas are
        # granted use of the key (scoped by ``kms:ViaService``); the key policy must
        # also allow this account's roles to use it.
        "integrations": {
            "cmk_arn": "",
        },
    }
