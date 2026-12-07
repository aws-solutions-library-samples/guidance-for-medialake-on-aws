"""A node parameter left at its manifest default reaches the node at run time.

The settings panel shows a parameter's default and saves only values that differ from
it, so a parameter left at its default is absent from the stored configuration. The
compiler baked only stored values into ``context.config``, and a handler reading the
parameter got ``None``: a node declaring ``sourcePath`` default ``"analysis"`` failed
with ``no items at sourcePath=None`` until a non-default value was typed in.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
from domain.parameter_defaults import with_parameter_defaults
from infra.sfn_generator import SfnDefinitionGenerator

#: Shaped like a list-walking node's declared parameters, as the catalog holds them.
_COLLECT_PARAMETERS = [
    {"name": "sourcePath", "type": "string", "label": "Source path", "default": "analysis"},
    {"name": "listPath", "type": "string", "label": "List path", "default": "segments"},
    {"name": "collect", "type": "json", "label": "Collect", "required": True},
]


def _node(configuration: dict, *, node_type: str = "collect-entities") -> NodeConfig:
    return NodeConfig(
        instance_id="n_collect",
        node_type=node_type,
        alias="collect",
        category=NodeCategory.DATA_TRANSFORMATION,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=configuration,
        version="1.0.0",
    )


def _context_config(node: NodeConfig, node_parameters: dict | None) -> dict:
    asl = SfnDefinitionGenerator().generate(
        [node], [], PipelineSettings(), node_parameters=node_parameters
    )
    return asl["States"]["collect"]["Parameters"]["Payload"]["context"]["config"]


# --- the merge -----------------------------------------------------------------


def test_an_absent_parameter_gets_its_default():
    assert with_parameter_defaults({"collect": []}, _COLLECT_PARAMETERS) == {
        "collect": [],
        "sourcePath": "analysis",
        "listPath": "segments",
    }


def test_a_stored_value_is_kept():
    out = with_parameter_defaults({"sourcePath": "analysis_json"}, _COLLECT_PARAMETERS)
    assert out["sourcePath"] == "analysis_json"


@pytest.mark.parametrize("stored", [None, ""])
def test_a_stored_empty_value_is_kept(stored):
    """A present key is the value, as the condition evaluator reads it."""
    out = with_parameter_defaults({"sourcePath": stored}, _COLLECT_PARAMETERS)
    assert out["sourcePath"] == stored


def test_a_parameter_without_a_default_stays_absent():
    assert "collect" not in with_parameter_defaults({}, _COLLECT_PARAMETERS)


@pytest.mark.parametrize("mode", ["wired", "either"])
def test_a_wired_parameter_is_not_filled(mode):
    """Its value may arrive on a connection; a default in the config would shadow it."""
    parameters = [{"name": "items", "type": "json", "default": [], "input_mode": mode}]
    assert with_parameter_defaults({}, parameters) == {}
    camel = [{"name": "items", "type": "json", "default": [], "inputMode": mode}]
    assert with_parameter_defaults({}, camel) == {}


def test_an_explicit_config_mode_is_filled():
    parameters = [{"name": "limit", "type": "number", "default": 5, "input_mode": "config"}]
    assert with_parameter_defaults({}, parameters) == {"limit": 5}


def test_a_hidden_parameter_is_not_filled():
    parameters = [
        {"name": "mode", "type": "select", "default": "count"},
        {
            "name": "seconds",
            "type": "number",
            "default": 30,
            "visible_when": {"field": "mode", "equals": "duration"},
        },
    ]
    assert with_parameter_defaults({}, parameters) == {"mode": "count"}
    assert with_parameter_defaults({"mode": "duration"}, parameters) == {
        "mode": "duration",
        "seconds": 30,
    }


def test_an_inapplicable_parameter_is_not_filled():
    parameters = [
        {"name": "modality", "type": "select", "default": "text"},
        {
            "name": "frames",
            "type": "number",
            "default": 8,
            "applies_when": {"field": "modality", "in": ["video"]},
        },
    ]
    assert with_parameter_defaults({}, parameters) == {"modality": "text"}
    assert with_parameter_defaults({"modality": "video"}, parameters)["frames"] == 8


def test_an_unparseable_rule_does_not_hide_the_parameter():
    parameters = [
        {"name": "limit", "type": "number", "default": 5, "visible_when": {"bogus": 1}},
    ]
    assert with_parameter_defaults({}, parameters) == {"limit": 5}


def test_decimal_defaults_become_json_numbers():
    parameters = [
        {"name": "count", "type": "number", "default": Decimal("3")},
        {"name": "ratio", "type": "number", "default": Decimal("0.5")},
        {"name": "nested", "type": "json", "default": {"steps": [Decimal("2")]}},
    ]
    out = with_parameter_defaults({}, parameters)
    assert out == {"count": 3, "ratio": 0.5, "nested": {"steps": [2]}}
    assert isinstance(out["count"], int)
    json.dumps(out)


def test_no_parameters_returns_the_configuration():
    assert with_parameter_defaults({"a": 1}, None) == {"a": 1}


# --- the compiled definition ---------------------------------------------------


def test_the_node_receives_the_default_its_settings_leave_out():
    config = _context_config(
        _node({"collect": []}), {"collect-entities@1.0.0": _COLLECT_PARAMETERS}
    )
    assert config["sourcePath"] == "analysis"
    assert config["listPath"] == "segments"


def test_the_node_keeps_a_value_it_sets():
    config = _context_config(
        _node({"sourcePath": "analysis_json"}), {"collect-entities@1.0.0": _COLLECT_PARAMETERS}
    )
    assert config["sourcePath"] == "analysis_json"
    assert config["listPath"] == "segments"


def test_another_versions_parameters_do_not_apply():
    config = _context_config(_node({}), {"collect-entities@2.0.0": _COLLECT_PARAMETERS})
    assert config == {}


def test_without_parameters_the_stored_settings_go_as_they_are():
    assert _context_config(_node({"collect": []}), None) == {"collect": []}


# --- the deploy worker ---------------------------------------------------------


def _ddb_item(row: dict) -> dict:
    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    plain = json.loads(json.dumps(row), parse_float=Decimal, parse_int=Decimal)
    return {k: serializer.serialize(v) for k, v in plain.items()}


class _FakeNodesTable:
    def __init__(self, rows: dict[str, dict]):
        self._rows = rows

    def batch_get_item(self, RequestItems):  # noqa: N803 — boto3's keyword
        ((table, req),) = RequestItems.items()
        found = [
            _ddb_item(self._rows[key["SK"]["S"]])
            for key in req["Keys"]
            if key["SK"]["S"] in self._rows
        ]
        return {"Responses": {table: found}}


_ROWS = {
    # The summary mirrors the NEWEST version, whose default differs.
    "NODE#collect-entities": {
        "node_id": "collect-entities",
        "entity_type": "NodeDefinition",
        "version": "2.0.0",
        "execution_pattern": "lambda",
        "parameters": [{"name": "sourcePath", "type": "string", "default": "newest"}],
    },
    "NODE#collect-entities#VERSION#1.0.0": {
        "node_id": "collect-entities",
        "entity_type": "NodeVersion",
        "version": "1.0.0",
        "execution_pattern": "lambda",
        "runtime": "python3.13",
        "parameters": [
            *_COLLECT_PARAMETERS,
            {"name": "batchSize", "type": "number", "default": 25},
        ],
    },
}


@pytest.fixture
def handler(monkeypatch):
    import boto3

    import pipelines.workers.deploy_pipeline.handler as h

    monkeypatch.setenv("NODES_TABLE", "nodes-table")
    monkeypatch.setattr(boto3, "client", lambda *_a, **_kw: _FakeNodesTable(_ROWS))
    monkeypatch.setattr(
        h,
        "_resolve_artifact_from_ssm",
        lambda *_a: (
            "nodes/collect-entities/1.0.0.zip",
            "abc",
            "python3.13",
            None,
            "zip",
            None,
            None,
        ),
    )
    return h


def test_the_deploy_compiles_with_the_pinned_versions_defaults(handler):
    defs = handler._fetch_node_definitions({"collect-entities"}, {"collect-entities": "1.0.0"})
    parameters = handler._node_parameters_map(defs)
    assert list(parameters) == ["collect-entities@1.0.0"]

    config = _context_config(_node({"collect": []}), parameters)
    assert config["sourcePath"] == "analysis"
    assert config["batchSize"] == 25
    assert isinstance(config["batchSize"], int)


def test_the_summarys_parameters_never_stand_in_for_another_version(handler):
    catalog_item = {"version": "2.0.0", "parameters": [{"name": "x", "default": 1}]}
    assert handler._version_parameters(catalog_item, "1.0.0") == []
    assert handler._version_parameters(catalog_item, "2.0.0") == catalog_item["parameters"]


def test_the_hash_sees_the_defaults(handler):
    """The hash decides whether the state machine is redeployed, so it must compile
    the same config the deploy ships."""
    defs = handler._fetch_node_definitions({"collect-entities"}, {"collect-entities": "1.0.0"})
    nodes = [_node({"collect": []})]
    with_defaults = handler._build_sfn_hash(
        SfnDefinitionGenerator(),
        PipelineSettings(),
        node_parameters=handler._node_parameters_map(defs),
    )
    without = handler._build_sfn_hash(SfnDefinitionGenerator(), PipelineSettings())
    assert with_defaults(nodes, [], {}) != without(nodes, [], {})
