"""Workers: usage ingest, aggregate idempotency, bindings projection, purge
and the outbox publisher."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from infra.executions_repository import ExecutionsRepository
from infra.repositories import PromptRepository

from prompts.workers.bindings_projection.logic import bindings_from_event
from prompts.workers.usage_aggregate.logic import execution_to_delta
from prompts.workers.usage_ingest.logic import normalize_event, normalize_source

from ._harness import TEST_TENANT_ID, TEST_USER_ID, make_service, text_content


def _model_invoked(**detail):
    base = {
        "tenantId": TEST_TENANT_ID,
        "invocationId": "inv-1",
        "promptId": "p-1",
        "promptVersion": "1.2.0",
        "executionSource": "pipeline",
        "usage": {"inputTokens": 10, "outputTokens": 5},
        "latencyMs": 300,
        "status": "success",
        "timestamp": "2026-01-15T11:00:00Z",
        "callerContext": {"executionId": "run-1", "nodeId": "n-1", "pipelineId": "pl-1"},
        "compiledPrompt": {"messages": []},
        "variables": {"topic": {"assetId": "a"}},
        "contentDigest": "abc",
    }
    base.update(detail)
    return {"source": "media-lake.models", "detail-type": "ModelInvoked", "detail": base}


class TestIngest:
    def test_model_invoked_is_normalised(self):
        rec = normalize_event(_model_invoked())
        assert rec["execution_id"] == "inv-1" and rec["source"] == "pipeline"
        assert rec["prompt_version"] == "1.2.0" and rec["pipeline_execution_id"] == "run-1"
        assert rec["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        assert rec["variables"] == {"topic": {"assetId": "a"}} and rec["content_digest"] == "abc"

    @pytest.mark.parametrize(
        ("raw", "ctx", "expected"),
        [
            ("test", {}, "test"),
            ("chat", {}, "chat"),
            ("AGENT", {}, "agent"),
            ("ai_model_service", {}, "models_service"),
            (None, {"callerContext": {"executionId": "r"}}, "pipeline"),
            (None, {}, "models_service"),
        ],
    )
    def test_source_is_always_in_the_enum(self, raw, ctx, expected):
        assert normalize_source(raw, caller_context=ctx) == expected

    def test_unrelated_events_are_skipped(self):
        assert (
            normalize_event({"source": "media-lake.pipelines", "detail": {"prompt_id": "p"}})
            is None
        )
        assert normalize_event(_model_invoked(promptId=None)) is None


class TestAggregate:
    def test_delta_and_test_exclusion(self):
        item = {
            "SK": "EXEC#t#x",
            "tenant_id": "t",
            "prompt_id": "p",
            "executed_at": "2026-01-15T11:00:00Z",
            "prompt_version": "1.0.0",
            "source": "pipeline",
            "status": "failed",
            "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
            "latency_ms": 9,
        }
        tenant, prompt, day, deltas = execution_to_delta(item)
        assert (day, deltas["version"], deltas["failure"], deltas["total_tokens"]) == (
            "2026-01-15",
            "1.0.0",
            1,
            3,
        )
        assert execution_to_delta({**item, "source": "test"}) is None
        assert execution_to_delta({**item, "SK": "EXECID#x"}) is None

    def test_rollup_is_idempotent_per_execution(self, ddb_resource):
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        deltas = {
            "version": "1.0.0",
            "source": "pipeline",
            "success": 1,
            "total_tokens": 10,
            "prompt_tokens": 6,
            "completion_tokens": 4,
            "latency_ms": 5,
        }
        assert repo.apply_rollup("t", "p", "2026-01-15", deltas, execution_id="e1") is True
        assert repo.apply_rollup("t", "p", "2026-01-15", deltas, execution_id="e1") is False
        assert repo.apply_rollup("t", "p", "2026-01-15", deltas, execution_id="e2") is True
        usage = repo.get_usage("t", "p", period_days=36500)
        assert usage["summary"]["total_executions"] == 2 and usage["summary"]["total_tokens"] == 20


class TestExecutionsRepository:
    def _record(self, i, **over):
        base = {
            "tenant_id": "t",
            "prompt_id": "p",
            "execution_id": f"e{i}",
            "executed_at": f"2026-01-15T11:{i:02d}:00Z",
            "source": "pipeline",
            "compiled_prompt": {"messages": [{"role": "user", "parts": [{"text": "x"}]}]},
        }
        base.update(over)
        return base

    def test_point_read_through_the_pointer_row(self, ddb_resource):
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        for i in range(5):
            assert repo.put_execution(self._record(i))
        assert repo.put_execution(self._record(0)) is False
        got = repo.get_execution("t", "p", "e0")
        assert (
            got["execution_id"] == "e0" and got["compiled_prompt"]["messages"][0]["role"] == "user"
        )
        pointer = repo.table.get_item(Key={"PK": "TENANT#t#PROMPT#p", "SK": "EXECID#e0"})["Item"]
        assert pointer["record_sk"].startswith("EXEC#")

    def test_per_run_read_is_keyed_not_filtered(self, ddb_resource):
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        for i in range(30):
            repo.put_execution(
                self._record(i, pipeline_execution_id="run-old" if i == 0 else f"run-{i}")
            )
        items, _ = repo.list_executions("t", "p", page_size=5, pipeline_execution_id="run-old")
        assert [i["execution_id"] for i in items] == ["e0"]

    def test_payload_above_the_budget_is_offloaded(self, ddb_resource, monkeypatch):
        import infra.executions_repository as er

        stored = {}

        class FakeS3:
            def put_object(self, **kw):
                stored[kw["Key"]] = kw["Body"]

            def get_object(self, **kw):
                import io

                return {"Body": io.BytesIO(stored[kw["Key"]])}

        monkeypatch.setattr(er, "_s3", FakeS3())
        monkeypatch.setattr(er, "PAYLOAD_BUCKET", "payloads")
        monkeypatch.setattr(er, "PAYLOAD_INLINE_BUDGET", 100)
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        big = self._record(1, compiled_prompt={"text": "x" * 500})
        assert repo.put_execution(big)
        raw = repo.table.get_item(
            Key={"PK": "TENANT#t#PROMPT#p", "SK": "EXEC#2026-01-15T11:01:00Z#e1"}
        )["Item"]
        assert (
            raw["payload_ref"] == "s3://payloads/prompts/t/p/e1.json"
            and "compiled_prompt_json" not in raw
        )
        got = repo.get_execution("t", "p", "e1")
        assert got["compiled_prompt"] == {"text": "x" * 500}


class TestBindingsProjection:
    def test_event_parsing(self):
        event = {
            "detail-type": "PipelinePromptBindingsChanged",
            "detail": {
                "tenantId": "t",
                "pipelineId": "pl",
                "pipelineName": "Pipe",
                "bindings": [
                    {"nodeId": "n1", "promptRef": "my-prompt", "range": "^1"},
                    {"nodeId": "n2", "promptId": "P2", "label": "prod"},
                    {"bad": 1},
                ],
            },
        }
        tenant, pipeline, name, bindings = bindings_from_event(event)
        assert (tenant, pipeline, name) == ("t", "pl", "Pipe")
        assert bindings == [
            {
                "node_id": "n1",
                "prompt_ref": "my-prompt",
                "range": "^1",
                "label": None,
                "version": None,
            },
            {"node_id": "n2", "prompt_ref": "P2", "range": None, "label": "prod", "version": None},
        ]
        assert bindings_from_event({"detail-type": "Other", "detail": {}}) is None

    def test_projection_replaces_the_pipeline_rows(self, ddb_resource, monkeypatch):
        import sys

        # The worker runs with its own directory on the path (``from logic import …``).
        monkeypatch.syspath_prepend("src/prompts/workers/bindings_projection")
        sys.modules.pop("logic", None)
        from prompts.workers.bindings_projection.handler import project

        service = make_service(ddb_resource)
        pid = service.create_prompt(
            name="My Prompt",
            description="",
            tags=[],
            team_id=None,
            draft_content=text_content(),
            user_id=TEST_USER_ID,
        ).prompt_id
        repo = PromptRepository(
            "test-prompts-table", TEST_TENANT_ID, dynamodb_resource=ddb_resource
        )
        assert (
            project(
                repo,
                "pl",
                "Pipe",
                [
                    {"node_id": "n1", "prompt_ref": "my-prompt", "range": "^1"},
                    {"node_id": "n2", "prompt_ref": pid},
                ],
            )
            == 2
        )
        assert sorted(b.node_id for b in repo.list_bindings(pid)) == ["n1", "n2"]
        assert (
            project(repo, "pl", "Pipe", [{"node_id": "n2", "prompt_ref": pid, "version": "1.0.0"}])
            == 1
        )
        rows = repo.list_bindings(pid)
        assert [(b.node_id, b.version) for b in rows] == [("n2", "1.0.0")]
        assert project(repo, "pl", "Pipe", [{"node_id": "n9", "prompt_ref": "unknown-slug"}]) == 0


class TestPurge:
    def test_due_prompts_are_removed_with_markers_and_tombstone(self, ddb_resource):
        from prompts.workers.purge.handler import purge_tenant

        service = make_service(ddb_resource)
        pid = service.create_prompt(
            name="Old",
            description="",
            tags=[],
            team_id=None,
            draft_content=text_content(),
            user_id=TEST_USER_ID,
        ).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        keep = service.create_prompt(
            name="Keep",
            description="",
            tags=[],
            team_id=None,
            draft_content=text_content(),
            user_id=TEST_USER_ID,
        ).prompt_id
        service.archive_prompt(pid, TEST_USER_ID)
        service.archive_prompt(keep, TEST_USER_ID)
        repo = PromptRepository(
            "test-prompts-table", TEST_TENANT_ID, dynamodb_resource=ddb_resource
        )
        assert purge_tenant(repo) == 0
        later = datetime.now(UTC) + timedelta(days=91)
        assert purge_tenant(repo, now=later) == 2
        assert repo.get_meta(pid) is None and repo.get_version(pid, "1.0.0") is None
        assert repo.slug_exists("old") is False and repo.name_exists("Old") is False
        assert PromptRepository.list_tenants("test-prompts-table") == []
        # The name can be reused.
        service.create_prompt(
            name="Old",
            description="",
            tags=[],
            team_id=None,
            draft_content=None,
            user_id=TEST_USER_ID,
        )
        assert PromptRepository.list_tenants("test-prompts-table") == [TEST_TENANT_ID]
        tomb = repo.table.get_item(
            Key={"PK": f"TENANT#{TEST_TENANT_ID}", "SK": f"TOMBSTONE#prompt#{pid}"}
        ).get("Item")
        assert tomb is not None


class TestOutboxPublisher:
    def test_row_is_written_before_publish_and_cleared_after(self, ddb_resource, monkeypatch):
        from dataclasses import dataclass, field

        import infra.event_outbox as eo

        from shared_utilities import outbox

        ddb_resource.create_table(
            TableName="outbox",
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

        @dataclass
        class Ev:
            prompt_id: str = "p"
            tenant_id: str = "t"
            source: str = field(default="media-lake.prompts", init=False)
            detail_type: str = field(default="PromptArchived", init=False)

        seen = []
        monkeypatch.setattr(
            outbox,
            "publish_prepared",
            lambda events: (seen.extend(events), [False] * len(events))[1],
        )
        publisher = eo.OutboxPublisher(table_name="outbox")
        publisher._table = ddb_resource.Table("outbox")
        publisher.publish(Ev())
        assert len(seen) == 1
        rows = ddb_resource.Table("outbox").scan()["Items"]
        assert len(rows) == 1 and rows[0]["detail_type"] == "PromptArchived"  # left for the sweeper
        monkeypatch.setattr(outbox, "publish_prepared", lambda events: [True] * len(events))
        monkeypatch.setattr(outbox, "_table", lambda name: ddb_resource.Table(name))
        publisher.publish(Ev(prompt_id="q"))
        assert (
            len(ddb_resource.Table("outbox").scan()["Items"]) == 1
        )  # the accepted row was cleared

    def test_without_an_outbox_table_publishes_directly(self, monkeypatch):
        import infra.event_outbox as eo

        calls = []
        monkeypatch.setattr(eo, "publish_event", lambda e: calls.append(e))
        eo.OutboxPublisher(table_name="").publish({"x": 1})
        assert calls == [{"x": 1}]
