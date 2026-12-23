"""Table-driven tests for the bump computation, one per row of design §5a."""

from __future__ import annotations

import pytest
from domain.compatibility import compute_bump, signature, signature_digest
from domain.models import Definition, MediaCount, Output, PromptContent, Variable


def standard(**over) -> PromptContent:
    base = {
        "body": "Hi {{name}}",
        "variables": [Variable(name="name")],
        "produces": "text",
    }
    base.update(over)
    return PromptContent(**base)


def json_prompt(schema: dict, **over) -> PromptContent:
    base = {
        "produces": "json",
        "output": Output(json_schema=schema),
        "body": "{{name}}{{outputSchema}}",
    }
    base.update(over)
    return standard(**base)


def segmentation(definitions: list[Definition], **over) -> PromptContent:
    base = {"prompt_type": "segmentation", "definitions": definitions, "variables": []}
    base.update(over)
    return PromptContent(**base)


def field(name, type_="string", enum=None):
    spec = {"name": name, "type": type_, "description": "d"}
    if enum is not None:
        spec["enum"] = enum
    return spec


SCHEMA = {
    "type": "object",
    "required": ["a"],
    "properties": {"a": {"type": "string"}, "b": {"type": "string", "enum": ["x", "y"]}},
}


def test_first_publish_is_major_with_no_changes():
    result = compute_bump(None, standard())
    assert result.bump == "major" and result.changes == []


def test_identical_signatures_with_body_change_is_patch():
    assert compute_bump(standard(), standard(body="Hello {{name}}")).bump == "patch"


# ---- variables (major rows) -------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (
            standard(variables=[Variable(name="name")]),
            standard(variables=[Variable(name="name"), Variable(name="photo", type="image")]),
            "Adds required variable `photo`",
        ),
        (
            standard(variables=[Variable(name="name"), Variable(name="x", required=False)]),
            standard(variables=[Variable(name="name")]),
            "Removes optional variable `x`",
        ),
        (
            standard(variables=[Variable(name="name")]),
            standard(variables=[Variable(name="title")], body="Hi {{title}}"),
            "Removes required variable `name`",
        ),
        (
            standard(variables=[Variable(name="name")]),
            standard(variables=[Variable(name="name", type="number")]),
            "Changes the type of `name`",
        ),
        (
            standard(
                variables=[
                    Variable(name="name"),
                    Variable(name="p", type="image", purpose="context"),
                ]
            ),
            standard(
                variables=[
                    Variable(name="name"),
                    Variable(name="p", type="image", purpose="subject"),
                ]
            ),
            "Changes the purpose of `p`",
        ),
        (
            standard(variables=[Variable(name="name"), Variable(name="x", required=False)]),
            standard(variables=[Variable(name="name"), Variable(name="x", required=True)]),
            "Makes `x` required",
        ),
        (
            standard(variables=[Variable(name="name", allowed_values=["a", "b"])]),
            standard(variables=[Variable(name="name", allowed_values=["a"])]),
            "Narrows the allowed values",
        ),
        (
            standard(variables=[Variable(name="name", type="number", min=0, max=10)]),
            standard(variables=[Variable(name="name", type="number", min=1, max=10)]),
            "Narrows the min",
        ),
        (
            standard(variables=[Variable(name="name", type="number", max=10)]),
            standard(variables=[Variable(name="name", type="number", max=5)]),
            "Narrows the max",
        ),
        (
            standard(variables=[Variable(name="name", max_length=100)]),
            standard(variables=[Variable(name="name", max_length=50)]),
            "Narrows the maxLength",
        ),
        (
            standard(
                variables=[
                    Variable(name="name"),
                    Variable(name="p", type="image", count=MediaCount(min=1, max=4)),
                ]
            ),
            standard(
                variables=[
                    Variable(name="name"),
                    Variable(name="p", type="image", count=MediaCount(min=1, max=2)),
                ]
            ),
            "Lowers the maximum count",
        ),
        (
            standard(
                variables=[
                    Variable(name="name"),
                    Variable(name="p", type="image", count=MediaCount(min=1, max=4)),
                ]
            ),
            standard(
                variables=[
                    Variable(name="name"),
                    Variable(name="p", type="image", count=MediaCount(min=2, max=4)),
                ]
            ),
            "Raises the minimum count",
        ),
    ],
)
def test_variable_changes_that_break_callers_are_major(before, after, message):
    result = compute_bump(before, after)
    assert result.bump == "major"
    assert any(message in c.message and c.bump == "major" for c in result.changes), result.changes


# ---- output / type (major rows) ---------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (standard(), standard(produces="image", body="", variables=[]), "Changes produces"),
        (
            standard(),
            segmentation([Definition(id="d", fields=[field("a")])]),
            "Changes the prompt type",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt({**SCHEMA, "properties": {"a": {"type": "string"}}}),
            "Removes output field `b`",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt(
                {**SCHEMA, "properties": {**SCHEMA["properties"], "a": {"type": "number"}}}
            ),
            "Changes the type of output field `a`",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt({**SCHEMA, "required": []}),
            "Makes output field `a` optional",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt(
                {
                    **SCHEMA,
                    "properties": {
                        **SCHEMA["properties"],
                        "b": {"type": "string", "enum": ["x", "y", "z"]},
                    },
                }
            ),
            "Adds value(s)",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt(SCHEMA, output=Output(json_schema=SCHEMA, strict=True)),
            "Turns strict output on",
        ),
        (json_prompt(SCHEMA), standard(), "Changes produces"),
    ],
)
def test_output_changes_that_promise_less_are_major(before, after, message):
    result = compute_bump(before, after)
    assert result.bump == "major"
    assert any(message in c.message for c in result.changes), result.changes


# ---- segmentation (major rows) ----------------------------------------------

D1 = Definition(
    id="story", coverage="partition", fields=[field("headline"), field("tone", enum=["a", "b"])]
)


@pytest.mark.parametrize(
    ("after", "message"),
    [
        (segmentation([]), "Removes definition `story`"),
        (
            segmentation(
                [Definition(id="story", coverage="partition", fields=[field("headline")])]
            ),
            "Removes field of `story` `tone`",
        ),
        (
            segmentation(
                [
                    Definition(
                        id="story",
                        coverage="partition",
                        fields=[field("headline", "number"), field("tone", enum=["a", "b"])],
                    )
                ]
            ),
            "Changes the type of field",
        ),
        (
            segmentation(
                [
                    Definition(
                        id="story",
                        coverage="partition",
                        fields=[field("headline"), field("tone", enum=["a", "b", "c"])],
                    )
                ]
            ),
            "Adds value(s)",
        ),
        (segmentation([D1.model_copy(update={"coverage": "sparse"})]), "Changes the coverage"),
        (
            segmentation([D1], segment_duration={"min": 5, "max": 100}),
            "Narrows the segment duration",
        ),
    ],
)
def test_segmentation_changes_that_break_consumers_are_major(after, message):
    before = segmentation([D1], segment_duration={"min": 5, "max": 300})
    result = compute_bump(before, after)
    assert result.bump == "major"
    assert any(message in c.message for c in result.changes), result.changes


# ---- minor rows -------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (
            standard(),
            standard(variables=[Variable(name="name"), Variable(name="x", required=False)]),
            "Adds optional variable `x`",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt(
                {**SCHEMA, "properties": {**SCHEMA["properties"], "c": {"type": "string"}}}
            ),
            "Adds output field `c`",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt({**SCHEMA, "required": ["a", "b"]}),
            "Makes output field `b` required",
        ),
        (
            json_prompt(SCHEMA),
            json_prompt(
                {
                    **SCHEMA,
                    "properties": {**SCHEMA["properties"], "b": {"type": "string", "enum": ["x"]}},
                }
            ),
            "Removes value(s)",
        ),
        (
            standard(variables=[Variable(name="name", max_length=50)]),
            standard(variables=[Variable(name="name", max_length=100)]),
            "Widens the maxLength",
        ),
        (
            standard(variables=[Variable(name="name", allowed_values=["a"])]),
            standard(variables=[Variable(name="name", allowed_values=["a", "b"])]),
            "Widens the allowed values",
        ),
        (
            standard(variables=[Variable(name="name")]),
            standard(variables=[Variable(name="name", required=False)]),
            "Makes `name` optional",
        ),
        (
            segmentation([D1]),
            segmentation([D1, Definition(id="other", fields=[field("x")])]),
            "Adds definition `other`",
        ),
        (
            segmentation([D1]),
            segmentation(
                [
                    Definition(
                        id="story",
                        coverage="partition",
                        fields=[field("headline"), field("tone", enum=["a", "b"]), field("extra")],
                    )
                ]
            ),
            "Adds field of `story` `extra`",
        ),
        (
            segmentation([D1], segment_duration={"min": 5, "max": 100}),
            segmentation([D1], segment_duration={"min": 5, "max": 300}),
            "Widens the segment duration",
        ),
        (
            segmentation([D1]),
            segmentation(
                [D1],
                time_source="transcript_cues",
                instructions="{{#if t}}{{t}}{{/if}}",
                variables=[Variable(name="t", required=False)],
            ),
            "Changes the time source",
        ),
        (
            standard(variables=[Variable(name="name", required=False, default="x")]),
            standard(variables=[Variable(name="name", required=False, default="y")]),
            "Changes a variable default",
        ),
        (
            standard(),
            standard(recommended={"model": {"alias": "default-text"}}),
            "Changes the recommended model",
        ),
        (standard(), standard(cache="off"), "Sets caching to off"),
    ],
)
def test_changes_that_ask_less_or_promise_more_are_minor(before, after, message):
    result = compute_bump(before, after)
    assert result.bump == "minor", result.changes
    assert any(message in c.message for c in result.changes), result.changes


def test_transcript_variable_add_is_major_on_time_source_switch():
    """Switching to transcript cues adds a required variable: the larger bump wins."""
    before = segmentation([D1])
    after = segmentation(
        [D1], time_source="transcript_cues", instructions="{{t}}", variables=[Variable(name="t")]
    )
    assert compute_bump(before, after).bump == "major"


def test_signature_ignores_wording_and_settings():
    a = standard(body="A", variables=[Variable(name="name", description="one")])
    b = standard(body="B", variables=[Variable(name="name", description="two")])
    assert signature(a) == signature(b)
    assert signature_digest(a) == signature_digest(b)
    assert signature_digest(a) != signature_digest(standard(variables=[Variable(name="other")]))
