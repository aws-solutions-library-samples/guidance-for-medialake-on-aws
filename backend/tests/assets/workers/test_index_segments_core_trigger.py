"""A META#CORE write reprojects the segment lanes only when a denormalised facet changed.

Every lifecycle command, rename, hold and verify stamp writes the core. Reprojecting
every lane for each of them was the self-trigger the assets redesign removes.
"""

from __future__ import annotations

import pytest
from workers.index_segments.logic import classify_stream_record

PK = {"S": "TENANT#t1#ASSET#a1"}


def _modify(old: dict, new: dict, event: str = "MODIFY") -> dict:
    return {
        "eventName": event,
        "dynamodb": {
            "Keys": {"PK": PK, "SK": {"S": "META#CORE"}},
            "OldImage": {"PK": PK, **old},
            "NewImage": {"PK": PK, **new},
        },
    }


_BASE = {"status": {"S": "active"}, "title": {"S": "Clip"}, "asset_type": {"S": "video"}}


@pytest.mark.parametrize(
    "change",
    [
        {"rev": {"N": "5"}},
        {"holds": {"M": {"h1": {"M": {"kind": {"S": "legal"}}}}}},
        {"last_verified_at": {"S": "2026-11-12T00:00:00Z"}},
        {"effective_storage_class": {"S": "GLACIER"}},
    ],
    ids=["rev", "hold", "verify", "storage-rollup"],
)
def test_a_projection_only_core_write_does_not_reproject(change):
    assert classify_stream_record(_modify(_BASE, {**_BASE, **change})) is None


@pytest.mark.parametrize(
    "change",
    [
        {"status": {"S": "trashed"}},
        {"title": {"S": "Renamed"}},
        {"asset_type": {"S": "image"}},
    ],
    ids=["lifecycle", "title", "type"],
)
def test_a_facet_change_reprojects_the_asset(change):
    trigger = classify_stream_record(_modify(_BASE, {**_BASE, **change}))
    assert trigger is not None and trigger.kind == "asset"
    assert trigger.asset_ids == ("a1",)


def test_a_removed_core_deletes_the_segments():
    trigger = classify_stream_record(_modify(_BASE, _BASE, event="REMOVE"))
    assert trigger is not None and trigger.kind == "delete"


def test_a_missing_image_errs_on_reprojecting():
    record = _modify(_BASE, _BASE)
    del record["dynamodb"]["OldImage"]
    trigger = classify_stream_record(record)
    assert trigger is not None and trigger.kind == "asset"
