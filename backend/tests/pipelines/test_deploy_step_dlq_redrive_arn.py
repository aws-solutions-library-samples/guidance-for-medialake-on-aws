"""The deploy worker's read of the step-DLQ redrive Lambda ARN (defect D-3).

The read degrades to "no consumer" on failure so a deploy never fails for it,
but an AccessDenied used to be indistinguishable from the documented
older-deploy case (parameter absent): every step DLQ got no event-source
mapping and nothing said so.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from ._deploy_env import set_deploy_env_vars

set_deploy_env_vars()

from pipelines.workers.deploy_pipeline import handler as deploy  # noqa: E402


def _client_raising(code: str) -> MagicMock:
    client = MagicMock()
    client.get_parameter.side_effect = ClientError(
        {"Error": {"Code": code, "Message": code}}, "GetParameter"
    )
    return client


def test_returns_the_parameter_value():
    client = MagicMock()
    client.get_parameter.return_value = {"Parameter": {"Value": "arn:aws:lambda:x:1:function:f"}}
    with patch("boto3.client", return_value=client):
        assert deploy._resolve_step_dlq_redrive_arn() == "arn:aws:lambda:x:1:function:f"
    (call,) = client.get_parameter.call_args_list
    assert call.kwargs["Name"].endswith("/pipelines/step-dlq-redrive-arn")


def test_access_denied_degrades_but_warns():
    with (
        patch("boto3.client", return_value=_client_raising("AccessDeniedException")),
        patch.object(deploy.logger, "warning") as warning,
        patch.object(deploy.logger, "info") as info,
    ):
        assert deploy._resolve_step_dlq_redrive_arn() == ""
    warning.assert_called_once()
    assert warning.call_args.kwargs["extra"]["error_code"] == "AccessDeniedException"
    info.assert_not_called()


def test_missing_parameter_is_only_informational():
    with (
        patch("boto3.client", return_value=_client_raising("ParameterNotFound")),
        patch.object(deploy.logger, "warning") as warning,
        patch.object(deploy.logger, "info") as info,
    ):
        assert deploy._resolve_step_dlq_redrive_arn() == ""
    warning.assert_not_called()
    info.assert_called_once()
