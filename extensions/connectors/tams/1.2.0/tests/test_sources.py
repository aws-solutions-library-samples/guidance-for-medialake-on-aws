"""``list_available_sources``: the store's Sources, by label or id, a page at a time."""

from __future__ import annotations

import catalog
import pytest
from handler import answer
from shared_utilities.tams import FakeTamsClient, TamsSource

from tests._store import SOURCE, muxed_store


def _store(count: int) -> FakeTamsClient:
    sources = [
        TamsSource(
            id=f"{i:08x}-1111-4111-8111-111111111111",
            format="urn:x-nmos:format:multi",
            label=("Example News " if i % 2 else "Sport ") + str(i),
            description="studio feed" if i == 0 else None,
        )
        for i in range(count)
    ]
    return FakeTamsClient(sources=sources)


def _list(worker, **payload):
    return answer(worker, {"action": "list_available_sources", **payload})


def test_lists_top_level_sources_with_their_labels(make_worker):
    result = _list(make_worker(muxed_store()))

    # The per-essence video and audio Sources the muxed Source collects are left out.
    assert result == {
        "ok": True,
        "result": {"items": [{"sourceRef": SOURCE, "label": "Example News"}]},
    }


def test_query_matches_labels_case_insensitively(make_worker):
    result = _list(make_worker(_store(6)), query="  example news ")

    assert [item["label"] for item in result["result"]["items"]] == [
        "Example News 1",
        "Example News 3",
        "Example News 5",
    ]
    assert "nextCursor" not in result["result"]


def test_query_matches_a_fragment_of_the_source_id_case_insensitively(make_worker):
    result = _list(make_worker(_store(12)), query=" 0000000A-1111 ")

    assert [item["sourceRef"] for item in result["result"]["items"]] == [
        "0000000a-1111-4111-8111-111111111111"
    ]


def test_the_cursor_pages_through_everything_exactly_once(make_worker, monkeypatch):
    monkeypatch.setattr(catalog, "STORE_PAGE_SIZE", 7)  # store pages split the answers
    worker = make_worker(_store(40))
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        result = _list(worker, limit=6, cursor=cursor, query="news")["result"]
        assert len(result["items"]) <= 6
        seen.extend(item["sourceRef"] for item in result["items"])
        pages += 1
        cursor = result.get("nextCursor")
        if cursor is None:
            break
    expected = [f"{i:08x}-1111-4111-8111-111111111111" for i in range(40) if i % 2]
    assert seen == expected
    assert pages == 4


def test_description_is_included_when_the_store_has_one(make_worker):
    items = _list(make_worker(_store(2)), limit=1)["result"]["items"]

    assert items == [
        {
            "sourceRef": "00000000-1111-4111-8111-111111111111",
            "label": "Sport 0",
            "description": "studio feed",
        }
    ]


@pytest.mark.parametrize(
    "payload",
    ({"cursor": "not-a-cursor"}, {"limit": 0}, {"limit": "10"}, {"query": 5}),
)
def test_bad_input_is_a_validation_error(make_worker, payload):
    result = _list(make_worker(_store(2)), **payload)

    assert result["ok"] is False
    assert result["error"]["status"] == 400
    assert result["error"]["code"] == "VALIDATION_ERROR"


def test_the_limit_is_capped(make_worker):
    items = _list(make_worker(_store(150)), limit=1000)["result"]["items"]

    assert len(items) == catalog.MAX_LIMIT


def test_a_derived_assets_own_store_source_is_marked_and_its_members_left_out(make_worker):
    tags = {
        "medialake.asset_id": "derived-1",
        "medialake.tenant_id": "t-1",
        "medialake.deployment": "mlake-test",
        "medialake.origin_label": "Example News",
        "medialake.origin_source_id": SOURCE,
        "medialake.derived_start": "1761400800:0",
        "medialake.derived_end": "1761404400:0",
    }
    store = FakeTamsClient(
        sources=[
            TamsSource(
                id="2a000000-0000-4000-8000-000000000001",
                format="urn:x-nmos:format:multi",
                label="Example News 18:00",
                tags={**tags, "medialake.role": "derived"},
            ),
            TamsSource(
                id="2a000000-0000-4000-8000-000000000002",
                format="urn:x-nmos:format:video",
                label="member",
                tags={**tags, "medialake.role": "member"},
            ),
        ]
    )

    (item,) = _list(make_worker(store))["result"]["items"]

    assert item["createdByMediaLake"] == {
        "assetId": "derived-1",
        "originLabel": "Example News",
        "originSourceRef": SOURCE,
        "cutStart": "1761400800:0",
        "cutEnd": "1761404400:0",
    }


def test_check_watchable_refuses_a_derived_assets_own_store_source(make_worker):
    derived = "2a000000-0000-4000-8000-000000000001"
    store = FakeTamsClient(
        sources=[
            TamsSource(
                id=derived,
                format="urn:x-nmos:format:multi",
                tags={
                    "medialake.asset_id": "derived-1",
                    "medialake.deployment": "mlake-test",
                    "medialake.role": "derived",
                },
            )
        ]
    )

    result = answer(make_worker(store), {"action": "check_watchable", "sourceRef": derived})

    assert result["error"]["code"] == "SOURCE_CREATED_BY_MEDIA_LAKE"
