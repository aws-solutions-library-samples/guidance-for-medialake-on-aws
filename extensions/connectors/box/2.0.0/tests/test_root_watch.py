"""A watch of Box's root folder (All Files, id 0) covers the whole account."""

from __future__ import annotations

import scope

from tests import world
from tests.world import watch


def account(box):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_file("100", "loose.mov", "0")
    box.add_file("101", "a.mov", "10")
    box.add_file("102", "c.mov", "11")


def queued(sqs):
    return {m["fileId"]: m for m in sqs.messages}


# ------------------------------------------------------------------------------ scope


def test_a_root_file_sits_at_slash_with_no_ancestors():
    placed = scope.placed_in({"entries": [{"id": "0", "name": "All Files"}]})
    assert placed.ancestors == () and placed.parent_id == "0" and placed.folder_path == "/"
    assert placed.display_path("a.mov") == "a.mov"
    assert scope.folder_placed("0", "All Files", None) == scope.root_placed()


def test_a_watched_root_covers_every_file_when_recursive():
    watched = {"0": {"config": {}}}
    root_file = scope.root_placed()
    deep = scope.placed_in(
        {"entries": [{"id": "0", "name": "All Files"}, {"id": "10", "name": "M"}]}
    )
    assert scope.covering_ref(root_file, watched) == "0"
    assert scope.covering_ref(deep, watched) == "0"


def test_a_non_recursive_root_covers_only_files_directly_at_the_root():
    watched = {"0": {"config": {"recursive": False}}}
    deep = scope.placed_in(
        {"entries": [{"id": "0", "name": "All Files"}, {"id": "10", "name": "M"}]}
    )
    assert scope.covering_ref(scope.root_placed(), watched) == "0"
    assert scope.covering_ref(deep, watched) is None


def test_no_watch_means_no_cover_and_a_folder_watch_never_covers_a_root_file():
    assert scope.covering_ref(scope.root_placed(), {}) is None
    assert scope.covering_ref(scope.root_placed(), {"10": {}}) is None


def test_a_webhook_is_never_asked_for_on_the_root():
    assert scope.can_have_webhook("0") is False and scope.can_have_webhook("10") is True


# ----------------------------------------------------------------------------- walker


def test_observe_of_the_root_walks_the_whole_account(make_worker, table, box, sqs):
    account(box)
    watch(table, "0")
    worker = make_worker()
    result = worker.dispatch({"action": "observe", "sourceRef": "0"})
    assert result["walked"] is True and result["done"] is True
    assert set(queued(sqs)) == {"100", "101", "102"}
    root_file = worker.rows.file("100")
    assert root_file["ancestors"] == [] and root_file["folder_path"] == "/"
    assert root_file["parent_id"] == "0" and root_file["source_ref"] == "0"
    assert queued(sqs)["100"]["key"] == f"{world.PREFIX}100/loose.mov"
    assert worker.rows.file("102")["ancestors"] == ["10", "11"]
    assert worker.rows.source_state("0")["ancestors"] == []


def test_a_non_recursive_root_walks_only_the_files_at_the_root(make_worker, table, box, sqs):
    account(box)
    watch(table, "0", recursive=False)
    make_worker().dispatch({"action": "observe", "sourceRef": "0"})
    assert set(queued(sqs)) == {"100"}


def test_import_existing_off_on_the_root_records_without_copying(make_worker, table, box, sqs):
    account(box)
    watch(table, "0", importExisting=False)
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    assert sqs.sent == []
    assert worker.rows.file("100")["status"] == "baseline"


def test_the_name_filter_matches_a_root_file_by_its_bare_name(make_worker, table, box, sqs):
    account(box)
    watch(table, "0")
    cfg = world.config(include=["loose"])
    make_worker(config=cfg).dispatch({"action": "observe", "sourceRef": "0"})
    assert set(queued(sqs)) == {"100"}


# ------------------------------------------------------------------------ change list


def test_the_change_list_copies_a_new_root_file_and_a_deep_one(make_worker, table, box, sqs):
    account(box)
    watch(table, "0")
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    sqs.sent.clear()
    box.add_file("103", "new-root.mov", "0", event="ITEM_CREATE")
    box.add_file("104", "new-deep.mov", "11", event="ITEM_CREATE")
    worker.dispatch({"action": "tick"})
    assert set(queued(sqs)) == {"103", "104"}


def test_a_folder_moved_inside_a_recursive_root_is_walked(make_worker, table, box, sqs, lam):
    account(box)
    box.add_folder("30", "Moved")
    box.add_file("105", "m.mov", "30")
    watch(table, "0")
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    sqs.sent.clear()
    worker.rows.update_file("105", {"status": "copied", "copied_version_id": "v1"})
    box.move("30", "11")
    worker.dispatch({"action": "tick"})
    walk = lam.invoked[-1]
    assert walk["action"] == "walk"
    worker.dispatch(walk)
    assert worker.rows.file("105")["folder_path"] == "/Marketing/Spring/Moved"


def test_a_non_recursive_root_ignores_a_new_deep_file(make_worker, table, box, sqs):
    account(box)
    watch(table, "0", recursive=False)
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    sqs.sent.clear()
    box.add_file("104", "new-deep.mov", "11", event="ITEM_CREATE")
    box.add_file("103", "new-root.mov", "0", event="ITEM_CREATE")
    worker.dispatch({"action": "tick"})
    assert set(queued(sqs)) == {"103"}


# ---------------------------------------------------------------------------- release


def test_release_of_the_root_stops_copies_nothing_else_covers(make_worker, table, box, sqs):
    account(box)
    watch(table, "0")
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "0"})
    table.delete_item(Key={"PK": world.PK, "SK": "SOURCE#0"})
    answer = worker.dispatch({"action": "release", "sourceRef": "0"})
    assert answer["released"] is True
    assert "initial_walk_at" not in worker.rows.source_state("0")


def test_covered_follows_the_root_for_a_stored_file_row():
    import cleanup

    row = {"source_ref": "gone", "ancestors": [], "parent_id": "0", "folder_path": "/"}
    assert cleanup.covered(row, {"0": {"config": {}}}) is True
    assert cleanup.covered(row, {"10": {"config": {}}}) is False
    deep = {"source_ref": "gone", "ancestors": ["10"], "parent_id": "10", "folder_path": "/M"}
    assert cleanup.covered(deep, {"0": {"config": {"recursive": False}}}) is False
