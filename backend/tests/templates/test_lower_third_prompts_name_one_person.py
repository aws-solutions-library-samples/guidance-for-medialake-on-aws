"""The lower-third and dialogue prompts name one person per reading and keep their caller contract.

lower-third-extraction-prompt asks for one person per ``name`` on a caption that names
several, and dialogue-interview-extraction-prompt asks for one name per speaker id. A
pipeline binds these prompts by slug and reads their answer through the output schema,
so the variables, the output schema and the segment fields a caller reads are pinned here:
a node bound to the prompt's major range must not start receiving a different shape when a
tenant installs a newer package.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_PROMPTS = (
    Path(__file__).resolve().parents[3] / "extensions" / "templates" / "resources" / "prompts"
)

LOWER_THIRD = "lower-third-extraction-prompt"
DIALOGUE = "dialogue-interview-extraction-prompt"

ONE_PERSON = (
    "A caption that names two or more people at once (for example an opening card listing "
    "both presenters) is still one reading: put exactly ONE person in name, the first "
    'printed, and never two names joined by a comma, "and", "&" or "/"; the other names stay '
    "in verbatimText, one line each as printed."
)
ONE_VOICE = (
    "A speaker_id is one voice for the whole programme. Once any cue identifies a "
    "speaker_id, give it that name in every segment it takes part in."
)


#: What a caller binds to, per prompt: the variable names, in declaration order.
VARIABLES = {
    LOWER_THIRD: ["image"],
    DIALOGUE: [
        "transcript",
        "chunk_start_time",
        "chunk_end_time",
        "total_duration",
        "transcript_duration",
    ],
}

#: The dialogue segment fields a caller reads; the contract may only add to them.
DIALOGUE_SEGMENT_FIELDS = {
    "boundary_reason",
    "end_time",
    "kind",
    "locations",
    "mentioned_organizations",
    "mentioned_people",
    "participants",
    "start_time",
    "subject",
    "topics",
}
DIALOGUE_ITEM_FIELDS = {
    "participants": {
        "affiliation",
        "name",
        "name_as_spoken",
        "name_spelling_corrected",
        "role",
        "speaker_id",
    },
    "mentioned_people": {
        "affiliation",
        "name",
        "name_as_spoken",
        "name_spelling_corrected",
        "role",
    },
    "locations": {"name", "quote"},
}


def _draft(prompt: str) -> dict:
    body = yaml.safe_load((_PROMPTS / prompt / "1.0.0" / "body.yaml").read_text())
    return body["draft"]


def _system(draft: dict) -> str:
    """The text of every ``{{role "system"}}`` turn of the body."""
    turns = re.split(r'\{\{role "(\w+)"\}\}', draft["body"])
    # ``split`` yields [preamble, role, text, role, text, ...].
    return "\n".join(
        text for role, text in zip(turns[1::2], turns[2::2], strict=True) if role == "system"
    )


@pytest.mark.parametrize("prompt", [LOWER_THIRD, DIALOGUE])
def test_what_a_caller_binds_to_is_pinned(prompt: str) -> None:
    draft = _draft(prompt)
    assert [variable["name"] for variable in draft["variables"]] == VARIABLES[prompt]


@pytest.mark.parametrize("prompt", [LOWER_THIRD, DIALOGUE])
def test_the_answer_is_json_checked_against_a_schema(prompt: str) -> None:
    draft = _draft(prompt)
    assert draft["produces"] == "json"
    assert draft["output"]["schema"]["type"] == "object"


def test_the_lower_third_prompt_reads_one_person_per_name() -> None:
    assert ONE_PERSON in _system(_draft(LOWER_THIRD))


def test_the_dialogue_prompt_keeps_one_name_per_speaker_id() -> None:
    system = _system(_draft(DIALOGUE))
    assert ONE_VOICE in system
    # Support for the merge's propagation, never licence to invent a name.
    assert "NEVER supply a name" in system


def test_the_dialogue_segment_contract_keeps_the_fields_a_caller_reads() -> None:
    schema = _draft(DIALOGUE)["output"]["schema"]
    segment = schema["properties"]["segments"]["items"]["properties"]
    assert set(segment) >= DIALOGUE_SEGMENT_FIELDS
    for key, fields in DIALOGUE_ITEM_FIELDS.items():
        assert fields <= set(segment[key]["items"]["properties"]), key
