"""Execution Stream Dispatcher tests.

Covers the pinned fixture set — trigger INSERT, execution-processor
INSERT, test-action INSERT, trigger→processor MODIFY race, and test lifecycle
updates — plus state projection (queued status, taxonomies, root resolution),
image-diff event derivation, reconciler feedback prevention, and batch
coalescing.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.playback_state import (
    build_state_document,
    classify_insert_origin,
    derive_stream_events,
    is_reconciler_only_change,
    resolve_root,
)

TENANT = "tenant-a"
EXEC = "pipe-abc-0001"
STREAM_ID = "stream-evt-1"
APPROX = "2026-08-08T22:10:00Z"


def _trigger_row(**extra) -> dict:
    """The trigger worker's unconditional stamp (M3): identity + causation."""
    return {
        "PK": f"TENANT#{TENANT}",
        "SK": f"EXEC#{EXEC}",
        "type": "EXECUTION",
        "tenant_id": TENANT,
        "execution_id": EXEC,
        "pipeline_id": "pipe-abc",
        "correlation_id": "corr-1",
        "trigger_recorded_at": "2026-08-08T22:00:00.100Z",
        **extra,
    }


def _processor_row(**extra) -> dict:
    """The execution event processor's row: lifecycle fields present."""
    return {
        "PK": f"TENANT#{TENANT}",
        "SK": f"EXEC#{EXEC}",
        "type": "EXECUTION",
        "tenant_id": TENANT,
        "execution_id": EXEC,
        "pipeline_id": "pipe-abc",
        "pipeline_name": "ABC",
        "status": "running",
        "start_time": "2026-08-08T22:00:01Z",
        **extra,
    }


def _test_row(**extra) -> dict:
    """The deploy worker's test action writes rows directly (is_test)."""
    return {
        **_processor_row(),
        "execution_id": f"test_{EXEC}",
        "is_test": True,
        **extra,
    }


# ---------------------------------------------------------------------------
# INSERT classifier — the pinned fixture set
# ---------------------------------------------------------------------------


class TestInsertClassifier:
    def test_trigger_shaped_insert(self):
        assert classify_insert_origin(_trigger_row()) == "trigger_worker"

    def test_processor_shaped_insert(self):
        assert classify_insert_origin(_processor_row()) == "execution_event_processor"

    def test_test_action_shaped_insert(self):
        assert classify_insert_origin(_test_row()) == "deploy_test_action"

    def test_test_naming_alone_identifies_test_origin(self):
        row = _processor_row()
        row["execution_id"] = "test_deadbeef"
        assert classify_insert_origin(row) == "deploy_test_action"

    def test_combined_shape_defensive_branch(self):
        """Identity + status on one non-test INSERT: unreachable under current
        writers (the real race is INSERT then MODIFY) — classified as
        processor-shaped, never dropped."""
        row = {**_trigger_row(), "status": "running"}
        assert classify_insert_origin(row) == "execution_event_processor"


# ---------------------------------------------------------------------------
# State document
# ---------------------------------------------------------------------------


class TestStateDocument:
    def _build(self, item, **kw):
        return build_state_document(
            item,
            root_execution_id=kw.get("root", item.get("execution_id", "")),
            root_resolution_status=kw.get("resolution", "resolved"),
            projected_at="2026-08-08T22:10:01Z",
            projection_revision=42,
        )

    def test_trigger_stamped_row_projects_queued(self):
        """Projection-only status: the row exists, no runtime status yet."""
        doc = self._build(_trigger_row())
        assert doc["status"] == "queued"
        assert doc["status_category"] == "queued"
        assert doc["correlation_id"] == "corr-1"
        assert doc["trigger_recorded_at"] == "2026-08-08T22:00:00.100Z"

    def test_running_row_projects_active(self):
        doc = self._build(_processor_row())
        assert doc["status"] == "running"
        assert doc["status_category"] == "active"

    def test_error_category_uses_contract_error_classes(self):
        doc = self._build(
            _processor_row(status="failed", error_type="Lambda.TooManyRequestsException")
        )
        assert doc["status_category"] == "terminal_failure"
        assert doc["error_category"] == "throttled"

    def test_unrecognized_error_type_is_honest_null(self):
        doc = self._build(_processor_row(status="failed", error_type="SomethingNovel"))
        assert "error_category" not in doc  # omitted, never guessed

    def test_definition_source_draft_vs_published(self):
        assert self._build(_processor_row())["definition_source"] == "published"
        assert self._build(_processor_row(draft_id="d-1"))["definition_source"] == "draft"

    def test_absent_fields_omitted_never_nulled(self):
        doc = self._build(_trigger_row())
        assert "end_time" not in doc
        assert "error_type" not in doc
        assert "parent_execution_id" not in doc

    def test_playback_object_not_in_dispatcher_doc(self):
        """The reconciler owns playback — a recompute must not carry it."""
        assert "playback" not in self._build(_processor_row())


class TestRootResolution:
    def test_no_parent_resolves_to_self(self):
        root, status = resolve_root(_processor_row(), lambda _: None)
        assert (root, status) == (EXEC, "resolved")

    def test_parent_chain_resolves_inherited_root(self):
        child = _processor_row(parent_execution_id="mid-1")
        chain = {
            "mid-1": {"execution_id": "mid-1", "parent_execution_id": "root-1"},
            "root-1": {"execution_id": "root-1"},
        }
        root, status = resolve_root(child, chain.get)
        assert (root, status) == ("root-1", "resolved")

    def test_parent_with_resolved_root_short_circuits(self):
        child = _processor_row(parent_execution_id="mid-1")
        chain = {
            "mid-1": {
                "execution_id": "mid-1",
                "parent_execution_id": "somewhere",
                "root_execution_id": "root-9",
            }
        }
        root, status = resolve_root(child, chain.get)
        assert (root, status) == ("root-9", "resolved")

    def test_missing_parent_degrades_to_self(self):
        child = _processor_row(parent_execution_id="ghost")
        root, status = resolve_root(child, lambda _: None)
        assert (root, status) == (EXEC, "degraded")

    def test_cycle_degrades_to_self(self):
        child = _processor_row(parent_execution_id="a")
        chain = {
            "a": {"execution_id": "a", "parent_execution_id": "b"},
            "b": {"execution_id": "b", "parent_execution_id": "a"},
        }
        root, status = resolve_root(child, chain.get)
        assert (root, status) == (EXEC, "degraded")

    def test_depth_breach_degrades_to_self(self):
        child = _processor_row(parent_execution_id="p0")
        chain = {
            f"p{i}": {"execution_id": f"p{i}", "parent_execution_id": f"p{i + 1}"}
            for i in range(30)
        }
        root, status = resolve_root(child, chain.get, max_depth=5)
        assert (root, status) == (EXEC, "degraded")


# ---------------------------------------------------------------------------
# Stream-derived events
# ---------------------------------------------------------------------------


def _derive(event_name, new, old=None, sk=f"EXEC#{EXEC}"):
    return derive_stream_events(
        event_name, sk, old or {}, new, stream_event_id=STREAM_ID, approx_ts=APPROX
    )


class TestEventDerivation:
    def test_trigger_insert_derives_created_with_precise_time(self):
        events, imprecise = _derive("INSERT", _trigger_row())
        by_type = {e["event_type"]: e for e in events}
        created = by_type["execution.created"]
        assert created["fact_origin"] == "trigger_worker"
        assert created["@timestamp"] == "2026-08-08T22:00:00.100Z"
        assert created["timestamp_source"] == "trigger_recorded"
        assert imprecise == 0
        # G9: correlation evidence surfaces as event_chain_observed.
        assert "workflow.event_chain_observed" in by_type

    def test_processor_insert_derives_created_from_start_time(self):
        events, _ = _derive("INSERT", _processor_row())
        created = next(e for e in events if e["event_type"] == "execution.created")
        assert created["fact_origin"] == "execution_event_processor"
        assert created["@timestamp"] == "2026-08-08T22:00:01Z"
        assert created["timestamp_source"] == "workflow_eventbridge"

    def test_test_action_insert_carries_test_origin(self):
        events, _ = _derive("INSERT", _test_row())
        created = next(e for e in events if e["event_type"] == "execution.created")
        assert created["fact_origin"] == "deploy_test_action"

    def test_missing_precise_time_falls_back_alarmed(self):
        row = _trigger_row()
        del row["trigger_recorded_at"]
        events, imprecise = _derive("INSERT", row)
        created = next(e for e in events if e["event_type"] == "execution.created")
        assert created["@timestamp"] == APPROX
        assert created["timestamp_source"] == "dynamodb_stream_approximate"
        assert imprecise >= 1

    def test_re_run_insert_also_derives_re_run_started(self):
        events, _ = _derive("INSERT", _trigger_row(re_driven_from="pipe-abc-0000"))
        re_run = next(e for e in events if e["event_type"] == "execution.re_run_started")
        assert re_run["re_driven_from"] == "pipe-abc-0000"

    def test_child_started_exactly_once_on_new_linkage(self):
        child_row = _trigger_row(parent_execution_id="parent-1")
        events, _ = _derive("INSERT", child_row)
        started = [e for e in events if e["event_type"] == "workflow.child_started"]
        assert len(started) == 1
        assert started[0]["parent_execution_id"] == "parent-1"
        # The linkage already present in OLD → not re-derived on MODIFY.
        events, _ = _derive("MODIFY", {**child_row, "status": "running"}, old=child_row)
        assert not [e for e in events if e["event_type"] == "workflow.child_started"]

    def test_trigger_to_processor_modify_race(self):
        """Fixture: processor INSERT first, trigger stamp lands as
        MODIFY — correlation + linkage facts derive from the MODIFY diff,
        and execution.created is NOT re-derived."""
        old = _processor_row()
        new = {**old, **_trigger_row(), "status": old["status"], "start_time": old["start_time"]}
        events, _ = _derive("MODIFY", new, old=old)
        types = [e["event_type"] for e in events]
        assert "execution.created" not in types
        assert "workflow.event_chain_observed" in types

    def test_child_completed_on_terminal_transition(self):
        old = _processor_row(parent_execution_id="parent-1")
        new = {**old, "status": "succeeded", "end_time": "2026-08-08T22:05:00Z"}
        events, _ = _derive("MODIFY", new, old=old)
        completed = next(e for e in events if e["event_type"] == "workflow.child_completed")
        assert completed["status"] == "succeeded"
        assert completed["@timestamp"] == "2026-08-08T22:05:00Z"
        # Re-delivered MODIFY of an already-terminal row derives nothing new.
        events, _ = _derive("MODIFY", new, old=new)
        assert not events

    def test_test_lifecycle_update_is_a_normal_domain_change(self):
        """Fixture: test rows evolve like real rows (no special-casing
        beyond fact_origin at birth)."""
        old = _test_row()
        new = {**old, "status": "succeeded", "end_time": "2026-08-08T22:03:00Z"}
        events, _ = _derive("MODIFY", new, old=old)
        # No parent linkage → no child event; nothing else to derive.
        assert events == []

    def test_artifact_produced_per_new_identity_not_position(self):
        ref1 = {
            "asset_id": "a",
            "representation_id": "r1",
            "version_id": "01VER1",
            "node_run_id": "n",
        }
        ref2 = {
            "asset_id": "a",
            "representation_id": "r2",
            "version_id": "01VER1",
            "node_run_id": "n",
        }
        old = _processor_row(produced_assets=[ref1])
        new = _processor_row(
            produced_assets=[
                {**ref1, "produced_at": "2026-08-08T22:02:00Z"},
                {**ref2, "produced_at": "2026-08-08T22:02:01Z"},
            ]
        )
        events, _ = _derive("MODIFY", new, old=old)
        produced = [e for e in events if e["event_type"] == "artifact.produced"]
        # Only the NEW identity (r2) — ref1 enriched with produced_at is the
        # same artifact, not a new fact.
        assert len(produced) == 1
        assert produced[0]["representation_id"] == "r2"
        assert produced[0]["@timestamp"] == "2026-08-08T22:02:01Z"

    def test_one_modify_two_new_refs_two_distinct_ids(self):
        ref1 = {
            "asset_id": "a",
            "representation_id": "r1",
            "version_id": "01VER1",
            "node_run_id": "n",
        }
        ref2 = {
            "asset_id": "a",
            "representation_id": "r2",
            "version_id": "01VER1",
            "node_run_id": "n",
        }
        new = _processor_row(produced_assets=[ref1, ref2])
        events, _ = _derive("MODIFY", new, old=_processor_row())
        produced = [e for e in events if e["event_type"] == "artifact.produced"]
        assert len(produced) == 2
        assert produced[0]["event_id"] != produced[1]["event_id"]

    def test_step_reused_derives_from_step_row(self):
        step_sk = f"EXEC#{EXEC}#STEP#transcode#ATTEMPT#1"
        new = {
            "tenant_id": TENANT,
            "execution_id": EXEC,
            "step_name": "transcode",
            "attempt": 1,
            "reused": True,
            "reused_at": "2026-08-08T22:03:12.921Z",
            "reused_from_execution_id": "exec-0",
            "node_run_id": "nr-1",
        }
        events, imprecise = _derive("MODIFY", new, old={**new, "reused": False}, sk=step_sk)
        (event,) = events
        assert event["event_type"] == "step.reused"
        assert event["redrive_epoch"] == 1  # keyed to the step's attempt
        assert event["@timestamp"] == "2026-08-08T22:03:12.921Z"
        assert event["timestamp_source"] == "middleware_recorded"
        assert event["reused_from_execution_id"] == "exec-0"
        assert imprecise == 0
        # Already-reused row re-delivered → nothing.
        events, _ = _derive("MODIFY", new, old=new, sk=step_sk)
        assert not events

    def test_step_lifecycle_facts_are_not_dispatched(self):
        """SFN ingest owns step lifecycle (direct producer) — a status-only
        step-row change derives nothing here."""
        step_sk = f"EXEC#{EXEC}#STEP#transcode#ATTEMPT#0"
        old = {"tenant_id": TENANT, "execution_id": EXEC, "status": "running"}
        new = {**old, "status": "succeeded"}
        events, _ = _derive("MODIFY", new, old=old, sk=step_sk)
        assert events == []

    def test_remove_is_ignored(self):
        events, _ = _derive("REMOVE", _processor_row())
        assert events == []


class TestReconcilerFeedbackPrevention:
    def test_reconciler_only_modify_is_skipped(self):
        old = _processor_row()
        new = {**old, "playback_coverage": "complete", "playback_verified_at": "t"}
        assert is_reconciler_only_change(old, new)
        events, _ = _derive("MODIFY", new, old=old)
        assert events == []

    def test_mixed_domain_and_reconciler_change_still_derives(self):
        old = _processor_row(parent_execution_id="p-1")
        new = {
            **old,
            "playback_coverage": "partial",
            "status": "succeeded",
            "end_time": "2026-08-08T22:05:00Z",
        }
        assert not is_reconciler_only_change(old, new)
        events, _ = _derive("MODIFY", new, old=old)
        assert [e["event_type"] for e in events] == ["workflow.child_completed"]


# ---------------------------------------------------------------------------
# Batch processing — coalescing + state write shape
# ---------------------------------------------------------------------------


def _stream_record(event_name: str, sk: str, new: dict | None, old: dict | None = None) -> dict:
    from boto3.dynamodb.types import TypeSerializer

    ser = TypeSerializer()

    def _image(item):
        return {k: ser.serialize(v) for k, v in item.items()}

    data: dict = {
        "Keys": {"PK": {"S": f"TENANT#{TENANT}"}, "SK": {"S": sk}},
        "ApproximateCreationDateTime": 1786313400.0,
    }
    if new is not None:
        data["NewImage"] = _image(new)
    if old is not None:
        data["OldImage"] = _image(old)
    return {"eventID": STREAM_ID, "eventName": event_name, "dynamodb": data}


class TestProcessBatch:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        import pipelines.workers.execution_stream_dispatcher.handler as h

        monkeypatch.setattr(h, "_EVENTS_QUEUE_URL", "https://sqs/queue")
        monkeypatch.setattr(h, "_sqs_client", None)
        monkeypatch.setattr(h, "_ddb_table", None)
        self.h = h
        yield

    def test_coalesces_multiple_records_into_one_projection(self):
        os_client = MagicMock()
        table = MagicMock()
        table.get_item.return_value = {"Item": _processor_row()}
        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": []}

        records = [
            _stream_record("INSERT", f"EXEC#{EXEC}", _trigger_row()),
            _stream_record("MODIFY", f"EXEC#{EXEC}", _processor_row(), old=_trigger_row()),
        ]
        with (
            patch.object(self.h, "_get_table", return_value=table),
            patch.object(self.h, "_get_sqs", return_value=sqs),
        ):
            result = self.h.process_batch(records, os_client)

        # Two stream records, ONE state recompute (coalescing).
        assert result["projected"] == 1
        assert os_client.update.call_count == 1

    def test_state_write_patches_dispatcher_fields_and_upserts_playback(self):
        os_client = MagicMock()
        table = MagicMock()
        table.get_item.return_value = {"Item": _processor_row()}

        with patch.object(self.h, "_get_table", return_value=table):
            assert self.h.project_state(TENANT, EXEC, os_client)

        call = os_client.update.call_args
        assert call.kwargs["index"] == "ml-pipeline-execution-state-write"
        assert call.kwargs["id"] == EXEC
        body = call.kwargs["body"]
        # doc (patch) never carries playback; upsert (birth) does.
        assert "playback" not in body["doc"]
        assert body["upsert"]["playback"] == {"coverage": "none"}
        assert body["doc"]["status"] == "running"

    def test_missing_row_is_skipped_not_projected(self):
        os_client = MagicMock()
        table = MagicMock()
        table.get_item.return_value = {}
        with patch.object(self.h, "_get_table", return_value=table):
            assert not self.h.project_state(TENANT, EXEC, os_client)
        os_client.update.assert_not_called()

    def test_remove_records_do_not_project_or_derive(self):
        os_client = MagicMock()
        records = [_stream_record("REMOVE", f"EXEC#{EXEC}", None, old=_processor_row())]
        result = self.h.process_batch(records, os_client)
        assert result == {"projected": 0, "events": 0}
        os_client.update.assert_not_called()

    def test_derived_events_are_enqueued_in_sqs_batches(self):
        os_client = MagicMock()
        table = MagicMock()
        table.get_item.return_value = {"Item": _processor_row()}
        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": []}

        records = [_stream_record("INSERT", f"EXEC#{EXEC}", _trigger_row())]
        with (
            patch.object(self.h, "_get_table", return_value=table),
            patch.object(self.h, "_get_sqs", return_value=sqs),
        ):
            result = self.h.process_batch(records, os_client)

        assert result["events"] >= 2  # created + chain_observed
        assert sqs.send_message_batch.called
        entries = sqs.send_message_batch.call_args.kwargs["Entries"]
        assert all("MessageBody" in e for e in entries)

    def test_a_model_cost_ledger_row_is_not_an_execution(self):
        """``model_cost_ingest`` writes EXEC#{id}#MODELCOST#{invocation} beside the
        execution. Read as an execution, its INSERT (no status) was classified as a
        trigger row, fell back to stream-approximate time (alarmed) and projected a
        bogus execution.created and a state recompute."""
        os_client = MagicMock()
        table = MagicMock()
        sqs = MagicMock()
        ledger = {
            "type": "MODEL_COST",
            "tenant_id": TENANT,
            "execution_id": EXEC,
            "invocation_id": "inv-1",
            "logical_model_id": "marengo",
            "currency": "USD",
            "unpriced": False,
            "usage": {},
            "created_at": "2026-11-17T05:47:00Z",
        }
        records = [_stream_record("INSERT", f"EXEC#{EXEC}#MODELCOST#inv-1", ledger)]
        with (
            patch.object(self.h, "_get_table", return_value=table),
            patch.object(self.h, "_get_sqs", return_value=sqs),
            patch.object(self.h.metrics, "add_metric") as add_metric,
        ):
            result = self.h.process_batch(records, os_client)

        assert result == {"projected": 0, "events": 0}
        table.get_item.assert_not_called()
        os_client.update.assert_not_called()
        sqs.send_message_batch.assert_not_called()
        add_metric.assert_not_called()

    def test_only_the_bare_execution_key_is_an_execution_row(self):
        assert self.h._is_execution_row(f"EXEC#{EXEC}")
        assert not self.h._is_execution_row(f"EXEC#{EXEC}#STEP#s1#ATTEMPT#0")
        assert not self.h._is_execution_row(f"EXEC#{EXEC}#MODELCOST#inv-1")

    def test_enqueue_failure_raises_for_stream_retry(self):
        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": [{"Id": "0"}]}
        with (
            patch.object(self.h, "_get_sqs", return_value=sqs),
            pytest.raises(RuntimeError, match="enqueue"),
        ):
            self.h._send_events([{"event_id": "x"}])
