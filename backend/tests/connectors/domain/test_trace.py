"""Single-object ingestion trace + outcome vocabulary + breaker view (pure)."""

from connectors.domain.trace import (
    BreakerState,
    BreakerView,
    OutcomeGroup,
    StepStatus,
    TraceSignals,
    TraceStage,
    build_ingestion_trace,
    classify_outcome,
)


def _stage(trace, stage: TraceStage):
    return next(s for s in trace.steps if s.stage == stage.value)


class TestClassifyOutcome:
    def test_became_an_asset(self):
        assert (
            classify_outcome(TraceSignals(asset_decision="new_asset"))
            == OutcomeGroup.BECAME_AN_ASSET
        )
        assert (
            classify_outcome(TraceSignals(asset_decision="new_version", resulting_asset_id="a"))
            == OutcomeGroup.BECAME_AN_ASSET
        )

    def test_idempotent_no_op(self):
        assert classify_outcome(TraceSignals(asset_decision="no_op")) == OutcomeGroup.IDEMPOTENT

    def test_held_pending_duplicate_review(self):
        assert classify_outcome(TraceSignals(pending_duplicate_review=True)) == OutcomeGroup.HELD

    def test_not_an_asset_by_design_prefix(self):
        assert (
            classify_outcome(TraceSignals(prefix_matched=False))
            == OutcomeGroup.NOT_AN_ASSET_BY_DESIGN
        )

    def test_not_an_asset_by_design_prevented(self):
        assert (
            classify_outcome(TraceSignals(asset_decision="prevented"))
            == OutcomeGroup.NOT_AN_ASSET_BY_DESIGN
        )

    def test_failed_wins(self):
        # An error dominates any decision.
        assert (
            classify_outcome(TraceSignals(asset_decision="new_asset", error_code="ACCESS_DENIED"))
            == OutcomeGroup.FAILED
        )


class TestBuildTrace:
    def test_happy_path_became_an_asset(self):
        trace = build_ingestion_trace(
            TraceSignals(
                origin="realtime",
                prefix_matched=True,
                media_type="video",
                fmt="mp4",
                grouping="standalone",
                checksum="deadbeef",
                asset_decision="new_asset",
                resulting_asset_id="ast-1",
            )
        )
        assert trace.outcome == OutcomeGroup.BECAME_AN_ASSET.value
        assert [s.status for s in trace.steps[:-1]] == [StepStatus.OK.value] * 4
        assert _stage(trace, TraceStage.OUTCOME).status == StepStatus.OK.value
        assert _stage(trace, TraceStage.OUTCOME).is_anchor is True  # anchor on outcome (no failure)
        assert "ast-1" in _stage(trace, TraceStage.OUTCOME).detail

    def test_prefix_rejected_short_circuits(self):
        trace = build_ingestion_trace(TraceSignals(prefix_matched=False))
        assert trace.outcome == OutcomeGroup.NOT_AN_ASSET_BY_DESIGN.value
        assert _stage(trace, TraceStage.PREFIX_CHECK).status == StepStatus.SKIPPED.value
        assert _stage(trace, TraceStage.CLASSIFIED).status == StepStatus.SKIPPED.value
        assert _stage(trace, TraceStage.ASSET_DECISION).status == StepStatus.SKIPPED.value

    def test_failure_anchors_the_failed_stage_with_taxonomy_error_text(self):
        trace = build_ingestion_trace(
            TraceSignals(
                prefix_matched=True,
                media_type="video",
                error_code="ASSET_SERVICE_UNAVAILABLE",
                failed_stage=TraceStage.ASSET_DECISION.value,
            )
        )
        assert trace.outcome == OutcomeGroup.FAILED.value
        decision = _stage(trace, TraceStage.ASSET_DECISION)
        assert decision.status == StepStatus.FAILED.value
        assert decision.is_anchor is True
        # Error text + retryability drawn from the shared taxonomy.
        assert decision.error_code == "ASSET_SERVICE_UNAVAILABLE"
        assert decision.retryability == "retryable"

    def test_pending_duplicate_review_is_held(self):
        trace = build_ingestion_trace(
            TraceSignals(prefix_matched=True, media_type="image", pending_duplicate_review=True)
        )
        assert trace.outcome == OutcomeGroup.HELD.value
        assert _stage(trace, TraceStage.ASSET_DECISION).status == StepStatus.HELD.value
        assert "duplicate review" in _stage(trace, TraceStage.OUTCOME).detail.lower()

    def test_trace_never_carries_secrets(self):
        # The trace is assembled from typed signals, so the no-secrets invariant holds.
        trace = build_ingestion_trace(TraceSignals(asset_decision="no_op"))
        assert trace.no_secrets is True


class TestBreakerView:
    def test_closed_allows_replay(self):
        view = BreakerView(state=BreakerState.CLOSED.value)
        assert view.replay_allowed is True
        assert view.label == "closed"

    def test_open_blocks_replay_and_labels_waiting(self):
        view = BreakerView(state=BreakerState.OPEN.value, waiting=3)
        assert view.replay_allowed is False
        assert view.label == "OPEN + 3 waiting"

    def test_half_open_allows_replay(self):
        view = BreakerView(state=BreakerState.HALF_OPEN.value)
        assert view.replay_allowed is True
        assert view.label == "half-open"


class TestAssembleTraceSignals:
    def test_prefix_reject_short_circuits(self):
        from connectors.domain.trace import assemble_trace_signals

        signals = assemble_trace_signals(prefix_matched=False, hr_item={"error_code": "X"})
        # A prefix reject wins — the object never reached classification/registration.
        assert signals.prefix_matched is False
        assert signals.error_code is None

    def test_human_review_item_drives_failure(self):
        from connectors.domain.trace import assemble_trace_signals

        signals = assemble_trace_signals(
            prefix_matched=True,
            hr_item={
                "error_code": "ASSET_SERVICE_ERROR",
                "failure_class": "processing",
                "origin": "sync",
            },
        )
        assert signals.error_code == "ASSET_SERVICE_ERROR"
        assert signals.failed_stage == TraceStage.ASSET_DECISION.value
        assert signals.origin == "sync"

    def test_classification_failure_maps_to_classified_stage(self):
        from connectors.domain.trace import assemble_trace_signals

        signals = assemble_trace_signals(
            prefix_matched=True,
            hr_item={
                "error_code": "UNRESOLVABLE_CLASSIFICATION",
                "failure_class": "classification",
            },
        )
        assert signals.failed_stage == TraceStage.CLASSIFIED.value

    def test_asset_hit_drives_success(self):
        from connectors.domain.trace import assemble_trace_signals

        signals = assemble_trace_signals(
            prefix_matched=True,
            asset_hit={"decision": "new_asset", "assetId": "ast-1", "mediaType": "video"},
        )
        assert signals.asset_decision == "new_asset"
        assert signals.resulting_asset_id == "ast-1"
        assert signals.media_type == "video"

    def test_step_to_dict_is_camel_case(self):
        from connectors.domain.trace import TraceStep, step_to_dict

        d = step_to_dict(TraceStep(stage="outcome", status="ok", error_code="X", is_anchor=True))
        assert d["errorCode"] == "X"
        assert d["isAnchor"] is True
