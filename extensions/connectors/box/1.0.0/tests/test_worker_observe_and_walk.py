"""``observe`` and the folder walk: first copy of what is in a folder."""

from __future__ import annotations

import pytest
from errors import WorkerError

from tests import world
from tests.world import PREFIX, watch


def tree(box):
    box.add_folder("10", "Marketing")
    box.add_folder("11", "Spring", parent="10")
    box.add_folder("12", "Other")
    box.add_file("100", "a.mov", "10")
    box.add_file("101", "b.mov", "10")
    box.add_file("102", "c.mov", "11")
    box.add_file("103", "elsewhere.mov", "12")


def queued(sqs):
    return {m["fileId"]: m for m in sqs.messages}


def test_observe_walks_the_tree_and_queues_every_file(make_worker, table, box, sqs):
    tree(box)
    watch(table, "10")
    worker = make_worker()
    result = worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert result["walked"] is True and result["done"] is True
    assert set(queued(sqs)) == {"100", "101", "102"}
    message = queued(sqs)["102"]
    assert message["key"] == f"{PREFIX}102/c.mov"
    assert message["kind"] == "new" and message["attempt"] == 0
    row = worker.rows.file("102")
    assert row["status"] == "queued" and row["ancestors"] == ["10", "11"]
    assert row["folder_path"] == "/Marketing/Spring" and row["source_ref"] == "10"


def test_observe_takes_the_change_list_position_before_walking(make_worker, table, box):
    tree(box)
    box.add_file("104", "late.mov", "10", event="ITEM_UPLOAD")
    watch(table, "10")
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    stream = worker.rows.stream()
    assert stream["position"] == str(len(box.events))
    state = worker.rows.source_state("10")
    assert state["initial_walk_at"] and state["ancestors"] == []
    assert state["folder_name"] == "Marketing"


def test_a_second_observe_does_not_walk_again(make_worker, table, box, sqs):
    tree(box)
    watch(table, "10")
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    sqs.sent.clear()
    again = worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert again["walked"] is False and sqs.sent == []


def test_observe_of_an_unwatched_folder_does_nothing(make_worker, box, sqs):
    tree(box)
    result = make_worker().dispatch({"action": "observe", "sourceRef": "10"})
    assert result == {"sourceRef": "10", "skipped": "not watched"}
    assert sqs.sent == []


def test_import_existing_off_records_files_without_copying_them(make_worker, table, box, sqs):
    tree(box)
    watch(table, "10", importExisting=False)
    worker = make_worker()
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert sqs.sent == []
    assert worker.rows.file("100")["status"] == "baseline"
    # A file added after the folder was watched is copied; a changed old one too.
    box.add_file("105", "new.mov", "10")
    box.new_version("100", b"changed", "v2")
    worker.dispatch({"action": "sync", "syncId": "s1"})
    assert set(queued(sqs)) == {"105", "100"}


def test_non_recursive_folder_skips_its_subfolders(make_worker, table, box, sqs):
    tree(box)
    watch(table, "10", recursive=False)
    make_worker().dispatch({"action": "observe", "sourceRef": "10"})
    assert set(queued(sqs)) == {"100", "101"}


def test_include_and_exclude_patterns_filter_by_box_path(make_worker, table, box, sqs):
    tree(box)
    watch(table, "10")
    worker = make_worker(config=world.config(include=["Marketing/"], exclude=["*/Spring/*"]))
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert set(queued(sqs)) == {"100", "101"}
    assert worker.rows.file("102") is None


def test_web_links_are_skipped(make_worker, table, box, sqs):
    tree(box)
    watch(table, "10")
    original = box.list_folder_page

    def with_link(folder_id, marker=None, **kw):
        entries, nxt = original(folder_id, marker, **kw)
        if folder_id == "10":
            entries = [*entries, {"type": "web_link", "id": "900", "name": "link"}]
        return entries, nxt

    box.list_folder_page = with_link
    make_worker().dispatch({"action": "observe", "sourceRef": "10"})
    assert "900" not in queued(sqs)


def test_a_walk_saves_its_place_and_continues_in_a_new_run(make_worker, table, box, sqs, lam):
    box.page_size = 2
    box.add_folder("10", "Marketing")
    for n in range(5):
        box.add_file(str(100 + n), f"f{n}.mov", "10")
    watch(table, "10")
    clock = iter([1000.0, 10.0])
    worker = make_worker(remaining=lambda: next(clock, 10.0))
    first = worker.dispatch({"action": "observe", "sourceRef": "10"})
    assert first.get("continued") is True
    job = lam.invoked[-1]
    assert job["action"] == "walk"
    stored = worker.rows.walk(job["jobId"])
    assert stored["cursor"]["marker"]  # saved mid-folder
    worker.remaining = lambda: 1000.0
    last = worker.dispatch(job)
    assert last["done"] is True
    assert set(queued(sqs)) == {str(100 + n) for n in range(5)}
    assert worker.rows.walk(job["jobId"]) is None


def test_a_vanished_folder_is_a_failure_not_a_crash(make_worker, table, box):
    tree(box)
    watch(table, "10")
    watch(table, "99")
    with pytest.raises(WorkerError) as err:
        make_worker().dispatch({"action": "observe", "sourceRef": "99"})
    assert err.value.code == "SOURCE_NOT_FOUND"


def test_an_unknown_action_is_refused(make_worker):
    with pytest.raises(WorkerError) as err:
        make_worker().dispatch({"action": "explode"})
    assert err.value.status == 400 and err.value.code == "UNKNOWN_ACTION"


def test_the_first_walk_stamps_the_folders_times(make_worker, table, box):
    box.add_folder("10", "Marketing")
    box.add_file("100", "a.mov", "10")
    watch(table, "10")
    worker = make_worker()
    assert "observed_at" not in worker.rows.source_state("10")
    worker.dispatch({"action": "observe", "sourceRef": "10"})
    stamp = world.NOW.isoformat().replace("+00:00", "Z")
    state = worker.rows.source_state("10")
    assert state["observed_at"] == stamp and state["succeeded_at"] == stamp
