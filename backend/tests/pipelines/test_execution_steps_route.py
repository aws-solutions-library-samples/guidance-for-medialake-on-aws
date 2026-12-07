"""Tests for step-timeline aggregation (detail serving)."""

from __future__ import annotations

from domain.models import NodeStatus, StepExecution
from domain.waves import derive_wave_status

from pipelines.api.routes.execution_steps import annotate_waves, build_timeline


def _step(step_name, attempt, status, start_time=None) -> StepExecution:
    return StepExecution(
        execution_id="e1",
        tenant_id="t1",
        step_name=step_name,
        attempt=attempt,
        status=status,
        start_time=start_time,
    )


class TestBuildTimeline:
    def test_one_entry_per_step_latest_attempt_wins(self) -> None:
        steps = [
            _step("s1", 0, NodeStatus.FAILED, "2026-07-05T00:00:00Z"),
            _step("s1", 1, NodeStatus.SUCCEEDED, "2026-07-05T00:05:00Z"),
        ]
        timeline = build_timeline(steps)
        assert len(timeline) == 1
        entry = timeline[0]
        assert entry["step_name"] == "s1"
        assert entry["status"] == "succeeded"  # latest attempt
        assert entry["attempt_count"] == 2
        assert len(entry["attempts"]) == 2

    def test_multiple_steps_ordered_by_start_time(self) -> None:
        steps = [
            _step("second", 0, NodeStatus.SUCCEEDED, "2026-07-05T00:10:00Z"),
            _step("first", 0, NodeStatus.SUCCEEDED, "2026-07-05T00:00:00Z"),
        ]
        timeline = build_timeline(steps)
        assert [e["step_name"] for e in timeline] == ["first", "second"]

    def test_status_absent_rows_sort_last(self) -> None:
        steps = [
            _step("pending_one", 0, NodeStatus.PENDING, None),
            _step("done_one", 0, NodeStatus.SUCCEEDED, "2026-07-05T00:00:00Z"),
        ]
        timeline = build_timeline(steps)
        assert timeline[0]["step_name"] == "done_one"
        assert timeline[-1]["step_name"] == "pending_one"

    def test_empty(self) -> None:
        assert build_timeline([]) == []


class TestDocumentProjection:
    """Documents are emitted as a role-stable list, not the stored map.

    The response boundary camelCases every dict key recursively, which would
    rewrite the role tokens themselves (``step_manifest`` -> ``stepManifest``)
    and break the shared role vocabulary between the API and the UI.
    """

    def test_documents_are_a_list_of_role_uri_pairs(self) -> None:
        step = StepExecution(
            execution_id="e1",
            tenant_id="t1",
            step_name="s1",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            document_uris={
                "step_manifest": "s3://b/steps/n1/step-manifest.json",
                "output": "s3://b/nodes/n1/output.json",
            },
        )
        entry = build_timeline([step])[0]
        assert "document_uris" not in entry
        assert entry["documents"] == [
            {"role": "output", "uri": "s3://b/nodes/n1/output.json"},
            {"role": "step_manifest", "uri": "s3://b/steps/n1/step-manifest.json"},
        ]

    def test_no_documents_yields_an_empty_list(self) -> None:
        entry = build_timeline([_step("s1", 0, NodeStatus.RUNNING)])[0]
        assert entry["documents"] == []

    def test_observability_coordinates_reach_the_response(self) -> None:
        step = StepExecution(
            execution_id="e1",
            tenant_id="t1",
            step_name="s1",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            log_group="/aws/lambda/pipe-node",
            log_stream="2026/07/28/[$LATEST]abc",
            retry_count=1,
            artifacts=[{"name": "t.png", "s3_uri": "s3://b/t.png", "content_type": "image/png"}],
        )
        entry = build_timeline([step])[0]
        assert entry["log_group"] == "/aws/lambda/pipe-node"
        assert entry["log_stream"] == "2026/07/28/[$LATEST]abc"
        assert entry["retry_count"] == 1
        assert entry["artifacts"][0]["content_type"] == "image/png"


# ---------------------------------------------------------------------------
# Wave annotation (synthetic Parallel containers → nested presentation)
# ---------------------------------------------------------------------------


class TestDeriveWaveStatus:
    def test_all_members_succeeded_closes_wave(self) -> None:
        assert derive_wave_status("running", ["succeeded", "succeeded"], 2) == "succeeded"

    def test_worst_failure_wins(self) -> None:
        assert derive_wave_status("running", ["succeeded", "timed_out"], 2) == "timed_out"
        assert derive_wave_status("running", ["failed", "timed_out"], 2) == "failed"

    def test_any_running_member_keeps_wave_running(self) -> None:
        assert derive_wave_status("succeeded", ["running", "succeeded"], 2) == "running"

    def test_missing_member_row_keeps_persisted_status(self) -> None:
        # One member never started (no row): the wave is genuinely in flight —
        # never falsely close it.
        assert derive_wave_status("running", ["succeeded"], 2) == "running"

    def test_no_members_keeps_persisted_status(self) -> None:
        assert derive_wave_status("running", [], 2) == "running"

    def test_reused_and_skipped_count_as_done(self) -> None:
        assert derive_wave_status("running", ["reused", "skipped"], 2) == "succeeded"


class TestAnnotateWaves:
    MEMBERSHIP = {"Wave_1": ["b", "c"]}

    def _items(self) -> list[dict]:
        return [
            {"step_name": "a", "attempt": 0, "status": "succeeded"},
            {"step_name": "Wave_1", "attempt": 0, "status": "running"},
            {"step_name": "b", "attempt": 0, "status": "succeeded"},
            {"step_name": "c", "attempt": 0, "status": "succeeded"},
            {"step_name": "d", "attempt": 0, "status": "succeeded"},
        ]

    def test_members_gain_parent_wave(self) -> None:
        items = annotate_waves(self._items(), self.MEMBERSHIP)
        by_name = {i["step_name"]: i for i in items}
        assert by_name["b"]["parent_wave"] == "Wave_1"
        assert by_name["c"]["parent_wave"] == "Wave_1"
        assert "parent_wave" not in by_name["a"]
        assert "parent_wave" not in by_name["d"]

    def test_wave_row_gains_structure_and_derived_closure(self) -> None:
        items = annotate_waves(self._items(), self.MEMBERSHIP)
        wave = next(i for i in items if i["step_name"] == "Wave_1")
        assert wave["is_wave"] is True
        assert wave["wave_members"] == ["b", "c"]
        # The stuck-RUNNING legacy row is repaired from its members.
        assert wave["status"] == "succeeded"

    def test_wave_stays_running_when_member_missing(self) -> None:
        items = [
            {"step_name": "Wave_1", "attempt": 0, "status": "running"},
            {"step_name": "b", "attempt": 0, "status": "succeeded"},
            # c has no row yet — not started.
        ]
        annotated = annotate_waves(items, self.MEMBERSHIP)
        wave = next(i for i in annotated if i["step_name"] == "Wave_1")
        assert wave["status"] == "running"

    def test_latest_attempt_wins_for_member_status(self) -> None:
        items = [
            {"step_name": "Wave_1", "attempt": 0, "status": "running"},
            {"step_name": "b", "attempt": 0, "status": "failed"},
            {"step_name": "b", "attempt": 1, "status": "succeeded"},
            {"step_name": "c", "attempt": 0, "status": "succeeded"},
        ]
        annotated = annotate_waves(items, self.MEMBERSHIP)
        wave = next(i for i in annotated if i["step_name"] == "Wave_1")
        assert wave["status"] == "succeeded"

    def test_empty_membership_is_a_no_op(self) -> None:
        items = self._items()
        assert annotate_waves(items, {}) == self._items()


class TestDerivedDuration:
    """durationMs is derived on read when the row has both endpoints.

    The lifecycle writers observe a step's start and end as SEPARATE events, so
    neither transition can compute the span without re-reading the row. Deriving
    at the boundary keeps the write path plain facts and means a row written by
    any writer still reports a duration.
    """

    def _dict(self, **kw):
        from pipelines.api.routes.execution_steps import _step_to_dict

        step = StepExecution(
            execution_id="e1",
            tenant_id="t1",
            step_name="s1",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            **kw,
        )
        return _step_to_dict(step)

    def test_derived_from_start_and_end(self):
        data = self._dict(
            start_time="2026-07-29T06:00:00.000Z",
            end_time="2026-07-29T06:00:02.500Z",
        )
        assert data["duration_ms"] == 2500

    def test_stored_duration_is_not_overwritten(self):
        """A writer that knows the real billed span wins over the derivation."""
        data = self._dict(
            start_time="2026-07-29T06:00:00.000Z",
            end_time="2026-07-29T06:00:02.500Z",
            duration_ms=1234,
        )
        assert data["duration_ms"] == 1234

    def test_missing_end_yields_no_duration(self):
        """A running step has no span yet — None, not 0."""
        data = self._dict(start_time="2026-07-29T06:00:00.000Z", end_time=None)
        assert data["duration_ms"] is None

    def test_missing_start_yields_no_duration(self):
        data = self._dict(start_time=None, end_time="2026-07-29T06:00:02.500Z")
        assert data["duration_ms"] is None

    def test_backwards_span_is_rejected(self):
        """Clock skew must not produce a negative duration."""
        data = self._dict(
            start_time="2026-07-29T06:00:05.000Z",
            end_time="2026-07-29T06:00:02.000Z",
        )
        assert data["duration_ms"] is None

    def test_unparseable_timestamps_do_not_raise(self):
        data = self._dict(start_time="not-a-time", end_time="also-not")
        assert data["duration_ms"] is None


class TestModelInvocationsReachTheTimeline:
    """The NodeRun ingest persisted model invocations on the step row, but the read
    model dropped them — so no API could say which prompt a step ran."""

    def test_timeline_entry_carries_model_invocations(self) -> None:
        step = StepExecution(
            execution_id="e1",
            tenant_id="t1",
            step_name="analyze_video",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            model_invocations=[{"prompt_id": "news", "prompt_version": 4, "invocation_id": "i"}],
        )
        [entry] = build_timeline([step])
        assert entry["model_invocations"] == [
            {"prompt_id": "news", "prompt_version": 4, "invocation_id": "i"}
        ]

    def test_step_row_round_trips_model_invocations(self) -> None:
        from decimal import Decimal

        from infra.repositories import _step_from_item

        item = {
            "execution_id": "e1",
            "tenant_id": "t1",
            "step_name": "s",
            "attempt": 0,
            "status": "succeeded",
            "model_invocations": [
                {"prompt_id": "p", "prompt_version": Decimal("3"), "model_id": ""}
            ],
        }
        step = _step_from_item(item)
        assert step.model_invocations == [{"prompt_id": "p", "prompt_version": 3}]


class TestStateWritesReachTheTimeline:
    """The step inspector reads ``stateWrites`` (pipeline state)."""

    def test_timeline_entry_carries_state_writes(self) -> None:
        write = {
            "scope": "pipeline",
            "name": "hour",
            "group": "g",
            "revision": 2,
            "size_bytes": 512,
            "overflow": False,
        }
        step = StepExecution(
            execution_id="e1",
            tenant_id="t1",
            step_name="advance",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            state_writes=[write],
            state_writes_truncated=True,
        )
        [entry] = build_timeline([step])
        assert entry["state_writes"] == [write]
        assert entry["state_writes_truncated"] is True

    def test_step_row_round_trips_state_writes(self) -> None:
        from decimal import Decimal

        from infra.repositories import _step_from_item, _step_to_item

        item = {
            "execution_id": "e1",
            "tenant_id": "t1",
            "step_name": "s",
            "attempt": 0,
            "status": "succeeded",
            "state_writes": [
                {"scope": "step", "name": "n", "revision": Decimal("0"), "size_bytes": Decimal("0")}
            ],
            "state_writes_truncated": True,
        }
        step = _step_from_item(item)
        assert step.state_writes == [{"scope": "step", "name": "n", "revision": 0, "size_bytes": 0}]
        assert step.state_writes_truncated is True
        assert _step_to_item("t1", step)["state_writes_truncated"] is True
