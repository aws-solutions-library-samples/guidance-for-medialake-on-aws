"""RunService ingest order and the ingest response (tests first).

Plan group: 'ingest order and the ingest response'. The
detail doc names ``test_ingest_order_BR7_11`` and ``test_c2_ingest_response``.
Encodes (batches contiguous, the first accepted batch starts with
RunStarted and moves starting -> running), (status decides which calls a
run accepts) and the ``ingest_response`` shape (acceptedThroughSequence,
runStatus).

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))
_UNIT = Path(__file__).resolve().parent
if str(_UNIT) not in sys.path:
    sys.path.insert(0, str(_UNIT))

from domain import models as m  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402
from runs_fakes import (  # noqa: E402
    build_service,
    chat_start_request,
    ingest_batch,
)


def test_ingest_order_BR7_11():
    """The first accepted batch starts with RunStarted and moves the run from
    starting to running; a gap is refused SEQUENCE_GAP with the expected
    sequence; a batch for a terminal run is refused RUN_NOT_OPEN."""
    svc, deps = build_service()
    rid = svc.start_run(chat_start_request()).run_id

    # First batch: RunStarted at sequence 0 -> accepted, run -> running.
    resp = svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=2))
    assert resp.accepted_through_sequence == 1
    assert resp.run_status == m.RunStatus.RUNNING
    assert deps.runs.get(rid).status == m.RunStatus.RUNNING

    # A gap: next expected is 2, send 5 -> SEQUENCE_GAP with expectedSequence.
    with pytest.raises(FabricError) as ei:
        svc.ingest(rid, ingest_batch(batch_sequence=1, start_sequence=5, count=1))
    assert ei.value.code == FabricErrorCode.SEQUENCE_GAP
    assert ei.value.details.get("expectedSequence") == 2

    # Contiguous next batch at sequence 2 -> accepted.
    resp2 = svc.ingest(rid, ingest_batch(batch_sequence=1, start_sequence=2, count=1))
    assert resp2.accepted_through_sequence == 2

    # Terminal run refuses further ingest.
    svc.ingest(rid, ingest_batch(batch_sequence=2, start_sequence=3, count=1, terminal="completed"))
    with pytest.raises(FabricError) as ei2:
        svc.ingest(rid, ingest_batch(batch_sequence=3, start_sequence=4, count=1))
    assert ei2.value.code == FabricErrorCode.RUN_NOT_OPEN


def test_c2_ingest_response():
    """The ingest response carries acceptedThroughSequence and the run's
    current runStatus, and a terminal batch sets both the terminal status and
    its reason (ingest_response)."""
    svc, deps = build_service()
    rid = svc.start_run(chat_start_request()).run_id
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))

    resp = svc.ingest(
        rid,
        ingest_batch(
            batch_sequence=1, start_sequence=1, count=1, terminal="failed", reason="limit-exceeded"
        ),
    )
    assert resp.run_status == m.RunStatus.FAILED
    assert resp.accepted_through_sequence == 1
    run = deps.runs.get(rid)
    assert run.status == m.RunStatus.FAILED
    assert run.terminal_reason == "limit-exceeded"


def test_ingest_replays_repeat_batch_BR7_10():
    """A repeated batch with the same key and body returns the first response
    (retry)."""
    svc, deps = build_service()
    rid = svc.start_run(chat_start_request()).run_id
    batch = ingest_batch(batch_sequence=0, first_type="RunStarted", count=1)

    first = svc.ingest(rid, batch)
    again = svc.ingest(rid, batch)
    assert again.accepted_through_sequence == first.accepted_through_sequence
    assert again.run_status == first.run_status
    # Only one forward move happened — next expected sequence advanced once.
    assert deps.runs.get(rid).next_batch_sequence == 1
