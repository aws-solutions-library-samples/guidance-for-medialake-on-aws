"""What this node has to get right, and what would be invisible if it did not.

The model call itself is faked here; what is pinned is everything around it, because that
is where a silent wrong answer comes from:

* **Every frame reaches the model, or the call does not happen.** More frames than the
  prompt has slots is refused rather than truncated. A dropped frame does not error — it
  produces a plausible boundary judgement made on evidence nobody knows was missing.
* **The slots are objects keyed f0..fN.** The template compiler walks dicts only, so an
  array would render every media segment empty and the images would vanish while the call
  still succeeded and still billed.
* **No `messages` are ever sent.** The Models Service ignores `input.messages` when a
  prompt is compiled, so media passed there is dropped in silence.
* **The answer is reconciled against the window.** A shot the model skipped is carried as a
  gap, never fabricated; an id nobody asked about is dropped rather than attributed.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import (
    PROMPT_FRAME_CEILING,
    AnalyzeShotWindowError,
    ShotWindowAnswerError,
    handler,
)
from node_middleware import NodeContext, NodeInput, NodeTransientError

PROMPT = {"promptId": "shot-window-enrichment-prompt", "alias": "latest"}
MODEL = {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "a-vision-model"}


class FakeModels:
    """Records the invocation and replays a canned answer.

    Queued by default, because that is the node's only transport from 1.2.0: `invoke`
    answers with a job id and `get_job` carries the body. Every test around the call
    therefore runs through the real poll loop rather than past it.

    ``inline=True`` is the documented degenerate case — asking for async from a model with
    no async path answers inline instead — and the rest of the flags drive the job to each
    of its terminal states.
    """

    def __init__(
        self,
        documents: Any = None,
        *,
        raw: str | None = None,
        inline: bool = False,
        status_sequence: tuple[str, ...] = ("succeeded",),
        error: dict[str, Any] | None = None,
        omit_result: bool = False,
        finish_reason: str | None = None,
        omit_diagnostics: bool = False,
    ) -> None:
        self.documents = documents
        self.raw = raw
        self.inline = inline
        self.status_sequence = status_sequence
        self.error = error
        self.omit_result = omit_result
        #: ``diagnostics.finishReason``, as the Models Service reports it. ``"length"``
        #: is the provider saying it stopped at the cap (1.0.2).
        self.finish_reason = finish_reason
        #: A body with no ``diagnostics`` at all — an older service, or a hand-built
        #: body. 1.0.2 must keep 1.0.1's classification rather than guess.
        self.omit_diagnostics = omit_diagnostics
        self.calls: list[dict[str, Any]] = []
        self.job_reads: list[str] = []

    def _body(self) -> dict[str, Any]:
        text = self.raw if self.raw is not None else json.dumps({"shots": self.documents or []})
        body: dict[str, Any] = {
            "output": {"messages": [{"content": text}]},
            "provider": "bedrock",
            "usage": {"inputTokens": 17452, "outputTokens": 1759},
        }
        if not self.omit_diagnostics:
            body["diagnostics"] = {
                "invocationId": "inv-1",
                "finishReason": self.finish_reason if self.finish_reason is not None else "stop",
            }
        return body

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.inline:
            return self._body()
        return {"jobId": "job-1", "status": "QUEUED", "estimatedCompletionSeconds": 20}

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.job_reads.append(job_id)
        index = min(len(self.job_reads) - 1, len(self.status_sequence) - 1)
        status = self.status_sequence[index]
        job: dict[str, Any] = {"status": status}
        if status in {"failed", "error", "cancelled", "timed_out"}:
            job["error"] = self.error or {
                "code": "ProviderError",
                "message": "the provider said no",
            }
            return job
        if status in {"succeeded", "completed"} and not self.omit_result:
            job["result"] = self._body()
        return job


class FakeAttribution:
    """Records the attribution call, so a dropped one is visible.

    ``record_model_invocation_from_result`` is what lands this call's spend on the right
    prompt. Losing it changes nothing a caller can see — the node still returns the right
    answer — so it is asserted here rather than left to a code read.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, result: Any, **kwargs: Any) -> None:
        self.calls.append({"result": result, **kwargs})


def _ctx(config: dict[str, Any], models: FakeModels) -> Any:
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="analyze-shot-window",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        http=None,
        logger=logging.getLogger("test"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
        models=models,
    )
    ctx.record_model_invocation_from_result = FakeAttribution()
    return ctx


def frame(slot: str, shot_id: int, role: str = "REQUIRED") -> dict[str, Any]:
    return {
        "slot": slot,
        "shot_id": shot_id,
        "role": role,
        "label": f"--- shot_id {shot_id} [{role}] 00:00:00:00 -> 00:00:02:00 (2.0s) ---",
        "at_seconds": 1.0,
        "frame_ordinal": 5,
        "s3_uri": f"s3://bucket/frames/asset-1/frame_{shot_id:06d}.jpg",
    }


def window(
    shot_ids: list[int],
    *,
    context: int | None = None,
    index: int = 0,
    transcript: str | None = None,
) -> dict[str, Any]:
    frames = []
    if context is not None:
        frames.append(frame(f"f{len(frames)}", context, "CONTEXT"))
    for shot_id in shot_ids:
        frames.append(frame(f"f{len(frames)}", shot_id))
    payload = {
        "index": index,
        "shot_ids": shot_ids,
        "context_shot_id": context,
        "required_shot_ids": ",".join(map(str, shot_ids)),
        "image_blocks": len(frames),
        "frames": frames,
    }
    # Omitted entirely by default, which is what a `shot-window-plan` 2.0.0 window looks
    # like — the case that must still compile.
    if transcript is not None:
        payload["transcript"] = transcript
        payload["transcript_cue_count"] = len(transcript.splitlines())
    return payload


def doc(shot_id: int, *, starts: bool = False) -> dict[str, Any]:
    return {
        "shot_id": shot_id,
        "starts_new_scene": starts,
        "boundary_reason": "location_change" if starts else "continues_previous",
        "description": "Two people talk in an office.",
        "camera_shot_type": "medium",
        "setting": "office",
        "time_of_day": "day",
        "sentiment": "neutral",
        "texts_on_screen": [],
        "unreadable_text_present": False,
        "brands": [],
        "named_entities": [],
        "notable": [],
    }


@pytest.fixture(autouse=True)
def _fake_presign(monkeypatch: pytest.MonkeyPatch) -> None:
    """Presigning is S3, not a model — faked so every test runs offline."""

    class _S3:
        @staticmethod
        def generate_presigned_url(**kwargs: Any) -> str:
            params = kwargs["Params"]
            return f"https://signed.invalid/{params['Bucket']}/{params['Key']}?sig=x"

    monkeypatch.setattr(handler_module, "_get_s3_client", lambda: _S3())
    monkeypatch.setattr(handler_module, "_s3_client", None)


def run_ctx(
    win: dict[str, Any], models: FakeModels, **overrides: Any
) -> tuple[Any, dict[str, Any]]:
    """Like :func:`run`, but hands back the context so attribution can be inspected."""
    config = {"prompt": PROMPT, "model": MODEL, **overrides}
    ctx = _ctx(config, models)
    out = handler.__wrapped__(ctx, NodeInput(data={"items": [win]}))
    return ctx, out.data


def run(win: dict[str, Any], models: FakeModels, **overrides: Any) -> dict[str, Any]:
    return run_ctx(win, models, **overrides)[1]


class TestTheSlotsTheModelActuallyReceives:
    def test_frames_and_labels_are_objects_keyed_by_slot(self) -> None:
        """Objects, not arrays: `{{frames.0}}` on a list renders empty and the image
        vanishes while the call still succeeds and still bills."""
        models = FakeModels([doc(1), doc(2)])
        run(window([1, 2], context=0), models)
        slots = models.calls[0]["prompt"]["slots"]
        assert isinstance(slots["frames"], dict)
        assert isinstance(slots["labels"], dict)
        assert sorted(slots["frames"]) == ["f0", "f1", "f2"]
        assert sorted(slots["labels"]) == ["f0", "f1", "f2"]

    def test_every_frame_is_presigned_to_an_https_url(self) -> None:
        """A provider cannot fetch s3://; the Models Service would substitute a text
        apology and the model would answer about frames it never saw."""
        models = FakeModels([doc(1)])
        run(window([1]), models)
        for url in models.calls[0]["prompt"]["slots"]["frames"].values():
            assert url.startswith("https://")

    def test_labels_and_frames_share_their_keys_exactly(self) -> None:
        """A label without its frame, or the reverse, misattributes every image after it."""
        models = FakeModels([doc(1), doc(2)])
        run(window([1, 2], context=0), models)
        slots = models.calls[0]["prompt"]["slots"]
        assert set(slots["frames"]) == set(slots["labels"])

    def test_the_window_metadata_slots_are_strings(self) -> None:
        models = FakeModels([doc(7)])
        run(window([7], context=6, index=3), models)
        slots = models.calls[0]["prompt"]["slots"]
        assert slots["window_index"] == "3"
        assert slots["required_shot_ids"] == "7"
        assert slots["context_shot_id"] == "6"

    def test_the_first_window_says_none_for_its_context(self) -> None:
        """'none' rather than an empty string: the prompt prints it, and an empty value
        reads as a missing slot rather than as an absent context."""
        models = FakeModels([doc(1)])
        run(window([1]), models)
        assert models.calls[0]["prompt"]["slots"]["context_shot_id"] == "none"

    def test_the_transcript_is_passed_through_verbatim(self) -> None:
        """Passed, not re-rendered. `shot-window-plan` 2.1.0 already wrote it in the frame
        labels' time format, and the model aligns a cue to a shot by comparing the two —
        so a second formatter here would be a second place the times could drift."""
        block = "[12.00s -> 13.50s] spk_0: we should go inside"
        models = FakeModels([doc(1)])
        run(window([1], transcript=block), models)
        assert models.calls[0]["prompt"]["slots"]["transcript"] == block

    def test_a_silent_window_sends_an_empty_transcript_rather_than_omitting_it(self) -> None:
        """The prompt's transcript segment is conditional, so empty renders nothing and
        the judgement is the pictures-only one."""
        models = FakeModels([doc(1)])
        run(window([1], transcript=""), models)
        assert models.calls[0]["prompt"]["slots"]["transcript"] == ""

    def test_a_window_from_the_previous_planner_still_compiles(self) -> None:
        """A `shot-window-plan` 2.0.0 window carries no `transcript` key at all. Defaulted
        to empty rather than left absent: an unresolved `{{transcript}}` renders the
        literal placeholder into the prompt instead of nothing."""
        models = FakeModels([doc(1)])
        win = window([1])
        assert "transcript" not in win
        run(win, models)
        assert models.calls[0]["prompt"]["slots"]["transcript"] == ""

    def test_no_messages_are_ever_sent(self) -> None:
        """`input.messages` is ignored when a prompt is compiled, so anything put there is
        dropped in silence — including media."""
        models = FakeModels([doc(1)])
        run(window([1]), models)
        assert "messages" not in models.calls[0]["input"]

    def test_max_tokens_rides_on_input_not_the_prompt(self) -> None:
        models = FakeModels([doc(1)])
        run(window([1]), models, maxTokens=1234)
        assert models.calls[0]["input"]["maxTokens"] == 1234

    def test_zero_max_tokens_leaves_the_provider_to_decide(self) -> None:
        models = FakeModels([doc(1)])
        run(window([1]), models, maxTokens=0)
        assert "maxTokens" not in models.calls[0]["input"]

    def test_the_prompt_reference_is_passed_through(self) -> None:
        models = FakeModels([doc(1)])
        run(window([1]), models)
        ref = models.calls[0]["prompt"]["promptRef"]
        assert ref == {"promptId": PROMPT["promptId"], "alias": "latest"}


class TestTheCeiling:
    def test_more_frames_than_the_prompt_declares_is_refused(self) -> None:
        """Refused, never truncated: the tail would be dropped and the boundary judged on
        evidence nobody knows is missing."""
        win = window(list(range(PROMPT_FRAME_CEILING + 1)))
        models = FakeModels([])
        with pytest.raises(AnalyzeShotWindowError, match=str(PROMPT_FRAME_CEILING)):
            run(win, models)
        assert models.calls == [], "the model must not be called at all"

    def test_exactly_the_ceiling_is_allowed(self) -> None:
        ids = list(range(PROMPT_FRAME_CEILING))
        models = FakeModels([doc(i) for i in ids])
        data = run(window(ids), models)
        assert data["frame_count"] == PROMPT_FRAME_CEILING


class TestReconcilingTheAnswer:
    def test_documents_come_back_in_the_asked_order(self) -> None:
        models = FakeModels([doc(3), doc(1), doc(2)])  # model answered out of order
        data = run(window([1, 2, 3]), models)
        assert [d["shot_id"] for d in data["shot_documents"]] == [1, 2, 3]

    def test_a_skipped_shot_is_carried_as_a_gap_not_fabricated(self) -> None:
        models = FakeModels([doc(1), doc(3)])
        data = run(window([1, 2, 3]), models)
        assert data["missing_shot_ids"] == [2]
        assert [d["shot_id"] for d in data["shot_documents"]] == [1, 3]

    def test_an_id_nobody_asked_about_is_dropped_and_reported(self) -> None:
        """It cannot be placed on any scene, and keeping it would attribute a description
        to a shot that never got one."""
        models = FakeModels([doc(1), doc(99)])
        data = run(window([1, 2]), models)
        assert data["unexpected_shot_ids"] == [99]
        assert [d["shot_id"] for d in data["shot_documents"]] == [1]

    def test_the_context_shot_is_unexpected_if_reported(self) -> None:
        """The prompt forbids reporting it; a document for it means the instruction was
        not followed and the answer must not silently absorb it."""
        models = FakeModels([doc(0), doc(1)])
        data = run(window([1], context=0), models)
        assert data["unexpected_shot_ids"] == [0]

    def test_a_duplicate_id_is_counted_once(self) -> None:
        models = FakeModels([doc(1), doc(1)])
        data = run(window([1, 2]), models)
        assert len(data["shot_documents"]) == 1
        assert data["unexpected_shot_ids"] == [1]

    def test_reporting_none_of_the_asked_shots_raises(self) -> None:
        """Retryable from 1.2.0: the window was asked correctly and the model answered
        about the wrong shots, which another sampling may get right."""
        models = FakeModels([doc(50), doc(51)])
        with pytest.raises(ShotWindowAnswerError, match="none of the"):
            run(window([1, 2]), models)


class TestParsingTheAnswer:
    def test_a_fenced_answer_is_tolerated(self) -> None:
        """`degrade_to_prompt_instruction` is the declared fallback, and an instructed
        model commonly wraps its JSON."""
        models = FakeModels(raw="```json\n" + json.dumps({"shots": [doc(1)]}) + "\n```")
        data = run(window([1]), models)
        assert data["shot_documents"][0]["shot_id"] == 1

    def test_a_non_json_answer_raises_with_the_head_quoted(self) -> None:
        models = FakeModels(raw="I'm sorry, I cannot help with that.")
        with pytest.raises(ShotWindowAnswerError, match="not JSON"):
            run(window([1]), models)

    def test_an_empty_answer_raises(self) -> None:
        models = FakeModels(raw="   ")
        with pytest.raises(ShotWindowAnswerError, match="empty"):
            run(window([1]), models)

    def test_an_answer_without_a_shots_array_raises(self) -> None:
        models = FakeModels(raw=json.dumps({"result": "ok"}))
        with pytest.raises(ShotWindowAnswerError, match="shots"):
            run(window([1]), models)

    @pytest.mark.parametrize("wrapper", ["$", "$PARAMETER_NAME", "response", "result"])
    def test_a_single_key_envelope_is_unwrapped(self, wrapper: str) -> None:
        """Both wrapper spellings below were produced by Claude Sonnet 4.5 in ONE 12-window
        run, on windows 4 and 8, while the other ten answered flat. The payload inside was
        entirely correct — real shot ids, descriptions and boundary flags.

        `$PARAMETER_NAME` is the placeholder name from the output schema, so this is the
        structured-output path emitting the wrapper instead of unwrapping it. Refusing the
        answer threw away correct work, and two of twelve is 16.7% against a Map that
        tolerates 10% — so it cost the whole run.
        """
        models = FakeModels(raw=json.dumps({wrapper: {"shots": [doc(1, starts=True)]}}))
        data = run(window([1]), models)
        assert data["shot_documents"][0]["shot_id"] == 1
        assert data["shot_documents"][0]["starts_new_scene"] is True

    def test_the_unwrap_is_announced(self, caplog: pytest.LogCaptureFixture) -> None:
        models = FakeModels(raw=json.dumps({"$": {"shots": [doc(1)]}}))
        with caplog.at_level(logging.WARNING):
            run(window([1]), models)
        logged = [r for r in caplog.records if "unwrapped" in r.message]
        assert logged, "the unwrap happened silently"
        assert logged[0].wrapper_key == "$"
        assert logged[0].value_type == "dict"

    def test_a_flat_answer_is_untouched(self) -> None:
        models = FakeModels([doc(1)])
        data = run(window([1]), models)
        assert data["shot_documents"][0]["shot_id"] == 1

    def test_a_single_key_object_without_shots_is_still_refused(self) -> None:
        """Narrow on purpose: an answer that is merely wrong must still fail."""
        models = FakeModels(raw=json.dumps({"$": {"analysis": "no shots here"}}))
        with pytest.raises(ShotWindowAnswerError, match="no 'shots' array"):
            run(window([1]), models)

    def test_a_multi_key_answer_is_not_unwrapped(self) -> None:
        models = FakeModels(raw=json.dumps({"a": {"shots": [doc(1)]}, "b": 1}))
        with pytest.raises(ShotWindowAnswerError, match="no 'shots' array"):
            run(window([1]), models)

    def test_a_wrapper_holding_a_non_list_shots_is_refused(self) -> None:
        models = FakeModels(raw=json.dumps({"$": {"shots": "not a list"}}))
        with pytest.raises(ShotWindowAnswerError, match="no 'shots' array"):
            run(window([1]), models)

    # -- 1.3.1: the wrapper value is a STRING carrying tool-use scaffolding ----------
    #
    # OBSERVED, and it cost a whole 35-window run. Five windows answered:
    #
    #   {"$parameter": "<parameter name=\"shots\">[\n  {\"shot_id\": 0, …}]"}
    #
    # 5 of 35 is 14.3% against a 10% tolerance, so the execution failed having paid for
    # every window — and the documents inside those five answers were perfectly good. The
    # 1.2.0 unwrap could not help: it requires the value to be a dict, and this is a str.

    def test_a_string_wrapper_with_an_opening_tag_is_unwrapped(self) -> None:
        """The exact observed shape, closing tag absent as it was in the real answers."""
        arr = json.dumps([doc(1, starts=True)])
        raw = json.dumps({"$parameter": f'<parameter name="shots">{arr}'})
        data = run(window([1]), FakeModels(raw=raw))
        assert data["shot_documents"][0]["shot_id"] == 1
        assert data["shot_documents"][0]["starts_new_scene"] is True

    def test_a_closing_tag_is_tolerated(self) -> None:
        arr = json.dumps([doc(1)])
        raw = json.dumps({"$p": f'<parameter name="shots">{arr}</parameter>'})
        assert run(window([1]), FakeModels(raw=raw))["shot_documents"][0]["shot_id"] == 1

    def test_trailing_scaffolding_after_the_array_is_tolerated(self) -> None:
        """Why `raw_decode` and not `loads`: a strict parse of the whole string fails on
        exactly the answers this exists to rescue."""
        arr = json.dumps([doc(1)])
        raw = json.dumps({"$p": f'<parameter name="shots">{arr}</parameter>\n</invoke>'})
        assert run(window([1]), FakeModels(raw=raw))["shot_documents"][0]["shot_id"] == 1

    def test_a_bare_array_in_the_string_is_taken_as_the_shots_list(self) -> None:
        """The stripped tag already said `name="shots"`, so the model emitted the VALUE
        without the key. Accepting it is what makes the observed answers usable."""
        raw = json.dumps({"$p": json.dumps([doc(4), doc(5)])})
        ids = [d["shot_id"] for d in run(window([4, 5]), FakeModels(raw=raw))["shot_documents"]]
        assert ids == [4, 5]

    def test_a_string_holding_a_full_object_is_unwrapped(self) -> None:
        raw = json.dumps({"$p": json.dumps({"shots": [doc(1)]})})
        assert run(window([1]), FakeModels(raw=raw))["shot_documents"][0]["shot_id"] == 1

    def test_the_string_unwrap_is_announced_with_its_value_type(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """So a run says which variant it hit — three wrapper spellings have been seen and
        the next provider will differ again."""
        arr = json.dumps([doc(1)])
        raw = json.dumps({"$parameter": f'<parameter name="shots">{arr}'})
        with caplog.at_level(logging.WARNING):
            run(window([1]), FakeModels(raw=raw))
        logged = [r for r in caplog.records if "unwrapped" in r.message]
        assert logged and logged[0].value_type == "str"
        assert logged[0].wrapper_key == "$parameter"

    @pytest.mark.parametrize(
        "value",
        [
            "I could not read the frames.",
            '<parameter name="shots">not json at all',
            "",
            '<parameter name="shots">{"notshots": []}',
        ],
    )
    def test_a_string_that_is_not_a_wrapped_answer_is_still_refused(self, value: str) -> None:
        """Still narrow. A string wrapper must not become a way for any answer to pass."""
        with pytest.raises(ShotWindowAnswerError, match="no 'shots' array"):
            run(window([1]), FakeModels(raw=json.dumps({"$p": value})))

    def test_a_flat_answer_wins_over_a_wrapper_shaped_sibling(self) -> None:
        """`shots` at the top level is the contract; nothing else is consulted."""
        models = FakeModels(raw=json.dumps({"shots": [doc(1)], "$": {"shots": [doc(2)]}}))
        data = run(window([1]), models)
        assert [d["shot_id"] for d in data["shot_documents"]] == [1]

    def test_the_failure_names_the_keys_that_did_arrive(self) -> None:
        """The 1.1.0 message said only that `shots` was absent. Two windows of a
        26-window run died on it and there was nothing to go on."""
        models = FakeModels(raw=json.dumps({"analysis": [], "notes": "x"}))
        with pytest.raises(ShotWindowAnswerError, match=r"analysis.*notes|notes.*analysis"):
            run(window([1]), models)

    # -- 1.0.1: `shots` is present and its value is the whole object again, as a STRING --
    #
    # MEASURED on `anthropic.claude-sonnet-5`, a whole 36-window run:
    #
    #   {"shots": "{\"shots\":[{\"shot_id\":155,\"starts_new_scene\":false, …}]}"}
    #
    # 34 windows reached, 6 attempts each, 199 unusable answers and 199 of THIS shape —
    # not one of any other. Every payload inside was correct, so the run was lost to one
    # level of packaging after paying for every window. Unlike the 1.2.0 and 1.3.1
    # variants this one has its own `shots` key, which is exactly the condition
    # `_unwrap_envelope` refuses on, so it needed a new branch rather than new parsing.

    def test_the_double_encoded_answer_is_decoded(self) -> None:
        """The exact observed shape: the right key, the whole object serialised inside."""
        raw = json.dumps({"shots": json.dumps({"shots": [doc(1, starts=True), doc(2)]})})
        data = run(window([1, 2]), FakeModels(raw=raw))
        assert [d["shot_id"] for d in data["shot_documents"]] == [1, 2]
        assert data["shot_documents"][0]["starts_new_scene"] is True

    def test_a_double_encoded_bare_array_is_taken_as_the_list(self) -> None:
        """The key already said `shots`, so a serialised array needs no second key."""
        raw = json.dumps({"shots": json.dumps([doc(4), doc(5)])})
        data = run(window([4, 5]), FakeModels(raw=raw))
        assert [d["shot_id"] for d in data["shot_documents"]] == [4, 5]

    def test_scaffolding_inside_the_double_encoded_value_is_tolerated(self) -> None:
        """Reusing `_parse_wrapped_string` is the point: the tag stripping and the
        `raw_decode` that the 1.3.1 variant needed apply here unchanged."""
        arr = json.dumps([doc(1)])
        raw = json.dumps({"shots": f'<parameter name="shots">{arr}</parameter>\n</invoke>'})
        assert run(window([1]), FakeModels(raw=raw))["shot_documents"][0]["shot_id"] == 1

    def test_the_decode_is_announced(self, caplog: pytest.LogCaptureFixture) -> None:
        """A provider that double-encodes is a fact about a run worth seeing — silence
        here would hide the next model that starts doing it."""
        encoded = json.dumps({"shots": [doc(1), doc(2)]})
        with caplog.at_level(logging.WARNING):
            run(window([1, 2]), FakeModels(raw=json.dumps({"shots": encoded})))
        logged = [r for r in caplog.records if "double-encoded" in r.message]
        assert logged, "the decode happened silently"
        assert logged[0].encoded_chars == len(encoded)
        assert logged[0].documents == 2

    @pytest.mark.parametrize(
        "value",
        [
            "I could not read the frames.",
            "",
            '{"shots":[{"shot_id":1,',  # truncated: raw_decode cannot close the array
            json.dumps({"notshots": []}),
            json.dumps({"shots": "still not a list"}),
        ],
    )
    def test_an_undecodable_string_value_is_still_refused(self, value: str) -> None:
        """Narrow, and the truncated case is the one that matters: inventing a partial
        shot list would hand `assemble-scenes` a window it cannot account for."""
        with pytest.raises(ShotWindowAnswerError, match="no 'shots' array"):
            run(window([1]), FakeModels(raw=json.dumps({"shots": value})))


class TestRefusals:
    def test_a_missing_window_raises(self) -> None:
        models = FakeModels([])
        with pytest.raises(AnalyzeShotWindowError, match="no window object"):
            handler.__wrapped__(
                _ctx({"prompt": PROMPT, "model": MODEL}, models), NodeInput(data={})
            )

    def test_a_frameless_window_raises(self) -> None:
        models = FakeModels([])
        win = window([1])
        win["frames"] = []
        with pytest.raises(AnalyzeShotWindowError, match="no frames"):
            run(win, models)

    def test_a_window_naming_no_shots_raises(self) -> None:
        models = FakeModels([])
        win = window([1])
        win["shot_ids"] = []
        with pytest.raises(AnalyzeShotWindowError, match="no required shot_ids"):
            run(win, models)

    def test_a_missing_prompt_id_raises(self) -> None:
        models = FakeModels([doc(1)])
        with pytest.raises(AnalyzeShotWindowError, match="promptId"):
            handler.__wrapped__(
                _ctx({"prompt": {}, "model": MODEL}, models),
                NodeInput(data={"items": [window([1])]}),
            )

    def test_an_unfetchable_frame_uri_raises(self) -> None:
        models = FakeModels([doc(1)])
        win = window([1])
        win["frames"][0]["s3_uri"] = "/tmp/frame.jpg"
        with pytest.raises(AnalyzeShotWindowError, match="s3:// or https://"):
            run(win, models)

    def test_a_frame_without_a_slot_key_raises(self) -> None:
        models = FakeModels([doc(1)])
        win = window([1])
        win["frames"][0]["slot"] = ""
        with pytest.raises(AnalyzeShotWindowError, match="no slot key"):
            run(win, models)

    def test_an_https_frame_passes_through_unsigned(self) -> None:
        models = FakeModels([doc(1)])
        win = window([1])
        win["frames"][0]["s3_uri"] = "https://cdn.invalid/frame.jpg"
        run(win, models)
        assert models.calls[0]["prompt"]["slots"]["frames"]["f0"] == "https://cdn.invalid/frame.jpg"


class TestTheTransport:
    """The call is always queued; the only question is who waits for it.

    API Gateway's 29s ceiling is a hard service limit, and a multi-image window exceeds
    it: 22-image windows measured p50 29.1s with 12 of 23 dying as 504 while the Models
    Service reported — and billed — every one as a success.
    """

    def test_the_invocation_is_always_queued(self) -> None:
        models = FakeModels([doc(1)])
        run(window([1]), models)
        assert models.calls[0]["async_"] is True

    def test_it_is_queued_even_when_no_hand_off_is_configured(self) -> None:
        models = FakeModels([doc(1)])
        run(window([1]), models, **{"async": False})
        assert models.calls[0]["async_"] is True

    def test_the_job_is_polled_to_completion_and_the_documents_returned(self) -> None:
        models = FakeModels([doc(1)], status_sequence=("queued", "running", "succeeded"))
        data = run(window([1]), models)
        assert models.job_reads == ["job-1", "job-1", "job-1"]
        assert data["shot_documents"][0]["shot_id"] == 1
        assert data["job_id"] == "job-1"

    def test_the_step_stays_synchronous_from_the_pipelines_point_of_view(self) -> None:
        """No job handle leaks out: `assemble-scenes` reads `shot_documents`, and a
        handle in its place is what it refuses with 'carries a job handle, not
        documents'."""
        models = FakeModels([doc(1)])
        data = run(window([1]), models)
        assert "job_handle" not in data
        assert "shot_documents" in data

    def test_an_inline_answer_is_accepted(self) -> None:
        """Asking for async from a model with no async path answers inline instead — a
        success, and the body is the same shape the job would have carried."""
        models = FakeModels([doc(1)], inline=True)
        data = run(window([1]), models)
        assert models.job_reads == []
        assert data["shot_documents"][0]["shot_id"] == 1
        assert data["job_id"] is None

    def test_a_failed_job_raises_and_names_the_provider_error(self) -> None:
        models = FakeModels(
            status_sequence=("failed",), error={"code": "Throttled", "message": "slow down"}
        )
        with pytest.raises(ShotWindowAnswerError, match="Throttled.*slow down"):
            run(window([1]), models)

    def test_a_job_with_no_result_raises(self) -> None:
        models = FakeModels([doc(1)], omit_result=True)
        with pytest.raises(ShotWindowAnswerError, match="neither 'result'"):
            run(window([1]), models)

    def test_the_wait_is_bounded_and_the_timeout_is_the_nodes_own(self) -> None:
        """Bounded below the Lambda deadline AND the middleware's SIGALRM guard, so an
        overrun is this node's retryable error rather than the generic guard error."""
        models = FakeModels([doc(1)], status_sequence=("running",))
        clock = {"t": 0.0}
        slept: list[float] = []

        def _monotonic() -> float:
            return clock["t"]

        def _sleep(seconds: float) -> None:
            slept.append(seconds)
            clock["t"] += seconds

        with pytest.raises(ShotWindowAnswerError, match="did not finish within 30s"):
            handler_module._poll_job(
                _ctx({}, models),
                "job-1",
                interval_seconds=5.0,
                max_wait_seconds=30.0,
                sleep_fn=_sleep,
                monotonic_fn=_monotonic,
            )
        assert slept == [5.0] * 6

    def test_the_poll_budget_is_configurable(self) -> None:
        models = FakeModels([doc(1)])
        ctx, _ = run_ctx(window([1]), models, pollIntervalSeconds=1, maxWaitSeconds=90)
        assert handler_module._resolve_wait_budget(ctx.config) == (1.0, 90.0)

    def test_a_nonsense_budget_falls_back_to_the_defaults(self) -> None:
        assert handler_module._resolve_wait_budget({"maxWaitSeconds": "soon"}) == (
            handler_module._POLL_INTERVAL_SECONDS,
            handler_module._MAX_WAIT_SECONDS,
        )
        assert handler_module._resolve_wait_budget({"pollIntervalSeconds": 0}) == (
            handler_module._POLL_INTERVAL_SECONDS,
            handler_module._MAX_WAIT_SECONDS,
        )


class TestTheHandOff:
    """`async: true` still exists, for use OUTSIDE a Map where a wait node can follow."""

    def test_it_emits_a_job_handle(self) -> None:
        models = FakeModels()
        data = run(window([1]), models, **{"async": True})
        assert data["job_handle"]["jobId"] == "job-1"
        assert models.job_reads == []

    def test_it_refuses_to_hand_off_an_inline_answer(self) -> None:
        """A handle is what a wait node follows. An inline answer is not one, and passing
        it on parks that node on an empty job until its deadline."""
        models = FakeModels([doc(1)], inline=True)
        with pytest.raises(ShotWindowAnswerError, match="answered inline"):
            run(window([1]), models, **{"async": True})


class TestWhichFailuresAreRetried:
    """The split that cost the first complete run.

    `AnalyzeShotWindowError` derives from `ValueError`, which the middleware maps to
    `NodePermanentError`, which the retry taxonomy emits first as `MaxAttempts: 0`.
    1.1.0 raised it for model-answer problems too, so a nondeterministic answer was never
    re-asked: two of 26 windows were lost, the Map tolerated them at 7.7%, and
    `assemble-scenes` then refused to close a lane over shots it could not account for.
    """

    @pytest.mark.parametrize(
        "models",
        [
            FakeModels(raw="not json at all"),
            FakeModels(raw=json.dumps({"no_shots_here": True})),
            FakeModels(raw="   "),
            FakeModels(status_sequence=("failed",)),
            FakeModels(raw=json.dumps({"shots": [doc(99)]})),
        ],
        ids=["not-json", "no-shots-key", "empty", "job-failed", "wrong-shots"],
    )
    def test_an_unusable_answer_is_retryable(self, models: FakeModels) -> None:
        with pytest.raises(ShotWindowAnswerError) as excinfo:
            run(window([1]), models)
        assert isinstance(excinfo.value, NodeTransientError)
        assert getattr(type(excinfo.value), "retryable", None) is True

    @pytest.mark.parametrize(
        "mutate,match",
        [
            (lambda w: w.update(frames=[]), "no frames"),
            (lambda w: w.update(shot_ids=[]), "no required shot_ids"),
            (lambda w: w["frames"][0].update(s3_uri="/tmp/f.jpg"), "s3:// or https://"),
            (lambda w: w["frames"][0].update(slot=""), "no slot key"),
        ],
        ids=["frameless", "no-shot-ids", "bad-uri", "no-slot"],
    )
    def test_a_deterministic_problem_is_not_retryable(self, mutate: Any, match: str) -> None:
        """These answer the same way on every attempt; retrying only spends the money
        again."""
        win = window([1])
        mutate(win)
        with pytest.raises(AnalyzeShotWindowError, match=match) as excinfo:
            run(win, FakeModels([doc(1)]))
        assert isinstance(excinfo.value, ValueError)
        assert not isinstance(excinfo.value, NodeTransientError)


class TestAnAnswerCutOffAtTheCap:
    """1.0.2: `finishReason == "length"` is unusable AND invariant under retry.

    The distinction is not stylistic. `ModelsClient` keys the job on
    `(execution_id, node_id, chunk_index, call_index)` so a Step Functions retry is handed
    back the job already in flight — measured as 199 attempts billed as 36 calls with
    byte-identical answer length across all six attempts of a window. A re-ask is a replay,
    not a fresh roll, so an answer that stopped at the cap cannot come back different.

    Observed on the 17:23 run: windows 13 and 22 of 36 died at 8023 characters against
    `maxTokens: 8000`, cut mid-key inside a `texts_on_screen` array, then failed five more
    times each on the one cached answer.
    """

    #: The real shape: double-encoded (1.0.1) and cut mid-key, so the inner array never
    #: closes and `raw_decode` cannot rescue it.
    TRUNCATED = json.dumps(
        {"shots": '[\n{"shot_id":1,"starts_new_scene":false,"description":"A room.","texts_'}
    )

    def test_truncation_is_permanent(self) -> None:
        models = FakeModels(raw=self.TRUNCATED, finish_reason="length")
        with pytest.raises(AnalyzeShotWindowError) as excinfo:
            run(window([1]), models)
        assert not isinstance(excinfo.value, NodeTransientError)
        assert isinstance(excinfo.value, ValueError)

    def test_the_message_names_the_cap_not_the_shape(self) -> None:
        """A cap problem reported as a malformed answer sends the reader to the parser."""
        models = FakeModels(raw=self.TRUNCATED, finish_reason="length")
        with pytest.raises(AnalyzeShotWindowError, match="output cap") as excinfo:
            run(window([1]), models)
        text = str(excinfo.value)
        assert "finishReason=length" in text
        assert "maxTokens" in text

    def test_the_same_body_stays_retryable_when_the_model_finished_normally(self) -> None:
        """The ONLY thing that moves the class is the finish reason. An identically
        unreadable answer that the model chose to end is still a fresh-roll candidate."""
        models = FakeModels(raw=self.TRUNCATED, finish_reason="stop")
        with pytest.raises(ShotWindowAnswerError) as excinfo:
            run(window([1]), models)
        assert isinstance(excinfo.value, NodeTransientError)

    @pytest.mark.parametrize("reason", ["LENGTH", "  length  "])
    def test_the_reason_is_matched_case_and_space_insensitively(self, reason: str) -> None:
        models = FakeModels(raw=self.TRUNCATED, finish_reason=reason)
        with pytest.raises(AnalyzeShotWindowError):
            run(window([1]), models)

    def test_a_body_without_diagnostics_keeps_the_1_0_1_classification(self) -> None:
        """Absent evidence is not evidence: an older or hand-built body must not be
        newly declared permanent, because misclassifying a recoverable shape as permanent
        is what cost the run 1.0.1 was written for."""
        models = FakeModels(raw=self.TRUNCATED, omit_diagnostics=True)
        with pytest.raises(ShotWindowAnswerError) as excinfo:
            run(window([1]), models)
        assert isinstance(excinfo.value, NodeTransientError)

    def test_truncation_does_not_hijack_a_usable_answer(self) -> None:
        """`finishReason` is consulted only once parsing has already failed. A complete
        answer that happens to report `length` is still a good answer."""
        models = FakeModels([doc(1)], finish_reason="length")
        data = run(window([1]), models)
        assert data["shot_documents"][0]["shot_id"] == 1

    def test_the_finish_reason_reaches_the_log(self, caplog: pytest.LogCaptureFixture) -> None:
        models = FakeModels(raw=self.TRUNCATED, finish_reason="length")
        with caplog.at_level(logging.WARNING), pytest.raises(AnalyzeShotWindowError):
            run(window([1]), models)
        logged = [r for r in caplog.records if "unusable answer" in r.message]
        assert logged, "the answer failed without being logged"
        assert logged[0].finish_reason == "length"


class TestTheAnswerIsLoggedBeforeFailing:
    def test_the_unusable_answer_reaches_the_log(self, caplog: pytest.LogCaptureFixture) -> None:
        """1.1.0 logged none of it, and the Models Service's invocation record stores
        usage and latency but not the response body — so the failure named a shape
        problem with no evidence attached."""
        models = FakeModels(raw="Sorry, I can't analyse these frames.")
        with caplog.at_level(logging.WARNING, logger="test"), pytest.raises(ShotWindowAnswerError):
            run(window([1]), models)
        logged = [r for r in caplog.records if "unusable answer" in r.message]
        assert logged, "the raw answer was not logged"
        assert getattr(logged[0], "answer_head", "") == "Sorry, I can't analyse these frames."

    def test_the_logged_answer_is_bounded(self, caplog: pytest.LogCaptureFixture) -> None:
        models = FakeModels(raw="x" * 9000)
        with caplog.at_level(logging.WARNING, logger="test"), pytest.raises(ShotWindowAnswerError):
            run(window([1]), models)
        logged = [r for r in caplog.records if "unusable answer" in r.message]
        assert len(getattr(logged[0], "answer_head", "")) == handler_module._ANSWER_LOG_CHARS
        assert logged[0].answer_chars == 9000


class TestAttribution:
    def test_the_spend_is_attributed_to_the_prompt_and_alias(self) -> None:
        """Without this the tokens are still billed, just not traceable to a prompt
        version — a silent loss, since the node's answer is unaffected."""
        models = FakeModels([doc(1)])
        ctx, _ = run_ctx(window([1]), models)
        calls = ctx.record_model_invocation_from_result.calls
        assert len(calls) == 1
        assert calls[0]["prompt_id"] == PROMPT["promptId"]
        assert calls[0]["prompt_alias"] == PROMPT["alias"]
        assert calls[0]["result"]["usage"]["inputTokens"] == 17452

    def test_a_handed_off_invocation_attributes_nothing_yet(self) -> None:
        """A job that has not run has no usage; the resuming node attributes it."""
        models = FakeModels()
        ctx, _ = run_ctx(window([1]), models, **{"async": True})
        assert ctx.record_model_invocation_from_result.calls == []

    def test_the_polled_job_body_is_what_gets_attributed(self) -> None:
        """Not the 202 that only carried a job id — the usage lives on the finished job."""
        models = FakeModels([doc(1)], status_sequence=("running", "succeeded"))
        ctx, _ = run_ctx(window([1]), models)
        calls = ctx.record_model_invocation_from_result.calls
        assert len(calls) == 1
        assert calls[0]["result"]["usage"]["inputTokens"] == 17452


class TestManifestAgreesWithTheCode:
    def test_it_is_map_eligible_and_read_only(self) -> None:
        """One window per invocation is exactly a Map iteration, and the node mutates
        nothing — without an explicit safe write_scope map-items fails closed."""
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert manifest["map_compatible"] is True
        assert manifest["write_scope"] == "read_only"


def test_the_handler_has_no_provider_sdk_imports() -> None:
    """AI nodes delegate to the Models Service — no provider SDK in-node.

    boto3 appears only inside ``_get_s3_client`` for presigning; assert no bedrock,
    anthropic or openai client usage.
    """
    source = Path(handler_module.__file__).read_text()
    for forbidden in ("bedrock", "anthropic", "openai.", "fireworks"):
        assert forbidden not in source.lower(), forbidden


# ---------------------------------------------------------------------------
# 1.1.0 — the slots mapping
# ---------------------------------------------------------------------------


class TestTheSlotMapping:
    """Why this config exists at all.

    `create_pipeline` validates that a node supplies every slot its prompt declares
    required-with-no-default, and it reads the KEYS of this map. 1.0.0 computed its slots
    and declared nothing, so every shipped pipeline binding it was refused with PIPE_020
    on `frames`, `labels` and `required_shot_ids`. The platform's only other injection
    route, `imageSlot`, names ONE slot and cannot describe five.
    """

    def test_the_default_is_the_identity_mapping(self) -> None:
        """A hand-built pipeline needs no config: the defaults are the slot names the
        shipped prompt declares."""
        models = FakeModels([doc(1)])
        run(window([1]), models)
        slots = models.calls[0]["prompt"]["slots"]
        assert sorted(slots) == [
            "context_shot_id",
            "frames",
            "labels",
            "required_shot_ids",
            "transcript",
            "window_index",
        ]
        assert sorted(slots["frames"]) == ["f0"]

    def test_an_explicit_identity_mapping_behaves_the_same(self) -> None:
        models = FakeModels([doc(1)])
        run(window([1]), models, slots=dict(handler_module.DEFAULT_SLOT_MAP))
        assert sorted(models.calls[0]["prompt"]["slots"]) == sorted(handler_module.DEFAULT_SLOT_MAP)

    def test_a_prompt_variant_can_rename_a_slot_without_a_node_version(self) -> None:
        """The point of the indirection: the prompt's slot NAMES are no longer hardcoded
        in the handler."""
        models = FakeModels([doc(1)])
        run(
            window([1]),
            models,
            slots={"images": "frames", "captions": "labels"},
        )
        slots = models.calls[0]["prompt"]["slots"]
        assert sorted(slots) == ["captions", "images"]
        assert sorted(slots["images"]) == ["f0"]
        assert sorted(slots["captions"]) == ["f0"]

    def test_a_value_the_node_does_not_compute_is_refused_with_the_options(self) -> None:
        models = FakeModels([doc(1)])
        with pytest.raises(AnalyzeShotWindowError, match="does not compute"):
            run(window([1]), models, slots={"frames": "frames", "x": "nope"})

    def test_a_mapping_without_frames_is_refused(self) -> None:
        """Not pedantry: a prompt compiled with no `frames` renders every image segment
        empty, so the call succeeds, bills, and judges boundaries on the labels alone."""
        models = FakeModels([doc(1)])
        with pytest.raises(AnalyzeShotWindowError, match="no \\['frames'\\]"):
            run(window([1]), models, slots={"labels": "labels"})

    def test_a_mapping_without_labels_is_refused(self) -> None:
        models = FakeModels([doc(1)])
        with pytest.raises(AnalyzeShotWindowError, match="no \\['labels'\\]"):
            run(window([1]), models, slots={"frames": "frames"})

    def test_a_non_mapping_is_refused(self) -> None:
        models = FakeModels([doc(1)])
        with pytest.raises(AnalyzeShotWindowError, match="must be a map"):
            run(window([1]), models, slots="frames")

    def test_the_manifest_default_matches_the_code(self) -> None:
        """Two statements of one mapping drift, and the drift is silent: a default the
        validator reads but the handler does not honour."""
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        declared = next(p for p in manifest["parameters"] if p["name"] == "slots")["default"]
        assert declared == handler_module.DEFAULT_SLOT_MAP

    def test_the_manifest_declares_this_version(self) -> None:
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert manifest["version"] == "1.0.0"


def test_the_default_model_is_an_active_bedrock_model() -> None:
    """The default is not Claude 3.5 Sonnet (20240620), which Bedrock shut down:
    a default on it fails every call that does not set a model."""
    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    model = next(p for p in manifest["parameters"] if p["name"] == "model")
    assert model["default"] == {
        "kind": "providerModel",
        "providerId": "bedrock",
        "providerModelId": "anthropic.claude-sonnet-5-5",
    }
