"""wait-for-ingest: when it resumes at once, when it parks, and when it fails."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.service_errors import (
    ServiceDeniedError,
    ServiceFailedError,
    ServiceRefusedError,
)
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

ASSET = "ast_1"


def _rep(*statuses: str) -> dict[str, Any]:
    return {
        "representationId": "rep_1",
        "purposes": ["source/original"],
        "components": [{"locations": [{"storageStatus": s} for s in statuses]}],
    }


class FakeAssets:
    def __init__(self, *answers: Any):
        self._answers = list(answers)
        self.calls = 0

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        self.calls += 1
        answer = self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeS3:
    def __init__(self) -> None:
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://data/executions/t/p/e/nodes/{instance_id}/output.json"

    def put_bytes(self, uri: str, body: bytes, content_type: str) -> None:
        self.writes.append((uri, json.loads(body)))


@dataclass
class FakeCtx:
    assets: Any
    config: dict[str, Any] = field(default_factory=dict)
    s3: FakeS3 = field(default_factory=FakeS3)
    subject_asset_ids: list[str] = field(default_factory=lambda: [ASSET])
    tenant_id: str = "default"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    instance_id: str = "n_wait_ingest"
    correlation_id: str = "c-1"
    task_token: str = "tok-1"
    data_bucket: str = "data"
    execution_prefix: str = "executions/t/p/e/"
    logger: Any = field(default_factory=MagicMock)


@pytest.fixture
def sfn():
    client = MagicMock()
    for name in ("TaskTimedOut", "TaskDoesNotExist", "InvalidToken"):
        setattr(client.exceptions, name, type(name, (Exception,), {}))
    with patch.object(h, "_get_sfn_client", return_value=client):
        yield client


@pytest.fixture
def ddb():
    client = MagicMock()
    with patch.object(h, "_get_dynamodb_client", return_value=client):
        yield client


@pytest.fixture
def register():
    with patch.object(h, "register_job_wait") as fn:
        yield fn


def _inputs(data: dict[str, Any] | None = None) -> NodeInput:
    return NodeInput(data=data if data is not None else {"technical": {"duration": 9.5}})


def test_complete_upload_resumes_without_registering(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("available")]))

    out = _run(ctx, _inputs())

    register.assert_not_called()
    sfn.send_task_success.assert_called_once()
    assert out.data["technical"] == {"duration": 9.5}
    assert out.data["ingest"]["status"] == "completed"
    assert out.data["ingest"]["waited"] is False
    # The output it resumed with is on S3 before the token is redeemed.
    payload = json.loads(sfn.send_task_success.call_args.kwargs["output"])
    assert payload["payload_uri"] == ctx.s3.writes[-1][0]
    assert ctx.s3.writes[-1][1]["data"] == out.data
    # Resumed here, not by the router: there is no completion event to name the upload.
    assert_output_matches_manifest(
        out.data, _MANIFEST, handle="ingested", absent_ok=["ingest.upload_id"], label="no wait"
    )


def test_receiving_upload_writes_output_then_registers_and_parks(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")]))
    order: list[str] = []
    register.side_effect = lambda *a, **k: order.append(f"register:{len(ctx.s3.writes)}")

    out = _run(ctx, _inputs())

    sfn.send_task_success.assert_not_called()
    kwargs = register.call_args.kwargs
    assert kwargs["event_source"] == "media-lake.connectors"
    assert kwargs["job_id"] == f"{ASSET}#e-1#n_wait_ingest"
    assert kwargs["metadata"] == {"asset_id": ASSET}
    assert kwargs["timeout_seconds"] == 21600
    assert order == ["register:1"], "output.json must exist before the row the router reads"
    written = ctx.s3.writes[0][1]["data"]
    assert written["technical"] == {"duration": 9.5}
    assert written["ingest"]["status"] == "waiting"
    assert out.data["ingest"]["status"] == "waiting"


def test_upload_completing_during_registration_resumes_here(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")], [_rep("available")]))

    out = _run(ctx, _inputs())

    register.assert_called_once()
    sfn.send_task_success.assert_called_once()
    ddb.delete_item.assert_called_once()
    assert ddb.delete_item.call_args.kwargs["Key"]["SK"]["S"] == (
        f"JOB#media-lake.connectors#{ASSET}#e-1#n_wait_ingest"
    )
    assert out.data["ingest"]["status"] == "completed"


def test_router_winning_the_race_is_tolerated(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")], [_rep("available")]))
    sfn.send_task_success.side_effect = sfn.exceptions.TaskTimedOut()

    out = _run(ctx, _inputs())

    assert out.data["ingest"]["status"] == "completed"


def test_aborted_upload_fails_the_run(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("deleted")]))

    with pytest.raises(NodeContractError, match="aborted"):
        _run(ctx, _inputs())
    register.assert_not_called()
    sfn.send_task_success.assert_not_called()


def _refused(status: int, code: str) -> ServiceRefusedError:
    return ServiceRefusedError(
        f"Asset Service: list_representations failed (HTTP {status}, {code})",
        status_code=status,
        code=code,
    )


def test_asset_deleted_404_fails_the_run(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets(_refused(404, "NOT_FOUND")))

    assert h.ingest_state(ctx, ASSET) == "gone"
    with pytest.raises(NodeContractError, match="aborted"):
        _run(ctx, _inputs())
    register.assert_not_called()


def test_abort_during_registration_drops_the_row_and_fails(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")], [_rep("deleted")]))

    with pytest.raises(NodeContractError):
        _run(ctx, _inputs())
    ddb.delete_item.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        ServiceFailedError("HTTP 503", status_code=503, code="HTTP_503"),
        ServiceDeniedError("HTTP 403", status_code=403, code="FORBIDDEN"),
        _refused(400, "BAD_REQUEST"),
    ],
    ids=["5xx", "403", "other-4xx"],
)
def test_unreadable_asset_keeps_waiting(sfn, ddb, register, error):
    ctx = FakeCtx(assets=FakeAssets(error))

    assert h.ingest_state(ctx, ASSET) == "unknown"
    out = _run(ctx, _inputs())

    register.assert_called_once()
    sfn.send_task_success.assert_not_called()
    assert out.data["ingest"]["status"] == "waiting"


def test_asset_from_upstream_when_the_run_has_no_subject(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")]), subject_asset_ids=[])

    _run(ctx, _inputs({"asset_id": "ast_up"}))

    assert register.call_args.kwargs["job_id"].startswith("ast_up#")


def test_configured_asset_and_timeout(sfn, ddb, register):
    ctx = FakeCtx(
        assets=FakeAssets([_rep("receiving")]),
        config={"asset_id": "ast_cfg", "timeout_seconds": 600},
    )

    _run(ctx, _inputs())

    assert register.call_args.kwargs["job_id"].startswith("ast_cfg#")
    assert register.call_args.kwargs["timeout_seconds"] == 600


def test_no_asset_is_refused(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")]), subject_asset_ids=[])

    with pytest.raises(NodeContractError, match="no asset"):
        _run(ctx, _inputs({}))


def test_several_subjects_are_refused(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")]), subject_asset_ids=["a", "b"])

    with pytest.raises(NodeContractError, match="ONE asset"):
        _run(ctx, _inputs())


def test_missing_task_token_is_refused(sfn, ddb, register):
    ctx = FakeCtx(assets=FakeAssets([_rep("receiving")]), task_token="")

    with pytest.raises(NodeContractError, match="task token"):
        _run(ctx, _inputs())


def test_mixed_locations_receiving_wins():
    ctx = FakeCtx(assets=FakeAssets([_rep("available"), _rep("receiving")]))
    assert h.ingest_state(ctx, ASSET) == "receiving"
