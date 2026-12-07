"""request-download 1.0.0 — what is sent to the downloads service, and as whom."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler, resolve_actor, select_items  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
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


def _ctx(config: dict[str, Any], http: _Http | None = None) -> NodeContext:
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


class TestSelectItems:
    def test_filters_by_purpose_and_dedupes(self):
        produced = _produced(
            ("a-1", "rep-rf-1", ["proxy/reframe"]),
            ("a-1", "rep-rf-1", ["proxy/reframe"]),  # duplicate
            ("a-1", "rep-view", ["proxy/viewing"]),  # other purpose
            ("a-2", "rep-rf-2", ["proxy/reframe"]),
            ("a-3", None, []),  # bare asset: kept
        )
        items = select_items(produced, purposes=["proxy/reframe"])
        assert items == [
            {"assetId": "a-1", "representationId": "rep-rf-1", "versionId": "ver-1"},
            {"assetId": "a-2", "representationId": "rep-rf-2", "versionId": "ver-1"},
            {"assetId": "a-3", "purpose": "proxy/reframe"},
        ]

    def test_the_retired_integer_version_is_not_a_pin(self):
        """Representation versions are opaque ids; an integer ``version`` pins nothing."""
        items = select_items(
            [{"asset_id": "a-1", "representation_id": "rep-1", "version": 3}], purposes=None
        )
        assert items == [{"assetId": "a-1", "representationId": "rep-1"}]

    def test_no_purpose_filter_keeps_everything(self):
        produced = _produced(
            ("a-1", "rep-view", ["proxy/viewing"]), ("a-2", "rep-rf", ["proxy/reframe"])
        )
        assert len(select_items(produced, purposes=None)) == 2

    def test_accepts_representations_handles_and_camel_case(self):
        payload = {
            "representations": [
                {"assetId": "a-9", "representationId": "rep-9", "versionId": "ver-2"}
            ]
        }
        assert select_items(payload, purposes=["proxy/reframe"]) == [
            {"assetId": "a-9", "representationId": "rep-9", "versionId": "ver-2"}
        ]
        assert select_items(["a-1", "a-2"], purposes=None) == [
            {"assetId": "a-1"},
            {"assetId": "a-2"},
        ]

    def test_junk_is_skipped(self):
        assert select_items([{"nope": 1}, 3, None], purposes=None) == []
        assert select_items("not-a-list", purposes=None) == []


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
            ("a-1", "rep-view", ["proxy/viewing"]),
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

    def test_nothing_matching_fails_by_default_or_returns_none(self):
        produced = _produced(("a-1", "rep-view", ["proxy/viewing"]))
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": SERVICE}):
            with pytest.raises(NodePermanentError, match="Nothing to download"):
                handler.__wrapped__(_ctx({}), _batch_input(produced))
            out = handler.__wrapped__(_ctx({"fail_when_empty": False}), _batch_input(produced))
        assert out.data["mode"] == "none" and out.data["item_count"] == 0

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
