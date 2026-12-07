"""An analysis pipeline must not transcode a proxy the asset already has.

Four shipped templates — shot-detection, face-appearances-video, person-identity and
person-identity-review — each ran ``mediaconvert-submit`` → ``wait-for-async-job`` →
``mediaconvert-proxy-finalize`` as their first three steps. The job's only purpose was to
MANUFACTURE a ``source_uri`` for the frame extractor, because ``frame-extract-plan`` and
``extract-frames`` declared no ``consumes`` and could read a location only off the
upstream payload.

Meanwhile every video that went through ``default-video-pipeline`` already carries a
registered, durable ``proxy/viewing`` on the managed plane. So each analysis run paid a
full MediaConvert job, its per-output-minute billing and a task-token wait, to produce a
*worse* copy of something that already existed — 720p in shot-detection's case, against a
1080p proxy sitting on the asset. The face pipelines were worse still: their frame-capture
job also transcoded a full-length 240p "carrier" video that was never registered and never
read, present only because a MediaConvert FRAME_CAPTURE group needs a video timeline.

Measured before the change (shot-detection, ~10s clip, 113.1s total):
``make_proxy`` 6.2s + ``wait_for_frames`` 5.3s + ``frames_finalize`` 3.2s = 14.7s, 13% of
the run. That is the FLOOR — fixed job-provisioning overhead plus an O(duration) transcode
of the whole video, while the analysis work scales with frame count. On long-form content
the leg dominates.

This test pins the shape rather than the saving: an analysis template resolves the asset's
existing proxy, and the only ``mediaconvert-submit`` allowed in the catalog is one whose
output is actually registered as a representation (which is what
``default-video-pipeline`` does).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
TEMPLATES = REPO / "extensions/templates/resources/pipelines"

#: The templates whose job is ANALYSIS: they read an asset and publish a lane. None of
#: them produces a registered representation, so none of them has a reason to transcode.
ANALYSIS_TEMPLATES = (
    "shot-detection-pipeline",
    "face-appearances-video-pipeline",
    "person-identity-pipeline",
    "person-identity-review-pipeline",
)

#: Nodes that only ever existed to hand a location to the frame extractor.
_TRANSCODE_LEG = {"mediaconvert-submit", "wait-for-async-job", "mediaconvert-proxy-finalize"}


def _ver(text: str) -> tuple[int, ...]:
    out = []
    for chunk in text.split("."):
        out.append(int(chunk) if chunk.isdigit() else 0)
    return tuple(out)


def _newest(name: str) -> Path:
    bodies = sorted(TEMPLATES.glob(f"{name}/*/body.json"), key=lambda p: _ver(p.parent.name))
    assert bodies, f"no body.json found for {name}"
    return bodies[-1]


def _body(name: str) -> dict[str, Any]:
    return json.loads(_newest(name).read_text())


@pytest.mark.parametrize("name", ANALYSIS_TEMPLATES)
def test_no_analysis_template_transcodes(name: str) -> None:
    body = _body(name)
    offenders = sorted(
        f"{n.get('alias')} ({n.get('nodeType')})"
        for n in body.get("nodes") or []
        if n.get("nodeType") in _TRANSCODE_LEG
    )
    assert not offenders, (
        f"{name} carries a transcode leg: {offenders}. An analysis pipeline registers no "
        "representation, so it has no reason to run MediaConvert — 'frame-extract-plan' "
        "declares consumes.subject and resolves the 'proxy/viewing' the default video "
        "pipeline already registered. Re-adding this leg pays for the same transcode twice."
    )


@pytest.mark.parametrize("name", ANALYSIS_TEMPLATES)
def test_frames_come_from_the_extraction_fan_out(name: str) -> None:
    """The replacement must actually be present, or the template just lost its frames."""
    types = {n.get("nodeType") for n in _body(name).get("nodes") or []}
    assert "frame-extract-plan" in types, f"{name} has no frame-extract-plan"
    assert "extract-frames" in types, f"{name} has no extract-frames processor"


@pytest.mark.parametrize("name", ANALYSIS_TEMPLATES)
def test_the_graph_has_no_dangling_edges(name: str) -> None:
    """Removing nodes without removing their edges compiles to an unreachable graph."""
    body = _body(name)
    ids = {n["instanceId"] for n in body.get("nodes") or []}
    dangling = [
        (e.get("id"), e.get("source"), e.get("target"))
        for e in body.get("edges") or []
        if e.get("source") not in ids or e.get("target") not in ids
    ]
    assert not dangling, f"{name} has edges pointing at removed nodes: {dangling}"


@pytest.mark.parametrize("name", ANALYSIS_TEMPLATES)
def test_the_frame_rate_is_stated_once(name: str) -> None:
    """Every interval consumer reads the plan's output, not its own variable.

    ``face-plan``, ``face-track`` and ``face-name`` each take a ``frameIntervalSec`` and
    multiply it by a frame's ordinal to get that frame's timestamp. Configuring the
    sampling RATE in one place and the INTERVAL in another is two values that must agree:
    sample at 4 fps while the consumers believe the frames are 1 s apart and every
    appearance lands at four times its real timestamp, with nothing failing anywhere.
    """
    for node in _body(name).get("nodes") or []:
        configured = (node.get("configuration") or {}).get("frameIntervalSec")
        if configured is None:
            continue
        assert configured == "{{nodes.extract_plan.output.frame_interval_seconds}}", (
            f"{name}: {node.get('alias')} sets frameIntervalSec to {configured!r}. It must "
            "read the interval from the plan that produced the frames, so the rate is "
            "stated once."
        )


def test_the_default_video_pipeline_may_still_transcode() -> None:
    """The guard is about ANALYSIS, not about MediaConvert.

    ``default-video-pipeline`` transcodes because its outputs are registered as
    representations — it is the producer everything else reuses. A guard that also caught
    it would be arguing the platform should have no proxies at all.
    """
    types = {n.get("nodeType") for n in _body("default-video-pipeline").get("nodes") or []}
    assert "mediaconvert-submit" in types
    assert "representation-register" in types
