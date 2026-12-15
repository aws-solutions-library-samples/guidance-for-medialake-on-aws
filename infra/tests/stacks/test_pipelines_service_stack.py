"""CDK tests for PipelinesServiceStack.

Verifies the post-architecture:

* Permissions boundary + provisioner role are created, with Scheduler
  and IAM-list statements on the provisioner role.
* A single Deploy Lambda runs under the HEAVY profile (4096 MB / 900 s)
  and carries the new env vars (``RUNTIME_DATA_BUCKET``,
  ``NODE_MIDDLEWARE_*_LAYER_ARN``).
* No Step Functions state machine is created by the stack — the
  PipelineCreator SFN has been removed entirely.
* The API Lambda has ``DEPLOY_PIPELINE_FN_ARN`` + ``RUNTIME_DATA_BUCKET``
  env vars and can invoke the Deploy Lambda.
* The stale-provisioning detector and the test-resource cleanup Lambdas
  each have an EventBridge ``Rule`` firing every 5 minutes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from constants import PipelinesService
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps
from tests._consumer_routes import consumer_template


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
    step_log_retention_days: int | None = None,
    sfn_logging_enabled: bool | None = None,
    region: str = "us-east-1",
    context: dict | None = None,
) -> Template:
    app = App(context=context)
    env = Environment(account="123456789012", region=region)
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    stack = PipelinesServiceStack(
        app,
        f"Pipelines-{environment}",
        props=PipelinesServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
            step_log_retention_days=step_log_retention_days,
            sfn_logging_enabled=sfn_logging_enabled,
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


# ---------------------------------------------------------------------------
# DynamoDB — unchanged from the previous architecture.
# ---------------------------------------------------------------------------


class TestDynamoDBTables:
    def test_four_tables_created(self, template):
        # Pipelines table + Executions table + DLQ Messages table + trigger-state
        # table
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 4)

    def test_pipelines_table_has_pk_sk(self, template):
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
            },
        )

    def test_trigger_state_table_has_ttl_and_no_stream(self, template):
        """Trigger and pipeline state: TTL reaps rows; nothing consumes a stream; the one
        index is the reconciler's sparse OPEN index (pipeline)."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TableName": "mlake-dev-pipeline-trigger-state",
                "TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True},
            },
        )
        tables = template.find_resources(
            "AWS::DynamoDB::GlobalTable",
            {"Properties": {"TableName": "mlake-dev-pipeline-trigger-state"}},
        )
        assert len(tables) == 1
        (props,) = [r["Properties"] for r in tables.values()]
        assert "StreamSpecification" not in props
        (index,) = props["GlobalSecondaryIndexes"]
        assert index["IndexName"] == "OPEN"
        assert index["KeySchema"] == [
            {"AttributeName": "open_pk", "KeyType": "HASH"},
            {"AttributeName": "open_sk", "KeyType": "RANGE"},
        ]
        assert index["Projection"] == {"ProjectionType": "ALL"}

    def test_trigger_reconciler_queries_the_open_index_and_never_scans(self, template):
        """The table also holds pipeline state rows, so the reconciler must not Scan it."""
        reconciler_policies = [
            res
            for res in template.find_resources("AWS::IAM::Policy").values()
            if "TriggerReconcilerFn" in str(res["Properties"].get("Roles", ""))
        ]
        assert reconciler_policies, "no inline policy found for the trigger reconciler role"
        statements = [
            stmt
            for res in reconciler_policies
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]
        ]
        actions = {
            a
            for stmt in statements
            for a in (stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]])
        }
        assert "dynamodb:Scan" not in actions
        query = next(s for s in statements if s.get("Sid") == "QueryOpenTriggerRows")
        assert "/index/OPEN" in str(query["Resource"])

    def test_elemental_inference_feed_reads_are_inside_the_boundary(self, template):
        """smart-crop-analyze's inline GetFeed/GetMetadata grant is capped by the boundary."""
        # Sid-less (size quota): found by what it allows.
        (stmt,) = [
            s
            for s in _all_boundary_statements(template)
            if "elemental-inference:GetFeed" in _as_list(s["Action"])
        ]
        assert stmt["Action"] == [
            "elemental-inference:GetFeed",
            "elemental-inference:GetMetadata",
        ]
        assert "feed/*" in str(stmt["Resource"])

    def test_trigger_state_table_is_inside_the_boundary(self, template):
        """The trigger role carries the boundary, so the boundary must permit the table."""
        stmt = _find_boundary_statement(template, "AllowDynamoDBAccess")
        # The ARN is a token (Fn::GetAtt on the table's logical id), not a literal name.
        assert "PipelineTriggerStateTable" in str(stmt["Resource"])

    def test_pipeline_state_is_inside_the_boundary(self, template):
        """Every action the inline state statements use (pipeline) is
        permitted by the boundary, or the boundary silently caps the grant away."""
        state = _find_boundary_statement(template, "AllowPipelineState")
        dynamo = _find_boundary_statement(template, "AllowDynamoDBAccess")
        # The union over the trigger-state table: AllowPipelineState adds only what
        # AllowDynamoDBAccess does not already allow, to keep the boundary small.
        state_actions = [a for a in _as_list(state["Action"]) if a.startswith("dynamodb:")]
        assert sorted(set(state_actions) | set(dynamo["Action"])) == [
            "dynamodb:DeleteItem",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        ]
        assert "PipelineTriggerStateTable" in str(state["Resource"])
        assert "PipelineTriggerStateTable" in str(dynamo["Resource"])
        # Sid-less statements (size quota): found by what they allow.
        overflow = [
            stmt
            for stmt in _all_boundary_statements(template)
            if "/pipeline-state/*" in json.dumps(stmt.get("Resource"))
        ]
        assert overflow, "the boundary does not allow the pipeline-state overflow delete"
        assert all(
            [a for a in _as_list(stmt["Action"]) if a.startswith("s3:")] == ["s3:DeleteObject"]
            for stmt in overflow
        )
        assert any(
            {"s3:GetObject", "s3:PutObject"} <= set(_as_list(stmt["Action"]))
            for stmt in _all_boundary_statements(template)
        )

    def test_boundary_stays_under_the_managed_policy_size_quota(self, template):
        """IAM refuses a managed policy over 6,144 non-whitespace characters
        (ServiceLimitExceeded, seen on a test deployment at about 6,450). The synthesized
        document still holds tokens instead of ARNs, so this is an estimate; the
        margin covers the difference."""
        policies = template.find_resources(
            "AWS::IAM::ManagedPolicy",
            {"Properties": {"ManagedPolicyName": "mlake-dev-pipeline-perms-boundary"}},
        )
        (policy,) = policies.values()
        size = len(json.dumps(policy["Properties"]["PolicyDocument"], separators=(",", ":")))
        assert size < 6144 - 100, size

    def test_boundary_never_allows_a_scan_of_the_state_table(self, template):
        for sid in ("AllowDynamoDBAccess", "AllowPipelineState"):
            assert "dynamodb:Scan" not in _find_boundary_statement(template, sid)["Action"]


# ---------------------------------------------------------------------------
# IAM — permissions boundary + provisioner role
# ---------------------------------------------------------------------------


class TestIAMResources:
    def test_permissions_boundary_created(self, template):
        template.has_resource_properties(
            "AWS::IAM::ManagedPolicy",
            {
                "ManagedPolicyName": "mlake-dev-pipeline-perms-boundary",
            },
        )

    def test_provisioner_role_created(self, template):
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "RoleName": "mlake-dev-pipeline-provisioner",
            },
        )

    def test_no_sfn_execution_role_exists(self, template):
        """The old PipelineCreator SFN execution role must be gone."""
        roles = template.find_resources("AWS::IAM::Role")
        names = [
            res["Properties"].get("RoleName", "") for res in roles.values() if "Properties" in res
        ]
        assert "mlake-dev-pipeline-creator-sfn-role" not in names

    def test_provisioner_role_has_scheduler_policy(self, template):
        """Scheduler CreateSchedule / DeleteSchedule must be granted."""
        # The provisioner role's inline policy is emitted as an AWS::IAM::Policy
        # resource. We search for the policy document containing the Scheduler
        # statement.
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") == "SchedulerManagement":
                    actions = stmt.get("Action", [])
                    if isinstance(actions, str):
                        actions = [actions]
                    assert "scheduler:CreateSchedule" in actions
                    assert "scheduler:DeleteSchedule" in actions
                    found = True
                    break
        assert found, "Scheduler policy statement not attached to provisioner role"

    def test_provisioner_role_has_iam_list_policy(self, template):
        """IAM list-policies actions must be granted."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") == "IAMListPolicies":
                    actions = stmt.get("Action", [])
                    if isinstance(actions, str):
                        actions = [actions]
                    assert "iam:ListAttachedRolePolicies" in actions
                    assert "iam:ListRolePolicies" in actions
                    found = True
                    break
        assert found, "IAM list policy statement not attached to provisioner role"

    def test_provisioner_can_read_node_attachable_layer_arns(self, template):
        """The deploy worker resolves a node's declared layers from SSM at provision time.

        ``_resolve_node_layer_arns`` reads
        ``/{prefix}/{env}/layers/{name}/python{ver}/{arch}/arn`` and treats ANY failure —
        including AccessDenied — as "unresolved", which surfaces as "the layer is either
        not built yet, misspelled in the manifest, or its SSM ARN parameter is missing".
        None of those is a permissions problem, so a missing grant here presents as a
        phantom build failure.

        Found on a live deployment: ``ffmpeg-python`` was built and published, and
        ``shot-detection-pipeline`` still refused to deploy because ``extract-frames``
        declares it and the provisioner could not read the parameter.
        """
        import json

        policies = template.find_resources("AWS::IAM::Policy")
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") != "SSMParameterRead":
                    continue
                rendered = json.dumps(stmt.get("Resource"))
                assert "/layers/" in rendered, (
                    "the provisioner's SSM read grant does not cover /layers/*, so every "
                    "node declaring a layer fails to deploy with an unresolvable ARN"
                )
                return
        raise AssertionError("no SSMParameterRead statement found on the provisioner role")

    def test_provisioner_can_read_the_step_dlq_redrive_arn(self, template):
        """The deploy worker reads the redrive Lambda ARN to wire each step DLQ to it.

        ``_resolve_step_dlq_redrive_arn`` degrades to "no consumer" on any failure, so
        a missing grant left every per-pipeline step DLQ unread (test deployment: 29 queues, 0
        event-source mappings) and no failed step was ever redriven or flagged.
        """
        import json

        policies = template.find_resources("AWS::IAM::Policy")
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") != "SSMParameterRead":
                    continue
                assert "/pipelines/step-dlq-redrive-arn" in json.dumps(stmt.get("Resource")), (
                    "the provisioner cannot read /{prefix}/{env}/pipelines/step-dlq-redrive-arn, "
                    "so step-failure DLQs are created without their redrive consumer"
                )
                return
        raise AssertionError("no SSMParameterRead statement found on the provisioner role")


# ---------------------------------------------------------------------------
# Deploy Lambda — HEAVY profile, no cleanup worker
# ---------------------------------------------------------------------------


class TestDeployWorker:
    def test_deploy_worker_uses_heavy_profile(self, template):
        """Deploy Lambda must be 4096 MB / 900 s."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-pipeline-deploy-worker",
                "MemorySize": 4096,
                "Timeout": 900,
            },
        )

    def test_deploy_worker_has_new_env_vars(self, template):
        """Deploy Lambda must carry the new env vars."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-pipeline-deploy-worker",
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "RUNTIME_DATA_BUCKET": Match.any_value(),
                            "NODE_MIDDLEWARE_PYTHON_LAYER_ARN": Match.any_value(),
                            "NODE_MIDDLEWARE_JS_LAYER_ARN": Match.any_value(),
                            "PIPELINES_TABLE": Match.any_value(),
                            "EXECUTIONS_TABLE": Match.any_value(),
                            "NODES_TABLE": Match.any_value(),
                            "CONTENT_BUCKET": Match.any_value(),
                            "PERMISSIONS_BOUNDARY_ARN": Match.any_value(),
                            "ACCOUNT_ID": Match.any_value(),
                            "RESOURCE_PREFIX": "mlake",
                            "ENVIRONMENT": "dev",
                        }
                    ),
                },
            },
        )

    def test_deploy_worker_has_models_service_url(self, template):
        """Deploy Lambda must carry MODELS_SERVICE_URL pointing at the shared API gateway."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-pipeline-deploy-worker",
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "MODELS_SERVICE_URL": Match.any_value(),
                            "ASSET_SERVICE_URL": Match.any_value(),
                        }
                    ),
                },
            },
        )

    def test_no_cleanup_worker_exists(self, template):
        """The separate cleanup Lambda must be gone (merged into deploy)."""
        functions = template.find_resources("AWS::Lambda::Function")
        names = [
            res["Properties"].get("FunctionName", "")
            for res in functions.values()
            if "Properties" in res
        ]
        # No function whose name ends with "cleanup-worker" should remain.
        assert all("cleanup-worker" not in n for n in names), (
            f"A cleanup worker still exists: {[n for n in names if 'cleanup-worker' in n]}"
        )


# ---------------------------------------------------------------------------
# No Step Functions state machine
# ---------------------------------------------------------------------------


class TestNoPipelineCreatorSfn:
    def test_no_state_machine_exists(self, template):
        """The PipelineCreator SFN must have been deleted entirely."""
        template.resource_count_is("AWS::StepFunctions::StateMachine", 0)

    def test_no_pipeline_creator_log_group(self, template):
        log_groups = template.find_resources("AWS::Logs::LogGroup")
        names = [
            res["Properties"].get("LogGroupName", "")
            for res in log_groups.values()
            if "Properties" in res
        ]
        assert all("/aws/states/" not in n for n in names)


# ---------------------------------------------------------------------------
# API Lambda — DEPLOY_PIPELINE_FN_ARN wiring + invoke grant
# ---------------------------------------------------------------------------


class TestApiLambdaWiring:
    def test_api_lambda_has_deploy_pipeline_fn_arn(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "DEPLOY_PIPELINE_FN_ARN": Match.any_value(),
                            "RUNTIME_DATA_BUCKET": Match.any_value(),
                        }
                    ),
                },
            },
        )

    def test_api_lambda_can_invoke_deploy_worker(self, template):
        """The API Lambda's execution role must carry a lambda:InvokeFunction statement."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "lambda:InvokeFunction" in actions:
                    found = True
                    break
            if found:
                break
        assert found, "No lambda:InvokeFunction statement found on any IAM policy"

    def test_api_lambda_has_esm_trigger_env_vars(self, template):
        """API Lambda must carry RESOURCE_PREFIX, ENVIRONMENT, ACCOUNT_ID for ESM toggling."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "RESOURCE_PREFIX": Match.any_value(),
                            "ENVIRONMENT": Match.any_value(),
                            "ACCOUNT_ID": Match.any_value(),
                        }
                    ),
                },
            },
        )

    def test_api_lambda_has_esm_toggle_policy(self, template):
        """An IAM policy must grant lambda:UpdateEventSourceMapping (ESM toggle)."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") == "PipelineTriggerEsmToggle":
                    actions = stmt.get("Action", [])
                    if isinstance(actions, str):
                        actions = [actions]
                    assert "lambda:UpdateEventSourceMapping" in actions
                    assert "lambda:ListEventSourceMappings" in actions
                    assert "lambda:GetEventSourceMapping" in actions
                    found = True
                    break
        assert found, "PipelineTriggerEsmToggle policy statement not found"

    def test_api_lambda_has_queue_depth_policy(self, template):
        """An IAM policy must grant sqs:GetQueueAttributes for trigger-queue depth."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") == "PipelineTriggerQueueDepth":
                    actions = stmt.get("Action", [])
                    if isinstance(actions, str):
                        actions = [actions]
                    assert "sqs:GetQueueAttributes" in actions
                    assert "sqs:GetQueueUrl" in actions
                    found = True
                    break
        assert found, "PipelineTriggerQueueDepth policy statement not found"

    def test_api_lambda_can_resolve_assets_at_launch(self, template):
        """POST /pipelines/run-groups confirms its subjects through POST /assets/resolve.

        Without this grant the gateway's signed call is refused by API Gateway and the
        launch fails closed (503) — every Bin run, not just the bogus ones.
        """
        policies = template.find_resources("AWS::IAM::Policy")
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") != "InvokeNodesCatalogApi":
                    continue
                rendered = json.dumps(stmt.get("Resource"))
                assert "POST/assets/resolve" in rendered, rendered
                return
        raise AssertionError("InvokeNodesCatalogApi policy statement not found")


# ---------------------------------------------------------------------------
# Step log + document read grants (per-step logs / artifacts surface)
# ---------------------------------------------------------------------------


def _find_statement(template, sid: str) -> dict:
    """Return the single IAM policy statement carrying ``sid``.

    Fails the test when absent, so callers can assume a statement back.
    """
    for res in template.find_resources("AWS::IAM::Policy").values():
        statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
        for stmt in statements:
            if stmt.get("Sid") == sid:
                return stmt
    raise AssertionError(f"IAM policy statement {sid!r} not found")


def _actions_of(stmt: dict) -> list[str]:
    actions = stmt.get("Action", [])
    return [actions] if isinstance(actions, str) else list(actions)


class TestStepLogAndDocumentGrants:
    """The API Lambda must be able to read the logs a step row points at.

    Step rows are self-describing — each records the log group/stream of the
    Lambda that ran it. Without these grants the logs surface returns 403 for
    every step, so the statements are asserted structurally rather than left
    to a deploy-time discovery.
    """

    def test_step_logs_read_grants_tail_and_query_start(self, template):
        actions = _actions_of(_find_statement(template, "StepLogsRead"))
        for action in (
            "logs:FilterLogEvents",
            "logs:GetLogEvents",
            "logs:DescribeLogStreams",
            "logs:StartQuery",
        ):
            assert action in actions, f"{action} missing from StepLogsRead"

    def test_step_logs_read_is_scoped_to_pipeline_log_groups(self, template):
        """Scope must be the pipeline Lambda log-group family, never "*".

        Runtime-provisioned node and trigger functions are named
        ``{prefix}-{env}-pipe-*`` (see ``provisioner._pipeline_lambda_name``),
        which is the only family a step row can reference. A wildcard here
        would hand the API Lambda every log group in the account.
        """
        import json

        stmt = _find_statement(template, "StepLogsRead")
        resources = stmt.get("Resource", [])
        if isinstance(resources, (str, dict)):
            resources = [resources]
        assert resources != ["*"], "StepLogsRead must not be account-wide"
        rendered = json.dumps(resources)
        assert "log-group:/aws/lambda/" in rendered
        assert "-pipe-*:*" in rendered

    def test_query_results_statement_is_separate_and_narrow(self, template):
        """GetQueryResults has no resource-level control, so it stands alone.

        Keeping it in its own statement is what stops the unscopable action
        from forcing ``"*"`` onto the log-group reads above.
        """
        stmt = _find_statement(template, "StepLogsQueryResults")
        actions = _actions_of(stmt)
        assert "logs:GetQueryResults" in actions
        assert "logs:FilterLogEvents" not in actions, "scopable log reads must stay in StepLogsRead"

    def test_document_list_is_prefix_conditioned(self, template):
        """ListBucket is bucket-level, so the prefix limit must be a condition."""
        stmt = _find_statement(template, "StepDocumentsList")
        assert _actions_of(stmt) == ["s3:ListBucket"]
        prefixes = stmt.get("Condition", {}).get("StringLike", {}).get("s3:prefix")
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        assert prefixes == ["executions/*"], (
            "ListBucket without a prefix condition exposes the whole bucket"
        )


class TestStepLogRetention:
    """Retention is configured once and both applied and reported.

    The Deploy Lambda applies it to each node log group it provisions; the API
    Lambda reports it on the step-logs response. If only one of the two received
    the value the API would describe a retention window nothing had set.
    """

    def _lambda_env(self, template, marker_var: str) -> dict:
        """Return the env vars of the single Lambda carrying ``marker_var``."""
        for res in template.find_resources("AWS::Lambda::Function").values():
            variables = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            if marker_var in variables:
                return variables
        raise AssertionError(f"No Lambda found with env var {marker_var!r}")

    def test_api_lambda_reports_retention(self, template):
        env = self._lambda_env(template, "DEPLOY_PIPELINE_FN_ARN")
        assert env["STEP_LOG_RETENTION_DAYS"] == "30"

    def test_deploy_worker_receives_retention(self, template):
        env = self._lambda_env(template, "PERMISSIONS_BOUNDARY_ARN")
        assert env["STEP_LOG_RETENTION_DAYS"] == "30"

    def test_configured_value_flows_to_both_lambdas(self):
        """A non-default config value must reach both, not just one."""
        configured = _create_stack(step_log_retention_days=7)
        api_env = self._lambda_env(configured, "DEPLOY_PIPELINE_FN_ARN")
        worker_env = self._lambda_env(configured, "PERMISSIONS_BOUNDARY_ARN")
        assert api_env["STEP_LOG_RETENTION_DAYS"] == "7"
        assert worker_env["STEP_LOG_RETENTION_DAYS"] == "7"

    def test_provisioner_role_can_set_node_log_retention(self, template):
        """Without PutRetentionPolicy the applied retention is silently absent."""
        actions = _actions_of(_find_statement(template, "NodeLogRetention"))
        assert "logs:PutRetentionPolicy" in actions
        assert "logs:CreateLogGroup" in actions

    def test_provisioner_role_can_delete_node_log_groups(self, template):
        """Undeploy deletes the node log group the provisioner created up front.

        Without DeleteLogGroup the provisioner logs AccessDenied and the group
        outlives the pipeline (seen live on a dev environment before the grant existed).
        """
        actions = _actions_of(_find_statement(template, "NodeLogRetention"))
        assert "logs:DeleteLogGroup" in actions


# ---------------------------------------------------------------------------
# Stale detector + test cleanup — EventBridge rules with 5-minute schedule
# ---------------------------------------------------------------------------


class TestScheduledWorkers:
    def test_stale_detector_function_exists(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-pipeline-stale-detector",
            },
        )

    def test_test_cleanup_function_exists(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-pipeline-test-cleanup",
            },
        )

    def test_stale_detector_schedule_is_five_minutes(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "mlake-dev-pipe-stale-detector",
                "ScheduleExpression": "rate(5 minutes)",
            },
        )

    def test_test_cleanup_schedule_is_five_minutes(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "mlake-dev-pipe-test-cleanup",
                "ScheduleExpression": "rate(5 minutes)",
            },
        )

    def test_stale_detector_has_pipelines_table_env(self, template):
        """The stale detector needs the pipelines-table name + threshold."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-pipeline-stale-detector",
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "PIPELINES_TABLE": Match.any_value(),
                            "STALE_THRESHOLD_MINUTES": "20",
                        }
                    ),
                },
            },
        )

    @pytest.mark.parametrize(
        "function_name",
        [
            "mlake-dev-pipeline-playback-event-writer",
            "mlake-dev-pipeline-playback-journal-replay",
            "mlake-dev-pipeline-playback-state-rebuild",
            "mlake-dev-pipeline-playback-coverage",
        ],
    )
    def test_playback_lambdas_carry_opensearch_env(self, template, function_name):
        """Every playback worker projects through opensearch_client.get_client(),
        which hard-requires OPENSEARCH_ENDPOINT + OPENSEARCH_REGION — found
        live: the event writer crashed on KeyError('OPENSEARCH_REGION') and no
        playback event ever reached the events index."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": function_name,
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "OPENSEARCH_ENDPOINT": Match.any_value(),
                            "OPENSEARCH_REGION": Match.any_value(),
                        }
                    ),
                },
            },
        )

    def test_test_cleanup_has_tagging_api_permissions(self, template):
        # The cleanup Lambda runs on the provisioner role, whose inline policy is
        # large enough that CDK splits statements into an overflow
        # AWS::IAM::ManagedPolicy on the same role. Either carrier grants it.
        policies = {
            **template.find_resources("AWS::IAM::Policy"),
            **template.find_resources("AWS::IAM::ManagedPolicy"),
        }
        found = False
        for res in policies.values():
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Sid") == "TaggingApiRead":
                    actions = stmt.get("Action", [])
                    if isinstance(actions, str):
                        actions = [actions]
                    assert "tag:GetResources" in actions
                    found = True
                    break
        assert found, "Tagging API permissions not attached to test cleanup Lambda"


# ---------------------------------------------------------------------------
# SSM exports — deploy worker ARN is published
# ---------------------------------------------------------------------------


class TestSSMExports:
    def test_deploy_worker_arn_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/pipelines/deploy-worker-arn",
                "Type": "String",
            },
        )

    def test_permissions_boundary_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/pipelines/permissions-boundary-arn",
                "Type": "String",
            },
        )

    def test_stale_detector_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/pipelines/stale-detector-arn",
                "Type": "String",
            },
        )

    def test_test_cleanup_ssm_parameter(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/pipelines/test-cleanup-arn",
                "Type": "String",
            },
        )

    def test_no_creator_sfn_arn_parameter(self, template):
        """The old PipelineCreator SFN ARN must not be published."""
        params = template.find_resources("AWS::SSM::Parameter")
        names = [
            res["Properties"].get("Name", "") for res in params.values() if "Properties" in res
        ]
        assert "/mlake/dev/pipelines/creator-sfn-arn" not in names
        assert "/mlake/dev/pipelines/cleanup-worker-arn" not in names


def _find_boundary_statement(template, sid: str) -> dict:
    """Return the permissions-boundary managed-policy statement carrying ``sid``."""
    for res in template.find_resources("AWS::IAM::ManagedPolicy").values():
        statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
        for stmt in statements:
            if stmt.get("Sid") == sid:
                return stmt
    raise AssertionError(f"Boundary statement {sid!r} not found")


def _lambda_with_env(template, marker_var: str) -> dict:
    """Return the env vars of the single Lambda carrying ``marker_var``."""
    for res in template.find_resources("AWS::Lambda::Function").values():
        variables = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
        if marker_var in variables:
            return variables
    raise AssertionError(f"No Lambda found with env var {marker_var!r}")


class TestPipelineStateExpirationWiring:
    """Pipeline-state validation reads the data bucket's expiration."""

    def test_api_and_deploy_lambdas_carry_the_bucket_expiration(self, template):
        for marker in ("DEPLOY_PIPELINE_FN_ARN", "PERMISSIONS_BOUNDARY_ARN"):
            env = _lambda_with_env(template, marker)
            assert env["PIPELINE_DATA_EXPIRATION_DAYS"] == "90"


class TestPipelineStateInspectionGrants:
    """The read-only state routes (pipeline) read, never write or scan."""

    def test_api_reads_state_rows_and_overflow_only(self, template):
        inspect = _find_statement(template, "PipelineStateInspect")
        assert sorted(_actions_of(inspect)) == ["dynamodb:GetItem", "dynamodb:Query"]
        assert "PipelineTriggerStateTable" in str(inspect["Resource"])
        overflow = _find_statement(template, "PipelineStateOverflowRead")
        assert _actions_of(overflow) == ["s3:GetObject"]
        assert "/pipeline-state/*" in json.dumps(overflow["Resource"])


class TestPipelineStateErasure:
    """The state store's tenant-erasure subscriber (pipeline)."""

    def test_subscribes_to_tenant_deletion_with_retries_and_a_dlq(self, template):
        rules = [
            r
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("EventPattern", {}).get("detail-type")
            == ["TenantDeletionRequested"]
        ]
        assert len(rules) == 1
        (target,) = rules[0]["Properties"]["Targets"]
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == 2
        assert "DeadLetterConfig" in target
        assert "PipelineStateErasure" in json.dumps(target["Arn"])

    def test_role_reads_pipelines_and_only_deletes_state(self, template):
        read = _find_statement(template, "ReadTenantPipelineIds")
        assert _actions_of(read) == ["dynamodb:Query"]
        erase = _find_statement(template, "EraseTenantPipelineState")
        assert sorted(_actions_of(erase)) == [
            "dynamodb:BatchWriteItem",
            "dynamodb:Query",
            "dynamodb:Scan",
        ]
        assert "PipelineTriggerStateTable" in str(erase["Resource"])
        overflow = _find_statement(template, "EraseTenantPipelineStateOverflow")
        assert _actions_of(overflow) == ["s3:DeleteObject"]
        assert "/pipeline-state/*" in json.dumps(overflow["Resource"])


class TestSfnEventsIngestWiring:
    """The step-lifecycle ingest must actually be reachable.

    This worker existed in the repo with ZERO CDK references — nothing created
    it, nothing invoked it, and its only tenant signal came from a field
    CloudWatch never sets. These assertions pin every link in the chain that was
    missing, so it cannot silently become dead code again.
    """

    def test_ingest_function_exists(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"FunctionName": "mlake-dev-pipeline-sfn-events-ingest"},
        )

    def test_cloudwatch_logs_may_invoke_it(self, template):
        """A subscription filter is inert without an invoke grant for Logs."""
        template.has_resource_properties(
            "AWS::Lambda::Permission",
            {
                "Action": "lambda:InvokeFunction",
                "Principal": "logs.amazonaws.com",
                "SourceAccount": "123456789012",
            },
        )

    def test_invoke_grant_is_scoped_to_our_vended_log_groups(self, template):
        """Not "*": only log groups this platform names may invoke the ingest."""
        permissions = template.find_resources("AWS::Lambda::Permission")
        sources = [
            res["Properties"].get("SourceArn")
            for res in permissions.values()
            if res["Properties"].get("Principal") == "logs.amazonaws.com"
        ]
        assert sources, "no logs.amazonaws.com invoke permission found"
        rendered = str(sources)
        assert "/aws/vendedlogs/states/mlake-dev-pipe/" in rendered
        assert sources != ["*"]

    def test_deploy_worker_knows_the_subscription_destination(self, template):
        """The provisioner attaches the filter at runtime, so it needs the ARN."""
        env = _lambda_with_env(template, "PERMISSIONS_BOUNDARY_ARN")
        assert "SFN_EVENTS_INGEST_FN_ARN" in env

    def test_logging_is_on_by_default(self, template):
        env = _lambda_with_env(template, "PERMISSIONS_BOUNDARY_ARN")
        assert env["SFN_LOGGING_ENABLED"] == "true"

    def test_kill_switch_reaches_the_deploy_worker(self):
        """Attaching a loggingConfiguration is the one provisioning step that can
        fail CreateStateMachine, so it has to be switchable without a rollback.
        """
        disabled = _create_stack(sfn_logging_enabled=False)
        env = _lambda_with_env(disabled, "PERMISSIONS_BOUNDARY_ARN")
        assert env["SFN_LOGGING_ENABLED"] == "false"


class TestSfnLogGroupGrants:
    """The provisioner owns the vended log group's whole lifecycle."""

    def test_provisioner_can_manage_the_group_and_its_subscription(self, template):
        actions = _actions_of(_find_statement(template, "SfnVendedLogGroupManagement"))
        for action in (
            "logs:CreateLogGroup",
            "logs:DeleteLogGroup",
            "logs:PutRetentionPolicy",
            "logs:PutSubscriptionFilter",
            "logs:DeleteSubscriptionFilter",
        ):
            assert action in actions, f"{action} missing from SfnVendedLogGroupManagement"

    def test_group_management_is_scoped_to_the_vended_family(self, template):
        stmt = _find_statement(template, "SfnVendedLogGroupManagement")
        resources = stmt["Resource"]
        resources = [resources] if isinstance(resources, str) else resources
        assert resources != ["*"]
        rendered = str(resources)
        assert "/aws/vendedlogs/states/mlake-dev-pipe/" in rendered
        # Must not reach another service's log groups.
        assert "/aws/lambda/" not in rendered

    def test_boundary_permits_log_delivery(self, template):
        """The boundary is a ceiling: without this the inline grant is capped away."""
        stmt = _find_boundary_statement(template, "AllowStateMachineLogDelivery")
        actions = _actions_of(stmt)
        for action in (
            "logs:CreateLogDelivery",
            "logs:UpdateLogDelivery",
            "logs:PutResourcePolicy",
        ):
            assert action in actions, f"{action} missing from the boundary"

    def test_log_delivery_wildcard_is_isolated(self, template):
        """These actions do not support resource-level permissions.

        Keeping them in their own statement is what stops the required "*" from
        becoming the scope for the log-group WRITES in the same boundary.
        """
        delivery = _find_boundary_statement(template, "AllowStateMachineLogDelivery")
        assert delivery["Resource"] == "*"

        basic = _find_boundary_statement(template, "AllowBasicLambdaExecution")
        basic_resources = basic["Resource"]
        basic_resources = [basic_resources] if isinstance(basic_resources, str) else basic_resources
        assert basic_resources != ["*"]

    def test_boundary_permits_writing_to_the_vended_group(self, template):
        """The per-pipeline role IS the state machine's role, so it writes here."""
        stmt = _find_boundary_statement(template, "AllowBasicLambdaExecution")
        assert "/aws/vendedlogs/states/mlake-dev-pipe/" in str(stmt["Resource"])


class TestStepIoIngestEventRouting:
    """The ingest rule must listen for the detail-type the middleware emits.

    The rule originally matched ``NodeRunSucceeded`` / ``NodeRunFailed`` while the
    node middleware publishes ``NodeRunCompleted``. Nothing errored: EventBridge
    simply did not match, the completion event was dropped, and step rows kept the
    coordinates that ride ``NodeRunStarted`` (log group, log stream, node run id)
    while silently never receiving documents, artifacts or metered units. The
    step-evidence and cost surfaces then showed empty for runs that had produced
    everything and written it to S3 — a failure with no error anywhere.

    A name mismatch between publisher and subscriber cannot be caught by either
    side's unit tests, which is why it is asserted here against the rule itself.
    """

    def _step_io_pattern(self, template) -> dict:
        rules = template.find_resources("AWS::Events::Rule")
        for res in rules.values():
            props = res.get("Properties", {})
            if props.get("Name", "").endswith("pipe-step-io"):
                return props.get("EventPattern", {})
        raise AssertionError("step-io ingest rule not found")

    def test_rule_matches_the_completion_detail_type(self, template):
        detail_types = self._step_io_pattern(template).get("detail-type", [])
        assert "NodeRunCompleted" in detail_types, (
            "the rule must match NodeRunCompleted — the detail-type the node "
            "middleware publishes on completion; without it the entire completion "
            "payload (documents, artifacts, metered units) never reaches the step row"
        )

    def test_rule_matches_the_start_detail_type(self, template):
        """Start events carry the log location, so a RUNNING step is reachable."""
        assert "NodeRunStarted" in self._step_io_pattern(template).get("detail-type", [])

    def test_rule_is_scoped_to_the_pipelines_source(self, template):
        assert self._step_io_pattern(template).get("source") == ["media-lake.pipelines"]

    def test_rule_detail_types_cover_the_middleware_vocabulary(self):
        """Derive the expectation from the middleware itself, not a copy of it.

        Reading the publisher's own default keeps this assertion honest if the
        middleware ever renames the event.
        """
        import ast
        from pathlib import Path

        events_py = (
            Path(__file__).resolve().parents[2]
            / ".."
            / "layers"
            / "node-middleware-python"
            / "python"
            / "medialake_node_core"
            / "events.py"
        ).resolve()
        tree = ast.parse(events_py.read_text())

        published: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef) or not node.name.startswith("NodeRun"):
                continue
            for stmt in node.body:
                if not isinstance(stmt, ast.AnnAssign):
                    continue
                if getattr(stmt.target, "id", "") != "detail_type":
                    continue
                for kw in getattr(stmt.value, "keywords", []):
                    if kw.arg == "default" and isinstance(kw.value, ast.Constant):
                        published.add(kw.value.value)

        assert published, f"no NodeRun* detail_type defaults found in {events_py}"

        template = _create_stack()
        matched = set(self._step_io_pattern(template).get("detail-type", []))
        missing = published - matched
        assert not missing, (
            f"the node middleware publishes {sorted(missing)} but the step-io "
            f"ingest rule does not match them; those events are dropped silently"
        )


# ---------------------------------------------------------------------------
# Playback monitoring
# ---------------------------------------------------------------------------


class TestPlaybackMonitoring:
    """The playback-specific alarm set exists and watches the right
    emitters. Queue/DLQ alarms ride ManagedQueue and per-function
    error/throttle alarms ride the Lambda constructs — these are the signals
    only this stack can define."""

    @pytest.mark.parametrize(
        ("metric_name", "service"),
        [
            ("PlaybackApproxTimestampFallback", "pipeline-execution-stream-dispatcher"),
            ("PlaybackRootResolutionDegraded", "pipeline-execution-stream-dispatcher"),
            ("PlaybackEventUnparseable", "pipeline-playback-event-writer"),
            ("PlaybackCoverageIncomplete", "pipeline-playback-coverage"),
        ],
    )
    def test_emf_alarms_watch_the_emitting_worker(self, template, metric_name, service):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "Namespace": "MediaLake",
                    "MetricName": metric_name,
                    "Dimensions": [{"Name": "service", "Value": service}],
                    "TreatMissingData": "notBreaching",
                }
            ),
        )

    def test_dispatcher_iterator_age_alarm(self, template):
        """A lagging stream iterator delays every projection without a single
        error anywhere — the 'state searchability lag' signal."""
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "MetricName": "IteratorAge",
                    "Namespace": "AWS/Lambda",
                    "Statistic": "Maximum",
                    "Threshold": 60000,
                    "EvaluationPeriods": 3,
                }
            ),
        )

    def test_coverage_alarm_requires_sustained_incompleteness(self, template):
        """One incomplete verification is the reconciler catching up; three
        consecutive periods is a recording gap."""
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "MetricName": "PlaybackCoverageIncomplete",
                    "EvaluationPeriods": 3,
                }
            ),
        )

    def test_event_visible_latency_objective_is_alarmed_at_p95(self, template):
        """Recorded event visible in history p95 <= 3 s — measured and
        alarmed, not an unvalidated promise."""
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "MetricName": "PlaybackEventVisibleLagMs",
                    "ExtendedStatistic": "p95",
                    "Threshold": 3000,
                    "EvaluationPeriods": 3,
                }
            ),
        )

    def test_dispatcher_function_name_is_pinned(self, template):
        """The EMF service dimension is derived from the function name — a
        rename silently detaches the dispatcher alarms."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            Match.object_like({"FunctionName": "mlake-dev-pipeline-execution-stream-dispatcher"}),
        )


class TestTriggerMonitoring:
    """An ordered record the trigger acks without a run is alarmed on every
    occurrence: if it reached only the classic bus, nothing else says it was lost."""

    def test_the_ignored_ordered_record_alarm_watches_the_trigger_namespace(self, template):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "AlarmName": "mlake-dev-pipeline-trigger-ordered-record-ignored",
                    "Namespace": "mlake-dev/Pipelines",
                    "MetricName": "TriggerOrderedRecordIgnored",
                    "Statistic": "Sum",
                    "Period": 300,
                    "Threshold": 0,
                    "ComparisonOperator": "GreaterThanThreshold",
                    "EvaluationPeriods": 1,
                    "TreatMissingData": "notBreaching",
                    "Dimensions": Match.absent(),
                }
            ),
        )

    def test_the_single_flight_expired_alarm_watches_the_trigger_namespace(self, template):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "AlarmName": "mlake-dev-pipeline-trigger-single-flight-expired",
                    "Namespace": "mlake-dev/Pipelines",
                    "MetricName": "TriggerSingleFlightExpired",
                    "Statistic": "Sum",
                    "Period": 900,
                    "Threshold": 0,
                    "ComparisonOperator": "GreaterThanThreshold",
                    "TreatMissingData": "notBreaching",
                }
            ),
        )

    @pytest.mark.parametrize(
        ("metric", "alarm"),
        [
            ("LiveHourFinalizeRedriven", "live-hour-finalize-redriven"),
            ("LiveHourFinalizeForceClosed", "live-hour-finalize-force-closed"),
            ("LiveHourFinalizeAbandoned", "live-hour-finalize-abandoned"),
        ],
    )
    def test_the_live_hour_finalize_alarms_watch_the_deployment_node_metric(
        self, template, metric, alarm
    ):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "AlarmName": f"mlake-dev-{alarm}",
                    "Namespace": "MediaLake/Nodes",
                    "MetricName": metric,
                    "Dimensions": [{"Name": "Deployment", "Value": "mlake-dev"}],
                    "Statistic": "Sum",
                    "Period": 3600,
                    "Threshold": 0,
                    "ComparisonOperator": "GreaterThanThreshold",
                    "EvaluationPeriods": 1,
                    "TreatMissingData": "notBreaching",
                }
            ),
        )

    def test_the_live_hour_alarms_are_pinned_to_what_the_nodes_emit(self):
        """The nodes publish each metric by name with the Deployment dimension."""
        repo = Path(__file__).resolve().parents[3]
        nodes = repo / "extensions/nodes"
        sources = {
            "LiveHourFinalizeRedriven": nodes / "live-hour-advance-prepare/1.0.0/src/handler.py",
            "LiveHourFinalizeAbandoned": nodes / "live-hour-advance-prepare/1.0.0/src/handler.py",
            "LiveHourFinalizeForceClosed": nodes / "reconcile-live-partition/1.0.0/src/handler.py",
        }
        for metric, _alarm, _description in PipelinesService.LIVE_HOUR_FINALIZE_ALARMS:
            text = sources[metric].read_text()
            assert f'"{metric}"' in text, metric
            assert f'"{PipelinesService.LIVE_HOUR_METRICS_DIMENSION}"' in text, metric

    def test_the_single_flight_alarm_is_pinned_to_what_the_trigger_emits(self):
        repo = Path(__file__).resolve().parents[3]
        trigger = (repo / "backend/src/pipelines/workers/trigger/handler.py").read_text()
        assert f'name="{PipelinesService.TRIGGER_SINGLE_FLIGHT_EXPIRED_METRIC}"' in trigger

    def test_the_alarm_is_pinned_to_what_the_trigger_emits(self):
        """Backend and infra cannot import each other: pin the metric name and
        the namespace suffix to the backend source that emits them."""
        repo = Path(__file__).resolve().parents[3]
        trigger = (repo / "backend/src/pipelines/workers/trigger/handler.py").read_text()
        deploy = (repo / "backend/src/pipelines/workers/deploy_pipeline/handler.py").read_text()
        metric = PipelinesService.TRIGGER_ORDERED_RECORD_IGNORED_METRIC
        assert f'name="{metric}"' in trigger
        assert f'return f"{{stem}}/{PipelinesService.TRIGGER_METRICS_NAMESPACE_SUFFIX}"' in deploy


# ---------------------------------------------------------------------------
# Rekognition ceiling on the permissions boundary
# ---------------------------------------------------------------------------


def _boundary_statements(template) -> dict:
    """The permissions boundary's statements, keyed by Sid."""
    policies = template.find_resources(
        "AWS::IAM::ManagedPolicy",
        {"Properties": {"ManagedPolicyName": "mlake-dev-pipeline-perms-boundary"}},
    )
    assert policies, "permissions boundary not found"
    document = next(iter(policies.values()))["Properties"]["PolicyDocument"]
    return {stmt["Sid"]: stmt for stmt in document["Statement"] if "Sid" in stmt}


def _resources(statement) -> list[str]:
    raw = statement["Resource"]
    return raw if isinstance(raw, list) else [raw]


class TestIntegrationSecretBoundary:
    """node-credentials: the boundary's ceiling on reading integration secrets.

    Independent of the per-node inline grant the deploy step writes: even a wrong
    inline policy can reach only this deployment's integration secret path, only
    from a Lambda function's code, and only for secrets tagged with the role's own
    tenant.
    """

    def test_statement_is_scoped_to_the_integration_secret_path(self, template):
        stmt = _boundary_statements(template)["AllowBoundIntegrationSecretRead"]
        assert stmt["Effect"] == "Allow"
        assert stmt["Action"] == "secretsmanager:GetSecretValue"
        (resource,) = _resources(stmt)
        rendered = json.dumps(resource)
        assert ":secret:mlake-dev/*/integration/*" in rendered

    def test_statement_requires_a_lambda_caller_and_the_roles_tenant(self, template):
        conditions = _boundary_statements(template)["AllowBoundIntegrationSecretRead"]["Condition"]
        assert conditions["Null"] == {"lambda:SourceFunctionArn": "false"}
        assert conditions["StringEquals"] == {
            "secretsmanager:ResourceTag/tenant_id": "${aws:PrincipalTag/IntegrationTenantId}"
        }

    def test_no_other_boundary_statement_reaches_secrets_manager(self, template):
        # Every statement, Sid-less ones included: those carry no Sid to key on.
        for stmt in _all_boundary_statements(template):
            sid = stmt.get("Sid")
            if sid == "AllowBoundIntegrationSecretRead":
                continue
            actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
            assert not any(a.startswith("secretsmanager:") for a in actions), stmt
            assert "*" not in actions, stmt


class TestRekognitionBoundary:
    """The boundary is a CEILING: it must permit exactly what
    ``provisioner._build_rekognition_statements`` grants inline, or the inline
    grant is capped away — and no more, because the boundary is also what stops a
    compromised provisioner from widening a pipeline role.
    """

    def test_the_two_statements_are_on_the_boundary(self, template):
        sids = _boundary_statements(template)
        for sid in (
            "AllowRekognitionDetection",
            "AllowRekognitionTransientCollections",
        ):
            assert sid in sids, sid

    def test_no_boundary_statement_reaches_a_tenant_collection(self, template):
        """Since face-suggest 1.1.0 the Entity Service performs
        the tenant-collection search under its own role. A read grant used to live here
        with a promise of per-call session narrowing that was never built — so it
        reached every tenant's collection. The boundary is a CEILING; its absence is what
        caps away any future inline policy that asks for ``…-t-*``."""
        sids = _boundary_statements(template)
        assert "AllowRekognitionTenantCollectionRead" not in sids
        for sid, stmt in sids.items():
            if not sid.startswith("AllowRekognition"):
                continue
            for resource in _resources(stmt):
                assert "-t-" not in str(resource), (sid, resource)

    def test_detection_is_star_scoped_and_isolated(self, template):
        # These APIs take no collection resource, so "*" is the only expressible
        # scope. Isolated in its own statement so the "*" cannot drift onto the
        # collection actions.
        stmt = _boundary_statements(template)["AllowRekognitionDetection"]
        assert _resources(stmt) == ["*"]
        assert set(stmt["Action"]) == {
            "rekognition:DetectFaces",
            "rekognition:DetectLabels",
            "rekognition:RecognizeCelebrities",
        }

    def test_index_faces_is_capped_to_transient_collections(self, template):
        """The boundary is what makes "no pipeline role writes tenant biometrics" a
        real limit rather than a convention: even if a future inline policy asked
        for IndexFaces on a tenant collection, the ceiling would cap it away."""
        sids = _boundary_statements(template)
        transient = sids["AllowRekognitionTransientCollections"]
        assert "rekognition:IndexFaces" in transient["Action"]
        # Two transient namespaces: the pipelines-owned ``…-transient-*`` and the
        # Entities-owned ``…-ft-*`` (person-faces). Neither reaches ``…-t-*``.
        for resource in _resources(transient):
            assert resource.endswith(("-transient-*", "-ft-*")), resource

    def test_no_boundary_statement_permits_delete_faces(self, template):
        """Erasure belongs to the erasure worker's own CDK-defined role. If the
        boundary permitted DeleteFaces, a pipeline role could be widened to erase
        biometrics."""
        for stmt in _all_boundary_statements(template):
            actions = stmt["Action"]
            actions = actions if isinstance(actions, list) else [actions]
            assert "rekognition:DeleteFaces" not in actions

    def test_both_collection_patterns_are_deployment_scoped(self, template):
        sids = _boundary_statements(template)
        for resource in _resources(sids["AllowRekognitionTransientCollections"]):
            assert "collection/mlake-dev-" in resource

    def test_the_transient_pattern_cannot_reach_a_tenant_collection(self, template):
        """``…-t-*`` requires a ``-`` after the ``t``; ``…-transient-…`` has ``r``.
        The infix is what keeps the one collection grant a pipeline role still has
        (the transient sandbox, with IndexFaces) off every tenant collection."""
        import fnmatch

        sids = _boundary_statements(template)
        transient_pattern = _resources(sids["AllowRekognitionTransientCollections"])[0]
        base, _, glob = transient_pattern.rpartition("/")
        deployment = glob.removesuffix("transient-*")

        a_transient = f"{base}/{deployment}transient-exec-1"
        a_tenant = f"{base}/{deployment}t-acme-a1b2c3d4"
        a_custom = f"{base}/{deployment}t-acme-a1b2c3d4-newsroom"
        assert fnmatch.fnmatch(a_transient, transient_pattern)
        assert not fnmatch.fnmatch(a_tenant, transient_pattern)
        assert not fnmatch.fnmatch(a_custom, transient_pattern)

    def test_the_boundary_matches_the_inline_grant_action_for_action(self, template):
        """Parity across the two forced copies of the action lists.

        A CDK synth runs without the Lambda layers on its path, so this stack
        cannot import ``shared_utilities``; a Lambda cannot import ``infra``. The
        lists therefore exist twice, and this test is what keeps them identical.

        It matters in one direction especially: the boundary is a CEILING over the
        runtime grant, so an action present in the runtime copy but missing here is
        silently capped away, and the resulting ``AccessDenied`` names neither
        file. An action present here but not in the runtime copy is headroom
        nothing uses.
        """
        from shared_utilities.identity_features import REKOGNITION_PIPELINE_ACTIONS

        boundary_actions: set[str] = set()
        for sid, stmt in _boundary_statements(template).items():
            if not sid.startswith("AllowRekognition"):
                continue
            actions = stmt["Action"]
            boundary_actions.update(actions if isinstance(actions, list) else [actions])

        assert boundary_actions == set(REKOGNITION_PIPELINE_ACTIONS)

    def test_the_two_copies_of_each_group_are_identical(self):
        """Group by group, not just as a union — a union check would pass if an
        action moved from the tenant-READ group into the transient group, which is
        exactly the drift that would grant a write where a read was intended."""
        from shared_utilities import identity_features as runtime

        from constants import IdentityFeatures

        for name in (
            "REKOGNITION_DETECTION_ACTIONS",
            "REKOGNITION_TRANSIENT_COLLECTION_ACTIONS",
            "REKOGNITION_TENANT_COLLECTION_READ_ACTIONS",
        ):
            assert getattr(IdentityFeatures, name) == getattr(runtime, name), name

    def test_the_union_constant_carries_no_write_action_for_tenant_collections(self):
        """The union is what the ceiling permits, so a stray ``DeleteFaces`` there
        would silently widen every face pipeline in the deployment."""
        from shared_utilities.identity_features import REKOGNITION_PIPELINE_ACTIONS

        assert "rekognition:DeleteFaces" not in REKOGNITION_PIPELINE_ACTIONS


# The managed-policy size limit, counted on the document without whitespace.
_MANAGED_POLICY_MAX_CHARS = 6144

# What the synth-time pseudo parameters resolve to in this test's environment.
_PSEUDO_PARAMETERS = {
    "AWS::Partition": "aws",
    "AWS::Region": "us-east-1",
    "AWS::AccountId": "123456789012",
    "AWS::URLSuffix": "amazonaws.com",
}
# An SSM-parameter Ref (the MediaConvert execution role ARN) resolves at deploy time.
# Measure it as the longest role ARN IAM allows (64-character role name).
_SSM_PARAMETER_STAND_IN = "arn:aws:iam::123456789012:role/" + "r" * 64
_SSM_STRING_PARAMETER_TYPE = "AWS::SSM::Parameter::Value<String>"


def _resolve_intrinsics(value, resources: dict, parameters: dict | None = None):
    """Resolve the CloudFormation intrinsics the boundary uses into the strings IAM
    stores, so its size is measured as deployed. An intrinsic this resolver does not
    know raises, so an unknown token is never silently measured."""
    parameters = parameters or {}
    if isinstance(value, list):
        return [_resolve_intrinsics(item, resources, parameters) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        ((key, arg),) = value.items()
        if key == "Fn::Join":
            separator, parts = arg
            return separator.join(
                _resolve_intrinsics(part, resources, parameters) for part in parts
            )
        if key == "Fn::GetAtt":
            logical_id, attribute = arg
            resource = resources.get(logical_id, {})
            # TableV2 synthesises AWS::DynamoDB::GlobalTable; its Arn has the same form.
            table_types = ("AWS::DynamoDB::Table", "AWS::DynamoDB::GlobalTable")
            if attribute != "Arn" or resource.get("Type") not in table_types:
                raise AssertionError(f"unresolvable Fn::GetAtt {arg!r}")
            table_name = resource["Properties"]["TableName"]
            if not isinstance(table_name, str):
                raise AssertionError(f"unresolvable TableName for {logical_id}: {table_name!r}")
            return f"arn:aws:dynamodb:us-east-1:123456789012:table/{table_name}"
        if key == "Ref":
            if arg in _PSEUDO_PARAMETERS:
                return _PSEUDO_PARAMETERS[arg]
            if parameters.get(arg, {}).get("Type") == _SSM_STRING_PARAMETER_TYPE:
                return _SSM_PARAMETER_STAND_IN
            raise AssertionError(f"unresolvable Ref {arg!r}")
        if key.startswith("Fn::"):
            raise AssertionError(f"unresolvable intrinsic {key}")
    return {key: _resolve_intrinsics(item, resources, parameters) for key, item in value.items()}


class TestAgentCoreWebSearchBoundary:
    """The ceiling over the inline ``AgentCoreWebSearch`` grant that
    ``provisioner._build_web_search_statements`` attaches for
    the web search node types: one action on the AWS-managed tool ARN, no more.
    """

    # Sid-less (size quota): found by what it allows.
    @staticmethod
    def _carrying_the_action(template) -> list[dict]:
        return [
            stmt
            for stmt in _all_boundary_statements(template)
            if "bedrock-agentcore:InvokeWebSearch" in _as_list(stmt["Action"])
        ]

    def test_the_statement_is_on_the_boundary(self, template):
        assert self._carrying_the_action(template)

    def test_exactly_one_action_on_the_exact_tool_arn(self, template):
        (stmt,) = self._carrying_the_action(template)
        assert stmt["Effect"] == "Allow"
        actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
        assert actions == ["bedrock-agentcore:InvokeWebSearch"]
        assert _resources(stmt) == ["arn:aws:bedrock-agentcore:us-east-1:aws:tool/web-search.v1"]
        assert "Condition" not in stmt

    def test_no_other_boundary_statement_carries_the_action(self, template):
        assert len(self._carrying_the_action(template)) == 1

    def test_the_runtime_and_cdk_constants_are_identical(self):
        """Forced duplication: synth has no layers on its path and a Lambda cannot
        import ``infra``. A drift here caps the inline grant away, and the
        AccessDenied names neither file."""
        from shared_utilities import web_search_features as runtime

        from constants import WebSearchFeatures

        assert WebSearchFeatures.WEB_SEARCH_TOOL_ID == runtime.WEB_SEARCH_TOOL_ID
        assert WebSearchFeatures.WEB_SEARCH_ACTIONS == runtime.WEB_SEARCH_ACTIONS
        for region in ("us-east-1", "eu-west-1"):
            assert WebSearchFeatures.tool_arn(region) == runtime.web_search_tool_arn(region)
        assert WebSearchFeatures.tool_arn("us-gov-west-1", "aws-us-gov") == (
            runtime.web_search_tool_arn("us-gov-west-1", "aws-us-gov")
        )

    def test_the_boundary_fits_the_managed_policy_limit(self, template):
        """A managed policy over 6,144 characters fails at deploy, not at synth.
        The test stack's prefix ``mlake`` is longer than a typical one, so this
        measure is conservative."""
        synthesized = template.to_json()
        resources = synthesized["Resources"]
        policies = template.find_resources(
            "AWS::IAM::ManagedPolicy",
            {"Properties": {"ManagedPolicyName": "mlake-dev-pipeline-perms-boundary"}},
        )
        document = next(iter(policies.values()))["Properties"]["PolicyDocument"]
        resolved = _resolve_intrinsics(document, resources, synthesized.get("Parameters", {}))
        assert "Fn::" not in json.dumps(resolved)
        size = len(json.dumps(resolved, separators=(",", ":")))
        assert size < _MANAGED_POLICY_MAX_CHARS, size


# ---------------------------------------------------------------------------
# ECS Fargate node tier — the ecs_fargate execution pattern's static half.
# ---------------------------------------------------------------------------


class TestEcsNodeTier:
    """Cluster + dispatcher + the IAM that lets the deploy worker use them.

    The runtime half (per-pipeline task definitions) is registered by the
    deploy worker, so what a synth test can prove is exactly this: the
    cluster exists, the dispatcher can start tasks on it and pass the node
    roles, and the deploy worker is told where everything is.
    """

    def test_cluster_is_created(self, template: Template):
        template.has_resource_properties(
            "AWS::ECS::Cluster", {"ClusterName": "mlake-dev-pipeline-nodes"}
        )

    def test_dispatcher_lambda_exists_with_cluster_wiring(self, template: Template):
        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"FunctionName": "mlake-dev-pipeline-ecs-dispatcher"}},
        )
        assert len(functions) == 1
        env = next(iter(functions.values()))["Properties"]["Environment"]["Variables"]
        # The container-override target name the task definition must match.
        assert env["ECS_CONTAINER_NAME"] == "node"
        assert env["RESOURCE_PREFIX"] == "mlake"
        assert env["ENVIRONMENT"] == "dev"
        # Subnets + SG + cluster arrive as CFN references, so assert presence
        # rather than literal values.
        for key in ("ECS_CLUSTER_ARN", "ECS_SUBNET_IDS", "ECS_SECURITY_GROUP_ID"):
            assert key in env, key

    def test_deploy_worker_knows_the_dispatcher_and_node_roles(self, template: Template):
        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"FunctionName": "mlake-dev-pipeline-deploy-worker"}},
        )
        assert len(functions) == 1
        env = next(iter(functions.values()))["Properties"]["Environment"]["Variables"]
        # Without these the deploy worker cannot compile an ecs_fargate state
        # (it raises PIPE_ECS_UNCONFIGURED) or register a task definition.
        for key in (
            "ECS_DISPATCHER_FN_ARN",
            "NODE_TASK_EXECUTION_ROLE_ARN",
            "ECS_NODE_LOG_GROUP",
        ):
            assert key in env, key

    def test_no_shared_task_role_is_advertised(self, template: Template):
        """A container runs as its PIPELINE's role, not a cluster-wide one.

        The derived bucket denies any writer that neither carries a TenantId tag
        nor is named ``pipe-role-*``, so a shared task role cannot write tenant
        output — the first real run proved it. If NODE_TASK_ROLE_ARN reappears,
        someone has reintroduced that dead end.
        """
        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"FunctionName": "mlake-dev-pipeline-deploy-worker"}},
        )
        env = next(iter(functions.values()))["Properties"]["Environment"]["Variables"]
        assert "NODE_TASK_ROLE_ARN" not in env

    def test_dispatcher_can_run_tasks_only_on_this_cluster(self, template: Template):
        statements = [
            stmt
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == "RunNodeTasks"
        ]
        assert len(statements) == 1
        stmt = statements[0]
        assert stmt["Action"] == "ecs:RunTask"
        # Cluster-conditioned: a task-definition glob alone would let the
        # dispatcher start node tasks on any cluster in the account.
        assert "ecs:cluster" in json.dumps(stmt["Condition"])

    def test_dispatcher_passes_only_the_node_roles_to_ecs(self, template: Template):
        statements = [
            stmt
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == "PassNodeTaskRoles"
        ]
        # One on the dispatcher role, one on the provisioner role.
        assert len(statements) == 2
        for stmt in statements:
            assert stmt["Action"] == "iam:PassRole"
            assert stmt["Condition"]["StringEquals"]["iam:PassedToService"] == (
                "ecs-tasks.amazonaws.com"
            )

    def test_provisioner_can_manage_task_definitions(self, template: Template):
        sids = {
            stmt.get("Sid")
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        }
        assert "EcsTaskDefinitionRegister" in sids
        assert "EcsTaskDefinitionLifecycle" in sids

    def test_deregister_is_granted_on_star(self, template: Template):
        """ecs:DeregisterTaskDefinition has no resource-level permissions.

        ECS authorizes it against "*", so the task-definition glob this statement
        used to carry was no grant at all. Seen live: every deregister failed
        "not authorized to perform: ecs:DeregisterTaskDefinition on resource: *",
        and a node leaving the Fargate tier left its revision ACTIVE.
        """
        statements = [
            stmt
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == "EcsTaskDefinitionLifecycle"
        ]
        assert len(statements) == 1
        assert statements[0]["Action"] == "ecs:DeregisterTaskDefinition"
        assert statements[0]["Resource"] == "*"


class TestContainerStepObservability:
    """The API and the container tier must be able to report on themselves.

    Both gaps below were found by running a real ecs_fargate pipeline and then
    asking the platform what happened — the execution succeeded while its
    observability answered "forbidden" and "no such metric".
    """

    def _statements(self, template: Template, sid: str) -> list[dict]:
        return [
            stmt
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == sid
        ]

    def test_api_can_read_the_shared_node_log_group(self, template: Template):
        """Step logs for a container step live in the shared ECS group.

        Verified live before this grant existed: GET .../steps/stem_proxy/logs
        answered FORBIDDEN, because _query_logs maps the IAM
        AccessDeniedException onto ForbiddenError. The step row pointed at the
        right group the whole time; the API simply could not read it.
        """
        statements = self._statements(template, "StepLogsRead")
        assert len(statements) == 1
        resources = statements[0]["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        # The Lambda-tier family must remain covered.
        assert any(isinstance(r, str) and "/aws/lambda/mlake-dev-pipe-" in r for r in resources)
        # The ECS group arrives as an Fn::GetAtt on the cluster construct's log
        # group rather than a literal, so assert the reference targets it. Its
        # logGroupArn already carries the ":*" suffix FilterLogEvents needs.
        node_group_refs = [
            r
            for r in resources
            if isinstance(r, dict)
            and "EcsNodeCluster" in json.dumps(r.get("Fn::GetAtt", ""))
            and "Logs" in json.dumps(r.get("Fn::GetAtt", ""))
        ]
        assert len(node_group_refs) == 1, resources

    def test_api_log_read_actions_cover_filtering(self, template: Template):
        actions = self._statements(template, "StepLogsRead")[0]["Action"]
        actions = actions if isinstance(actions, list) else [actions]
        assert "logs:FilterLogEvents" in actions

    def test_boundary_permits_node_metric_publishing(self, template: Template):
        """The boundary caps the per-pipeline role, so it must allow this too.

        Container nodes cannot use the Lambda platform's free EMF extraction
        and must call cloudwatch:PutMetricData instead. If only the inline
        grant existed, the call would be denied with a message naming neither
        policy — just "no permissions boundary allows the action".
        """
        policies = template.find_resources(
            "AWS::IAM::ManagedPolicy",
            {"Properties": {"ManagedPolicyName": "mlake-dev-pipeline-perms-boundary"}},
        )
        assert len(policies) == 1
        statements = next(iter(policies.values()))["Properties"]["PolicyDocument"]["Statement"]
        metrics = [s for s in statements if s.get("Sid") == "AllowNodeMetrics"]
        assert len(metrics) == 1
        assert metrics[0]["Action"] == "cloudwatch:PutMetricData"

    def test_metric_publishing_is_namespace_scoped(self, template: Template):
        """PutMetricData takes no ARN, so the namespace is the only scope."""
        policies = template.find_resources(
            "AWS::IAM::ManagedPolicy",
            {"Properties": {"ManagedPolicyName": "mlake-dev-pipeline-perms-boundary"}},
        )
        statements = next(iter(policies.values()))["Properties"]["PolicyDocument"]["Statement"]
        metrics = next(s for s in statements if s.get("Sid") == "AllowNodeMetrics")
        assert metrics["Condition"]["StringEquals"]["cloudwatch:namespace"] == "MediaLake/Nodes"

    def test_describe_task_definition_is_not_arn_scoped(self, template: Template):
        """ecs:DescribeTaskDefinition does not support resource-level permissions.

        An ARN-scoped grant for it is not a tighter grant, it is NO grant — every
        call fails AccessDenied. It therefore lives in its own statement on "*".
        ecs:DeregisterTaskDefinition is in the same position (see
        test_deregister_is_granted_on_star); TagResource, which IS scopable, stays
        scoped (test_tag_resource_is_scoped_to_task_definitions).
        """
        describe = self._statements(template, "EcsTaskDefinitionDescribe")
        assert len(describe) == 1
        assert describe[0]["Action"] == "ecs:DescribeTaskDefinition"
        assert describe[0]["Resource"] == "*"

    def test_tag_resource_is_scoped_to_task_definitions(self, template: Template):
        """Register cannot be scoped; TagResource can, so it is.

        The provisioner only tags inline through RegisterTaskDefinition's `tags`
        parameter, so the authorized resource is always the task definition being
        created. Leaving TagResource on "*" would also permit tagging unrelated
        ECS resources.
        """
        register = self._statements(template, "EcsTaskDefinitionRegister")
        assert len(register) == 1
        assert register[0]["Action"] == "ecs:RegisterTaskDefinition"
        assert register[0]["Resource"] == "*"

        tag = self._statements(template, "EcsTaskDefinitionTag")
        assert len(tag) == 1
        assert tag[0]["Action"] == "ecs:TagResource"
        assert "task-definition/mlake-" in json.dumps(tag[0]["Resource"])


class TestEcsDispatcherIsInvokable:
    """The permissions boundary must permit invoking the ecs-dispatcher.

    The boundary is a CEILING over each per-pipeline role's inline grant, so an
    action the runtime policy allows but the boundary omits is silently capped
    away — and the resulting AccessDenied names neither policy, only "no
    permissions boundary allows the ... action".

    That is not hypothetical here. The first end-to-end run of an ecs_fargate
    node failed exactly this way: ``provisioner.create_iam_role`` already
    granted ``lambda:InvokeFunction`` on the dispatcher (sid
    ``InvokeEcsDispatcher``), but the boundary did not, so every stem_proxy step
    failed three times and aborted the pipeline. These two tests are the pair
    that keeps the grant and the ceiling together.
    """

    def _boundary_statements_by_sid(self, template: Template) -> dict:
        out = {}
        for policy in template.find_resources("AWS::IAM::ManagedPolicy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                if stmt.get("Sid"):
                    out[stmt["Sid"]] = stmt
        return out

    def test_boundary_allows_invoking_the_dispatcher(self, template: Template):
        stmt = self._boundary_statements_by_sid(template).get("AllowInvokeEcsDispatcher")
        assert stmt is not None, (
            "the permissions boundary has no AllowInvokeEcsDispatcher statement; "
            "every ecs_fargate step will fail with AccessDenied"
        )
        assert stmt["Action"] == "lambda:InvokeFunction"
        resources = stmt["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        blob = json.dumps(resources)
        assert "pipeline-ecs-dispatcher" in blob

    def test_the_pipe_glob_does_not_already_cover_the_dispatcher(self, template: Template):
        """Why the separate statement is necessary rather than redundant.

        The dispatcher is CDK-owned and named outside the ``pipe-*`` runtime
        namespace, so ``AllowInvokeNodeLambdas`` cannot reach it. If someone
        renames the dispatcher into that namespace this test should be revisited
        — but until then, removing the dedicated statement breaks the tier.
        """
        stmt = self._boundary_statements_by_sid(template)["AllowInvokeNodeLambdas"]
        resources = stmt["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        glob = json.dumps(resources)
        assert "-pipe-*" in glob
        assert "pipeline-ecs-dispatcher" not in glob

    def test_runtime_grant_and_boundary_name_the_same_function(self):
        """The two copies live in different codebases (infra CDK vs the backend
        provisioner), so only a test can hold them to the same name."""
        from pathlib import Path

        provisioner = (
            Path(__file__).resolve().parents[3]
            / "backend"
            / "src"
            / "pipelines"
            / "infra"
            / "provisioner.py"
        ).read_text(encoding="utf-8")
        assert "InvokeEcsDispatcher" in provisioner
        assert "pipeline-ecs-dispatcher" in provisioner


def _consumer_ceilings(template, function_fragment: str) -> list[int | None]:
    """MaximumConcurrency of every SQS mapping whose target function id contains the fragment."""
    out: list[int | None] = []
    for mapping in template.find_resources("AWS::Lambda::EventSourceMapping").values():
        target = str(mapping["Properties"].get("FunctionName"))
        if function_fragment in target:
            scaling = mapping["Properties"].get("ScalingConfig") or {}
            out.append(scaling.get("MaximumConcurrency"))
    return out


class TestQueueConsumerCeiling:
    """An unbounded SQS consumer scales until it owns the account's Lambda pool.

    On a 38-asset bulk ingest the lineage projector reached 707 concurrent executions,
    the audit worker 410 and the playback writer 171 of the account's 1000, which
    throttled the Models Service control plane into 500s on synchronous calls and failed
    two diarizations. These consumers are asynchronous fan-in work: the queue is the
    right place for the wait.
    """

    def test_playback_writer_is_bounded(self, template):
        ceilings = _consumer_ceilings(template, "PlaybackEventWriter")
        assert ceilings, "no event source mapping found for PlaybackEventWriter"
        assert ceilings == [50] * len(ceilings)


class TestRuntimeRoleIdentityTags:
    """The provisioner converges the signed-identity binding tags on existing roles.

    It reads a role's tags before writing them (the tenant trigger role is shared by
    every pipeline of the tenant, so concurrent deploys must not all rewrite it). Found
    live: without ``iam:ListRoleTags`` every redeploy failed AccessDenied.
    """

    def test_the_provisioner_may_read_and_write_runtime_role_tags(self, template):
        actions = _actions_of(_find_statement(template, "IAMRoleReadAndRemove"))
        assert "iam:ListRoleTags" in actions
        assert "iam:TagRole" in actions

    def test_the_provisioner_may_remove_the_live_source_role_tag(self, template):
        """A pipeline that drops its live-source nodes loses the binding."""
        assert "iam:UntagRole" in _actions_of(_find_statement(template, "IAMRoleReadAndRemove"))


class TestOrderedTriggerBoundary:
    """The trigger role carries the boundary: its gate hold must be inside it."""

    def test_the_boundary_permits_holding_a_trigger_queue_record(self, template):
        # Sid-less (size quota; formerly AllowSQSOperations): found by its queues.
        (stmt,) = [
            s
            for s in _all_boundary_statements(template)
            if "sqs:SendMessage" in _as_list(s["Action"])
        ]
        assert "sqs:ChangeMessageVisibility" in _actions_of(stmt)


class TestBatchSettlement:
    """Batch settlement: terminal run-group executions → outcome ledger → BatchSettled."""

    def test_worker_consumes_terminal_run_group_executions(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": Match.string_like_regexp("pipeline-batch-settlement$"),
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "PIPELINES_TABLE_NAME": Match.any_value(),
                            "EXECUTIONS_TABLE": Match.any_value(),
                            "BATCH_SETTLEMENT_GRACE_SECONDS": "20",
                        }
                    )
                },
            },
        )
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": Match.string_like_regexp("pipe-batch-settlement$"),
                "EventPattern": {
                    "source": ["media-lake.pipelines"],
                    "detail-type": ["ExecutionCompleted", "ExecutionFailed"],
                    "detail": {"run_group_id": [{"exists": True}]},
                },
            },
        )

    def test_queue_visibility_exceeds_the_function_timeout(self, template):
        """The grace is waited in-process; the queue follows the usual 5.5-minute rule."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": Match.string_like_regexp("pipe-batch-settlement$"),
                "VisibilityTimeout": 330,
            },
        )

    def test_repair_sweep_is_scheduled(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": Match.string_like_regexp("pipe-batch-settlement-sweep$"),
                "ScheduleExpression": "rate(5 minutes)",
            },
        )


class TestScopedIamGrants:
    """Grants that were on "*" and are now scoped to what they are used on."""

    def _redrive_statements(self, template) -> list[dict]:
        return [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "states:RedriveExecution" in _actions_of(statement)
        ]

    def test_redrive_is_never_granted_on_every_execution(self, template):
        statements = self._redrive_statements(template)
        assert statements
        for statement in statements:
            assert "*" not in _resources(statement)

    def test_the_step_dlq_redrive_worker_may_redrive_pipeline_executions(self, template):
        expected = {
            ":execution:mlake-dev-pipeline-*:*",
            ":execution:mlake-dev-sfn-*:*",
        }
        matches = [
            statement
            for statement in self._redrive_statements(template)
            if len(_resources(statement)) == 2
            and all(
                any(pattern in json.dumps(resource) for pattern in expected)
                for resource in _resources(statement)
            )
        ]
        assert len(matches) == 1
        rendered = json.dumps(_resources(matches[0]))
        assert all(pattern in rendered for pattern in expected)
        assert "arn:aws:states:*:" in rendered

    def test_the_step_dlq_redrive_worker_may_describe_the_executions_it_redrives(self, template):
        """DescribeExecution supplies the redrive cap and backoff; same scope as redrive."""
        # The API Lambda's ExecutionControl statement also carries Redrive +
        # DescribeExecution, but only on home-region pipeline executions; the
        # worker's statement is the one that also covers test-run (-sfn-) ones.
        statements = [
            statement
            for statement in self._redrive_statements(template)
            if "states:DescribeExecution" in _actions_of(statement)
            and ":execution:mlake-dev-sfn-*:*" in json.dumps(_resources(statement))
        ]
        assert len(statements) == 1
        rendered = json.dumps(_resources(statements[0]))
        assert ":execution:mlake-dev-pipeline-*:*" in rendered
        assert ":execution:mlake-dev-sfn-*:*" in rendered
        assert "*" not in _resources(statements[0])

    def test_the_boundary_passes_only_the_mediaconvert_execution_role(self, template):
        statement = _boundary_statements(template)["AllowPassMediaConvertRole"]
        (resource,) = _resources(statement)
        # The role ARN read from SSM, not a name pattern.
        assert isinstance(resource, dict) and "Ref" in resource, resource
        assert statement["Condition"] == {
            "StringEquals": {"iam:PassedToService": "mediaconvert.amazonaws.com"}
        }


class TestStepDlqRedriveAlarms:
    """Redrive volume and history-read volume alarm (the 2026-11 redrive loop)."""

    @pytest.mark.parametrize(
        ("alarm_suffix", "metric_name"),
        [
            ("step-dlq-auto-redrive-volume", "StepDlqAutoRedriven"),
            ("sfn-history-pages", "SfnHistoryPages"),
        ],
    )
    def test_metric_alarm_exists(self, template, alarm_suffix, metric_name):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            {
                "AlarmName": Match.string_like_regexp(f"{alarm_suffix}$"),
                "MetricName": metric_name,
                "Namespace": "MediaLake",
                "Statistic": "Sum",
            },
        )

    def test_per_pipeline_alarm_uses_a_metrics_insights_query(self, template):
        alarms = [
            alarm["Properties"]
            for alarm in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(alarm["Properties"].get("AlarmName", "")).endswith(
                "step-dlq-pipeline-redrive-volume"
            )
        ]
        assert len(alarms) == 1
        rendered = json.dumps(alarms[0]["Metrics"])
        assert "StepDlqAutoRedrivenByPipeline" in rendered
        assert "GROUP BY pipeline_id" in rendered


# ---------------------------------------------------------------------------
# Pipeline role creation requires the boundary
# ---------------------------------------------------------------------------


class TestPipelineRolesRequireTheBoundary:
    """The provisioner may create or widen a pipeline role (node role and trigger role
    alike) only when the role carries PipelineRuntimePermsBoundary."""

    _WIDENING = {
        "iam:CreateRole",
        "iam:PutRolePermissionsBoundary",
        "iam:PutRolePolicy",
        "iam:AttachRolePolicy",
    }

    @staticmethod
    def _boundary_ref(template) -> dict:
        boundaries = [
            k
            for k, v in template.find_resources("AWS::IAM::ManagedPolicy").items()
            if "PipelineRuntimePermsBoundary" in k
        ]
        assert len(boundaries) == 1, boundaries
        return {"Ref": boundaries[0]}

    def test_no_role_write_without_the_boundary_condition(self, template):
        ref = self._boundary_ref(template)
        for res in template.find_resources("AWS::IAM::Policy").values():
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                actions = set(_actions_of(stmt))
                assert "iam:DeleteRolePermissionsBoundary" not in actions
                if actions & self._WIDENING:
                    assert stmt["Condition"]["StringEquals"]["iam:PermissionsBoundary"] == ref, stmt

    def test_create_and_widen_statement(self, template):
        stmt = _find_statement(template, "IAMRoleManagement")
        assert set(_actions_of(stmt)) == {
            "iam:CreateRole",
            "iam:PutRolePermissionsBoundary",
            "iam:PutRolePolicy",
        }
        assert "-pipe-role-*" in str(stmt["Resource"])

    def test_only_basic_execution_may_be_attached(self, template):
        stmt = _find_statement(template, "IAMAttachBasicExecution")
        assert _actions_of(stmt) == ["iam:AttachRolePolicy"]
        assert stmt["Condition"]["ArnEquals"] == {
            "iam:PolicyARN": "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
        }

    def test_read_tag_trust_and_remove_stay_open(self, template):
        stmt = _find_statement(template, "IAMRoleReadAndRemove")
        assert "Condition" not in stmt
        assert {
            "iam:GetRole",
            "iam:DeleteRole",
            "iam:DeleteRolePolicy",
            "iam:DetachRolePolicy",
            "iam:TagRole",
            "iam:UpdateAssumeRolePolicy",
        } <= set(_actions_of(stmt))


# ---------------------------------------------------------------------------
# Permissions boundary: MediaConvert resource scoping and completion-buffer deletes
# ---------------------------------------------------------------------------

_PROVISIONER_SOURCE = (
    Path(__file__).resolve().parents[3] / "backend/src/pipelines/infra/provisioner.py"
)


def _all_boundary_statements(template) -> list[dict]:
    for res in template.find_resources("AWS::IAM::ManagedPolicy").values():
        props = res.get("Properties", {})
        if props.get("ManagedPolicyName") == "mlake-dev-pipeline-perms-boundary":
            return props["PolicyDocument"]["Statement"]
    raise AssertionError("pipeline permissions boundary not found")


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _resource_text(resource) -> str:
    """A resource ARN as text; a Fn::Join renders its literal parts with tokens marked."""
    if isinstance(resource, str):
        return resource
    if isinstance(resource, dict) and "Fn::Join" in resource:
        sep, parts = resource["Fn::Join"]
        return sep.join(p if isinstance(p, str) else "<token>" for p in parts)
    return json.dumps(resource)


def _completion_buffer_prefix() -> str:
    match = re.search(
        r'^COMPLETION_BUFFER_PREFIX = "([^"]+)"$',
        _PROVISIONER_SOURCE.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert match, "COMPLETION_BUFFER_PREFIX not found in provisioner.py"
    return match.group(1)


class TestBoundaryMediaConvertAndCompletionBuffer:
    _SCOPED = {
        "mediaconvert:GetJob": "arn:aws:mediaconvert:us-east-1:123456789012:jobs/*",
        "mediaconvert:CancelJob": "arn:aws:mediaconvert:us-east-1:123456789012:jobs/*",
        "mediaconvert:GetQueue": "arn:aws:mediaconvert:us-east-1:123456789012:queues/*",
    }

    def test_job_and_queue_reads_are_not_granted_on_star(self, template):
        for stmt in _all_boundary_statements(template):
            if "*" in _as_list(stmt.get("Resource")):
                assert not set(self._SCOPED) & set(_as_list(stmt["Action"])), stmt

    def test_job_and_queue_reads_are_granted_on_the_account_arns(self, template):
        for action, arn in self._SCOPED.items():
            grants = [
                _as_list(stmt["Resource"])
                for stmt in _all_boundary_statements(template)
                if action in _as_list(stmt["Action"]) and "Resource" in stmt
            ]
            # One statement holds the job and queue ARNs; each action only ever
            # matches an ARN of its own resource type, so the pairing adds nothing.
            assert grants == [list(dict.fromkeys(self._SCOPED.values()))], (action, grants)
            assert arn in grants[0]

    def test_create_job_stays_on_star(self, template):
        """CreateJob can tag a job before its ARN exists, so it cannot be scoped."""
        (stmt,) = [
            s
            for s in _all_boundary_statements(template)
            if "mediaconvert:CreateJob" in _as_list(s["Action"])
        ]
        assert _as_list(stmt["Resource"]) == ["*"]

    def test_delete_object_is_only_under_the_completion_buffer_or_pipeline_state(self, template):
        """The wait node's completion record, and a pipeline's own state overflow."""
        suffix = (f"/{_completion_buffer_prefix()}*", "/pipeline-state/*")
        deletes = [
            stmt
            for stmt in _all_boundary_statements(template)
            if "s3:DeleteObject" in _as_list(stmt["Action"])
        ]
        assert deletes, "the boundary does not allow the completion-buffer delete"
        for stmt in deletes:
            for resource in _as_list(stmt["Resource"]):
                text = _resource_text(resource)
                if "PipelineTriggerStateTable" in text:
                    # AllowPipelineState's DynamoDB resource; DeleteObject never
                    # matches a table ARN.
                    continue
                assert text.endswith(suffix), text
                # The runtime-data bucket by name (any region), then the prefix.
                assert re.match(r"^arn:aws:s3:::mlake-dev-runtime-data-\d{7}-\*/", text), text

    def test_the_boundary_prefix_matches_the_provisioner_constant(self):
        assert _completion_buffer_prefix() == "completion-buffer/"
