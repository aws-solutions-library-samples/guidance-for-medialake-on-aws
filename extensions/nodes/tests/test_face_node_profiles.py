"""A node that makes UNBATCHED per-item Rekognition calls needs more than 5 minutes.

`face-cluster` was on `BACKGROUND` (1024 MB, 5 min). Clustering a 53-minute drama makes two
Rekognition round trips per crop — `SearchFacesByImage` then `IndexFaces` — for up to
`CROPS_PER_TRACK` crops of every track, each preceded by an S3 GET, a decode and a crop. It
exhausted the profile: measured at **269 s of a 300 s budget with work still queued**, and
the middleware aborted it with "Node approaching Lambda timeout (< 30s remaining)".

Memory was never the constraint — 348 MB of 1024 MB was used. The profile is being chosen
for its TIMEOUT, which is why the fix is `HEAVY` (4096 MB, 15 min) rather than a memory bump.

The tell was already visible: `face-detect` does strictly LESS wall-clock work per frame,
because it packs 30 frames into one `DetectFaces` call, and it was already `HEAVY`. A node
that cannot batch needing a smaller budget than one that can is backwards.

`face-track` stays `BACKGROUND` deliberately: it is IoU tracking over detections already in
memory, with no external call per item.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

NODES_ROOT = Path(__file__).resolve().parents[1]

#: Nodes that call Rekognition once or more PER ITEM, with no batching to amortise it.
UNBATCHED_REKOGNITION_NODES = ["face-cluster", "face-suggest"]

#: Batches many frames into one call, so its per-frame cost is a fraction of a call.
BATCHED_REKOGNITION_NODES = ["face-detect"]

#: Profiles and the wall-clock they allow, from `infra/constructs/compute/lambda_profiles`.
PROFILE_TIMEOUT_SECONDS = {"API": 35, "API_PARALLEL": 35, "BACKGROUND": 300, "HEAVY": 900}


def _manifest(node: str) -> dict:
    path = NODES_ROOT / node / "1.0.0" / "node-manifest.json"
    assert path.exists(), f"no manifest for {node}"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("node", UNBATCHED_REKOGNITION_NODES)
def test_unbatched_rekognition_nodes_get_the_long_profile(node: str) -> None:
    manifest = _manifest(node)
    assert manifest["compute"]["profile"] == "HEAVY", (
        f"{node} makes unbatched per-item Rekognition calls; on BACKGROUND (5 min) it ran "
        "269s of a 300s budget on a 53-minute asset and was killed mid-clustering"
    )


@pytest.mark.parametrize("node", UNBATCHED_REKOGNITION_NODES)
def test_their_declared_timeout_matches_the_profile(node: str) -> None:
    """A manifest timeout above the profile's ceiling is silently capped, so the two
    disagreeing means the declared number is a fiction."""
    manifest = _manifest(node)
    ceiling = PROFILE_TIMEOUT_SECONDS[manifest["compute"]["profile"]]
    assert manifest["compute"]["timeout_seconds"] <= ceiling
    assert manifest["compute"]["timeout_seconds"] == ceiling, (
        f"{node} asks for {manifest['compute']['timeout_seconds']}s of a {ceiling}s profile; "
        "leaving headroom unused just moves the same failure later"
    )


@pytest.mark.parametrize("node", UNBATCHED_REKOGNITION_NODES + BATCHED_REKOGNITION_NODES)
def test_no_face_node_that_calls_rekognition_is_on_a_short_profile(node: str) -> None:
    """API profiles are 35 seconds. One Rekognition round trip can be a second."""
    assert _manifest(node)["compute"]["profile"] not in {"API", "API_PARALLEL"}


def test_the_unbatched_nodes_get_at_least_what_the_batched_one_gets() -> None:
    """The inversion that made the original setting look reasonable: the node that CAN
    amortise its calls had the bigger budget, and the ones that cannot had the smaller."""
    batched = min(
        PROFILE_TIMEOUT_SECONDS[_manifest(n)["compute"]["profile"]]
        for n in BATCHED_REKOGNITION_NODES
    )
    for node in UNBATCHED_REKOGNITION_NODES:
        assert PROFILE_TIMEOUT_SECONDS[_manifest(node)["compute"]["profile"]] >= batched, (
            f"{node} cannot batch its Rekognition calls but has a shorter budget than "
            "face-detect, which can"
        )


def test_face_track_stays_on_the_short_profile() -> None:
    """Guards against blanket-raising every face node: face-track does IoU tracking over
    detections already in memory and makes no per-item external call, so it has no reason
    to hold a 4 GB, 15-minute reservation."""
    manifest = _manifest("face-track")
    assert manifest["compute"]["profile"] == "BACKGROUND"
