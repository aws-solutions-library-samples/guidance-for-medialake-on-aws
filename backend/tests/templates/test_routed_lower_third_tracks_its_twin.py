"""The content-routed lower-third pipeline starts on the Content Routing namespace.

``news-interview-lower-third-routed-pipeline`` exists because a body has exactly one trigger
node, so "start on routing" cannot be a variable of ``news-interview-lower-third-pipeline``.
It began as that pipeline's twin plus one trigger condition; it is now the web-verified
lower-third (web search on every name, Resolve Entities, a Programme segments lane) and no
longer tracks the unrouted body. What it keeps from the twin line, and what this pins:

* one extra trigger condition, on ``analysis.content-routing`` (the namespace the Content
  Routing schema's block claims, named literally), filtered on ``editorialDomain``;
* its own display name and producer label, distinct from the unrouted pipeline's, so the
  two never write under one name;
* a dependency on the Content Routing schema that claims that namespace.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

_PIPELINES = Path(__file__).resolve().parents[3] / "extensions/templates/resources/pipelines"
TWIN = "news-interview-lower-third-pipeline"
ROUTED = "news-interview-lower-third-routed-pipeline"

ROUTING_CONDITION = {
    "id": "routing",
    "kind": "metadata",
    "namespace": "analysis.content-routing",
    "where": [
        {
            "field": "editorialDomain",
            "op": "in",
            "values": "${lower_third_routed_editorial_domains}",
        }
    ],
}


def _dir(resource: str) -> Path:
    return _PIPELINES / resource / "1.0.0"


def _body(resource: str) -> dict[str, Any]:
    return json.loads((_dir(resource) / "body.json").read_text())


def _manifest(resource: str) -> dict[str, Any]:
    return yaml.safe_load((_dir(resource) / "manifest.yaml").read_text())


def _variables(resource: str) -> dict[str, dict[str, Any]]:
    return {v["name"]: v for v in _manifest(resource)["spec"]["variables"]}


def _trigger(body: dict[str, Any]) -> dict[str, Any]:
    [trigger] = [n for n in body["nodes"] if n["nodeType"] == "asset-conditions-trigger"]
    return trigger


def test_the_routing_condition_is_the_last_trigger_condition() -> None:
    conditions = _trigger(_body(ROUTED))["configuration"]["conditions"]
    assert conditions[-1] == ROUTING_CONDITION, conditions


def test_the_routed_variant_writes_under_its_own_label_and_name() -> None:
    routed = _variables(ROUTED)
    twin = _variables(TWIN)
    assert (
        routed["lower_third_routed_producer_label"]["default"]
        != (twin["lower_third_producer_label"]["default"])
    )
    assert routed["lower_third_routed_pipeline_name"]["substitute_into"] == "display_name"
    assert (
        routed["lower_third_routed_pipeline_name"]["default"]
        != (twin["lower_third_pipeline_name"]["default"])
    )


def test_the_routing_namespace_is_named_not_asked() -> None:
    """The routing namespace is the name the Content Routing schema's block claims, so no
    variable asks for it and no placeholder keeps the pipeline dormant. It is not a
    ``{{ref:...}}``: a ref resolves to the block id, which no block claims as a namespace."""
    assert "content_routing_namespace_id" not in _variables(ROUTED)
    newest = json.loads((_dir(ROUTED) / "body.json").read_text())
    conditions = _trigger(newest)["configuration"]["conditions"]
    [routing] = [c for c in conditions if c["id"] == "routing"]
    assert routing["namespace"] == "analysis.content-routing"
    # Which routed content starts it.
    assert _variables(ROUTED)["lower_third_routed_editorial_domains"]["default"] == ["news"]


def test_the_routed_manifest_depends_on_the_routing_schema() -> None:
    deps = _manifest(ROUTED)["spec"]["dependencies"]
    assert {
        "type": "references",
        "target": "content-routing-schema",
        "version_range": "^1.0.0",
        # The logical id the schema is planned under, the one the packages give it.
        "ref": "schema.content.routing",
    } in deps
