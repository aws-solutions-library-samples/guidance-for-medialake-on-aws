"""RunService runtime-start and resume timeouts (tests first).

Plan group: 'runs whose runtime never starts or never comes back (with
the timeout timings)'. Detail doc: ``test_runtime_never_started_BR7_14``,
``test_runtime_never_returned_T43``. The design fixes the runtime-start timeout at
2 minutes (RUNTIME_START_TIMEOUT_SECONDS = 120).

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
from domain import runs as r  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402
from runs_fakes import (  # noqa: E402
    build_service,
    chat_start_request,
    ingest_batch,
)


def test_runtime_never_started_BR7_14():
    """Entering starting sets runtimeExpectedBy = now + 2 minutes. A run
    still in starting past that deadline is ended failed with reason
    runtime-not-started; the first accepted RunStarted batch clears the
    deadline so a started run is not swept."""
    svc, deps = build_service(now="2026-10-25T00:00:00Z")
    rid = svc.start_run(chat_start_request()).run_id

    run = deps.runs.get(rid)
    assert run.runtime_expected_by == "2026-10-25T00:02:00Z"  # now + 120s

    # Before the deadline, the sweep does nothing.
    svc.clock.set("2026-10-25T00:01:30Z")
    svc.sweep_runtime_start(rid)
    assert deps.runs.get(rid).status == m.RunStatus.STARTING

    # Past the deadline with no RunStarted -> ended failed / runtime-not-started.
    svc.clock.set("2026-10-25T00:02:30Z")
    svc.sweep_runtime_start(rid)
    ended = deps.runs.get(rid)
    assert ended.status == m.RunStatus.FAILED
    assert ended.terminal_reason == "runtime-not-started"

    # A late batch from the runtime is refused, so the runtime stops.
    with pytest.raises(FabricError) as ei:
        svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))
    assert ei.value.code == FabricErrorCode.RUN_NOT_OPEN


def test_runtime_start_cleared_by_first_batch_BR7_14():
    """The first accepted batch of a start clears runtimeExpectedBy, so a
    swept-after check leaves a running run alone."""
    svc, deps = build_service(now="2026-10-25T00:00:00Z")
    rid = svc.start_run(chat_start_request()).run_id
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))
    assert deps.runs.get(rid).runtime_expected_by is None

    svc.clock.set("2026-10-25T00:05:00Z")
    svc.sweep_runtime_start(rid)  # no-op; the run is running
    assert deps.runs.get(rid).status == m.RunStatus.RUNNING


def test_runtime_never_returned_T43():
    """A resumed run sets runtimeExpectedBy = now + 2 minutes; if its
    runtime does not come back by then, the run ends failed with reason
    runtime-not-resumed."""
    svc, deps = build_service(now="2026-10-25T00:00:00Z")
    rid = svc.start_run(chat_start_request()).run_id
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))

    # Pause then resume at +10 minutes; resume re-arms the 2-minute window.
    svc.pause_run(rid, interrupt_expires_at="2026-10-26T00:00:00Z")
    svc.clock.set("2026-10-25T00:10:00Z")
    svc.resume_run(rid)
    assert deps.runs.get(rid).runtime_expected_by == "2026-10-25T00:12:00Z"

    # No context fetch arrives by the deadline -> runtime-not-resumed.
    svc.clock.set("2026-10-25T00:12:30Z")
    svc.sweep_runtime_start(rid)
    ended = deps.runs.get(rid)
    assert ended.status == m.RunStatus.FAILED
    assert ended.terminal_reason == "runtime-not-resumed"


def test_runtime_start_timeout_constant_is_120():
    """The runtime-start timeout is fixed timeout at 2 minutes."""
    assert r.RUNTIME_START_TIMEOUT_SECONDS == 120
