"""Which Box folders a connector may watch (the overlap rule, Q47)."""

from __future__ import annotations

import pytest

from connectors.domain.box_watch import (
    MAX_FOLDERS,
    ROOT_FOLDER_ID,
    BoxFolder,
    WatchRefused,
    check_watch,
    folders_of,
)


def check(ref, ancestors, *watched, connector="c1"):
    check_watch(connector_id=connector, ref=ref, ancestors=ancestors, watched=list(watched))


def test_an_unrelated_folder_is_fine():
    check("20", [], BoxFolder("c1", "10", []), BoxFolder("c2", "30", ["5"]))


def test_watching_the_same_folder_again_is_the_connectors_own_rewatch():
    check("10", [], BoxFolder("c1", "10", []))


@pytest.mark.parametrize("connector", ["c1", "c2"])
def test_a_folder_inside_a_watched_one_is_refused(connector):
    with pytest.raises(WatchRefused) as err:
        check("11", ["10"], BoxFolder(connector, "10", []))
    assert err.value.code == "FOLDER_OVERLAP" and "inside" in err.value.message


@pytest.mark.parametrize("connector", ["c1", "c2"])
def test_a_folder_around_a_watched_one_is_refused(connector):
    with pytest.raises(WatchRefused) as err:
        check("10", [], BoxFolder(connector, "11", ["10"]))
    assert "contains" in err.value.message


def test_the_same_folder_in_another_connector_is_refused():
    with pytest.raises(WatchRefused) as err:
        check("10", [], BoxFolder("c2", "10", []))
    assert "connector c2" in err.value.message


def test_a_watched_folder_not_yet_placed_is_only_checked_from_above():
    check("10", [], BoxFolder("c2", "11", None))  # unknown: cannot be seen to be inside
    with pytest.raises(WatchRefused):
        check("11", ["10"], BoxFolder("c2", "10", None))


def test_at_most_a_hundred_folders():
    full = [BoxFolder("c1", str(1000 + n), []) for n in range(MAX_FOLDERS)]
    with pytest.raises(WatchRefused) as err:
        check("5", [], *full)
    assert err.value.code == "TOO_MANY_FOLDERS"
    check("1000", [], *full)  # one of them again: fine
    check("5", [], *[BoxFolder("c2", str(2000 + n), []) for n in range(300)])  # others do not count


def test_folders_of_reads_the_source_rows():
    rows = [
        ({"source_ref": "10", "status": "watching"}, {"ancestors": ["1"]}),
        ({"source_ref": "11", "status": "watching"}, None),
        ({"source_ref": "12", "status": "paused"}, {}),
    ]
    assert folders_of("c1", rows) == [BoxFolder("c1", "10", ["1"]), BoxFolder("c1", "11", None)]


# ------------------------------------------------------------------- the root (All Files)


def test_the_root_may_be_watched_when_nothing_else_is():
    check(ROOT_FOLDER_ID, [])
    check(ROOT_FOLDER_ID, [], BoxFolder("c1", ROOT_FOLDER_ID, []))  # its own re-watch


@pytest.mark.parametrize("connector", ["c1", "c2"])
def test_the_root_is_refused_beside_any_watched_folder(connector):
    with pytest.raises(WatchRefused) as err:
        check(ROOT_FOLDER_ID, [], BoxFolder(connector, "10", None))
    assert err.value.code == "ROOT_WATCH_OVERLAP" and "folder 10" in err.value.message


def test_the_root_watched_by_another_connector_is_refused_again():
    with pytest.raises(WatchRefused) as err:
        check(ROOT_FOLDER_ID, [], BoxFolder("c2", ROOT_FOLDER_ID, []))
    assert err.value.code == "ROOT_WATCHED" and "connector c2" in err.value.message


@pytest.mark.parametrize("connector", ["c1", "c2"])
@pytest.mark.parametrize("ancestors", [[], ["10"]])
def test_no_folder_may_be_watched_while_the_root_is(connector, ancestors):
    with pytest.raises(WatchRefused) as err:
        check("11", ancestors, BoxFolder(connector, ROOT_FOLDER_ID, []))
    assert err.value.code == "ROOT_WATCHED" and "whole Box account" in err.value.message
