"""A provisioning run as the record and the realtime frame describe it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from connectors.domain import lifecycle_events
from connectors.domain import provisioning as run
from connectors.infra.connector_plans import (
    POLL_PLAN,
    QUEUE_PLAN,
    PlanRun,
    counted_steps,
    run_plan,
    step_hook,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
KEYS = run.step_keys_for(
    [
        "worker_function_queues",
        "poll_worker_role",
        "poll_worker_function",
        "worker_functions",
        "tick_schedule",
    ]
)


def _running(**fields) -> dict:
    return {
        "connector_id": "c1",
        "tenant_id": "t1",
        "status": "provisioning",
        "provisioning": run.block(
            state=run.RUNNING,
            step=3,
            total=9,
            step_key="poll_worker_role",
            started_at=NOW.isoformat(),
            updated_at=NOW.isoformat(),
            run_id="r1",
            claimed_at=NOW.isoformat(),
            step_keys=KEYS,
        ),
        **fields,
    }


class TestWire:
    def test_it_serves_camel_case_without_the_workers_lease(self) -> None:
        served = run.wire(_running())

        assert served == {
            "state": "running",
            "step": 3,
            "totalSteps": 9,
            "stepKey": "poll_worker_role",
            "stepKeys": KEYS,
            "startedAt": NOW.isoformat(),
            "updatedAt": NOW.isoformat(),
        }

    def test_an_error_is_served_only_once_failed(self) -> None:
        record = _running()
        record["provisioning"]["error"] = {"code": "X", "message": "m"}
        assert "error" not in run.wire(record)

        failed = {**record, "provisioning": {**record["provisioning"], "state": "failed"}}
        assert run.wire(failed)["error"] == {"code": "X", "message": "m"}

    def test_a_record_without_a_run_has_none(self) -> None:
        assert run.wire({"status": "active"}) is None

    def test_an_error_message_is_kept_short(self) -> None:
        stored = run.block(
            state=run.FAILED,
            step=1,
            total=4,
            step_key="record",
            started_at="a",
            updated_at="b",
            error={"code": "C", "message": "m" * 900},
        )
        assert len(stored["error"]["message"]) == 400


class TestFrame:
    def test_the_frame_carries_the_contract_fields_and_no_start_time(self) -> None:
        frame = run.frame("c1", "provisioning", _running()["provisioning"])

        assert frame == {
            "connectorId": "c1",
            "status": "provisioning",
            "state": "running",
            "step": 3,
            "totalSteps": 9,
            "stepKey": "poll_worker_role",
            "stepKeys": KEYS,
            "updatedAt": NOW.isoformat(),
        }

    def test_the_channel_is_the_tenants_connector_channel(self) -> None:
        assert run.tenant_channel("t1") == "connectors:tenant:t1"
        assert run.MESSAGE_TYPE == "connector.provisioning"


class TestSteps:
    def test_a_total_is_record_plus_the_plan_plus_three(self) -> None:
        assert run.total_steps(["a", "b"]) == 1 + 2 + 3

    def test_bookkeeping_steps_are_not_counted(self) -> None:
        keys = counted_steps(POLL_PLAN)
        assert keys == [
            "worker_function_queues",
            "poll_worker_role",
            "poll_worker_function",
            "worker_functions",
            "tick_schedule",
        ]
        assert "queue_shape_result" not in counted_steps(QUEUE_PLAN)
        assert run.total_steps(keys) == 9

    def test_run_plan_reports_each_building_step_before_it_runs(self) -> None:
        seen: list[str] = []
        ran: list[str] = []

        def first(_run):
            ran.append("first")
            assert seen == ["first"]

        def second(_run):
            ran.append("second")

        def poll_shape_result(_run):
            ran.append("poll_shape_result")

        plan_run = PlanRun(provisioner=None, spec=type("S", (), {"connector_id": "c1"})())
        with step_hook(seen.append):
            run_plan(plan_run, (first, second, poll_shape_result), failure_message="x")

        assert seen == ["first", "second"]
        assert ran == ["first", "second", "poll_shape_result"]

    def test_a_hook_that_raises_fails_the_run_and_rolls_back(self) -> None:
        class Prov:
            rolled_back = False

            def deprovision_connector(self, connector_id, created):
                self.rolled_back = True
                return []

            def _note_retained(self, exc, left):
                pass

        prov = Prov()
        plan_run = PlanRun(provisioner=prov, spec=type("S", (), {"connector_id": "c1"})())

        def boom(_key):
            raise RuntimeError("record gone")

        try:
            run_plan(plan_run, (lambda r: None,), failure_message="x", on_step=boom)
        except RuntimeError:
            pass
        assert prov.rolled_back


class TestStall:
    def test_a_run_with_no_update_for_fifteen_minutes_is_stalled(self) -> None:
        record = _running()
        assert not run.is_stalled(record, NOW + timedelta(minutes=14))
        assert run.is_stalled(record, NOW + timedelta(minutes=15))

    def test_a_finished_or_deleted_run_never_stalls(self) -> None:
        later = NOW + timedelta(hours=2)
        done = _running()
        done["provisioning"]["state"] = run.SUCCEEDED
        assert not run.is_stalled(done, later)
        assert not run.is_stalled({**_running(), "status": "deleted"}, later)
        assert not run.is_stalled({"status": "active"}, later)

    def test_a_seeded_connector_with_a_dead_run_stalls_too(self) -> None:
        record = _running(status="active")
        assert run.is_stalled(record, NOW + timedelta(minutes=20))

    def test_the_updates_fail_the_run_and_keep_where_it_stopped(self) -> None:
        updates = run.stalled_updates(_running(), NOW + timedelta(minutes=20))

        assert updates["status"] == "error"
        block = updates["provisioning"]
        assert (block["state"], block["step"], block["step_key"]) == (
            "failed",
            3,
            "poll_worker_role",
        )
        assert block["error"]["code"] == "PROVISIONING_STALLED"


class TestIntake:
    def test_a_provisioning_connector_accepts_nothing(self) -> None:
        assert lifecycle_events.ingest_state_of("provisioning") == "paused"
        detail = lifecycle_events.connector_event_detail(
            lifecycle_events.CREATED,
            {"connector_id": "c1", "tenant_id": "t1", "status": "provisioning"},
            performed_by="u",
        )
        assert detail["ingest_state"] == "paused"
        assert detail["status"] == "provisioning"

    def test_a_connector_whose_provisioning_failed_accepts_nothing(self) -> None:
        record = {"connector_id": "c1", "tenant_id": "t1", "status": "error"}
        assert lifecycle_events.ingest_state_of_record(record) == "paused"
        snapshot = lifecycle_events.storage_root_snapshot(record)
        assert snapshot["detail"]["ingest_state"] == "paused"

    def test_a_running_connector_in_error_keeps_ingesting(self) -> None:
        record = {"status": "error", "lambda_function_name": "fn"}
        assert lifecycle_events.ingest_state_of_record(record) == "enabled"


class TestStepKeys:
    def test_they_name_every_step_in_order_and_match_the_total(self) -> None:
        plan = counted_steps(POLL_PLAN)
        keys = run.step_keys_for(plan)

        assert keys[0] == "record"
        assert keys[-3:] == ["register", "connectivity", "finish"]
        assert keys[1:-3] == plan
        assert len(keys) == run.total_steps(plan) == 9

    def test_the_initial_block_carries_them_and_the_step_key_indexes_them(self) -> None:
        keys = run.step_keys_for(counted_steps(QUEUE_PLAN))
        stored = run.initial_block(len(keys), NOW, run_id="r1", step_keys=keys)

        served = run.wire({"provisioning": stored})
        assert served["stepKeys"] == keys
        assert len(served["stepKeys"]) == served["totalSteps"] == 14
        assert served["stepKeys"][served["step"] - 1] == served["stepKey"]

    def test_the_frame_carries_them_and_stays_small(self) -> None:
        keys = run.step_keys_for(counted_steps(QUEUE_PLAN))
        stored = run.initial_block(len(keys), NOW, run_id="r1", step_keys=keys)

        frame = run.frame("c1", "provisioning", stored)

        assert frame["stepKeys"] == keys
        assert len(keys) < 20 and len(str(frame)) < 600

    def test_a_stalled_run_keeps_them(self) -> None:
        updates = run.stalled_updates(_running(), NOW + timedelta(minutes=20))
        assert updates["provisioning"]["step_keys"] == KEYS

    def test_a_record_written_before_them_serves_an_empty_list(self) -> None:
        record = _running()
        del record["provisioning"]["step_keys"]
        assert run.wire(record)["stepKeys"] == []
