"""add-asset-comment 1.0.0: what is posted, with which key, and how it is reported."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from handler import author_label, comment_key  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceDeniedError  # noqa: E402
from medialake_node_core.tenant_settings import PipelineLimits  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

TREE = {
    "a-1": [
        {"representationId": "r-src", "purposes": ["source/original"]},
        {"representationId": "r-proxy", "purposes": ["proxy/viewing"]},
        {"representationId": "r-thumb", "purposes": ["thumbnail"]},
    ],
    "a-2": [{"representationId": "r2-src", "purposes": ["source/original"]}],
}


class _Assets:
    """Fake accessor: the representation tree for resolve_targets, and a comment store."""

    def __init__(self, tree=None, error: Exception | None = None):
        self.tree = tree or TREE
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def list_representations(self, asset_id):
        return self.tree[asset_id]

    def create_comment(self, asset_id, **kwargs):
        if self.error:
            raise self.error
        self.calls.append({"asset_id": asset_id, **kwargs})
        reply: dict[str, Any] = {"commentId": f"c-{len(self.calls)}", "authorLabel": "x"}
        if kwargs.get("subject"):
            reply["subject"] = kwargs["subject"]
        return reply


def _ctx(assets, *, execution_id="exec-1", pipeline_name="QC", **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id=execution_id,
        instance_id="n_comment",
        correlation_id="c1",
        node_id="add-asset-comment",
        version="1.0.0",
        node_run_id=f"nr-{execution_id}",
        config={"body": "Checked.", **config},
        logger=logging.getLogger("test-add-asset-comment"),
        data_bucket="data",
        execution_prefix=f"executions/t1/p-1/{execution_id}/",
    )
    ctx.assets = assets
    # Added to NodeContext by another part; faked here.
    ctx.pipeline_name = pipeline_name
    ctx.triggered_by = ""
    return ctx


def _run(ctx, data=None, limit=50):
    with patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)):
        return h.handler.__wrapped__(ctx, NodeInput(data=data or {}))


def test_one_asset_gets_one_comment_as_the_pipeline():
    assets = _Assets()
    out = _run(_ctx(assets), {"assetId": "a-1"})
    (call,) = assets.calls
    assert call["asset_id"] == "a-1" and call["body"] == "Checked."
    assert call["author_label"] == "Pipeline: QC"
    assert call["subject"] is None and call["parent_comment_id"] is None
    assert call["mentions"] is None
    assert call["idempotency_key"] == comment_key("exec-1", "n_comment", "a-1", None)
    assert out.data["comments"] == [
        {
            "comment_id": "c-1",
            "asset_id": "a-1",
            "representation_id": None,
            "subject": {"kind": "asset", "assetId": "a-1"},
        }
    ]
    assert out.data["items"] == [{"asset_id": "a-1"}]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="comment")


def test_two_picked_representations_give_two_comments_with_two_keys():
    assets = _Assets()
    out = _run(
        _ctx(assets, scope="representations", representation_ids=["r-src", "r-proxy"]),
        {"assetId": "a-1"},
    )
    assert [c["asset_id"] for c in assets.calls] == ["a-1", "a-1"]
    keys = [c["idempotency_key"] for c in assets.calls]
    assert keys == [
        comment_key("exec-1", "n_comment", "a-1", "r-src"),
        comment_key("exec-1", "n_comment", "a-1", "r-proxy"),
    ]
    assert len(set(keys)) == 2
    assert [c["representation_id"] for c in out.data["comments"]] == ["r-src", "r-proxy"]
    assert out.data["items"] == [
        {"asset_id": "a-1", "representation_id": "r-src"},
        {"asset_id": "a-1", "representation_id": "r-proxy"},
    ]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="comment")


def test_the_same_step_run_twice_sends_the_same_keys():
    first, second = _Assets(), _Assets()
    _run(_ctx(first, items=["a-1", "a-2"]))
    retried = _ctx(second, items=["a-1", "a-2"])
    retried.retry_attempt = 1
    retried.node_run_id = "nr-other-attempt"
    _run(retried)
    assert len(first.calls) == 2
    assert [c["idempotency_key"] for c in first.calls] == [
        c["idempotency_key"] for c in second.calls
    ]


def test_two_executions_send_different_keys():
    one, two = _Assets(), _Assets()
    _run(_ctx(one, execution_id="exec-1"), {"assetId": "a-1"})
    _run(_ctx(two, execution_id="exec-2"), {"assetId": "a-1"})
    assert one.calls[0]["idempotency_key"] != two.calls[0]["idempotency_key"]


def test_the_key_fits_the_route_and_names_no_attempt():
    key = comment_key("e" * 200, "i" * 200, "a" * 200, "r" * 200)
    assert len(key) <= 128 and key.startswith("aac-")


def test_a_segment_in_seconds_becomes_a_time_range_subject():
    assets = _Assets()
    out = _run(_ctx(assets, segment={"start": 1.5, "end": 4}), {"assetId": "a-1"})
    subject = assets.calls[0]["subject"]
    assert subject == {
        "kind": "asset_segment",
        "assetId": "a-1",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 1_500_000, "rate": 1_000_000},
                "duration": {"value": 2_500_000, "rate": 1_000_000},
            },
        },
    }
    assert out.data["comments"][0]["subject"] == subject


def test_a_wired_segment_ref_is_passed_and_must_name_the_asset():
    ref = {
        "kind": "asset_segment",
        "assetId": "a-1",
        "extent": {"kind": "time_point", "time": {"value": 3, "rate": 1}},
    }
    assets = _Assets()
    _run(_ctx(assets, segment={"ref": ref}), {"assetId": "a-1"})
    assert assets.calls[0]["subject"] == ref
    with pytest.raises(NodePermanentError, match="names asset"):
        _run(_ctx(_Assets(), segment=ref), {"assetId": "a-2"})


def test_a_bad_segment_fails_before_anything_is_posted():
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="start < end"):
        _run(_ctx(assets, segment={"start": 5, "end": 5}), {"assetId": "a-1"})
    assert assets.calls == []


def test_a_reply_names_its_parent():
    assets = _Assets()
    _run(_ctx(assets, reply_to=" c-parent "), {"assetId": "a-1"})
    assert assets.calls[0]["parent_comment_id"] == "c-parent"


def test_mentions_are_passed_and_checked():
    assets = _Assets()
    mentions = [{"kind": "user", "id": "u-1"}, {"kind": "team", "id": "t-9"}]
    _run(_ctx(assets, mentions=mentions), {"assetId": "a-1"})
    assert assets.calls[0]["mentions"] == mentions
    _run(_ctx(assets, mentions='[{"kind": "user", "id": "u-2"}]'), {"assetId": "a-1"})
    assert assets.calls[1]["mentions"] == [{"kind": "user", "id": "u-2"}]
    with pytest.raises(NodePermanentError, match="kind user or team"):
        _run(_ctx(_Assets(), mentions=[{"kind": "group", "id": "g"}]), {"assetId": "a-1"})


def test_a_403_fails_the_step_and_is_not_retried():
    denied = ServiceDeniedError(
        "Asset Service: create_comment failed (HTTP 403, FORBIDDEN)",
        status_code=403,
        code="FORBIDDEN",
        details={},
    )
    with pytest.raises(ServiceDeniedError) as err:
        _run(_ctx(_Assets(error=denied)), {"assetId": "a-1"})
    from medialake_node_core.errors import NodeCredentialError, NodeTransientError

    assert isinstance(err.value, NodeCredentialError)
    assert not isinstance(err.value, NodeTransientError)


def test_the_body_template_fills_both_placeholders():
    assets = _Assets()
    _run(
        _ctx(
            assets,
            scope="representations",
            purposes=["proxy/viewing", "thumbnail"],
            body="{{representation.purpose}} ({{representation.id}}) is ready",
        ),
        {"assetId": "a-1"},
    )
    assert [c["body"] for c in assets.calls] == [
        "proxy/viewing (r-proxy) is ready",
        "thumbnail (r-thumb) is ready",
    ]


def test_a_long_pipeline_name_is_cut_to_120_characters():
    assets = _Assets()
    _run(_ctx(assets, pipeline_name="N" * 300), {"assetId": "a-1"})
    label = assets.calls[0]["author_label"]
    assert len(label) == 120 and label.startswith("Pipeline: NNN")
    assert author_label("short") == "Pipeline: short"


def test_nothing_named_fails_the_step():
    with pytest.raises(NodePermanentError, match="Nothing to comment on"):
        _run(_ctx(_Assets()), {})


def test_an_empty_body_fails_the_step():
    with pytest.raises(NodePermanentError, match="body"):
        _run(_ctx(_Assets(), body="  "), {"assetId": "a-1"})


def _key_in_iteration(index):
    assets = _Assets()
    ctx = _ctx(assets)
    ctx.chunk_index = index
    _run(ctx, {"assetId": "a-1"})
    return assets.calls[0]["idempotency_key"]


def test_two_map_iterations_post_two_comments_and_a_retry_posts_one():
    assert _key_in_iteration(0) != _key_in_iteration(1)
    assert _key_in_iteration(1) == _key_in_iteration(1)
    assert _key_in_iteration(None) == comment_key("exec-1", "n_comment", "a-1", None)


def test_more_comments_than_the_tenant_limit_post_nothing():
    assets = _Assets()
    ctx = _ctx(assets, scope="representations", purposes=["source/original", "proxy/viewing"])
    with pytest.raises(NodePermanentError, match="over the limit of 1"):
        _run(ctx, {"assetId": "a-1"}, limit=1)
    assert assets.calls == []


def test_max_items_only_lowers_the_tenant_limit():
    items = [{"asset_id": "a-1"}, {"asset_id": "a-2"}]
    low = _Assets()
    with pytest.raises(NodePermanentError, match="over the limit of 1"):
        _run(_ctx(low, items=items, max_items=1), limit=50)
    assert low.calls == []
    high = _Assets()
    with pytest.raises(NodePermanentError, match="over the limit of 1"):
        _run(_ctx(high, items=items, max_items=500), limit=1)
    assert high.calls == []
    ok = _Assets()
    _run(_ctx(ok, items=items, max_items=2), limit=2)
    assert len(ok.calls) == 2


def test_no_targets_fails_unless_fail_when_empty_is_off():
    with pytest.raises(NodePermanentError):
        _run(_ctx(_Assets(), items=[]))
    assets = _Assets()
    out = _run(_ctx(assets, items=[], fail_when_empty=False))
    assert out.data == {"comments": [], "items": []}
    assert assets.calls == []
    with pytest.raises(NodePermanentError, match="must be true or false"):
        _run(_ctx(_Assets(), items=[], fail_when_empty="maybe"))
