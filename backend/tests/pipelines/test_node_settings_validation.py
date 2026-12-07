"""PIPE_035: node settings against each node's catalog config schema.

``POST /pipelines/validate`` used to check only the graph, so a node missing a required
setting, or holding a value its parameter refuses, passed and failed later at deploy or
run time. The assistant's canvas edits are validated through this route, so this is also
what tells the assistant which setting to fix.

Pinned: the real failures are reported against the node; the things the platform accepts
(defaults, wired and conditional parameters, numeric strings, the canvas's own keys) are
never reported.
"""

from __future__ import annotations

from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from domain.node_settings import CODE, validate_node_settings

SCHEMA = {
    "type": "object",
    "properties": {
        "prompt": {"type": "string", "minLength": 1},
        "model": {"type": "string"},
        "mode": {"type": "string", "enum": ["fast", "accurate"]},
        "maxTokens": {"type": "number", "minimum": 1, "maximum": 8192},
        "language": {"type": "string"},
        "source": {"type": "string"},
    },
    "required": ["prompt", "model", "language", "source"],
}

PARAMETERS = [
    {"name": "prompt", "required": True},
    {"name": "model", "required": True, "default": "claude"},
    {"name": "mode"},
    {"name": "maxTokens"},
    {"name": "language", "required": True, "visible_when": {"field": "mode", "equals": "fast"}},
    {"name": "source", "required": True, "input_mode": "wired"},
]

DEFINITIONS = {"analyze-image": {"config_schema": SCHEMA, "parameters": PARAMETERS}}


def _node(configuration: dict, *, node_type: str = "analyze-image") -> NodeConfig:
    return NodeConfig(
        instance_id="n_00000001",
        node_type=node_type,
        alias="analyze",
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=configuration,
    )


def _errors(configuration: dict, definitions=DEFINITIONS):
    return validate_node_settings([_node(configuration)], definitions)


class TestReports:
    def test_a_missing_required_setting(self):
        [error] = _errors({})
        assert error.code == CODE
        assert error.instance_id == "n_00000001"
        assert "'prompt' is required" in error.message
        assert "'analyze'" in error.message

    def test_an_option_that_is_not_offered(self):
        [error] = _errors({"prompt": "x", "mode": "slow"})
        assert "'mode' is not one of the allowed options" in error.message

    def test_a_value_out_of_range(self):
        [error] = _errors({"prompt": "x", "maxTokens": 100000})
        assert "'maxTokens' is above the maximum" in error.message

    def test_each_field_once(self):
        assert len(_errors({"prompt": "", "mode": "slow"})) == 2


class TestNeverReports:
    def test_a_required_setting_with_a_default(self):
        # `model` is required but has a default.
        assert _errors({"prompt": "x"}) == []

    def test_a_wired_or_conditional_required_parameter(self):
        # `source` arrives on a connection; `language` shows only for one mode.
        assert _errors({"prompt": "x"}) == []

    def test_a_numeric_string_for_a_number(self):
        assert _errors({"prompt": "x", "maxTokens": "4096"}) == []

    def test_a_value_filled_in_at_run_time(self):
        # References and template variables, in any declared type (603 shipped templates).
        assert _errors({"prompt": "x", "maxTokens": "{{nodes.plan.output.tokens}}"}) == []
        assert _errors({"prompt": "x", "mode": "${persona_mode}"}) == []
        assert _errors({"prompt": "{{prev.output.text}}"}) == []

    def test_a_composite_rule(self):
        schema = {
            "type": "object",
            "properties": {"out": {"oneOf": [{"type": "string"}, {"type": "number"}]}},
        }
        assert _errors({"out": {"a": 1}}, {"analyze-image": {"config_schema": schema}}) == []

    def test_the_canvas_bookkeeping_keys(self):
        assert _errors({"prompt": "x", "label": "Analyze", "__nodeId": "analyze-image"}) == []

    def test_a_node_without_a_schema_or_definition(self):
        assert validate_node_settings([_node({}, node_type="other")], DEFINITIONS) == []
        assert _errors({}, {"analyze-image": {"config_schema": {}}}) == []

    def test_camel_case_catalog_keys(self):
        camel = {
            "analyze-image": {
                "configSchema": SCHEMA,
                "parameters": [
                    {**p, "inputMode": p.pop("input_mode")} if "input_mode" in p else dict(p)
                    for p in [dict(x) for x in PARAMETERS]
                ],
            }
        }
        assert _errors({"prompt": "x"}, camel) == []
        assert len(_errors({}, camel)) == 1


class TestTheCatalogAsTheApiSendsIt:
    def test_numeric_bounds_sent_as_strings(self):
        # Found on a test deployment: the nodes API serializes bounds as strings ("maximum": "1000000"),
        # and jsonschema raised comparing a number with one: a 502 on every validation.
        schema = {
            "type": "object",
            "properties": {"maxTokens": {"type": "number", "minimum": "0", "maximum": "8192"}},
        }
        defs = {"analyze-image": {"config_schema": schema}}
        assert _errors({"maxTokens": 100}, defs) == []
        [error] = _errors({"maxTokens": 9000}, defs)
        assert "above the maximum" in error.message

    def test_a_schema_the_validator_cannot_run_is_skipped(self):
        defs = {"analyze-image": {"config_schema": {"properties": {"x": {"maximum": "lots"}}}}}
        assert _errors({"x": 5}, defs) == []

    def test_numeric_options_sent_as_strings(self):
        # Found on a dev environment: audio-proxy's select options arrive as "enum": ["44100", "48000"]
        # beside "type": "integer", so a configured 48000 was "not one of the allowed options"
        # and Default-Video-Pipeline could not be saved.
        schema = {
            "type": "object",
            "properties": {
                "sample_rate": {"type": "integer", "enum": ["44100", "48000"]},
                "channels": {"type": "integer", "const": "2"},
            },
        }
        defs = {"analyze-image": {"config_schema": schema}}
        assert _errors({"sample_rate": 48000, "channels": 2}, defs) == []
        [error] = _errors({"sample_rate": 22050, "channels": 2}, defs)
        assert "not one of the allowed options" in error.message

    def test_string_options_keep_their_strings(self):
        schema = {"type": "object", "properties": {"code": {"type": "string", "enum": ["1", "2"]}}}
        defs = {"analyze-image": {"config_schema": schema}}
        assert _errors({"code": "1"}, defs) == []
        assert len(_errors({"code": 1}, defs)) == 1


# ---------------------------------------------------------------------------
# Field-level errors, required_when and applies_when
# ---------------------------------------------------------------------------

import json  # noqa: E402
from pathlib import Path  # noqa: E402

_GE2 = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "extensions/nodes/generate-embeddings/1.0.0/node-manifest.json"
    ).read_text()
)


def _ge2_definition() -> dict:
    """Generate Embeddings as the catalog serves it: parameters kept as authored."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from nodes.domain.models import NodeVersionDefinition  # noqa: PLC0415

    definition = NodeVersionDefinition.model_validate(_GE2)
    return {
        "config_schema": definition.config_schema,
        "parameters": [p.model_dump(mode="json", exclude_none=True) for p in definition.parameters],
    }


def _ge2_errors(configuration: dict):
    return validate_node_settings(
        [_node(configuration, node_type="generate-embeddings")],
        {"generate-embeddings": _ge2_definition()},
    )


_PINNED = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "amazon.titan-embed-text-v2:0",
}


class TestFieldLevelErrors:
    def test_an_error_names_its_field_scope_and_params(self):
        [error] = _errors({})
        assert error.field == "prompt"
        assert error.field_scope == "parameter"
        assert error.params == {"alias": "analyze", "field": "prompt", "rule": "REQUIRED"}


class TestRequiredWhen:
    def test_empty_text_for_text_is_required(self):
        errors = _ge2_errors({"model": _PINNED, "modality": "text", "text": "  "})
        assert [(e.code, e.field) for e in errors] == [(CODE, "text")]

    def test_absent_text_for_text_is_required(self):
        errors = _ge2_errors({"model": _PINNED, "modality": "text"})
        assert [e.field for e in errors] == ["text"]

    def test_a_reference_is_resolved_at_run_time(self):
        assert (
            _ge2_errors(
                {"model": _PINNED, "modality": "text", "text": "{{nodes.on_proxy.output.title}}"}
            )
            == []
        )

    def test_no_text_for_an_image(self):
        assert _ge2_errors({"model": _PINNED, "modality": "image"}) == []

    def test_a_group_child_reports_the_dotted_field(self):
        definition = {
            "config_schema": {"type": "object", "properties": {"processor": {"type": "object"}}},
            "parameters": [
                {
                    "name": "processor",
                    "type": "group",
                    "children": [
                        {"name": "mode", "type": "select", "default": "fixed"},
                        {
                            "name": "duration",
                            "type": "number",
                            "requiredWhen": {"field": "mode", "equals": "fixed"},
                        },
                    ],
                }
            ],
        }
        errors = validate_node_settings(
            [_node({"processor": {"mode": "fixed"}}, node_type="g")], {"g": definition}
        )
        assert [e.field for e in errors] == ["processor.duration"]
        assert (
            validate_node_settings(
                [_node({"processor": {"mode": "dynamic"}}, node_type="g")], {"g": definition}
            )
            == []
        )


class TestAppliesWhen:
    def test_a_value_left_behind_on_an_inapplicable_field_is_not_checked(self):
        """segmentationDurationSec 99 is out of range, but it does not apply to Text."""
        assert (
            _ge2_errors(
                {
                    "model": _PINNED,
                    "modality": "text",
                    "text": "hello",
                    "segmentationDurationSec": 99,
                }
            )
            == []
        )

    def test_the_same_value_is_checked_where_it_applies(self):
        errors = _ge2_errors({"model": _PINNED, "modality": "video", "segmentationDurationSec": 99})
        assert [e.field for e in errors] == ["segmentationDurationSec"]
