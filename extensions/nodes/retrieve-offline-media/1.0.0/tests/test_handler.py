"""retrieve-offline-media 1.0.0 — pass through readable media, park on a retrieval."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from handler import select_subject, timeout_seconds_for  # noqa: E402
from medialake_node_core.async_jobs import DuplicateAsyncJobError  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
)
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _rep(
    rep_id="rep-src", readability="offline", cls="DEEP_ARCHIVE", purposes=("source/original",)
):
    options = []
    if cls in ("GLACIER", "DEEP_ARCHIVE", "INTELLIGENT_TIERING"):
        speeds = (
            ["Standard", "Bulk"] if cls == "DEEP_ARCHIVE" else ["Expedited", "Standard", "Bulk"]
        )
        options = [
            {
                "retrievalTier": s,
                "waitMinutes": {"low": 1, "high": 5},
                "takesDays": cls != "INTELLIGENT_TIERING",
            }
            for s in speeds
        ]
    return {
        "representationId": rep_id,
        "purposes": list(purposes),
        "storageClass": cls,
        "storageTier": "offline" if cls in ("GLACIER", "DEEP_ARCHIVE") else "online",
        "readability": readability,
        "restoreExpiry": None,
        "retrievalOptions": options,
    }


class _Assets:
    def __init__(self, reps, request=None):
        self.storage = {"assetId": "a-1", "representations": reps}
        self.request = request or {
            "status": "requested",
            "requestId": "tr-1",
            "retrievalTier": "Standard",
            "days": 7,
            "estimatedWaitMinutes": {"low": 60, "high": 720},
            "duplicate": False,
        }
        self.retrievals: list[dict[str, Any]] = []

    def get_storage(self, asset_id):
        return self.storage

    def request_retrieval(self, asset_id, rep_id, *, retrieval_tier=None, days=None):
        self.retrievals.append(
            {"asset_id": asset_id, "rep_id": rep_id, "tier": retrieval_tier, "days": days}
        )
        if isinstance(self.request, Exception):
            raise self.request
        return {**self.request, "retrievalTier": retrieval_tier or "Standard", "days": days}


@pytest.fixture()
def wired(monkeypatch):
    jobs: list[dict[str, Any]] = []

    def submit(ctx, *, job_type, external_ref, timeout_s, metadata=None, **_):
        jobs.append(
            {
                "job_type": job_type,
                "job_id": external_ref,
                "timeout_s": timeout_s,
                "metadata": metadata,
            }
        )

    monkeypatch.setattr(h, "submit_async_job", submit)
    sfn = MagicMock()
    monkeypatch.setattr(h, "_sfn_client", sfn)
    return jobs, sfn


def _ctx(assets: _Assets, *, task_token="tok-1", **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_ret",
        correlation_id="c1",
        node_id="retrieve-offline-media",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-retrieve"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.task_token = task_token
    ctx.assets = assets
    ctx.s3 = MagicMock()
    ctx.s3.node_output_uri.return_value = (
        "s3://data/executions/t1/p-1/exec-1/nodes/n_ret/output.json"
    )
    return ctx


def _run(ctx, data=None):
    return h.handler.__wrapped__(ctx, NodeInput(data={"assetId": "a-1"} if data is None else data))


class TestSelectSubject:
    def test_config_wins_then_payload_then_subject(self):
        assert select_subject(
            {"representation_id": "rep-c"}, {"assetId": "a-1", "representationId": "rep-p"}
        ) == ("a-1", "rep-c")
        assert select_subject({}, {"asset_id": "a-1", "representation_id": "rep-p"}) == (
            "a-1",
            "rep-p",
        )
        assert select_subject({}, {"subject": {"assetId": "a-9", "representationId": "rep-s"}}) == (
            "a-9",
            "rep-s",
        )
        assert select_subject({}, {}) == ("", None)

    def test_timeout_defaults_to_the_documented_high_end_plus_an_hour(self):
        assert (
            timeout_seconds_for({}, storage_class="DEEP_ARCHIVE", retrieval_tier="Standard")
            == (720 + 60) * 60
        )
        assert (
            timeout_seconds_for({}, storage_class="GLACIER", retrieval_tier="Expedited") == 65 * 60
        )
        assert (
            timeout_seconds_for(
                {"timeout_minutes": 30}, storage_class="GLACIER", retrieval_tier="Bulk"
            )
            == 1800
        )


def test_readable_media_passes_through_and_resumes_the_parked_state(wired):
    jobs, sfn = wired
    assets = _Assets([_rep(readability="readable", cls="STANDARD")])
    ctx = _ctx(assets)

    out = _run(ctx)

    assert out.data["readable"] is True and out.data["waited"] is False
    assert out.data["representation_id"] == "rep-src" and out.data["request_id"] == ""
    assert_output_matches_manifest(out.data, _MANIFEST, handle="readable")
    assert assets.retrievals == [] and jobs == []
    # The envelope downstream reads is written before the state is resumed.
    uri, envelope = ctx.s3.put_json.call_args.args
    assert uri.endswith("/nodes/n_ret/output.json")
    assert envelope["data"] == out.data and envelope["source_instance_id"] == "n_ret"
    kwargs = sfn.send_task_success.call_args.kwargs
    assert kwargs["taskToken"] == "tok-1"
    assert json.loads(kwargs["output"]) == {"payload_uri": uri, "status": "completed"}


def test_a_retrieved_copy_is_readable_too(wired):
    _, sfn = wired
    out = _run(_ctx(_Assets([_rep(readability="retrieved")])))
    assert out.data["readable"] is True
    sfn.send_task_success.assert_called_once()


def test_offline_media_is_retrieved_and_the_run_parks_on_the_request(wired):
    jobs, sfn = wired
    assets = _Assets([_rep()])

    out = _run(_ctx(assets, retrieval_tier="Bulk", days=3))

    assert assets.retrievals == [
        {"asset_id": "a-1", "rep_id": "rep-src", "tier": "Bulk", "days": 3}
    ]
    (job,) = jobs
    assert job["job_type"] == "media-lake.assets" and job["job_id"] == "tr-1"
    assert job["timeout_s"] == (2880 + 60) * 60  # Bulk on DEEP_ARCHIVE
    assert job["metadata"]["execution_id"] == "exec-1"
    assert job["metadata"]["readable_output"]["waited"] is True
    assert out.data["readable"] is False and out.data["request_id"] == "tr-1"
    sfn.send_task_success.assert_not_called()


def test_intelligent_tiering_sends_no_days(wired):
    assets = _Assets([_rep(cls="INTELLIGENT_TIERING")])
    _run(_ctx(assets, days=5))
    assert assets.retrievals[0]["days"] is None


def test_the_source_representation_is_picked_unless_one_is_named(wired):
    jobs, _ = wired
    reps = [_rep("rep-proxy", purposes=("proxy/viewing",)), _rep("rep-src")]
    _run(_ctx(_Assets(reps)))
    assert jobs[-1]["metadata"]["representation_id"] == "rep-src"
    _run(_ctx(_Assets(reps), representation_id="rep-proxy"))
    assert jobs[-1]["metadata"]["representation_id"] == "rep-proxy"
    with pytest.raises(NodePermanentError):
        _run(_ctx(_Assets(reps), representation_id="rep-missing"))


def test_a_speed_the_class_does_not_offer_fails_before_asking(wired):
    assets = _Assets([_rep()])
    with pytest.raises(NodePermanentError, match="Expedited"):
        _run(_ctx(assets, retrieval_tier="Expedited"))
    assert assets.retrievals == []


def test_refusals_and_outages_are_classified(wired):
    refused = _Assets([_rep()], request=StorageTierRefusedError("no", code="TIER_CHANGE_CONFLICT"))
    with pytest.raises(NodePermanentError, match="TIER_CHANGE_CONFLICT"):
        _run(_ctx(refused))
    outage = _Assets(
        [_rep()], request=RuntimeError("Asset Service request_retrieval failed with status 503.")
    )
    with pytest.raises(NodeTransientError):
        _run(_ctx(outage))


def test_a_duplicate_registration_is_not_an_error(wired, monkeypatch):
    def submit(ctx, **kw):
        raise DuplicateAsyncJobError("already")

    monkeypatch.setattr(h, "submit_async_job", submit)
    out = _run(_ctx(_Assets([_rep()])))
    assert out.data["request_id"] == "tr-1"


def test_no_asset_is_a_permanent_error(wired):
    with pytest.raises(NodePermanentError, match="assetId"):
        _run(_ctx(_Assets([_rep()])), data={})


def test_no_task_token_means_nothing_to_resume(wired):
    _, sfn = wired
    _run(_ctx(_Assets([_rep(readability="readable", cls="STANDARD")]), task_token=""))
    sfn.send_task_success.assert_not_called()
