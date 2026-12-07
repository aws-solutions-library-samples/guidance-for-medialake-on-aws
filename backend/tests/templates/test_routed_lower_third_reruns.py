"""A re-run of the routed lower-third on one asset keeps its interviews.

The transcript partition is a model call, so a second run over the same programme puts each
interview a few seconds differently. Before ``root.matchWindow`` every moved start minted a
second Interview entity and every windowed asset link was written again beside the old one.

The RV case runs through the shipped body once (merge, classify, resolve, materialize every
item), then again over the same classified items with every window shifted, against one
stateful fake Entity Service, which keeps the links each run writes and applies the removals
and renames the next run sends.
"""

from __future__ import annotations

import copy
import json
from collections import Counter

import pytest

from tests.templates import lower_third_chain as chain

_FIXTURE = (
    chain.REPO
    / "extensions/nodes/merge-onscreen-names/1.0.0/tests/fixtures/closing_thanks_cases.json"
)
_ASSET = "asset-rerun"


def _seconds(text: str) -> float:
    h, m, s = text.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _clock(seconds: float) -> str:
    h, rest = divmod(round(seconds, 3), 3600)
    m, s = divmod(rest, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}"


def _shifted(items: list[dict], start: float, end: float, retitle: str = "") -> list[dict]:
    """The same partition placed differently, as a second model call would."""
    out = copy.deepcopy(items)
    for item in out:
        if item.get("start_time") and item.get("end_time"):
            item["start_time"] = _clock(_seconds(item["start_time"]) + start)
            item["end_time"] = _clock(_seconds(item["end_time"]) + end)
        if retitle and item.get("kind") == "interview":
            item["subject"] = f"{item.get('subject')} {retitle}"
    return out


def _interviews(service: chain.EntityService) -> list[dict]:
    return [e for e in service.created if e.get("entityTypeId") == "interview"]


def _asset_links(service: chain.EntityService) -> Counter:
    """How many asset links point at each entity per type, by the item kind they came from."""
    return Counter(
        (
            e["relationshipType"],
            e["targetEntityId"],
            (e.get("metadata") or {}).get("itemKind"),
            (e.get("metadata") or {}).get("speakerId"),
        )
        for e in service.asset_edges
        if (e.get("metadata") or {}).get("startTime") and (e.get("metadata") or {}).get("endTime")
    )


def _windows(service: chain.EntityService) -> Counter:
    """Every windowed asset link with its window."""
    return Counter(
        (
            e["relationshipType"],
            e["targetEntityId"],
            (e.get("metadata") or {}).get("startTime"),
            (e.get("metadata") or {}).get("endTime"),
        )
        for e in service.asset_edges
        if (e.get("metadata") or {}).get("startTime") and (e.get("metadata") or {}).get("endTime")
    )


def _materialize(pipeline, items, service):
    chain.run_collect(pipeline, {"items": items}, asset_id=_ASSET, service=service)
    return chain.run_materialize_all(pipeline, {"items": items}, service, asset_id=_ASSET)


@pytest.fixture(scope="module")
def reruns():
    [case] = [c for c in json.loads(_FIXTURE.read_text())["cases"] if c["name"] == "sample-1.5.0"]
    pipeline = chain.body()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
        merged = chain.run_merge(
            pipeline, {"items": case["items"]}, case["frames"], json.dumps(case["cues"])
        )
        service = chain.EntityService(stateful=True)
        classified = chain.run_classify(pipeline, merged, http=service)
        items = classified["items"]
        first = _materialize(pipeline, items, service)
        after_first = (len(_interviews(service)), _asset_links(service))
        windows_first = _windows(service)
        second = _materialize(pipeline, _shifted(items, 3.0, 2.0, "(take two)"), service)
        after_second = (len(_interviews(service)), _asset_links(service))
        # Run 3: back where run 1 had them, so every interview is an exact match again.
        third = _materialize(pipeline, copy.deepcopy(items), service)
        after_third = (len(_interviews(service)), _asset_links(service))
        windows_third = _windows(service)
    return {
        "pipeline": pipeline,
        "items": items,
        "service": service,
        "runs": (first, second, third),
        "after": (after_first, after_second, after_third),
        "windows": (windows_first, windows_third),
    }


def test_the_body_switches_the_option_on() -> None:
    root = chain.node(chain.body(), "n_materialize_graph")["configuration"]["root"]
    assert root["matchWindow"] == {
        "relationshipType": "contains-interview",
        "startPath": "start_time",
        "endPath": "end_time",
        "minOverlap": 0.5,
    }


def test_the_programme_has_interviews_to_move(reruns) -> None:
    first, _, _ = reruns["runs"]
    assert sum(1 for out in first if out.get("entity_id")) >= 2


def test_a_moved_partition_reuses_every_interview(reruns) -> None:
    (count_1, _), (count_2, _), (count_3, _) = reruns["after"]
    assert count_1 == count_2 == count_3
    _, second, third = reruns["runs"]
    rooted = [out for out in second if out.get("entity_id")]
    assert rooted and {out["root_match"] for out in rooted} == {"window"}
    assert {out["root_match"] for out in third if out.get("entity_id")} == {"exact"}


def test_a_reused_interview_takes_the_run_s_title_and_back_again(reruns) -> None:
    first, second, third = reruns["runs"]
    for a, b, c in zip(first, second, third, strict=True):
        if not a.get("entity_id"):
            continue
        assert a["entity_id"] == b["entity_id"] == c["entity_id"]
        assert b["name"].endswith("(take two)") and b["root_renamed"] is True
        assert c["name"] == a["name"] and c["root_renamed"] is True
    titles = {e["name"] for e in _interviews(reruns["service"])}
    assert not any(t.endswith("(take two)") for t in titles)


def test_no_windowed_asset_link_is_written_twice(reruns) -> None:
    (_, links_1), (_, links_2), (_, links_3) = reruns["after"]
    # Per entity, type, item kind and speaker: as many links after each re-run as after the
    # first; an anchor in 8 interviews keeps 8, one per interview window.
    assert links_2 == links_1 and links_3 == links_1
    windows_1, windows_3 = reruns["windows"]
    assert max(windows_1.values()) == 1
    assert windows_3 == windows_1
    _, second, _ = reruns["runs"]
    assert sum(out.get("edges_moved", 0) for out in second) >= sum(links_1.values())


def test_each_interview_is_contained_once(reruns) -> None:
    service = reruns["service"]
    contained = Counter(
        e["targetEntityId"]
        for e in service.asset_edges
        if e["relationshipType"] == "contains-interview"
    )
    assert set(contained) == {e["entityId"] for e in _interviews(service)}
    assert set(contained.values()) == {1}


def test_an_interview_moved_too_far_is_a_new_one(reruns) -> None:
    """Past one half of overlap the run is describing a different stretch of programme."""
    pipeline, items = reruns["pipeline"], reruns["items"]
    service = chain.EntityService(stateful=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
        _materialize(pipeline, items, service)
        before = len(_interviews(service))
        one = [i for i in items if i.get("kind") == "interview"][:1]
        width = _seconds(one[0]["end_time"]) - _seconds(one[0]["start_time"])
        _materialize(pipeline, _shifted(one, width * 0.8, width * 0.8), service)
    assert len(_interviews(service)) == before + 1
