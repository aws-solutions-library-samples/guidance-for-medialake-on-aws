"""Unit tests for the select-interview node handler (1.0.0).

Verifies the node narrows an upstream LLM analysis to ONE interview by 1-based
position and flattens it for the entity nodes: it parses the analysis when it
arrives as a JSON string, exposes the selected interview's scalars plus indexed
participant / topic / named-entity keys, normalizes the model's ``"null"``
markers, and emits a deterministic ``external_id`` for de-duplication.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from node_middleware import NodeContext, NodeInput

from handler import handler

# A trimmed copy of a real analyze-text answer (two interviews: a 1-on-1 and a
# multi-guest panel, with the model's literal "null" for the unnamed host).
_ANALYSIS: dict[str, Any] = {
    "overall_content_type": "News Program",
    "top_3_genres": ["Politics", "International Affairs", "Economics"],
    "interviews": [
        {
            "start_time": "00:01:29",
            "end_time": "00:05:27",
            "topics": ["Presidential Race", "Swing State Poll"],
            "participants": [
                {
                    "name": "null",
                    "role": "interviewer",
                    "speaker_id": "SPEAKER_09",
                    "affiliation": "null",
                },
                {
                    "name": "Paula Richardson",
                    "role": "interviewee",
                    "speaker_id": "SPEAKER_10",
                    "affiliation": "Northwind",
                },
            ],
            "named_entities": ["Marguerite Okoye", "Warren Ashby", "Pennsylvania"],
            "key_points": ["Okoye closing the gap in swing states"],
            "sentiment": "neutral",
            "tone": "serious",
            "conversation_type": "interview",
        },
        {
            "start_time": "00:33:38",
            "end_time": "00:34:47",
            "topics": ["Running Mate Selection"],
            "participants": [
                {
                    "name": "null",
                    "role": "interviewer",
                    "speaker_id": "SPEAKER_09",
                    "affiliation": "null",
                },
                {
                    "name": "Lena Carrow-Mills",
                    "role": "interviewee",
                    "speaker_id": "SPEAKER_16",
                    "affiliation": "null",
                },
                {
                    "name": "Karin Dahlen",
                    "role": "interviewee",
                    "speaker_id": "SPEAKER_02",
                    "affiliation": "null",
                },
            ],
            "named_entities": ["R.T. Kessler"],
            "key_points": ["Analysis of campaign strategies"],
            "sentiment": "neutral",
            "tone": "serious",
            "conversation_type": "panel discussion",
        },
    ],
}


def _make_ctx(**config_overrides: Any) -> NodeContext:
    config: dict[str, Any] = {"index": 1}
    config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="select-interview",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        logger=logging.getLogger("test-select-interview"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _payload(analysis: Any = None, **extra: Any) -> NodeInput:
    """Upstream analyze-text payload: analysis as a JSON *string* by default."""
    data: dict[str, Any] = {
        "analysis": json.dumps(_ANALYSIS) if analysis is None else analysis,
        "asset_id": "019fae6e8339_f6b3afb31e86",
    }
    data.update(extra)
    return NodeInput(data=data)


def _run(ctx: NodeContext, inputs: NodeInput):
    return handler.__wrapped__(ctx, inputs)


# ---------------------------------------------------------------------------
# Selection + parsing
# ---------------------------------------------------------------------------


def test_parses_json_string_and_selects_first_interview() -> None:
    out = _run(_make_ctx(), _payload())

    assert out.data["selected"] is True
    assert out.data["index"] == 1
    assert out.data["interview_count"] == 2
    assert out.data["start_time"] == "00:01:29"
    assert out.data["end_time"] == "00:05:27"
    assert out.data["conversation_type"] == "interview"
    assert out.data["sentiment"] == "neutral"
    assert out.data["tone"] == "serious"


def test_selects_second_interview() -> None:
    out = _run(_make_ctx(index=2), _payload())

    assert out.data["start_time"] == "00:33:38"
    assert out.data["conversation_type"] == "panel discussion"
    assert out.data["participant_count"] == 3


def test_accepts_an_already_parsed_analysis_object() -> None:
    out = _run(_make_ctx(), _payload(analysis=_ANALYSIS))

    assert out.data["start_time"] == "00:01:29"


def test_strips_markdown_json_fence() -> None:
    fenced = "```json\n" + json.dumps(_ANALYSIS) + "\n```"
    out = _run(_make_ctx(), _payload(analysis=fenced))

    assert out.data["start_time"] == "00:01:29"


def test_empty_list_path_treats_analysis_as_the_array() -> None:
    out = _run(
        _make_ctx(listPath=""),
        _payload(analysis=json.dumps(_ANALYSIS["interviews"])),
    )

    assert out.data["interview_count"] == 2
    assert out.data["start_time"] == "00:01:29"


# ---------------------------------------------------------------------------
# Nested + indexed keys (what the entity nodes address by dot-path)
# ---------------------------------------------------------------------------


def test_exposes_nested_interview_block() -> None:
    out = _run(_make_ctx(), _payload())

    interview = out.data["interview"]
    assert interview["start_time"] == "00:01:29"
    assert interview["topics"] == ["Presidential Race", "Swing State Poll"]


def test_indexed_participant_keys() -> None:
    out = _run(_make_ctx(), _payload())

    # participant_1 is the unnamed host; participant_2 the named guest.
    assert out.data["participant_1"]["speaker_id"] == "SPEAKER_09"
    assert out.data["participant_1"]["role"] == "interviewer"
    assert out.data["participant_2_name"] == "Paula Richardson"
    assert out.data["participant_2"]["affiliation"] == "Northwind"


def test_indexed_topic_and_named_entity_keys() -> None:
    out = _run(_make_ctx(), _payload())

    assert out.data["topic_1"] == "Presidential Race"
    assert out.data["topic_2"] == "Swing State Poll"
    assert out.data["named_entity_1"] == "Marguerite Okoye"
    assert out.data["topic_count"] == 2
    assert out.data["named_entity_count"] == 3


def test_indexed_keys_do_not_leak_across_selections() -> None:
    """The panel has 1 topic, so topic_2 must not appear for that selection."""
    out = _run(_make_ctx(index=2), _payload())

    assert out.data["topic_1"] == "Running Mate Selection"
    assert "topic_2" not in out.data
    assert out.data["participant_3_name"] == "Karin Dahlen"


# ---------------------------------------------------------------------------
# Null normalization + identity
# ---------------------------------------------------------------------------


def test_normalizes_model_null_markers_to_empty_strings() -> None:
    out = _run(_make_ctx(), _payload())

    # The model writes the STRING "null" for an unnamed host / missing org —
    # it must never become an entity named "null".
    assert out.data["participant_1_name"] == ""
    assert out.data["participant_1"]["affiliation"] == ""


def test_deterministic_external_id() -> None:
    out = _run(_make_ctx(), _payload())

    assert out.data["external_id"] == "interview:019fae6e8339_f6b3afb31e86:00:01:29"
    assert out.data["source_asset_id"] == "019fae6e8339_f6b3afb31e86"


def test_asset_id_config_wins_over_payload() -> None:
    out = _run(_make_ctx(assetId="asset-explicit"), _payload())

    assert out.data["asset_id"] == "asset-explicit"
    assert out.data["external_id"] == "interview:asset-explicit:00:01:29"


def test_asset_id_falls_back_to_detail_block() -> None:
    inputs = NodeInput(
        data={"analysis": json.dumps(_ANALYSIS), "detail": {"asset_id": "asset-detail"}}
    )
    out = _run(_make_ctx(), inputs)

    assert out.data["asset_id"] == "asset-detail"


# ---------------------------------------------------------------------------
# Name template
# ---------------------------------------------------------------------------


def test_default_name_template() -> None:
    out = _run(_make_ctx(), _payload())

    assert out.data["name"] == "Interview 1 — 00:01:29"


def test_custom_name_template_tokens() -> None:
    out = _run(
        _make_ctx(nameTemplate="{conversation_type}: {first_topic} ({start_time})"),
        _payload(),
    )

    assert out.data["name"] == "interview: Presidential Race (00:01:29)"


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


def test_index_out_of_range_reports_the_actual_count() -> None:
    with pytest.raises(ValueError, match="out of range"):
        _run(_make_ctx(index=9), _payload())


def test_invalid_json_raises_with_truncation_hint() -> None:
    with pytest.raises(ValueError, match="not valid JSON"):
        _run(_make_ctx(), _payload(analysis='{"interviews": [{"start_time": "00'))


def test_missing_list_raises_by_default() -> None:
    with pytest.raises(ValueError, match="no list at sourcePath"):
        _run(_make_ctx(), _payload(analysis=json.dumps({"other": []})))


def test_missing_list_skips_when_configured() -> None:
    out = _run(
        _make_ctx(failOnMissing=False),
        _payload(analysis=json.dumps({"other": []})),
    )

    assert out.status == "skipped"
    assert out.data["selected"] is False
    assert out.data["interview_count"] == 0
