"""Tests for node-middleware NodeRun* → step I/O ingest."""

from __future__ import annotations

import json

import pytest
from domain.models import NodeStatus

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False

EXECUTIONS_TABLE = "test-executions"
TENANT = "tenant-a"
EXEC = "run-1"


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


def _node_run_record(**detail) -> dict:
    body = {
        "detail-type": detail.pop("_detail_type", "NodeRunSucceeded"),
        "source": "media-lake.pipelines",
        "detail": detail,
    }
    return {"body": json.dumps(body)}


class TestParseNodeRunEvent:
    def test_missing_identity_returns_none(self) -> None:
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        assert parse_node_run_event({"nodeRunId": "nr-1"}) is None

    def test_extracts_io_payload(self) -> None:
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        payload = parse_node_run_event(
            {
                "tenantId": TENANT,
                "pipelineRunId": EXEC,
                "stepName": "s1",
                "attempt": 2,
                "nodeRunId": "nr-1",
                "stepManifestUri": "s3://b/step-manifest.json",
            }
        )
        assert payload["tenant_id"] == TENANT
        assert payload["execution_id"] == EXEC
        assert payload["attempt"] == 2
        assert payload["step_manifest_uri"] == "s3://b/step-manifest.json"

    def test_extracts_middleware_snake_case_shape(self) -> None:
        """The node middleware's real contract shape (node-run-started.schema):
        snake_case identity including the SFN state name it reads from
        ``$$.State.Name``."""
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        payload = parse_node_run_event(
            {
                "tenant_id": TENANT,
                "pipeline_run_id": EXEC,
                "step_name": "s1",
                "node_run_id": "nr-9",
                "node_instance_id": "n_001",
                "node_version": "1.0.0",
                "attempt": 1,
            }
        )
        assert payload is not None
        assert payload["tenant_id"] == TENANT
        assert payload["execution_id"] == EXEC
        assert payload["node_run_id"] == "nr-9"
        assert payload["step_name"] == "s1"

    def test_step_name_absent_is_parseable_but_unjoinable(self) -> None:
        """A step-name-less event still yields a payload (pointer path only).

        It is a defect rather than a normal condition: without the state name
        the row cannot be located, so the step keeps no node identity or
        log/document coordinates.
        """
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        payload = parse_node_run_event(
            {"tenant_id": TENANT, "pipeline_run_id": EXEC, "node_run_id": "nr-9"}
        )
        assert payload is not None
        assert payload["step_name"] is None

    def test_extracts_observability_coordinates(self) -> None:
        """log/document coordinates ride the event in either casing."""
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        payload = parse_node_run_event(
            {
                "tenant_id": TENANT,
                "pipeline_run_id": EXEC,
                "step_name": "s1",
                "log_group": "/aws/lambda/pipe-node",
                "log_stream": "2026/07/28/[$LATEST]abc",
                "lambda_request_id": "req-1",
                "retry_count": 2,
                "document_uris": {
                    "output": "s3://b/nodes/n1/output.json",
                    "step_manifest": "s3://b/steps/n1/step-manifest.json",
                    "empty": "",
                },
                "artifacts": [
                    {
                        "name": "thumb.png",
                        "s3_uri": "s3://b/a/thumb.png",
                        "content_type": "image/png",
                        "size_bytes": 12,
                    },
                    "not-a-dict",
                ],
            }
        )
        assert payload["log_group"] == "/aws/lambda/pipe-node"
        assert payload["log_stream"] == "2026/07/28/[$LATEST]abc"
        assert payload["lambda_request_id"] == "req-1"
        assert payload["retry_count"] == 2
        # Empty values are dropped so a blank never masks a real URI.
        assert payload["document_uris"] == {
            "output": "s3://b/nodes/n1/output.json",
            "step_manifest": "s3://b/steps/n1/step-manifest.json",
        }
        # Non-dict artifact entries are discarded rather than crashing ingest.
        assert payload["artifacts"] == [
            {
                "name": "thumb.png",
                "s3_uri": "s3://b/a/thumb.png",
                "content_type": "image/png",
                "size_bytes": 12,
            }
        ]

    def test_camel_case_observability_coordinates(self) -> None:
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        payload = parse_node_run_event(
            {
                "tenantId": TENANT,
                "pipelineRunId": EXEC,
                "stepName": "s1",
                "logGroup": "/aws/lambda/x",
                "logStream": "stream",
                "lambdaRequestId": "req-2",
                "retryCount": 1,
                "documentUris": {"output": "s3://b/o.json"},
            }
        )
        assert payload["log_group"] == "/aws/lambda/x"
        assert payload["log_stream"] == "stream"
        assert payload["lambda_request_id"] == "req-2"
        assert payload["retry_count"] == 1
        assert payload["document_uris"] == {"output": "s3://b/o.json"}


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestStepIoIngest:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_writes_io_attributes(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            applied = h.process_records(
                [
                    _node_run_record(
                        tenantId=TENANT,
                        pipelineRunId=EXEC,
                        stepName="s1",
                        attempt=0,
                        nodeRunId="nr-1",
                        stepManifestUri="s3://b/m.json",
                    )
                ]
            )
            assert applied == 1
            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.node_run_id == "nr-1"
            assert step.step_manifest_uri == "s3://b/m.json"

    def test_persists_observability_coordinates(self, monkeypatch) -> None:
        """The step row becomes self-describing: it carries its own log group,
        stream and the documents the run wrote — so a per-step log or document
        query is a direct read rather than a manifest reverse-lookup."""
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            applied = h.process_records(
                [
                    _node_run_record(
                        tenant_id=TENANT,
                        pipeline_run_id=EXEC,
                        step_name="s1",
                        attempt=0,
                        node_run_id="nr-1",
                        node_instance_id="n_001",
                        log_group="/aws/lambda/pipe-node",
                        log_stream="2026/07/28/[$LATEST]abc",
                        lambda_request_id="req-1",
                        retry_count=1,
                        document_uris={
                            "output": "s3://b/nodes/n_001/output.json",
                            "config": "s3://b/nodes/n_001/resolved-config.json",
                        },
                        artifacts=[
                            {
                                "name": "thumb.png",
                                "role": "artifact",
                                "s3_uri": "s3://b/a/thumb.png",
                                "content_type": "image/png",
                                "size_bytes": 12,
                            }
                        ],
                    )
                ]
            )
            assert applied == 1
            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.log_group == "/aws/lambda/pipe-node"
            assert step.log_stream == "2026/07/28/[$LATEST]abc"
            assert step.lambda_request_id == "req-1"
            assert step.retry_count == 1
            assert step.document_uris == {
                "output": "s3://b/nodes/n_001/output.json",
                "config": "s3://b/nodes/n_001/resolved-config.json",
            }
            assert step.artifacts is not None
            assert step.artifacts[0]["content_type"] == "image/png"
            # DynamoDB returns numerics as Decimal — the reader normalises so
            # the API emits a JSON number, not a stringified Decimal.
            assert step.artifacts[0]["size_bytes"] == 12
            assert isinstance(step.artifacts[0]["size_bytes"], int)

    def test_started_coordinates_are_not_erased_by_completion(self, monkeypatch) -> None:
        """A NodeRunStarted knows the log location but no documents yet; the
        later completion must add documents without blanking anything, and
        neither event may erase the other's attributes."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            repo.write_step_io(TENANT, EXEC, "s1", 0, log_group="/aws/lambda/x", document_uris=None)
            repo.write_step_io(
                TENANT,
                EXEC,
                "s1",
                0,
                document_uris={"output": "s3://b/o.json"},
            )

            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.log_group == "/aws/lambda/x"
            assert step.document_uris == {"output": "s3://b/o.json"}

    def test_middleware_event_writes_node_run_pointer(self, monkeypatch) -> None:
        """A stepName-less middleware event still writes the NodeRun pointer
        (the trust boundary's join) — no step row is touched."""
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            applied = h.process_records(
                [
                    _node_run_record(
                        _detail_type="NodeRunStarted",
                        tenant_id=TENANT,
                        pipeline_run_id=EXEC,
                        node_run_id="nr-77",
                        node_instance_id="n_001",
                        node_version="1.0.0",
                    )
                ]
            )
            assert applied == 1
            assert self._repo().get_execution_id_for_node_run(TENANT, "nr-77") == EXEC

    def test_pointer_refuses_a_non_numeric_pipeline_version(self, monkeypatch) -> None:
        """The SDK envelope says ``pipelineVersion: "unknown"`` when the runtime was
        not told. That is not a version: the pointer records none, and the
        verifier falls back to the execution record (which does know). Found on
        a test deployment: ``int("unknown")`` turned every segment write into a 403."""
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            h.process_records(
                [
                    _node_run_record(
                        _detail_type="NodeRunStarted",
                        tenant_id=TENANT,
                        pipeline_run_id=EXEC,
                        node_run_id="nr-78",
                        node_instance_id="n_001",
                        node_version="3.0.0",
                        pipeline={
                            "pipelineVersion": "unknown",
                            "manifestDigest": "sha256:" + "b" * 64,
                        },
                    ),
                    _node_run_record(
                        _detail_type="NodeRunStarted",
                        tenant_id=TENANT,
                        pipeline_run_id=EXEC,
                        node_run_id="nr-79",
                        node_instance_id="n_002",
                        node_version="3.0.0",
                        pipeline={"pipelineVersion": "12"},
                    ),
                ]
            )
            repo = self._repo()
            assert repo.get_node_run_pointer(TENANT, "nr-78").get("pipeline_version") is None
            assert repo.get_node_run_pointer(TENANT, "nr-78")["manifest_digest"].startswith(
                "sha256:"
            )
            assert repo.get_node_run_pointer(TENANT, "nr-79")["pipeline_version"] == 12

    def test_disjoint_writers_do_not_clobber(self, monkeypatch) -> None:
        """The advance-guard guarantee: lifecycle and I/O writers
        converge on ONE row without erasing each other's attributes, in either
        arrival order."""
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            # I/O arrives first (status-absent row), then lifecycle.
            repo.write_step_io(
                TENANT, EXEC, "s1", 0, node_run_id="nr-1", step_manifest_uri="s3://b/m.json"
            )
            io_only = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert io_only.status == NodeStatus.PENDING  # tolerated status-absent
            assert io_only.step_manifest_uri == "s3://b/m.json"

            repo.advance_step_lifecycle(TENANT, EXEC, "s1", 0, status=NodeStatus.SUCCEEDED)

            merged = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            # Both writers' attributes survive on the single row.
            assert merged.status == NodeStatus.SUCCEEDED
            assert merged.node_run_id == "nr-1"
            assert merged.step_manifest_uri == "s3://b/m.json"

    def test_lifecycle_first_then_io(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()

            repo.advance_step_lifecycle(TENANT, EXEC, "s2", 0, status=NodeStatus.RUNNING)
            repo.write_step_io(TENANT, EXEC, "s2", 0, step_manifest_uri="s3://b/m2.json")

            merged = repo.get_step_execution(TENANT, EXEC, "s2", 0)
            assert merged.status == NodeStatus.RUNNING
            assert merged.step_manifest_uri == "s3://b/m2.json"

    def test_reused_completion_persists_flag_and_provenance(self, monkeypatch) -> None:
        """A reused-shaped NodeRunCompleted lands the
        reused flag + producing-run provenance on the step row, so the
        timeline API returns honest labeling."""
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            applied = h.process_records(
                [
                    _node_run_record(
                        _detail_type="NodeRunCompleted",
                        tenantId=TENANT,
                        pipelineRunId=EXEC,
                        stepName="s1",
                        attempt=0,
                        nodeRunId="nr-2",
                        stepManifestUri="s3://b/hist/step-manifest.json",
                        reused=True,
                        reused_from_execution_id="exec-0",
                        reused_from_step_manifest_uri="s3://b/hist/step-manifest.json",
                    )
                ]
            )
            assert applied == 1
            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.reused is True
            assert step.reused_from_execution_id == "exec-0"
            assert step.reused_from_step_manifest_uri == "s3://b/hist/step-manifest.json"

    def test_executed_completion_never_marks_reused(self, monkeypatch) -> None:
        """Reuse honesty in both directions: an executed completion must NOT
        flip the reused flag."""
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            h.process_records(
                [
                    _node_run_record(
                        tenantId=TENANT,
                        pipelineRunId=EXEC,
                        stepName="s1",
                        attempt=0,
                        nodeRunId="nr-1",
                        stepManifestUri="s3://b/m.json",
                    )
                ]
            )
            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.reused is False
            assert step.reused_from_execution_id is None

    def test_non_noderun_events_ignored(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            applied = h.process_records(
                [_node_run_record(_detail_type="SomethingElse", tenantId=TENANT)]
            )
            assert applied == 0


# ---------------------------------------------------------------------------
# Playback — exact middleware moments persisted onto the step row
# ---------------------------------------------------------------------------


class TestPlaybackTimestampPersistence:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_parse_extracts_middleware_moments_both_spellings(self) -> None:
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        snake = parse_node_run_event(
            {
                "tenant_id": TENANT,
                "pipeline_run_id": EXEC,
                "step_name": "s1",
                "step_effects_recorded_at": "2026-08-08T22:03:12.921Z",
                "reused_at": "2026-08-08T22:03:12.921Z",
            }
        )
        assert snake["step_effects_recorded_at"] == "2026-08-08T22:03:12.921Z"
        assert snake["reused_at"] == "2026-08-08T22:03:12.921Z"

        camel = parse_node_run_event(
            {
                "tenantId": TENANT,
                "pipelineRunId": EXEC,
                "stepName": "s1",
                "stepEffectsRecordedAt": "2026-08-08T22:03:12.921Z",
                "reusedAt": "2026-08-08T22:03:12.921Z",
            }
        )
        assert camel["step_effects_recorded_at"] == "2026-08-08T22:03:12.921Z"
        assert camel["reused_at"] == "2026-08-08T22:03:12.921Z"

    def test_moments_land_on_the_step_row_verbatim(self, monkeypatch) -> None:
        """The row carries the MIDDLEWARE's clock reading, not this consumer's."""
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            h.process_records(
                [
                    _node_run_record(
                        _detail_type="NodeRunCompleted",
                        tenantId=TENANT,
                        pipelineRunId=EXEC,
                        stepName="s1",
                        attempt=0,
                        nodeRunId="nr-9",
                        reused=True,
                        step_effects_recorded_at="2026-08-08T22:03:12.921Z",
                        reused_at="2026-08-08T22:03:12.921Z",
                    )
                ]
            )
            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.step_effects_recorded_at == "2026-08-08T22:03:12.921Z"
            assert step.reused_at == "2026-08-08T22:03:12.921Z"

    def test_absent_moments_are_not_fabricated(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            import pipelines.workers.step_io_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
            h.process_records(
                [
                    _node_run_record(
                        tenantId=TENANT,
                        pipelineRunId=EXEC,
                        stepName="s1",
                        attempt=0,
                        nodeRunId="nr-1",
                    )
                ]
            )
            step = self._repo().get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.step_effects_recorded_at is None
            assert step.reused_at is None


class TestStateWritesPersistence:
    """``NodeRunCompleted.state_writes`` lands on the step row (pipeline state)."""

    def test_parse_reads_both_spellings(self) -> None:
        from pipelines.workers.step_io_ingest.handler import parse_node_run_event

        writes = [{"scope": "pipeline", "name": "hour", "group": "g", "revision": 3}]
        snake = parse_node_run_event(
            {"tenant_id": TENANT, "pipeline_run_id": EXEC, "state_writes": writes}
        )
        camel = parse_node_run_event(
            {"tenantId": TENANT, "pipelineRunId": EXEC, "stateWrites": writes}
        )
        assert snake["state_writes"] == writes == camel["state_writes"]
        assert snake["state_writes_truncated"] is False

    def test_writes_land_on_the_step_row(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            from infra.repositories import ExecutionRepository

            import pipelines.workers.step_io_ingest.handler as h

            repo = ExecutionRepository(EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: repo)
            h.process_records(
                [
                    _node_run_record(
                        _detail_type="NodeRunCompleted",
                        tenant_id=TENANT,
                        pipeline_run_id=EXEC,
                        step_name="s1",
                        attempt=0,
                        node_run_id="nr-1",
                        state_writes=[
                            {
                                "scope": "pipeline",
                                "name": "hour",
                                "group": "01a1d51f5cab_9b7c045a44bd",
                                "revision": 4,
                                "size_bytes": 2048,
                                "overflow": False,
                            }
                        ],
                        state_writes_truncated=True,
                    )
                ]
            )
            step = repo.get_step_execution(TENANT, EXEC, "s1", 0)
            assert step.state_writes == [
                {
                    "scope": "pipeline",
                    "name": "hour",
                    "group": "01a1d51f5cab_9b7c045a44bd",
                    "revision": 4,
                    "size_bytes": 2048,
                    "overflow": False,
                }
            ]
            assert isinstance(step.state_writes[0]["revision"], int)
            assert step.state_writes_truncated is True
