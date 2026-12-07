"""The pipeline-state group key: grammar, resolution, per-origin override."""

from __future__ import annotations

import pytest
from domain.state_group import (
    GroupKeyTemplateError,
    GroupUnresolved,
    parse_template,
    resolve_group,
    resolve_template,
)

OUTPUT = {
    "subject": {"kind": "asset", "assetId": "01a1d51f5cab_9b7c045a44bd"},
    "subjects": [{"kind": "asset", "assetId": "01a1d51f5cab_9b7c045a44bd"}],
    "params": {"source_asset_id": "src-1", "window_ordinal": 42, "nested": {"a": 1}},
    "origin": {"kind": "service-event", "triggeredBy": "media-lake.assets/X"},
    "assetId": "01a1d51f5cab_9b7c045a44bd",
}


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{{trigger.subject.assetId}}", "01a1d51f5cab_9b7c045a44bd"),
        ("{{ trigger.assetId }}", "01a1d51f5cab_9b7c045a44bd"),
        ("{{trigger.params.source_asset_id}}:{{trigger.params.window_ordinal}}", "src-1:42"),
        ("src/{{trigger.subjects[0].assetId}}", "src/01a1d51f5cab_9b7c045a44bd"),
    ],
)
def test_resolves(template, expected):
    assert resolve_template(parse_template(template), OUTPUT) == expected


@pytest.mark.parametrize(
    "template",
    [
        "{{trigger.params.missing}}",
        "{{trigger.subjects[3].assetId}}",
        "{{trigger.params.nested}}",
        "{{trigger.entityId}}",
    ],
)
def test_unresolved_is_refused_with_the_path(template):
    with pytest.raises(GroupUnresolved) as exc:
        resolve_template(parse_template(template), OUTPUT)
    assert exc.value.path.startswith("trigger.")


def test_too_long_a_value_is_refused():
    output = {**OUTPUT, "params": {"v": "x" * 600}}
    with pytest.raises(GroupUnresolved):
        resolve_template(parse_template("{{trigger.params.v}}"), output)


@pytest.mark.parametrize(
    "template",
    ["", "plain", "{{nodes.a.output.b}}", "{{trigger.config.x}}", "{{trigger}}", "{{trigger.a"],
)
def test_grammar_refusals(template):
    with pytest.raises(GroupKeyTemplateError):
        parse_template(template)


SCHEDULE_START = {
    "subject": None,
    "subjects": [],
    "params": {},
    "origin": {"kind": "schedule", "triggeredBy": ""},
}


def test_schedule_start_with_a_null_override_is_groupless_not_rejected():
    """Part B's hourly sweep: groupKey reads the hour asset, the schedule start has none."""
    group = resolve_group(
        group_key="{{trigger.subject.assetId}}",
        group_key_by_origin={"schedule": None},
        trigger_output=SCHEDULE_START,
    )
    assert group == ""


def test_the_same_schedule_start_without_the_override_is_rejected():
    with pytest.raises(GroupUnresolved) as exc:
        resolve_group(
            group_key="{{trigger.subject.assetId}}",
            group_key_by_origin={},
            trigger_output=SCHEDULE_START,
        )
    assert exc.value.path == "trigger.subject.assetId"


def test_override_template_replaces_the_group_key_for_its_origin():
    group = resolve_group(
        group_key="{{trigger.subject.assetId}}",
        group_key_by_origin={"service-event": "{{trigger.params.source_asset_id}}"},
        trigger_output=OUTPUT,
    )
    assert group == "src-1"


def test_ungrouped_pipeline_resolves_empty():
    assert resolve_group(group_key=None, group_key_by_origin=None, trigger_output=OUTPUT) == ""
