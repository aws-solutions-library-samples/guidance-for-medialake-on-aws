"""Unit tests for the separate-stems-submit node.

Three behaviours are load-bearing and each is asserted directly:

* **The node never blocks on the model.** It submits asynchronously and returns a
  handle; a synchronous call would die on a scale-to-zero GPU endpoint.
* **No music means no GPU bill.** The self-skip is the cost gate for speech-only
  content, and it is why the pipeline needs no `conditional-branch` (which would
  cost the parallelism of the three analysis chains).
* **Region hints ride the request.** They are what makes a two-hour asset with
  twelve minutes of music cost twelve minutes rather than two hours.
* **(1.1.0) The stem list is sent.** 1.0.0 logged its ``stems`` setting and never put
  it on the request. It is now resolved (preset or id list, validated, de-duplicated,
  at most 20) and sent as ``input.stems``, with ``multi_voice`` carrying the optional
  speaker count.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput, NodeOutput

NORMALIZED = {"uri": "s3://derived/tenant/t-1/assets/a-1/representations/rep-1/v1/normalized.wav"}
REGIONS = [{"startMs": 0, "endMs": 30000}, {"startMs": 45000, "endMs": 75000}]


class _FakeModels:
    """Records ctx.models calls; returns a queued-job response."""

    def __init__(self, response: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.response = response if response is not None else {
            "jobId": "job-1",
            "status": "queued",
            "statusUrl": "/v1/models/jobs/job-1",
        }

    def invoke(self, model, input, *, mode="chat", async_=False, metadata=None, **kwargs):
        self.calls.append(
            {
                "model": model,
                "input": input,
                "mode": mode,
                "async_": async_,
                "metadata": metadata,
            }
        )
        return self.response


def _ctx(config: dict, models: _FakeModels | None = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="separate-stems-submit",
        instance_id="n_sep0001",
        version="1.1.0",
        config=config,
        models=models or _FakeModels(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _data(**overrides) -> dict:
    base = {
        "asset_id": "a-1",
        "has_music": True,
        "normalized": NORMALIZED,
        "music_segments": REGIONS,
    }
    base.update(overrides)
    return base


class TestSubmission:
    def test_submits_asynchronously_through_the_alias(self) -> None:
        models = _FakeModels()
        ctx = _ctx({}, models)
        out = h.handler.__wrapped__(ctx, NodeInput(data=_data()))

        (call,) = models.calls
        assert call["mode"] == "audio-separate"
        # Async is the whole point: a scale-to-zero GPU endpoint cannot answer inline.
        assert call["async_"] is True
        # An alias, not a provider model id — re-pinning Demucs stays a catalog change.
        assert call["model"] == "audio-separation-default"
        assert call["input"]["audioUri"] == NORMALIZED["uri"]
        assert out.data["status"] == "queued"

    def test_emits_the_job_handle_wait_for_async_job_expects(self) -> None:
        """FLAT event_source/job_id, exactly as transcribe-submit emits them.

        This test previously asserted them nested under a `job_handle` key, which is
        why it passed while the pipeline failed: the middleware hands the wait node the
        upstream's whole `data` dict and does NOT project a sub-object —
        `sourceHandle: job_handle` on the edge is a graph label, not an extraction. The
        wait node read `event_source=None, job_id=None` and rejected a handle that
        looked perfectly correct in the upstream's own output.json.
        """
        out = h.handler.__wrapped__(_ctx({}), NodeInput(data=_data()))
        # The router correlates ModelJobCompleted on this exact source.
        assert out.data["event_source"] == "media-lake.models"
        assert out.data["job_id"] == "job-1"
        assert "job_handle" not in out.data, (
            "nesting the handle is the defect this test exists to prevent"
        )
        # Regions travel alongside so collect can rebase to asset time without
        # re-reading the detector's output.
        assert out.data["metadata"]["regions"] == REGIONS
        assert out.data["metadata"]["asset_id"] == "a-1"

    def test_region_hints_are_passed_through(self) -> None:
        models = _FakeModels()
        h.handler.__wrapped__(_ctx({}, models), NodeInput(data=_data()))
        assert models.calls[0]["input"]["regions"] == REGIONS

    def test_no_regions_means_no_hint_field_at_all(self) -> None:
        """Absent regions must mean "whole file", which the contract expresses by
        omitting the field — an empty list would be ambiguous."""
        models = _FakeModels()
        h.handler.__wrapped__(_ctx({}, models), NodeInput(data=_data(music_segments=[])))
        assert "regions" not in models.calls[0]["input"]

    def test_an_explicit_model_override_wins(self) -> None:
        models = _FakeModels()
        h.handler.__wrapped__(_ctx({"model": "my-alias"}, models), NodeInput(data=_data()))
        assert models.calls[0]["model"] == "my-alias"

    def test_a_response_without_a_job_id_is_an_error(self) -> None:
        """Nothing could wait on it, so failing here beats parking a task token
        against a job that does not exist."""
        models = _FakeModels(response={"status": "queued"})
        with pytest.raises(RuntimeError, match="jobId"):
            h.handler.__wrapped__(_ctx({}, models), NodeInput(data=_data()))


class TestSelfSkip:
    def test_no_music_skips_without_calling_the_model(self) -> None:
        models = _FakeModels()
        out = h.handler.__wrapped__(_ctx({}, models), NodeInput(data=_data(has_music=False)))
        assert models.calls == [], "no GPU job may be submitted for speech-only content"
        assert out.status == "skipped"
        assert out.data["event_source"] is None
        assert out.data["job_id"] is None
        assert out.data["skipped"]["reason"] == "no_music_detected"

    def test_the_skip_can_be_forced_off(self) -> None:
        models = _FakeModels()
        out = h.handler.__wrapped__(
            _ctx({"requireMusic": False}, models), NodeInput(data=_data(has_music=False))
        )
        assert len(models.calls) == 1
        assert out.data["job_id"] is not None

    def test_an_unknown_has_music_still_submits(self) -> None:
        """Only an explicit False skips. A missing flag means the detector did not
        run, and refusing to separate then would silently disable the feature for
        any pipeline that omits the detector."""
        models = _FakeModels()
        data = _data()
        del data["has_music"]
        h.handler.__wrapped__(_ctx({}, models), NodeInput(data=data))
        assert len(models.calls) == 1


class TestResolution:
    def test_audio_uri_from_the_normalize_component(self) -> None:
        assert h.resolve_audio_uri({}, _data()) == NORMALIZED["uri"]

    def test_config_audio_uri_wins(self) -> None:
        assert h.resolve_audio_uri({"audioUri": "s3://b/k.wav"}, _data()) == "s3://b/k.wav"

    def test_a_non_s3_config_uri_is_refused(self) -> None:
        with pytest.raises(ValueError, match="s3://"):
            h.resolve_audio_uri({"audioUri": "https://example.com/a.wav"}, _data())

    def test_missing_audio_is_refused(self) -> None:
        with pytest.raises(ValueError, match="audio-normalize"):
            h.resolve_audio_uri({}, {"asset_id": "a-1"})

    def test_missing_asset_id_is_refused(self) -> None:
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(_ctx({}), NodeInput(data={"normalized": NORMALIZED}))


class TestRegionNormalization:
    def test_malformed_regions_are_dropped_not_fatal(self) -> None:
        """A region list is an optimization hint; refusing the whole separation
        because one entry is malformed trades a cheap job for no job."""
        regions = h.resolve_regions(
            {
                "music_segments": [
                    {"startMs": 0, "endMs": 1000},
                    {"startMs": 5000},  # no end
                    {"startMs": 9000, "endMs": 9000},  # zero duration
                    {"startMs": -1, "endMs": 100},  # negative start
                    {"startMs": 2000, "endMs": 1000},  # inverted
                    "not-a-dict",
                ]
            }
        )
        assert regions == [{"startMs": 0, "endMs": 1000}]

    def test_absent_or_wrong_typed_segments_yield_nothing(self) -> None:
        assert h.resolve_regions({}) == []
        assert h.resolve_regions({"music_segments": "nope"}) == []


# ---------------------------------------------------------------------------
# 1.1.0 — the stem list is resolved, validated and SENT
# ---------------------------------------------------------------------------

FOUR = ["vocals", "drums", "bass", "other"]


def _submit(config: dict, data: dict | None = None) -> tuple[NodeOutput, _FakeModels]:
    models = _FakeModels()
    out = h.handler.__wrapped__(_ctx(config, models), NodeInput(data=data or _data()))
    return out, models


class TestStemPresets:
    @pytest.mark.parametrize(
        ("setting", "expected"),
        [
            ("two", ["vocals", "instrumental"]),
            ("four", FOUR),
            ("six", ["vocals", "drums", "bass", "guitar", "piano", "other"]),
            ("dme", ["dialogue", "music_fx", "effects"]),
        ],
    )
    def test_each_preset_resolves_to_its_stems(self, setting, expected) -> None:
        assert h.resolve_stems(setting) == expected

    @pytest.mark.parametrize("setting", [None, "", "   "])
    def test_no_setting_is_the_four_stem_default_1_0_0_used(self, setting) -> None:
        assert h.resolve_stems(setting) == FOUR

    @pytest.mark.parametrize("setting", ["FOUR", " Four ", "four,", ",four, "])
    def test_a_preset_is_case_insensitive_and_tolerates_stray_commas(self, setting) -> None:
        assert h.resolve_stems(setting) == FOUR

    def test_1_0_0s_vocals_only_option_keeps_its_meaning(self) -> None:
        # A pipeline moved onto 1.1.0 with stems=vocals-only must not send a stem id
        # called "vocals-only" that no provider produces.
        assert h.resolve_stems("vocals-only") == ["vocals", "instrumental"]

    def test_presets_are_returned_as_fresh_lists(self) -> None:
        first = h.resolve_stems("four")
        first.append("mutated")
        assert h.resolve_stems("four") == FOUR


class TestStemLists:
    @pytest.mark.parametrize(
        ("setting", "expected"),
        [
            ("vocals, drums", ["vocals", "drums"]),
            ("Vocals,DRUMS", ["vocals", "drums"]),
            ("vocals,vocals,drums,VOCALS", ["vocals", "drums"]),
            ("vocals,,drums,", ["vocals", "drums"]),
            ("multi_voice", ["multi_voice"]),
            (
                "drum_kit, other-x-guitar, speech_denoise, music_removal",
                ["drum_kit", "other-x-guitar", "speech_denoise", "music_removal"],
            ),
            (["Vocals", "residual", "vocals"], ["vocals", "residual"]),
        ],
    )
    def test_ids_are_lower_cased_de_duplicated_and_kept_in_order(self, setting, expected) -> None:
        assert h.resolve_stems(setting) == expected

    def test_the_longest_id_is_accepted(self) -> None:
        longest = "a" + "b" * 63
        assert h.resolve_stems(longest) == [longest]

    def test_twenty_stems_is_the_limit(self) -> None:
        twenty = [f"stem{i}" for i in range(20)]
        assert h.resolve_stems(",".join(twenty)) == twenty

    def test_the_limit_applies_after_de_duplication(self) -> None:
        twenty = [f"stem{i}" for i in range(20)]
        assert h.resolve_stems(",".join(twenty + twenty[:5])) == twenty

    def test_twenty_one_stems_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at most 20"):
            h.resolve_stems(",".join(f"stem{i}" for i in range(21)))

    @pytest.mark.parametrize(
        "setting",
        [
            "voc als",
            "-vocals",
            "_vocals",
            "vocals!",
            "vocals,../x",
            "vöcals",
            "vocals.wav",
            "a" * 65,
        ],
    )
    def test_a_malformed_id_is_refused_naming_it(self, setting) -> None:
        with pytest.raises(ValueError, match="not a stem id"):
            h.resolve_stems(setting)

    @pytest.mark.parametrize("setting", ["four,guitar", "vocals,dme", "vocals-only,drums"])
    def test_a_preset_inside_a_list_is_refused_rather_than_guessed(self, setting) -> None:
        with pytest.raises(ValueError, match="mixes the preset name"):
            h.resolve_stems(setting)

    @pytest.mark.parametrize("setting", [",", " , ,", []])
    def test_a_setting_naming_no_stem_is_refused(self, setting) -> None:
        with pytest.raises(ValueError, match="names no stem"):
            h.resolve_stems(setting)

    @pytest.mark.parametrize("setting", [42, {"id": "vocals"}, ["vocals", 7], True])
    def test_a_wrongly_typed_setting_is_refused(self, setting) -> None:
        with pytest.raises(ValueError, match="stems"):
            h.resolve_stems(setting)


class TestNumSpeakers:
    @pytest.mark.parametrize(
        ("setting", "expected"),
        [(None, None), ("", None), ("  ", None), (1, 1), (2, 2), (2.0, 2), ("3", 3), (" 4 ", 4)],
    )
    def test_valid_values(self, setting, expected) -> None:
        assert h.resolve_num_speakers(setting) == expected

    @pytest.mark.parametrize(
        "setting", [0, -1, "0", "-1", True, False, 2.5, "2.5", "two", "²", [2], {"n": 2}]
    )
    def test_anything_but_an_integer_of_at_least_one_is_refused(self, setting) -> None:
        with pytest.raises(ValueError, match="num_speakers"):
            h.resolve_num_speakers(setting)

    def test_the_count_rides_the_multi_voice_entry_in_place(self) -> None:
        assert h.build_request_stems(["vocals", "multi_voice", "drums"], 3) == [
            "vocals",
            {"id": "multi_voice", "numSpeakers": 3},
            "drums",
        ]

    def test_without_a_count_the_ids_are_sent_as_they_are(self) -> None:
        stems = ["vocals", "multi_voice"]
        request = h.build_request_stems(stems, None)
        assert request == stems
        assert request is not stems


class TestTheStemListIsSent:
    def test_the_default_sends_the_four_stem_list(self) -> None:
        # The 1.0.0 defect: the setting was logged and echoed but never sent.
        out, models = _submit({})
        (call,) = models.calls
        assert call["input"] == {
            "audioUri": NORMALIZED["uri"],
            "stems": FOUR,
            "regions": REGIONS,
        }
        assert out.data["metadata"]["stems"] == FOUR

    def test_a_preset_is_sent_resolved(self) -> None:
        out, models = _submit({"stems": "dme"})
        assert models.calls[0]["input"]["stems"] == ["dialogue", "music_fx", "effects"]
        # The handle echoes the RESOLVED list (1.0.0 echoed the raw setting).
        assert out.data["metadata"]["stems"] == ["dialogue", "music_fx", "effects"]

    def test_an_id_list_is_sent_as_written(self) -> None:
        _, models = _submit({"stems": "Vocals, instrumental, vocals"})
        assert models.calls[0]["input"]["stems"] == ["vocals", "instrumental"]

    def test_an_audioshake_reference_and_its_stems_go_to_one_invocation(self) -> None:
        _, models = _submit({"model": "audioshake/vocals", "stems": "vocals,drum_kit"})
        (call,) = models.calls
        assert call["model"] == "audioshake/vocals"
        assert call["mode"] == "audio-separate"
        assert call["async_"] is True
        assert call["input"]["stems"] == ["vocals", "drum_kit"]

    def test_the_speaker_count_rides_multi_voice(self) -> None:
        out, models = _submit({"stems": "vocals,multi_voice", "num_speakers": 3})
        assert models.calls[0]["input"]["stems"] == [
            "vocals",
            {"id": "multi_voice", "numSpeakers": 3},
        ]
        # The echo stays a list of ids — what was asked for, not the wire shape.
        assert out.data["metadata"]["stems"] == ["vocals", "multi_voice"]

    def test_a_templated_speaker_count_arrives_as_text_and_is_sent_as_an_integer(self) -> None:
        _, models = _submit({"stems": "multi_voice", "num_speakers": "2"})
        assert models.calls[0]["input"]["stems"] == [{"id": "multi_voice", "numSpeakers": 2}]

    def test_a_speaker_count_without_multi_voice_is_not_sent_and_is_journalled(
        self, caplog
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="test"):
            _, models = _submit({"stems": "two", "num_speakers": 3})
        assert models.calls[0]["input"]["stems"] == ["vocals", "instrumental"]
        (record,) = [
            r for r in caplog.records if r.getMessage() == "SEPARATION_NUM_SPEAKERS_IGNORED"
        ]
        assert record.journal_event == "SEPARATION_NUM_SPEAKERS_IGNORED"
        assert record.num_speakers == 3

    def test_a_blank_speaker_count_sends_plain_ids(self) -> None:
        _, models = _submit({"stems": "multi_voice", "num_speakers": ""})
        assert models.calls[0]["input"]["stems"] == ["multi_voice"]

    @pytest.mark.parametrize(
        ("config", "match"),
        [({"stems": "vocals!"}, "not a stem id"), ({"num_speakers": 0}, "num_speakers")],
    )
    def test_a_bad_setting_fails_before_anything_is_submitted(self, config, match) -> None:
        models = _FakeModels()
        with pytest.raises(ValueError, match=match):
            h.handler.__wrapped__(_ctx(config, models), NodeInput(data=_data()))
        assert models.calls == []

    def test_a_bad_setting_fails_even_when_the_asset_has_no_music(self) -> None:
        # Static configuration: the authoring error surfaces on the pipeline's first run,
        # not on the first asset that happens to contain music.
        models = _FakeModels()
        with pytest.raises(ValueError, match="not a stem id"):
            h.handler.__wrapped__(
                _ctx({"stems": "voc als"}, models), NodeInput(data=_data(has_music=False))
            )
        assert models.calls == []

    def test_a_valid_setting_still_self_skips_on_no_music(self) -> None:
        out, models = _submit({"stems": "six", "num_speakers": 2}, _data(has_music=False))
        assert models.calls == []
        assert out.status == "skipped"
        assert out.data["job_id"] is None


def test_the_handler_calls_no_provider_sdk_or_http_client() -> None:
    """Separation goes through ctx.models; a provider SDK or raw HTTP here would bypass
    the Models Service's credentials, policy and cost reporting."""
    source = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text("utf-8")
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"boto3", "botocore", "requests", "httpx", "urllib", "urllib3"}
