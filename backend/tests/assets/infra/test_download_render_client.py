"""MediaConvertRender: request shape and error mapping (botocore Stubber, no AWS)."""

from __future__ import annotations

import boto3
import pytest
from botocore.stub import ANY, Stubber
from domain.download_ports import RenderError, RenderRejectedError
from infra.download_render_client import MediaConvertRender


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    mc = boto3.client("mediaconvert", region_name="us-east-1", endpoint_url="https://mc.test")
    render = MediaConvertRender(
        endpoint="https://mc.test",
        queue_arn="arn:aws:mediaconvert:us-east-1:1:queues/dl",
        role_arn="arn:aws:iam::1:role/render",
    )
    render._client = mc
    with Stubber(mc) as stub:
        yield render, stub


SETTINGS = {"Inputs": [{"FileInput": "s3://b/k"}], "OutputGroups": []}


def test_submit_names_queue_role_token_and_metadata(client) -> None:
    render, stub = client
    stub.add_response(
        "create_job",
        {"Job": {"Id": "mc-1", "Role": "r", "Settings": {}}},
        {
            "Role": "arn:aws:iam::1:role/render",
            "Queue": "arn:aws:mediaconvert:us-east-1:1:queues/dl",
            "Settings": SETTINGS,
            "ClientRequestToken": "job1-0",
            "UserMetadata": {"download_job_id": "job1"},
            "StatusUpdateInterval": "SECONDS_60",
            "Tags": ANY,
        },
    )
    assert render.submit(SETTINGS, token="job1-0", user_metadata={"download_job_id": "job1"}) == (
        "mc-1"
    )


def test_a_bad_request_is_permanent_and_throttling_is_not(client) -> None:
    render, stub = client
    stub.add_client_error("create_job", "BadRequestException", "Invalid input file")
    with pytest.raises(RenderRejectedError, match="Invalid input file"):
        render.submit(SETTINGS, token="t", user_metadata={})
    stub.add_client_error("get_job", "TooManyRequestsException", "slow down")
    with pytest.raises(RenderError) as info:
        render.status("mc-1")
    assert not info.value.permanent


def test_status_and_cancel_of_a_finished_job(client) -> None:
    render, stub = client
    stub.add_response(
        "get_job",
        {
            "Job": {
                "Id": "mc-1",
                "Role": "r",
                "Settings": {},
                "Status": "ERROR",
                "ErrorMessage": "x",
            }
        },
        {"Id": "mc-1"},
    )
    assert render.status("mc-1") == ("ERROR", "x")
    stub.add_client_error("cancel_job", "ConflictException", "already complete")
    render.cancel("mc-1")  # not an error


def test_from_env_needs_queue_and_role(monkeypatch) -> None:
    monkeypatch.delenv("DOWNLOADS_MEDIACONVERT_QUEUE_ARN", raising=False)
    assert MediaConvertRender.from_env() is None
    monkeypatch.setenv("DOWNLOADS_MEDIACONVERT_QUEUE_ARN", "q")
    monkeypatch.setenv("DOWNLOADS_RENDER_ROLE_ARN", "r")
    assert MediaConvertRender.from_env() is not None
