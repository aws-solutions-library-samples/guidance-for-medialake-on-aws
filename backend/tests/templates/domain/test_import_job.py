"""Tests for the import job item model."""

from __future__ import annotations

from templates.domain.import_job import (
    IMPORT_CONTROL_SK,
    IMPORT_JOB_SK_PREFIX,
    ImportJob,
    RunParameters,
    job_sk,
)
from templates.domain.import_state import ActiveAction, JobState


class TestKeys:
    def test_the_job_sort_key_is_prefixed(self):
        assert job_sk("abc") == "IMPORTJOB#abc"
        assert job_sk("abc").startswith(IMPORT_JOB_SK_PREFIX)

    def test_the_control_item_shares_the_partition_but_not_the_prefix(self):
        # Both live under TENANT#{t}; only the prefix separates a job from the
        # counter, which is what lets `begins_with IMPORTJOB#` exclude it.
        assert not IMPORT_CONTROL_SK.startswith(IMPORT_JOB_SK_PREFIX)


class TestDefaults:
    def test_a_new_job_is_pending_unlocked_and_unexpiring(self):
        job = ImportJob(job_id="j-1")
        assert job.state == JobState.PENDING.value
        assert job.active_action == ActiveAction.NONE.value
        assert job.in_flight_tasks == 0
        assert job.version == 1
        assert job.ttl is None

    def test_run_parameters_default_to_empty_rather_than_absent(self):
        # The field must exist from the first write so bindings resolution fills `bindings` in
        # rather than adding the key to live jobs.
        job = ImportJob(job_id="j-1")
        assert job.run_parameters.bindings == {}
        assert job.run_parameters.plan == {}


class TestDerivedFlags:
    def test_a_non_terminal_job_is_neither_terminal_nor_settled(self):
        job = ImportJob(job_id="j-1", state=JobState.IN_PROGRESS.value)
        assert job.terminal is False
        assert job.settled is False

    def test_awaiting_bindings_is_not_terminal(self):
        job = ImportJob(job_id="j-1", state=JobState.AWAITING_BINDINGS.value)
        assert job.terminal is False

    def test_terminal_with_nothing_in_flight_is_settled(self):
        job = ImportJob(job_id="j-1", state=JobState.COMPLETED.value, in_flight_tasks=0)
        assert job.settled is True

    def test_terminal_with_a_task_in_flight_is_not_settled(self):
        # The whole point: a poll landing between a cancel transition and an
        # in-flight create write would otherwise render "stopped clean" over a live
        # tenant resource.
        job = ImportJob(job_id="j-1", state=JobState.CANCELLED.value, in_flight_tasks=1)
        assert job.terminal is True
        assert job.settled is False

    def test_settled_is_computed_not_settable(self):
        # A stored `settled` could be written while a task was still in flight,
        # which is exactly the window it exists to describe.
        job = ImportJob.model_validate(
            {"job_id": "j-1", "state": "cancelled", "in_flight_tasks": 2, "settled": True}
        )
        assert job.settled is False


class TestApiResponse:
    def test_the_task_token_is_stripped(self):
        job = ImportJob(job_id="j-1", task_token="tok")
        payload = job.to_api_response()
        assert "task_token" not in payload
        assert "tok" not in str(payload)

    def test_the_derived_flags_are_included_for_the_client(self):
        # The frontend polls until `settled`, so it has to be on the wire even
        # though it is never on the item.
        payload = ImportJob(job_id="j-1", state="completed").to_api_response()
        assert payload["settled"] is True
        assert payload["terminal"] is True

    def test_run_parameters_serialize_with_variable_names_verbatim(self):
        job = ImportJob(
            job_id="j-1",
            run_parameters=RunParameters(variables={"slack_channel_id_2": "C1"}),
        )
        assert list(job.to_api_response()["run_parameters"]["variables"]) == ["slack_channel_id_2"]

    def test_the_execution_arn_is_present_but_is_only_a_cancel_handle(self):
        # Persisted deliberately; the design forbids any read path calling Step Functions
        # with it. Asserted here so its presence reads as intentional.
        job = ImportJob(job_id="j-1", active_execution_arn="arn:aws:states:::execution:a:b")
        assert job.to_api_response()["active_execution_arn"].endswith(":b")
