"""GET /pipelines/executions/{id}/snapshot — never serves an audit record as a graph.

Found live: a Default-Video-Pipeline run at a version written by node-patch
adoption got the adoption record back as its "configuration" (18 nodes, no
edges), and replay drew the nodes as one unconnected column.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver

TENANT = "t-1"
PIPELINE = "p-video"
GRAPH = {
    "nodes": [
        {
            "instance_id": "n_trigger",
            "node_type": "t",
            "version": "1.0.0",
            "position": {"x": 0, "y": 0},
        },
        {
            "instance_id": "n_media_info",
            "node_type": "source-media-info",
            "version": "1.0.0",
            "position": {"x": 280, "y": 0},
        },
    ],
    "edges": [{"id": "e1", "source": "n_trigger", "target": "n_media_info"}],
}
ADOPTION = {
    "trigger": "node_patch",
    "outcome": "adopted",
    "node_type": "source-media-info",
    "from": "1.0.0",
    "to": "1.0.1",
    "instances": ["n_media_info"],
    "nodes": [
        {"instance_id": "n_trigger", "node_type": "t", "alias": "trigger", "version": "1.0.0"},
        {
            "instance_id": "n_media_info",
            "node_type": "source-media-info",
            "alias": "media_info",
            "version": "1.0.1",
        },
    ],
}


class _Exec:
    def get_execution(self, tenant_id, execution_id):
        return SimpleNamespace(pipeline_id=PIPELINE, pipeline_version=2)


class _Pipes:
    records = {1: {"configuration": GRAPH, "compiler_manifest": {}}, 2: ADOPTION}

    def get_version(self, tenant_id, pipeline_id, version):
        r = self.records.get(version)
        return {"snapshot": json.dumps(r)} if r else None

    def get(self, tenant_id, pipeline_id):  # pragma: no cover — must not be needed
        raise AssertionError("fell back to the current definition")


@pytest.fixture
def app():
    import pipelines.api.routes.get_execution_snapshot as mod
    from shared_utilities import register_exception_handlers

    mod._exec_repo, mod._pipeline_repo = _Exec(), _Pipes()
    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    mod.register_get_execution_snapshot_route(resolver)
    yield resolver, mod
    mod._exec_repo = mod._pipeline_repo = None


def test_an_adoption_version_returns_the_graph_that_ran(app):
    resolver, mod = app
    event = {
        "httpMethod": "GET",
        "path": "/pipelines/executions/x-1/snapshot",
        "resource": "/pipelines/executions/{executionId}/snapshot",
        "pathParameters": {"executionId": "x-1"},
        "headers": {},
        "queryStringParameters": None,
        "requestContext": {"requestId": "r"},
        "body": None,
        "isBase64Encoded": False,
    }
    with patch.object(mod, "get_current_context", return_value=SimpleNamespace(tenant_id=TENANT)):
        resp = resolver.resolve(event, {})
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["isAsRan"] is True
    cfg = data["configuration"]
    assert len(cfg["edges"]) == 1  # connected
    assert {n.get("position", {}).get("x") for n in cfg["nodes"]} == {0, 280}
    versions = {(n.get("instanceId") or n.get("instance_id")): n["version"] for n in cfg["nodes"]}
    assert versions["n_media_info"] == "1.0.1"  # the pin this version ran with
    assert "trigger" not in cfg or cfg.get("trigger") != "node_patch"
