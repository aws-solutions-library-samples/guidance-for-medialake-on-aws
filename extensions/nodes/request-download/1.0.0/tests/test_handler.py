"""request-download 1.0.0 — what is sent to the downloads service, and as whom."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler, resolve_actor  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceFailedError  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
SERVICE = "https://api.example.test"


class _Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Http:
    def __init__(self, response: _Response | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.response = response or _Response(
            202,
            {
                "data": {
                    "mode": "job",
                    "reused": False,
                    "job": {
                        "jobId": "dl-1",
                        "state": "queued",
                        "name": "social-renditions-rg-1",
                        "fileCount": 2,
                    },
                    "files": [],
                    "rejected": [],
                }
            },
        )

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"url": url, **kwargs})
        return self.response


def _rep(rep_id: str, *purposes: str) -> dict[str, Any]:
    return {"representationId": rep_id, "purposes": list(purposes)}


#: What each asset holds: a source file, a viewing proxy and a reframed copy.
TREE = {
    "a-1": [
        _rep("rep-src-1", "source/original"),
        _rep("rep-view-1", "proxy/viewing"),
        _rep("rep-rf-1", "proxy/reframe"),
    ],
    "a-2": [_rep("rep-src-2", "source/original"), _rep("rep-rf-2", "proxy/reframe")],
    "a-5": [_rep("rep-5", "proxy/reframe")],
}


class _Assets:
    def __init__(self, tree: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.tree = TREE if tree is None else tree
        self.reads: list[str] = []

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        self.reads.append(asset_id)
        return self.tree.get(asset_id, [])


def _ctx(
    config: dict[str, Any], http: _Http | None = None, assets: _Assets | None = None
) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-dl",
        execution_id="exec-dl",
        instance_id="n_dl",
        correlation_id="c1",
        node_id="request-download",
        version="1.1.0",
        node_run_id="nr-dl",
        config=config,
        logger=logging.getLogger("test-request-download"),
        data_bucket="data",
        execution_prefix="executions/t1/p-dl/exec-dl/",
    )
    ctx.http = http if http is not None else _Http()
    ctx.assets = assets if assets is not None else _Assets()
    return ctx


def _produced(*entries: tuple[str, str | None, list[str]]) -> list[dict[str, Any]]:
    return [
        {
            "asset_id": a,
            "representation_id": r,
            "version_id": "ver-1" if r else None,
            "kind": "representation" if r else "asset",
            "purposes": purposes,
            "execution_id": "exec-x",
        }
        for a, r, purposes in entries
    ]


def _batch_input(produced: list[dict[str, Any]], **batch: Any) -> NodeInput:
    """A batch-settled-trigger output as the node receives it."""
    return NodeInput(
        data={
            "schema": "trigger-output/3",
            "assetId": "a-1",
            "subject": {"kind": "asset", "assetId": "a-1"},
            "subjects": [{"kind": "asset", "assetId": "a-1"}, {"kind": "asset", "assetId": "a-2"}],
            "origin": {"kind": "batch", "triggeredBy": "user-7"},
            "params": {
                "batch": {
                    "batch_id": "rg-1",
                    "kind": "run_group",
                    "state": "settled",
                    "permissions_snapshot": ["assets:read", "assets:download", "pipelines:trigger"],
                    "batch_source": {"pipeline_name": "Social Reframe"},
                    "produced": produced,
                    **batch,
                }
            },
        }
    )


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestResolveActor:
    def test_batch_creator_and_exactly_the_snapshot(self):
        data = _batch_input([]).data
        user, perms = resolve_actor(data)
        assert user == "user-7"
        assert perms == ["assets:download", "assets:read", "pipelines:trigger"]

    def test_nothing_is_asserted_without_a_snapshot(self):
        """The authorizer trusts asserted scopes within the ceiling: adding
        assets:download here would GRANT it to a user who never held it."""
        assert resolve_actor({"origin": {"triggeredBy": "u"}}) == ("u", [])
        data = _batch_input([]).data
        data["params"]["batch"]["permissions_snapshot"] = ["assets:read"]
        assert resolve_actor(data) == ("user-7", ["assets:read"])

    def test_snapshot_junk_is_dropped_and_deduplicated(self):
        data = _batch_input([]).data
        data["params"]["batch"]["permissions_snapshot"] = ["assets:read", "", 3, "assets:read"]
        assert resolve_actor(data) == ("user-7", ["assets:read"])

    def test_initiator_fallbacks(self):
        assert resolve_actor({"initiator_user_id": "init"})[0] == "init"
        assert resolve_actor({})[0] == ""


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class TestHandler:
    def test_requests_a_zip_for_the_batch_as_its_creator(self):
        http = _Http()
        produced = _produced(
            ("a-1", "rep-rf-1", ["proxy/reframe"]),
            ("a-2", "rep-rf-2", ["proxy/reframe"]),
            ("a-1", "rep-rf-1", ["proxy/reframe"]),  # duplicate
        )
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            out = handler.__wrapped__(
                _ctx({"archive_name": "social-renditions-{batch_id}", "label": "Download"}, http),
                _batch_input(produced),
            )

        assert len(http.calls) == 1
        call = http.calls[0]
        assert call["url"] == f"{SERVICE}/v1/downloads"
        assert call["retry_on"] == frozenset()
        assert call["headers"] == {
            "X-On-Behalf-Of-User": "user-7",
            "X-On-Behalf-Of-Permissions": "assets:download,assets:read,pipelines:trigger",
        }
        assert call["json"] == {
            "items": [
                {"assetId": "a-1", "representationId": "rep-rf-1", "versionId": "ver-1"},
                {"assetId": "a-2", "representationId": "rep-rf-2", "versionId": "ver-1"},
            ],
            "quality": "viewing",
            "includeMetadata": False,
            "alwaysJob": True,
            "archiveName": "social-renditions-rg-1",
        }
        assert out.data["mode"] == "job"
        assert out.data["download_job_id"] == "dl-1"
        assert out.data["job_state"] == "queued"
        assert out.data["item_count"] == 2 and out.data["file_count"] == 2
        assert out.data["on_behalf_of"] == "user-7"
        assert out.data["restore_required"] is False
        assert_output_matches_manifest(out.data, _MANIFEST, handle="download", label="job")

    def test_single_item_still_becomes_a_job(self):
        http = _Http(
            _Response(
                200,
                {
                    "data": {
                        "mode": "job",
                        "reused": False,
                        "job": {"jobId": "dl-2", "state": "ready", "name": "x", "fileCount": 1},
                        "rejected": [],
                    }
                },
            )
        )
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            out = handler.__wrapped__(
                _ctx({}, http), _batch_input(_produced(("a-1", "rep-rf-1", ["proxy/reframe"])))
            )
        assert http.calls[0]["json"]["alwaysJob"] is True
        assert out.data["job_state"] == "ready"

    def test_restore_required_is_reported_not_failed(self):
        http = _Http(
            _Response(
                200, {"data": {"mode": "restore_required", "archivedCount": 1, "rejected": []}}
            )
        )
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            out = handler.__wrapped__(
                _ctx({}, http), _batch_input(_produced(("a-1", "rep-rf-1", ["proxy/reframe"])))
            )
        assert out.data["mode"] == "restore_required" and out.data["restore_required"] is True
        assert out.data["download_job_id"] == ""
        assert_output_matches_manifest(out.data, _MANIFEST, handle="download", label="restore")

    def test_no_initiator_is_permanent(self):
        payload = NodeInput(
            data={
                "origin": {"kind": "schedule", "triggeredBy": ""},
                "params": {"batch": {"produced": _produced(("a-1", "r", ["proxy/reframe"]))}},
            }
        )
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodePermanentError, match="no human initiator"):
                handler.__wrapped__(_ctx({}), payload)

    def test_no_items_fails_by_default_or_returns_none(self):
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodePermanentError, match="Nothing to download"):
                handler.__wrapped__(_ctx({}), _batch_input([]))
            out = handler.__wrapped__(_ctx({"fail_when_empty": False}), _batch_input([]))
        assert out.data["mode"] == "none" and out.data["item_count"] == 0

    def test_a_batch_that_produced_nothing_does_not_fall_back_to_the_trigger_asset(self):
        """The envelope carries assetId a-1; downloading its original would be wrong."""
        http = _Http()
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            out = handler.__wrapped__(_ctx({"fail_when_empty": False}, http), _batch_input([]))
        assert out.data["mode"] == "none" and http.calls == []

    def test_403_is_permanent_with_the_user_named(self):
        http = _Http(_Response(403, {"error": {"message": "forbidden"}}))
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodePermanentError, match="user-7"):
                handler.__wrapped__(
                    _ctx({}, http), _batch_input(_produced(("a-1", "r", ["proxy/reframe"])))
                )

    def test_429_throttled_and_5xx_transient_and_4xx_permanent(self):
        produced = _produced(("a-1", "r", ["proxy/reframe"]))
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodeThrottledError):
                handler.__wrapped__(_ctx({}, _Http(_Response(429, {}))), _batch_input(produced))
            with pytest.raises(NodeTransientError):
                handler.__wrapped__(_ctx({}, _Http(_Response(503, {}))), _batch_input(produced))
            with pytest.raises(NodePermanentError, match="too many"):
                handler.__wrapped__(
                    _ctx({}, _Http(_Response(400, {"error": {"message": "too many"}}))),
                    _batch_input(produced),
                )

    def test_items_from_an_upstream_representations_output(self):
        http = _Http()
        payload = _batch_input([])
        payload.data["params"]["batch"].pop("produced")
        payload.data["representations"] = [
            {
                "asset_id": "a-5",
                "representation_id": "rep-5",
                "version_id": "ver-1",
                "purposes": ["proxy/reframe"],
            }
        ]
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            out = handler.__wrapped__(_ctx({"archive_name": ""}, http), payload)
        assert http.calls[0]["json"]["items"] == [
            {"assetId": "a-5", "representationId": "rep-5", "versionId": "ver-1"}
        ]
        assert "archiveName" not in http.calls[0]["json"]
        assert out.data["on_behalf_of"] == "user-7"

    def test_no_snapshot_is_permanent_and_nothing_is_sent(self):
        """A manual run has an initiator but no batch snapshot: refuse before calling out,
        rather than asserting a scope the platform never recorded for the user."""
        http = _Http()
        payload = NodeInput(
            data={
                "origin": {"kind": "manual", "triggeredBy": "user-3"},
                "representations": [
                    {"asset_id": "a-5", "representation_id": "rep-5", "versionId": "ver-1"}
                ],
            }
        )
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodePermanentError, match="no permission snapshot"):
                handler.__wrapped__(_ctx({}, http), payload)
        assert http.calls == []

    def test_a_pipeline_author_cannot_choose_the_actor(self):
        """on_behalf_of is not a parameter: the initiator comes from the envelope only."""
        http = _Http()
        produced = _produced(("a-1", "rep-rf-1", ["proxy/reframe"]))
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            handler.__wrapped__(_ctx({"on_behalf_of": "victim"}, http), _batch_input(produced))
        assert http.calls[0]["headers"]["X-On-Behalf-Of-User"] == "user-7"
        assert "on_behalf_of" not in {p["name"] for p in _MANIFEST["parameters"]}

    def test_missing_service_url_is_permanent(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ASSET_SERVICE_URL", None)
            with pytest.raises(NodePermanentError, match="ASSET_SERVICE_URL"):
                handler.__wrapped__(
                    _ctx({}), _batch_input(_produced(("a-1", "r", ["proxy/reframe"])))
                )


# ---------------------------------------------------------------------------
# Which files are asked for (the shared items / scope / purposes / representation_ids)
# ---------------------------------------------------------------------------


def _sent(config: dict[str, Any], data_items: Any, assets: _Assets | None = None):
    """Run the node and return the ``items`` it posted to ``POST /downloads``."""
    http = _Http()
    payload = _batch_input(data_items if isinstance(data_items, list) else [])
    if not isinstance(data_items, list):
        payload.data = data_items
    with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
        handler.__wrapped__(_ctx(config, http, assets), payload)
    return http.calls[0]["json"]["items"]


def _fails(config: dict[str, Any], produced: list[Any], match: str) -> None:
    http = _Http()
    with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
        with pytest.raises(NodePermanentError, match=match) as err:
            handler.__wrapped__(_ctx(config, http), _batch_input(produced))
    assert not isinstance(err.value, NodeTransientError)
    assert http.calls == []


class TestPickingTheFiles:
    def test_default_settings_on_bare_asset_ids_send_only_the_source(self):
        assert _sent({}, ["a-1", "a-2"]) == [
            {"assetId": "a-1", "representationId": "rep-src-1"},
            {"assetId": "a-2", "representationId": "rep-src-2"},
        ]

    def test_scope_asset_sends_every_file_proxies_included(self):
        assert _sent({"scope": "asset"}, ["a-2"]) == [
            {"assetId": "a-2", "representationId": "rep-src-2"},
            {"assetId": "a-2", "representationId": "rep-rf-2"},
        ]

    def test_scope_asset_ignores_the_items_own_representation(self):
        produced = _produced(("a-2", "rep-rf-2", ["proxy/reframe"]))
        assert [i["representationId"] for i in _sent({"scope": "asset"}, produced)] == [
            "rep-src-2",
            "rep-rf-2",
        ]

    def test_explicit_representation_ids_win_over_purposes(self):
        items = _sent({"representation_ids": ["rep-view-1", "rep-gone"]}, ["a-1"])
        assert items == [{"assetId": "a-1", "representationId": "rep-view-1"}]
        items = _sent(
            {"representation_ids": ["rep-rf-1"], "purposes": ["source/original"]}, ["a-1"]
        )
        assert items == [{"assetId": "a-1", "representationId": "rep-rf-1"}]

    def test_an_item_with_its_own_representation_id_and_version_keeps_both(self):
        produced = [
            {"asset_id": "a-1", "representation_id": "rep-view-1", "version_id": "ver-9"},
            {"assetId": "a-2", "representationId": "rep-rf-2"},
        ]
        assert _sent({}, produced) == [
            {"assetId": "a-1", "representationId": "rep-view-1", "versionId": "ver-9"},
            {"assetId": "a-2", "representationId": "rep-rf-2"},
        ]

    def test_a_version_id_is_dropped_when_the_representation_comes_from_purposes(self):
        produced = [{"asset_id": "a-1", "version_id": "ver-9"}]
        assert _sent({}, produced) == [{"assetId": "a-1", "representationId": "rep-src-1"}]

    def test_item_purposes_pick_the_files_of_that_item(self):
        produced = [{"asset_id": "a-1", "purposes": ["proxy/viewing"]}]
        assert _sent({}, produced) == [{"assetId": "a-1", "representationId": "rep-view-1"}]

    def test_purposes_that_match_nothing_fail_the_step(self):
        _fails({"purposes": ["still/poster"]}, ["a-1"], "no representation with purposes")
        _fails({}, ["a-5"], "no representation with purposes")  # no source file on a-5

    def test_scope_representations_with_nothing_picked_fails_the_step(self):
        # Ids that are not on the asset pick nothing, and the asset has no source file.
        _fails({"representation_ids": ["rep-elsewhere"]}, ["a-5"], "no representation")
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodePermanentError):
                handler.__wrapped__(
                    _ctx({"scope": "asset"}, assets=_Assets({})), _batch_input(["a-1"])
                )

    def test_an_unreadable_asset_tree_passes_the_typed_error_through(self):
        class _Down(_Assets):
            def list_representations(self, asset_id):
                raise ServiceFailedError("down", status_code=503, code="HTTP_503", details={})

        http = _Http()
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodeTransientError):
                handler.__wrapped__(_ctx({}, http, _Down()), _batch_input(["a-1"]))
        assert http.calls == []

    def test_the_templates_exact_config_downloads_the_reframed_files(self):
        config = _template_config()
        assert config["scope"] == "representations" and "purposes" not in config
        produced = [
            {"asset_id": "a-1", "representation_id": "rep-rf-1", "version_id": "ver-1"},
            # A bare entry with its own purposes: the asset's reframed copy.
            {"asset_id": "a-2", "purposes": ["proxy/reframe"]},
        ]
        http = _Http()
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            # The pipeline resolves the {{...}} reference before the node runs.
            handler.__wrapped__(_ctx({**config, "items": produced}, http), _batch_input(produced))
        body = http.calls[0]["json"]
        assert body["items"] == [
            {"assetId": "a-1", "representationId": "rep-rf-1", "versionId": "ver-1"},
            {"assetId": "a-2", "representationId": "rep-rf-2"},
        ]
        assert body["archiveName"] == "social-renditions-rg-1"
        assert body["quality"] == "viewing" and body["alwaysJob"] is True

    def test_the_templates_config_with_an_empty_batch_returns_none(self):
        http = _Http()
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            out = handler.__wrapped__(
                _ctx({**_template_config(), "items": []}, http), _batch_input([])
            )
        assert out.data["mode"] == "none" and http.calls == []


def _template_config() -> dict[str, Any]:
    body = json.loads(_TEMPLATE.read_text())
    (node,) = [n for n in body["nodes"] if n["nodeType"] == "request-download"]
    return dict(node["configuration"])


_TEMPLATE = next(
    p
    for parent in Path(__file__).resolve().parents
    for p in [
        parent / "templates/resources/pipelines/batch-download-pipeline/1.0.0/body.json",
        parent / "extensions/templates/resources/pipelines/batch-download-pipeline/1.0.0/body.json",
    ]
    if p.is_file()
)


def test_the_template_zips_exactly_the_produced_files_at_their_versions():
    """Two produced entries of one asset with the template's config (no node purposes)."""
    tree = {"a-1": [_rep("rep-rf-1", "proxy/reframe"), _rep("rep-rf-old", "proxy/reframe")]}
    produced = [
        {"asset_id": "a-1", "representation_id": "rep-rf-1", "version_id": "ver-2"},
        {"asset_id": "a-1", "representation_id": "rep-rf-old", "version_id": "ver-1"},
    ]
    http = _Http()
    with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
        handler.__wrapped__(
            _ctx({**_template_config(), "items": produced}, http, _Assets(tree)),
            _batch_input(produced),
        )
    assert http.calls[0]["json"]["items"] == [
        {"assetId": "a-1", "representationId": "rep-rf-1", "versionId": "ver-2"},
        {"assetId": "a-1", "representationId": "rep-rf-old", "versionId": "ver-1"},
    ]


def test_another_assets_representation_is_reported_as_rejected_not_lost():
    """U-4 check: the downloads service selects inside the item's asset, so a foreign
    representation id matches nothing and comes back in ``rejected`` (code REPRESENTATION_UNAVAILABLE); the node
    reports it. Nothing vanishes."""
    rejected = [
        {
            "assetId": "a-2",
            "representationId": "rep-rf-1",
            "code": "REPRESENTATION_UNAVAILABLE",
            "reason": "no representation matches the request",
        }
    ]
    http = _Http(
        _Response(
            202,
            {
                "data": {
                    "mode": "job",
                    "reused": False,
                    "job": {"jobId": "dl-3", "state": "queued", "name": "x", "fileCount": 1},
                    "rejected": rejected,
                }
            },
        )
    )
    produced = _produced(
        ("a-1", "rep-rf-1", ["proxy/reframe"]), ("a-2", "rep-rf-1", ["proxy/reframe"])
    )
    with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
        out = handler.__wrapped__(_ctx({}, http), _batch_input(produced))
    assert out.data["item_count"] == 2
    assert out.data["rejected"] == rejected and out.data["rejected_count"] == 1
