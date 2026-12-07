"""Tests for the import-jobs repository.

Against moto-backed DynamoDB, because every property under test is a property of a
*conditional write* and a fake repository cannot have them: the concurrency cap is a
transaction, the transitions are CAS, and "ttl only at terminal" is about which
attributes a real UpdateExpression touches.
"""

from __future__ import annotations

import time

import boto3
import pytest
from moto import mock_aws

from templates.domain.errors import (
    ConcurrencyLimitError,
    JobNotFoundError,
    JobStateConflictError,
)
from templates.domain.import_job import IMPORT_CONTROL_SK, RunParameters, job_sk
from templates.domain.import_state import ActiveAction, JobState
from templates.infra.imports_repository import ImportsRepository

TABLE = "test-imports"
TENANT = "t-1"


@pytest.fixture
def repo():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield ImportsRepository(TABLE, dynamodb_resource=resource)


def _run_parameters(**overrides):
    return RunParameters(
        entry={"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
        variables=overrides.get("variables", {"pipeline_name": "demo"}),
        bindings={},
        plan=overrides.get("plan", {"resources": [{"resource_logical_id": "a"}]}),
    )


def _states(*logical_ids):
    return {
        logical_id: {
            "create_status": "pending",
            "rollback_status": "none",
            "runtime_resource_id": None,
            "possibly_created": False,
            "error_code": None,
            "error_message": None,
        }
        for logical_id in (logical_ids or ("a",))
    }


def _create(repo, tenant=TENANT, **kwargs):
    return repo.create_job(
        tenant_id=tenant,
        run_parameters=kwargs.pop("run_parameters", _run_parameters()),
        resource_states=kwargs.pop("resource_states", _states()),
        performed_by=kwargs.pop("performed_by", "u-1"),
        **kwargs,
    )


def _raw(repo, tenant, sk):
    return repo.table.get_item(Key={"PK": f"TENANT#{tenant}", "SK": sk}, ConsistentRead=True).get(
        "Item"
    )


class TestKeyShape:
    def test_the_job_is_keyed_on_the_tenant_partition(self, repo):
        job = _create(repo)
        item = _raw(repo, TENANT, job_sk(job.job_id))
        assert item["PK"] == f"TENANT#{TENANT}"
        assert item["SK"].startswith("IMPORTJOB#")

    def test_the_job_id_comes_from_the_platform_sortable_helper(self, repo):
        # {12 hex ms}_{12 hex random} — the shape that makes the sort key
        # time-ordered without a separate sort field or an index.
        job = _create(repo)
        ms, _, rand = job.job_id.partition("_")
        assert len(ms) == 12 and int(ms, 16) > 0
        assert len(rand) == 12 and int(rand, 16) >= 0

    def test_ids_issued_in_order_sort_in_order(self, repo):
        first = _create(repo)
        time.sleep(0.002)
        second = _create(repo)
        assert job_sk(second.job_id) > job_sk(first.job_id)

    def test_the_list_is_newest_first_without_an_index(self, repo):
        first = _create(repo)
        time.sleep(0.002)
        second = _create(repo)
        jobs, _ = repo.list_jobs(TENANT)
        assert [j.job_id for j in jobs] == [second.job_id, first.job_id]

    def test_another_tenants_jobs_are_not_in_the_listing(self, repo):
        _create(repo, tenant="t-other")
        mine = _create(repo, tenant=TENANT)
        jobs, _ = repo.list_jobs(TENANT)
        assert [j.job_id for j in jobs] == [mine.job_id]

    def test_the_control_item_is_not_returned_as_a_job(self, repo):
        # It shares the partition; only the SK prefix separates them.
        _create(repo)
        jobs, _ = repo.list_jobs(TENANT)
        assert len(jobs) == 1


class TestFullShapeUpFront:
    """Later epics extend this item rather than reshaping it."""

    def test_every_declared_attribute_is_present_at_creation(self, repo):
        job = _create(repo)
        item = _raw(repo, TENANT, job_sk(job.job_id))
        for attribute in (
            "job_id",
            "state",
            "run_parameters",
            "resource_states",
            "active_action",
            "in_flight_tasks",
            "version",
            "performed_by",
            "created_at",
            "updated_at",
        ):
            assert attribute in item, f"{attribute} missing from a freshly created job"

    def test_each_resource_row_carries_both_axes_and_its_lineage_slot(self, repo):
        job = _create(repo, resource_states=_states("a", "b"))
        item = _raw(repo, TENANT, job_sk(job.job_id))
        for entry in item["resource_states"].values():
            assert entry["create_status"] == "pending"
            assert entry["rollback_status"] == "none"
            assert "runtime_resource_id" in entry
            assert "possibly_created" in entry

    def test_the_job_starts_pending_with_version_one(self, repo):
        job = _create(repo)
        assert job.state == JobState.PENDING.value
        assert job.version == 1
        assert job.in_flight_tasks == 0

    def test_ttl_is_absent_at_creation(self, repo):
        # A non-terminal job must never expire. Writing `ttl` up front would
        # expire a job parked in `awaiting_bindings` while a human is still needed.
        job = _create(repo)
        assert "ttl" not in _raw(repo, TENANT, job_sk(job.job_id))
        assert job.ttl is None

    def test_the_creating_write_claims_the_import_lock(self, repo):
        # Creation *is* the start of the import. A job that exists with an
        # unclaimed lock is a window in which a concurrent action's guard passes.
        job = _create(repo)
        assert job.active_action == ActiveAction.IMPORT.value

    def test_tenant_id_and_the_derived_flags_are_not_persisted(self, repo):
        # The partition is the fact; `tenant_id` is its projection, and
        # terminal/settled are computed. Persisting any of them is a second copy
        # that can then disagree with the first.
        job = _create(repo)
        item = _raw(repo, TENANT, job_sk(job.job_id))
        assert "tenant_id" not in item
        assert "terminal" not in item
        assert "settled" not in item

    def test_tenant_id_is_stamped_from_the_partition_on_read(self, repo):
        job = _create(repo)
        assert repo.get_job(TENANT, job.job_id).tenant_id == TENANT


class TestRunParametersImmutable:
    def test_run_parameters_are_written_at_creation(self, repo):
        job = _create(repo)
        stored = repo.get_job(TENANT, job.job_id).run_parameters
        assert stored.entry["entry_id"] == "pkg-1"
        assert stored.variables == {"pipeline_name": "demo"}
        assert stored.plan["resources"][0]["resource_logical_id"] == "a"

    def test_no_transition_rewrites_run_parameters(self, repo):
        # The audit answer to "what did this run with" is only trustworthy if
        # nothing can revise it afterwards.
        job = _create(repo)
        before = repo.get_job(TENANT, job.job_id).run_parameters.model_dump()
        after_validating = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        assert after_validating.run_parameters.model_dump() == before

    def test_the_plan_travels_inside_run_parameters(self, repo):
        # The plan is computed once and re-read by every task. A separate
        # mutable field would let a task re-plan and pick a different order than
        # the one the user agreed to.
        job = _create(repo)
        assert "plan" in repo.get_job(TENANT, job.job_id).run_parameters.model_dump()

    def test_variable_names_survive_persistence_verbatim(self, repo):
        job = _create(
            repo,
            run_parameters=_run_parameters(variables={"slack_channel_id_2": "C1"}),
        )
        stored = repo.get_job(TENANT, job.job_id).run_parameters.variables
        assert list(stored) == ["slack_channel_id_2"]


class TestConcurrencyCap:
    """A conditional counter increment inside the creating transaction."""

    def test_the_counter_starts_at_one_after_the_first_import(self, repo):
        _create(repo)
        assert repo.active_import_count(TENANT) == 1

    def test_each_creation_increments_it(self, repo):
        for expected in range(1, 4):
            _create(repo)
            assert repo.active_import_count(TENANT) == expected

    def test_the_eleventh_concurrent_import_is_rejected(self, repo):
        for _ in range(10):
            _create(repo)
        with pytest.raises(ConcurrencyLimitError) as exc:
            _create(repo)
        assert exc.value.error_code == "TEMPLATE-020"
        assert exc.value.status_code == 429

    def test_a_rejected_submission_creates_no_job_at_all(self, repo):
        # The point of the transaction: no orphan job item, and no phantom slot.
        for _ in range(10):
            _create(repo)
        with pytest.raises(ConcurrencyLimitError):
            _create(repo)
        jobs, _ = repo.list_jobs(TENANT, limit=50)
        assert len(jobs) == 10
        assert repo.active_import_count(TENANT) == 10

    def test_the_cap_is_per_tenant(self, repo):
        for _ in range(10):
            _create(repo, tenant="t-busy")
        # Another tenant is unaffected — the counter lives in its own partition.
        _create(repo, tenant=TENANT)
        assert repo.active_import_count(TENANT) == 1

    def test_the_control_item_is_marked_with_its_entity_type(self, repo):
        _create(repo)
        assert _raw(repo, TENANT, IMPORT_CONTROL_SK)["entity_type"] == "ImportControl"

    def test_a_lower_cap_is_honoured(self, repo):
        # The guard reads the argument, not a module constant, so the limit is
        # testable at a value that does not need ten round trips.
        _create(repo, max_concurrent=1)
        with pytest.raises(ConcurrencyLimitError):
            _create(repo, max_concurrent=1)

    def test_reaching_terminal_releases_the_slot(self, repo):
        job = _create(repo)
        validating = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.FAILED.value,
            expected_version=validating.version,
        )
        assert repo.active_import_count(TENANT) == 0

    def test_the_slot_is_released_exactly_once(self, repo):
        # A second decrement would drive the counter negative and silently raise
        # the tenant's real ceiling. The conditional forbids it.
        first = _create(repo)
        second = _create(repo)
        for job in (first, second):
            validating = repo.transition(
                tenant_id=TENANT,
                job_id=job.job_id,
                from_state=JobState.PENDING.value,
                to_state=JobState.VALIDATING.value,
                expected_version=job.version,
            )
            repo.transition(
                tenant_id=TENANT,
                job_id=job.job_id,
                from_state=JobState.VALIDATING.value,
                to_state=JobState.FAILED.value,
                expected_version=validating.version,
            )
        assert repo.active_import_count(TENANT) == 0

    def test_releasing_a_slot_frees_capacity_for_a_new_import(self, repo):
        job = _create(repo, max_concurrent=1)
        validating = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.FAILED.value,
            expected_version=validating.version,
        )
        assert _create(repo, max_concurrent=1) is not None


class TestTransitions:
    """Conditional on the expected prior value *and* the item's version."""

    def _to_validating(self, repo, job):
        return repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )

    def test_a_declared_transition_lands_and_bumps_the_version(self, repo):
        job = _create(repo)
        updated = self._to_validating(repo, job)
        assert updated.state == JobState.VALIDATING.value
        assert updated.version == job.version + 1

    def test_a_stale_version_is_refused(self, repo):
        job = _create(repo)
        self._to_validating(repo, job)
        with pytest.raises(JobStateConflictError) as exc:
            # Replaying the same write — the lost-update case a state-only guard
            # would wave through.
            self._to_validating(repo, job)
        assert exc.value.error_code == "TEMPLATE-022"

    def test_a_wrong_prior_state_is_refused(self, repo):
        job = _create(repo)
        updated = self._to_validating(repo, job)
        with pytest.raises(JobStateConflictError):
            repo.transition(
                tenant_id=TENANT,
                job_id=job.job_id,
                from_state=JobState.AWAITING_BINDINGS.value,
                to_state=JobState.IN_PROGRESS.value,
                expected_version=updated.version,
            )

    def test_an_undeclared_transition_is_refused_before_any_write(self, repo):
        job = _create(repo)
        with pytest.raises(ValueError) as exc:
            repo.transition(
                tenant_id=TENANT,
                job_id=job.job_id,
                from_state=JobState.PENDING.value,
                to_state=JobState.COMPLETED.value,
                expected_version=job.version,
            )
        assert "not declared" in str(exc.value)
        # Untouched — the pure guard runs first, so an undeclared transition cannot
        # even be attempted against the table.
        assert repo.get_job(TENANT, job.job_id).state == JobState.PENDING.value

    def test_an_undeclared_transition_out_of_a_terminal_state_is_refused(self, repo):
        job = _create(repo)
        done = self._to_completed(repo, job)
        # `completed → rolled_back` — there is no uninstall in V1, and the guard runs
        # in the pure domain so it cannot even be attempted against the table.
        with pytest.raises(ValueError):
            repo.transition(
                tenant_id=TENANT,
                job_id=job.job_id,
                from_state=JobState.COMPLETED.value,
                to_state=JobState.ROLLED_BACK.value,
                expected_version=done.version,
            )
        assert repo.get_job(TENANT, job.job_id).state == JobState.COMPLETED.value

    def test_reopening_a_completed_job_to_reactivate_it_reclaims_a_slot(self, repo):
        # The one declared way out of `completed` (created-inactive recovery). Asserted here rather
        # than only in the domain because the *accounting* is what breaks: a settled job
        # gave its concurrency slot back, so reopening it has to take one again — without
        # that, its own finalize decrements a slot it does not hold and the counter's
        # `active_imports > 0` guard fails the whole finalize transaction.
        job = _create(repo)
        done = self._to_completed(repo, job)
        assert repo.active_import_count(TENANT) == 0

        reopened = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.COMPLETED.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=done.version,
            active_action=ActiveAction.REACTIVATE.value,
        )
        assert reopened.state == JobState.IN_PROGRESS.value
        assert reopened.active_action == ActiveAction.REACTIVATE.value
        assert repo.active_import_count(TENANT) == 1

        settled = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.COMPLETED.value,
            expected_version=reopened.version,
        )
        # Settled again, lock released by the terminal write, slot balanced.
        assert settled.active_action == ActiveAction.NONE.value
        assert repo.active_import_count(TENANT) == 0

    def _to_completed(self, repo, job):
        validating = self._to_validating(repo, job)
        running = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=validating.version,
        )
        return repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.COMPLETED.value,
            expected_version=running.version,
        )

    def test_a_missing_job_raises_job_not_found(self, repo):
        with pytest.raises(JobNotFoundError) as exc:
            repo.transition(
                tenant_id=TENANT,
                job_id="nope",
                from_state=JobState.PENDING.value,
                to_state=JobState.VALIDATING.value,
                expected_version=1,
            )
        assert exc.value.error_code == "TEMPLATE-021"

    def test_the_execution_arn_can_be_attached_on_a_transition(self, repo):
        job = _create(repo)
        updated = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
            active_execution_arn="arn:aws:states:::execution:x:y",
        )
        assert updated.active_execution_arn.endswith(":y")


class TestTtlTiming:
    """`ttl` is written at the terminal transition and at no other point."""

    def _advance(self, repo, job, to_state, from_state=JobState.PENDING.value):
        return repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=from_state,
            to_state=to_state,
            expected_version=job.version,
        )

    def test_a_non_terminal_transition_writes_no_ttl(self, repo):
        job = _create(repo)
        updated = self._advance(repo, job, JobState.VALIDATING.value)
        assert updated.ttl is None
        assert "ttl" not in _raw(repo, TENANT, job_sk(job.job_id))

    def test_a_parked_job_never_expires(self, repo):
        # The case the rule exists for: `awaiting_bindings` may wait on a human
        # indefinitely, so an expiring record would delete the thing being waited on.
        job = _create(repo)
        validating = self._advance(repo, job, JobState.VALIDATING.value)
        parked = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.AWAITING_BINDINGS.value,
            expected_version=validating.version,
        )
        assert parked.ttl is None

    def test_the_terminal_transition_stamps_a_future_ttl(self, repo):
        job = _create(repo)
        validating = self._advance(repo, job, JobState.VALIDATING.value)
        failed = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.FAILED.value,
            expected_version=validating.version,
        )
        assert failed.ttl is not None
        assert failed.ttl > int(time.time())

    def test_the_terminal_transition_releases_the_lock(self, repo):
        job = _create(repo)
        validating = self._advance(repo, job, JobState.VALIDATING.value)
        failed = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.FAILED.value,
            expected_version=validating.version,
        )
        assert failed.active_action == ActiveAction.NONE.value

    def test_terminal_with_nothing_in_flight_is_settled(self, repo):
        job = _create(repo)
        validating = self._advance(repo, job, JobState.VALIDATING.value)
        failed = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.FAILED.value,
            expected_version=validating.version,
        )
        assert failed.terminal is True
        assert failed.settled is True

    def test_terminal_with_a_task_still_in_flight_is_not_settled(self, repo):
        # Terminal is not settled. A task already dispatched can still land a
        # resource-created write, and a client that stopped polling at terminal would
        # render "stopped clean" over a live tenant resource.
        job = _create(repo)
        repo.table.update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": job_sk(job.job_id)},
            UpdateExpression="SET in_flight_tasks = :n",
            ExpressionAttributeValues={":n": 1},
        )
        validating = self._advance(repo, job, JobState.VALIDATING.value)
        cancelled = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.FAILED.value,
            expected_version=validating.version,
        )
        assert cancelled.terminal is True
        assert cancelled.settled is False
        # The slot is NOT released yet — it is released by the write that settles.
        assert repo.active_import_count(TENANT) == 1


class TestTaskToken:
    def test_the_token_can_be_persisted_and_cleared(self, repo):
        job = _create(repo)
        parked = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
            task_token="tok-1",
        )
        assert parked.task_token == "tok-1"
        cleared = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=parked.version,
            clear_task_token=True,
        )
        assert cleared.task_token is None

    def test_the_token_never_reaches_the_api_response(self, repo):
        # Persisted as an attribute, stripped from every response model.
        job = _create(repo)
        parked = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
            task_token="tok-secret",
        )
        assert "task_token" not in parked.to_api_response()
        assert "tok-secret" not in str(parked.to_api_response())


# ---------------------------------------------------------------------------
# The "already imported" aggregate
# ---------------------------------------------------------------------------


def _plan_with(*resources):
    return {
        "resources": [
            {"resource_logical_id": logical_id, "destination": destination}
            for logical_id, destination in resources
        ]
    }


def _run_to(repo, job, *, to_state, created=(), tenant=TENANT):
    """Advance a job to a terminal state, recording ``created`` rows on the way.

    Deliberately walks the real transitions and uses the real per-resource write: the
    aggregate is derived from ``resource_states``, so a test that hand-wrote the rows
    would pass while the production fold read something else.
    """
    current = repo.transition(
        tenant_id=tenant,
        job_id=job.job_id,
        from_state=JobState.PENDING.value,
        to_state=JobState.VALIDATING.value,
        expected_version=job.version,
    )
    current = repo.transition(
        tenant_id=tenant,
        job_id=job.job_id,
        from_state=JobState.VALIDATING.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=current.version,
    )
    for logical_id, runtime_id in created:
        current = repo.set_resource_state(
            tenant_id=tenant,
            job_id=job.job_id,
            resource_logical_id=logical_id,
            create_status="created",
            runtime_resource_id=runtime_id,
        )
    return repo.transition(
        tenant_id=tenant,
        job_id=job.job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=to_state,
        expected_version=current.version,
    )


class TestLineageWrite:
    """A created resource resolves back to the exact entry and version."""

    def _created(self, repo, logical_id="a", runtime_id="pipe-1"):
        job = _create(
            repo,
            run_parameters=_run_parameters(plan=_plan_with((logical_id, "pipelines"))),
            resource_states=_states(logical_id),
        )
        _run_to(repo, job, to_state=JobState.COMPLETED.value, created=[(logical_id, runtime_id)])
        return job

    def test_lineage_is_written_when_the_runtime_id_lands(self, repo):
        # Not at the terminal transition: a deletion event for a resource created early
        # in a long import would otherwise find nothing to mark, and a resource created
        # by a job that never reaches a clean terminal state would have no provenance.
        job = _create(
            repo,
            run_parameters=_run_parameters(plan=_plan_with(("a", "pipelines"))),
            resource_states=_states("a"),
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
        repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="a",
            create_status="created",
            runtime_resource_id="pipe-1",
        )
        # Still in progress — and the lineage already exists.
        assert repo.get_job(TENANT, job.job_id).state == JobState.IN_PROGRESS.value
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage is not None
        assert (lineage.plane, lineage.entry_id, lineage.entry_version) == (
            "package",
            "pkg-1",
            "1.0.0",
        )
        assert lineage.job_id == job.job_id
        assert lineage.resource_logical_id == "a"
        assert lineage.live is True

    def test_the_lineage_lands_in_the_tenant_partition(self, repo):
        self._created(repo)
        assert _raw(repo, TENANT, "LINEAGE#pipelines#pipe-1") is not None

    def test_a_failed_resource_gets_no_lineage(self, repo):
        job = _create(repo, resource_states=_states("a"))
        _run_to(repo, job, to_state=JobState.FAILED.value)
        assert repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="x") is None

    def test_re_recording_lineage_never_resurrects_a_removed_resource(self, repo):
        # The activate phase legitimately re-writes the same runtime id, so this is not
        # hypothetical: `live` is written with `if_not_exists`.
        self._created(repo)
        repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
        )
        repo.set_resource_state(
            tenant_id=TENANT,
            job_id=repo.list_jobs(TENANT)[0][0].job_id,
            resource_logical_id="a",
            create_status="created_inactive",
            runtime_resource_id="pipe-1",
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.live is False

    def test_a_projection_failure_does_not_fail_the_creation_record(self, repo, monkeypatch):
        # A failed create record would be *retried*, and a retried create of a resource
        # that exists is the one outcome idempotency is there to prevent.
        monkeypatch.setattr(
            repo,
            "put_lineage",
            lambda **_: (_ for _ in ()).throw(RuntimeError("throttled")),
        )
        job = self._created(repo)
        assert repo.get_job(TENANT, job.job_id).resource_states["a"]["create_status"] == "created"

    def test_the_lineage_identity_comes_from_the_key(self, repo):
        self._created(repo)
        repo.table.update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": "LINEAGE#pipelines#pipe-1"},
            UpdateExpression="SET destination = :wrong, runtime_resource_id = :also_wrong",
            ExpressionAttributeValues={":wrong": "agents", ":also_wrong": "tampered"},
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.destination == "pipelines"
        assert lineage.runtime_resource_id == "pipe-1"

    def test_a_lineage_row_starts_with_no_baseline_and_falls_back(self, repo):
        # Nothing has been read back yet at creation time, so the gate keeps using our
        # creation clock. That fallback is what stops rows written before this field
        # existed from becoming deletable.
        self._created(repo)
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.destination_updated_at == ""
        assert lineage.modification_baseline == lineage.created_at

    def test_a_recorded_baseline_becomes_the_modification_baseline(self, repo):
        self._created(repo)
        assert repo.record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            observed_updated_at="2099-01-01T00:00:00.500000Z",
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.modification_baseline == "2099-01-01T00:00:00.500000Z"
        # Provenance is untouched: `created_at` still says when *we* made it.
        assert lineage.created_at and lineage.created_at != lineage.modification_baseline

    def test_the_baseline_is_written_once(self, repo):
        # A later run that activates the resource again would otherwise move the baseline
        # *past* an edit the tenant made in between, and the resource would read as
        # untouched and become deletable. Keeping the first baseline retains it instead:
        # wrong in the harmless direction.
        self._created(repo)
        repo.record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            observed_updated_at="2099-01-01T00:00:00Z",
        )
        repo.record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            observed_updated_at="2099-06-01T00:00:00Z",
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.destination_updated_at == "2099-01-01T00:00:00Z"

    def test_an_upgrade_advances_the_baseline_it_read(self, repo):
        # The once-only write above cannot move it, so an in-place upgrade would leave the
        # baseline at the import and read its own PATCH as a tenant edit.
        self._created(repo)
        repo.record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            observed_updated_at="2099-01-01T00:00:00Z",
            observed_revision=1,
        )
        assert repo.advance_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            observed_updated_at="2099-06-01T00:00:00Z",
            observed_revision=2,
            expected_revision=1,
            expected_updated_at="2099-01-01T00:00:00Z",
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.destination_revision == 2
        assert lineage.destination_updated_at == "2099-06-01T00:00:00Z"

    def test_an_upgrade_does_not_jump_a_baseline_that_moved_since_it_was_read(self, repo):
        self._created(repo)
        repo.record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            observed_updated_at="2099-01-01T00:00:00Z",
            observed_revision=3,
        )
        assert (
            repo.advance_destination_baseline(
                tenant_id=TENANT,
                destination="pipelines",
                runtime_resource_id="pipe-1",
                observed_updated_at="2099-06-01T00:00:00Z",
                observed_revision=4,
                expected_revision=1,
                expected_updated_at="2099-01-01T00:00:00Z",
            )
            is False
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.destination_revision == 3

    def test_advancing_a_resource_with_no_lineage_writes_nothing(self, repo):
        assert (
            repo.advance_destination_baseline(
                tenant_id=TENANT,
                destination="pipelines",
                runtime_resource_id="never-imported",
                observed_updated_at="2099-01-01T00:00:00Z",
                observed_revision=2,
                expected_revision=None,
                expected_updated_at="",
            )
            is False
        )
        assert _raw(repo, TENANT, "LINEAGE#pipelines#never-imported") is None

    def test_baselining_a_resource_with_no_lineage_writes_nothing(self, repo):
        # Conjuring an item would invent provenance — the same rule `record_lifecycle`
        # follows.
        assert (
            repo.record_destination_baseline(
                tenant_id=TENANT,
                destination="pipelines",
                runtime_resource_id="never-imported",
                observed_updated_at="2099-01-01T00:00:00Z",
            )
            is False
        )
        assert _raw(repo, TENANT, "LINEAGE#pipelines#never-imported") is None

    def test_an_empty_readback_is_not_recorded(self, repo):
        # A destination that did not tell us when it last changed leaves the fallback in
        # place rather than writing an empty baseline that reads as "we do not know".
        self._created(repo)
        assert (
            repo.record_destination_baseline(
                tenant_id=TENANT,
                destination="pipelines",
                runtime_resource_id="pipe-1",
                observed_updated_at="",
            )
            is False
        )
        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.destination_updated_at == ""

    def test_lineage_carries_no_ttl(self, repo):
        # Provenance outlives the job: "where did this pipeline come from" is asked of a
        # resource still running long after its 90-day job record expired.
        self._created(repo)
        assert "ttl" not in (_raw(repo, TENANT, "LINEAGE#pipelines#pipe-1") or {})


class TestRecordLifecycle:
    """Liveness is recorded on the lineage item, deduplicated by event id."""

    def _created(self, repo, runtime_id="pipe-1"):
        job = _create(
            repo,
            run_parameters=_run_parameters(plan=_plan_with(("a", "pipelines"))),
            resource_states=_states("a"),
        )
        _run_to(repo, job, to_state=JobState.COMPLETED.value, created=[("a", runtime_id)])
        return job

    def test_a_removal_marks_the_item_and_records_why(self, repo):
        self._created(repo)
        lineage = repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
            at="2026-07-29T00:00:00Z",
        )
        assert lineage.live is False
        assert lineage.removed_reason == "destination_removed"
        assert lineage.removed_at == "2026-07-29T00:00:00Z"
        assert lineage.last_event_id == "evt-1"

    def test_the_same_event_is_refused_the_second_time(self, repo):
        self._created(repo)
        first = repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
        )
        assert first is not None
        again = repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
        )
        assert again is None

    def test_an_event_for_a_resource_templates_never_created_writes_nothing(self, repo):
        # The common case, not the exception: Templates sees every destination deletion
        # on the bus and most of them are of hand-made resources. Conjuring an item
        # would invent provenance.
        assert (
            repo.record_lifecycle(
                tenant_id=TENANT,
                destination="pipelines",
                runtime_resource_id="made-by-hand",
                live=False,
                reason="destination_removed",
                event_id="evt-1",
            )
            is None
        )
        assert _raw(repo, TENANT, "LINEAGE#pipelines#made-by-hand") is None

    def test_a_restore_clears_the_removal_rather_than_leaving_it_beside_live(self, repo):
        self._created(repo)
        repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
        )
        restored = repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=True,
            reason="destination_restored",
            event_id="evt-2",
        )
        assert restored.live is True
        assert restored.removed_at is None
        assert restored.removed_reason == ""

    def test_the_job_item_is_never_written(self, repo):
        # A terminal job is immutable apart from its `ttl`. A deletion
        # months later must not rewrite what the import did — the import *did* create
        # the resource, and that stays true after the tenant deletes it.
        job = self._created(repo)
        before = _raw(repo, TENANT, job_sk(job.job_id))
        repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
        )
        after = _raw(repo, TENANT, job_sk(job.job_id))
        assert after == before

    def test_a_deleted_resource_is_not_a_retry_candidate(self, repo):
        # The retry predicate reads `create_status` only, never liveness — so a
        # resource the tenant deliberately deleted is never re-created by a retry.
        from templates.domain.import_state import retry_candidates

        job = self._created(repo)
        repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="destination_removed",
            event_id="evt-1",
        )
        fresh = repo.get_job(TENANT, job.job_id)
        assert fresh.resource_states["a"]["create_status"] == "created"
        assert tuple(retry_candidates(fresh.resource_states)) == ()


class TestClearingARecordedError:
    """`clear_error` — for a resource that recovers from `created_inactive`."""

    def _with_error(self, repo):
        job = _create(repo, resource_states=_states("a"))
        repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="a",
            create_status="created_inactive",
            runtime_resource_id="pipe-1",
            error_code="TEMPLATE-014",
            error_message="not activated: the integration is missing chat:write",
        )
        return job

    def test_it_removes_both_error_attributes(self, repo):
        # A REMOVE, not empty strings: "no error" reads as the *absence* of the keys, so
        # the client needs one truthiness test rather than two.
        job = self._with_error(repo)
        updated = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="a",
            create_status="created",
            activated=True,
            clear_error=True,
        )
        row = updated.resource_states["a"]
        assert "error_code" not in row
        assert "error_message" not in row
        assert row["create_status"] == "created"
        assert row["activated"] is True

    def test_it_leaves_the_rest_of_the_row_alone(self, repo):
        job = self._with_error(repo)
        updated = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="a",
            clear_error=True,
        )
        # The addressable id is the whole reason recovery happens in place.
        assert updated.resource_states["a"]["runtime_resource_id"] == "pipe-1"

    def test_it_is_scoped_to_one_row(self, repo):
        job = _create(repo, resource_states=_states("a", "b"))
        for logical_id in ("a", "b"):
            repo.set_resource_state(
                tenant_id=TENANT,
                job_id=job.job_id,
                resource_logical_id=logical_id,
                create_status="created_inactive",
                runtime_resource_id=f"pipe-{logical_id}",
                error_code="TEMPLATE-014",
                error_message="nope",
            )
        updated = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="a",
            clear_error=True,
        )
        assert "error_code" not in updated.resource_states["a"]
        assert updated.resource_states["b"]["error_code"] == "TEMPLATE-014"

    def test_clearing_and_setting_an_error_at_once_is_a_caller_error(self, repo):
        # The two say opposite things about the same attribute; picking a winner here
        # would make the losing intent silently disappear.
        job = self._with_error(repo)
        with pytest.raises(ValueError):
            repo.set_resource_state(
                tenant_id=TENANT,
                job_id=job.job_id,
                resource_logical_id="a",
                clear_error=True,
                error_code="TEMPLATE-017",
            )

    def test_clear_error_alone_is_enough_of_an_update(self, repo):
        # It writes something, so it must not trip the "at least one attribute" guard.
        job = self._with_error(repo)
        assert repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="a",
            clear_error=True,
        )

    def test_an_empty_update_is_still_refused(self, repo):
        job = self._with_error(repo)
        with pytest.raises(ValueError):
            repo.set_resource_state(
                tenant_id=TENANT,
                job_id=job.job_id,
                resource_logical_id="a",
            )


class TestRecordUpdate:
    """An update moves each updated resource's lineage to the target version.

    The installation record carries the entry's version now (shared installations); what
    remains here is the per-resource provenance.

    """

    def _seeded(self, repo):
        from templates.domain.lineage import ResourceLineage

        repo.put_lineage(
            tenant_id=TENANT,
            rows=[
                ResourceLineage(
                    destination="pipelines",
                    runtime_resource_id="pl-1",
                    plane="package",
                    entry_id="pkg-1",
                    entry_version="1.0.0",
                    resource_logical_id="pipeline.main",
                    job_id="job-1",
                    created_at="2026-01-01T00:00:00Z",
                ),
                ResourceLineage(
                    destination="prompts",
                    runtime_resource_id="prm-1",
                    plane="package",
                    entry_id="pkg-1",
                    entry_version="1.0.0",
                    resource_logical_id="prompt.system",
                    job_id="job-1",
                    created_at="2026-01-01T00:00:00Z",
                ),
            ],
        )

    def _record(self, repo, **over):
        kwargs = {
            "tenant_id": TENANT,
            "job_id": "job-2",
            "from_version": "1.0.0",
            "to_version": "2.0.0",
            "updated": (("pipelines", "pl-1"),),
            "orphaned": (),
            "at": "2026-06-01T00:00:00Z",
        }
        kwargs.update(over)
        return repo.record_update(**kwargs)

    def test_an_updated_resources_lineage_moves_too(self, repo):
        """The runtime id did **not** change, and per-resource currency reads the row.

        Leaving it behind would make the resource report stale while the entry reports
        current, which is worse than either being wrong alone.
        """
        self._seeded(repo)
        self._record(repo)
        row = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pl-1")
        assert row.entry_version == "2.0.0"
        assert row.template_updated_from == "1.0.0"
        assert row.template_updated_by_job == "job-2"

    def test_a_resource_that_was_not_updated_keeps_its_version(self, repo):
        """Only rows that reached ``updated`` move. A skipped or failed row is still on
        its old version, and moving it would claim an update that did not happen."""
        self._seeded(repo)
        self._record(repo)
        row = repo.get_lineage(TENANT, destination="prompts", runtime_resource_id="prm-1")
        assert row.entry_version == "1.0.0"
        assert row.template_updated_from == ""

    def test_an_orphaned_resource_is_marked_and_left_live(self, repo):
        """**Marked, never removed.** The product rules out uninstall and the tenant may now
        depend on the resource; the mark is the only honest way to distinguish an
        unmaintained resource from a maintained one."""
        self._seeded(repo)
        self._record(repo, updated=(), orphaned=(("prompts", "prm-1"),))
        row = repo.get_lineage(TENANT, destination="prompts", runtime_resource_id="prm-1")
        assert row.orphaned_by_template_update is True
        assert row.live is True

    def test_liveness_is_never_written_here(self, repo):
        """Liveness has exactly one owner, and an update is not a liveness
        event: nothing was created and nothing was removed."""
        self._seeded(repo)
        repo.record_lifecycle(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="pl-1",
            live=False,
            reason="destination_removed",
            event_id="e-1",
        )
        self._record(repo)
        row = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pl-1")
        assert row.live is False

    def test_a_missing_lineage_row_is_skipped(self, repo):
        assert self._record(repo, updated=(("pipelines", "ghost"),)) is None


class TestSuppliedNumericVariablesSurviveTheRoundTrip:
    """A number an importer SUPPLIED must come back a number, not a ``Decimal``.

    DynamoDB has no numeric types other than ``N``, so every number in
    ``run_parameters`` — and ``variables`` is opaque caller JSON, so any of them can be
    one — hydrates as ``Decimal``. A ``Decimal`` that survives hydration reaches
    ``destinations._send``, whose ``json.dumps(body)`` has no encoder for it, and the
    import dies with a bare "Object of type Decimal is not JSON serializable" naming
    neither the variable nor the template.

    A template whose numbers all come from manifest DEFAULTS never reaches this, because
    a manifest default is authored as a string — which is why it went unnoticed. Found by
    importing `shot-detection-pipeline` with `coarse_fps: 4` against a live deployment.
    """

    def test_an_integer_variable_hydrates_as_int(self, repo):
        job = repo.create_job(
            tenant_id=TENANT,
            run_parameters=_run_parameters(
                variables={"coarse_fps": 4, "extract_window_seconds": 300}
            ),
            resource_states=_states("a"),
            performed_by="u-1",
        )
        read = repo.get_job(TENANT, job.job_id)
        assert read is not None
        fps = read.run_parameters.variables["coarse_fps"]
        assert fps == 4
        assert isinstance(fps, int), f"hydrated as {type(fps).__name__}"

    def test_a_fractional_variable_hydrates_as_float(self, repo):
        job = repo.create_job(
            tenant_id=TENANT,
            run_parameters=_run_parameters(variables={"threshold": 0.85}),
            resource_states=_states("a"),
            performed_by="u-1",
        )
        read = repo.get_job(TENANT, job.job_id)
        assert read is not None
        value = read.run_parameters.variables["threshold"]
        assert value == pytest.approx(0.85)
        assert isinstance(value, float), f"hydrated as {type(value).__name__}"

    def test_the_hydrated_variables_are_json_serializable(self, repo):
        """The actual failure mode: ``destinations._send`` calls ``json.dumps(body)`` with
        no ``default=``, so a surviving Decimal raises there rather than anywhere a
        message could name the cause."""
        import json

        job = repo.create_job(
            tenant_id=TENANT,
            run_parameters=_run_parameters(
                variables={"coarse_fps": 4, "window": 300, "ratio": 0.5, "name": "x"}
            ),
            resource_states=_states("a"),
            performed_by="u-1",
        )
        read = repo.get_job(TENANT, job.job_id)
        assert read is not None
        json.dumps(read.run_parameters.variables)

    def test_nested_numbers_in_the_plan_also_hydrate_native(self, repo):
        """``variables`` is not the only opaque subtree — the plan carries numbers too."""
        import json

        job = repo.create_job(
            tenant_id=TENANT,
            run_parameters=_run_parameters(
                plan={"resources": [{"resource_logical_id": "a", "order": 2}]}
            ),
            resource_states=_states("a"),
            performed_by="u-1",
        )
        read = repo.get_job(TENANT, job.job_id)
        assert read is not None
        json.dumps(read.run_parameters.plan)
        assert isinstance(read.run_parameters.plan["resources"][0]["order"], int)

    def test_a_string_variable_is_left_alone(self, repo):
        job = repo.create_job(
            tenant_id=TENANT,
            run_parameters=_run_parameters(variables={"pipeline_name": "UAT-Shots"}),
            resource_states=_states("a"),
            performed_by="u-1",
        )
        read = repo.get_job(TENANT, job.job_id)
        assert read is not None
        assert read.run_parameters.variables["pipeline_name"] == "UAT-Shots"
