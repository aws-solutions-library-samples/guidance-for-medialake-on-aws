"""Save kinds, full version snapshots, the edit counter and the diff engine."""

from __future__ import annotations

import copy
import json

from domain import projections
from domain.services import VersionDiffEngine

from .test_api_routes import (  # noqa: F401 — the `app` fixture
    TENANT_ID,
    _make_event,
    _resolve,
    _sample_create_body,
    app,
)


def _config() -> dict:
    return copy.deepcopy(_sample_create_body()["configuration"])


def _patch(app, pipeline_id: str, config: dict) -> dict:  # noqa: F811
    return _resolve(
        app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config})
    )


def _created(app) -> str:  # noqa: F811
    result = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))
    assert result["statusCode"] == 201, result["body"]
    return result["body"]["data"]["pipelineId"]


def _stored(pipeline_id: str):
    import pipelines.api.routes.update_pipeline as up

    return up._get_repository().get(TENANT_ID, pipeline_id)


class TestSaveKinds:
    def test_a_rename_is_presentation_and_mints_no_version(self, app):  # noqa: F811
        pipeline_id = _created(app)
        config = _config()
        config["nodes"][1]["label"] = "Transcode proxy"
        result = _patch(app, pipeline_id, config)
        assert result["body"]["data"]["updatedFields"] == ["presentation"]
        stored = _stored(pipeline_id)
        assert stored.current_version == 1
        assert stored.edit_revision == 2
        assert stored.configuration.nodes[1].label == "Transcode proxy"

    def test_a_note_and_a_move_together_report_both(self, app):  # noqa: F811
        pipeline_id = _created(app)
        config = _config()
        config["nodes"][1]["note"] = "Owned by media."
        config["nodes"][1]["position"] = {"x": 999, "y": 1}
        result = _patch(app, pipeline_id, config)
        assert result["body"]["data"]["updatedFields"] == ["presentation", "layout"]

    def test_a_move_alone_moves_neither_counter(self, app):  # noqa: F811
        pipeline_id = _created(app)
        config = _config()
        config["nodes"][1]["position"] = {"x": 999, "y": 1}
        result = _patch(app, pipeline_id, config)
        assert result["body"]["data"]["updatedFields"] == ["layout"]
        stored = _stored(pipeline_id)
        assert (stored.current_version, stored.edit_revision) == (1, 1)

    def test_a_definition_change_writes_the_whole_configuration(self, app):  # noqa: F811
        import pipelines.api.routes.update_pipeline as up

        pipeline_id = _created(app)
        config = _config()
        config["nodes"][1]["configuration"] = {"preset": "fast"}
        config["nodes"][1]["label"] = "Transcode"
        result = _patch(app, pipeline_id, config)
        assert result["body"]["data"]["updatedFields"] == ["configuration"]
        stored = _stored(pipeline_id)
        assert (stored.current_version, stored.edit_revision) == (2, 2)
        row = up._get_repository().get_version(TENANT_ID, pipeline_id, 2)
        snapshot = json.loads(row["snapshot"])
        node = snapshot["configuration"]["nodes"][1]
        assert node["configuration"] == {"preset": "fast"}
        assert node["label"] == "Transcode"
        assert node["position"] == {"x": 200, "y": 0}
        assert snapshot["configuration"]["edges"][0]["id"] == "e_001"

    def test_get_returns_the_edit_revision(self, app):  # noqa: F811
        pipeline_id = _created(app)
        got = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        assert got["body"]["data"]["editRevision"] == 1


class TestProjections:
    def test_presentation_lineage_and_layout_are_not_definition(self):
        a = _config()
        b = copy.deepcopy(a)
        b["nodes"][1].update(
            label="Renamed",
            note="n",
            faceOverrides={"x": True},
            sourcePresetId="p",
            position={"x": 1, "y": 2},
        )
        assert projections.definition(a) == projections.definition(b)
        assert projections.presentation(a) != projections.presentation(b)
        assert projections.save_kind(b, a) == ["presentation", "layout"]

    def test_a_byte_identical_save_records_nothing(self):
        assert projections.save_kind(_config(), _config()) == []


class TestDiffEngine:
    def _snapshot(self, config: dict, **extra) -> dict:
        return {"configuration": config, **extra}

    def test_a_rename_or_move_is_not_a_modification(self):
        old = _config()
        new = copy.deepcopy(old)
        new["nodes"][1]["label"] = "Renamed"
        new["nodes"][1]["position"] = {"x": 5, "y": 5}
        diff = VersionDiffEngine.compare_versions(self._snapshot(old), self._snapshot(new))
        assert diff["nodes"]["modified"] == []

    def test_a_parameter_change_is_and_deploy_rows_read_the_same(self):
        old = _config()
        new = copy.deepcopy(old)
        new["nodes"][1]["configuration"] = {"preset": "fast"}
        deployed = self._snapshot(old, compiler_manifest={"states": {}})
        diff = VersionDiffEngine.compare_versions(deployed, self._snapshot(new))
        assert diff["nodes"]["modified"] == ["n_def67890"]
        assert diff["nodes"]["added"] == []

    def test_a_row_without_a_graph_is_not_recorded(self):
        audit = {"node_type": "transcode-video", "from": "1.0.0", "to": "1.0.1"}
        diff = VersionDiffEngine.compare_versions(audit, self._snapshot(_config()))
        assert diff == {"graph": "not_recorded", "side": "old"}

    def test_settings_changes_are_listed(self):
        old = _config()
        new = copy.deepcopy(old)
        new["settings"]["timeout"] = 60
        diff = VersionDiffEngine.compare_versions(self._snapshot(old), self._snapshot(new))
        assert diff["settings"]["changed"]["timeout"] == {"old": 3600, "new": 60}
