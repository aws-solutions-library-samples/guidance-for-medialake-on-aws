"""Tests for the rollback state machine's task handler.

Against moto DynamoDB with a stubbed destination client, because what is under test is
what gets **recorded on the job** for each destination answer — and that record is the
whole of the report a user reads afterwards, plus the input to the outcome judgement.

The two assertions that matter most are both about *not* deleting: a resource changed
since import, and a resource whose modification could not be determined.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_TEMPLATES_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _TEMPLATES_ROOT not in sys.path:
    sys.path.insert(0, _TEMPLATES_ROOT)

from templates.domain.import_job import RunParameters  # noqa: E402
from templates.domain.import_state import ActiveAction, JobState, RollbackStatus  # noqa: E402
from templates.infra.destinations import DestinationOutcome, OutcomeKind  # noqa: E402
from templates.infra.imports_repository import ImportsRepository  # noqa: E402

IMPORTS_TABLE = "test-rollback-jobs"
TENANT = "t-1"
IMPORTED_AT = "2026-07-29T10:00:00Z"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeDestinations:
    """Records every call and returns queued answers."""

    def __init__(self):
        self.deletes: list[dict] = []
        self.observations: list[dict] = []
        self.delete_outcomes: dict[str, DestinationOutcome] = {}
        self.default_delete = DestinationOutcome(kind=OutcomeKind.DELETED.value)
        #: `logical id -> body`, or the sentinel `None` for "could not be read".
        self.observed: dict[str, dict | None] = {}
        self.default_observation: dict | None = {"updatedAt": "2026-07-29T09:00:00Z"}

    def observe(self, *, destination, runtime_resource_id, actor, variant=None, scope=None):
        self.observations.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "actor": actor,
                "variant": variant,
                "scope": scope,
            }
        )
        if runtime_resource_id in self.observed:
            return self.observed[runtime_resource_id]
        return self.default_observation

    def delete(
        self,
        *,
        destination,
        runtime_resource_id,
        actor,
        job_id,
        resource_logical_id,
        variant=None,
        scope=None,
    ):
        self.deletes.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "actor": actor,
                "job_id": job_id,
                "resource_logical_id": resource_logical_id,
                "variant": variant,
                "scope": scope,
            }
        )
        return self.delete_outcomes.get(resource_logical_id, self.default_delete)


@pytest.fixture
def task_env(monkeypatch):
    monkeypatch.setenv("TEMPLATE_IMPORTS_TABLE_NAME", IMPORTS_TABLE)
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=IMPORTS_TABLE,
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
        repo = ImportsRepository(IMPORTS_TABLE, dynamodb_resource=resource)
        destinations = FakeDestinations()

        import templates.infra.imports_repository as repo_mod
        import templates.workers.rollback_task.handler as task

        previous = repo_mod._dynamodb
        repo_mod._dynamodb = resource
        monkeypatch.setattr(task, "_imports_repo", lambda: repo)
        monkeypatch.setattr(task, "_destinations", lambda: destinations)
        try:
            yield {"repo": repo, "destinations": destinations, "task": task}
        finally:
            repo_mod._dynamodb = previous


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _plan_doc(resources=(("app", "pipelines"), ("prompt", "prompts")), levels=None):
    return {
        "resources": [
            {
                "resource_logical_id": logical_id,
                "kind": "pipeline",
                "destination": destination,
                "source_resource_id": f"res-{logical_id}",
                "resolved_version": "1.0.0",
                "level": index,
                "depends_on": [],
            }
            for index, (logical_id, destination) in enumerate(resources)
        ],
        "levels": levels if levels is not None else [[r[0]] for r in resources],
    }


def _create_job(env, *, plan_doc=None, landed=(("app", "rt-app"), ("prompt", "rt-prompt"))):
    """A settled `partial_failed` job with the given resources created."""
    repo = env["repo"]
    plan = plan_doc if plan_doc is not None else _plan_doc()
    logical_ids = [row["resource_logical_id"] for row in plan["resources"]]
    job = repo.create_job(
        tenant_id=TENANT,
        run_parameters=RunParameters(
            entry={"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
            plan=plan,
            actor_permissions=["pipelines:delete"],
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
    for logical_id, runtime_id in landed:
        current = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id=logical_id,
            create_status="created",
            runtime_resource_id=runtime_id,
        )
    state = (
        JobState.PARTIAL_FAILED.value
        if len(landed) < len(logical_ids)
        else JobState.CANCELLED.value
    )
    repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=state,
        expected_version=current.version,
    )
    return repo.get_job(TENANT, job.job_id)


def _invoke(env, action, job, **extra):
    return env["task"].handler(
        {"action": action, "job_id": job.job_id, "tenant_id": TENANT, **extra}, None
    )


def _row(env, job, logical_id):
    return env["repo"].get_job(TENANT, job.job_id).resource_states[logical_id]


def _mark_modified(env, destination, runtime_id):
    """Make the destination report a change *after* this resource was imported.

    Derived from the lineage item's own ``created_at`` rather than hardcoded, because a
    fixed stamp silently stops meaning "later" the moment the clock passes it — and the
    failure mode is the wrong one: the resource reads as untouched and the test asserts a
    deletion it was written to forbid.
    """
    lineage = env["repo"].get_lineage(
        TENANT, destination=destination, runtime_resource_id=runtime_id
    )
    assert lineage is not None and lineage.created_at
    created = datetime.strptime(lineage.created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    later = (created + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    env["destinations"].observed[runtime_id] = {"updatedAt": later}


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


class TestPlanPhase:
    def test_the_candidate_set_is_this_jobs_own_created_rows(self, task_env):
        # The exact-blast-radius invariant: never "resources of this kind in this
        # tenant", which is the difference between a cleanup and an outage.
        job = _create_job(task_env, landed=(("app", "rt-app"),))
        result = _invoke(task_env, "plan", job)
        assert result["candidates"] == ["app"]

    def test_levels_are_the_reverse_of_creation_order(self, task_env):
        job = _create_job(task_env)
        assert _invoke(task_env, "plan", job)["levels"] == [["prompt"], ["app"]]

    def test_it_recomputes_rather_than_trusting_its_input(self, task_env):
        # The record is the authority. A set carried in the start payload would be a
        # second source of truth the requesting route could get wrong with nothing noticing.
        job = _create_job(task_env)
        result = task_env["task"].handler(
            {
                "action": "plan",
                "job_id": job.job_id,
                "tenant_id": TENANT,
                "candidates": ["something-else"],
            },
            None,
        )
        assert set(result["candidates"]) == {"app", "prompt"}


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


class TestDeletion:
    def test_a_deleted_resource_is_recorded_deleted(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.DELETED.value

    def test_the_delete_goes_to_the_owning_destination_as_the_initiating_user(self, task_env):
        # Never a service principal and never the installer, or an Editor could roll
        # back deploy-time hydration and delete the tenant's default pipelines.
        job = _create_job(task_env)
        _invoke(task_env, "delete", job, resource_logical_id="app")
        call = task_env["destinations"].deletes[0]
        assert call["destination"] == "pipelines"
        assert call["runtime_resource_id"] == "rt-app"
        assert call["actor"].user_id == "u-1"
        assert call["actor"].system_installer is False

    def test_a_not_found_counts_as_already_deleted(self, task_env):
        # Identical facts must not yield `rolled_back` from one destination and
        # `partial_rolled_back` from another.
        job = _create_job(task_env)
        task_env["destinations"].delete_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.ALREADY_DELETED.value, code="not_found"
        )
        result = _invoke(task_env, "delete", job, resource_logical_id="app")
        assert result["rollback_status"] == RollbackStatus.DELETED.value
        assert result["already_deleted"] is True

    def test_a_refusal_is_recorded_and_not_retried(self, task_env):
        # Retrying an integrity or authorization refusal produces the same answer and
        # buries the reason under attempts.
        job = _create_job(task_env)
        task_env["destinations"].delete_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_030", message="still referenced"
        )
        _invoke(task_env, "delete", job, resource_logical_id="app")
        row = _row(task_env, job, "app")
        assert row["rollback_status"] == RollbackStatus.REFUSED.value
        assert row["error_code"] == "PIPE_030"
        assert row["error_message"] == "still referenced"

    def test_a_transient_failure_is_raised_for_the_machines_retrier(self, task_env):
        job = _create_job(task_env)
        task_env["destinations"].delete_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value, code="http_503", message="unavailable"
        )
        with pytest.raises(task_env["task"].TransientDeleteError):
            _invoke(task_env, "delete", job, resource_logical_id="app")
        # And nothing was written off.
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.NONE.value

    def test_an_already_recorded_row_is_not_re_decided(self, task_env):
        # A retried iteration must not re-decide an outcome, or a retained row could be
        # turned into a deleted one.
        job = _create_job(task_env)
        task_env["destinations"].observed["rt-app"] = None  # retained
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == (
            RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        )

        task_env["destinations"].observed.pop("rt-app")
        result = _invoke(task_env, "delete", job, resource_logical_id="app")
        assert result["skipped_because"] == "already_recorded"
        assert _row(task_env, job, "app")["rollback_status"] == (
            RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        )

    def test_a_resource_not_in_the_record_is_refused_loudly(self, task_env):
        job = _create_job(task_env)
        with pytest.raises(ValueError):
            _invoke(task_env, "delete", job, resource_logical_id="ghost")


class TestModificationGate:
    def test_a_resource_changed_since_import_is_retained_and_reported(self, task_env):
        job = _create_job(task_env)
        _mark_modified(task_env, "pipelines", "rt-app")
        _invoke(task_env, "delete", job, resource_logical_id="app")
        row = _row(task_env, job, "app")
        assert row["rollback_status"] == RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        assert row["error_code"] == "modified_since_import"
        assert "changed after it was imported" in row["error_message"]
        # And it was never asked to be deleted.
        assert task_env["destinations"].deletes == []

    def test_an_unreadable_resource_is_retained_rather_than_deleted(self, task_env):
        # The absent-signal case degrades to retention, never to deletion. The first
        # unreadable response must not delete somebody's edited pipeline.
        job = _create_job(task_env)
        task_env["destinations"].observed["rt-app"] = None
        _invoke(task_env, "delete", job, resource_logical_id="app")
        row = _row(task_env, job, "app")
        assert row["rollback_status"] == RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        assert row["error_code"] == "modification_unknown"
        assert task_env["destinations"].deletes == []

    def test_the_check_uses_the_resources_own_baseline(self, task_env):
        # The lineage item's own baseline, not the job's `updated_at` — which moves with
        # every later write and would make an untouched resource look modified as soon as
        # anything else on the job happened after it.
        job = _create_job(task_env)
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-app"
        )
        assert lineage is not None
        task_env["destinations"].observed["rt-app"] = {"updatedAt": lineage.modification_baseline}
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.DELETED.value

    def test_the_destinations_own_readback_outranks_our_creation_clock(self, task_env):
        # The F1 fix, from the delete side. A resource whose destination reports the exact
        # stamp we recorded once the import stopped writing is untouched and deletable —
        # even though that stamp is *later* than our `created_at`, which is what an
        # activation write makes it. Comparing against `created_at` retains it forever.
        job = _create_job(task_env)
        after_activation = "2099-01-01T00:00:00.500000Z"
        task_env["repo"].record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="rt-app",
            observed_updated_at=after_activation,
        )
        task_env["destinations"].observed["rt-app"] = {"updatedAt": after_activation}
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.DELETED.value

    def test_an_unedited_pipeline_is_deletable_however_late_its_timestamp(self, task_env):
        # The case no timestamp can judge: the pipelines service finishes deploying ~31s
        # after the import's state machine has finished, so its `updatedAt` moves past any
        # read-back we could take. The edit counter does not, and it is the one consulted.
        job = _create_job(task_env)
        task_env["repo"].record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="rt-app",
            observed_updated_at="2026-08-03T17:18:47.861550Z",
            observed_revision=1,
        )
        task_env["destinations"].observed["rt-app"] = {
            "updatedAt": "2099-06-01T00:00:00Z",
            "editRevision": 1,
        }
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.DELETED.value

    def test_an_edited_pipeline_is_retained_however_early_its_timestamp(self, task_env):
        # And the gate is not off: a bumped counter retains even when the timestamp says
        # nothing has happened since we wrote.
        job = _create_job(task_env)
        task_env["repo"].record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="rt-app",
            observed_updated_at="2099-01-01T00:00:00Z",
            observed_revision=1,
        )
        task_env["destinations"].observed["rt-app"] = {
            "updatedAt": "2099-01-01T00:00:00Z",
            "editRevision": 2,
        }
        _invoke(task_env, "delete", job, resource_logical_id="app")
        row = _row(task_env, job, "app")
        assert row["rollback_status"] == RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        assert row["error_code"] == "modified_since_import"
        assert task_env["destinations"].deletes == []

    def test_a_row_with_no_recorded_counter_is_judged_on_the_initial_revision(self, task_env):
        # Pipelines hydrated before baselines existed: no baseline, and a counter still
        # at its creation value. They must become supersedable, which is the whole point.
        job = _create_job(task_env)
        task_env["destinations"].observed["rt-app"] = {
            "updatedAt": "2099-06-01T00:00:00Z",
            "editRevision": 1,
        }
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.DELETED.value

    def test_an_edit_after_the_baseline_is_still_retained(self, task_env):
        # The fix must not turn the gate off. A stamp later than the recorded baseline is
        # a tenant edit and the resource survives.
        job = _create_job(task_env)
        task_env["repo"].record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="rt-app",
            observed_updated_at="2099-01-01T00:00:00.500000Z",
        )
        task_env["destinations"].observed["rt-app"] = {"updatedAt": "2099-01-01T00:00:00.500001Z"}
        _invoke(task_env, "delete", job, resource_logical_id="app")
        row = _row(task_env, job, "app")
        assert row["rollback_status"] == RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        assert row["error_code"] == "modified_since_import"
        assert task_env["destinations"].deletes == []

    def test_the_observation_happens_before_the_delete(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert len(task_env["destinations"].observations) == 1
        assert len(task_env["destinations"].deletes) == 1


class TestPossiblyCreated:
    def test_a_row_with_no_runtime_id_is_refused_rather_than_claimed_deleted(self, task_env):
        # Claiming a deletion we did not perform is the one report entry that could send a
        # user away from a live orphan.
        job = _create_job(task_env, landed=())
        task_env["repo"].set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="app",
            create_status="failed",
            possibly_created=True,
            error_code="TEMPLATE-024",
            error_message="ambiguous",
        )
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "delete", job, resource_logical_id="app")
        row = _row(task_env, job, "app")
        assert row["rollback_status"] == RollbackStatus.REFUSED.value
        assert "idempotency key" in row["error_message"]
        assert task_env["destinations"].deletes == []


class TestLineageIsMarkedNotDeleted:
    def test_a_deleted_resource_keeps_its_lineage_marked_removed(self, task_env):
        # Lineage is never orphaned by rollback — the mapping is retained and
        # marked, through the same single owner the destination-deletion consumer uses.
        job = _create_job(task_env)
        _invoke(task_env, "delete", job, resource_logical_id="app")
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-app"
        )
        assert lineage is not None
        assert lineage.live is False
        assert lineage.removed_reason == "rolled_back"
        # The provenance survives: this is the answer to "where did the pipeline I no
        # longer have come from".
        assert lineage.entry_id == "pkg-1"

    def test_the_rollback_reason_is_distinguishable_from_a_tenant_deletion(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "delete", job, resource_logical_id="app")
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-app"
        )
        assert lineage.removed_reason != "destination_removed"

    def test_a_failed_lineage_write_does_not_undo_a_recorded_deletion(self, task_env, monkeypatch):
        # The deletion is a fact; reporting it as debris that is actually gone would send
        # the user looking for something that no longer exists.
        job = _create_job(task_env)
        monkeypatch.setattr(
            task_env["repo"],
            "record_lifecycle",
            lambda **_: (_ for _ in ()).throw(RuntimeError("throttled")),
        )
        _invoke(task_env, "delete", job, resource_logical_id="app")
        assert _row(task_env, job, "app")["rollback_status"] == RollbackStatus.DELETED.value


# ---------------------------------------------------------------------------
# finalize
# ---------------------------------------------------------------------------


class TestFinalize:
    def _roll(self, env, job, *logical_ids):
        for logical_id in logical_ids:
            _invoke(env, "delete", job, resource_logical_id=logical_id)
        return env["repo"].get_job(TENANT, job.job_id)

    def test_everything_deleted_is_rolled_back(self, task_env):
        job = _create_job(task_env)
        job = self._roll(task_env, job, "prompt", "app")
        assert _invoke(task_env, "finalize", job)["state"] == JobState.ROLLED_BACK.value

    def test_a_retained_resource_makes_it_partial(self, task_env):
        job = _create_job(task_env)
        task_env["destinations"].observed["rt-app"] = None
        job = self._roll(task_env, job, "prompt", "app")
        assert _invoke(task_env, "finalize", job)["state"] == (JobState.PARTIAL_ROLLED_BACK.value)

    def test_rows_that_were_never_created_do_not_make_it_partial(self, task_env):
        # A `partial_failed` job always carries one. Judging over every row would report an
        # incomplete cleanup for one that removed everything it could.
        job = _create_job(task_env, landed=(("app", "rt-app"),))
        job = self._roll(task_env, job, "app")
        assert _invoke(task_env, "finalize", job)["state"] == JobState.ROLLED_BACK.value

    def test_the_report_names_what_happened_to_each_candidate(self, task_env):
        job = _create_job(task_env)
        _mark_modified(task_env, "pipelines", "rt-app")
        job = self._roll(task_env, job, "prompt", "app")
        report = _invoke(task_env, "finalize", job)["report"]
        assert report[RollbackStatus.DELETED.value] == ["prompt"]
        assert report[RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value] == ["app"]

    def test_the_terminal_transition_releases_the_lock_and_the_slot(self, task_env):
        job = _create_job(task_env)
        task_env["repo"].claim_action(
            tenant_id=TENANT,
            job_id=job.job_id,
            action=ActiveAction.ROLLBACK.value,
            expected_state=job.state,
            expected_version=job.version,
        )
        job = task_env["repo"].get_job(TENANT, job.job_id)
        job = self._roll(task_env, job, "prompt", "app")
        _invoke(task_env, "finalize", job)
        settled = task_env["repo"].get_job(TENANT, job.job_id)
        assert settled.active_action == ActiveAction.NONE.value
        assert settled.terminal is True

    def test_a_rolled_back_job_is_terminal(self, task_env):
        # Further recovery is a fresh import.
        from templates.domain.import_state import ALLOWED_TRANSITIONS

        assert ALLOWED_TRANSITIONS[JobState.ROLLED_BACK.value] == frozenset()
        assert ALLOWED_TRANSITIONS[JobState.PARTIAL_ROLLED_BACK.value] == frozenset()


class TestNothingHereCreates:
    def test_the_rollback_task_has_no_create_path(self):
        """One writing machine per axis, enforced by deployment rather than review.

        Asserted by scanning the source, because the rule is about *absence*: a reviewer
        cannot see the `create` action that is not there, and the day it is added by
        analogy with the import task is the day a rollback can create.
        """
        source = (Path(_TEMPLATES_ROOT) / "workers/rollback_task/handler.py").read_text()
        assert '"create"' not in source
        assert ".create(" not in source
        assert "create_status=" not in source


class TestTheRemovalAddressesThePartitionTheCreateRecorded:
    """A removal aimed at the wrong partition, and the gap that let a `NameError` ship.

    A destination with more than one partition (`entity-views`, the only one today)
    takes a scope selector, and a removal aimed at the wrong partition **archives the
    platform default that every tenant on the deployment resolves** — so a tenant
    undoing their own import would remove everybody's Default Entity Page.

    The create phase records the authored body's own scope on the resource row as
    `destination_scope`; this path reads it back through
    `domain.import_state.recorded_destination_scope` and hands it to
    `destinations.delete`. Nothing asserted that hand-off, which is why the reader was
    referenced by a name that had never been defined (`_scope_for`) and every
    entity-views rollback would have raised `NameError` at runtime while the suite
    stayed green.
    """

    @staticmethod
    def _entity_view_plan():
        return {
            "resources": [
                {
                    "resource_logical_id": "view",
                    "kind": "entity-view",
                    "destination": "entity-views",
                    "source_resource_id": "res-view",
                    "resolved_version": "1.0.0",
                    "level": 0,
                    "depends_on": [],
                }
            ],
            "levels": [["view"]],
        }

    def _rollback_one(self, env, recorded_scope):
        """Land one entity-view resource with `recorded_scope`, then roll it back."""
        job = _create_job(env, plan_doc=self._entity_view_plan(), landed=(("view", "person"),))
        if recorded_scope is not None:
            env["repo"].set_resource_state(
                tenant_id=TENANT,
                job_id=job.job_id,
                resource_logical_id="view",
                destination_scope=recorded_scope,
            )
        _invoke(env, "delete", job, resource_logical_id="view")
        deletes = env["destinations"].deletes
        assert deletes, "the delete was never issued"
        return deletes[-1]

    def test_a_platform_scope_import_removes_from_the_platform_partition(self, task_env):
        assert self._rollback_one(task_env, "platform")["scope"] == "platform"

    def test_a_TENANT_scope_import_does_NOT_touch_the_platform_partition(self, task_env):
        """The finding, stated as the row that would have caught it.

        Before the fix the selector was a constant `?scope=platform` baked into the
        destination's `delete_path`, so this rollback archived the platform default.
        """
        call = self._rollback_one(task_env, "tenant")
        assert call["scope"] == "tenant"
        assert call["scope"] != "platform"

    def test_an_unrecorded_scope_falls_back_to_the_callers_own_partition(self, task_env):
        """`None` — every single-partition destination, and any row written before the
        axis existed. The routes default to the caller's own tenant, which is the safe
        direction: it can never reach the reserved partition by accident.
        """
        assert self._rollback_one(task_env, None)["scope"] is None


# ---------------------------------------------------------------------------
# The installation record follows the rollback (found on a dev account)
# ---------------------------------------------------------------------------


class TestRollbackReleasesTheInstallation:
    """A rolled-back install leaves no installation behind and no consumer on what it removed.

    Found on a live deploy: rolling back a partially failed package install deleted the
    prompt it created, but the installation stayed ``partial`` still listing that prompt,
    and the prompt's marker kept the installation as its consumer.
    """

    INSTALLATION = "package:pkg-1"

    def _shared_job(self, env, *, others=(), prompt_kind=None):
        from templates.domain.installations import ConsumerRecord, Installation
        from templates.infra.installation_effects import land_created, take_leases
        from templates.infra.installations_repository import InstallationsRepository

        plan = _plan_doc()
        plan["installation"] = self.INSTALLATION
        for row in plan["resources"]:
            row["action"] = "create"
            row["resource_key"] = f"{row['destination']}:{row['source_resource_id']}"
            row["pinned_version"] = "1.0.0"
            if prompt_kind and row["resource_logical_id"] == "prompt":
                row["kind"] = prompt_kind
        job = _create_job(env, plan_doc=plan)
        installations = InstallationsRepository(IMPORTS_TABLE)
        # The import task's own writes: lease, land, then the finalize fold.
        take_leases(installations, tenant_id=TENANT, job_id=job.job_id, plan_doc=plan)
        for logical_id, runtime_id in (("app", "rt-app"), ("prompt", "rt-prompt")):
            land_created(
                installations,
                job,
                logical_id,
                runtime_resource_id=runtime_id,
                destination_scope=None,
            )
        installations.put_installation(
            TENANT,
            Installation(
                plane="package",
                entry_id="pkg-1",
                version="1.0.0",
                state="partial",
                resources={r["resource_logical_id"]: r["resource_key"] for r in plan["resources"]},
            ),
        )
        for other in others:
            installations.adopt(
                TENANT,
                resource_key="prompts:res-prompt",
                installation=other,
                consumer=ConsumerRecord(
                    logical_id="prompt", declared_range="^1.0.0", pinned_version="1.0.0"
                ),
                expected_version="1.0.0",
            )
        return job, installations

    def _rollback(self, env, job):
        for logical_id in ("prompt", "app"):
            _invoke(env, "delete", job, resource_logical_id=logical_id)
        return _invoke(env, "finalize", env["repo"].get_job(TENANT, job.job_id))

    def test_a_fully_rolled_back_install_leaves_no_installation(self, task_env):
        job, installations = self._shared_job(task_env)
        assert self._rollback(task_env, job)["state"] == JobState.ROLLED_BACK.value
        assert installations.get_installation(TENANT, "package", "pkg-1") is None
        assert installations.get_resource(TENANT, "prompts:res-prompt") is None
        assert installations.get_resource(TENANT, "pipelines:res-app") is None

    def test_a_resource_kept_because_it_was_changed_is_no_longer_consumed(self, task_env):
        job, installations = self._shared_job(task_env)
        _mark_modified(task_env, "prompts", "rt-prompt")
        self._rollback(task_env, job)
        assert _row(task_env, job, "prompt")["rollback_status"] == (
            RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value
        )
        record = installations.get_resource(TENANT, "prompts:res-prompt")
        assert record is not None
        assert record.state == "retained"
        assert self.INSTALLATION not in record.consumers
        assert installations.get_installation(TENANT, "package", "pkg-1") is None

    def test_a_resource_another_installation_adopted_keeps_that_consumer(self, task_env):
        job, installations = self._shared_job(task_env, others=("package:pkg-2",))
        self._rollback(task_env, job)
        assert _row(task_env, job, "prompt")["rollback_status"] == (
            RollbackStatus.RETAINED_SHARED.value
        )
        record = installations.get_resource(TENANT, "prompts:res-prompt")
        assert set(record.consumers) == {"package:pkg-2"}
        assert record.state == "live"
        assert [d["runtime_resource_id"] for d in task_env["destinations"].deletes] == ["rt-app"]

    def test_rolling_back_a_schema_create_leaves_an_archived_marker(self, task_env):
        """Same identity-retention rule as uninstall's `release_resource`: a schema's
        delete only deprecates version 1, so the block keeps its namespace held. Rolling
        back its create must not forget that, or a later reinstall previews clean and
        collides with the still-claimed namespace at the destination.
        """
        job, installations = self._shared_job(task_env, prompt_kind="schema")
        self._rollback(task_env, job)
        record = installations.get_resource(TENANT, "prompts:res-prompt")
        assert record is not None
        assert record.state == "removed"
        assert record.consumers == {}
