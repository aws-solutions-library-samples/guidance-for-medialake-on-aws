"""Rollup worker — reading the lane back from the Asset Service.

The response shapes below are the ones ``GET /assets/{id}/segments?namespace=...``
actually returns (``backend/src/assets/api/routes/manage_segments.py::
list_asset_segments``): the rows and the cursor sit under ``data.segments``, next to
``data.groups``. The reader used to look for ``data.items``, fall back to
``data.segments`` — the dict — and extend its row list with that dict's KEYS, so every
live rollup died on ``'str' object has no attribute 'get'`` (observed on a dev environment the
first time a commit event carried its run id and the worker got that far).

"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

from workers.rollup import segments_client  # noqa: E402


def _row(index: int, person_id: str | None = "ent-1") -> dict[str, Any]:
    payload: dict[str, Any] = {"clusterId": f"cl-{index:04d}", "nameSource": "none"}
    if person_id:
        payload["personId"] = person_id
    return {
        "id": f"seg-{index}",
        "timeRange": {"start_time": {"value": index, "rate": 1.0}},
        "startMs": index * 1000,
        "endMs": index * 1000 + 500,
        "payload": payload,
        "createdAt": "2026-09-25T02:26:16Z",
    }


def _response(items: list[dict], next_cursor: str | None) -> dict[str, Any]:
    """The route's real envelope for a namespace read."""
    return {
        "data": {
            "groups": [{"group": "appearances", "namespaces": ["appearances.people"]}],
            "segments": {
                "namespace": "appearances.people",
                "alias": "production",
                "version": 2,
                "items": items,
                "pagination": {
                    "nextCursor": next_cursor,
                    "hasMore": next_cursor is not None,
                    "pageSize": 500,
                },
            },
        },
        "meta": {"requestId": "r-1"},
    }


class _FakeResponse:
    def __init__(self, body: dict[str, Any]) -> None:
        self._raw = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None


@pytest.fixture
def api(monkeypatch):
    """Serve queued responses; record the cursor each request carried."""
    queue: list[dict[str, Any]] = []
    cursors: list[str | None] = []

    def urlopen(request, timeout):  # noqa: ARG001
        query = parse_qs(urlparse(request.full_url).query)
        cursors.append((query.get("cursor") or [None])[0])
        return _FakeResponse(queue.pop(0))

    monkeypatch.setattr(segments_client, "ASSETS_API_URL", "https://api.example.test/v1")
    monkeypatch.setattr(segments_client, "_sign", lambda url, tenant_id: {})
    monkeypatch.setattr(segments_client.urllib.request, "urlopen", urlopen)
    return queue, cursors


def test_rows_are_read_from_the_segments_lane_object(api):
    queue, _cursors = api
    queue.append(_response([_row(1), _row(2, person_id=None)], None))

    rows = segments_client.fetch_segment_rows("t1", "a1", "appearances.people")

    assert [row["id"] for row in rows] == ["seg-1", "seg-2"]
    assert all(isinstance(row, dict) for row in rows)


def test_the_cursor_is_followed_from_the_lane_pagination(api):
    """A two-hour broadcast produced 7,327 face rows — past one page is the normal case."""
    queue, cursors = api
    queue.append(_response([_row(1)], "cursor-2"))
    queue.append(_response([_row(2)], None))

    rows = segments_client.fetch_segment_rows("t1", "a1", "appearances.people")

    assert [row["id"] for row in rows] == ["seg-1", "seg-2"]
    assert cursors == [None, "cursor-2"]


def test_an_alias_with_no_version_is_an_empty_lane(api):
    queue, _cursors = api
    queue.append(_response([], None))
    assert segments_client.fetch_segment_rows("t1", "a1", "appearances.people") == []


@pytest.mark.parametrize(
    "body",
    [
        {"data": {"groups": []}},
        {"data": {"segments": ["not", "a", "lane"]}},
        {"data": {"segments": {"items": ["str-row"]}}},
        {"items": []},
    ],
)
def test_an_unrecognised_response_fails_rather_than_folding_to_zero(api, body):
    """An unreadable lane treated as "no appearances" would overwrite a real total
    with a smaller one; raising keeps the previous aggregate and retries the record."""
    queue, _cursors = api
    queue.append(body)
    with pytest.raises(segments_client.SegmentsUnavailableError):
        segments_client.fetch_segment_rows("t1", "a1", "appearances.people")


def test_the_read_rows_fold_into_appearances(api):
    """The end of the seam: what the reader returns is what the fold consumes."""
    from workers.rollup import logic

    queue, _cursors = api
    queue.append(_response([_row(1), _row(3), _row(4, person_id=None)], None))

    rows = segments_client.fetch_segment_rows("t1", "a1", "appearances.people")
    summary = logic.summarize_by_person(logic.extract_appearances(rows), fallback_timestamp="x")

    assert summary["ent-1"]["appearance_count"] == 2
    assert summary["ent-1"]["screen_time_ms"] == 1000
