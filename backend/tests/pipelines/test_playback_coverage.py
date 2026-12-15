"""Playback coverage reconciler tests."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from domain.playback_coverage import compute_coverage

TENANT = "tenant-a"
EXEC = "pipe-abc-0001"
NOW = "2026-08-08T22:30:00Z"


def _event(event_type: str, **extra) -> dict:
    return {
        "event_type": event_type,
        "source": extra.pop("source", "workflow_eventbridge"),
        "source_identity": extra.pop("source_identity", "eb-1"),
        "redrive_epoch": extra.pop("redrive_epoch", 0),
        "@timestamp": extra.pop("timestamp", "2026-08-08T22:05:00Z"),
        **extra,
    }


def _sfn_event(event_type: str, source_identity: str, epoch: int = 0) -> dict:
    return _event(
        event_type, source="sfn_history", source_identity=source_identity, redrive_epoch=epoch
    )


def _step(name: str, status: str = "succeeded", source_event_id: str | None = "27", attempt=0):
    return {
        "step_name": name,
        "attempt": attempt,
        "status": status,
        "source_event_id": source_event_id,
    }


class TestComputeCoverage:
    def test_complete_when_every_ownership_is_satisfied(self):
        playback = compute_coverage(
            status="succeeded",
            end_time="2026-08-08T22:05:00Z",
            events=[
                _event("execution.started"),
                _event("execution.completed"),
                _sfn_event("step.completed", "27"),
            ],
            step_rows=[_step("transcode", source_event_id="27")],
            verified_at=NOW,
        )
        assert playback["coverage"] == "complete"
        assert playback["missing_event_count"] == 0
        assert playback["missing_sources"] == []
        # Complete coverage is verified THROUGH terminal time.
        assert playback["verified_through_at"] == "2026-08-08T22:05:00Z"
        assert playback["payload_inspection"] == "expected_available"

    def test_no_events_is_none_not_partial(self):
        playback = compute_coverage(
            status="succeeded",
            end_time="2026-08-08T22:05:00Z",
            events=[],
            step_rows=[_step("transcode")],
            verified_at=NOW,
        )
        assert playback["coverage"] == "none"
        assert playback["missing_event_count"] >= 2

    def test_missing_terminal_lifecycle_event_is_eventbridge_gap(self):
        playback = compute_coverage(
            status="failed",
            end_time="2026-08-08T22:05:00Z",
            events=[
                _event("execution.started"),
                _sfn_event("step.failed", "27"),
            ],
            step_rows=[_step("transcode", status="failed", source_event_id="27")],
            verified_at=NOW,
        )
        assert playback["coverage"] == "partial"
        assert playback["missing_sources"] == ["workflow_eventbridge"]

    def test_step_evidence_verified_per_epoch_and_source_id(self):
        """SFN chains verified per (execution, redrive_epoch, source) —
        the same source id in a DIFFERENT epoch does not satisfy the row."""
        playback = compute_coverage(
            status="succeeded",
            end_time="2026-08-08T22:05:00Z",
            events=[
                _event("execution.started"),
                _event("execution.completed"),
                _sfn_event("step.completed", "27", epoch=0),
            ],
            step_rows=[_step("transcode", source_event_id="27", attempt=1)],
            verified_at=NOW,
        )
        assert playback["coverage"] == "partial"
        assert playback["missing_sources"] == ["sfn_history"]

    def test_pre_evidence_step_row_counts_as_visible_gap(self):
        playback = compute_coverage(
            status="succeeded",
            end_time="2026-08-08T22:05:00Z",
            events=[_event("execution.started"), _event("execution.completed")],
            step_rows=[_step("transcode", source_event_id=None)],
            verified_at=NOW,
        )
        assert playback["coverage"] == "partial"
        assert "sfn_history" in playback["missing_sources"]

    def test_running_execution_expects_no_terminal_event(self):
        playback = compute_coverage(
            status="running",
            end_time=None,
            events=[_event("execution.started")],
            step_rows=[_step("transcode", status="running", source_event_id=None)],
            verified_at=NOW,
        )
        # Non-terminal steps and a missing terminal event are not gaps yet.
        assert playback["coverage"] == "complete"

    def test_partial_verifies_through_latest_event_only(self):
        playback = compute_coverage(
            status="succeeded",
            end_time="2026-08-08T22:05:00Z",
            events=[_event("execution.started", timestamp="2026-08-08T22:00:01Z")],
            step_rows=[],
            verified_at=NOW,
        )
        assert playback["coverage"] == "partial"
        assert playback["verified_through_at"] == "2026-08-08T22:00:01Z"


class TestVerifyExecution:
    def _handler(self):
        import pipelines.workers.playback_coverage_reconciler.handler as h

        return h

    def _repo_with(self, steps):
        repo = MagicMock()
        repo.list_step_executions.return_value = steps
        return repo

    def _os_with(self, state_doc, events):
        os_client = MagicMock()
        os_client.get.return_value = {"_source": state_doc}
        os_client.search.return_value = {"hits": {"hits": [{"_source": e} for e in events]}}
        return os_client

    def _state_doc(self, **extra):
        return {
            "tenant_id": TENANT,
            "execution_id": EXEC,
            "status": "succeeded",
            "end_time": "2026-08-08T22:05:00Z",
            **extra,
        }

    def test_patches_only_the_playback_object(self):
        h = self._handler()
        os_client = self._os_with(
            self._state_doc(),
            [_event("execution.started"), _event("execution.completed")],
        )
        playback = h.verify_execution(TENANT, EXEC, os_client=os_client, repo=self._repo_with([]))
        assert playback["coverage"] == "complete"
        call = os_client.update.call_args
        assert call.kwargs["index"] == "ml-pipeline-execution-state-write"
        assert call.kwargs["id"] == EXEC
        # ONLY the registered playback object — nothing else.
        assert set(call.kwargs["body"]["doc"].keys()) == {"playback"}

    def test_never_verifies_across_tenant_boundary(self):
        h = self._handler()
        os_client = self._os_with(self._state_doc(tenant_id="other-tenant"), [])
        result = h.verify_execution(TENANT, EXEC, os_client=os_client, repo=self._repo_with([]))
        assert result is None
        os_client.update.assert_not_called()

    def test_missing_state_document_is_tolerated(self):
        h = self._handler()
        os_client = MagicMock()
        os_client.get.side_effect = Exception("not found")
        result = h.verify_execution(TENANT, EXEC, os_client=os_client, repo=self._repo_with([]))
        assert result is None


class TestTriggerRouting:
    def _handler(self):
        import pipelines.workers.playback_coverage_reconciler.handler as h

        return h

    def test_fast_path_targets_from_domain_events(self):
        h = self._handler()
        records = [
            {
                "body": json.dumps(
                    {
                        "detail-type": "ExecutionCompleted",
                        "detail": {"tenant_id": TENANT, "execution_id": EXEC},
                    }
                )
            },
            {"body": "not json"},
            {"body": json.dumps({"detail": {"tenant_id": "", "execution_id": "x"}})},
        ]
        assert h._targets_from_records(records) == [(TENANT, EXEC)]

    def test_sweep_queries_unverified_terminal_executions(self):
        h = self._handler()
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        result = h.sweep(os_client, MagicMock())
        assert result == {"candidates": 0, "verified": 0}

        body = os_client.search.call_args.kwargs["body"]
        assert os_client.search.call_args.kwargs["index"] == ("ml-pipeline-execution-state-read")
        filters = body["query"]["bool"]["filter"][0]["terms"]["status_category"]
        assert set(filters) == {"terminal_success", "terminal_failure", "terminal_neutral"}
        shoulds = body["query"]["bool"]["should"]
        assert any("must_not" in s.get("bool", {}) for s in shoulds)  # never verified
        assert any(
            s.get("terms", {}).get("playback.coverage") == ["none", "partial"] for s in shoulds
        )


class TestSweepRetiresRunsItCannotComplete:
    """An execution reported once is retired and not re-reported."""

    def _h(self):
        import pipelines.workers.playback_coverage_reconciler.handler as h

        return h

    def _verify(self, h, playback_before=None, events=()):
        state_doc = {
            "tenant_id": TENANT,
            "execution_id": EXEC,
            "status": "succeeded",
            "end_time": "2026-08-08T22:05:00Z",
        }
        if playback_before is not None:
            state_doc["playback"] = playback_before
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [{"_source": e} for e in events]}}
        repo = MagicMock()
        repo.list_step_executions.return_value = []
        with patch.object(h, "metrics") as m:
            result = h.verify_execution(
                TENANT, EXEC, os_client=os_client, repo=repo, state_doc=state_doc
            )
        reported = sum(
            1
            for c in m.add_metric.call_args_list
            if c.kwargs["name"] == "PlaybackCoverageIncomplete"
        )
        return result, reported

    def test_metric_fires_once_on_the_retiring_verdict(self):
        h = self._h()
        cap = h._MAX_VERIFY_ATTEMPTS
        reports = []
        playback = None
        for _ in range(cap + 2):  # keep verifying past the cap, as a redelivery would
            result, reported = self._verify(h, playback)
            reports.append(reported)
            playback = {"verify_attempts": result["verify_attempts"]}
        assert sum(reports) == 1
        assert reports[cap - 1] == 1

    def test_sweep_excludes_runs_at_the_cap(self):
        h = self._h()
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        h.sweep(os_client, MagicMock())
        query = os_client.search.call_args.kwargs["body"]["query"]["bool"]
        assert query["must_not"] == [
            {"range": {"playback.verify_attempts": {"gte": h._MAX_VERIFY_ATTEMPTS}}}
        ]
        assert "playback.verify_attempts" in os_client.search.call_args.kwargs["body"]["_source"]

    def test_partial_that_later_completes_is_cleared(self):
        h = self._h()
        first, _ = self._verify(h)  # no events: none
        assert first["coverage"] == "none" and first["verify_attempts"] == 1
        done, reported = self._verify(
            h,
            {"verify_attempts": 1},
            events=[_event("execution.started"), _event("execution.completed")],
        )
        assert (done["coverage"], done["verify_attempts"], reported) == ("complete", 0, 0)

    def test_complete_run_is_never_reported(self):
        h = self._h()
        _, reported = self._verify(
            h, events=[_event("execution.started"), _event("execution.completed")]
        )
        assert reported == 0

    def test_attempts_are_written_with_the_playback_object(self):
        h = self._h()
        result, _ = self._verify(h, {"verify_attempts": 1})
        assert result["verify_attempts"] == 2
