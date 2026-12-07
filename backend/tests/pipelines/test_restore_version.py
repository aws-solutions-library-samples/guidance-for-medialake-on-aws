"""Restoring a pipeline version.

``POST /pipelines/{id}/rollback`` writes the target version's configuration back to the
pipeline, as a new version, so the canvas, the next save and the next deploy use it.
"""

from __future__ import annotations

import copy
import json
from unittest.mock import patch

import pytest
from domain.version_graph import NoGraphToRestore, configuration_to_restore

from .test_api_routes import (  # noqa: F401 — the `app` fixture
    TENANT_ID,
    _make_event,
    _MockContext,
    _resolve,
    _sample_create_body,
    app,
)


@pytest.fixture
def versioned_app(app):  # noqa: F811 — pytest fixture by name
    import pipelines.api.routes.manage_versions as mv
    from pipelines.api.routes.manage_versions import register_version_routes

    mv._repository = None
    register_version_routes(app)
    # The shared helper patches the CRUD route modules' context; this one too, and its
    # own publish_event binding.
    with (
        patch.object(mv, "get_current_context", return_value=_MockContext()),
        patch.object(mv, "publish_event"),
    ):
        yield app
    mv._repository = None


def _repo():
    import pipelines.api.routes.update_pipeline as up

    return up._get_repository()


def _created(api) -> str:
    result = _resolve(api, _make_event("POST", "/pipelines", body=_sample_create_body()))
    assert result["statusCode"] == 201, result["body"]
    return result["body"]["data"]["pipelineId"]


def _save_version_2(api, pipeline_id: str) -> None:
    config = copy.deepcopy(_sample_create_body()["configuration"])
    config["nodes"][1]["configuration"] = {"preset": "fast"}
    config["nodes"][1]["label"] = "Transcode fast"
    config["nodes"][1]["position"] = {"x": 640, "y": 80}
    result = _resolve(
        api, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config})
    )
    assert result["body"]["data"]["currentVersion"] == 2, result["body"]


def _rollback(api, pipeline_id: str, version: int) -> dict:
    return _resolve(
        api,
        _make_event("POST", f"/pipelines/{pipeline_id}/rollback", body={"target_version": version}),
    )


class TestRestore:
    def test_restoring_version_1_brings_its_configuration_back(self, versioned_app):
        pipeline_id = _created(versioned_app)
        _save_version_2(versioned_app, pipeline_id)
        assert _repo().get(TENANT_ID, pipeline_id).configuration.nodes[1].configuration

        result = _rollback(versioned_app, pipeline_id, 1)
        assert result["statusCode"] == 200, result["body"]
        assert result["body"]["data"]["newVersion"] == 3

        stored = _repo().get(TENANT_ID, pipeline_id)
        assert stored.current_version == 3
        node = stored.configuration.nodes[1]
        assert node.configuration == {}
        assert node.position == {"x": 200, "y": 0}
        # The history keeps version 2, and version 3 records what was restored.
        assert _repo().get_version(TENANT_ID, pipeline_id, 2) is not None
        row = json.loads(_repo().get_version(TENANT_ID, pipeline_id, 3)["snapshot"])
        assert row["configuration"]["nodes"][1]["configuration"] == {}

    def test_the_restored_pipeline_reads_back_through_get(self, versioned_app):
        pipeline_id = _created(versioned_app)
        _save_version_2(versioned_app, pipeline_id)
        _rollback(versioned_app, pipeline_id, 1)
        got = _resolve(versioned_app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        nodes = got["body"]["data"]["configuration"]["nodes"]
        assert nodes[1]["configuration"] == {}
        assert got["body"]["data"]["currentVersion"] == 3

    def test_the_current_version_cannot_be_restored(self, versioned_app):
        pipeline_id = _created(versioned_app)
        assert _rollback(versioned_app, pipeline_id, 1)["statusCode"] == 400

    def test_an_unknown_version_is_not_found(self, versioned_app):
        pipeline_id = _created(versioned_app)
        _save_version_2(versioned_app, pipeline_id)
        assert _rollback(versioned_app, pipeline_id, 0)["statusCode"] in (400, 422)


class TestConfigurationToRestore:
    def test_a_graph_row_is_restored_whole(self):
        graph = {"nodes": [{"instance_id": "a"}], "edges": [], "settings": {"timeout": 60}}
        rows = {1: {"snapshot": json.dumps({"configuration": graph})}}
        assert configuration_to_restore(rows.get, 1) == graph

    def test_an_audit_row_takes_the_earlier_graph_with_its_pins(self):
        graph = {"nodes": [{"instance_id": "a", "version": "1.0.0"}], "edges": []}
        rows = {
            1: {"snapshot": json.dumps({"configuration": graph})},
            2: {"snapshot": json.dumps({"nodes": [{"instance_id": "a", "version": "1.0.1"}]})},
        }
        assert configuration_to_restore(rows.get, 2)["nodes"][0]["version"] == "1.0.1"

    def test_a_row_without_a_graph_is_refused(self):
        rows = {1: {"snapshot": json.dumps({"note": "thin"})}}
        with pytest.raises(NoGraphToRestore):
            configuration_to_restore(rows.get, 1)
