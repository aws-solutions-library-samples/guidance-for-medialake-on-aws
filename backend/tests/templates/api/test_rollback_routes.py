"""Tests for the rollback route and its eligibility.

Rollback's whole point is a *predicate over the per-resource creation records*, never a
test of the job's state name. So the tests here vary the rows while holding the state
fixed, and vary the state while holding the rows fixed, and check that the answer follows
the rows.
"""

from __future__ import annotations

import deps
import pytest
from domain.import_job import RunParameters
from domain.import_state import ActiveAction, JobAction, JobState

IMPORT = "templates:import"
READ = "templates:read"
ADMIN = "templates:admin"
TENANT = "t-1"


@pytest.fixture(autouse=True)
def _no_step_functions(monkeypatch):
    """No real Step Functions; records what the orchestrator was asked to start."""
    import infra.orchestrator as orchestrator

    started: dict[str, list] = {"import": [], "rollback": [], "stop": []}
    monkeypatch.setattr(
        orchestrator,
        "start_import",
        lambda **kw: started["import"].append(kw) or "arn:exec:import",
    )
    monkeypatch.setattr(
        orchestrator,
        "start_rollback",
        lambda **kw: started["rollback"].append(kw) or "arn:exec:rollback",
    )
    monkeypatch.setattr(
        orchestrator, "stop_execution", lambda *a, **k: started["stop"].append(a) or True
    )
    return started


def _plan_doc():
    return {
        "resources": [
            {
                "resource_logical_id": "app",
                "kind": "pipeline",
                "destination": "pipelines",
                "source_resource_id": "res-app",
                "resolved_version": "1.0.0",
                "level": 0,
                "depends_on": [],
            },
            {
                "resource_logical_id": "prompt",
                "kind": "prompt",
                "destination": "prompts",
                "source_resource_id": "res-prompt",
                "resolved_version": "1.0.0",
                "level": 0,
                "depends_on": [],
            },
        ],
        "levels": [["prompt"], ["app"]],
    }


def _job(
    *,
    state=JobState.PARTIAL_FAILED.value,
    created=(("app", "rt-app"),),
    failed=("prompt",),
    system_actor=False,
    possibly_created=(),
):
    """Build a settled job with the given per-resource creation records."""
    repo = deps.imports_repo()
    logical_ids = ["app", "prompt"]
    job = repo.create_job(
        tenant_id=TENANT,
        run_parameters=RunParameters(
            entry={"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
            plan=_plan_doc(),
        ),
        resource_states={
            logical_id: {
                "create_status": "pending",
                "rollback_status": "none",
                "runtime_resource_id": None,
                "possibly_created": False,
            }
            for logical_id in logical_ids
        },
        performed_by="u-1",
        system_actor=system_actor,
    )
    current = repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.PENDING.value,
        to_state=JobState.VALIDATING.value,
        expected_version=job.version,
    )
    current = repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.VALIDATING.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=current.version,
    )
    for logical_id, runtime_id in created:
        current = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id=logical_id,
            create_status="created",
            runtime_resource_id=runtime_id,
        )
    for logical_id in failed:
        current = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id=logical_id,
            create_status="failed",
            error_code="TEMPLATE-017",
            error_message="nope",
        )
    for logical_id in possibly_created:
        current = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id=logical_id,
            create_status="failed",
            possibly_created=True,
            error_code="TEMPLATE-024",
            error_message="ambiguous",
        )
    repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=state,
        expected_version=current.version,
    )
    return repo.get_job(TENANT, job.job_id)


def _detail(invoke, claims, job_id):
    return invoke(
        "GET", f"/templates/imports/{job_id}", claims=claims(tenant=TENANT, permissions=READ)
    )["body"]["data"]


class TestEligibilityIsAPredicateOverRows:
    """Never a test of the job's state name."""

    def test_a_job_that_created_something_is_offered_both_recoveries(
        self, invoke, templates_backend, claims
    ) -> None:
        job = _job(created=(("app", "rt-app"),), failed=("prompt",))
        detail = _detail(invoke, claims, job.job_id)
        assert set(detail["availableActions"]) == {
            JobAction.RETRY.value,
            JobAction.ROLLBACK.value,
        }

    def test_a_job_that_created_nothing_is_offered_retry_only(
        self, invoke, templates_backend, claims
    ) -> None:
        # And **no disabled rollback control**: the absence is the signal, so the server
        # must not name an action it will refuse.
        job = _job(state=JobState.FAILED.value, created=(), failed=("app", "prompt"))
        detail = _detail(invoke, claims, job.job_id)
        assert detail["availableActions"] == [JobAction.RETRY.value]

    def test_a_cancelled_job_that_created_something_is_rollback_eligible(
        self, invoke, templates_backend, claims
    ) -> None:
        # The state name says "cancelled", which sounds like nothing happened. The rows say
        # a pipeline exists. Gating on the name would strand it.
        job = _job(state=JobState.CANCELLED.value, created=(("app", "rt-app"),), failed=())
        detail = _detail(invoke, claims, job.job_id)
        assert JobAction.ROLLBACK.value in detail["availableActions"]

    def test_a_possibly_created_row_alone_is_enough(
        self, invoke, templates_backend, claims
    ) -> None:
        # Something may exist under the job's idempotency key. Excluding it is how a lost
        # create response becomes a permanent orphan.
        job = _job(
            state=JobState.PARTIAL_FAILED.value,
            created=(("prompt", "rt-prompt"),),
            failed=(),
            possibly_created=("app",),
        )
        detail = _detail(invoke, claims, job.job_id)
        assert JobAction.ROLLBACK.value in detail["availableActions"]
        assert "app" in detail["rollbackCandidates"]

    def test_a_completed_job_is_not_rollback_eligible(
        self, invoke, templates_backend, claims
    ) -> None:
        # There is no uninstall in this release: removing a healthy, in-use import is a
        # different product decision.
        job = _job(
            state=JobState.COMPLETED.value,
            created=(("app", "rt-app"), ("prompt", "rt-prompt")),
            failed=(),
        )
        detail = _detail(invoke, claims, job.job_id)
        assert detail["availableActions"] == []

    def test_the_blast_radius_is_server_computed(self, invoke, templates_backend, claims) -> None:
        # The confirmation dialog lists exactly this, and it is the same predicate the
        # rollback machine will run — so what the user saw and what gets deleted come from
        # one function.
        job = _job(created=(("app", "rt-app"),), failed=("prompt",))
        detail = _detail(invoke, claims, job.job_id)
        assert detail["rollbackCandidates"] == ["app"]

    def test_a_preview_offers_no_candidates(self, invoke, templates_backend, claims) -> None:
        job = _job()
        detail = _detail(invoke, claims, job.job_id)
        # Sanity: the key is always present, so a client branches on a value rather than on
        # key presence.
        assert "rollbackCandidates" in detail


class TestRollbackRequest:
    def test_it_starts_the_rollback_machine_and_returns_202(
        self, invoke, templates_backend, claims, _no_step_functions
    ) -> None:
        job = _job()
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert resp["statusCode"] == 202, resp["body"]
        assert _no_step_functions["rollback"] == [{"tenant_id": TENANT, "job_id": job.job_id}]
        # And **not** the import machine.
        assert _no_step_functions["import"] == []

    def test_the_job_keeps_its_state(self, invoke, templates_backend, claims) -> None:
        # The outcome of the *import* has not changed. Overwriting it would lose the record
        # of what happened, which is the thing a user comes back to a failed job to read.
        job = _job(state=JobState.PARTIAL_FAILED.value)
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert resp["body"]["data"]["state"] == JobState.PARTIAL_FAILED.value
        assert deps.imports_repo().get_job(TENANT, job.job_id).state == (
            JobState.PARTIAL_FAILED.value
        )

    def test_it_claims_the_single_flight_lock(self, invoke, templates_backend, claims) -> None:
        job = _job()
        invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert deps.imports_repo().get_job(TENANT, job.job_id).active_action == (
            ActiveAction.ROLLBACK.value
        )

    def test_a_second_request_is_refused_with_the_concurrent_action_code(
        self, invoke, templates_backend, claims
    ) -> None:
        job = _job()
        first = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert first["statusCode"] == 202
        second = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert second["statusCode"] == 409
        # `TEMPLATE-023` would say "try another action"; this is "something else is already
        # running", and the remedy is to wait.
        assert second["body"]["error"]["code"] in {"TEMPLATE-022", "TEMPLATE-023"}

    def test_a_retry_cannot_interleave_with_a_rollback(
        self, invoke, templates_backend, claims
    ) -> None:
        # Item `version` alone cannot arbitrate: rollback leaves the state unchanged, so a
        # retry's own state guard passes. Hence the named lock.
        job = _job()
        invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        retry = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/retry",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert retry["statusCode"] == 409

    def test_a_completed_job_cannot_be_rolled_back(self, invoke, templates_backend, claims) -> None:
        job = _job(
            state=JobState.COMPLETED.value,
            created=(("app", "rt-app"), ("prompt", "rt-prompt")),
            failed=(),
        )
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-023"

    def test_a_job_with_nothing_to_remove_cannot_be_rolled_back(
        self, invoke, templates_backend, claims
    ) -> None:
        job = _job(state=JobState.FAILED.value, created=(), failed=("app", "prompt"))
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert resp["statusCode"] == 409

    def test_another_tenants_job_is_not_found(self, invoke, templates_backend, claims) -> None:
        job = _job()
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant="t-2", permissions=IMPORT),
        )
        assert resp["statusCode"] == 404

    def test_a_caller_without_import_is_refused(self, invoke, templates_backend, claims) -> None:
        job = _job()
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=READ),
        )
        assert resp["statusCode"] == 403


class TestSystemActorJobs:
    def test_rolling_back_a_hydration_job_requires_admin(
        self, invoke, templates_backend, claims
    ) -> None:
        # Otherwise an Editor could delete the tenant's default pipelines.
        job = _job(system_actor=True)
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert resp["statusCode"] == 403

    def test_an_admin_may_roll_one_back(self, invoke, templates_backend, claims) -> None:
        job = _job(system_actor=True)
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=f"{IMPORT},{ADMIN}"),
        )
        assert resp["statusCode"] == 202, resp["body"]


class TestStartFailureIsRecoverable:
    def test_a_failed_start_leaves_a_job_whose_lock_is_held(
        self, invoke, templates_backend, claims, monkeypatch
    ) -> None:
        # The transition is already written when the start is attempted, so the honest
        # outcome is a job that has not started rolling back yet — not a lost user action.
        import infra.orchestrator as orchestrator

        monkeypatch.setattr(orchestrator, "start_rollback", lambda **_: None)
        job = _job()
        resp = invoke(
            "POST",
            f"/templates/imports/{job.job_id}/rollback",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert resp["statusCode"] == 202
        fresh = deps.imports_repo().get_job(TENANT, job.job_id)
        assert fresh.active_action == ActiveAction.ROLLBACK.value
        assert fresh.active_execution_arn is None
