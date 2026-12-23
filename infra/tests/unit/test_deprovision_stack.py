"""Tests for the Deprovision stack and construct.

Validates that the runtime resource sweeper stack synthesizes with the
expected resources, least-privilege IAM, and a Delete-only Custom Resource.

"""

from __future__ import annotations

import io
import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest
from aws_cdk import App, assertions


def _iam_policy_resources(template) -> dict:
    """Every IAM policy document attached to the stack's roles.

    The sweeper's grants exceed the 10,240-character inline-policy limit, so CDK
    moves the overflow into a generated ``AWS::IAM::ManagedPolicy``
    (``...OverflowPolicy1``) attached to the same role. A grant is a grant in
    either resource type; asserting on ``AWS::IAM::Policy`` alone would report a
    present grant as missing.
    """
    return {
        **template.find_resources("AWS::IAM::Policy"),
        **template.find_resources("AWS::IAM::ManagedPolicy"),
    }


@pytest.fixture
def template(monkeypatch):
    """Synthesize the DeprovisionStack into a template for assertions."""
    # The platform-bucket exclusion needs an account to name the buckets; the stack itself
    # stays environment-agnostic, as it is for a credential-less synth.
    monkeypatch.setenv("MEDIALAKE_SYNTH_ACCOUNT", "111122223333")
    from stacks.deprovision_stack import DeprovisionStack, DeprovisionStackProps

    app = App()
    stack = DeprovisionStack(
        app,
        "TestDeprovisionStack",
        props=DeprovisionStackProps(
            environment="dev",
            resource_prefix="mlake",
        ),
    )
    return assertions.Template.from_stack(stack)


class TestDeprovisionStackResources:
    def test_sweeper_and_provider_lambdas_created(self, template):
        # Sweeper + provider + CR framework Lambda.
        lambdas = template.find_resources("AWS::Lambda::Function")
        assert len(lambdas) >= 2

    def test_custom_resource_created(self, template):
        crs = template.find_resources("AWS::CloudFormation::CustomResource")
        assert len(crs) >= 1

    def test_sweeper_has_service_table_names_env(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {"SERVICE_TABLE_NAMES": assertions.Match.any_value()}
                    )
                }
            },
        )

    def test_sweeper_scans_the_models_runtime_table(self, template):
        """Runtime model resources are PLATFORM rows in models-runtime."""
        from constants import Deprovision

        assert "models-runtime" in Deprovision.SERVICE_TABLE_NAMES
        assert "mlake-dev-models-runtime" in Deprovision.service_table_names("dev", "mlake")
        names = []
        for fn in template.find_resources("AWS::Lambda::Function").values():
            env = (fn["Properties"].get("Environment") or {}).get("Variables") or {}
            if "SERVICE_TABLE_NAMES" in env:
                names = env["SERVICE_TABLE_NAMES"].split(",")
        assert "mlake-dev-models-runtime" in names

    def test_sweeper_can_use_the_runtime_table_key_through_dynamodb_only(self, template):
        """models-runtime is CMK-encrypted, unlike the other service tables."""
        statements = [
            stmt
            for pol in _iam_policy_resources(template).values()
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == "UseCoreKeyThroughDynamoDb"
        ]
        assert len(statements) == 1
        assert "kms:Decrypt" in statements[0]["Action"]
        via = statements[0]["Condition"]["StringEquals"]["kms:ViaService"]
        assert "dynamodb." in str(via)

    def test_ssm_parameter_for_sweeper_arn(self, template):
        params = template.find_resources("AWS::SSM::Parameter")
        assert len(params) >= 1

    def test_output_exposes_sweeper_arn(self, template):
        outputs = template.find_outputs("*")
        assert any("Sweeper" in k for k in outputs)


class TestDeprovisionStackIam:
    @pytest.mark.parametrize(
        "action",
        [
            "iam:DeleteRolePermissionsBoundary",
            "iam:DeleteRole",
            "lambda:DeleteFunction",
            "lambda:DeleteEventSourceMapping",
            "states:DeleteStateMachine",
            "sqs:DeleteQueue",
            "events:DeleteRule",
            "events:RemoveTargets",
            "scheduler:DeleteSchedule",
            "cloudwatch:DeleteAlarms",
            "dynamodb:Scan",
            "dynamodb:DeleteItem",
            # Runtime log groups have been registered for teardown since
            # runtime Lambdas started being registered, but this role had no
            # logs: grant at all — so every one of those deletions failed
            # AccessDenied and was silently recorded as a failed sweep entry.
            "logs:DeleteLogGroup",
            # Legacy s3_inventory_config rows: DeleteBucketInventoryConfiguration
            # is authorized against this action. Without it every such row on an
            # older deployment fails AccessDenied and the stack delete stops.
            "s3:PutInventoryConfiguration",
        ],
    )
    def test_iam_contains_required_delete_actions(self, template, action):
        # Each delete action must appear somewhere in an IAM policy statement.
        policies = _iam_policy_resources(template)
        found = False
        for pol in policies.values():
            statements = pol["Properties"]["PolicyDocument"]["Statement"]
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if action in actions:
                    found = True
        assert found, f"Expected IAM action {action} not found"

    def test_no_wildcard_iam_delete_role(self, template):
        # DeleteRole must be scoped to the naming pattern, not "*".
        policies = _iam_policy_resources(template)
        for pol in policies.values():
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "iam:DeleteRole" in actions:
                    resources = stmt.get("Resource", [])
                    if isinstance(resources, str):
                        resources = [resources]
                    assert resources != ["*"], "iam:DeleteRole must not target '*'"


class TestDeprovisionProviderDeleteOnly:
    def test_provider_handler_is_delete_only(self):
        """The inline provider handler runs the sweep only on Delete."""
        from constructs.domain.deprovision import DeprovisionService

        code = DeprovisionService._get_provider_handler_code(  # noqa: SLF001
            DeprovisionService.__new__(DeprovisionService)
        )
        assert 'request_type != "Delete"' in code
        assert "sweep only runs on Delete" in code
        # Sweep invocation present.
        assert "lambda_client.invoke" in code


class TestProviderFailsLoudly:
    """A failed sweep fails the stack Delete instead of being logged and dropped."""

    @staticmethod
    def _load(invoke):
        from constructs.domain.deprovision import DeprovisionService

        code = DeprovisionService._get_provider_handler_code(  # noqa: SLF001
            DeprovisionService.__new__(DeprovisionService)
        )
        client = MagicMock()
        client.invoke.side_effect = invoke

        def make_client(*args, **kwargs):
            client.created_with = (args, kwargs)
            return client

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.client = make_client
        namespace: dict = {}
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            exec(compile(code, "provider_handler", "exec"), namespace)  # noqa: S102
        return namespace["handler"], client

    @staticmethod
    def _response(body, function_error=None):
        resp = {"Payload": io.BytesIO(json.dumps(body).encode("utf-8"))}
        if function_error:
            resp["FunctionError"] = function_error
        return lambda **_kw: resp

    @staticmethod
    def _event(request_type="Delete"):
        return {"RequestType": request_type, "ResourceProperties": {"Environment": "dev"}}

    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        monkeypatch.setenv("SWEEPER_FUNCTION_NAME", "mlake-dev-deprovision-sweeper")

    def test_function_error_fails_the_delete(self):
        handler, _ = self._load(self._response({"errorMessage": "boom"}, "Unhandled"))
        with pytest.raises(RuntimeError, match="FunctionError"):
            handler(self._event(), None)

    def test_partial_failure_fails_the_delete(self):
        handler, _ = self._load(self._response({"status": "partial_failure", "failed_count": 1}))
        with pytest.raises(RuntimeError, match="partial_failure"):
            handler(self._event(), None)

    def test_failure_message_names_the_failed_resources_not_the_deleted_ones(self):
        # CloudFormation clips a custom resource's failure reason to about a thousand
        # characters. The report lists every deleted resource first, so clipping the
        # raw body used to hide the failed ones, the only part an operator can act on.
        deleted = [
            {"resource_type": "eventsv2_subscriber", "physical_id": f"arn:x/sub-{i}/id{i}"}
            for i in range(60)
        ]
        failed = [
            {
                "resource_type": "eventsv2_subscriber",
                "physical_id": "arn:aws:events:us-east-1:<account-id>:subscriber/example-sub/abc123",
                "error": "ConcurrentModificationException: bus busy",
            }
        ]
        report = {
            "status": "partial_failure",
            "deleted_count": 60,
            "already_absent_count": 3,
            "failed_count": 1,
            "deleted": deleted,
            "failed": failed,
        }
        handler, _ = self._load(self._response(report))
        with pytest.raises(RuntimeError) as raised:
            handler(self._event(), None)
        message = str(raised.value)
        assert len(message) <= 1000
        assert "failed=1" in message
        assert "eventsv2_subscriber example-sub/abc123: ConcurrentModificationException" in message
        assert "sub-0" not in message

    def test_failure_message_counts_what_it_could_not_fit(self):
        failed = [
            {"resource_type": "sqs_queue", "physical_id": f"queue-{i}", "error": "x" * 200}
            for i in range(40)
        ]
        report = {"status": "partial_failure", "failed_count": 40, "failed": failed}
        handler, _ = self._load(self._response(report))
        with pytest.raises(RuntimeError) as raised:
            handler(self._event(), None)
        message = str(raised.value)
        assert len(message) <= 1000
        assert "more (see the sweeper log)" in message

    def test_invoke_exception_fails_the_delete(self):
        def boom(**_kw):
            raise OSError("network down")

        handler, _ = self._load(boom)
        with pytest.raises(RuntimeError, match="network down"):
            handler(self._event(), None)

    def test_success_returns_the_physical_id(self):
        handler, client = self._load(self._response({"status": "success"}))
        result = handler(self._event(), None)
        assert result["PhysicalResourceId"] == "deprovision-dev"
        client.invoke.assert_called_once()

    def test_the_client_waits_out_the_sweep_and_never_retries(self, monkeypatch):
        # botocore's default 60 s read timeout and retries would fail a healthy
        # long sweep and start a second one beside it.
        monkeypatch.setenv("SWEEP_READ_TIMEOUT_SECONDS", "870")
        _, client = self._load(self._response({"status": "success"}))
        args, kwargs = client.created_with
        assert args == ("lambda",)
        config = kwargs["config"]
        assert config.read_timeout == 870
        assert config.retries == {"total_max_attempts": 1}

    def test_the_provider_read_timeout_outlasts_the_sweeper(self, template):
        functions = template.find_resources("AWS::Lambda::Function").values()
        [provider] = [
            f["Properties"]
            for f in functions
            if "SWEEP_READ_TIMEOUT_SECONDS"
            in f["Properties"].get("Environment", {}).get("Variables", {})
        ]
        [sweeper] = [
            f["Properties"]
            for f in functions
            if "SERVICE_TABLE_NAMES" in f["Properties"].get("Environment", {}).get("Variables", {})
        ]
        read_timeout = int(provider["Environment"]["Variables"]["SWEEP_READ_TIMEOUT_SECONDS"])
        assert sweeper["Timeout"] < read_timeout < provider["Timeout"]

    @pytest.mark.parametrize("request_type", ["Create", "Update"])
    def test_create_and_update_never_invoke(self, request_type):
        handler, client = self._load(self._response({"status": "success"}))
        assert handler(self._event(request_type), None) == {"PhysicalResourceId": "deprovision-dev"}
        client.invoke.assert_not_called()


class TestSweeperCanUseTheCoreKey:
    """The reviews table is encrypted with the core CMK; the sweeper must read it."""

    @staticmethod
    def _statements(template) -> list[dict]:
        return [
            stmt
            for pol in template.find_resources("AWS::IAM::Policy").values()
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]
        ]

    def test_kms_statement_is_scoped_to_dynamodb_and_the_core_key(self, template):
        found = [
            s for s in self._statements(template) if s.get("Sid") == "UseCoreKeyThroughDynamoDb"
        ]
        assert len(found) == 1
        stmt = found[0]
        assert sorted(stmt["Action"]) == ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"]
        # The key ARN is resolved from the core SSM parameter, never "*".
        assert stmt["Resource"] != "*"
        assert "Ref" in stmt["Resource"]
        params = template.find_parameters("*")
        ref = stmt["Resource"]["Ref"]
        assert params[ref]["Default"] == "/mlake/dev/core/kms-key-arn"
        via = json.dumps(stmt["Condition"]["StringEquals"]["kms:ViaService"])
        assert "dynamodb." in via
        assert ".amazonaws.com" in via

    def test_service_table_statement_allows_update_item(self, template):
        found = [s for s in self._statements(template) if s.get("Sid") == "ReadDeleteServiceTables"]
        assert len(found) == 1
        assert "dynamodb:UpdateItem" in found[0]["Action"]


class TestStackRequiresProps:
    def test_missing_props_raises(self):
        from stacks.deprovision_stack import DeprovisionStack

        app = App()
        with pytest.raises(ValueError, match="DeprovisionStackProps is required"):
            DeprovisionStack(app, "BadStack", props=None)


class TestSweeperLogGroupTeardown:
    """The sweeper must be able to delete the log groups it is asked to delete.

    Registry rows of type ``log_group`` are dispatched to a deleter that calls
    ``logs:DeleteLogGroup``. Without the grant the call fails AccessDenied and
    the group survives ``cdk destroy`` as an orphan holding tenant execution
    history — a silent leak, because the sweep records the failure and continues.
    """

    def _log_statements(self, template) -> list[dict]:
        out = []
        for pol in _iam_policy_resources(template).values():
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                actions = [actions] if isinstance(actions, str) else actions
                if any(a.startswith("logs:Delete") for a in actions):
                    out.append(stmt)
        return out

    def test_covers_both_lambda_and_vended_log_groups(self, template):
        rendered = str(self._log_statements(template))
        assert "/aws/lambda/" in rendered
        # The per-pipeline Step Functions log group lives under the vended root.
        assert "/aws/vendedlogs/states/" in rendered

    def test_log_group_deletion_is_not_wildcard_scoped(self, template):
        for stmt in self._log_statements(template):
            resources = stmt.get("Resource", [])
            resources = [resources] if isinstance(resources, str) else resources
            assert "*" not in resources, "log-group deletion must be name-scoped"

    def test_verify_probes_with_a_name_scoped_read(self, template):
        """DescribeLogGroups authorizes only against log-group:*, so a name-scoped
        grant of it made every verify probe report 'denied'. The probe uses
        DescribeSubscriptionFilters, which is checked against the group itself."""
        actions = {
            a
            for stmt in self._log_statements(template)
            for a in ([stmt["Action"]] if isinstance(stmt["Action"], str) else stmt["Action"])
        }
        assert "logs:DescribeSubscriptionFilters" in actions
        assert "logs:DescribeLogGroups" not in actions


class TestSweeperTaskDefinitionTeardown:
    """The sweeper must be able to deregister the node task definitions it records.

    ecs:DeregisterTaskDefinition has no resource-level permissions: ECS authorizes it
    against "*", so a statement scoped to the task-definition name glob grants
    nothing. With that glob every ``ecs_task_definition`` registry entry failed
    AccessDenied at teardown (an IAM simulation of the deployed sweeper role returned
    implicitDeny), and the revision survived ``cdk destroy`` still ACTIVE.
    """

    def _statement(self, template, sid: str) -> dict:
        found = [
            stmt
            for pol in _iam_policy_resources(template).values()
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == sid
        ]
        assert len(found) == 1, sid
        return found[0]

    def test_deregister_is_granted_on_star(self, template):
        stmt = self._statement(template, "DeregisterRuntimeTaskDefinitions")
        assert stmt["Action"] == "ecs:DeregisterTaskDefinition"
        assert stmt["Resource"] == "*"

    def test_the_batch_analogue_stays_name_scoped(self, template):
        # batch:DeregisterJobDefinition DOES support resource-level permissions
        # (job-definition-revision), so its glob is a real scope and stays.
        stmt = self._statement(template, "DeregisterRuntimeJobDefinitions")
        assert stmt["Resource"] != "*"
        assert "job-definition/" in str(stmt["Resource"])


class TestSweeperModelServingTeardown:
    """The sweeper can delete the model chain.

    Without these grants every PLATFORM model row in ``models-runtime`` fails
    AccessDenied at teardown, and the endpoint — billed per instance-hour — survives
    ``cdk destroy``.
    """

    def _statement(self, template, sid: str) -> dict:
        found = [
            stmt
            for pol in _iam_policy_resources(template).values()
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Sid") == sid
        ]
        assert len(found) == 1, sid
        return found[0]

    @staticmethod
    def _as_list(value) -> list:
        return value if isinstance(value, list) else [value]

    def test_sagemaker_delete_and_describe_actions(self, template):
        stmt = self._statement(template, "DeleteRuntimeModelEndpoints")
        assert set(self._as_list(stmt["Action"])) == {
            "sagemaker:DeleteEndpoint",
            "sagemaker:DeleteEndpointConfig",
            "sagemaker:DeleteModel",
            "sagemaker:DescribeEndpoint",
            "sagemaker:DescribeEndpointConfig",
            "sagemaker:DescribeModel",
        }

    def test_sagemaker_grant_is_scoped_to_the_model_name_pattern(self, template):
        stmt = self._statement(template, "DeleteRuntimeModelEndpoints")
        rendered = str(stmt["Resource"])
        assert "*" not in self._as_list(stmt["Resource"])
        for kind in ("endpoint/", "endpoint-config/", "model/"):
            assert f":{kind}mlake-dev-model-*" in rendered, kind

    def test_lambda_container_functions_and_log_groups_are_swept(self, template):
        """A model function and its own ``…-model-…-logs`` group are deletable."""
        logs = str(self._statement(template, "DeleteRuntimeLogGroups")["Resource"])
        assert ":log-group:mlake-dev-model-*" in logs
        functions = str(self._statement(template, "DeleteRuntimeLambdas")["Resource"])
        assert ":function:mlake-dev-*" in functions

    def test_a_missing_event_source_mapping_reads_as_absent_not_denied(self, template):
        """A deleted mapping is authorized against "*", so the sweeper needs "*" for it.

        Scoped to mappings whose function, when known, matches the prefix glob, and to
        the two mapping actions only: a grant that could delete anything else would be
        the wrong fix.
        """
        stmt = self._statement(template, "SweepMissingEventSourceMappings")
        assert set(self._as_list(stmt["Action"])) == {
            "lambda:DeleteEventSourceMapping",
            "lambda:GetEventSourceMapping",
        }
        assert stmt["Resource"] == "*"
        condition = stmt["Condition"]["ArnLikeIfExists"]["lambda:FunctionArn"]
        assert ":function:mlake-dev-*" in str(condition)

    def test_autoscaling_deregister_and_policy_delete(self, template):
        stmt = self._statement(template, "DeregisterRuntimeModelScaling")
        assert set(self._as_list(stmt["Action"])) == {
            "application-autoscaling:DeregisterScalableTarget",
            "application-autoscaling:DeleteScalingPolicy",
        }
        assert stmt["Resource"] != "*"
        assert "scalable-target/" in str(stmt["Resource"])

    def test_autoscaling_describe_for_probe_and_policy_listing(self, template):
        stmt = self._statement(template, "DescribeRuntimeModelScaling")
        assert set(self._as_list(stmt["Action"])) == {
            "application-autoscaling:DescribeScalableTargets",
            "application-autoscaling:DescribeScalingPolicies",
        }

    def test_model_alarms_are_name_scoped(self, template):
        stmt = self._statement(template, "DeleteRuntimeModelAlarms")
        assert set(self._as_list(stmt["Action"])) == {
            "cloudwatch:DeleteAlarms",
            "cloudwatch:DescribeAlarms",
        }
        assert ":alarm:mlake-dev-model-*" in str(stmt["Resource"])


class TestSweeperReachesEverySatelliteRegion:
    """Satellite rows carry their own region, so the regional grants span regions.

    Only the region segment widens: the account and the ``{prefix}-{env}-*`` name
    glob stay, and services with no satellite rows keep the primary region.
    """

    @staticmethod
    def _flatten(value) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, dict) and "Fn::Join" in value:
            sep, parts = value["Fn::Join"]
            return sep.join(TestSweeperReachesEverySatelliteRegion._flatten(p) for p in parts)
        if isinstance(value, dict) and "Ref" in value:
            return {"AWS::AccountId": "ACCOUNT", "AWS::Region": "REGION"}.get(
                value["Ref"], value["Ref"]
            )
        return str(value)

    def _resources(self, template, sid: str) -> list[str]:
        for pol in template.find_resources("AWS::IAM::Policy").values():
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]:
                if stmt.get("Sid") == sid:
                    res = stmt["Resource"]
                    return [self._flatten(r) for r in (res if isinstance(res, list) else [res])]
        raise AssertionError(sid)

    @pytest.mark.parametrize(
        ("sid", "expected"),
        [
            (
                "DeleteRuntimeLambdas",
                [
                    "arn:aws:lambda:*:ACCOUNT:function:mlake-dev-*",
                    "arn:aws:lambda:*:ACCOUNT:event-source-mapping:*",
                ],
            ),
            ("DeleteRuntimeQueues", ["arn:aws:sqs:*:ACCOUNT:mlake-dev-*"]),
            (
                "DeleteRuntimeRules",
                [
                    "arn:aws:events:*:ACCOUNT:rule/mlake-dev-*",
                    "arn:aws:events:*:ACCOUNT:rule/*/mlake-dev-*",
                ],
            ),
            (
                "DeleteRuntimeLogGroups",
                [
                    "arn:aws:logs:*:ACCOUNT:log-group:/aws/lambda/mlake-dev-*",
                    "arn:aws:logs:*:ACCOUNT:log-group:/aws/lambda/mlake-dev-*:*",
                    "arn:aws:logs:*:ACCOUNT:log-group:/aws/vendedlogs/states/mlake-dev-*",
                    "arn:aws:logs:*:ACCOUNT:log-group:/aws/vendedlogs/states/mlake-dev-*:*",
                    # Runtime-model functions' own log groups, home region only.
                    "arn:aws:logs:REGION:ACCOUNT:log-group:mlake-dev-model-*",
                    "arn:aws:logs:REGION:ACCOUNT:log-group:mlake-dev-model-*:*",
                ],
            ),
        ],
    )
    def test_regional_grants_span_regions_but_keep_account_and_name(self, template, sid, expected):
        assert sorted(self._resources(template, sid)) == sorted(expected)

    def test_state_machines_stay_in_the_primary_region(self, template):
        assert self._resources(template, "DeleteRuntimeStateMachines") == [
            "arn:aws:states:REGION:ACCOUNT:stateMachine:mlake-dev-*"
        ]


def _residue_role_statements(template) -> list[dict]:
    """Statements of the residue Lambda's own role (inline policy plus overflow)."""
    roles = template.find_resources("AWS::IAM::Role")
    [role_id] = [lid for lid in roles if "ResidueLambdaServiceRole" in lid]
    out = []
    for pol in _iam_policy_resources(template).values():
        attached = [
            r.get("Ref") if isinstance(r, dict) else r for r in pol["Properties"].get("Roles", [])
        ]
        if role_id in attached:
            out.extend(pol["Properties"]["PolicyDocument"]["Statement"])
    return out


class TestAsyncResidueProvider:
    """The teardown_start residue sweep is polled by an async provider."""

    def test_provider_polls_the_residue_lambda(self, template):
        [fn] = [
            f["Properties"]
            for lid, f in template.find_resources("AWS::Lambda::Function").items()
            if "ResidueLambda" in lid
        ]
        assert fn["FunctionName"] == "mlake-dev-deprovision-residue"
        assert fn["Timeout"] == 14 * 60
        env = fn["Environment"]["Variables"]
        assert env["RESOURCE_PREFIX"] == "mlake" and env["ENVIRONMENT"] == "dev"
        assert "SERVICE_TABLE_NAMES" not in env

        assert any(
            "isComplete" in lid for lid in template.find_resources("AWS::Lambda::Function")
        ), "an async provider has an isComplete framework Lambda"

    def test_provider_polls_every_minute_and_gives_up_before_the_cfn_limit(self, template):
        from constants import Deprovision

        [machine] = template.find_resources("AWS::StepFunctions::StateMachine").values()
        definition = json.dumps(machine["Properties"]["DefinitionString"])
        interval = Deprovision.RESIDUE_QUERY_INTERVAL_SECONDS
        attempts = Deprovision.RESIDUE_TOTAL_TIMEOUT_MINUTES * 60 // interval
        assert f'\\"IntervalSeconds\\":{interval}' in definition
        assert f'\\"MaxAttempts\\":{attempts}' in definition
        # CloudFormation fails a custom resource that has not answered within an hour.
        assert Deprovision.RESIDUE_TOTAL_TIMEOUT_MINUTES < 60

    def test_residue_budget_fits_inside_the_lambda_timeout(self, template):
        from constants import Deprovision

        assert Deprovision.RESIDUE_BUDGET_SECONDS < Deprovision.SWEEP_TIMEOUT_MINUTES * 60

    def test_residue_role_has_no_wildcard_resource_beyond_listed_actions(self, template):
        allowed_star_actions = {
            "cloudformation:ListStacks",
            "s3tables:ListTableBuckets",
            "s3vectors:ListVectorBuckets",
            "s3:ListAllMyBuckets",
        }
        statements = _residue_role_statements(template)
        assert statements
        for stmt in statements:
            actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
            resources = (
                stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]]
            )
            if "*" in resources:
                assert set(actions) <= allowed_star_actions, stmt
                continue
            # Only an ARN's trailing object/table/stack-instance wildcard, never the account.
            for res in map(json.dumps, resources):
                assert "mlake-dev" in res or "table/*" in res or "index/*" in res, res

    def test_residue_role_never_deletes_a_bucket_and_reaches_no_other_service(self, template):
        actions = {
            a
            for stmt in _residue_role_statements(template)
            for a in (stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]])
        }
        assert not actions & {"s3:DeleteBucket", "s3tables:DeleteTableBucket"}
        assert not {a for a in actions if a.startswith(("iam:", "kms:", "wafv2:", "acm:"))}
        assert {
            "s3:DeleteObjectVersion",
            "s3tables:DeleteTable",
            "s3vectors:DeleteIndex",
        } <= actions

    def test_residue_s3_grants_name_this_environments_buckets(self, template):
        [stmt] = [
            s
            for s in _residue_role_statements(template)
            if s.get("Sid") == "ResidueS3PlatformBuckets"
        ]
        text = json.dumps(stmt["Resource"])
        assert "mlake-dev-" in text
        assert '"arn:aws:s3:::*"' not in text and "s3:::*/" not in text

    def test_residue_role_is_not_the_sweepers_role(self, template):
        roles = template.find_resources("AWS::IAM::Role")
        assert len([lid for lid in roles if "ResidueLambdaServiceRole" in lid]) == 1
        assert not any(
            s.get("Sid", "").startswith("Residue")
            for pol in _iam_policy_resources(template).values()
            for s in pol["Properties"]["PolicyDocument"]["Statement"]
            if "SweeperLambdaServiceRole" in json.dumps(pol["Properties"].get("Roles", []))
        )

    @pytest.mark.parametrize("request_type", ["Create", "Update"])
    def test_residue_handler_is_a_noop_on_create_and_update(self, request_type):
        import importlib.util
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[3]
            / "backend"
            / "src"
            / "deprovision"
            / "residue"
            / "handler.py"
        )
        sys.path.insert(
            0, str(path.parents[2] / "deployment_residue" / "python")
        )  # the layer's python/ dir
        try:
            spec = importlib.util.spec_from_file_location("infra_deprovision_residue", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            assert module.handler({"RequestType": request_type}, None) == {"IsComplete": True}
        finally:
            sys.path.pop(0)
