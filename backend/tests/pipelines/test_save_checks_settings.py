"""PIPE_035 and PIPE_039 run on every create and update.

Greenfield: no stored node or edge is grandfathered. A save never stores a step its
handler would refuse, nor a link from a port that cannot fire in the saved configuration.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
from domain.port_firing import CODE as PIPE_039
from domain.port_firing import validate_port_firing

from .test_api_routes import (  # noqa: F401 — the `app` fixture
    _make_event,
    _resolve,
    _sample_create_body,
    app,
)

_EMBED = {
    "config_schema": {
        "type": "object",
        "properties": {
            "modality": {"type": "string", "enum": ["text", "image"]},
            "dim": {"type": "integer", "maximum": 512},
        },
    },
    "parameters": [
        {"name": "modality", "type": "select", "default": "image"},
        {"name": "execution", "type": "select"},
        {"name": "dim", "type": "number"},
    ],
    "connections": {
        "inputs": [{"name": "in"}],
        "outputs": [
            {"name": "embeddings", "fires_when": {"field": "execution", "equals": "sync"}},
            {"name": "job_handle", "fires_when": {"field": "execution", "equals": "async"}},
            {"name": "failure"},
        ],
    },
}


def _node(alias: str, configuration: dict) -> SimpleNamespace:
    return SimpleNamespace(
        instance_id=f"n_{alias}", node_type="embed", alias=alias, configuration=configuration
    )


def _edge(source: str, handle: str) -> SimpleNamespace:
    return SimpleNamespace(source=source, source_handle=handle, target="n_next", target_handle="in")


class TestPortFiring:
    def test_a_link_from_a_port_that_does_not_fire_is_refused(self):
        node = _node("embed", {"execution": "sync"})
        [error] = validate_port_firing([node], [_edge("n_embed", "job_handle")], {"embed": _EMBED})
        assert error.code == PIPE_039
        assert error.instance_id == "n_embed" and error.field == "execution"
        assert "job_handle" in error.message

    def test_a_link_from_a_firing_port_or_an_unruled_one_passes(self):
        node = _node("embed", {"execution": "sync"})
        edges = [_edge("n_embed", "embeddings"), _edge("n_embed", "failure")]
        assert validate_port_firing([node], edges, {"embed": _EMBED}) == []

    def test_an_exclusive_outcome_port_is_not_checked(self):
        hook = SimpleNamespace(
            instance_id="n_h", node_type="send-webhook", alias="h", configuration={}
        )
        definition = {
            "connections": {
                "outputs": [{"name": "rejected", "fires_when": {"field": "x", "equals": 1}}]
            }
        }
        edge = SimpleNamespace(
            source="n_h", source_handle="rejected", target="t", target_handle="in"
        )
        assert validate_port_firing([hook], [edge], {"send-webhook": definition}) == []


@pytest.fixture
def embed_catalog(monkeypatch):
    import pipelines.api.routes._catalog as catalog

    definitions = {"transcode-video": _EMBED}
    monkeypatch.setattr(
        catalog,
        "resolve_catalog_definitions",
        lambda types, versions=None: (definitions, set(types)),
    )


def _body(configuration: dict, handle: str | None = None) -> dict:
    """The sample body with the second node's configuration, and optionally a link from
    ``handle`` on it to a third node."""
    body = copy.deepcopy(_sample_create_body())
    body["configuration"]["nodes"][1]["configuration"] = configuration
    if handle:
        sink = copy.deepcopy(body["configuration"]["nodes"][1])
        sink.update({"instance_id": "n_sink0001", "alias": "sink", "configuration": {}})
        body["configuration"]["nodes"].append(sink)
        body["configuration"]["edges"].append(
            {
                "id": "e_from_embed",
                "source": "n_def67890",
                "source_handle": handle,
                "target": "n_sink0001",
                "target_handle": "in",
                "data_type": "any",
            }
        )
    return body


def _codes(result: dict) -> list[str]:
    return [d["code"] for d in (result["body"].get("error", {}).get("details") or [])]


class TestOnSave:
    def test_create_refuses_a_setting_the_schema_refuses(self, app, embed_catalog):  # noqa: F811
        result = _resolve(app, _make_event("POST", "/pipelines", body=_body({"dim": 4096})))
        assert result["statusCode"] == 400, result["body"]
        assert "PIPE_035" in _codes(result)

    def test_create_refuses_a_link_from_a_port_that_cannot_fire(self, app, embed_catalog):  # noqa: F811
        result = _resolve(
            app,
            _make_event(
                "POST", "/pipelines", body=_body({"execution": "sync"}, handle="job_handle")
            ),
        )
        assert result["statusCode"] == 400, result["body"]
        assert "PIPE_039" in _codes(result)

    def test_update_checks_a_stored_node_too(self, app, embed_catalog, monkeypatch):  # noqa: F811
        import pipelines.api.routes._catalog as catalog

        # Created while the catalog knew nothing about the node, then saved unchanged.
        monkeypatch.setattr(
            catalog, "resolve_catalog_definitions", lambda types, versions=None: ({}, set(types))
        )
        created = _resolve(app, _make_event("POST", "/pipelines", body=_body({"dim": 4096})))
        assert created["statusCode"] == 201, created["body"]
        pid = created["body"]["data"]["pipelineId"]
        monkeypatch.setattr(
            catalog,
            "resolve_catalog_definitions",
            lambda types, versions=None: ({"transcode-video": _EMBED}, set(types)),
        )
        result = _resolve(
            app,
            _make_event(
                "PATCH",
                f"/pipelines/{pid}",
                body={"configuration": _body({"dim": 4096})["configuration"]},
            ),
        )
        assert result["statusCode"] == 400, result["body"]
        assert "PIPE_035" in _codes(result)
