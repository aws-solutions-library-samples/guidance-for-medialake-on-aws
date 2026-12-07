"""Agents stack: the stream readers, queues, run archive and workers.

One module for the four checks the
plan names (stream readers, queues, run archive, task-callback rule) and the
Sid check, because they share one synthesised agents stack.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from tests._consumer_routes import consumer_template

from .test_agents_service_hardening import PREFIX
from .test_agents_service_hardening import template as _stack_template

ENV = "dev"


@pytest.fixture(scope="module")
def template() -> Template:
    return consumer_template(_stack_template.__wrapped__())


def _mappings(template: Template) -> list[dict]:
    return [
        r["Properties"] for r in template.find_resources("AWS::Lambda::EventSourceMapping").values()
    ]


def _fn_logical_id(template: Template, function_name: str) -> str:
    (lid,) = [
        lid
        for lid, r in template.find_resources("AWS::Lambda::Function").items()
        if r["Properties"].get("FunctionName") == f"{PREFIX}-{ENV}-{function_name}"
    ]
    return lid


def _role_statements(template: Template, function_name: str) -> list[dict]:
    fn = template.find_resources("AWS::Lambda::Function")[_fn_logical_id(template, function_name)]
    role = fn["Properties"]["Role"]["Fn::GetAtt"][0]
    return [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        if {"Ref": role} in p["Properties"].get("Roles", [])
        for s in p["Properties"]["PolicyDocument"]["Statement"]
    ]


def _actions(stmt: dict) -> list[str]:
    a = stmt["Action"]
    return a if isinstance(a, list) else [a]


# ---------------------------------------------------------------------------
# test_agents_stream_readers
# ---------------------------------------------------------------------------


class TestStreamReaders:
    def test_exactly_two_readers_on_the_agents_stream(self, template) -> None:
        stream = [m for m in _mappings(template) if "StreamArn" in json.dumps(m["EventSourceArn"])]
        functions = sorted(json.dumps(m["FunctionName"]) for m in stream)
        assert len(stream) == 2, functions
        assert any("IndexAgents" in f or "Index" in f for f in functions)
        assert any("StreamDispatcher" in f for f in functions)

    def test_the_dispatcher_filters_outbox_inserts_and_ttl_removes(self, template) -> None:
        (mapping,) = [
            m for m in _mappings(template) if "StreamDispatcher" in json.dumps(m["FunctionName"])
        ]
        patterns = [json.loads(f["Pattern"]) for f in mapping["FilterCriteria"]["Filters"]]
        assert {
            "eventName": ["INSERT"],
            "dynamodb": {"NewImage": {"record_type": {"S": ["fabric_outbox"]}}},
        } in patterns
        assert {
            "eventName": ["REMOVE"],
            "userIdentity": {"principalId": ["dynamodb.amazonaws.com"]},
        } in patterns
        assert mapping["BatchSize"] == 100
        assert mapping["MaximumRetryAttempts"] == 3
        assert mapping["BisectBatchOnFunctionError"] is True
        assert mapping["ParallelizationFactor"] == 1
        assert mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
        assert "OnFailure" in mapping["DestinationConfig"]

    def test_the_dispatcher_reads_no_table(self, template) -> None:
        table_reads = {
            "dynamodb:GetItem",
            "dynamodb:BatchGetItem",
            "dynamodb:Query",
            "dynamodb:Scan",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
            "dynamodb:DeleteItem",
        }
        for stmt in _role_statements(template, "agents-stream-dispatcher"):
            # The stream read actions (GetRecords, GetShardIterator, ...) are expected.
            assert not table_reads & set(_actions(stmt)), stmt


# ---------------------------------------------------------------------------
# test_agents_queues
# ---------------------------------------------------------------------------

QUEUES = (
    "agents-outbox-relay",
    "agents-cost-fact-archiver-in",
    "agents-run-archiver",
    "agents-deprovision-final-pass",
    "agents-resume",
)


class TestQueues:
    def _queues(self, template) -> dict[str, dict]:
        return {
            r["Properties"]["QueueName"]: r["Properties"]
            for r in template.find_resources("AWS::SQS::Queue").values()
            if isinstance(r["Properties"].get("QueueName"), str)
        }

    def test_each_consumer_queue_exists_encrypted_with_a_dlq(self, template) -> None:
        queues = self._queues(template)
        for name in QUEUES:
            props = queues[f"{PREFIX}-{ENV}-{name}"]
            assert props["SqsManagedSseEnabled"] is True
            assert props["RedrivePolicy"]["maxReceiveCount"] == 4
            assert props["MessageRetentionPeriod"] == 14 * 24 * 3600
            assert f"{PREFIX}-{ENV}-{name}-dlq" in queues

    def test_visibility_is_six_times_the_consumer_timeout(self, template) -> None:
        queues = self._queues(template)
        assert queues[f"{PREFIX}-{ENV}-agents-outbox-relay"]["VisibilityTimeout"] == 6 * 300
        assert (
            queues[f"{PREFIX}-{ENV}-agents-deprovision-final-pass"]["VisibilityTimeout"] == 6 * 900
        )

    def test_each_consumer_filters_its_queue(self, template) -> None:
        by_fn = {json.dumps(m["FunctionName"]): m for m in _mappings(template)}

        def mapping(needle):
            (m,) = [v for k, v in by_fn.items() if needle in k]
            return m

        cost = json.dumps(mapping("CostFactArchiver")["FilterCriteria"])
        assert "CostFact" in cost
        runs = json.dumps(mapping("RunArchiver")["FilterCriteria"])
        assert "META" in runs and "tombstone" in runs and "fabric_run" in runs
        final = json.dumps(mapping("TenantDeprovision")["FilterCriteria"])
        assert "ERASED#" in final
        archiver = mapping("RunArchiver")
        assert archiver["BatchSize"] == 25
        assert archiver["MaximumBatchingWindowInSeconds"] == 5
        assert archiver["ScalingConfig"] == {"MaximumConcurrency": 2}
        for needle in (
            "CostFactArchiver",
            "RunArchiver",
            "TenantDeprovision",
            "OutboxRelay",
            "ResumeWorker",
        ):
            assert mapping(needle)["FunctionResponseTypes"] == ["ReportBatchItemFailures"], needle

    def test_the_api_dispatches_resumes(self, template) -> None:
        (api,) = [
            r["Properties"]
            for r in template.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("FunctionName") == f"{PREFIX}-{ENV}-agents-api"
        ]
        assert "AGENTS_RESUME_QUEUE_URL" in api["Environment"]["Variables"]


# ---------------------------------------------------------------------------
# test_run_archive
# ---------------------------------------------------------------------------


class TestRunArchive:
    """Decided 2026-11-07 (A): one cold copy. Runs reach main's invocation export as
    they run, so there is no run archive table and no purge; the run archiver only
    tombstones an expired run and deletes its run-store prefix."""

    def test_there_is_no_run_archive_tier(self, template) -> None:
        namespaces = {
            r["Properties"]["Namespace"]
            for r in template.find_resources("AWS::S3Tables::Namespace").values()
        }
        assert f"{PREFIX}_{ENV}_agents_runs" not in namespaces
        assert {f"{PREFIX}_{ENV}_agents_cost", f"{PREFIX}_{ENV}_agents_invocations"} <= namespaces
        names = json.dumps(
            [
                r["Properties"].get("FunctionName")
                for r in template.find_resources("AWS::Lambda::Function").values()
            ]
        )
        assert "agents-run-archive-purge" not in names

    def test_the_run_archiver_holds_no_cold_writer_grant(self, template) -> None:
        for stmt in _role_statements(template, "agents-run-archiver"):
            assert not any(
                a.startswith(("athena:", "s3tables:", "glue:")) for a in _actions(stmt)
            ), stmt

    def test_the_deprovision_subscriber_erases_the_invocation_export(self, template) -> None:
        (fn,) = [
            r["Properties"]
            for r in template.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("FunctionName") == f"{PREFIX}-{ENV}-agents-tenant-deprovision"
        ]
        env = fn["Environment"]["Variables"]
        assert "INVOCATIONS_COLD_WORKGROUP" in env and "COST_COLD_WORKGROUP" in env
        assert not [k for k in env if k.startswith("RUN_COLD_")]

    def test_only_the_archiver_and_the_subscriber_delete_run_store_objects(self, template) -> None:
        holders = set()
        for name in (
            "agents-run-archiver",
            "agents-tenant-deprovision",
            "agents-stream-dispatcher",
            "agents-outbox-relay",
            "agents-cost-fact-archiver",
        ):
            for stmt in _role_statements(template, name):
                if "s3:DeleteObject" in _actions(stmt):
                    holders.add(name)
                    assert json.dumps(stmt["Resource"]).endswith(
                        '/runs/*"]}'
                    ) or "/runs/*" in json.dumps(stmt["Resource"])
        # The run archiver deletes its run's prefix; the subscriber the tenant's.
        assert holders == {"agents-run-archiver", "agents-tenant-deprovision"}


# ---------------------------------------------------------------------------
# test_agents_task_callback_rule
# ---------------------------------------------------------------------------


class TestTaskCallbackRule:
    def test_the_rule_matches_agent_task_completed(self, template) -> None:
        cb = _fn_logical_id(template, "agents-task-callback")
        (rule,) = [
            r["Properties"]
            for r in template.find_resources("AWS::Events::Rule").values()
            if cb in json.dumps(r["Properties"].get("Targets", []))
        ]
        assert rule["EventPattern"] == {
            "source": ["media-lake.agents"],
            "detail-type": ["AgentTaskCompleted"],
        }

    def test_the_worker_reads_the_run_row_only(self, template) -> None:
        stmts = _role_statements(template, "agents-task-callback")
        dynamo = {a for s in stmts for a in _actions(s) if a.startswith("dynamodb:")}
        assert dynamo == {"dynamodb:GetItem"}
        states = {a for s in stmts for a in _actions(s) if a.startswith("states:")}
        assert states == {"states:SendTaskSuccess", "states:SendTaskFailure"}


def test_the_subscriber_policy_sids_are_unique_and_cover_both_namespaces(template) -> None:
    fn = template.find_resources("AWS::Lambda::Function")[
        _fn_logical_id(template, "agents-tenant-deprovision")
    ]
    role = fn["Properties"]["Role"]["Fn::GetAtt"][0]
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": role} not in policy["Properties"].get("Roles", []):
            continue
        sids = [
            s.get("Sid")
            for s in policy["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid")
        ]
        assert len(sids) == len(set(sids)), sids
        assert f"MergeIntoOwnNamespaceOnly{PREFIX.title()}DevAgentsInvocations" in sids
        assert f"MergeIntoOwnNamespaceOnly{PREFIX.title()}DevAgentsCost" in sids


def test_the_relay_may_put_only_server_activity_rows(agents_template) -> None:
    """Gap 2: the outbox relay projects a server's activity; it may
    PutItem only into a TENANT#*#SERVERACTIVITY#* partition."""
    import json as _json

    statements = [
        s
        for p in agents_template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
        if s.get("Sid") == "ProjectServerActivity"
    ]
    (st,) = statements
    assert st["Action"] == "dynamodb:PutItem"
    cond = st["Condition"]["ForAllValues:StringLike"]["dynamodb:LeadingKeys"]
    assert _json.dumps(cond) == '["TENANT#*#SERVERACTIVITY#*"]'


# ---------------------------------------------------------------------------
# The resume worker resumes a run on its pinned runtime
# ---------------------------------------------------------------------------


class TestResumeWorkerPinnedRuntime:
    def test_it_reads_the_run_and_nothing_else(self, template) -> None:
        stmts = _role_statements(template, "agents-resume-worker")
        reads = [s for s in stmts if any(a.startswith("dynamodb:") for a in _actions(s))]
        actions = {a for s in reads for a in _actions(s)}
        # The run's base row and the run index: no writes, no scans.
        assert actions == {"dynamodb:GetItem", "dynamodb:Query"}
        resources = json.dumps([s["Resource"] for s in reads])
        assert "/index/" in resources

    def test_it_may_invoke_both_task_runtimes(self, template) -> None:
        stmts = _role_statements(template, "agents-resume-worker")
        invokes = [s for s in stmts if "bedrock-agentcore:InvokeAgentRuntime" in _actions(s)]
        targets = json.dumps([s["Resource"] for s in invokes])
        assert "WorkflowRuntime" in targets and "LangGraph" in targets
