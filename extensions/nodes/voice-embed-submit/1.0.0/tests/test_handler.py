"""Building the embedding batch, and what happens to what cannot be embedded.

The interval arithmetic is pinned exhaustively in ``test_spans.py``. What is left here is
the policy built on top of it, and the assertion that matters most is that nothing is
silently dropped: an utterance too overlapped to voiceprint still carries transcript
text, so it comes back in ``skipped`` with a reason and the transcript keeps its words
unlabelled. Dropping it would delete speech; zero-filling it would give it a vector with
no direction, which attracts every neighbour in cosine space.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import (
    MAX_REGIONS,
    MIN_EMBEDDING_DURATION_SEC,
    MODELS_EVENT_SOURCE,
    build_regions,
    handler,
)
from node_middleware import NodeContractError, NodeInput
from regions import RegionError

_run = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "voice-embed-submit"
    instance_id: str = "n-embed"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _ctx(**config: Any) -> FakeCtx:
    ctx = FakeCtx(config=config)
    ctx.models.invoke.return_value = {"jobId": "job-1", "status": "queued"}
    return ctx


def _sentences(n: int = 3) -> list[dict[str, Any]]:
    return [
        {"id": f"s{i}", "start": float(i * 5), "end": float(i * 5 + 4), "text": f"t{i}"}
        for i in range(n)
    ]


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "audio_uri": "s3://bucket/asr.wav",
        "sentences": _sentences(),
        "overlap_regions": [],
    }
    data.update(overrides)
    return data


class TestTheFloorIsM2cv6s:
    def test_the_default_is_the_recorded_value(self) -> None:
        assert MIN_EMBEDDING_DURATION_SEC == 0.75

    def test_the_cap_is_the_apis_not_the_serving_images(self) -> None:
        """The premise of this test was wrong until a 61-minute asset proved it.

        It asserted 256, the serving image's cap. The MODELS SERVICE rejects first and lower:
        its Zod schema for `input.regions` ends `.max(200)`, so 201-256 regions die at the REST
        boundary with "Invalid request body" — naming neither the field nor the limit — and
        never reach the image. Any asset with 201-256 embeddable utterances failed there,
        PAST this node's own check, with nothing to point at.

        `extensions/nodes/tests/test_embed_region_grading_agrees.py` reads the number out of
        the schema, so this one only has to state which side wins.
        """
        assert MAX_REGIONS == 200


class TestBuildRegions:
    """Grading is exercised on the PURE function, which raises ``RegionError``.

    ``regions.py`` deliberately raises a plain ValueError subclass rather than the middleware's
    NodeContractError: it is shared byte-for-byte with ``voice-embed-batches`` and stays
    importable without the layer, so its arithmetic can be tested on its own. Each handler
    re-raises it as the contract error — asserted separately in the handler tests below, which
    is where the translation belongs. Same arrangement as ``windows.py`` in
    transcribe-speech-submit.
    """

    def test_a_clean_utterance_is_still_sent_as_spans(self) -> None:
        """One code path in the image, so the no-overlap case is not the untested one."""
        embeddable, skipped = build_regions(_sentences(1), [])
        assert embeddable == [
            {
                "id": "s0",
                "quality": "high",
                "start": 0.0,
                "end": 4.0,
                "spans": [[0.0, 4.0]],
            }
        ]
        assert skipped == []

    def test_it_carries_the_utterance_times(self) -> None:
        """`cluster-speakers` orders speaker labels by FIRST UTTERANCE so SPEAKER_00 is
        stable across runs — collect-entities keys personas on {assetId}:{speaker_id}, and
        a label that moved would mint a second persona for the same voice. A voiceprint
        carries no time of its own, so it has to come from here."""
        embeddable, _ = build_regions(
            [{"id": "s0", "start": 3.0, "end": 7.0}], [{"start": 4.0, "end": 5.0}]
        )
        # The times are the UTTERANCE's, not the surviving spans'.
        assert (embeddable[0]["start"], embeddable[0]["end"]) == (3.0, 7.0)
        assert embeddable[0]["spans"] == [[3.0, 4.0], [5.0, 7.0]]

    def test_an_overlap_in_the_middle_becomes_two_spans(self) -> None:
        embeddable, _ = build_regions(
            [{"id": "s0", "start": 0.0, "end": 5.0}], [{"start": 2.0, "end": 3.0}]
        )
        assert embeddable[0]["spans"] == [[0.0, 2.0], [3.0, 5.0]]

    def test_a_fully_overlapped_utterance_is_skipped_with_a_reason(self) -> None:
        """Not dropped: it still carries transcript text."""
        embeddable, skipped = build_regions(
            [{"id": "s0", "start": 2.0, "end": 4.0}], [{"start": 0.0, "end": 9.0}]
        )
        assert embeddable == []
        assert skipped[0]["id"] == "s0"
        assert skipped[0]["reason"] == "fully overlapped by another speaker"
        assert skipped[0]["retained_sec"] == 0.0

    def test_a_mostly_overlapped_utterance_is_graded_on_RETAINED_audio(self) -> None:
        """A 4 s sentence with 3.6 s overlapped has 0.4 s of usable voice. Treating it as
        4 s is how a voiceprint of two people gets built and believed.

        0.4 s is above the 0.30 s SOFT floor, so it is embedded as ``low`` rather than
        skipped — it cannot vote on the speaker count, but it can be assigned to the
        nearest centroid, which is how m2cv6 attributes a short reply.
        """
        embeddable, skipped = build_regions(
            [{"id": "s0", "start": 0.0, "end": 4.0}], [{"start": 0.2, "end": 3.8}]
        )
        assert skipped == []
        assert embeddable[0]["quality"] == "low"
        assert embeddable[0]["spans"] == [[0.0, 0.2], [3.8, 4.0]]

    def test_below_the_soft_floor_it_is_skipped_with_a_reason(self) -> None:
        """0.2 s of clean audio is below 0.30 s: no vector at all, and `cluster-speakers`
        places it by diarization overlap instead."""
        embeddable, skipped = build_regions(
            [{"id": "s0", "start": 0.0, "end": 4.0}], [{"start": 0.1, "end": 3.9}]
        )
        assert embeddable == []
        assert "0.200s of clean audio" in skipped[0]["reason"]
        assert "soft embedding floor" in skipped[0]["reason"]

    def test_every_utterance_appears_in_exactly_one_list(self) -> None:
        """So the collect step can account for all of them; an id in neither is a bug."""
        overlap = [{"start": 5.0, "end": 9.5}]
        embeddable, skipped = build_regions(_sentences(3), overlap)
        ids = {r["id"] for r in embeddable} | {r["id"] for r in skipped}
        assert ids == {"s0", "s1", "s2"}
        assert len(embeddable) + len(skipped) == 3

    def test_an_explicit_floor_selects_the_tier(self) -> None:
        """0.5 s is between the two floors, so the HIGH floor decides which tier it is —
        not whether it survives at all."""
        embeddable, skipped = build_regions(
            [{"id": "s0", "start": 0.0, "end": 0.5}], [], min_duration_sec=0.75
        )
        assert skipped == []
        assert embeddable[0]["quality"] == "low"

        # Lowering the HIGH floor below the default soft floor requires lowering that
        # too — the guard refuses an inverted pair, which the next test covers.
        embeddable, _ = build_regions(
            [{"id": "s0", "start": 0.0, "end": 0.5}],
            [],
            min_duration_sec=0.25,
            soft_min_duration_sec=0.1,
        )
        assert embeddable[0]["quality"] == "high"

    def test_raising_the_soft_floor_skips_what_it_excludes(self) -> None:
        _, skipped = build_regions(
            [{"id": "s0", "start": 0.0, "end": 0.5}],
            [],
            soft_min_duration_sec=0.6,
            min_duration_sec=0.75,
        )
        assert skipped[0]["id"] == "s0"

    def test_equal_floors_disable_the_soft_tier(self) -> None:
        """Documented as the way to turn the tier off, so it is asserted."""
        embeddable, skipped = build_regions(
            [{"id": "s0", "start": 0.0, "end": 0.5}, {"id": "s1", "start": 0.0, "end": 4.0}],
            [],
            soft_min_duration_sec=0.75,
            min_duration_sec=0.75,
        )
        assert [r["quality"] for r in embeddable] == ["high"]
        assert [r["id"] for r in skipped] == ["s0"]

    def test_an_inverted_pair_of_floors_is_refused(self) -> None:
        """Silently swapping them would mark every good embedding assignment-only and
        collapse the speaker count — a wrong answer with no error."""
        with pytest.raises(RegionError, match="soft_embedding_min_sec"):
            build_regions(_sentences(1), [], soft_min_duration_sec=1.0, min_duration_sec=0.75)

    def test_it_falls_back_to_positional_ids(self) -> None:
        embeddable, _ = build_regions([{"start": 0.0, "end": 4.0}], [])
        assert embeddable[0]["id"] == 0

    def test_malformed_overlap_entries_are_ignored_not_fatal(self) -> None:
        """The overlap timeline is upstream output; a stray entry must not fail a batch
        whose utterances are all fine."""
        embeddable, _ = build_regions(_sentences(1), [{"start": 1.0}, "nope", None])
        assert embeddable[0]["spans"] == [[0.0, 4.0]]

    def test_no_utterances_is_refused(self) -> None:
        with pytest.raises(RegionError, match="no utterances"):
            build_regions([], [])

    def test_an_utterance_missing_times_is_named_by_index(self) -> None:
        rows = _sentences(2)
        del rows[1]["end"]
        with pytest.raises(RegionError, match=r"utterances\[1\]"):
            build_regions(rows, [])


class TestTheGradingErrorReachesTheOperatorAsAContractError:
    """The translation `regions.py` deliberately leaves to the handler.

    `build_regions` raises a plain `RegionError` so the module stays layer-free and can be
    shared byte-for-byte with voice-embed-batches. If the handler ever stopped translating it,
    the middleware would classify it as an unexpected exception instead of a contract failure
    and the operator would get a stack trace rather than the sentence explaining what to fix.
    """

    def test_no_utterances_surfaces_as_a_contract_error(self) -> None:
        ctx = _ctx()
        with pytest.raises(NodeContractError, match="no utterances"):
            _run(ctx, NodeInput(data=_data(sentences=[])))

    def test_a_malformed_utterance_surfaces_as_a_contract_error(self) -> None:
        ctx = _ctx()
        with pytest.raises(NodeContractError, match=r"needs numeric start/end"):
            _run(ctx, NodeInput(data=_data(sentences=[{"id": 0, "start": 0.0}])))


class TestTheRequestItSends:
    def test_it_submits_async_in_the_embed_mode(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        _, kwargs = ctx.models.invoke.call_args
        assert kwargs["mode"] == "audio-embed"
        assert kwargs["async_"] is True

    def test_it_references_wespeaker_by_provider_pair(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        model, _ = ctx.models.invoke.call_args[0]
        assert model == {
            "providerId": "internal",
            "providerModelId": "wespeaker-voxceleb-resnet34-lm-onnx",
        }

    def test_it_forwards_the_SOFT_floor_and_the_spans(self) -> None:
        """The image's length check must be the LOW floor, or the low tier is rejected
        there and reappears as "the model declined to embed it" — the model's judgement
        blamed for our arithmetic. m2cv6 documents the same trap at its own
        `extract_embedding` call, which is why this asserts 0.30 and not 0.75."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        _, model_input = ctx.models.invoke.call_args[0]
        assert model_input["audioUri"] == "s3://bucket/asr.wav"
        assert model_input["minDurationSec"] == 0.30
        assert all("spans" in r for r in model_input["regions"])

    def test_it_carries_the_tier_in_metadata_not_to_the_model(self) -> None:
        """The model neither knows nor needs the tier; only clustering does."""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data()))
        _, model_input = ctx.models.invoke.call_args[0]

        assert all("quality" not in r for r in model_input["regions"])
        assert set(out.data["metadata"]["utterance_quality"].values()) <= {"high", "low"}

    def test_exclude_overlap_can_be_turned_off(self) -> None:
        """Recorded as a knob because m2cv6 sets it true; turning it off is a
        deliberate parity deviation, not a default."""
        ctx = _ctx(exclude_overlap=False)
        _run(ctx, NodeInput(data=_data(overlap_regions=[{"start": 0.0, "end": 99.0}])))
        _, model_input = ctx.models.invoke.call_args[0]
        assert len(model_input["regions"]) == 3

    def test_over_the_cap_is_refused_not_truncated(self) -> None:
        ctx = _ctx()
        with pytest.raises(NodeContractError, match="exceeds the 200"):
            _run(ctx, NodeInput(data=_data(sentences=_sentences(300))))

    def test_just_over_the_cap_is_refused_here_rather_than_by_the_api(self) -> None:
        """201 is the first count the API rejects, and the count this node used to let through.

        The whole value of the check is that it names the number; the API's own rejection does
        not.
        """
        ctx = _ctx()
        with pytest.raises(NodeContractError, match="201 utterances exceeds the 200"):
            _run(ctx, NodeInput(data=_data(sentences=_sentences(201))))


class TestTheHandleItEmits:
    def test_event_source_and_job_id_are_flat(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["event_source"] == MODELS_EVENT_SOURCE
        assert out.data["job_id"] == "job-1"
        assert "job_handle" not in out.data

    def test_skips_ride_along_for_the_collect_step(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data(overlap_regions=[{"start": 5.0, "end": 9.5}])))
        assert [s["id"] for s in out.data["skipped"]] == ["s1"]

    def test_the_metadata_lists_what_was_submitted(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["metadata"]["embeddable_ids"] == ["s0", "s1", "s2"]

    def test_nothing_embeddable_returns_a_null_handle_rather_than_submitting(self) -> None:
        """An empty batch would be refused by the image. A null handle lets the wait step
        pass through and the collect step still report the skips, so the transcript keeps
        the words unlabelled instead of the pipeline failing."""
        ctx = _ctx()
        out = _run(ctx, NodeInput(data=_data(overlap_regions=[{"start": 0.0, "end": 99.0}])))
        assert out.data["job_id"] is None
        assert out.data["event_source"] is None
        assert len(out.data["skipped"]) == 3
        ctx.models.invoke.assert_not_called()

    def test_a_response_without_a_job_id_is_refused(self) -> None:
        ctx = _ctx()
        ctx.models.invoke.return_value = {"status": "queued"}
        with pytest.raises(NodeContractError, match="Nothing can wait on it"):
            _run(ctx, NodeInput(data=_data()))


class TestInputResolution:
    def test_a_missing_audio_uri_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no s3:// audio URI"):
            _run(_ctx(), NodeInput(data=_data(audio_uri="")))

    def test_paths_are_configurable(self) -> None:
        ctx = _ctx(utterancesPath="split.rows", overlapPath="seg.overlap")
        data = {
            "audio_uri": "s3://b/a.wav",
            "split": {"rows": _sentences(2)},
            "seg": {"overlap": []},
        }
        out = _run(ctx, NodeInput(data=data))
        assert out.data["metadata"]["embeddable_ids"] == ["s0", "s1"]

    def test_a_non_numeric_floor_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be a number"):
            _run(_ctx(min_embedding_duration_sec="soon"), NodeInput(data=_data()))

    def test_a_negative_floor_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be >= 0"):
            _run(_ctx(min_embedding_duration_sec=-1), NodeInput(data=_data()))


class TestTheTimesCrossTheAsyncBoundary:
    def test_only_id_and_spans_go_to_the_model(self) -> None:
        """The image resolves audio from `spans`; sending start/end as well would leave two
        sources for the same thing with no stated winner."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_data()))
        _model, model_input = ctx.models.invoke.call_args[0]
        for region in model_input["regions"]:
            assert set(region) == {"id", "spans"}

    def test_the_times_ride_in_metadata_keyed_by_id(self) -> None:
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["metadata"]["utterance_times"] == {
            "s0": [0.0, 4.0],
            "s1": [5.0, 9.0],
            "s2": [10.0, 14.0],
        }

    def test_only_embeddable_utterances_get_times(self) -> None:
        """A skipped utterance has no vector to attach a time to."""
        out = _run(_ctx(), NodeInput(data=_data(overlap_regions=[{"start": 5.0, "end": 9.5}])))
        assert set(out.data["metadata"]["utterance_times"]) == {"s0", "s2"}


class TestWhereTheOverlapTimelineComesFrom:
    """`diarize-segment` is not this node's primary upstream — the sentences are.

    So the overlap timeline normally arrives as a whole-value template
    (``{{nodes.<alias>.output.overlap_regions}}``). The pipeline's resolver returns a REAL
    LIST for a config value that is a single reference rather than stringifying it
    (variable_resolver.resolve_value: "Check if the entire string is a single reference —
    return typed value, not stringified"), which is what makes that wiring possible at all.
    """

    def test_a_configured_list_is_used(self) -> None:
        ctx = _ctx(overlapRegions=[{"start": 5.0, "end": 9.5}])
        out = _run(ctx, NodeInput(data=_data()))
        assert [s["id"] for s in out.data["skipped"]] == ["s1"]

    def test_it_wins_over_the_data_path(self) -> None:
        """A pipeline that wires both should get the explicit reference, not whatever
        happened to ride along in the payload."""
        ctx = _ctx(overlapRegions=[{"start": 5.0, "end": 9.5}])
        out = _run(ctx, NodeInput(data=_data(overlap_regions=[])))
        assert [s["id"] for s in out.data["skipped"]] == ["s1"]

    def test_an_unresolved_template_is_refused_not_worked_around(self) -> None:
        """This test previously asserted the opposite, and its reasoning was the defect.

        It said falling back to the payload path "leaves the misconfiguration visible as
        un-excluded overlap". Un-excluded overlap is not visible: it produces a successful run
        whose voiceprints sit between speakers, which then merges or splits speakers with
        nothing in the output or the log to say why. The measured effect of exclusion is
        0.0876 → 0.0075 cosine, so this is the highest-consequence input the node has.

        A declared reference that did not resolve now refuses. A pipeline that wants the
        payload path sets ``overlapPath`` and leaves ``overlapRegions`` unset.
        """
        ctx = _ctx(overlapRegions="{{nodes.segment.output.overlap_regions}}")
        with pytest.raises(NodeContractError, match="overlapRegions did not resolve"):
            _run(ctx, NodeInput(data=_data(overlap_regions=[{"start": 5.0, "end": 9.5}])))

    def test_the_silent_case_that_motivated_the_guard(self) -> None:
        """Unresolved template AND nothing in the payload — the run used to succeed with
        every sentence embedded over its overlap."""
        ctx = _ctx(overlapRegions="{{nodes.segment.output.overlap_regions}}")
        data = _data()
        del data["overlap_regions"]
        with pytest.raises(NodeContractError, match="overlapRegions did not resolve"):
            _run(ctx, NodeInput(data=data))

    def test_a_configured_path_that_carries_nothing_is_refused(self) -> None:
        """Setting ``overlapPath`` declares intent, so an empty payload there is an error
        rather than 'no overlap to exclude'."""
        ctx = _ctx(overlapPath="vad.overlap")
        with pytest.raises(NodeContractError, match="overlapPath"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_resolved_non_list_is_refused(self) -> None:
        ctx = _ctx(overlapPath="overlap_regions")
        with pytest.raises(NodeContractError, match="not a list of"):
            _run(ctx, NodeInput(data=_data(overlap_regions="nope")))

    def test_nothing_declared_at_all_still_means_no_overlap(self) -> None:
        """A pipeline embedding utterances that have no overlap timeline is legitimate, so
        absence with nothing declared must not become an error."""
        ctx = _ctx()
        data = _data()
        del data["overlap_regions"]
        out = _run(ctx, NodeInput(data=data))
        assert out.data["skipped"] == []

    def test_exclude_overlap_false_beats_both(self) -> None:
        ctx = _ctx(exclude_overlap=False, overlapRegions=[{"start": 0.0, "end": 99.0}])
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["skipped"] == []

    def test_exclude_overlap_false_tolerates_an_unresolved_template(self) -> None:
        """Opting out deliberately is the documented escape hatch, so it must not trip the
        guard — otherwise the only way out of a broken reference is to fix the reference."""
        ctx = _ctx(exclude_overlap=False, overlapRegions="{{nodes.segment.output.overlap_regions}}")
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["skipped"] == []


class TestUtterancesByReference:
    """1.1.0: ``utterances`` as a value, read instead of ``utterancesPath``."""

    def test_the_value_wins_over_the_path(self) -> None:
        ctx = _ctx(utterances=_sentences(2), overlapRegions=[], audioUri="s3://bucket/a.wav")
        out = _run(ctx, NodeInput(data={"sentences": _sentences(3)})).data
        assert out["metadata"]["embeddable_ids"] == ["s0", "s1"]

    def test_an_unresolved_reference_is_refused(self) -> None:
        ctx = _ctx(utterances="{{nodes.speakers_plan.output.sentences}}", overlapRegions=[])
        with pytest.raises(NodeContractError, match="utterances did not resolve"):
            _run(ctx, NodeInput(data=_data()))
