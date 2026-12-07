"""``…/deployments/{id}/abandon`` and ``…/reconcile``."""

from __future__ import annotations

from models.runtime.infra.runtime_table import RemovalOutcome
from models.runtime.state.enums import DeploymentStatus

from . import flows as f
from .conftest import PLATFORM_ADMIN

BODY = {"reason": "SageMaker refuses to delete the endpoint config", "evidence": "T-12345"}


def _pending(invoke, runtime_api) -> tuple[str, str]:  # noqa: ANN001
    iid = f.install(invoke, preview_id=f.create_preview(invoke)["previewId"])["body"]["data"][
        "installationId"
    ]
    f.ready(runtime_api, iid)
    (d,) = runtime_api.read_model(iid).deployments
    runtime_api.transition_deployment(
        iid,
        d.deployment_id,
        expected=(d.status,),
        to=DeploymentStatus.DRAINING,
        now=f.NOW,
        deadline_at=f.NOW,
    )
    runtime_api.finalize_removal(iid, d.deployment_id, outcome=RemovalOutcome.UNVERIFIED, now=f.NOW)
    return iid, d.deployment_id


def _call(invoke, iid, did, action, key, body=None):  # noqa: ANN001, ANN202
    return invoke(
        "POST",
        f"/models/runtime/{iid}/deployments/{did}/{action}",
        permissions=PLATFORM_ADMIN,
        key=key,
        body=body,
    )


def test_abandon_records_reason_and_evidence_then_reconcile_goes_to_the_worker(
    invoke,
    runtime_api,
    worker,
    builds,
    audit,  # noqa: ANN001
) -> None:
    iid, did = _pending(invoke, runtime_api)
    resp = _call(invoke, iid, did, "abandon", "ab-1", BODY)
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"]["status"] == "cleanup_abandoned"
    got = runtime_api.get_deployment(iid, did)
    assert got.status == DeploymentStatus.CLEANUP_ABANDONED
    assert "T-12345" in (got.status_reason or "")
    (event,) = [e for t, e in audit.events if t == "ModelCleanupAbandoned"]
    assert event["evidence"] == "T-12345" and event["reason"] == BODY["reason"]

    rec = _call(invoke, iid, did, "reconcile", "rc-1")
    assert rec["statusCode"] == 202, rec
    sent = worker.commands[-1]
    assert sent["action"] == "reconcile_abandoned" and sent["deploymentId"] == did


def test_abandon_needs_cleanup_pending_and_a_real_reason(
    invoke, runtime_api, worker, builds
) -> None:  # noqa: ANN001
    iid, did = _pending(invoke, runtime_api)
    short = _call(invoke, iid, did, "abandon", "ab-2", {"reason": "stuck", "evidence": "T-1"})
    assert short["statusCode"] == 400
    assert _call(invoke, iid, did, "abandon", "ab-3", BODY)["statusCode"] == 202
    twice = _call(invoke, iid, did, "abandon", "ab-4", BODY)
    assert (twice["statusCode"], twice["body"]["error"]["code"]) == (409, "STATE_CONFLICT")


def test_reconcile_needs_cleanup_abandoned(invoke, runtime_api, worker, builds) -> None:  # noqa: ANN001
    iid, did = _pending(invoke, runtime_api)
    resp = _call(invoke, iid, did, "reconcile", "rc-2")
    assert (resp["statusCode"], resp["body"]["error"]["code"]) == (409, "STATE_CONFLICT")
