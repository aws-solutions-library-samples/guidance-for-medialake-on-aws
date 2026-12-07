"""Pipelines API Lambda handler."""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import api_middleware, register_exception_handlers

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="pipelines",
    checks=(
        dynamo_table_check("pipelines-table", table_env="PIPELINES_TABLE_NAME"),
        dynamo_table_check("executions-table", table_env="EXECUTIONS_TABLE_NAME"),
    ),
)


# Register all route modules
from routes.abort_execution import register_abort_execution_route  # noqa: E402
from routes.advanced_features import register_advanced_feature_routes  # noqa: E402
from routes.agent_run import register_agent_run_route  # noqa: E402
from routes.async_job_webhook import register_async_job_webhook_route  # noqa: E402
from routes.batch_retry import register_batch_retry_route  # noqa: E402
from routes.clone_pipeline import register_clone_pipeline_route  # noqa: E402
from routes.correlation import register_correlation_routes  # noqa: E402
from routes.create_pipeline import register_create_pipeline_route  # noqa: E402
from routes.delete_pipeline import register_delete_pipeline_route  # noqa: E402
from routes.execution_cost import register_execution_cost_route  # noqa: E402
from routes.execution_steps import register_execution_steps_routes  # noqa: E402
from routes.export_pipeline import register_export_pipeline_route  # noqa: E402
from routes.get_execution import register_get_execution_route  # noqa: E402
from routes.get_execution_snapshot import (  # noqa: E402
    register_get_execution_snapshot_route,
)
from routes.get_pipeline import register_get_pipeline_route  # noqa: E402
from routes.get_step_logs import register_get_step_logs_route  # noqa: E402
from routes.list_executions import (  # noqa: E402
    register_execution_facets_route,
    register_list_executions_route,
)
from routes.list_pipelines import register_list_pipelines_route  # noqa: E402
from routes.manage_aliases import register_alias_routes  # noqa: E402
from routes.manage_circuits import register_circuit_routes  # noqa: E402
from routes.manage_drafts import register_draft_routes  # noqa: E402
from routes.manage_variables import register_variable_routes  # noqa: E402

# V1.1 routes
from routes.manage_versions import register_version_routes  # noqa: E402
from routes.metrics import register_metrics_route  # noqa: E402
from routes.node_preview import register_node_preview_route  # noqa: E402
from routes.node_run_verification import (  # noqa: E402
    register_node_run_verification_route,
)
from routes.pipeline_state import register_pipeline_state_routes  # noqa: E402
from routes.playback import register_playback_routes  # noqa: E402
from routes.promotion_diff import register_promotion_diff_route  # noqa: E402
from routes.prompt_references import (  # noqa: E402
    register_prompt_references_route,
)
from routes.redeploy_pipeline import register_redeploy_pipeline_route  # noqa: E402
from routes.replay_invalidations import (  # noqa: E402
    register_replay_invalidation_routes,
)
from routes.resume_execution import register_resume_execution_route  # noqa: E402
from routes.retry_execution import register_retry_execution_route  # noqa: E402
from routes.run_groups import register_run_group_routes  # noqa: E402
from routes.runnable_pipelines import register_runnable_pipelines_route  # noqa: E402
from routes.search_execution_logs import (  # noqa: E402
    register_search_execution_logs_route,
)
from routes.step_artifacts import register_step_artifacts_route  # noqa: E402
from routes.test_pipeline import register_test_pipeline_route  # noqa: E402
from routes.toggle_pipeline import register_toggle_pipeline_routes  # noqa: E402
from routes.trigger_pipeline import register_trigger_pipeline_route  # noqa: E402
from routes.update_pipeline import register_update_pipeline_route  # noqa: E402
from routes.validate_pipeline import register_validate_pipeline_route  # noqa: E402

# IMPORTANT: Register /pipelines/validate, /pipelines/status, /pipelines/metrics,
# and /pipelines/executions routes BEFORE /{pipelineId} routes to avoid path
# conflicts. /pipelines/health is registered above by register_health_route.
#
# The /pipelines/review/callback stub route is retired: the Review
# Service now owns review lifecycle end to end and resumes workflows via its
# own SendTaskSuccess/SendTaskFailure custody (reviews infra/sfn_callback).
register_async_job_webhook_route(app)
register_validate_pipeline_route(app)
register_metrics_route(app)
# Literal /pipelines/runnable and /pipelines/run-groups paths must
# precede the /pipelines/{pipelineId} wildcard routes (path-ordering rule).
register_runnable_pipelines_route(app)
# Agent-launched run on an asset (golden path): /pipelines/{id}/agent-run
# publishes AgentTriggerRequested with the launching user as initiator.
register_agent_run_route(app)
# Literal /pipelines/replay-invalidations must precede the
# /pipelines/{pipelineId} wildcard routes (path-ordering rule).
register_replay_invalidation_routes(app)
# Literal /pipelines/internal/* (IAM-gated verification
# read) must precede the /pipelines/{pipelineId} wildcard routes.
register_node_run_verification_route(app)
# Same ordering rule: the IAM-gated prompt-reference read the Prompt Service
# calls before archiving a prompt.
register_prompt_references_route(app)
register_run_group_routes(app)
register_list_executions_route(app)
# Filter-option enumeration for the executions list. Literal /facets segment, so it
# MUST precede the /pipelines/executions/{executionId} wildcard below — otherwise
# "facets" resolves as an execution id (path-ordering rule).
register_execution_facets_route(app)
# Correlation view (news-persona decomposition, E-4): literal /correlations segment,
# so both /pipelines/executions/correlations/{id} and .../{id}/cost MUST precede the
# /pipelines/executions/{executionId} wildcard below (path-ordering rule).
register_correlation_routes(app)
register_get_execution_route(app)
register_get_execution_snapshot_route(app)
register_playback_routes(app)
register_execution_steps_routes(app)
# Cost attribution for one execution. Literal /cost suffix, so it registers
# alongside the other literal-suffixed execution sub-resources.
register_execution_cost_route(app)
register_retry_execution_route(app)
register_resume_execution_route(app)
register_abort_execution_route(app)
register_batch_retry_route(app)
register_create_pipeline_route(app)
# IMPORTANT: /pipelines/{id}/deploy and /pipelines/{id}/test MUST be
# registered before /pipelines/{id} so APIGatewayRestResolver resolves
# the more specific paths first (path-ordering rule).
register_get_step_logs_route(app)
# Per-step document list (logs' sibling): whatever the step actually persisted,
# each entry self-describing. Same literal-suffixed specificity as step-logs.
register_step_artifacts_route(app)
# Read-only pipeline state inspection (pipeline): literal
# suffixes under /pipelines/{id}, registered before the bare /pipelines/{id}.
register_pipeline_state_routes(app)
# Cross-step log search for one execution (explicit action, Logs Insights).
register_search_execution_logs_route(app)
# Execution-scoped node preview delivery — a fully
# literal-suffixed path under /pipelines/{id}/executions/{execId}, registered
# alongside the step-logs route (same specificity rules).
register_node_preview_route(app)
register_redeploy_pipeline_route(app)
register_test_pipeline_route(app)
register_draft_routes(app)
register_toggle_pipeline_routes(app)
register_get_pipeline_route(app)
register_list_pipelines_route(app)
register_update_pipeline_route(app)
register_delete_pipeline_route(app)
register_export_pipeline_route(app)
register_clone_pipeline_route(app)
register_variable_routes(app)
register_trigger_pipeline_route(app)

# V1.1 routes
register_circuit_routes(app)
register_advanced_feature_routes(app)
register_version_routes(app)
register_alias_routes(app)
# /pipelines/{id}/environments/{envId}/promotion-preview — registered
# after the variable routes; the path is more specific than
# /pipelines/{id}/environments/{env} so the resolver still matches it.
register_promotion_diff_route(app)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Pipelines API."""
    return app.resolve(event, context)
