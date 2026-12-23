"""detect-objects 1.0.0: batching, the image cap, the image URI rule and the route's refusals.

The fakes behave like the asset service (``list_representations``) and the Models Service
vision route (``ctx.models.vision``) for the calls the node makes. Every vision call is
logged in ``calls`` so a test can say "nothing was sent".
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core.locations import (  # noqa: E402
    MANAGED_DERIVED,
    MANAGED_PIPELINE_DATA,
    StorageRoots,
)
from medialake_node_core.models import ModelInvocationError  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.tenant_settings import PipelineGuards  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
DERIVED = "derived-bkt"
DATA = "data-bkt"
MODEL = {"kind": "providerModel", "providerId": "onnx", "providerModelId": "detr-resnet-50"}


def _uri(asset_id, rep_id):
    return f"s3://{DERIVED}/tenant/t1/assets/{asset_id}/{rep_id}.jpg"


def _rep(rep_id, purposes=("proxy/viewing",), locations=None):
    return {
        "representationId": rep_id,
        "purposes": list(purposes),
        "components": [{"componentId": "c1", "locations": locations or []}],
    }


class FakeAssets:
    def __init__(self, reps_by_asset):
        self.reps = reps_by_asset
        self.storage_roots = StorageRoots(
            buckets={MANAGED_DERIVED: DERIVED, MANAGED_PIPELINE_DATA: DATA}
        )
        self.reads: list[str] = []

    def list_representations(self, asset_id):
        self.reads.append(asset_id)
        return self.reps.get(asset_id, [])


class FakeModels:
    def __init__(self, task="object-detection", error=None, error_on_call=1):
        self.calls: list[dict] = []
        self.task = task
        self.error = error
        self.error_on_call = error_on_call

    def vision(self, model, images, *, top_k=None, threshold=None):
        self.calls.append(
            {"model": model, "images": list(images), "top_k": top_k, "threshold": threshold}
        )
        if self.error and len(self.calls) >= self.error_on_call:
            raise self.error
        assert 1 <= len(images) <= 8
        results = []
        for ref in images:
            row = {"reference": ref, "width": 640, "height": 480}
            if self.task == "object-detection":
                row["detections"] = [
                    {
                        "label": "dog",
                        "score": 0.91,
                        "box": {"x": 1, "y": 2, "width": 30, "height": 40},
                    }
                ]
            else:
                row["labels"] = [{"label": "beach", "score": 0.8}]
            results.append(row)
        # The vision route's real answer shape (backend/src/models/api/routes/vision.ts).
        return {
            "model": "m-1",
            "task": self.task,
            "results": results,
            "usage": {"images": len(results)},
            "cost": {"totalCost": 0.0},
        }


def _assets(n, prefix="a"):
    """n assets, each with a source and a viewing proxy in the Derived bucket."""
    return {
        f"{prefix}{i}": [
            _rep(f"src{i}", ("source/original",), [{"uri": f"s3://ingest/{prefix}{i}.mov"}]),
            _rep(f"px{i}", locations=[{"uri": _uri(f"{prefix}{i}", f"px{i}")}]),
        ]
        for i in range(n)
    }


def _run(assets, models, data=None, vision_cap=100, **config):
    config.setdefault("model", MODEL)
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_detect",
        correlation_id="c1",
        node_id="detect-objects",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-detect-objects"),
        data_bucket=DATA,
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.assets = assets
    ctx.models = models
    guards = PipelineGuards(
        share_links_enabled=False,
        max_share_link_hours=168,
        max_generations_per_run=5,
        max_vision_items_per_step=vision_cap,
    )
    with patch.object(h, "read_pipeline_guards", return_value=guards) as read:
        out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    read.assert_called_once_with(ctx.http, "t1")
    assert_output_matches_manifest(out.data, _MANIFEST, handle="detections")
    return out.data


def _sent(models):
    return [img for c in models.calls for img in c["images"]]


# ---------------------------------------------------------------------------
# Batching and results
# ---------------------------------------------------------------------------


def test_nine_images_make_two_vision_calls():
    assets, models = FakeAssets(_assets(9)), FakeModels()
    out = _run(assets, models, items=[f"a{i}" for i in range(9)])
    assert [len(c["images"]) for c in models.calls] == [8, 1]
    assert out["detections_count"] == 9 and out["refused_count"] == 0
    assert out["calls"] == 2
    first = out["detections"][0]
    assert first["asset_id"] == "a0" and first["representation_id"] == "px0"
    assert first["image"] == _uri("a0", "px0")
    assert first["labels"] == [
        {"label": "dog", "score": 0.91, "box": {"x": 1, "y": 2, "width": 30, "height": 40}}
    ]
    assert out["items"][0] == {"asset_id": "a0", "representation_id": "px0"}


def test_a_classifier_gives_labels_without_a_box():
    assets, models = FakeAssets(_assets(1)), FakeModels(task="image-classification")
    out = _run(assets, models, items=["a0"], top_k=3, threshold=0.25)
    assert out["detections"][0]["labels"] == [{"label": "beach", "score": 0.8}]
    assert out["task"] == "image-classification"
    assert models.calls[0]["top_k"] == 3 and models.calls[0]["threshold"] == 0.25
    assert models.calls[0]["model"] == MODEL


def test_default_pick_is_the_viewing_proxy_not_the_source():
    assets, models = FakeAssets(_assets(2)), FakeModels()
    _run(assets, models, items=["a0", "a1"])
    assert _sent(models) == [_uri("a0", "px0"), _uri("a1", "px1")]


def test_purposes_setting_wins_over_the_default():
    reps = _assets(1)
    reps["a0"].append(_rep("th0", ("thumbnail",), [{"uri": _uri("a0", "th0")}]))
    assets, models = FakeAssets(reps), FakeModels()
    _run(assets, models, items=["a0"], purposes=["thumbnail"])
    assert _sent(models) == [_uri("a0", "th0")]


# ---------------------------------------------------------------------------
# The image cap
# ---------------------------------------------------------------------------


def test_images_over_the_tenant_cap_fail_with_no_call():
    assets, models = FakeAssets(_assets(6)), FakeModels()
    with pytest.raises(NodePermanentError, match="over the limit of 5"):
        _run(assets, models, vision_cap=5, items=[f"a{i}" for i in range(6)])
    assert models.calls == []


def test_max_images_lowers_the_cap_but_cannot_raise_it():
    assets, models = FakeAssets(_assets(3)), FakeModels()
    with pytest.raises(NodePermanentError, match="over the limit of 2"):
        _run(assets, models, max_images=2, items=["a0", "a1", "a2"])
    assert models.calls == []
    out = _run(assets, models, vision_cap=3, max_images=50, items=["a0", "a1", "a2"])
    assert out["detections_count"] == 3


# ---------------------------------------------------------------------------
# The image URI
# ---------------------------------------------------------------------------


def test_uri_is_the_first_s3_location_of_the_chosen_representation():
    reps = {
        "a0": [
            _rep(
                "px0",
                locations=[
                    {"uri": "https://cdn.example/px0.jpg"},
                    {"uri": _uri("a0", "px0")},
                    {"uri": _uri("a0", "later")},
                ],
            )
        ]
    }
    assets, models = FakeAssets(reps), FakeModels()
    _run(assets, models, items=[{"asset_id": "a0", "representation_id": "px0"}])
    assert _sent(models) == [_uri("a0", "px0")]


def test_a_root_addressed_location_is_turned_into_a_uri():
    reps = {
        "a0": [
            _rep(
                "px0", locations=[{"rootId": MANAGED_DERIVED, "key": "tenant/t1/assets/a0/px0.jpg"}]
            )
        ]
    }
    assets, models = FakeAssets(reps), FakeModels()
    _run(assets, models, items=["a0"])
    assert _sent(models) == [f"s3://{DERIVED}/tenant/t1/assets/a0/px0.jpg"]


def test_a_pipeline_bucket_image_under_the_tenant_executions_prefix_is_sent():
    uri = f"s3://{DATA}/executions/t1/p-1/exec-0/frame.jpg"
    assets, models = FakeAssets({"a0": [_rep("px0", locations=[{"uri": uri}])]}), FakeModels()
    _run(assets, models, items=["a0"])
    assert _sent(models) == [uri]


def test_no_s3_location_and_outside_prefixes_are_refused_per_image_and_not_sent():
    reps = _assets(1)
    reps["b0"] = [_rep("px", locations=[{"uri": "https://cdn.example/x.jpg"}])]
    reps["c0"] = [_rep("px", locations=[{"uri": f"s3://{DERIVED}/tenant/OTHER/assets/c0/px.jpg"}])]
    reps["d0"] = [_rep("px", locations=[{"uri": "s3://elsewhere/tenant/t1/assets/d0/px.jpg"}])]
    assets, models = FakeAssets(reps), FakeModels()
    out = _run(assets, models, items=["a0", "b0", "c0", "d0"])
    assert _sent(models) == [_uri("a0", "px0")]
    assert [(r["asset_id"], r["code"]) for r in out["refused"]] == [
        ("b0", "NO_S3_LOCATION"),
        ("c0", "IMAGE_OUTSIDE_ALLOWED_PREFIX"),
        ("d0", "IMAGE_OUTSIDE_ALLOWED_PREFIX"),
    ]
    assert out["refused"][0]["representation_id"] == "px"
    assert out["detections_count"] == 1


def test_all_images_refused_makes_no_call():
    reps = {"b0": [_rep("px", locations=[])]}
    assets, models = FakeAssets(reps), FakeModels()
    out = _run(assets, models, items=["b0"])
    assert models.calls == [] and out["calls"] == 0
    assert out["refused"][0]["code"] == "NO_S3_LOCATION"


def test_fail_on_refused_fails_after_every_image_was_tried():
    reps = _assets(1)
    reps["b0"] = [_rep("px", locations=[])]
    assets, models = FakeAssets(reps), FakeModels()
    with pytest.raises(NodePermanentError, match="NO_S3_LOCATION"):
        _run(assets, models, items=["a0", "b0"], fail_on_refused=True)
    assert _sent(models) == [_uri("a0", "px0")]


# ---------------------------------------------------------------------------
# The route's refusals
# ---------------------------------------------------------------------------


def test_transport_not_supported_fails_the_step_with_the_routes_message():
    msg = "Model 'x' is served over 'bedrock'; /vision is implemented for internal-lambda vision models only."
    err = ModelInvocationError(msg, code="TRANSPORT_NOT_SUPPORTED", status_code=422)
    assets, models = FakeAssets(_assets(1)), FakeModels(error=err)
    with pytest.raises(NodePermanentError) as info:
        _run(assets, models, items=["a0"])
    assert msg in str(info.value) and "TRANSPORT_NOT_SUPPORTED" in str(info.value)
    assert len(models.calls) == 1


def test_a_server_error_is_left_to_the_runtime_retry():
    err = ModelInvocationError("boom", code="INTERNAL", status_code=503)
    assets, models = FakeAssets(_assets(1)), FakeModels(error=err)
    with pytest.raises(ModelInvocationError):
        _run(assets, models, items=["a0"])


def test_the_model_id_is_read_from_the_routes_model_field():
    out = _run(FakeAssets(_assets(1)), FakeModels(), items=["a0"])
    assert out["model_id"] == "m-1"


def test_a_server_error_after_a_sent_batch_lists_the_rest_as_refused_and_does_not_raise():
    err = ModelInvocationError("boom", code="INTERNAL", status_code=503)
    assets, models = FakeAssets(_assets(9)), FakeModels(error=err, error_on_call=2)
    out = _run(assets, models, items=[f"a{i}" for i in range(9)])
    assert len(models.calls) == 2
    assert len(out["detections"]) == 8
    assert [r["code"] for r in out["refused"]] == ["NOT_SENT_ROUTE_ERROR"]
    assert "INTERNAL" in out["refused"][0]["reason"]


def test_a_throttle_after_a_sent_batch_also_lists_the_rest_as_refused():
    err = ModelInvocationError("slow down", code="THROTTLED", status_code=429)
    models = FakeModels(error=err, error_on_call=2)
    out = _run(FakeAssets(_assets(10)), models, items=[f"a{i}" for i in range(10)])
    assert [r["code"] for r in out["refused"]] == ["NOT_SENT_ROUTE_ERROR"] * 2


# ---------------------------------------------------------------------------
# Setup errors, dry run, empty pick
# ---------------------------------------------------------------------------


def test_dry_run_calls_nothing_and_reports_what_would_be_sent():
    assets, models = FakeAssets(_assets(9)), FakeModels()
    out = _run(assets, models, items=[f"a{i}" for i in range(9)], dry_run=True)
    assert models.calls == []
    assert out["dry_run"] is True and out["calls"] == 0
    assert out["detections_count"] == 9
    assert all(d["labels"] == [] for d in out["detections"])


def test_dry_run_still_checks_the_cap():
    assets, models = FakeAssets(_assets(3)), FakeModels()
    with pytest.raises(NodePermanentError, match="over the limit"):
        _run(assets, models, vision_cap=2, items=["a0", "a1", "a2"], dry_run=True)


def test_a_model_is_required():
    with pytest.raises(NodePermanentError, match="model"):
        _run(FakeAssets(_assets(1)), FakeModels(), items=["a0"], model="")


@pytest.mark.parametrize(
    "key,value", [("top_k", 0), ("top_k", 21), ("threshold", 1.5), ("threshold", "x")]
)
def test_out_of_range_options_fail_before_any_call(key, value):
    models = FakeModels()
    with pytest.raises(NodePermanentError, match=key):
        _run(FakeAssets(_assets(1)), models, items=["a0"], **{key: value})
    assert models.calls == []


def test_whole_asset_scope_is_a_setup_error():
    models = FakeModels()
    with pytest.raises(NodePermanentError, match="representations"):
        _run(FakeAssets(_assets(1)), models, items=["a0"], scope="asset")
    assert models.calls == []


def test_empty_pick_fails_by_default_and_succeeds_empty_when_allowed():
    with pytest.raises(NodePermanentError, match="Nothing to"):
        _run(FakeAssets({}), FakeModels(), data={"items": []})
    out = _run(FakeAssets({}), FakeModels(), data={"items": []}, fail_when_empty=False)
    assert out["detections"] == [] and out["detections_count"] == 0 and out["items"] == []


def test_upstream_items_are_read_when_items_is_not_set():
    assets, models = FakeAssets(_assets(2)), FakeModels()
    out = _run(assets, models, data={"items": [{"asset_id": "a1"}]})
    assert _sent(models) == [_uri("a1", "px1")]
    assert out["detections"][0]["asset_id"] == "a1"


def test_each_asset_is_read_once():
    assets, models = FakeAssets(_assets(2)), FakeModels()
    _run(assets, models, items=["a0", "a1"])
    assert sorted(assets.reads) == ["a0", "a1"]
