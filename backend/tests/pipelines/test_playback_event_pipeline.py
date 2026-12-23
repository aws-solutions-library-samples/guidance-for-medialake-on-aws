"""Journal-first event pipeline tests.

Covers the Event Journal Writer + Projection Writer (journal layout, manifest
accounting, create-only projection, journal-first ordering) and the two
direct producers' canonical-event emission (sfn_events_ingest step.* family,
execution_event_processor execution.* family).
"""

from __future__ import annotations

import gzip
import json
from unittest.mock import MagicMock

import pytest

TENANT = "tenant-a"
EXEC = "pipe-abc-0001"


def _event(event_id: str = "e" * 64, **extra) -> dict:
    return {
        "schema_id": "ml.pipeline-execution-event",
        "schema_version": 1,
        "event_id": event_id,
        "event_type": "step.completed",
        "tenant_id": TENANT,
        "execution_id": EXEC,
        "redrive_epoch": 0,
        "event_producer": "sfn_events_ingest",
        "fact_origin": "sfn_history",
        "source": "sfn_history",
        "source_identity": "27",
        "timestamp_source": "sfn_history",
        "@timestamp": "2026-08-08T22:03:12.921Z",
        **extra,
    }


def _sqs_record(body: dict | str) -> dict:
    return {"body": body if isinstance(body, str) else json.dumps(body)}


# ---------------------------------------------------------------------------
# Journal writer
# ---------------------------------------------------------------------------


class TestJournalBatch:
    def _writer(self):
        import pipelines.workers.playback_event_writer.handler as h

        return h

    def test_journal_layout_and_manifest_accounting(self):
        h = self._writer()
        s3 = MagicMock()
        events = [
            _event("a" * 64),
            _event("b" * 64),
            _event("a" * 64),  # cross-producer duplicate inside one delivery
        ]
        manifests = h.journal_batch(events, bucket="journal", s3_client=s3)

        assert len(manifests) == 1
        manifest = manifests[0]
        # Explicit accounting: raw count vs distinct identities.
        assert manifest["received_event_count"] == 3
        assert manifest["distinct_event_id_count"] == 2
        assert manifest["executions"] == [EXEC]

        keys = [c.kwargs["Key"] for c in s3.put_object.call_args_list]
        batch_key = next(k for k in keys if k.startswith("playback-events/"))
        assert batch_key.startswith(
            f"playback-events/tenant_id={TENANT}/event_date=2026-08-08/"
            "source=sfn_history/shard=00/batch-"
        )
        assert batch_key.endswith(".ndjson.gz")
        manifest_key = next(k for k in keys if k.startswith("playback-event-manifests/"))
        assert manifest_key.startswith(
            f"playback-event-manifests/tenant_id={TENANT}/event_date=2026-08-08/manifest-"
        )
        assert manifest["object_key"] == batch_key

        # The batch object round-trips as gzipped NDJSON.
        batch_call = next(c for c in s3.put_object.call_args_list if c.kwargs["Key"] == batch_key)
        lines = gzip.decompress(batch_call.kwargs["Body"]).decode().strip().split("\n")
        assert len(lines) == 3
        assert json.loads(lines[0])["event_id"] == "a" * 64

    def test_groups_by_tenant_date_and_source(self):
        h = self._writer()
        s3 = MagicMock()
        events = [
            _event("a" * 64),
            _event("b" * 64, source="workflow_eventbridge"),
            _event("c" * 64, **{"@timestamp": "2026-08-09T01:00:00Z"}),
        ]
        manifests = h.journal_batch(events, bucket="journal", s3_client=s3)
        assert len(manifests) == 3
        groups = {(m["event_date"], m["source"]) for m in manifests}
        assert groups == {
            ("2026-08-08", "sfn_history"),
            ("2026-08-08", "workflow_eventbridge"),
            ("2026-08-09", "sfn_history"),
        }

    def test_parse_batch_drops_garbage_loudly(self):
        h = self._writer()
        events = h.parse_batch(
            [
                _sqs_record(_event()),
                _sqs_record("not json"),
                _sqs_record({"unrelated": True}),
            ]
        )
        assert len(events) == 1


class TestProjectBatch:
    def _writer(self):
        import pipelines.workers.playback_event_writer.handler as h

        return h

    def _bulk_response(self, statuses: list[int]) -> dict:
        return {"items": [{"create": {"status": s}} for s in statuses]}

    def test_create_only_projection_with_deterministic_ids(self):
        h = self._writer()
        os_client = MagicMock()
        os_client.bulk.return_value = self._bulk_response([201, 201])
        result = h.project_batch([_event("a" * 64), _event("b" * 64)], os_client)
        assert result == {"created": 2, "duplicates": 0}

        body = os_client.bulk.call_args.kwargs["body"]
        actions = [json.loads(line) for line in body.strip().split("\n")][::2]
        assert all("create" in a for a in actions)  # op_type=create, never index
        assert actions[0]["create"]["_id"] == "a" * 64
        assert actions[0]["create"]["_index"] == "ml-pipeline-execution-events-write"

    def test_duplicate_conflicts_are_expected_not_errors(self):
        h = self._writer()
        os_client = MagicMock()
        os_client.bulk.return_value = self._bulk_response([201, 409])
        result = h.project_batch([_event("a" * 64), _event("b" * 64)], os_client)
        assert result == {"created": 1, "duplicates": 1}

    def test_in_batch_duplicates_are_deduped_before_bulk(self):
        h = self._writer()
        os_client = MagicMock()
        os_client.bulk.return_value = self._bulk_response([201])
        h.project_batch([_event("a" * 64), _event("a" * 64)], os_client)
        body = os_client.bulk.call_args.kwargs["body"]
        assert body.count('"create"') == 1

    def test_hard_failure_raises_for_redelivery(self):
        h = self._writer()
        os_client = MagicMock()
        os_client.bulk.return_value = self._bulk_response([201, 400])
        with pytest.raises(RuntimeError, match="failed projection"):
            h.project_batch([_event("a" * 64), _event("b" * 64)], os_client)


class TestJournalFirstOrdering:
    def test_projection_never_runs_for_an_unjournaled_batch(self):
        import pipelines.workers.playback_event_writer.handler as h

        s3 = MagicMock()
        s3.put_object.side_effect = RuntimeError("S3 down")
        os_client = MagicMock()

        with pytest.raises(RuntimeError, match="S3 down"):
            h.process_records(
                [_sqs_record(_event())], bucket="journal", s3_client=s3, os_client=os_client
            )
        os_client.bulk.assert_not_called()  # journal-first is a code-order guarantee

    def test_journal_then_project_happy_path(self):
        import pipelines.workers.playback_event_writer.handler as h

        s3 = MagicMock()
        os_client = MagicMock()
        os_client.bulk.return_value = {"items": [{"create": {"status": 201}}]}
        result = h.process_records(
            [_sqs_record(_event())], bucket="journal", s3_client=s3, os_client=os_client
        )
        assert result["journaled"] == 1
        assert result["created"] == 1
        assert s3.put_object.call_count == 2  # batch + manifest

    def test_path_latency_is_measured_per_event(self, monkeypatch):
        """The source-fact → visible latency objective is MEASURED —
        one raw observation per projected event, from the event's own
        recorded @timestamp (never a pre-aggregated guess)."""
        import pipelines.workers.playback_event_writer.handler as h

        observed: list[tuple[str, float]] = []
        monkeypatch.setattr(
            h.metrics,
            "add_metric",
            lambda *, name, unit, value: observed.append((name, value)),
        )
        s3 = MagicMock()
        os_client = MagicMock()
        os_client.bulk.return_value = {"items": [{"create": {"status": 201}}]}

        h.process_records(
            [_sqs_record(_event())], bucket="journal", s3_client=s3, os_client=os_client
        )

        lags = [v for n, v in observed if n == "PlaybackEventVisibleLagMs"]
        assert len(lags) == 1
        assert lags[0] > 0  # the fixture timestamp is in the past

    def test_garbled_timestamps_never_fail_the_batch(self, monkeypatch):
        import pipelines.workers.playback_event_writer.handler as h

        observed: list[str] = []
        monkeypatch.setattr(
            h.metrics,
            "add_metric",
            lambda *, name, unit, value: observed.append(name),
        )
        s3 = MagicMock()
        os_client = MagicMock()
        os_client.bulk.return_value = {"items": [{"create": {"status": 201}}]}

        result = h.process_records(
            [_sqs_record(_event(**{"@timestamp": "garbled"}))],
            bucket="journal",
            s3_client=s3,
            os_client=os_client,
        )
        assert result["created"] == 1
        assert "PlaybackEventVisibleLagMs" not in observed


# ---------------------------------------------------------------------------
# Direct producer: sfn_events_ingest (step.* family)
# ---------------------------------------------------------------------------


class TestSfnIngestCanonicalEvents:
    def _parsed(self, history_type: str, **extra) -> dict:
        from domain.models import NodeStatus

        status_by_type = {
            "TaskStateEntered": NodeStatus.RUNNING,
            "TaskSucceeded": NodeStatus.SUCCEEDED,
            "TaskFailed": NodeStatus.FAILED,
            "TaskScheduled": NodeStatus.RUNNING,
        }
        return {
            "execution_id": EXEC,
            "step_name": "transcode",
            "status": status_by_type[history_type],
            "epoch": 0,
            "history_type": history_type,
            "source_event_id": "27",
            "previous_source_event_id": "26",
            **extra,
        }

    def test_entered_yields_step_started(self):
        from pipelines.workers.sfn_events_ingest.handler import canonical_event_for_parsed

        event = canonical_event_for_parsed(
            self._parsed("TaskStateEntered", start_time="2026-08-08T22:03:10.000Z"), TENANT
        )
        assert event["event_type"] == "step.started"
        assert event["execution_sequence"] == 27
        assert event["previous_source_event_id"] == "26"
        assert event["@timestamp"] == "2026-08-08T22:03:10.000Z"
        assert event["timestamp_source"] == "sfn_history"
        assert event["event_producer"] == "sfn_events_ingest"

    def test_succeeded_yields_step_completed(self):
        from pipelines.workers.sfn_events_ingest.handler import canonical_event_for_parsed

        event = canonical_event_for_parsed(
            self._parsed("TaskSucceeded", end_time="2026-08-08T22:03:12.921Z"), TENANT
        )
        assert event["event_type"] == "step.completed"
        assert event["status"] == "succeeded"

    def test_failed_yields_step_failed_with_error_class(self):
        from pipelines.workers.sfn_events_ingest.handler import canonical_event_for_parsed

        event = canonical_event_for_parsed(
            self._parsed(
                "TaskFailed",
                end_time="2026-08-08T22:03:12.921Z",
                error_type="States.Timeout",
                error_message="task exceeded 900s",
            ),
            TENANT,
        )
        assert event["event_type"] == "step.failed"
        assert event["error_category"] == "timeout"
        assert event["error_message"] == "task exceeded 900s"

    def test_scheduling_noise_yields_no_event(self):
        from pipelines.workers.sfn_events_ingest.handler import canonical_event_for_parsed

        assert canonical_event_for_parsed(self._parsed("TaskScheduled"), TENANT) is None

    def test_no_source_id_no_identity_no_event(self):
        from pipelines.workers.sfn_events_ingest.handler import canonical_event_for_parsed

        parsed = self._parsed("TaskSucceeded", end_time="2026-08-08T22:03:12.921Z")
        del parsed["source_event_id"]
        assert canonical_event_for_parsed(parsed, TENANT) is None

    def test_rejected_row_write_still_emits(self, monkeypatch):
        """The reason SFN ingest is a DIRECT producer: an advance-guard-rejected
        observation produces no stream record but must reach Playback."""
        import pipelines.workers.sfn_events_ingest.handler as h

        class _Repo:
            def advance_step_lifecycle(self, *a, **k):
                return False  # guard rejected

        monkeypatch.setattr(h, "_get_execution_repository", lambda: _Repo())
        message = json.dumps(
            {
                "type": "TaskSucceeded",
                "id": "27",
                "previous_event_id": "26",
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "details": {"name": "transcode"},
                "event_timestamp": "1754690592921",
                "redrive_count": "0",
            }
        )
        applied, canonical = h._process_log_event({"message": message}, TENANT)
        assert applied is False
        assert canonical is not None
        assert canonical["event_type"] == "step.completed"

    def test_execution_redriven_yields_redrive_started(self):
        from pipelines.workers.sfn_events_ingest.handler import canonical_redrive_event

        message = json.dumps(
            {
                "type": "ExecutionRedriven",
                "id": "41",
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "event_timestamp": "1754690600000",
                "redrive_count": "1",
            }
        )
        event = canonical_redrive_event(message, TENANT)
        assert event["event_type"] == "execution.redrive_started"
        assert event["redrive_epoch"] == 1
        assert event["execution_sequence"] == 41

    def test_batch_sends_canonical_events(self, monkeypatch):
        import pipelines.workers.sfn_events_ingest.handler as h

        class _Repo:
            def advance_step_lifecycle(self, *a, **k):
                return True

        monkeypatch.setattr(h, "_get_execution_repository", lambda: _Repo())
        sent: list[list] = []
        monkeypatch.setattr(
            "infra.event_queue.send_canonical_events", lambda events, **k: sent.append(events)
        )

        from shared_utilities.resource_naming import build_sfn_log_group_name

        payload = {
            "logGroup": build_sfn_log_group_name("ml2", "dev", TENANT, "pipe-abc"),
            "logEvents": [
                {
                    "message": json.dumps(
                        {
                            "type": "TaskSucceeded",
                            "id": "27",
                            "execution_arn": (f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}"),
                            "details": {"name": "transcode"},
                            "event_timestamp": "1754690592921",
                            "redrive_count": "0",
                        }
                    )
                }
            ],
        }
        result = h.ingest_batch(payload)
        assert result["canonical_events"] == 1
        assert len(sent) == 1
        assert sent[0][0]["event_type"] == "step.completed"


# ---------------------------------------------------------------------------
# Direct producer: execution_event_processor (execution.* family)
# ---------------------------------------------------------------------------


class TestProcessorCanonicalEvents:
    def test_started_event_shape(self):
        from domain.models import ExecutionStatus

        from pipelines.workers.execution_event_processor.handler import (
            build_canonical_execution_event,
        )

        event = build_canonical_execution_event(
            eventbridge_event_id="eb-1",
            tenant_id=TENANT,
            execution_id=EXEC,
            pipeline_id="pipe-abc",
            status=ExecutionStatus.RUNNING,
            moment_iso="2026-08-08T22:00:01Z",
            pipeline_version=7,
            correlation_id="corr-1",
        )
        assert event["event_type"] == "execution.started"
        assert event["source"] == "workflow_eventbridge"
        assert event["source_identity"] == "eb-1"
        assert event["timestamp_source"] == "workflow_eventbridge"
        assert event["pipeline_version"] == 7
        assert event["correlation_id"] == "corr-1"

    def test_terminal_event_carries_error_taxonomy(self):
        from domain.models import ExecutionStatus

        from pipelines.workers.execution_event_processor.handler import (
            build_canonical_execution_event,
        )

        event = build_canonical_execution_event(
            eventbridge_event_id="eb-2",
            tenant_id=TENANT,
            execution_id=EXEC,
            pipeline_id="pipe-abc",
            status=ExecutionStatus.FAILED,
            moment_iso="2026-08-08T22:05:00Z",
            duration_seconds=299,
            error="States.Timeout",
            cause="task exceeded",
        )
        assert event["event_type"] == "execution.failed"
        assert event["duration_ms"] == 299000
        assert event["error_category"] == "timeout"

    def test_no_eventbridge_id_no_identity_no_event(self):
        from domain.models import ExecutionStatus

        from pipelines.workers.execution_event_processor.handler import (
            build_canonical_execution_event,
        )

        assert (
            build_canonical_execution_event(
                eventbridge_event_id="",
                tenant_id=TENANT,
                execution_id=EXEC,
                pipeline_id="p",
                status=ExecutionStatus.RUNNING,
                moment_iso="2026-08-08T22:00:01Z",
            )
            is None
        )

    @pytest.mark.parametrize(
        ("status_name", "event_type"),
        [
            ("SUCCEEDED", "execution.completed"),
            ("TIMED_OUT", "execution.timed_out"),
            ("ABORTED", "execution.aborted"),
        ],
    )
    def test_terminal_family_mapping(self, status_name, event_type):
        from domain.models import ExecutionStatus

        from pipelines.workers.execution_event_processor.handler import (
            build_canonical_execution_event,
        )

        event = build_canonical_execution_event(
            eventbridge_event_id="eb-3",
            tenant_id=TENANT,
            execution_id=EXEC,
            pipeline_id="p",
            status=ExecutionStatus[status_name],
            moment_iso="2026-08-08T22:05:00Z",
        )
        assert event["event_type"] == event_type


# ---------------------------------------------------------------------------
# Producer helper
# ---------------------------------------------------------------------------


class TestSendCanonicalEvents:
    def test_batches_of_ten(self):
        from infra.event_queue import send_canonical_events

        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": []}
        events = [{"event_id": str(i)} for i in range(23)]
        sent = send_canonical_events(events, queue_url="https://q", sqs_client=sqs)
        assert sent == 23
        assert sqs.send_message_batch.call_count == 3

    def test_each_event_is_stamped_with_its_own_tenant(self):
        from infra.event_queue import send_canonical_events

        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": []}
        events = [
            {"event_id": "1", "tenant_id": "t-1"},
            {"event_id": "2", "tenant_id": "t-2"},
            {"event_id": "3"},
        ]
        assert send_canonical_events(events, queue_url="https://q", sqs_client=sqs) == 3
        stamps = {
            entry["MessageAttributes"]["tenant_id"]["StringValue"]
            for call in sqs.send_message_batch.call_args_list
            for entry in call.kwargs["Entries"]
        }
        assert stamps == {"t-1", "t-2", "PLATFORM"}

    def test_best_effort_swallows_failures_loudly(self):
        from infra.event_queue import send_canonical_events

        sqs = MagicMock()
        sqs.send_message_batch.side_effect = RuntimeError("boom")
        sent = send_canonical_events([{"event_id": "1"}], queue_url="https://q", sqs_client=sqs)
        assert sent == 0  # row writes stand; the reconciler surfaces the gap

    def test_raise_mode_propagates(self):
        from infra.event_queue import send_canonical_events

        sqs = MagicMock()
        sqs.send_message_batch.return_value = {"Failed": [{"Id": "0"}]}
        with pytest.raises(RuntimeError, match="Failed to enqueue"):
            send_canonical_events(
                [{"event_id": "1"}],
                queue_url="https://q",
                sqs_client=sqs,
                raise_on_failure=True,
            )

    def test_unconfigured_queue_is_loud_noop(self, monkeypatch):
        from infra.event_queue import send_canonical_events

        monkeypatch.delenv("PLAYBACK_EVENTS_QUEUE_URL", raising=False)
        assert send_canonical_events([{"event_id": "1"}]) == 0


# ---------------------------------------------------------------------------
# map.chunk.* ingestion — deterministic enrichment
# ---------------------------------------------------------------------------


class TestMapChunkEvents:
    def _entry(self, ev_type: str = "MapIterationSucceeded", index=3, **extra) -> str:
        return json.dumps(
            {
                "type": ev_type,
                "id": "55",
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "details": {"name": "fan_out", "index": index},
                "event_timestamp": "1754690600000",
                "redrive_count": "0",
                **extra,
            }
        )

    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        import pipelines.workers.sfn_events_ingest.handler as h

        h._map_run_cache.clear()
        yield
        h._map_run_cache.clear()

    def _with_step_row(self, monkeypatch, map_run_id):
        import pipelines.workers.sfn_events_ingest.handler as h

        step = MagicMock()
        step.map_run_id = map_run_id
        repo = MagicMock()
        repo.get_step_execution.return_value = step
        monkeypatch.setattr(h, "_get_execution_repository", lambda: repo)
        return repo

    def test_iteration_enriched_with_derived_chunk_identity(self, monkeypatch):
        from domain.map_identity import compute_chunk_id

        import pipelines.workers.sfn_events_ingest.handler as h

        map_run_id = "m" * 64
        self._with_step_row(monkeypatch, map_run_id)

        event = h.canonical_map_chunk_event(self._entry(), TENANT)
        assert event["event_type"] == "map.chunk.completed"
        assert event["map_run_id"] == map_run_id
        # chunk_id is DERIVED (SHA256(map_run_id + index)), never looked up.
        assert event["chunk_id"] == compute_chunk_id(map_run_id, 3)
        assert event["map_iteration_index"] == 3
        assert event["step_name"] == "fan_out"
        assert event["execution_sequence"] == 55
        # chunk_key deliberately absent — it resolves only from the manifest.
        assert "chunk_key" not in event

    def test_unresolvable_map_run_emits_honestly_without_identity(self, monkeypatch):
        import pipelines.workers.sfn_events_ingest.handler as h

        repo = MagicMock()
        repo.get_step_execution.return_value = None
        monkeypatch.setattr(h, "_get_execution_repository", lambda: repo)

        event = h.canonical_map_chunk_event(self._entry(), TENANT)
        assert event["event_type"] == "map.chunk.completed"
        assert "map_run_id" not in event
        assert "chunk_id" not in event
        assert event["map_iteration_index"] == 3

    def test_enrichment_cache_bounds_step_row_reads(self, monkeypatch):
        import pipelines.workers.sfn_events_ingest.handler as h

        repo = self._with_step_row(monkeypatch, "m" * 64)
        for index in range(5):
            h.canonical_map_chunk_event(self._entry(index=index), TENANT)
        # One (tenant, execution, state, epoch) key → ONE row read.
        assert repo.get_step_execution.call_count == 1

    def test_failed_and_aborted_iterations_map_to_chunk_failed(self, monkeypatch):
        import pipelines.workers.sfn_events_ingest.handler as h

        self._with_step_row(monkeypatch, "m" * 64)
        for ev_type in ("MapIterationFailed", "MapIterationAborted"):
            event = h.canonical_map_chunk_event(self._entry(ev_type), TENANT)
            assert event["event_type"] == "map.chunk.failed"

    def test_non_map_types_yield_nothing(self, monkeypatch):
        import pipelines.workers.sfn_events_ingest.handler as h

        self._with_step_row(monkeypatch, "m" * 64)
        assert h.canonical_map_chunk_event(self._entry("TaskSucceeded"), TENANT) is None


class TestMapIdentity:
    def test_map_run_id_is_deterministic_and_component_sensitive(self):
        from domain.map_identity import compute_map_run_id

        base = compute_map_run_id(EXEC, "n_1", 0, "sha256:abc")
        assert base == compute_map_run_id(EXEC, "n_1", 0, "sha256:abc")
        assert base != compute_map_run_id(EXEC, "n_2", 0, "sha256:abc")
        assert base != compute_map_run_id(EXEC, "n_1", 1, "sha256:abc")
        assert base != compute_map_run_id(EXEC, "n_1", 0, "sha256:def")

    def test_chunk_id_derives_from_run_and_index(self):
        from domain.map_identity import compute_chunk_id

        run = "m" * 64
        assert compute_chunk_id(run, 0) != compute_chunk_id(run, 1)
        assert compute_chunk_id(run, 0) == compute_chunk_id(run, 0)

    def test_identity_requires_components(self):
        from domain.map_identity import compute_chunk_id, compute_map_run_id

        with pytest.raises(ValueError):
            compute_map_run_id("", "n", 0, "h")
        with pytest.raises(ValueError):
            compute_chunk_id("", 0)


class TestMapIdentityConformance:
    """domain/map_identity ↔ medialake_node_core/map_helpers MUST agree.

    The node computes map_run_id at prepare time; the platform's SFN ingest
    derives chunk_id from that id. A drift between the two implementations
    silently breaks every map.chunk event's identity — pin both to one
    vector.
    """

    def test_pinned_identity_vector(self):
        import sys
        from pathlib import Path

        layer_path = str(
            Path(__file__).resolve().parents[3] / "layers" / "node-middleware-python" / "python"
        )
        if layer_path not in sys.path:
            sys.path.insert(0, layer_path)
        from domain.map_identity import compute_chunk_id, compute_map_run_id
        from medialake_node_core import map_helpers

        run_domain = compute_map_run_id("exec-1", "n_map", 2, "sha256:abc")
        run_core = map_helpers.compute_map_run_id("exec-1", "n_map", 2, "sha256:abc")
        assert run_domain == run_core
        # Pinned vector — a change to either implementation must be deliberate.
        assert run_domain == ("a1c177a23aa4ce1de65045ff549910dcdc3c7e75d8e5b33c4a9f6dfc3726a297")
        assert compute_chunk_id(run_domain, 17) == map_helpers.compute_chunk_id(run_core, 17)
