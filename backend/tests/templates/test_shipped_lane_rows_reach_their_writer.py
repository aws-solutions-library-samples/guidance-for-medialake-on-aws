"""The step that builds a lane's rows is the step its writer reads them from.

A lane writer (`update-asset-metadata`, segments grain) takes its rows at `itemsSourcePath`
from the output of its primary upstream step. When that step is a `normalize-partition`, the
rows' payload is whatever its `segmentItems.payloadPaths` builds, so the payload keys a lane
shows (the `editorial.interviews` block names `headline`) reach the lane only if the writer
reads from that step. The routed lower-third wired a second step into its writer, which
sorted first and carried label-only rows, so no interview row had a headline or participants.

For every version of every shipped body this resolves the writer's row source the way the
compiler does (the one upstream step, or the step with the primary edge) and checks that:

* a writer that reads `segment_items` has ONE row source: its only upstream step, or the one
  marked primary (a producer such as `analyze-video` emits its own rows); when that is a
  `normalize-partition`, it configures `segmentItems`;
* in the newest version of each body, the interview lane's rows carry `headline` (through
  `payloadPaths`, or whole through `payloadPath`); the lower-third lanes carry `participants`
  as well.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_PIPELINES = Path(__file__).resolve().parents[3] / "extensions/templates/resources/pipelines"
_BODIES = sorted(_PIPELINES.glob("*/*/body.json"))
_ROWS_KEY = "segment_items"

#: The node that writes the interview lane (`editorial.interviews`) in the bodies that have one.
_INTERVIEW_WRITERS = ("n_interview_segments", "n_interview_lane")

#: Bodies whose interview rows also carry the item's `participants` (a loose key on the open
#: block, kept for the lower-third consumers; see test_interview_lane_rows_carry_the_headline).
_WITH_PARTICIPANTS = {
    "news-interview-lower-third-pipeline",
    "news-interview-lower-third-routed-pipeline",
}


def _newest(path: Path) -> bool:
    """Whether ``path`` is the highest version directory of its pipeline."""
    versions = [p.name for p in path.parent.parent.iterdir() if p.is_dir()]
    key = lambda v: tuple(int(x) for x in v.split("."))  # noqa: E731
    return path.parent.name == max(versions, key=key)


def _id(path: Path) -> str:
    return f"{path.parent.parent.name}@{path.parent.name}"


def _row_source(body: dict, writer: dict) -> dict:
    """The upstream node the writer reads `inputs.data` from."""
    nodes = {n["instanceId"]: n for n in body["nodes"]}
    inbound: dict[str, bool] = {}
    for e in body["edges"]:
        if e["target"] == writer["instanceId"]:
            inbound[e["source"]] = inbound.get(e["source"], False) or bool(e.get("isPrimary"))
    if len(inbound) == 1:
        return nodes[next(iter(inbound))]
    primary = [s for s, is_primary in inbound.items() if is_primary]
    assert len(primary) == 1, (
        f"{writer['instanceId']} is fed by {sorted(inbound)}, primary {primary}"
    )
    return nodes[primary[0]]


def _writers(body: dict) -> list[dict]:
    return [
        n
        for n in body["nodes"]
        if n["nodeType"] == "update-asset-metadata"
        and (n.get("configuration") or {}).get("itemsSourcePath") == _ROWS_KEY
    ]


def test_the_shipped_bodies_are_found() -> None:
    assert any(_writers(json.loads(p.read_text())) for p in _BODIES)


@pytest.mark.parametrize("path", _BODIES, ids=_id)
def test_a_writer_reads_its_rows_from_the_node_that_builds_them(path: Path) -> None:
    body = json.loads(path.read_text())
    for writer in _writers(body):
        source = _row_source(body, writer)
        spec = (source.get("configuration") or {}).get("segmentItems")
        if source["nodeType"] == "normalize-partition":
            assert isinstance(spec, dict), (writer["instanceId"], source["instanceId"])


@pytest.mark.parametrize("path", _BODIES, ids=_id)
def test_the_interview_lane_carries_the_payload_keys_its_block_names(path: Path) -> None:
    if not _newest(path):
        pytest.skip("superseded by a newer version of the same body")
    body = json.loads(path.read_text())
    writers = [w for w in _writers(body) if w["instanceId"] in _INTERVIEW_WRITERS]
    for writer in writers:
        source = _row_source(body, writer)
        spec = source["configuration"]["segmentItems"]
        paths = spec.get("payloadPaths") or {}
        if not spec.get("payloadPath"):
            assert paths.get("headline") == "subject", (writer["instanceId"], paths)
        if path.parent.parent.name in _WITH_PARTICIPANTS:
            assert paths.get("participants") == "participants", (writer["instanceId"], paths)
