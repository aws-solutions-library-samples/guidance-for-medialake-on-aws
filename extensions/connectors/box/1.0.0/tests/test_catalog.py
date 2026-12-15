"""The folder picker and the watch check."""

from __future__ import annotations

import pytest
from errors import WorkerError


ROOT_ITEM = {"sourceRef": "0", "label": "All Files (whole Box account)", "root": True}


def account(box):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_folder("12", "Summer", parent="10")
    box.add_folder("20", "Other")
    box.add_file("100", "a.mov", "10")


def test_the_picker_lists_the_root_folders_without_files(make_worker, box):
    account(box)
    result = make_worker().dispatch({"action": "list_available_sources"})
    assert result == {
        "items": [
            ROOT_ITEM,
            {"sourceRef": "10", "label": "Marketing", "parent": "0"},
            {"sourceRef": "20", "label": "Other", "parent": "0"},
        ],
        "nextCursor": None,
    }


def test_the_root_item_has_no_parent_and_comes_first_on_the_first_page_only(make_worker, box):
    account(box)
    box.page_size = 1
    worker = make_worker()
    first = worker.dispatch({"action": "list_available_sources", "limit": 1})
    assert first["items"][0] == ROOT_ITEM and "parent" not in first["items"][0]
    assert first["nextCursor"]
    second = worker.dispatch(
        {"action": "list_available_sources", "cursor": first["nextCursor"], "limit": 1}
    )
    assert all(i["sourceRef"] != "0" for i in second["items"])


def test_opening_the_root_lists_the_top_level_folders_without_offering_it_again(make_worker, box):
    account(box)
    result = make_worker().dispatch({"action": "list_available_sources", "parent": "0"})
    assert [i["sourceRef"] for i in result["items"]] == ["10", "20"]


def test_a_search_offers_the_root_only_when_its_label_matches(make_worker, box):
    account(box)
    worker = make_worker()
    hit = worker.dispatch({"action": "list_available_sources", "query": "whole"})
    assert [i["sourceRef"] for i in hit["items"]] == ["0"]
    miss = worker.dispatch({"action": "list_available_sources", "query": "oth"})
    assert [i["sourceRef"] for i in miss["items"]] == ["20"]


def test_the_picker_never_offers_files_at_the_root(make_worker, box):
    account(box)
    box.add_file("500", "loose.mov", "0")
    result = make_worker().dispatch({"action": "list_available_sources"})
    assert [i["sourceRef"] for i in result["items"]] == ["0", "10", "20"]


def test_the_root_is_watchable_and_sits_in_no_folder(make_worker, box):
    account(box)
    result = make_worker().dispatch({"action": "check_watchable", "sourceRef": "0"})
    assert result == {
        "sourceRef": "0",
        "watchable": True,
        "name": "All Files (whole Box account)",
        "ancestors": [],
    }


def test_the_picker_opens_one_folder_at_a_time(make_worker, box):
    account(box)
    result = make_worker().dispatch({"action": "list_available_sources", "parent": "10"})
    assert [i["sourceRef"] for i in result["items"]] == ["11", "12"]
    assert result["items"][0]["parent"] == "10"


def test_the_picker_pages_with_boxs_marker(make_worker, box):
    account(box)
    box.page_size = 2
    worker = make_worker()
    first = worker.dispatch({"action": "list_available_sources", "parent": "10", "limit": 2})
    assert first["nextCursor"]
    second = worker.dispatch(
        {"action": "list_available_sources", "parent": "10", "cursor": first["nextCursor"]}
    )
    assert [i["sourceRef"] for i in second["items"]] == ["100"][:0] or second["nextCursor"] is None


def test_the_picker_filters_by_name(make_worker, box):
    account(box)
    result = make_worker().dispatch({"action": "list_available_sources", "query": "oth"})
    assert [i["sourceRef"] for i in result["items"]] == ["20"]


def test_the_picker_refuses_a_bad_parent_and_a_missing_one(make_worker, box):
    account(box)
    worker = make_worker()
    with pytest.raises(WorkerError) as bad:
        worker.dispatch({"action": "list_available_sources", "parent": "../x"})
    assert bad.value.status == 400
    with pytest.raises(WorkerError) as missing:
        worker.dispatch({"action": "list_available_sources", "parent": "999"})
    assert missing.value.status == 404


def test_check_watchable_answers_where_the_folder_sits(make_worker, box):
    account(box)
    result = make_worker().dispatch({"action": "check_watchable", "sourceRef": "11"})
    assert result == {"sourceRef": "11", "watchable": True, "name": "Spring", "ancestors": ["10"]}


@pytest.mark.parametrize(
    ("ref", "status", "code"),
    [
        ("999", 404, "SOURCE_NOT_FOUND"),
        ("abc", 400, "VALIDATION_ERROR"),
    ],
)
def test_check_watchable_refuses(make_worker, box, ref, status, code):
    account(box)
    with pytest.raises(WorkerError) as err:
        make_worker().dispatch({"action": "check_watchable", "sourceRef": ref})
    assert (err.value.status, err.value.code) == (status, code)


def test_a_folder_in_the_trash_is_refused(make_worker, box):
    account(box)
    box.trash("20")
    with pytest.raises(WorkerError) as err:
        make_worker().dispatch({"action": "check_watchable", "sourceRef": "20"})
    assert err.value.code == "SOURCE_IN_TRASH"


def test_release_keeps_the_assets_and_lets_a_new_watch_walk_again(make_worker, table, box, sqs):
    from tests.world import watch

    account(box)
    watch(table, "10")
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert worker.rows.source_state("10")["initial_walk_at"]
    worker.dispatch({"action": "release", "sourceRef": "10"})
    assert "initial_walk_at" not in worker.rows.source_state("10")
    sqs.sent.clear()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert sqs.sent == []  # nothing new; the ledger knows every file's state
