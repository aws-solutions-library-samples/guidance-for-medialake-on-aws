"""RunService payload limits, idempotency, high-cost, documents and
client timings (tests first).

Detail doc test names: ``test_payload_limits_BR16``,
``test_idempotency_BR17_1_to_4``, ``test_high_cost_starts_BR18``,
``test_documents_access_and_retained_T6_T7``, ``test_client_timings_Q10A``.

"""

from __future__ import annotations

import sys
from decimal import Decimal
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
)

KB = 1024
MB = 1024 * 1024


# ---------------------------------------------------------------- payload limits
def test_payload_limits_BR16():
    """Inline up to 64 KB, stored by reference above that; one
    batch at most 1 MB; a stored payload at most 10 MB, a larger tool
    result cut and marked, any other oversized payload refused; a
    reference must point under the run's own run."""
    svc, _ = build_service()

    # At or below 64 KB is inline; above is stored by reference.
    assert svc.classify_payload(size=64 * KB) == "inline"
    assert svc.classify_payload(size=64 * KB + 1) == "reference"

    # A batch over 1 MB is refused 413.
    with pytest.raises(FabricError) as ei:
        svc.check_batch_size(size=1 * MB + 1)
    assert ei.value.http_status == 413
    assert svc.check_batch_size(size=1 * MB) is None  # exactly 1 MB is fine

    # A tool result over 10 MB is cut to 10 MB and marked truncated.
    stored = svc.store_payload(run_id="r-1", size=11 * MB, is_tool_result=True)
    assert stored.truncated is True
    assert stored.stored_size == 10 * MB

    # Any other oversized payload is refused 413.
    with pytest.raises(FabricError) as ei2:
        svc.store_payload(run_id="r-1", size=11 * MB, is_tool_result=False)
    assert ei2.value.http_status == 413

    # A reference outside the run's own tenant/run is refused ACTOR_MISMATCH.
    with pytest.raises(FabricError) as ei3:
        svc.validate_payload_ref(run_id="r-1", tenant_id="t-1", ref="agent-runs/t-1/r-OTHER/x")
    assert ei3.value.code == FabricErrorCode.ACTOR_MISMATCH
    # A reference under the run's own prefix is accepted.
    svc.validate_payload_ref(run_id="r-1", tenant_id="t-1", ref="agent-runs/t-1/r-1/x")


# ---------------------------------------------------------------- idempotency
def test_idempotency_BR17_1_to_4():
    """A non-idempotent POST needs an 8-128 char key (context is
    exempt); only final answers replay (429/5xx/timeout re-run);
    scope = tenant+caller+operation, same key + different body -> mismatch,
    kept 24 hours; a repeat while in-progress is told to retry."""
    svc, deps = build_service()

    # Missing or short key on a non-idempotent POST is refused.
    with pytest.raises(FabricError) as ei:
        svc.require_idempotency_key(method="POST", route="/agents/runs", key=None)
    assert ei.value.http_status == 400
    with pytest.raises(FabricError):
        svc.require_idempotency_key(method="POST", route="/agents/runs", key="short")
    # The context fetch and non-POST verbs are exempt.
    svc.require_idempotency_key(method="POST", route="/agents/runs/r-1/context", key=None)
    svc.require_idempotency_key(method="DELETE", route="/agents/model-defaults/a-1", key=None)
    svc.require_idempotency_key(method="POST", route="/agents/runs", key="idem-key-123")

    # First final answer replays for the same key+scope+body.
    scope = "t-1|u-1|POST /agents/runs"
    first = svc.idempotent(scope, "idem-key-123", request_hash="h1", run=lambda: ("ok", 201))
    replay = svc.idempotent(scope, "idem-key-123", request_hash="h1", run=lambda: ("NEW", 201))
    assert replay == first  # the stored answer is replayed, the fn not re-run

    # Same key + different body is a mismatch (409).
    with pytest.raises(FabricError) as ei2:
        svc.idempotent(scope, "idem-key-123", request_hash="h2", run=lambda: ("x", 201))
    assert ei2.value.code == FabricErrorCode.IDEMPOTENCY_MISMATCH

    # A 429/5xx/timeout does not get stored, so a retry re-runs.
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise r.RunError(FabricErrorCode.POLICY_CONFLICT, "boom", http_status=503)
        return ("ok", 201)

    with pytest.raises(FabricError):
        svc.idempotent(scope, "idem-key-retry", request_hash="h3", run=flaky)
    assert svc.idempotent(scope, "idem-key-retry", request_hash="h3", run=flaky) == ("ok", 201)
    assert calls["n"] == 2

    # A repeat that lands while the first is in-progress is told to retry.
    deps.idempotency.put_in_progress(scope, "idem-key-inflight", tenant_id="t-1", request_hash="h4")
    with pytest.raises(FabricError) as ei3:
        svc.idempotent(scope, "idem-key-inflight", request_hash="h4", run=lambda: ("x", 201))
    assert ei3.value.http_status == 503


# ---------------------------------------------------------------- high-cost starts
def test_high_cost_starts_BR18():
    """The worst-case estimate; high-cost when the estimate is
    above the tenant threshold or the model has no rate (fail closed); a
    null threshold means never high-cost; a high-cost chat start opens
    its approval interrupt."""
    svc, deps = build_service()

    # Estimate = maxInvocations × (8000×in + 1000×out) / 1e6.
    # 25 × (8000×3 + 1000×15) / 1e6 = 25 × 39000 / 1e6 = 0.975
    est = svc.estimate_cost(max_invocations=25, input_rate=Decimal("3"), output_rate=Decimal("15"))
    assert est == Decimal("0.975")

    # Above the threshold -> high-cost.
    assert (
        svc.is_high_cost(estimate=Decimal("6.00"), threshold=Decimal("5.00"), has_rate=True) is True
    )
    assert (
        svc.is_high_cost(estimate=Decimal("4.00"), threshold=Decimal("5.00"), has_rate=True)
        is False
    )

    # No rate -> high-cost (fail closed), whatever the estimate.
    assert svc.is_high_cost(estimate=None, threshold=Decimal("5.00"), has_rate=False) is True

    # A null threshold means no run is high-cost.
    assert svc.is_high_cost(estimate=Decimal("999"), threshold=None, has_rate=True) is False

    # A high-cost chat start is created in awaiting-approval with an open
    # interrupt (not refused, because high-cost-run is on the pinned list).
    svc2, deps2 = build_service(model_rate=None)  # no rate -> fail closed high-cost
    res = svc2.start_run(chat_start_request())
    run = deps2.runs.get(res.run_id)
    assert run.status == m.RunStatus.AWAITING_APPROVAL
    assert run.open_interrupt_id is not None
    assert deps2.interrupts.get(run.open_interrupt_id).kind == m.InterruptKind.APPROVAL


def test_high_cost_child_refused_when_unattended_BR18_4():
    """Exception to the high-cost approval: a high-cost child with pauseOnUnattended off is refused
    APPROVAL_REQUIRED and no child run is created, whatever its root's kind."""
    svc, deps = build_service(model_rate=None, pause_on_unattended=False)
    with pytest.raises(FabricError) as ei:
        svc.open_child(parent_run_id="r-parent", high_cost=True)
    assert ei.value.code == FabricErrorCode.APPROVAL_REQUIRED
    assert all(run.kind != m.RunKind.CHILD for run in deps.runs.all())


# ---------------------------------------------------------------- documents route
def test_documents_access_and_retained_T6_T7():
    """The documents route: the run's own actor gets content; another
    user's run needs agents:read_run_content for the documents, else 403 and no
    URL; a cross-tenant runId is 404. While a tombstone stands the
    whole run answers retained:false with no content; once gone, 404."""
    svc, deps = build_service()

    # The run's own actor gets content with no further permission.
    deps.runs.put_actor("r-own", actor_id="u-1", tenant_id="t-1")
    own = svc.read_documents(run_id="r-own", caller_id="u-1", caller_tenant="t-1", caller_perms=[])
    assert own.retained is True
    assert own.documents_served is True

    # Another user's run: header yes, documents only with agents:read_run_content.
    deps.runs.put_actor("r-mate", actor_id="u-2", tenant_id="t-1")
    header_only = svc.read_documents(
        run_id="r-mate", caller_id="u-1", caller_tenant="t-1", caller_perms=["agents:invoke"]
    )
    assert header_only.documents_served is False  # 403 on the documents
    assert header_only.forbidden is True
    assert header_only.presigned_url is None

    with_perm = svc.read_documents(
        run_id="r-mate",
        caller_id="u-1",
        caller_tenant="t-1",
        caller_perms=["agents:invoke", "agents:read_run_content"],
    )
    assert with_perm.documents_served is True
    assert with_perm.audit_write is True  # one run_content_read per request

    # A cross-tenant runId is 404 and reveals nothing.
    with pytest.raises(FabricError) as ei:
        svc.read_documents(
            run_id="r-other-tenant", caller_id="u-1", caller_tenant="t-1", caller_perms=[]
        )
    assert ei.value.http_status == 404

    # A tombstoned run answers retained:false, no content, to a
    # reader who could see the live run; needs no read_run_content.
    deps.runs.put_tombstone("r-tomb", actor_id="u-1", tenant_id="t-1")
    tomb = svc.read_documents(
        run_id="r-tomb", caller_id="u-1", caller_tenant="t-1", caller_perms=[]
    )
    assert tomb.retained is False
    assert tomb.documents_served is False
    assert tomb.presigned_url is None

    # Once the tombstone is gone, 404 — the same as an id that never existed.
    with pytest.raises(FabricError) as ei2:
        svc.read_documents(run_id="r-gone", caller_id="u-1", caller_tenant="t-1", caller_perms=[])
    assert ei2.value.http_status == 404


# ---------------------------------------------------------------- Q10 A
def test_client_timings_Q10A():
    """When the server refuses the chosen model the
    answer is still 422 MODEL_NOT_ALLOWED and the stored choices naming it are
    cleared, so the client can resend once on the agent's default. The resend on
    the agent's default succeeds, and if that too is refused the second refusal
    stands (the client shows an inline error and sends nothing again)."""
    svc, deps = build_service(tenant_allowed_models=["mp-1"])
    deps.sessions.set_selected("s-1", "mp-2")

    # First attempt on the refused model: 422, choice cleared.
    with pytest.raises(FabricError) as ei:
        svc.start_run(chat_start_request(model_profile_id="mp-2", session_id="s-1"))
    assert ei.value.code == FabricErrorCode.MODEL_NOT_ALLOWED
    assert deps.sessions.get("s-1").selected_model_profile_id is None

    # Resend on the agent's default (mp-1 is allowed) now succeeds.
    res = svc.start_run(chat_start_request(model_profile_id=None, session_id="s-1"))
    assert deps.runs.get(res.run_id).model_profile_id == "mp-1"

    # If the agent's default were itself disallowed, the resend is refused too.
    svc2, deps2 = build_service(tenant_allowed_models=["mp-9"])
    with pytest.raises(FabricError) as ei2:
        svc2.start_run(chat_start_request(model_profile_id=None, session_id="s-1"))
    assert ei2.value.code == FabricErrorCode.MODEL_NOT_ALLOWED
