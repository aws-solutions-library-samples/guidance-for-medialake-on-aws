"""ConnectorServiceStack: the connectors domain's transactional outbox and the
managed intake connector seed (assets redesign Unit B)."""

import json
import os

import pytest
from aws_cdk import App, Environment, assertions

from stacks.connector_service_stack import ConnectorServiceStack, ConnectorServiceStackProps

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")


@pytest.fixture(scope="module")
def template():
    app = App(context={"environment": "dev"})
    stack = ConnectorServiceStack(
        app,
        "TestConnectorOutboxStack",
        props=ConnectorServiceStackProps(
            environment="dev", event_bus_name="test-events", resource_prefix="ml2"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


class TestConnectorOutbox:
    def test_the_api_records_events_in_the_connectors_own_outbox(self, template):
        tables = [
            t["Properties"]
            for t in template.find_resources("AWS::DynamoDB::GlobalTable").values()
            if "connector-outbox" in str(t["Properties"].get("TableName", ""))
        ]
        assert len(tables) == 1
        assert tables[0]["TimeToLiveSpecification"] == {"AttributeName": "ttl", "Enabled": True}
        envs = [
            fn["Properties"].get("Environment", {}).get("Variables", {})
            for fn in template.find_resources("AWS::Lambda::Function").values()
        ]
        assert any("OUTBOX_TABLE_NAME" in env and "CONNECTORS_TABLE" in env for env in envs)

    def test_undeliverable_connector_events_page(self, template):
        alarms = [
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("MetricName", "")).startswith("Outbox")
        ]
        assert {a["MetricName"] for a in alarms} == {
            "OutboxStuck",
            "OutboxOldestPendingSeconds",
            "OutboxSweepErrors",
        }
        assert all(
            a["Dimensions"] == [{"Name": "service", "Value": "connector-outbox-sweep"}]
            for a in alarms
        )

    def test_the_managed_intake_connector_is_seeded_here(self, template):
        resources = template.to_json()["Resources"]
        seeds = [
            r
            for r in resources.values()
            if r["Type"] == "AWS::CloudFormation::CustomResource"
            or str(r["Type"]).startswith("Custom::")
        ]
        (seed,) = [r for r in seeds if "ProvisioningWorkerArn" in r["Properties"]]
        assert seed["Properties"]["DefaultTenantId"] == "default"
        assert "SeedRevision" in seed["Properties"]


class TestSyncProcessorReadsChunks:
    """S1: the sync processor reads chunk files the engine wrote, and nothing else."""

    def _processor(self, template):
        fns = {
            lid: f
            for lid, f in template.find_resources("AWS::Lambda::Function").items()
            if "connector-sync-processor" in str(f["Properties"].get("FunctionName", ""))
        }
        assert len(fns) == 1
        return next(iter(fns.values()))

    def test_the_processor_is_told_the_infrastructure_bucket(self, template):
        env = self._processor(template)["Properties"]["Environment"]["Variables"]
        assert "INFRASTRUCTURE_BUCKET" in env

    def test_the_processor_may_read_only_sync_manifests(self, template):
        role = self._processor(template)["Properties"]["Role"]
        role_ref = (
            role["Fn::GetAtt"][0] if isinstance(role, dict) and "Fn::GetAtt" in role else None
        )
        reads = []
        for pol in template.find_resources("AWS::IAM::Policy").values():
            props = pol["Properties"]
            if role_ref and {"Ref": role_ref} not in props.get("Roles", []):
                continue
            for st in props["PolicyDocument"]["Statement"]:
                actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
                if "s3:GetObject*" in actions or "s3:GetObject" in actions:
                    reads.append(str(st["Resource"]))
        assert reads, "the processor role has no s3:GetObject grant"
        assert any("sync-manifests/*" in r for r in reads), reads


class TestLivenessProbeRouteRefilter:
    """The probe re-filters routes in satellite accounts through their role."""

    def _statements(self, template):
        for policy in template.find_resources("AWS::IAM::Policy").values():
            if "LivenessProbe" not in str(policy["Properties"]["PolicyName"]):
                continue
            return policy["Properties"]["PolicyDocument"]["Statement"]
        raise AssertionError("no liveness probe policy")

    def test_it_may_assume_the_satellite_roles_and_nothing_wider(self, template):
        assume = [s for s in self._statements(template) if s["Action"] == "sts:AssumeRole"]
        assert len(assume) == 1
        assert sorted(assume[0]["Resource"]) == [
            "arn:aws:iam::*:role/*MediaLakeExecutionRole",
            "arn:aws:iam::*:role/*MediaLakeTrustRole",
        ]

    def test_it_reads_the_satellite_directory(self, template):
        invoke = [s for s in self._statements(template) if s["Action"] == "execute-api:Invoke"]
        assert len(invoke) == 1
        assert "GET/config/settings/regions" in str(invoke[0]["Resource"])

    def test_it_may_describe_and_refilter_subscribers_on_this_installs_bus(self, template):
        """EventsV2 subscriber ARNs live under the bus (``event-busv2/<bus>/...``).

        A grant on ``subscriber/<prefix>-connector-*`` alone was denied on every sweep,
        so a connector whose route pattern went stale was never re-filtered.
        """
        (stmt,) = [
            s
            for s in self._statements(template)
            if s["Action"] == ["events:DescribeSubscriber", "events:UpdateSubscriber"]
        ]
        resources = [str(r) for r in _list(stmt["Resource"])]
        assert any(":event-busv2/ml2-dev-events/*" in r for r in resources), resources
        assert not any(":event-busv2/*" in r or r == "*" for r in resources), resources


class TestHealthTopic:
    """Connector CloudWatch alarms publish to the health topic, so it is encrypted
    and states the CloudWatch publish grant its TLS-only policy would otherwise drop."""

    def test_the_health_topic_is_kms_encrypted(self, template):
        topics = template.find_resources(
            "AWS::SNS::Topic", {"Properties": {"TopicName": "ml2-dev-connector-health"}}
        )
        (topic,) = topics.values()
        assert topic["Properties"].get("KmsMasterKeyId")

    def test_cloudwatch_alarms_may_publish_to_it(self, template):
        (policy,) = template.find_resources("AWS::SNS::TopicPolicy").values()
        statements = policy["Properties"]["PolicyDocument"]["Statement"]
        (publish,) = [
            s for s in statements if s.get("Principal") == {"Service": "cloudwatch.amazonaws.com"}
        ]
        assert publish["Action"] == "sns:Publish"
        assert publish["Condition"] == {"StringEquals": {"aws:SourceAccount": "123456789012"}}


class TestGeneratedManifestWiring:
    """S3 Batch generates the sync's object list, and the processor's reserved
    concurrency is what caps how many objects run at once."""

    def _function(self, template, name):
        (fn,) = [
            f
            for f in template.find_resources("AWS::Lambda::Function").values()
            if name in str(f["Properties"].get("FunctionName", ""))
        ]
        return fn["Properties"]

    def test_nothing_is_reserved_for_the_processor(self, template):
        """Reserved concurrency is taken from the account even when no sync runs,
        and a cap below Batch's pace stalls Batch; the work queue limits instead."""
        props = self._function(template, "connector-sync-processor")
        assert "ReservedConcurrentExecutions" not in props

    def _work_queue_mapping(self, template):
        (proc_id,) = [
            lid
            for lid, f in template.find_resources("AWS::Lambda::Function").items()
            if "connector-sync-processor" in str(f["Properties"].get("FunctionName", ""))
        ]
        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if m["Properties"].get("FunctionName") == {"Ref": proc_id}
        ]
        assert len(mappings) == 1, mappings
        return mappings[0]

    def test_the_work_queue_limits_how_many_objects_run_at_once(self, template):
        mapping = self._work_queue_mapping(template)
        assert mapping["ScalingConfig"]["MaximumConcurrency"] == 100
        assert mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
        assert mapping["BatchSize"] == 10

    def test_the_work_queue_outlasts_the_processor_and_has_a_dlq(self, template):
        mapping = self._work_queue_mapping(template)
        queue_id = mapping["EventSourceArn"]["Fn::GetAtt"][0]
        queue = template.to_json()["Resources"][queue_id]["Properties"]
        timeout = self._function(template, "connector-sync-processor")["Timeout"]
        assert queue["VisibilityTimeout"] >= timeout
        assert queue["RedrivePolicy"]["maxReceiveCount"] >= 3

    def test_the_processor_knows_the_work_queue(self, template):
        env = self._function(template, "connector-sync-processor")["Environment"]["Variables"]
        assert "SYNC_WORK_QUEUE_URL" in env

    def test_the_engine_uses_the_generated_manifest(self, template):
        env = self._function(template, "connector-sync-engine")["Environment"]["Variables"]
        assert env["SYNC_MANIFEST_MODE"] == "generated"

    def test_the_batch_role_may_generate_a_manifest_in_this_account_only(self, template):
        (role_id,) = [
            lid
            for lid, r in template.find_resources("AWS::IAM::Role").items()
            if str(r["Properties"].get("RoleName", "")).endswith("connector-sync-batch-role")
            or "connector-sync-batch-role" in json.dumps(r["Properties"].get("RoleName", ""))
        ]
        statements = [
            st
            for pol in template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": role_id} in pol["Properties"].get("Roles", [])
            for st in pol["Properties"]["PolicyDocument"]["Statement"]
        ]
        (gen,) = [
            st
            for st in statements
            if "s3:PutInventoryConfiguration"
            in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])
        ]
        actions = set(gen["Action"])
        assert actions == {"s3:PutInventoryConfiguration", "s3:ListBucket", "s3:GetBucketLocation"}
        # Buckets only (no object access), and only buckets this account owns.
        assert gen["Resource"] == "arn:aws:s3:::*"
        assert gen["Condition"] == {"StringEquals": {"s3:ResourceAccount": "123456789012"}}


def _statements_for(template, role_ref_id):
    return [
        st
        for pol in template.find_resources("AWS::IAM::Policy").values()
        if {"Ref": role_ref_id} in pol["Properties"].get("Roles", [])
        for st in pol["Properties"]["PolicyDocument"]["Statement"]
    ]


def _actions(st):
    return st["Action"] if isinstance(st["Action"], list) else [st["Action"]]


def _role_of(template, function_name):
    (fn,) = [
        f
        for f in template.find_resources("AWS::Lambda::Function").values()
        if function_name in str(f["Properties"].get("FunctionName", ""))
    ]
    return fn["Properties"]["Role"]["Fn::GetAtt"][0], fn["Properties"]


class TestPerSyncIntake:
    """The engine creates each sync's intake Lambda with reserved concurrency; the
    completion monitor deletes it. Both are confined to the sync-intake name prefix."""

    def test_the_engine_is_told_how_to_create_it(self, template):
        _role, props = _role_of(template, "connector-sync-engine")
        env = props["Environment"]["Variables"]
        for key in (
            "SYNC_INTAKE_ROLE_ARN",
            "SYNC_INTAKE_CODE_BUCKET",
            "SYNC_INTAKE_CODE_KEY",
            "SYNC_INTAKE_LOG_GROUP",
            "SYNC_WORK_QUEUE_URL",
            "RESOURCE_PREFIX",
        ):
            assert key in env, key
        assert env["SYNC_INTAKE_RESERVED_CONCURRENCY"] == "300"

    def test_the_engine_may_manage_only_sync_intake_functions(self, template):
        role, _ = _role_of(template, "connector-sync-engine")
        sts = [
            st for st in _statements_for(template, role) if "lambda:CreateFunction" in _actions(st)
        ]
        assert len(sts) == 1
        st = sts[0]
        assert {
            "lambda:PutFunctionConcurrency",
            "lambda:DeleteFunction",
            "lambda:TagResource",
        } <= set(_actions(st))
        assert "sync-intake-*" in json.dumps(st["Resource"])

    def test_the_engine_passes_only_the_intake_role(self, template):
        role, _ = _role_of(template, "connector-sync-engine")
        passes = [
            json.dumps(st["Resource"])
            for st in _statements_for(template, role)
            if "iam:PassRole" in _actions(st)
        ]
        assert any("SyncIntakeRole" in r for r in passes), passes

    def test_the_completion_monitor_may_delete_only_sync_intake_functions(self, template):
        role, props = _role_of(template, "connector-sync-completion")
        sts = [
            st for st in _statements_for(template, role) if "lambda:DeleteFunction" in _actions(st)
        ]
        assert len(sts) == 1
        assert "sync-intake-*" in json.dumps(sts[0]["Resource"])
        assert "lambda:CreateFunction" not in _actions(sts[0])
        assert props["Environment"]["Variables"]["SYNC_FAILED_RETENTION_DAYS"] == "7"

    def test_batch_may_invoke_the_intake_functions(self, template):
        (role_id,) = [
            lid
            for lid, r in template.find_resources("AWS::IAM::Role").items()
            if "connector-sync-batch-role" in json.dumps(r["Properties"].get("RoleName", ""))
        ]
        invokes = [
            json.dumps(st["Resource"])
            for st in _statements_for(template, role_id)
            if "lambda:InvokeFunction" in _actions(st)
        ]
        assert any("sync-intake-*" in r for r in invokes), invokes

    def test_the_intake_role_may_only_queue_and_count(self, template):
        (role_id,) = [
            lid
            for lid, r in template.find_resources("AWS::IAM::Role").items()
            if lid.startswith("SyncIntakeRole")
        ]
        actions = {a for st in _statements_for(template, role_id) for a in _actions(st)}
        assert "sqs:SendMessage" in actions
        assert "dynamodb:UpdateItem" in actions
        assert not any(a.startswith(("lambda:", "s3:", "iam:")) for a in actions), actions

    def test_one_shared_log_group(self, template):
        groups = [
            g["Properties"]
            for g in template.find_resources("AWS::Logs::LogGroup").values()
            if "connector-sync-intake" in json.dumps(g["Properties"].get("LogGroupName", ""))
        ]
        assert len(groups) == 1


class TestConfigurableConsumer:
    def _stack(self, **sync):
        from aws_cdk import App, Environment, assertions

        from config.models.yaml_models import ConnectorSyncConfig

        app = App(context={"environment": "dev"})
        stack = ConnectorServiceStack(
            app,
            "TestConsumerStack",
            props=ConnectorServiceStackProps(
                environment="dev",
                event_bus_name="test-events",
                resource_prefix="ml2",
                connector_sync=ConnectorSyncConfig(**sync),
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        return assertions.Template.from_stack(stack)

    def _mapping(self, template):
        (proc_id,) = [
            lid
            for lid, f in template.find_resources("AWS::Lambda::Function").items()
            if "connector-sync-processor" in str(f["Properties"].get("FunctionName", ""))
        ]
        (m,) = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if m["Properties"].get("FunctionName") == {"Ref": proc_id}
        ]
        return m

    def test_deploy_config_sets_the_consumers_pace(self):
        t = self._stack(
            consumer_max_concurrency=40,
            consumer_batch_size=50,
            consumer_batching_window_seconds=3,
            lookup_concurrency=16,
            consumer_reserved_concurrency=40,
            intake_reserved_concurrency=200,
        )
        m = self._mapping(t)
        assert m["ScalingConfig"]["MaximumConcurrency"] == 40
        assert m["BatchSize"] == 50
        assert m["MaximumBatchingWindowInSeconds"] == 3
        _role, props = _role_of(t, "connector-sync-processor")
        assert props["ReservedConcurrentExecutions"] == 40
        assert props["Environment"]["Variables"]["SYNC_CHUNK_CONCURRENCY"] == "16"
        _role, engine = _role_of(t, "connector-sync-engine")
        assert engine["Environment"]["Variables"]["SYNC_INTAKE_RESERVED_CONCURRENCY"] == "200"


class TestSyncLiveView:
    """The connectors API reads a running sync's queues, consumer, intake and logs,
    and may change the consumer's pace; nothing broader."""

    def _api(self, template):
        (lid, fn) = [
            (lid, f)
            for lid, f in template.find_resources("AWS::Lambda::Function").items()
            if f["Properties"].get("Environment", {}).get("Variables", {}).get("OUTBOX_TABLE_NAME")
            and "CONNECTORS_TABLE" in f["Properties"]["Environment"]["Variables"]
            and "connector-sync" not in str(f["Properties"].get("FunctionName", ""))
        ][0]
        return fn["Properties"]["Role"]["Fn::GetAtt"][0], fn["Properties"]

    def test_the_api_is_wired_to_the_sync_pipeline(self, template):
        _role, props = self._api(template)
        env = props["Environment"]["Variables"]
        for key in (
            "SYNC_WORK_QUEUE_URL",
            "SYNC_WORK_DLQ_URL",
            "SYNC_CONSUMER_FUNCTION",
            "SYNC_CONSUMER_MAPPING_UUID",
            "SYNC_INTAKE_LOG_GROUP",
            "SYNC_CONSUMER_LOG_GROUP",
            "SYNC_ENGINE_LOG_GROUP",
            "SYNC_COMPLETION_LOG_GROUP",
        ):
            assert key in env, key

    def test_the_api_may_read_the_completion_monitors_logs(self, template):
        role, _ = self._api(template)
        (filt,) = [
            st for st in _statements_for(template, role) if "logs:FilterLogEvents" in _actions(st)
        ]
        # /aws/lambda/<the completion function's name>
        assert "SyncCompletionFunction" in json.dumps(filt["Resource"])

    def test_the_api_may_change_only_the_sync_consumer(self, template):
        role, _ = self._api(template)
        sts = _statements_for(template, role)
        (esm,) = [st for st in sts if "lambda:UpdateEventSourceMapping" in _actions(st)]
        assert "event-source-mapping" in json.dumps(esm["Resource"])
        # The consumer's own statement; the poll-worker grant (event invoke config and
        # reserved concurrency, by connector name prefix) is a separate statement.
        (fn,) = [
            st
            for st in sts
            if "lambda:PutFunctionConcurrency" in _actions(st)
            and "lambda:PutFunctionEventInvokeConfig" not in _actions(st)
        ]
        # One function (the consumer), not a wildcard.
        assert isinstance(fn["Resource"], dict) and "Fn::GetAtt" in fn["Resource"], fn["Resource"]

    def test_the_api_reads_only_the_sync_log_groups(self, template):
        role, _ = self._api(template)
        (st,) = [
            st for st in _statements_for(template, role) if "logs:FilterLogEvents" in _actions(st)
        ]
        assert st["Resource"] != "*"

    def test_an_old_work_queue_message_alarms_before_sqs_deletes_it(self, template):
        alarms = [
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("MetricName") == "ApproximateAgeOfOldestMessage"
            and "SyncWorkQueue" in json.dumps(a["Properties"].get("Dimensions", []))
        ]
        assert len(alarms) == 1
        assert alarms[0]["Threshold"] == 10 * 86400


class TestRetryFailedObjects:
    def _api_role(self, template):
        return TestSyncLiveView()._api(template)[0]

    def test_the_api_may_queue_work_and_only_update_job_rows(self, template):
        """Retrying marks failure rows and queues their keys. IAM cannot scope a write
        by sort key, so the grant is UpdateItem alone (no Put or Delete) on the job
        table."""
        sts = _statements_for(template, self._api_role(template))
        sends = [
            st
            for st in sts
            if "sqs:SendMessage" in _actions(st) and "SyncWorkQueue" in json.dumps(st["Resource"])
        ]
        assert sends, "the API cannot queue retries"
        # UpdateItem for rows; PutItem only for a background run's RUN#retry row.
        (upd,) = [st for st in sts if _actions(st) == ["dynamodb:UpdateItem", "dynamodb:PutItem"]]
        assert "SyncJob" in json.dumps(upd["Resource"])
        writes = {
            a
            for st in sts
            if "SyncJob" in json.dumps(st["Resource"])
            for a in _actions(st)
            if a in ("dynamodb:DeleteItem", "dynamodb:BatchWriteItem")
        }
        assert writes == set()


class TestBackgroundRetryWorker:
    def test_the_retry_worker_exists_with_its_wiring(self, template):
        _role, props = _role_of(template, "connector-sync-retry")
        env = props["Environment"]["Variables"]
        assert "SYNC_JOB_TABLE" in env and "SYNC_WORK_QUEUE_URL" in env
        assert props["Timeout"] >= 300

    def test_the_api_may_start_it_and_knows_its_arn(self, template):
        role = TestSyncLiveView()._api(template)[0]
        _api_role, api = TestSyncLiveView()._api(template)
        assert "SYNC_RETRY_FUNCTION_ARN" in api["Environment"]["Variables"]
        invokes = [
            json.dumps(st["Resource"])
            for st in _statements_for(template, role)
            if "lambda:InvokeFunction" in _actions(st)
        ]
        assert any("SyncRetry" in r for r in invokes), invokes

    def test_the_worker_may_continue_itself(self, template):
        role, _ = _role_of(template, "connector-sync-retry")
        invokes = [
            json.dumps(st["Resource"])
            for st in _statements_for(template, role)
            if "lambda:InvokeFunction" in _actions(st)
        ]
        assert any("connector-sync-retry" in r for r in invokes), invokes

    def test_the_api_may_write_the_run_row(self, template):
        # start_run is a conditional PutItem of RUN#retry on the sync job table.
        role, _ = TestSyncLiveView()._api(template)
        puts = [
            json.dumps(st["Resource"])
            for st in _statements_for(template, role)
            if "dynamodb:PutItem" in _actions(st)
        ]
        assert any("SyncJobTable" in r or "sync" in r.lower() for r in puts), puts


# ---------------------------------------------------------------------------
# Per-connector role boundary
# ---------------------------------------------------------------------------

_CONNECTOR_IAM_ACTIONS = {
    "iam:CreateRole",
    "iam:PutRolePermissionsBoundary",
    "iam:PutRolePolicy",
    "iam:AttachRolePolicy",
    "iam:DeleteRole",
    "iam:DeleteRolePolicy",
    "iam:GetRole",
    "iam:TagRole",
    "iam:ListRolePolicies",
    "iam:PassRole",
}
_LAMBDA_MUTATING = {
    "lambda:CreateFunction",
    "lambda:DeleteFunction",
    "lambda:UpdateFunctionCode",
    "lambda:UpdateFunctionConfiguration",
    "lambda:TagResource",
}


def _list(value):
    return value if isinstance(value, list) else [value]


def _all_statements(template):
    for policy in template.find_resources("AWS::IAM::Policy").values():
        yield from policy["Properties"]["PolicyDocument"]["Statement"]


def _connector_boundary(template):
    [(logical_id, policy)] = [
        (k, v)
        for k, v in template.find_resources("AWS::IAM::ManagedPolicy").items()
        if v["Properties"].get("ManagedPolicyName") == "ml2-dev-connector-role-boundary"
    ]
    return logical_id, policy["Properties"]["PolicyDocument"]


def _iam_glob(pattern: str):
    import re

    return re.compile(
        "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern) + r"\Z"
    )


class TestConnectorRoleBoundary:
    ROLE_PATTERN = "arn:aws:iam::123456789012:role/ml2-dev-connector-????????-role"

    def test_the_boundary_is_the_rendered_template(self, template):
        import json

        from constants import ConnectorService
        from repo_paths import REPO_ROOT

        _, document = _connector_boundary(template)
        expected = json.loads(
            (REPO_ROOT / ConnectorService.ROLE_BOUNDARY_TEMPLATE)
            .read_text()
            .replace("{{Account}}", "123456789012")
            .replace("{{Stem}}", "ml2-dev")
            .replace("{{EventBusName}}", "test-events")
        )["Statement"]
        actual = document["Statement"]
        assert [s["Sid"] for s in actual] == [s["Sid"] for s in expected]
        for got, want in zip(actual, expected, strict=True):
            assert _list(got["Action"]) == _list(want["Action"])
            assert got.get("Condition") == want.get("Condition")
            if "{{" not in json.dumps(want["Resource"]):  # token-valued ARNs differ in form
                assert _list(got["Resource"]) == _list(want["Resource"])

    def test_create_and_widen_require_the_boundary(self, template):
        boundary_id, _ = _connector_boundary(template)
        [create] = [
            s for s in _all_statements(template) if s.get("Sid") == "CreateBoundedConnectorRole"
        ]
        assert set(create["Action"]) == {
            "iam:CreateRole",
            "iam:PutRolePermissionsBoundary",
            "iam:PutRolePolicy",
        }
        assert create["Resource"] == self.ROLE_PATTERN
        assert create["Condition"] == {
            "StringEquals": {"iam:PermissionsBoundary": {"Ref": boundary_id}}
        }

    def test_no_role_write_or_boundary_removal_without_the_condition(self, template):
        widening = {"iam:CreateRole", "iam:PutRolePolicy", "iam:PutRolePermissionsBoundary"}
        for stmt in _all_statements(template):
            actions = set(_list(stmt["Action"]))
            assert "iam:DeleteRolePermissionsBoundary" not in actions
            if actions & widening and any("connector" in str(r) for r in _list(stmt["Resource"])):
                assert "iam:PermissionsBoundary" in str(stmt.get("Condition")), stmt

    def test_role_and_function_scopes_use_the_short_id_pattern(self, template):
        for stmt in _all_statements(template):
            actions = set(_list(stmt["Action"]))
            resources = [r for r in _list(stmt["Resource"]) if isinstance(r, str)]
            if actions & (_CONNECTOR_IAM_ACTIONS - {"iam:PassRole"}) or (
                "iam:PassRole" in actions
                and any("connector" in r for r in resources)
                and "lambda.amazonaws.com" in str(stmt.get("Condition"))
            ):
                connector_roles = [r for r in resources if "-connector-" in r]
                for r in connector_roles:
                    assert r == self.ROLE_PATTERN, stmt
            if actions & _LAMBDA_MUTATING:
                for r in resources:
                    if ":function:ml2-dev-connector" in r:
                        assert r.endswith(
                            ("ml2-dev-connector-????????-ingest", "ml2-dev-connector-????????-poll")
                        ), stmt

    def test_no_cdk_role_or_function_falls_inside_a_connectors_api_pattern(self, template):
        """A CDK name that matched would let the API step around the boundary."""
        role_patterns, function_patterns = set(), set()
        for stmt in _all_statements(template):
            if stmt.get("Effect", "Allow") != "Allow":
                continue
            actions = set(_list(stmt["Action"]))
            for r in (r for r in _list(stmt["Resource"]) if isinstance(r, str)):
                # Role-mutating actions; PassRole to the CDK scheduler role is a
                # different grant (to scheduler.amazonaws.com) and changes no role.
                if (
                    actions & (_CONNECTOR_IAM_ACTIONS - {"iam:PassRole"})
                    and ":role/ml2-dev-connector" in r
                ):
                    role_patterns.add(r.split(":role/", 1)[1])
                if actions & _LAMBDA_MUTATING and ":function:ml2-dev-connector" in r:
                    function_patterns.add(r.split(":function:", 1)[1])
        assert role_patterns == {"ml2-dev-connector-????????-role"}
        # A poll connector's worker (a live-source type) is ``…-????????-poll``.
        assert function_patterns == {
            "ml2-dev-connector-????????-ingest",
            "ml2-dev-connector-????????-poll",
        }
        role_names = [
            r["Properties"]["RoleName"]
            for r in template.find_resources("AWS::IAM::Role").values()
            if isinstance(r["Properties"].get("RoleName"), str)
        ]
        function_names = [
            f["Properties"]["FunctionName"]
            for f in template.find_resources("AWS::Lambda::Function").values()
            if isinstance(f["Properties"].get("FunctionName"), str)
        ]
        assert any("connector-sync" in n for n in role_names + function_names)
        for name in role_names:
            assert not any(_iam_glob(p).match(name) for p in role_patterns), name
        for name in function_names:
            assert not any(_iam_glob(p).match(name) for p in function_patterns), name

    def test_the_api_and_the_provisioning_worker_receive_the_boundary_arn(self, template):
        boundary_id, _ = _connector_boundary(template)
        carrying = {
            f["Properties"]["FunctionName"]
            for f in template.find_resources("AWS::Lambda::Function").values()
            if f["Properties"]
            .get("Environment", {})
            .get("Variables", {})
            .get("CONNECTOR_ROLE_BOUNDARY_ARN")
            == {"Ref": boundary_id}
        }
        assert any(n.endswith("connector-provisioning") for n in carrying), carrying
        assert len(carrying) >= 2, carrying

    def test_the_seed_reruns_to_give_the_managed_connector_the_boundary(self, template):
        (seed,) = [
            r
            for r in template.to_json()["Resources"].values()
            if "ProvisioningWorkerArn" in r.get("Properties", {})
        ]
        assert seed["Properties"]["SeedRevision"] == "2"
