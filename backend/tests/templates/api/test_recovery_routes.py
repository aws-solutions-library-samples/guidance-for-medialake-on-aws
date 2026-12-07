"""Cancel, retry, and the imports history.

Driven through the real handler against moto. The load-bearing assertions are about
what the server *offers*: the design makes `available_actions` the single answer, so a route
that accepted an action it did not offer would be a second implementation of the
transition table living in the client's assumptions.
"""

from __future__ import annotations

import boto3
import pytest

from .test_preview_routes import _seed_package

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
IMPORT = "templates:import"
READ = "templates:read"
PACKAGE_PATH = "/templates/packages/pkg-1/releases/1.0.0/import"


@pytest.fixture
def started(monkeypatch):
    """Stand in for ``orchestrator.start_import``, modelling the ONE constraint that
    matters: Step Functions refuses a duplicate execution NAME.

    The previous fake accepted every call and returned an ARN it made up from a
    counter, so it could not distinguish "started a second execution" from "was
    refused because the name was taken". Retry reuses the job id, and the real name
    was ``import-{job_id}`` with nothing else in it — so in production every retry hit
    ``ExecutionAlreadyExists``, the orchestrator swallowed it and returned ``None``,
    and the job sat in ``in_progress`` forever with the retry lock held. The fake said
    it worked.

    So this fake names the execution the way the orchestrator does, refuses a repeat,
    and returns ``None`` on refusal exactly as ``start_import`` does.
    """
    from infra import orchestrator

    calls: list[dict] = []
    stops: list[str] = []
    names: set[str] = set()

    def _start(*, tenant_id, job_id, attempt=None, mode="import", name_prefix="import"):
        name = orchestrator.execution_name(job_id, attempt=attempt, prefix=name_prefix)
        calls.append(
            {
                "tenant_id": tenant_id,
                "job_id": job_id,
                "attempt": attempt,
                "name": name,
                "mode": mode,
            }
        )
        if name in names:
            # What StartExecution does, and what start_import turns it into.
            return None
        names.add(name)
        return f"arn:aws:states:us-east-1:123456789012:execution:m:{name}"

    def _stop(execution_arn, *, reason="cancelled"):
        stops.append(execution_arn)
        return True

    monkeypatch.setattr(orchestrator, "start_import", _start)
    monkeypatch.setattr(orchestrator, "stop_execution", _stop)
    return {"starts": calls, "stops": stops, "names": names}


def _repo():
    from infra.imports_repository import ImportsRepository

    return ImportsRepository("test-template-imports-table")


def _submit(invoke, claims, perms=IMPORT):
    resp = invoke("POST", PACKAGE_PATH, claims=claims(tenant=TENANT, permissions=perms), body={})
    assert resp["statusCode"] == 202, resp["body"]
    return resp["body"]["data"]["jobId"]


def _post(invoke, claims, path, perms=IMPORT, tenant=TENANT):
    return invoke("POST", path, claims=claims(tenant=tenant, permissions=perms), body={})


def _get(invoke, claims, path, perms=READ, tenant=TENANT, query=None):
    return invoke("GET", path, claims=claims(tenant=tenant, permissions=perms), query=query)


def _advance(job_id, *, to_state, from_state, expected_version):
    return _repo().transition(
        tenant_id=TENANT,
        job_id=job_id,
        from_state=from_state,
        to_state=to_state,
        expected_version=expected_version,
    )


def _drive_to_in_progress(job_id):
    from domain.import_state import JobState

    job = _repo().get_job(TENANT, job_id)
    job = _advance(
        job_id,
        from_state=JobState.PENDING.value,
        to_state=JobState.VALIDATING.value,
        expected_version=job.version,
    )
    return _advance(
        job_id,
        from_state=JobState.VALIDATING.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=job.version,
    )


def _land_one(job_id, logical_id="app", runtime_id="rt-1"):
    from domain.import_state import CreateStatus

    return _repo().set_resource_state(
        tenant_id=TENANT,
        job_id=job_id,
        resource_logical_id=logical_id,
        create_status=CreateStatus.CREATED.value,
        runtime_resource_id=runtime_id,
    )


def _fail_one(job_id, logical_id="greeting"):
    from domain.import_state import CreateStatus

    return _repo().set_resource_state(
        tenant_id=TENANT,
        job_id=job_id,
        resource_logical_id=logical_id,
        create_status=CreateStatus.FAILED.value,
        error_code="PIPE_009",
        error_message="input unconnected",
    )


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------


class TestCancel:
    def test_an_in_flight_job_can_be_cancelled(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["state"] == "cancelled"

    def test_the_transition_is_conditional_and_bumps_the_version(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        before = _drive_to_in_progress(job_id)
        after = _post(invoke, claims, f"/templates/imports/{job_id}/cancel")["body"]["data"]
        assert after["version"] > before.version

    def test_the_execution_is_stopped(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        assert len(started["stops"]) == 1

    def test_the_record_is_written_before_the_execution_is_stopped(self, invoke, claims, started):
        # A stop that succeeded against a transition that failed would leave a
        # running-looking job with a dead execution.
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        assert _repo().get_job(TENANT, job_id).state == "cancelled"

    def test_a_parked_job_can_be_cancelled(self, invoke, claims, started):
        # The recovery rules name awaiting_bindings explicitly: cancel is the release valve for a
        # job waiting on a human, and it is what keeps a park from holding a slot forever.
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        job = _repo().get_job(TENANT, job_id)
        validating = _advance(
            job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        _advance(
            job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.AWAITING_BINDINGS.value,
            expected_version=validating.version,
        )
        assert _post(invoke, claims, f"/templates/imports/{job_id}/cancel")["statusCode"] == 200

    def test_cancel_is_refused_on_an_already_terminal_job(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        again = _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        assert again["statusCode"] == 409
        assert again["body"]["error"]["code"] == "TEMPLATE-023"

    def test_the_refusal_names_the_state_and_what_is_available(self, invoke, claims, started):
        # A refusal that says only "unavailable" leaves the caller guessing which of
        # three recovery paths to take.
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        message = _post(invoke, claims, f"/templates/imports/{job_id}/cancel")["body"]["error"][
            "message"
        ]
        assert "cancelled" in message

    def test_cancel_is_not_offered_before_the_job_starts_validating(self, invoke, claims, started):
        # The recovery rules scope cancel to the two states where scheduling continues; the pending
        # window is seconds and absence is the honest signal.
        _seed_package()
        job_id = _submit(invoke, claims)
        actions = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"][
            "availableActions"
        ]
        assert "cancel" not in actions

    def test_a_late_resource_write_is_accepted_after_cancellation(self, invoke, claims, started):
        # Cancel stops *scheduling*; a task already in flight completes, and
        # its write must land rather than be lost — otherwise the job reports "stopped
        # clean" over a live tenant resource.
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        _land_one(job_id)
        job = _repo().get_job(TENANT, job_id)
        assert job.state == "cancelled"
        assert job.resource_states["app"]["runtime_resource_id"] == "rt-1"

    def test_a_cancelled_job_that_created_something_offers_the_cleanup_path(
        self, invoke, claims, started
    ):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _land_one(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        data = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]
        assert "rollback" in data["availableActions"]

    def test_a_cancelled_job_that_created_nothing_offers_no_cleanup(self, invoke, claims, started):
        # Eligibility is a predicate over the rows, so a job with no candidates
        # has no Roll back control — not a disabled one to reason about.
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/cancel")
        data = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]
        assert "rollback" not in data["availableActions"]

    def test_cancel_requires_the_import_permission(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/cancel", perms=READ)
        assert resp["statusCode"] == 403

    def test_another_tenant_cannot_cancel_the_job(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/cancel", tenant="t-other")
        assert resp["statusCode"] == 404


# ---------------------------------------------------------------------------
# Retry
# ---------------------------------------------------------------------------


def _partially_failed(invoke, claims):
    """A job with one created and one failed resource, settled at partial_failed."""
    from domain.import_state import JobState

    _seed_package()
    job_id = _submit(invoke, claims)
    running = _drive_to_in_progress(job_id)
    _land_one(job_id, "app", "rt-app")
    latest = _fail_one(job_id, "greeting")
    _advance(
        job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=JobState.PARTIAL_FAILED.value,
        expected_version=latest.version,
    )
    assert running is not None
    return job_id


class TestRetry:
    def test_a_partly_failed_job_can_be_retried(self, invoke, claims, started):
        job_id = _partially_failed(invoke, claims)
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["state"] == "in_progress"

    def test_a_retry_is_a_new_execution_over_the_same_record(self, invoke, claims, started):
        # Never RedriveExecution: its 14-day window would put a silent expiry on
        # recovery, and resume-from-failure-point does not fit a job retried later.
        job_id = _partially_failed(invoke, claims)
        _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert [c["job_id"] for c in started["starts"]] == [job_id, job_id]
        # Two DISTINCT execution names, which is the whole point: the name is what
        # Step Functions deduplicates on, so two starts over one job id only produce
        # two executions if the attempt is in the name.
        assert len(started["names"]) == 2
        # One job row, two executions.
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(
            "test-template-imports-table"
        )
        rows = table.query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": f"TENANT#{TENANT}"},
            ConsistentRead=True,
        )["Items"]
        assert len([r for r in rows if r["SK"].startswith("IMPORTJOB#")]) == 1

    def test_the_retry_actually_starts_an_execution(self, invoke, claims, started):
        """The retry must attach a NEW execution arn, not silently start nothing.

        Regression for the live failure: the submit and the retry named their
        executions identically (``import-{job_id}``), so Step Functions refused the
        second, ``start_import`` swallowed it and returned ``None``, and the job was
        left ``in_progress`` with the retry lock held and no execution behind it —
        unrecoverable, because a further retry loses the CAS against that state.
        """
        job_id = _partially_failed(invoke, claims)
        first_arn = _repo().get_job(TENANT, job_id).active_execution_arn

        resp = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert resp["statusCode"] == 202

        job = _repo().get_job(TENANT, job_id)
        assert job.state == "in_progress"
        assert job.active_execution_arn, "the retry attached no execution"
        assert job.active_execution_arn != first_arn
        # And the submit path still gets the bare name, so a duplicated SUBMIT is
        # still deduplicated by Step Functions.
        assert started["starts"][0]["name"] == f"import-{job_id}"
        assert started["starts"][1]["name"] != f"import-{job_id}"

    def test_a_retry_whose_execution_cannot_start_is_put_back(
        self, invoke, claims, started, monkeypatch
    ):
        """A failed start on the retry path must not wedge the job.

        On the submit path a failed start leaves a ``pending`` job the user can submit
        again. On the retry path the job is already ``in_progress`` holding the retry
        lock, so leaving it there makes it permanently stuck. It goes back.
        """
        from infra import orchestrator

        job_id = _partially_failed(invoke, claims)
        before = _repo().get_job(TENANT, job_id)
        monkeypatch.setattr(orchestrator, "start_import", lambda **_kwargs: None)

        resp = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert resp["statusCode"] == 202

        job = _repo().get_job(TENANT, job_id)
        assert job.state == before.state == "partial_failed"
        # The lock is released with the terminal transition, so retry is offerable again.
        assert job.active_action in (None, "", "none")

    def test_the_retry_claims_the_action_lock(self, invoke, claims, started):
        job_id = _partially_failed(invoke, claims)
        _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert _repo().get_job(TENANT, job_id).active_action == "retry"

    def test_a_second_retry_is_refused_while_one_is_in_flight(self, invoke, claims, started):
        # The lock is claimed in the same conditional write as the transition, so
        # the second submission loses rather than starting a concurrent execution.
        job_id = _partially_failed(invoke, claims)
        _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        again = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert again["statusCode"] == 409
        assert again["body"]["error"]["code"] == "TEMPLATE-023"

    def test_only_unsucceeded_resources_are_attempted(self, invoke, claims, started):
        from domain.import_state import retry_candidates

        job_id = _partially_failed(invoke, claims)
        job = _repo().get_job(TENANT, job_id)
        # `app` already landed; only `greeting` is a candidate.
        assert retry_candidates(job.resource_states) == ("greeting",)

    def test_a_possibly_created_resource_is_excluded_from_the_retry_set(
        self, invoke, claims, started
    ):
        # Re-creating it could produce a second copy, so it is left for
        # reconciliation — the deliberate opposite of the rollback set's treatment.
        from domain.import_state import CreateStatus, retry_candidates, rollback_candidates

        job_id = _partially_failed(invoke, claims)
        _repo().set_resource_state(
            tenant_id=TENANT,
            job_id=job_id,
            resource_logical_id="greeting",
            create_status=CreateStatus.FAILED.value,
            possibly_created=True,
        )
        states = _repo().get_job(TENANT, job_id).resource_states
        assert "greeting" not in retry_candidates(states)
        assert "greeting" in rollback_candidates(states)

    def test_a_retry_with_an_unresolved_variable_is_refused_at_submission(
        self, invoke, claims, started
    ):
        # A retry may not re-park — planning would legitimately park on a job with
        # live resources, via an edge the state model does not have.
        from domain.import_state import JobState

        _seed_package(variables=[{"name": "pipeline_name"}])
        job_id = _submit(invoke, claims)
        running = _drive_to_in_progress(job_id)
        latest = _fail_one(job_id, "greeting")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.FAILED.value,
            expected_version=latest.version,
        )
        assert running is not None

        resp = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert resp["statusCode"] == 422
        assert resp["body"]["error"]["code"] == "TEMPLATE-013"
        assert "pipeline_name" in resp["body"]["error"]["message"]

    def test_a_refused_retry_leaves_the_job_state_untouched(self, invoke, claims, started):
        from domain.import_state import JobState

        _seed_package(variables=[{"name": "pipeline_name"}])
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        latest = _fail_one(job_id, "greeting")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.FAILED.value,
            expected_version=latest.version,
        )
        before = _repo().get_job(TENANT, job_id)
        _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        after = _repo().get_job(TENANT, job_id)
        assert after.state == before.state == JobState.FAILED.value
        assert after.active_action == before.active_action

    def test_a_failed_job_is_retryable(self, invoke, claims, started):
        # The recovery rules say "failed or partially failed", and a failed job has no
        # rollback candidates so retry is its only recovery path. The architecture
        # spine's diagram omits this edge; omitting it here would make the recovery rules
        # unimplementable.
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        latest = _fail_one(job_id, "greeting")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.FAILED.value,
            expected_version=latest.version,
        )
        assert _post(invoke, claims, f"/templates/imports/{job_id}/retry")["statusCode"] == 202

    def test_a_completed_job_is_not_retryable(self, invoke, claims, started):
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _land_one(job_id, "app", "rt-app")
        latest = _land_one(job_id, "greeting", "rt-greeting")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.COMPLETED.value,
            expected_version=latest.version,
        )
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert resp["statusCode"] == 409

    def test_retry_is_not_offered_while_a_task_is_still_in_flight(self, invoke, claims, started):
        # Terminal is not settled. Starting a retry against a moving record
        # races the straggler's write.
        job_id = _partially_failed(invoke, claims)
        _repo().adjust_in_flight(tenant_id=TENANT, job_id=job_id, delta=1)
        data = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]
        assert data["settled"] is False
        assert "retry" not in data["availableActions"]

    def test_retrying_a_system_actor_job_requires_admin(self, invoke, claims, started):
        # Otherwise an Editor could re-drive deploy-time hydration.
        from domain.import_job import job_sk

        job_id = _partially_failed(invoke, claims)
        boto3.resource("dynamodb", region_name="us-east-1").Table(
            "test-template-imports-table"
        ).update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": job_sk(job_id)},
            UpdateExpression="SET system_actor = :t",
            ExpressionAttributeValues={":t": True},
        )
        refused = _post(invoke, claims, f"/templates/imports/{job_id}/retry")
        assert refused["statusCode"] == 403

        allowed = _post(
            invoke,
            claims,
            f"/templates/imports/{job_id}/retry",
            perms="templates:import,templates:admin",
        )
        assert allowed["statusCode"] == 202


# ---------------------------------------------------------------------------
# Defect #3 — reactivating resources that were created but never made live
# ---------------------------------------------------------------------------


def _land_inactive(job_id, logical_id="app", runtime_id="rt-app"):
    """A resource that exists but is not live — the created-inactive outcome."""
    from domain.import_state import CreateStatus

    return _repo().set_resource_state(
        tenant_id=TENANT,
        job_id=job_id,
        resource_logical_id=logical_id,
        create_status=CreateStatus.CREATED_INACTIVE.value,
        runtime_resource_id=runtime_id,
        error_code="TEMPLATE-014",
        error_message="not activated: the selected integration is missing chat:write",
    )


def _completed_with_inactive(invoke, claims):
    """A `completed` job whose one resource landed inactive.

    The exact shape the defect is about: nothing failed, so the job is `completed` and
    both retry and rollback are withheld — and before `reactivate` the live-but-unusable
    resource had no rendered path forward at all.
    """
    from domain.import_state import JobState

    _seed_package()
    job_id = _submit(invoke, claims)
    _drive_to_in_progress(job_id)
    _land_one(job_id, "greeting", "rt-greeting")
    latest = _land_inactive(job_id, "app", "rt-app")
    _advance(
        job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=JobState.COMPLETED.value,
        expected_version=latest.version,
    )
    return job_id


class TestReactivate:
    def test_a_completed_job_with_an_inactive_resource_offers_reactivate(
        self, invoke, claims, started
    ):
        job_id = _completed_with_inactive(invoke, claims)
        data = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]
        assert data["state"] == "completed"
        assert data["availableActions"] == ["reactivate"]

    def test_a_cleanly_completed_job_offers_nothing(self, invoke, claims, started):
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _land_one(job_id, "greeting", "rt-greeting")
        latest = _land_one(job_id, "app", "rt-app")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.COMPLETED.value,
            expected_version=latest.version,
        )
        # The reason the action is predicate-driven and not state-driven: a healthy
        # completion must not sprout a recovery button.
        assert (
            _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]["availableActions"]
            == []
        )

    def test_reactivating_reopens_the_job_and_claims_the_lock(self, invoke, claims, started):
        job_id = _completed_with_inactive(invoke, claims)
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["state"] == "in_progress"

        job = _repo().get_job(TENANT, job_id)
        assert job.state == "in_progress"
        assert job.active_action == "reactivate"

    def test_the_execution_is_activation_only_and_named_apart_from_the_import(
        self, invoke, claims, started
    ):
        # `mode` is what keeps a reactivation from re-entering the creation levels; the
        # name is what keeps Step Functions from refusing it as a duplicate of the
        # original execution, which is how the retry path once wedged every job.
        job_id = _completed_with_inactive(invoke, claims)
        _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")

        assert [c["mode"] for c in started["starts"]] == ["import", "reactivate"]
        assert started["starts"][0]["name"] == f"import-{job_id}"
        assert started["starts"][1]["name"].startswith(f"reactivate-{job_id}-v")
        assert _repo().get_job(TENANT, job_id).active_execution_arn

    def test_a_reactivation_whose_execution_cannot_start_is_put_back(
        self, invoke, claims, started, monkeypatch
    ):
        # Same hazard as the retry path: the record has already left its terminal state
        # and holds the lock, so leaving it there is permanent.
        from infra import orchestrator

        job_id = _completed_with_inactive(invoke, claims)
        monkeypatch.setattr(orchestrator, "start_import", lambda **_kwargs: None)

        resp = _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        assert resp["statusCode"] == 202

        job = _repo().get_job(TENANT, job_id)
        assert job.state == "completed"
        assert job.active_action in (None, "", "none")
        # And the action is offerable again rather than lost.
        assert (
            "reactivate"
            in _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"][
                "availableActions"
            ]
        )

    def test_a_second_reactivation_is_refused_while_one_is_in_flight(self, invoke, claims, started):
        job_id = _completed_with_inactive(invoke, claims)
        first = _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        assert first["statusCode"] == 202
        again = _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        # Refused because the job is no longer in a state that offers it — the route
        # re-derives `available_actions` rather than trusting the caller's page.
        assert again["statusCode"] == 409

    def test_reactivate_is_refused_on_a_job_that_never_offered_it(self, invoke, claims, started):
        # A cleanly completed job: nothing inactive, so nothing to reactivate.
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _land_one(job_id, "greeting", "rt-greeting")
        latest = _land_one(job_id, "app", "rt-app")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.COMPLETED.value,
            expected_version=latest.version,
        )
        resp = _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        assert resp["statusCode"] == 409
        # The job did not move.
        assert _repo().get_job(TENANT, job_id).state == "completed"

    def test_reactivate_is_not_offered_while_a_task_is_still_in_flight(
        self, invoke, claims, started
    ):
        # Again: terminal is not settled, and an activation started against a
        # moving record races the straggler's write.
        job_id = _completed_with_inactive(invoke, claims)
        _repo().adjust_in_flight(tenant_id=TENANT, job_id=job_id, delta=1)
        data = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]
        assert data["settled"] is False
        assert "reactivate" not in data["availableActions"]

    def test_a_partly_failed_job_offers_both_retry_and_reactivate(self, invoke, claims, started):
        # Two different jobs of work on one record: retry finishes the failed row,
        # reactivate makes the landed-but-inactive row live. Neither subsumes the other.
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        _land_inactive(job_id, "app", "rt-app")
        latest = _fail_one(job_id, "greeting")
        _advance(
            job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.PARTIAL_FAILED.value,
            expected_version=latest.version,
        )
        actions = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"][
            "availableActions"
        ]
        assert set(actions) >= {"retry", "reactivate"}

    def test_reactivating_a_system_actor_job_requires_admin(self, invoke, claims, started):
        # Activation writes against the tenant's default resources.
        from domain.import_job import job_sk

        job_id = _completed_with_inactive(invoke, claims)
        boto3.resource("dynamodb", region_name="us-east-1").Table(
            "test-template-imports-table"
        ).update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": job_sk(job_id)},
            UpdateExpression="SET system_actor = :t",
            ExpressionAttributeValues={":t": True},
        )
        refused = _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        assert refused["statusCode"] == 403

        allowed = _post(
            invoke,
            claims,
            f"/templates/imports/{job_id}/reactivate",
            perms="templates:import,templates:admin",
        )
        assert allowed["statusCode"] == 202

    def test_the_audit_record_names_what_was_attempted(self, invoke, claims, started, caplog):
        job_id = _completed_with_inactive(invoke, claims)
        with caplog.at_level("INFO"):
            _post(invoke, claims, f"/templates/imports/{job_id}/reactivate")
        records = [
            r for r in caplog.records if getattr(r, "audit_action", "") == "import_reactivated"
        ]
        assert records, "no import_reactivated audit record"
        # Taken before the run's own writes, so "what did this authorize" does not
        # depend on how the activation then went.
        assert records[-1].attempting == ["app"]
        assert records[-1].from_state == "completed"


# ---------------------------------------------------------------------------
# The imports history
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("independent_submissions")
class TestImportsList:
    def test_the_list_is_newest_first(self, invoke, claims, started):
        import time

        _seed_package()
        first = _submit(invoke, claims)
        time.sleep(0.002)
        second = _submit(invoke, claims)
        items = _get(invoke, claims, "/templates/imports")["body"]["data"]["items"]
        assert [i["jobId"] for i in items] == [second, first]

    def test_no_search_projection_is_involved(self, invoke, claims, started, search_stub):
        # A base-table query: there is no projection, so there is no window in
        # which the list disagrees with the item a user is about to open.
        _seed_package()
        _submit(invoke, claims)
        _get(invoke, claims, "/templates/imports")
        assert search_stub.searches == []

    def test_another_tenants_jobs_are_absent(self, invoke, claims, started):
        _seed_package()
        _submit(invoke, claims)
        items = _get(invoke, claims, "/templates/imports", tenant="t-other")["body"]["data"][
            "items"
        ]
        assert items == []

    def test_the_list_is_filterable_by_state(self, invoke, claims, started):
        _seed_package()
        pending = _submit(invoke, claims)
        running = _submit(invoke, claims)
        _drive_to_in_progress(running)
        items = _get(invoke, claims, "/templates/imports", query={"state": "in_progress"})["body"][
            "data"
        ]["items"]
        assert [i["jobId"] for i in items] == [running]
        assert pending not in [i["jobId"] for i in items]

    def test_each_row_carries_server_derived_counts_and_actions(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        _drive_to_in_progress(job_id)
        row = _get(invoke, claims, "/templates/imports")["body"]["data"]["items"][0]
        assert row["counts"]["total"] == 2
        assert row["availableActions"] == ["cancel"]

    def test_a_row_says_whether_deploy_time_hydration_created_it(self, invoke, claims, started):
        # Not who — that is `performedBy`. The list needs the flag because a raw actor
        # id in a column of people reads as a data error, and because recovery on such
        # a job additionally requires templates:admin.
        from domain.import_job import job_sk

        _seed_package()
        ordinary = _submit(invoke, claims)
        assert (
            _get(invoke, claims, "/templates/imports")["body"]["data"]["items"][0]["systemActor"]
            is False
        )

        boto3.resource("dynamodb", region_name="us-east-1").Table(
            "test-template-imports-table"
        ).update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": job_sk(ordinary)},
            UpdateExpression="SET system_actor = :t",
            ExpressionAttributeValues={":t": True},
        )
        row = _get(invoke, claims, "/templates/imports")["body"]["data"]["items"][0]
        assert row["systemActor"] is True

    def test_the_control_item_is_not_a_list_row(self, invoke, claims, started):
        # It shares the partition; only the sort-key prefix separates them.
        _seed_package()
        _submit(invoke, claims)
        assert len(_get(invoke, claims, "/templates/imports")["body"]["data"]["items"]) == 1

    def test_a_malformed_cursor_restarts_rather_than_returning_nothing(
        self, invoke, claims, started
    ):
        # An unparseable cursor that decoded to "resume from nothing" would silently
        # show a user zero imports and look like an empty history.
        _seed_package()
        _submit(invoke, claims)
        items = _get(invoke, claims, "/templates/imports", query={"cursor": "not-base64"})["body"][
            "data"
        ]["items"]
        assert len(items) == 1

    def test_paging_walks_the_whole_history(self, invoke, claims, started):
        _seed_package()
        for _ in range(3):
            _submit(invoke, claims)
        seen: list[str] = []
        cursor = None
        for _ in range(5):
            query = {"page_size": "1"}
            if cursor:
                query["cursor"] = cursor
            page = _get(invoke, claims, "/templates/imports", query=query)["body"]["data"]
            seen += [i["jobId"] for i in page["items"]]
            cursor = page["pagination"]["nextCursor"]
            if not cursor:
                break
        assert len(set(seen)) == 3

    def test_a_state_filter_reaches_past_the_first_page_of_non_matches(
        self, invoke, claims, started
    ):
        """The bug this closes: the filter ran over one already-fetched page.

        DynamoDB counts ``Limit`` against items *read*, so a route that fetched a page
        and then dropped the non-matching rows returned an empty result beside
        ``hasMore: true`` whenever the newest page held nothing matching — and "show me
        my failed imports" read as if the tenant had never had one.

        The one job that matches is deliberately the OLDEST, so with newest-first
        ordering it cannot be in the first page-sized read.
        """
        from domain.import_state import JobState

        _seed_package()
        target = _submit(invoke, claims)
        latest = _drive_to_in_progress(target)
        _advance(
            target,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.FAILED.value,
            expected_version=latest.version,
        )
        # Five newer jobs, none of them failed.
        for _ in range(5):
            _submit(invoke, claims)

        page = _get(
            invoke,
            claims,
            "/templates/imports",
            query={"state": "failed", "page_size": "2"},
        )["body"]["data"]
        assert [i["jobId"] for i in page["items"]] == [target]

    def test_a_filtered_page_is_not_padded_past_its_size(self, invoke, claims, started):
        # Reading wider than the page is how the filter finds matches; returning wider
        # would break the caller's paging.
        from domain.import_state import JobState

        _seed_package()
        for _ in range(4):
            job_id = _submit(invoke, claims)
            latest = _drive_to_in_progress(job_id)
            _advance(
                job_id,
                from_state=JobState.IN_PROGRESS.value,
                to_state=JobState.FAILED.value,
                expected_version=latest.version,
            )

        page = _get(
            invoke, claims, "/templates/imports", query={"state": "failed", "page_size": "2"}
        )["body"]["data"]
        assert len(page["items"]) == 2
        assert page["pagination"]["hasMore"] is True

    def test_a_filtered_listing_pages_without_skipping_or_repeating(self, invoke, claims, started):
        """The trim has to move the cursor back, not leave it where the read stopped.

        A filtered round reads wider than the page and then trims. Returning DynamoDB's
        own ``LastEvaluatedKey`` after trimming would skip every row between the last one
        returned and the last one read — silently, and only on histories big enough to
        need a second page.
        """
        from domain.import_state import JobState

        _seed_package()
        failed: list[str] = []
        for _ in range(5):
            job_id = _submit(invoke, claims)
            latest = _drive_to_in_progress(job_id)
            _advance(
                job_id,
                from_state=JobState.IN_PROGRESS.value,
                to_state=JobState.FAILED.value,
                expected_version=latest.version,
            )
            failed.append(job_id)

        seen: list[str] = []
        cursor = None
        for _ in range(6):
            query = {"state": "failed", "page_size": "2"}
            if cursor:
                query["cursor"] = cursor
            page = _get(invoke, claims, "/templates/imports", query=query)["body"]["data"]
            seen += [i["jobId"] for i in page["items"]]
            cursor = page["pagination"]["nextCursor"]
            if not cursor:
                break

        assert sorted(seen) == sorted(failed), "a filtered listing skipped or repeated a row"
        assert len(seen) == len(set(seen))

    def test_an_unknown_state_is_refused_rather_than_guessed_at(self, invoke, claims, started):
        # Both alternatives lie: passing it through returns an empty page (a typo
        # reported as an empty history) and dropping it returns everything (a filter
        # silently ignored). Same call CatalogQuery makes for an unknown facet axis.
        _seed_package()
        _submit(invoke, claims)
        resp = _get(invoke, claims, "/templates/imports", query={"state": "explodedd"})
        assert resp["statusCode"] == 400
        # Names what is legal, so the caller can fix it without reading the source.
        assert "explodedd" in resp["body"]["error"]["message"]
        assert "partial_failed" in resp["body"]["error"]["message"]

    def test_a_legal_state_beside_an_unknown_one_is_still_refused(self, invoke, claims, started):
        _seed_package()
        _submit(invoke, claims)
        resp = _get(invoke, claims, "/templates/imports", query={"state": "failed,nope"})
        assert resp["statusCode"] == 400

    def test_an_empty_state_parameter_is_not_a_filter(self, invoke, claims, started):
        # `?state=` and `?state=,` are "no filter", not "filter on nothing".
        _seed_package()
        _submit(invoke, claims)
        for raw in ("", ","):
            page = _get(invoke, claims, "/templates/imports", query={"state": raw})["body"]["data"]
            assert len(page["items"]) == 1

    def test_several_states_can_be_requested_at_once(self, invoke, claims, started):
        from domain.import_state import JobState

        _seed_package()
        pending = _submit(invoke, claims)
        running = _submit(invoke, claims)
        _drive_to_in_progress(running)
        failing = _submit(invoke, claims)
        latest = _drive_to_in_progress(failing)
        _advance(
            failing,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.FAILED.value,
            expected_version=latest.version,
        )

        items = _get(invoke, claims, "/templates/imports", query={"state": "in_progress,failed"})[
            "body"
        ]["data"]["items"]
        assert sorted(i["jobId"] for i in items) == sorted([running, failing])
        assert pending not in [i["jobId"] for i in items]


@pytest.mark.usefixtures("independent_submissions")
class TestTenantSummary:
    def _summary(self, invoke, claims):
        return _get(invoke, claims, "/templates/imports")["body"]["meta"]["summary"]

    def test_the_summary_counts_the_whole_partition_not_the_page(self, invoke, claims, started):
        # A page-scoped "3 running" is a different number from the one enforcement uses,
        # and the two disagreeing is worse than neither being shown.
        _seed_package()
        for _ in range(3):
            _drive_to_in_progress(_submit(invoke, claims))
        page = _get(invoke, claims, "/templates/imports", query={"page_size": "1"})["body"]
        assert len(page["data"]["items"]) == 1
        assert page["meta"]["summary"]["running"] == 3

    def test_concurrency_used_reads_the_same_item_enforcement_reads(self, invoke, claims, started):
        _seed_package()
        _submit(invoke, claims)
        _submit(invoke, claims)
        summary = self._summary(invoke, claims)
        assert summary["concurrencyUsed"] == _repo().active_import_count(TENANT) == 2
        assert summary["concurrencyLimit"] == 10

    def test_awaiting_input_is_counted_separately_from_running(self, invoke, claims, started):
        from domain.import_state import JobState

        _seed_package()
        job_id = _submit(invoke, claims)
        job = _repo().get_job(TENANT, job_id)
        validating = _advance(
            job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        _advance(
            job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.AWAITING_BINDINGS.value,
            expected_version=validating.version,
        )
        summary = self._summary(invoke, claims)
        # `awaitingInput`, not `awaitingBindings`: the tile means "waiting on a person",
        # and an update parked on `awaiting_conflict_resolution` belongs in the same
        # count. Naming it after one of its two reasons made the parked-update case
        # invisible in the recovery strip.
        assert summary["awaitingInput"] == 1
        assert summary["running"] == 0

    def test_needs_recovery_counts_jobs_with_a_cleanup_path(self, invoke, claims, started):
        job_id = _partially_failed(invoke, claims)
        assert self._summary(invoke, claims)["needsRecovery"] == 1
        assert job_id


class TestJobAddress:
    def test_a_job_resolves_independently_of_the_entry_it_came_from(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)
        # No package id in the path — the job is its own addressable thing.
        resp = _get(invoke, claims, f"/templates/imports/{job_id}")
        assert resp["statusCode"] == 200

    def test_the_reserved_imports_segment_is_not_read_as_a_template_id(
        self, invoke, claims, started
    ):
        # `imports` sits where a template id would. Resolving it as one would make every
        # job address a 404 on a template that does not exist.
        _seed_package()
        job_id = _submit(invoke, claims)
        body = _get(invoke, claims, f"/templates/imports/{job_id}")["body"]["data"]
        assert body["jobId"] == job_id
