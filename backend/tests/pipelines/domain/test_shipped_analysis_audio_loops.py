"""The shipped Analysis Audio Pipeline passes the deploy-time self-loop check.

It starts on a registered `proxy/audio` and registers `analysis/audio`; native transcription
and diarization starts on `analysis/audio` and registers `analysis/speech`; the news persona
template starts on `analysis/audio` plus a video `proxy/viewing`, and content routing on
`analysis/audio` plus `still/filmstrip`. None listens to what it writes, so the deploy
worker's `PIPE_SELF_LOOP` gate must accept each — checked here against the bodies that ship,
with the same split the worker makes (by category).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from domain.trigger_loops import split_triggers, validate_no_self_loop

_PIPELINES = Path(__file__).resolve().parents[4] / "extensions/templates/resources/pipelines"


def _latest(template: str) -> dict:
    versions = [p for p in (_PIPELINES / template).iterdir() if (p / "body.json").is_file()]
    newest = max(versions, key=lambda p: tuple(int(x) for x in p.name.split(".")))
    return json.loads((newest / "body.json").read_text())


def _nodes(body: dict) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            node_type=n["nodeType"],
            alias=n.get("alias"),
            instance_id=n["instanceId"],
            category=n.get("category", ""),
            configuration=n.get("configuration") or {},
        )
        for n in body["nodes"]
    ]


@pytest.mark.parametrize("template", ["analysis-audio-pipeline", "native-diarization-pipeline"])
def test_the_shipped_producer_cannot_restart_itself(template: str) -> None:
    triggers, body = split_triggers(_nodes(_latest(template)))
    assert triggers, template
    result = validate_no_self_loop(triggers, body)
    assert result.is_valid, [e.message for e in result.errors]


@pytest.mark.parametrize(
    "template",
    [
        "content-routing-pipeline",
        "news-persona-native-diarization-async-pipeline",
    ],
)
def test_a_shipped_wav_consumer_cannot_restart_itself(template: str) -> None:
    """Content routing starts on `analysis/audio` plus `still/filmstrip`, the news persona
    template on `analysis/audio` plus a video `proxy/viewing` (asset-conditions triggers),
    and neither registers what it waits for."""
    triggers, body = split_triggers(_nodes(_latest(template)))
    # A manual trigger may sit beside it; it registers nothing.
    automatic = [t for t in triggers if t.node_type != "manual-trigger"]
    assert [t.node_type for t in automatic] == ["asset-conditions-trigger"], template
    result = validate_no_self_loop(automatic, body)
    assert result.is_valid, [e.message for e in result.errors]
