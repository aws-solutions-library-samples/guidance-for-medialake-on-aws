"""Batch settlement: the pure domain, the repository ledger, the consumer, the contract.

The property under test is "exactly one BatchSettled, after the last run, with
every member's outcome and what the runs produced" — under at-least-once event
delivery, out-of-order arrival, starts that failed, and a produced-asset ingest
that lands a little after the run does.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import pytest
from domain.batch_settlement import (
    BATCH_KIND_RUN_GROUP,
    BatchState,
    MemberOutcome,
    build_batch_settled_detail,
    outcome_from_event,
    settlement_state,
)
from domain.run_group import RunGroup, RunGroupAssetStatus, RunGroupSubject
from jsonschema import Draft202012Validator
from moto import mock_aws
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

REGION = "us-east-1"
TABLE = "pipelines-table"
EXEC_TABLE = "executions-table"
TENANT = "tenant-a"
EVENTS = Path(__file__).resolve().parents[3] / "contracts" / "events"


# ---------------------------------------------------------------------------
# Pure domain
# ---------------------------------------------------------------------------


def _event(detail_type: str, run_group_id: str = "rg-1", execution_id: str = "exec-1") -> dict:
    return {
        "detail-type": detail_type,
        "source": "media-lake.pipelines",
        "time": "2026-11-01T10:00:00Z",
        "detail": {
            "tenant_id": TENANT,
            "pipeline_id": "pipe-1",
            "execution_id": execution_id,
            "run_group_id": run_group_id,
        },
    }


class TestOutcomeFromEvent:
    def test_terminal_run_group_events_parse(self):
        assert outcome_from_event(_event("ExecutionCompleted")) == (
            TENANT,
            "rg-1",
            "exec-1",
            MemberOutcome.SUCCEEDED,
        )
        assert outcome_from_event(_event("ExecutionFailed"))[3] is MemberOutcome.FAILED

    def test_other_events_and_non_group_runs_are_ignored(self):
        assert outcome_from_event(_event("ExecutionStarted")) is None
        assert outcome_from_event(_event("ExecutionCompleted", run_group_id="")) is None
        assert outcome_from_event({"detail-type": "ExecutionCompleted", "detail": "x"}) is None

    def test_settlement_state(self):
        assert settlement_state(["succeeded", "succeeded"]) is BatchState.SETTLED
        assert settlement_state(["succeeded", "failed"]) is BatchState.SETTLED_WITH_FAILURES
        assert settlement_state(["failed_start"]) is BatchState.SETTLED_WITH_FAILURES


def _members():
    return [
        {
            "ref": {"kind": "asset", "assetId": "a-1"},
            "ref_key": "ASSET#a-1",
            "asset_type": "video",
            "outcome": "succeeded",
            "execution_id": "exec-1",
            "error_class": None,
        },
        {
            "ref": {
                "kind": "asset_segment",
                "assetId": "a-2",
                "extent": {
                    "kind": "time_range",
                    "timeRange": {
                        "start_time": {"value": 0, "rate": 1000},
                        "duration": {"value": 5000, "rate": 1000},
                    },
                },
            },
            "ref_key": "SEGMENT#a-2#t0-5000",
            "asset_type": "video",
            "outcome": "failed",
            "execution_id": "exec-2",
            "error_class": "NodePermanentError",
        },
        {
            "ref": {"kind": "asset", "assetId": "a-3"},
            "ref_key": "ASSET#a-3",
            "asset_type": "video",
            "outcome": "failed_start",
            "execution_id": None,
            "error_class": "ConditionsNotSatisfied",
        },
    ]


def _detail():
    return build_batch_settled_detail(
        tenant_id=TENANT,
        batch_id="rg-1",
        kind=BATCH_KIND_RUN_GROUP,
        created_by="user-7",
        permissions_snapshot=["assets:read", "assets:download", "pipelines:trigger"],
        source={
            "pipeline_id": "pipe-1",
            "pipeline_name": "Social Reframe",
            "pipeline_version_id": "arn:v1",
            "environment_id": "production",
        },
        members=_members(),
        produced=[
            {
                "asset_id": "a-1",
                "representation_id": "rep-rf-1",
                "version_id": "01VER1",
                "kind": "representation",
                "purposes": ["proxy/reframe"],
                "execution_id": "exec-1",
                "subject_ref_key": "ASSET#a-1",
            }
        ],
        settled_at="2026-11-08T10:05:00+00:00",
        trigger_form_values={"aspect_ratios": ["9x16"]},
    )


class TestBuildDetail:
    def test_counts_state_and_envelope(self):
        detail = _detail()
        assert detail["state"] == "settled_with_failures"
        assert detail["counts"] == {"total": 3, "succeeded": 1, "failed": 1, "failed_start": 1}
        env = detail["envelope"]
        assert env["schema"] == "trigger-output/3"
        assert env["origin"]["kind"] == "batch"
        assert env["origin"]["triggeredBy"] == "user-7"
        assert [s["assetId"] for s in env["subjects"]] == ["a-1", "a-2", "a-3"]
        assert env["subjects"][1]["kind"] == "asset_segment"
        assert env["params"]["batch"]["batch_id"] == "rg-1"
        assert env["params"]["batch"]["produced"][0]["representation_id"] == "rep-rf-1"
        assert env["params"]["batch"]["trigger_form_values"] == {"aspect_ratios": ["9x16"]}
        # The node-visible copy: request-download asserts exactly this on the creator's behalf.
        assert env["params"]["batch"]["permissions_snapshot"] == [
            "assets:read",
            "assets:download",
            "pipelines:trigger",
        ]
        assert detail["initiator_user_id"] == "user-7"
        assert detail["permissions_snapshot"] == [
            "assets:read",
            "assets:download",
            "pipelines:trigger",
        ]

    def test_conforms_to_the_contract(self):
        resources = []
        for path in EVENTS.glob("*.schema.json"):
            contents = json.loads(path.read_text())
            resources.append(
                (contents["$id"], Resource(contents=contents, specification=DRAFT202012))
            )
        schema = json.loads((EVENTS / "batch-settled.schema.json").read_text())
        validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
        event = {
            "source": "media-lake.pipelines",
            "detail-type": "BatchSettled",
            "detail": _detail(),
        }
        validator.validate(json.loads(json.dumps(event)))
        fixture = json.loads((EVENTS / "fixtures" / "batch-settled.valid.json").read_text())
        validator.validate(fixture)

    def test_the_trigger_worker_gate_accepts_the_envelope(self):
        from shared_utilities.trigger_envelope import parse_envelope, subject_ids

        env = _detail()["envelope"]
        parse_envelope(env)
        assert subject_ids(env) == ["a-1", "a-2", "a-3"]


# ---------------------------------------------------------------------------
# Repository + consumer (moto)
# ---------------------------------------------------------------------------


def _create_tables():
    ddb = boto3.resource("dynamodb", region_name=REGION)
    for name in (TABLE, EXEC_TABLE):
        ddb.create_table(
            TableName=name,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )


def _group(run_group_id: str = "rg-1", n: int = 3) -> RunGroup:
    return RunGroup(
        run_group_id=run_group_id,
        tenant_id=TENANT,
        pipeline_id="pipe-1",
        pipeline_name="Social Reframe",
        pipeline_version_id="arn:v1",
        environment_id="production",
        trigger_form_values={"aspect_ratios": ["9x16"]},
        subjects=[
            RunGroupSubject(
                ref={"kind": "asset", "assetId": f"a-{i}"},
                ref_key=f"ASSET#a-{i}",
                asset_type="video",
            )
            for i in range(1, n + 1)
        ],
        created_by="user-7",
        created_at="2026-11-01T10:00:00+00:00",
        permissions_snapshot=["assets:download"],
    )


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("PIPELINES_TABLE_NAME", TABLE)
    monkeypatch.setenv("EXECUTIONS_TABLE", EXEC_TABLE)
    monkeypatch.setenv("BATCH_SETTLEMENT_GRACE_SECONDS", "0")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    with mock_aws():
        _create_tables()
        import infra.run_group_repository as rgr

        rgr._dynamodb = boto3.resource("dynamodb", region_name=REGION)
        sys.modules.pop("handler", None)
        workers = (
            Path(__file__).resolve().parents[3] / "backend/src/pipelines/workers/batch_settlement"
        )
        sys.path.insert(0, str(workers))
        import importlib

        import handler as mod  # noqa: PLC0415

        importlib.reload(mod)
        mod._run_groups = None
        mod._executions = None
        mod.PRODUCED_GRACE_SECONDS = 0
        mod._sleep = lambda _seconds: None
        published: list = []
        monkeypatch.setattr(mod, "publish_event", lambda ev: published.append(ev))
        repo = rgr.RunGroupRepository(TABLE)
        yield {"mod": mod, "repo": repo, "published": published}
        sys.path.remove(str(workers))
        sys.modules.pop("handler", None)


def _start(repo, rg_id: str, i: int, execution_id: str) -> None:
    repo.transition_subject(
        TENANT,
        rg_id,
        f"ASSET#a-{i}",
        to_status=RunGroupAssetStatus.STARTED,
        execution_id=execution_id,
    )


def _record(mod, detail_type: str, execution_id: str, rg_id: str = "rg-1") -> dict:
    return {
        "messageId": f"m-{execution_id}-{detail_type}",
        "body": json.dumps(_event(detail_type, rg_id, execution_id)),
    }


class TestRepositoryLedger:
    def test_create_writes_the_open_index_and_snapshot(self, env):
        repo = env["repo"]
        repo.create(_group())
        stored = repo.get(TENANT, "rg-1")
        assert stored.permissions_snapshot == ["assets:download"]
        assert stored.terminal_count == 0 and not stored.is_settled
        assert repo.list_open() == [(TENANT, "rg-1")]

    def test_outcome_is_recorded_once_per_member(self, env):
        repo = env["repo"]
        repo.create(_group())
        _start(repo, "rg-1", 1, "exec-1")
        assert repo.record_outcome(TENANT, "rg-1", execution_id="exec-1", outcome="succeeded") == 1
        # Redelivery: no second count.
        assert (
            repo.record_outcome(TENANT, "rg-1", execution_id="exec-1", outcome="succeeded") is None
        )
        # Unknown execution: dropped, not counted.
        assert (
            repo.record_outcome(TENANT, "rg-1", execution_id="exec-zzz", outcome="failed") is None
        )
        assert repo.get(TENANT, "rg-1").terminal_count == 1
        assert repo.get(TENANT, "rg-1").subjects[0].outcome == "succeeded"

    def test_settlement_is_claimed_once_and_closes_the_index(self, env):
        repo = env["repo"]
        repo.create(_group())
        assert repo.claim_settlement(TENANT, "rg-1", state="settled") is True
        assert repo.claim_settlement(TENANT, "rg-1", state="settled") is False
        assert repo.get(TENANT, "rg-1").is_settled
        assert repo.list_open() == []

    def test_retrying_a_failed_start_hands_its_outcome_back(self, env):
        """Settlement counted the member as failed_start; the retry's real run must count."""
        repo = env["repo"]
        repo.create(_group(n=2))
        _start(repo, "rg-1", 1, "exec-1")
        repo.transition_subject(
            TENANT, "rg-1", "ASSET#a-2", to_status=RunGroupAssetStatus.FAILED_START, error_class="X"
        )
        assert repo.record_outcome(TENANT, "rg-1", ref_key="ASSET#a-2", outcome="failed_start") == 1
        assert repo.reset_failed_to_pending(TENANT, "rg-1") == ["ASSET#a-2"]
        stored = repo.get(TENANT, "rg-1")
        assert stored.terminal_count == 0
        assert stored.subject("ASSET#a-2").outcome is None
        # The retried member can now report a real outcome, once.
        _start(repo, "rg-1", 2, "exec-2")
        assert repo.record_outcome(TENANT, "rg-1", execution_id="exec-2", outcome="succeeded") == 1

    def test_a_settled_group_keeps_its_outcomes_on_retry(self, env):
        repo = env["repo"]
        repo.create(_group(n=1))
        repo.transition_subject(
            TENANT, "rg-1", "ASSET#a-1", to_status=RunGroupAssetStatus.FAILED_START, error_class="X"
        )
        repo.record_outcome(TENANT, "rg-1", ref_key="ASSET#a-1", outcome="failed_start")
        assert repo.claim_settlement(TENANT, "rg-1", state="settled_with_failures")
        repo.reset_failed_to_pending(TENANT, "rg-1")
        assert repo.get(TENANT, "rg-1").subject("ASSET#a-1").outcome == "failed_start"
        assert repo.get(TENANT, "rg-1").terminal_count == 1


class TestConsumer:
    def test_publishes_once_after_the_last_run_with_outcomes_and_produced(self, env):
        mod, repo, published = env["mod"], env["repo"], env["published"]
        repo.create(_group())
        for i in (1, 2, 3):
            _start(repo, "rg-1", i, f"exec-{i}")
        # What exec-1 produced, as the produced-asset ingest would have merged it.
        from domain.produced_ref import ProducedAssetRef, ProducedKind
        from infra.repositories import ExecutionRepository

        execs = ExecutionRepository(EXEC_TABLE)
        execs._table.put_item(
            Item={
                "PK": execs._pk(TENANT),
                "SK": execs._exec_sk("exec-1"),
                "execution_id": "exec-1",
                "pipeline_id": "pipe-1",
                "tenant_id": TENANT,
                "status": "succeeded",
                "produced_assets": [
                    ProducedAssetRef(
                        asset_id="a-1",
                        kind=ProducedKind.REPRESENTATION,
                        representation_id="rep-rf-1",
                        version_id="01VER1",
                        purposes=["proxy/reframe"],
                    ).model_dump(exclude_none=True)
                ],
            }
        )

        # Out of order and with a duplicate: 2 fails, 1 succeeds (twice), 3 succeeds.
        records = [
            _record(mod, "ExecutionFailed", "exec-2"),
            _record(mod, "ExecutionCompleted", "exec-1"),
            _record(mod, "ExecutionCompleted", "exec-1"),
        ]
        result = mod.process_records(records)
        assert result["settled"] == 0 and result["batchItemFailures"] == []
        assert published == []

        result = mod.process_records([_record(mod, "ExecutionCompleted", "exec-3")])
        assert result["settled"] == 1
        assert len(published) == 1
        event = published[0]
        assert event.detail_type == "BatchSettled"
        assert event.batch_id == "rg-1" and event.kind == "run_group"
        assert event.state == "settled_with_failures"
        assert event.counts == {"total": 3, "succeeded": 2, "failed": 1, "failed_start": 0}
        assert {m["ref_key"]: m["outcome"] for m in event.members} == {
            "ASSET#a-1": "succeeded",
            "ASSET#a-2": "failed",
            "ASSET#a-3": "succeeded",
        }
        assert event.produced == [
            {
                "asset_id": "a-1",
                "representation_id": "rep-rf-1",
                "version_id": "01VER1",
                "kind": "representation",
                "purposes": ["proxy/reframe"],
                "execution_id": "exec-1",
                "subject_ref_key": "ASSET#a-1",
            }
        ]
        assert event.permissions_snapshot == ["assets:download"]
        assert event.initiator_user_id == "user-7"
        assert event.envelope["origin"]["kind"] == "batch"

        # A late redelivery after settlement publishes nothing more.
        mod.process_records([_record(mod, "ExecutionCompleted", "exec-3")])
        assert len(published) == 1
        assert repo.list_open() == []

    def test_failed_starts_count_as_terminal(self, env):
        mod, repo, published = env["mod"], env["repo"], env["published"]
        repo.create(_group(n=2))
        _start(repo, "rg-1", 1, "exec-1")
        repo.transition_subject(
            TENANT,
            "rg-1",
            "ASSET#a-2",
            to_status=RunGroupAssetStatus.FAILED_START,
            error_class="ConditionsNotSatisfied",
        )
        mod.process_records([_record(mod, "ExecutionCompleted", "exec-1")])
        assert len(published) == 1
        assert published[0].counts == {"total": 2, "succeeded": 1, "failed": 0, "failed_start": 1}
        member = [m for m in published[0].members if m["ref_key"] == "ASSET#a-2"][0]
        assert (
            member["outcome"] == "failed_start"
            and member["error_class"] == "ConditionsNotSatisfied"
        )

    def test_grace_period_is_waited_in_process_then_settles(self, env):
        """Produced assets land a little after the run; the settling delivery waits for them
        rather than bouncing through SQS (whose visibility must exceed the Lambda timeout)."""
        mod, repo, published = env["mod"], env["repo"], env["published"]
        waited: list[float] = []
        mod._sleep = waited.append
        mod.PRODUCED_GRACE_SECONDS = 10**9
        repo.create(_group(n=1))
        _start(repo, "rg-1", 1, "exec-1")
        result = mod.process_records([_record(mod, "ExecutionCompleted", "exec-1")])
        assert result["settled"] == 1 and result["batchItemFailures"] == []
        assert len(published) == 1
        # Capped: one bounded wait, never the configured eternity.
        assert waited == [mod.MAX_GRACE_WAIT_SECONDS]

    def test_no_wait_once_the_grace_has_passed(self, env):
        mod, repo, _ = env["mod"], env["repo"], env["published"]
        waited: list[float] = []
        mod._sleep = waited.append
        mod.PRODUCED_GRACE_SECONDS = 20  # the event in _record is days old
        repo.create(_group(n=1))
        _start(repo, "rg-1", 1, "exec-1")
        mod.process_records([_record(mod, "ExecutionCompleted", "exec-1")])
        assert waited == []

    def test_sweep_settles_a_group_whose_every_start_failed(self, env):
        mod, repo, published = env["mod"], env["repo"], env["published"]
        repo.create(_group(n=2))
        for i in (1, 2):
            repo.transition_subject(
                TENANT,
                "rg-1",
                f"ASSET#a-{i}",
                to_status=RunGroupAssetStatus.FAILED_START,
                error_class="StartFailed",
            )
        mod.SWEEP_MIN_AGE_SECONDS = 0
        result = mod.sweep_open_batches()
        assert result == {"examined": 1, "settled": 1}
        assert published[0].state == "settled_with_failures"
        assert published[0].counts["failed_start"] == 2
        assert mod.sweep_open_batches() == {"examined": 0, "settled": 0}

    def test_sweep_leaves_young_and_unfinished_groups_alone(self, env):
        mod, repo, published = env["mod"], env["repo"], env["published"]
        repo.create(_group(n=2))
        _start(repo, "rg-1", 1, "exec-1")
        mod.SWEEP_MIN_AGE_SECONDS = 0
        assert mod.sweep_open_batches() == {"examined": 1, "settled": 0}
        assert published == []
        mod.SWEEP_MIN_AGE_SECONDS = 10**9  # created "now" relative to a huge min age
        assert mod.sweep_open_batches() == {"examined": 0, "settled": 0}

    def test_non_group_runs_are_ignored(self, env):
        mod = env["mod"]
        result = mod.process_records([_record(mod, "ExecutionCompleted", "exec-x", rg_id="")])
        assert result == {"settled": 0, "batchItemFailures": []}
