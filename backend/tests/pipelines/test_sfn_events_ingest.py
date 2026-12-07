"""Tests for SFN CloudWatch-Logs → step lifecycle ingest."""

from __future__ import annotations

import base64
import gzip
import json

import pytest
from domain.models import (
    NodeStatus,
    should_advance_lifecycle,
)

from shared_utilities.resource_naming import (
    build_sfn_log_group_name,
    parse_sfn_log_group_name,
)

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False

EXECUTIONS_TABLE = "test-executions"
TENANT = "tenant-a"
EXEC = "run-1"
PIPELINE_ID = "pipe-0001"
RESOURCE_PREFIX = "ml2"
ENVIRONMENT = "dev"


# ---------------------------------------------------------------------------
# Advance-guard truth table
# ---------------------------------------------------------------------------


class TestAdvanceGuard:
    def test_fresh_row_always_advances(self) -> None:
        assert should_advance_lifecycle(None, None, 0, NodeStatus.RUNNING) is True

    def test_higher_rank_same_epoch_advances(self) -> None:
        assert should_advance_lifecycle(0, NodeStatus.RUNNING, 0, NodeStatus.SUCCEEDED) is True

    def test_lower_rank_same_epoch_rejected(self) -> None:
        assert should_advance_lifecycle(0, NodeStatus.SUCCEEDED, 0, NodeStatus.RUNNING) is False

    def test_equal_state_rejected(self) -> None:
        assert should_advance_lifecycle(0, NodeStatus.RUNNING, 0, NodeStatus.RUNNING) is False

    def test_stale_epoch_rejected(self) -> None:
        assert should_advance_lifecycle(2, NodeStatus.RUNNING, 1, NodeStatus.SUCCEEDED) is False

    def test_new_epoch_resets_even_from_terminal(self) -> None:
        # Resume redrive: a newer epoch re-opens a terminal step back to running.
        assert should_advance_lifecycle(1, NodeStatus.SUCCEEDED, 2, NodeStatus.RUNNING) is True


# ---------------------------------------------------------------------------
# History-message parsing
# ---------------------------------------------------------------------------


class TestParseHistoryMessage:
    def test_task_succeeded(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        msg = json.dumps(
            {
                "type": "TaskSucceeded",
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "stateExitedEventDetails": {"name": "transcode"},
            }
        )
        parsed = parse_history_message(msg)
        assert parsed == {
            "execution_id": EXEC,
            "step_name": "transcode",
            "status": NodeStatus.SUCCEEDED,
            # Redrive epoch is now read from the entry (absent here => first run)
            # rather than assumed downstream, so it rides the parsed result.
            "epoch": 0,
            # Raw SFN history type — the canonical-event family derives from
            # the transition kind.
            "history_type": "TaskSucceeded",
        }

    def test_task_failed_carries_error(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        msg = json.dumps(
            {
                "type": "TaskFailed",
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "taskFailedEventDetails": {
                    "name": "transcode",
                    "error": "States.Timeout",
                    "cause": "task exceeded 900s",
                },
            }
        )
        parsed = parse_history_message(msg)
        assert parsed["status"] == NodeStatus.FAILED
        assert parsed["error_type"] == "States.Timeout"
        assert parsed["error_message"] == "task exceeded 900s"

    def test_noise_events_ignored(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        assert parse_history_message(json.dumps({"type": "ExecutionStarted"})) is None
        assert parse_history_message("not json") is None
        # Load-bearing type but no resolvable state name → skip.
        assert parse_history_message(json.dumps({"type": "TaskSucceeded"})) is None

    def test_parallel_container_closes_on_exit(self) -> None:
        """ParallelStateExited closes a wave/parallel container as SUCCEEDED.

        SFN's CWL delivery does not reliably include ParallelStateSucceeded, so
        the Exited event is the load-bearing closure — without it Wave_N rows
        are stuck RUNNING forever (the bug this pins).
        """
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        entered = parse_history_message(
            json.dumps(
                {
                    "type": "ParallelStateEntered",
                    "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                    "stateEnteredEventDetails": {"name": "Wave_1"},
                }
            )
        )
        assert entered is not None
        assert entered["status"] == NodeStatus.RUNNING

        exited = parse_history_message(
            json.dumps(
                {
                    "type": "ParallelStateExited",
                    "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                    "stateExitedEventDetails": {"name": "Wave_1"},
                }
            )
        )
        assert exited == {
            "execution_id": EXEC,
            "step_name": "Wave_1",
            "status": NodeStatus.SUCCEEDED,
            "epoch": 0,
            "history_type": "ParallelStateExited",
        }

    def test_map_container_closes_on_exit(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        exited = parse_history_message(
            json.dumps(
                {
                    "type": "MapStateExited",
                    "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                    "stateExitedEventDetails": {"name": "fan_out"},
                }
            )
        )
        assert exited is not None
        assert exited["status"] == NodeStatus.SUCCEEDED


# ---------------------------------------------------------------------------
# Guarded repo write + end-to-end handler (moto)
# ---------------------------------------------------------------------------


def _create_executions_table() -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXECUTIONS_TABLE,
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


def _cwl_envelope(
    messages: list[dict],
    tenant_id: str = TENANT,
    pipeline_id: str = PIPELINE_ID,
    log_group: str | None = None,
) -> dict:
    """Build a realistic awslogs base64+gzip subscription envelope.

    Shaped exactly as CloudWatch Logs delivers it: the tenant appears ONLY in
    the envelope's ``logGroup``, never on an individual log event. Building the
    group name through the production helper is deliberate — a test that
    hand-wrote the path would keep passing if the writer's naming changed.
    """
    group = (
        log_group
        if log_group is not None
        else build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, tenant_id, pipeline_id)
    )
    log_events = [
        {"id": str(i), "timestamp": 0, "message": json.dumps(m)} for i, m in enumerate(messages)
    ]
    payload = json.dumps(
        {
            "messageType": "DATA_MESSAGE",
            "owner": "123456789012",
            "logGroup": group,
            "logStream": f"states/{EXEC}/attempt-0",
            "subscriptionFilters": ["step-lifecycle-ingest"],
            "logEvents": log_events,
        }
    ).encode()
    return {"awslogs": {"data": base64.b64encode(gzip.compress(payload)).decode()}}


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestGuardedRepoWrite:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_advance_then_reject_stale(self) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            # running → succeeded (advances), then a stale running (rejected).
            assert repo.advance_step_lifecycle(TENANT, EXEC, "s1", 0, status=NodeStatus.RUNNING)
            assert repo.advance_step_lifecycle(TENANT, EXEC, "s1", 0, status=NodeStatus.SUCCEEDED)
            # Out-of-order duplicate 'running' must not regress.
            assert not repo.advance_step_lifecycle(TENANT, EXEC, "s1", 0, status=NodeStatus.RUNNING)

            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.status == NodeStatus.SUCCEEDED

    def test_lifecycle_attrs_persisted(self) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.FAILED,
                lifecycle_attrs={"error_type": "E", "error_message": "boom"},
            )
            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.status == NodeStatus.FAILED
            assert step.error_type == "E"
            assert step.error_message == "boom"

    def test_handler_ingests_cwl_batch(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.sfn_events_ingest.handler as h

            monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_repo", None)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())

            event = _cwl_envelope(
                [
                    {
                        "type": "TaskStateEntered",
                        "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                        "stateEnteredEventDetails": {"name": "s1"},
                    },
                    {
                        "type": "TaskSucceeded",
                        "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                        "stateExitedEventDetails": {"name": "s1"},
                    },
                ]
            )
            result = h.ingest_batch(event)
            assert result["applied"] == 2

            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.status == NodeStatus.SUCCEEDED


# ---------------------------------------------------------------------------
# Tenant resolution from the log-group name
# ---------------------------------------------------------------------------
# A CloudWatch Logs subscription payload identifies its source only by
# ``logGroup``; log events carry no tenant. Every execution-row read is
# tenant-partitioned and there is no tenant-free execution index, so the log
# group name IS the tenant channel. These tests pin that contract from both
# ends — if the writer's naming and the reader's parse ever diverge, the ingest
# silently drops every event, which is exactly the failure mode that made this
# worker dead code before it was wired.


class TestLogGroupTenantChannel:
    def test_round_trips_tenant_and_pipeline(self) -> None:
        group = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, TENANT, PIPELINE_ID)
        assert parse_sfn_log_group_name(group) == (TENANT, PIPELINE_ID)

    def test_group_is_unique_per_pipeline(self) -> None:
        """Two pipelines in one tenant must not share a log group.

        Retention, subscription and teardown are all per-group operations, so a
        shared group would make deleting one pipeline destroy another's history.
        """
        a = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, TENANT, "pipe-a")
        b = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, TENANT, "pipe-b")
        assert a != b

    def test_group_is_unique_per_tenant(self) -> None:
        a = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, "tenant-a", PIPELINE_ID)
        b = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, "tenant-b", PIPELINE_ID)
        assert a != b
        assert parse_sfn_log_group_name(a)[0] == "tenant-a"
        assert parse_sfn_log_group_name(b)[0] == "tenant-b"

    def test_lives_under_the_vended_root_the_cleanup_sweeps(self) -> None:
        group = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, TENANT, PIPELINE_ID)
        assert group.startswith("/aws/vendedlogs/states/")
        assert group.startswith(f"/aws/vendedlogs/states/{RESOURCE_PREFIX}-{ENVIRONMENT}-pipe/")

    def test_parse_is_positionless(self) -> None:
        """A longer prefix/environment must not shift which segment is the tenant."""
        group = build_sfn_log_group_name("much-longer-prefix", "staging-eu", TENANT, PIPELINE_ID)
        assert parse_sfn_log_group_name(group) == (TENANT, PIPELINE_ID)

    def test_slashes_in_ids_cannot_forge_a_path_level(self) -> None:
        group = build_sfn_log_group_name(
            RESOURCE_PREFIX, ENVIRONMENT, "evil/pipeline/other", PIPELINE_ID
        )
        tenant, pipeline = parse_sfn_log_group_name(group)
        assert "/" not in tenant
        assert pipeline == PIPELINE_ID

    def test_stays_within_the_cloudwatch_length_limit(self) -> None:
        group = build_sfn_log_group_name(RESOURCE_PREFIX, ENVIRONMENT, "t" * 200, "p" * 400)
        assert len(group) <= 512
        # The tenant must survive intact — it is what resolves the partition.
        assert parse_sfn_log_group_name(group)[0] == "t" * 200

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "/aws/lambda/ml2-dev-pipe-abc",
            "/aws/vendedlogs/states/ml2-dev-pipe/tenant",
            "/aws/vendedlogs/states/ml2-dev-pipe/nope/t1/pipeline/p1",
        ],
    )
    def test_foreign_group_resolves_to_nothing(self, name: str) -> None:
        assert parse_sfn_log_group_name(name) == ("", "")


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestBatchTenantScoping:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def _wire(self, monkeypatch):
        import pipelines.workers.sfn_events_ingest.handler as h

        monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
        monkeypatch.setattr(h, "_repo", None)
        monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
        return h

    @staticmethod
    def _entered(step: str) -> dict:
        return {
            "type": "TaskStateEntered",
            "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
            "stateEnteredEventDetails": {"name": step},
        }

    def test_writes_land_in_the_log_groups_tenant(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            h = self._wire(monkeypatch)

            result = h.ingest_batch(_cwl_envelope([self._entered("s1")], tenant_id="tenant-z"))

            assert result["applied"] == 1
            assert self._repo().get_step_execution("tenant-z", EXEC, "s1", 0) is not None
            # And nothing was written under a different tenant.
            assert self._repo().get_step_execution(TENANT, EXEC, "s1", 0) is None

    def test_unresolvable_group_skips_the_batch_without_guessing(self, monkeypatch) -> None:
        """An unknown log group must skip, not fall back to some default tenant.

        Guessing a partition here would write one tenant's step lifecycle into
        another's records.
        """
        with mock_aws():
            _create_executions_table()
            h = self._wire(monkeypatch)

            result = h.ingest_batch(
                _cwl_envelope([self._entered("s1")], log_group="/aws/lambda/unrelated")
            )

            assert result == {"applied": 0, "skipped": 1}

    def test_log_event_cannot_override_the_group_tenant(self, monkeypatch) -> None:
        """A tenant_id smuggled onto a log event must be ignored.

        Log-event bodies are attacker-influenced (a node can log arbitrary
        text); only the delivery envelope is trustworthy.
        """
        with mock_aws():
            _create_executions_table()
            h = self._wire(monkeypatch)
            event = _cwl_envelope([self._entered("s1")], tenant_id="tenant-real")
            raw = json.loads(gzip.decompress(base64.b64decode(event["awslogs"]["data"])))
            raw["logEvents"][0]["tenant_id"] = "tenant-attacker"
            event = {
                "awslogs": {
                    "data": base64.b64encode(gzip.compress(json.dumps(raw).encode())).decode()
                }
            }

            h.ingest_batch(event)

            assert self._repo().get_step_execution("tenant-real", EXEC, "s1", 0) is not None
            assert self._repo().get_step_execution("tenant-attacker", EXEC, "s1", 0) is None

    def test_decode_exposes_the_group_not_just_the_events(self) -> None:
        import pipelines.workers.sfn_events_ingest.handler as h

        payload = h.decode_cwl_payload(_cwl_envelope([self._entered("s1")]))
        assert payload["logGroup"].endswith(f"/pipeline/{PIPELINE_ID}")
        assert len(payload["logEvents"]) == 1


# ---------------------------------------------------------------------------
# The REAL CloudWatch Logs wire shape
# ---------------------------------------------------------------------------
# Step Functions publishes history in two different shapes:
#
#   GetExecutionHistory (API) : camelCase, type-specific detail keys such as
#                               `taskStateEnteredEventDetails`
#   Vended CloudWatch Logs    : a FLAT `details` key, snake_case siblings
#                               (`execution_arn`, `redrive_count`)
#
# A subscription filter delivers the second shape, and that is the ONLY shape
# this consumer ever sees in production. The original `_find_detail` recognised
# only the first, so in the deployed environment every event resolved to an empty
# detail, `step_name` was never found and the whole batch was silently discarded
# (`applied: 0`) while the Lambda logged success and raised nothing.
#
# The messages below are verbatim captures from a real execution on a deployed
# environment (pipeline c8941141, image pipeline). Keeping them byte-faithful is
# the point: a hand-idealised fixture is exactly what let this through.


def _real_cwl_message(**overrides) -> dict:
    """A verbatim vended-log history entry, with optional field overrides."""
    msg = {
        "details": {"name": "image_proxy"},
        "redrive_count": "0",
        "id": "23",
        "type": "TaskStateExited",
        "previous_event_id": "22",
        "event_timestamp": "1785303626946",
        "execution_arn": (
            f"arn:aws:states:us-east-1:123456789012:execution:ml2-dev-pipeline-{PIPELINE_ID}:{EXEC}"
        ),
    }
    msg.update(overrides)
    return msg


class TestRealVendedLogShape:
    def test_flat_details_key_yields_the_step_name(self) -> None:
        """The regression, in one assertion."""
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(json.dumps(_real_cwl_message()))
        assert parsed is not None, "real vended-log entry must not be discarded"
        assert parsed["step_name"] == "image_proxy"
        assert parsed["status"] == NodeStatus.SUCCEEDED
        assert parsed["execution_id"] == EXEC

    def test_task_state_entered_is_running(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(json.dumps(_real_cwl_message(type="TaskStateEntered")))
        assert parsed["status"] == NodeStatus.RUNNING
        assert parsed["step_name"] == "image_proxy"

    def test_task_failed_carries_error_from_flat_details(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(
            json.dumps(
                _real_cwl_message(
                    type="TaskFailed",
                    details={"name": "image_proxy", "error": "Boom", "cause": "stack"},
                )
            )
        )
        assert parsed["status"] == NodeStatus.FAILED
        assert parsed["error_type"] == "Boom"
        assert parsed["error_message"] == "stack"

    def test_detail_object_without_a_name_is_skipped(self) -> None:
        """`TaskSucceeded` carries a resource descriptor, not a state name.

        Real capture: ``{"resource": "invoke", "resourceType": "lambda"}``. There
        is no step to join on, so it must be discarded rather than guessed at —
        the state name arrives on the paired ``TaskStateExited``.
        """
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        assert (
            parse_history_message(
                json.dumps(
                    _real_cwl_message(
                        type="TaskSucceeded",
                        details={"resource": "invoke", "resourceType": "lambda"},
                    )
                )
            )
            is None
        )

    def test_empty_detail_object_is_skipped(self) -> None:
        """Real capture: ``ParallelStateSucceeded`` arrives with ``details: {}``."""
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        assert (
            parse_history_message(
                json.dumps(_real_cwl_message(type="ParallelStateSucceeded", details={}))
            )
            is None
        )

    def test_api_shape_still_parses(self) -> None:
        """The `*EventDetails` fallback must survive, for API-sourced entries."""
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        entry = _real_cwl_message()
        del entry["details"]
        entry["stateExitedEventDetails"] = {"name": "from_api"}
        parsed = parse_history_message(json.dumps(entry))
        assert parsed["step_name"] == "from_api"


class TestRedriveEpochFromWire:
    """The vended shape carries redrive_count, so the epoch need not be assumed."""

    def test_epoch_defaults_to_zero(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        assert parse_history_message(json.dumps(_real_cwl_message()))["epoch"] == 0

    def test_string_redrive_count_is_honoured(self) -> None:
        """It arrives as a STRING ("0"/"2"), not an int."""
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        assert parse_history_message(json.dumps(_real_cwl_message(redrive_count="2")))["epoch"] == 2

    @pytest.mark.parametrize("bad", ["", "abc", None, "-4", {}])
    def test_unparseable_redrive_count_falls_back_to_zero(self, bad) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        assert parse_history_message(json.dumps(_real_cwl_message(redrive_count=bad)))["epoch"] == 0

    def test_epoch_keys_the_row_and_is_not_a_lifecycle_attribute(self, monkeypatch) -> None:
        """`epoch` keys the row; leaking it into attrs would corrupt the record."""
        import pipelines.workers.sfn_events_ingest.handler as h

        captured: dict = {}

        class _Repo:
            def advance_step_lifecycle(self, tenant, exec_id, step, epoch, **kw):
                captured["epoch"] = epoch
                captured["attrs"] = kw.get("lifecycle_attrs", {})
                return True

        monkeypatch.setattr(h, "_get_execution_repository", lambda: _Repo())
        applied, _canonical = h._process_log_event(
            {"message": json.dumps(_real_cwl_message(redrive_count="3"))}, TENANT
        )

        assert applied is True
        assert captured["epoch"] == 3
        assert "epoch" not in captured["attrs"]


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestRealBatchAppliesWrites:
    """End-to-end over the real payload: the batch must actually apply."""

    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_a_real_batch_advances_the_step(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.sfn_events_ingest.handler as h

            monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_repo", None)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())

            result = h.ingest_batch(
                _cwl_envelope(
                    [
                        _real_cwl_message(type="TaskStateEntered"),
                        # No state name — must be skipped, not fatal.
                        _real_cwl_message(
                            type="TaskSucceeded",
                            details={"resource": "invoke", "resourceType": "lambda"},
                        ),
                        _real_cwl_message(type="TaskStateExited"),
                    ]
                )
            )

            # Two of the three carry a joinable state name.
            assert result["applied"] == 2, f"expected 2 writes, got {result}"
            step = self._repo().get_step_execution(TENANT, EXEC, "image_proxy", 0)
            assert step.status == NodeStatus.SUCCEEDED


class TestTimingRidesTheLifecycleWrite:
    """Timing must be carried by the transition that observes it.

    Found live: every node step row had startTime/endTime/durationMs = None even
    though the run had completed. The advance guard only permits an advance to a
    HIGHER-ranked status, so whichever writer reaches a status first owns the row.
    Once this consumer set SUCCEEDED, the later timing-bearing write from
    execution_event_processor was correctly rejected as a non-advance — and the
    timestamps were lost with it. Before per-step ingest was wired that processor
    was the only writer, so wiring this one without carrying timing silently
    emptied the whole step timeline.
    """

    def test_running_carries_start_time(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(json.dumps(_real_cwl_message(type="TaskStateEntered")))
        assert parsed["start_time"] == "2026-07-29T05:40:26.946Z"
        assert "end_time" not in parsed, "an opening transition must not set an end"

    def test_scheduled_also_opens_the_step(self) -> None:
        """TaskScheduled stands in for a lost Entered (the row keeps the first)."""
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(json.dumps(_real_cwl_message(type="TaskScheduled")))
        assert parsed["start_time"] == "2026-07-29T05:40:26.946Z"
        assert "end_time" not in parsed

    def test_terminal_carries_end_time(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(json.dumps(_real_cwl_message()))
        assert parsed["end_time"] == "2026-07-29T05:40:26.946Z"
        assert "start_time" not in parsed, "a closing transition must not set a start"

    def test_failure_also_closes_the_step(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(
            json.dumps(
                _real_cwl_message(
                    type="TaskFailed", details={"name": "image_proxy", "error": "Boom"}
                )
            )
        )
        assert parsed["end_time"], "a failed step still has an end time"

    @pytest.mark.parametrize("bad", ["", "not-a-number", None, "0", "-5"])
    def test_unusable_timestamp_omits_timing_rather_than_inventing_it(self, bad) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(json.dumps(_real_cwl_message(event_timestamp=bad)))
        assert parsed is not None
        assert "start_time" not in parsed
        assert "end_time" not in parsed

    def test_timing_reaches_the_repository_as_lifecycle_attrs(self, monkeypatch) -> None:
        """The write itself must carry it, not just the parse."""
        import pipelines.workers.sfn_events_ingest.handler as h

        captured: dict = {}

        class _Repo:
            def advance_step_lifecycle(self, tenant, exec_id, step, epoch, **kw):
                captured.update(kw.get("lifecycle_attrs", {}))
                return True

        monkeypatch.setattr(h, "_get_execution_repository", lambda: _Repo())
        h._process_log_event(
            {"message": json.dumps(_real_cwl_message(type="TaskStateEntered"))}, TENANT
        )
        assert captured.get("start_time") == "2026-07-29T05:40:26.946Z"


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestTimestampsSurviveOutOfOrderDelivery:
    """A late RUNNING must still record its start_time.

    Found live: 2 of 6 node steps had an end_time, no start_time and therefore no
    duration. Delivery is at-least-once and OUT OF ORDER, so a step's RUNNING
    event can arrive after its terminal event. The lifecycle write is a single
    conditional UpdateItem, so the late RUNNING was rejected by the monotonic
    guard together with the start_time it carried.

    Status monotonicity is not negotiable — but a timestamp is a fact about a
    moment, not a state, so dropping it loses information without preventing any
    regression.
    """

    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_late_running_backfills_start_time_without_reopening_the_step(self) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            # Terminal arrives FIRST (the real out-of-order case).
            assert repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.SUCCEEDED,
                lifecycle_attrs={"end_time": "2026-07-29T06:00:10.000Z"},
            )
            # The late RUNNING is correctly NOT an advance...
            assert not repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.RUNNING,
                lifecycle_attrs={"start_time": "2026-07-29T06:00:01.000Z"},
            )

            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            # ...yet its timestamp landed, and the status did not regress.
            assert step.status == NodeStatus.SUCCEEDED
            assert step.start_time == "2026-07-29T06:00:01.000Z"
            assert step.end_time == "2026-07-29T06:00:10.000Z"

    def test_first_observation_of_a_timestamp_wins(self) -> None:
        """A duplicate delivery must not move an already-recorded moment."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.RUNNING,
                lifecycle_attrs={"start_time": "2026-07-29T06:00:01.000Z"},
            )
            repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.SUCCEEDED,
                lifecycle_attrs={"start_time": "2026-07-29T06:00:09.999Z"},
            )

            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.start_time == "2026-07-29T06:00:01.000Z"

    def test_backfill_never_creates_a_row(self) -> None:
        """A rejected write for an unknown step must not conjure a step row."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            repo._backfill_step_timestamps(
                TENANT, EXEC, "never_ran", 0, {"start_time": "2026-07-29T06:00:01.000Z"}
            )
            assert repo.get_step_execution(TENANT, EXEC, "never_ran", 0) is None

    def test_status_still_cannot_regress(self) -> None:
        """The guard's actual job must be untouched by the backfill path."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            repo.advance_step_lifecycle(TENANT, EXEC, "s1", 0, status=NodeStatus.SUCCEEDED)
            assert not repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.RUNNING,
                lifecycle_attrs={"start_time": "2026-07-29T06:00:01.000Z"},
            )
            assert repo.get_step_execution(TENANT, EXEC, "s1", 0).status == NodeStatus.SUCCEEDED

    def test_non_timestamp_attrs_are_still_rank_gated(self) -> None:
        """Only timestamps are exempt; an error message must not leak backwards."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            repo.advance_step_lifecycle(TENANT, EXEC, "s1", 0, status=NodeStatus.SUCCEEDED)
            repo.advance_step_lifecycle(
                TENANT,
                EXEC,
                "s1",
                0,
                status=NodeStatus.RUNNING,
                lifecycle_attrs={"error_message": "should not appear"},
            )
            assert repo.get_step_execution(TENANT, EXEC, "s1", 0).error_message != (
                "should not appear"
            )


# ---------------------------------------------------------------------------
# Playback — source-event ordering evidence rides the lifecycle write
# ---------------------------------------------------------------------------
# The vended shape carries the SFN history event ``id`` / ``previous_event_id``
# on every entry. These identify the observation that advanced the row (the
# anchor for canonical-event execution_sequence), so they must be persisted by
# the SAME rank-guarded write as status — a rejected stale event must never
# relabel the row's ordering evidence.


class TestSourceEventOrderingEvidence:
    def _vended(self, ev_type: str, event_id: str, prev: str | None = None) -> str:
        entry: dict = {
            "type": ev_type,
            "id": event_id,
            "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
            "details": {"name": "s1"},
            "event_timestamp": "1754690592921",
            "redrive_count": "0",
        }
        if prev is not None:
            entry["previous_event_id"] = prev
        return json.dumps(entry)

    def test_parser_extracts_source_event_ids(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        parsed = parse_history_message(self._vended("TaskSucceeded", "27", prev="26"))
        assert parsed["source_event_id"] == "27"
        assert parsed["previous_source_event_id"] == "26"

    def test_parser_omits_absent_ids(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        msg = json.dumps(
            {
                "type": "TaskSucceeded",
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "details": {"name": "s1"},
            }
        )
        parsed = parse_history_message(msg)
        assert "source_event_id" not in parsed
        assert "previous_source_event_id" not in parsed

    def test_numeric_wire_ids_are_normalised_to_strings(self) -> None:
        from pipelines.workers.sfn_events_ingest.handler import parse_history_message

        msg = json.dumps(
            {
                "type": "TaskStateEntered",
                "id": 5,
                "previous_event_id": 4,
                "execution_arn": f"arn:aws:states:us-east-1:1:execution:sm:{EXEC}",
                "details": {"name": "s1"},
            }
        )
        parsed = parse_history_message(msg)
        assert parsed["source_event_id"] == "5"
        assert parsed["previous_source_event_id"] == "4"

    @pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
    def test_advancing_write_owns_the_row_ids(self, monkeypatch) -> None:
        """The terminal observation's ids end up on the row, not the entered's."""
        with mock_aws():
            _create_executions_table()
            from infra.repositories import ExecutionRepository

            import pipelines.workers.sfn_events_ingest.handler as h

            repo = ExecutionRepository(EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_repo", None)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: repo)

            event = _cwl_envelope(
                [
                    json.loads(self._vended("TaskStateEntered", "26", prev="25")),
                    json.loads(self._vended("TaskSucceeded", "27", prev="26")),
                ]
            )
            assert h.ingest_batch(event)["applied"] == 2

            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.status == NodeStatus.SUCCEEDED
            assert step.source_event_id == "27"
            assert step.previous_source_event_id == "26"

    @pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
    def test_rejected_stale_event_does_not_relabel_ids(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            from infra.repositories import ExecutionRepository

            import pipelines.workers.sfn_events_ingest.handler as h

            repo = ExecutionRepository(EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_repo", None)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: repo)

            # Terminal lands first; the late RUNNING (out-of-order delivery)
            # is rejected by the advance guard and must not touch the ids.
            h.ingest_batch(
                _cwl_envelope([json.loads(self._vended("TaskSucceeded", "27", prev="26"))])
            )
            h.ingest_batch(
                _cwl_envelope([json.loads(self._vended("TaskStateEntered", "26", prev="25"))])
            )

            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.status == NodeStatus.SUCCEEDED
            assert step.source_event_id == "27"
            assert step.previous_source_event_id == "26"
