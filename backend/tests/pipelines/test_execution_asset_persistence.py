"""Tests for subject-asset + secret-free trigger-input persistence."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from domain.models import mask_secrets


class TestMaskSecrets:
    def test_masks_secret_keys_recursively(self) -> None:
        payload = {
            "asset_id": "a-1",
            "api_key": "sk-live-123",
            "nested": {"password": "hunter2", "keep": "ok"},
            "list": [{"access_key": "AKIA..."}, {"safe": 1}],
        }
        masked = mask_secrets(payload)
        assert masked["asset_id"] == "a-1"
        assert masked["api_key"] == "***"
        assert masked["nested"]["password"] == "***"
        assert masked["nested"]["keep"] == "ok"
        assert masked["list"][0]["access_key"] == "***"
        assert masked["list"][1]["safe"] == 1

    def test_non_container_passthrough(self) -> None:
        assert mask_secrets("plain") == "plain"
        assert mask_secrets(42) == 42


class TestRepoRoundTrip:
    def test_asset_and_trigger_fields_round_trip(self) -> None:
        from domain.models import Execution, ExecutionStatus
        from infra.repositories import _execution_from_item, _execution_to_item

        execution = Execution(
            execution_id="e1",
            tenant_id="t1",
            pipeline_id="p1",
            pipeline_name="P",
            status=ExecutionStatus.RUNNING,
            environment_id="env-dev",
            input_subjects=[{"assetId": "a1", "representationId": "r1"}],
            involved_assets=["a1"],
            trigger_input={"context": {"asset_id": "a1"}},
        )
        item = _execution_to_item("t1", execution)
        assert item["input_subjects"][0]["assetId"] == "a1"
        assert item["involved_assets"] == ["a1"]
        assert item["environment_id"] == "env-dev"

        restored = _execution_from_item(item)
        assert restored.input_subjects == [{"assetId": "a1", "representationId": "r1"}]
        assert restored.involved_assets == ["a1"]
        assert restored.trigger_input == {"context": {"asset_id": "a1"}}

    def test_a_region_subject_is_decimalized_for_dynamodb(self) -> None:
        """DynamoDB rejects floats; a region subject carries fractional box coordinates."""
        from decimal import Decimal

        from domain.models import Execution, ExecutionStatus
        from infra.repositories import _execution_to_item

        execution = Execution(
            execution_id="e1",
            tenant_id="t1",
            pipeline_id="p1",
            pipeline_name="P",
            status=ExecutionStatus.RUNNING,
            input_subjects=[
                {
                    "kind": "asset_segment",
                    "assetId": "a1",
                    "extent": {
                        "kind": "region",
                        "box": {"x": 0.125, "y": 0.25, "width": 0.5, "height": 0.75},
                    },
                }
            ],
        )
        stored = _execution_to_item("t1", execution)["input_subjects"][0]
        assert stored["extent"]["box"] == {
            "x": Decimal("0.125"),
            "y": Decimal("0.25"),
            "width": Decimal("0.5"),
            "height": Decimal("0.75"),
        }

    def test_a_segment_subject_reads_back_as_json_numbers(self) -> None:
        """DynamoDB returns Decimal; the execution API rendered them as strings
        ("value": "7340"), which is not a valid ref (found deployed)."""
        from decimal import Decimal

        from domain.models import Execution, ExecutionStatus
        from infra.repositories import _execution_from_item, _execution_to_item

        execution = Execution(
            execution_id="e1",
            tenant_id="t1",
            pipeline_id="p1",
            pipeline_name="P",
            status=ExecutionStatus.RUNNING,
        )
        item = _execution_to_item("t1", execution)
        item["input_subjects"] = [
            {
                "kind": "asset_segment",
                "assetId": "a1",
                "extent": {
                    "kind": "time_range",
                    "timeRange": {
                        "start_time": {"value": Decimal("7340"), "rate": Decimal("1000")},
                        "duration": {"value": Decimal("3109.5"), "rate": Decimal("1000")},
                    },
                },
            }
        ]
        wire = _execution_from_item(item).model_dump(mode="json")["input_subjects"][0]
        assert wire["extent"]["timeRange"]["start_time"] == {"value": 7340, "rate": 1000}
        assert wire["extent"]["timeRange"]["duration"]["value"] == 3109.5

    def test_empty_asset_fields_omitted(self) -> None:
        from domain.models import Execution, ExecutionStatus
        from infra.repositories import _execution_to_item

        item = _execution_to_item(
            "t1",
            Execution(
                execution_id="e2",
                tenant_id="t1",
                pipeline_id="p1",
                pipeline_name="P",
                status=ExecutionStatus.RUNNING,
            ),
        )
        assert "input_subjects" not in item
        assert "involved_assets" not in item
        assert "trigger_input" not in item


class TestProcessorPopulatesAssets:
    @patch("pipelines.workers.execution_event_processor.handler.publish_event")
    @patch("pipelines.workers.execution_event_processor.handler._get_pipeline_repository")
    @patch("pipelines.workers.execution_event_processor.handler._get_execution_repository")
    def test_running_persists_input_subjects_and_masked_trigger(
        self, mock_get_exec_repo, mock_get_pipe_repo, mock_publish
    ):
        from pipelines.workers.execution_event_processor.handler import _process_record

        mock_exec_repo = MagicMock()
        mock_get_exec_repo.return_value = mock_exec_repo
        mock_pipe_repo = MagicMock()
        mock_pipe = MagicMock()
        mock_pipe.name = "My Pipeline"
        mock_pipe_repo.get.return_value = mock_pipe
        mock_get_pipe_repo.return_value = mock_pipe_repo

        sfn_input = json.dumps(
            {
                "pipeline_id": "pipe-1",
                "tenant_id": "t-1",
                "context": {
                    "environment_id": "env-dev",
                    "input_subjects": [{"assetId": "a1"}],
                    "trigger_input": {"asset_id": "a1", "api_key": "sk-secret"},
                },
            }
        )
        record = {
            "messageId": "m1",
            "body": json.dumps(
                {
                    "detail-type": "Step Functions Execution Status Change",
                    "source": "aws.states",
                    "detail": {
                        "executionArn": "arn:aws:states:us-east-1:1:execution:sm:run-1",
                        "stateMachineArn": "arn:aws:states:us-east-1:1:stateMachine:sm",
                        "status": "RUNNING",
                        "startDate": 1700000000000,
                        "input": sfn_input,
                    },
                }
            ),
        }
        _process_record(record)

        execution = mock_exec_repo.create_execution.call_args[0][1]
        assert execution.input_subjects == [{"assetId": "a1"}]
        assert execution.involved_assets == ["a1"]
        assert execution.environment_id == "env-dev"
        # Secret masked, non-secret preserved.
        assert execution.trigger_input["api_key"] == "***"
        assert execution.trigger_input["asset_id"] == "a1"
