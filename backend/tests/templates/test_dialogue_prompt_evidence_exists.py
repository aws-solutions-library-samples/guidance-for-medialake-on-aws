"""The dialogue extraction prompt asks only for evidence the transcript carries.

load-output's transcript cues have no ``id``. A prompt that told the model cues carry one
and required ``*_evidence_sentence_id`` integers got no participant name, no mentioned
person and no location in 14 of 14 segments of the reference programme fixture, and
invented ids on another. The prompt cites a cue by its ``start_time`` and keeps the
sentence-id fields as deprecated.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_PROMPT = _ROOT / "extensions" / "templates" / "resources" / "prompts"
_DIALOGUE = _PROMPT / "dialogue-interview-extraction-prompt" / "1.0.0" / "body.yaml"
_PIPELINES = _ROOT / "extensions" / "templates" / "resources" / "pipelines"
_AGENTCORE = _PIPELINES / "news-interview-lower-third-routed-pipeline" / "1.0.0" / "body.json"

#: The fields of a load-output transcript cue (the load-output the routed pipeline pins).
_CUE_FIELDS = {"start_time", "end_time", "text", "speaker_id"}

#: Ways a text can claim that a cue carries an id.
_ID_CLAIMS = re.compile(r"each with id\b|cues with id\b|\bcue id\b|\(id,|\bid, start_time", re.I)


def _draft() -> dict:
    return yaml.safe_load(_DIALOGUE.read_text())["draft"]


def _schema_fields(node, path=""):
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            for name, sub in props.items():
                yield f"{path}.{name}", name, sub, name in (node.get("required") or [])
                yield from _schema_fields(sub, f"{path}.{name}")
        for key in ("items",):
            if key in node:
                yield from _schema_fields(node[key], path)


def test_no_prompt_text_claims_cues_carry_an_id():
    for segment in _draft()["segments"]:
        assert not _ID_CLAIMS.search(segment["templateBody"]), segment["segmentId"]


def test_no_agentcore_node_tells_the_model_cues_carry_an_id():
    assert not _ID_CLAIMS.search(_AGENTCORE.read_text())


def test_the_persona_spec_claims_with_the_new_evidence_field():
    body = json.loads(_AGENTCORE.read_text())
    [collect] = [n for n in body["nodes"] if n["instanceId"] == "n_collect_entities"]
    [persona] = [s for s in collect["configuration"]["collect"] if s["key"] == "persona"]
    assert persona["claimEvidencePaths"] == [
        "name_as_spoken",
        "name_evidence_sentence_id",
        "name_evidence_start_time",
        "name_origin",
    ]


def test_every_sentence_id_is_deprecated():
    schema = _draft()["outputContract"]["jsonSchema"]
    found = [(p, s) for p, name, s, _req in _schema_fields(schema) if name.endswith("sentence_id")]
    assert found
    for path, sub in found:
        assert sub["description"].startswith("Deprecated: cues have no id."), path


@pytest.mark.parametrize("field", ["name_evidence_start_time", "evidence_start_time"])
def test_every_evidence_field_has_a_source_in_the_cue(field):
    schema = _draft()["outputContract"]["jsonSchema"]
    found = [(p, req) for p, name, _s, req in _schema_fields(schema) if name == field]
    assert found and all(req for _p, req in found)
    source = field.removeprefix("name_").removeprefix("evidence_")
    assert source in _CUE_FIELDS


def test_a_name_is_never_dropped_for_lack_of_evidence():
    system = "\n".join(s["templateBody"] for s in _draft()["segments"])
    assert "or set both to null" not in system
    assert "NEVER leave out or null a name that IS spoken because you cannot point to its cue." in (
        system
    )
    assert json.dumps(_draft()["outputContract"]).count("name_evidence_start_time") >= 3
