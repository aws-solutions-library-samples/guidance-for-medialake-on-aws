"""The mode of a sync: ``count`` lists and reports, ``copy`` lists and copies."""

from __future__ import annotations

import pytest

from connectors.domain import sync_engine as se
from connectors.domain.declaration import declaration_of

WORKER = declaration_of({"parameters": [], "capabilities": ["poll", "sync"]}, strict=True)
BATCH = declaration_of({"parameters": [], "capabilities": ["sync"]}, strict=True)
NO_SYNC = declaration_of({"parameters": [], "capabilities": ["poll"]}, strict=True)


def test_the_modes_and_the_default():
    assert se.SYNC_MODES == ("count", "copy")
    assert se.DEFAULT_SYNC_MODE == "copy"


@pytest.mark.parametrize("declaration", [WORKER, BATCH, NO_SYNC])
def test_an_absent_mode_is_copy(declaration):
    assert se.parse_sync_mode(None, declaration) == "copy"


@pytest.mark.parametrize("declaration", [WORKER, BATCH])
def test_copy_is_allowed_for_every_engine(declaration):
    assert se.parse_sync_mode("copy", declaration) == "copy"


def test_count_is_allowed_for_a_worker_engine_sync():
    assert se.parse_sync_mode("count", WORKER) == "count"


@pytest.mark.parametrize("declaration", [BATCH, NO_SYNC])
def test_count_is_refused_where_no_worker_answers_it(declaration):
    with pytest.raises(se.SyncModeInvalid, match="own worker"):
        se.parse_sync_mode("count", declaration)


@pytest.mark.parametrize("mode", ["", "COPY", "dry-run", "copy ", 1, True, ["copy"], {}])
def test_an_unknown_mode_is_refused(mode):
    with pytest.raises(se.SyncModeInvalid, match="one of"):
        se.parse_sync_mode(mode, WORKER)


class TestWorkerAction:
    def test_the_payload(self):
        assert se.worker_sync_action("s-1", "count") == {
            "action": "sync",
            "syncId": "s-1",
            "mode": "count",
        }

    def test_a_source_ref_rides_along_when_one_source_is_synced(self):
        assert se.worker_sync_action("s-1", "copy", "src-9")["sourceRef"] == "src-9"
        assert "sourceRef" not in se.worker_sync_action("s-1", "copy", None)

    def test_an_unknown_mode_is_never_sent(self):
        with pytest.raises(se.SyncModeInvalid):
            se.worker_sync_action("s-1", "dry-run")
