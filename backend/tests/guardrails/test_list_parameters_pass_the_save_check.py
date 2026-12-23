"""A pipeline can give the list parameters of the collections and EDL nodes a literal list.

``POST /pipelines`` checks every node's settings against the schema derived from its manifest
(PIPE_035). A ``json`` parameter with no ``value_schema`` is derived as an OBJECT, so a literal
list is refused with ``WRONG_TYPE``. The nodes' own unit tests call the handler directly and
never meet that check, which is how Add Collection Items, Remove Collection Items, Build Clip
List and Write Edit Decision List shipped unable to take the list their description tells you
to give them. Found on a deployed stack: the create was answered 400.

Each case below is the shape a pipeline author writes, run through the same function the save
path runs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO = Path(__file__).resolve().parents[3]
_NODES = _REPO / "extensions" / "nodes"

for _p in (_REPO / "backend" / "src", _REPO / "backend" / "src" / "pipelines"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from domain.node_settings import validate_node_settings  # noqa: E402

from nodes.domain.models import NodeVersionDefinition  # noqa: E402


def _definition(node_type: str) -> dict:
    raw = json.loads((_NODES / node_type / "1.0.0" / "node-manifest.json").read_text())
    definition = NodeVersionDefinition.model_validate(raw)
    return {
        "config_schema": definition.config_schema,
        "parameters": [p.model_dump(mode="json", exclude_none=True) for p in definition.parameters],
        "connections": raw.get("connections") or {},
    }


def _errors(node_type: str, configuration: dict) -> list[str]:
    node = SimpleNamespace(
        instance_id="n_1",
        node_type=node_type,
        alias="step",
        version="1.0.0",
        configuration=configuration,
    )
    found = validate_node_settings([node], {node_type: _definition(node_type)})
    return [f"{e.code}:{getattr(e, 'field', '')}" for e in found]


_SEGMENT = {
    "kind": "asset_segment",
    "assetId": "a1",
    "extent": {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": 1000, "rate": 1000},
            "duration": {"value": 2000, "rate": 1000},
        },
    },
}

# (node, parameter, the value a pipeline author writes)
LIST_CASES = [
    ("add-collection-items", "items", ["a1", {"assetId": "a2", "start": 1, "end": 2}, _SEGMENT]),
    ("remove-collection-items", "items", ["ASSET#a1", "a2"]),
    ("build-clip-list", "items", ["a1", _SEGMENT]),
    (
        "write-edl",
        "clips",
        [{"name": "A001", "source_start_ms": 0, "source_end_ms": 5000, "reel": "A001"}],
    ),
]


@pytest.mark.parametrize(("node", "parameter", "value"), LIST_CASES)
def test_a_literal_list_is_accepted(node, parameter, value):
    assert _errors(node, {parameter: value}) == []


@pytest.mark.parametrize(("node", "parameter", "value"), LIST_CASES)
def test_one_object_and_a_reference_are_accepted_too(node, parameter, value):
    """The handlers read a single object as a list of one, and an expression at run time."""
    assert _errors(node, {parameter: value[-1]}) == []
    assert _errors(node, {parameter: "{{nodes.upstream.output.items}}"}) == []


@pytest.mark.parametrize(("node", "parameter", "value"), LIST_CASES)
def test_a_number_or_a_flag_is_still_refused(node, parameter, value):
    for wrong in (7, True):
        assert _errors(node, {parameter: wrong}) != [], (node, parameter, wrong)


def test_the_object_parameters_still_take_an_object():
    assert _errors("update-collection", {"metadata": {"a": 1}}) == []
    assert _errors("create-collection", {"name": "x", "metadata": {"a": 1}}) == []
    assert _errors("update-collection-item", {"item": {"assetId": "a1"}}) == []
