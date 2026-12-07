"""The trigger Lambda may loop through its own queue past Lambda's 16-hop limit.

A held single-flight start is re-queued to the trigger's own queue every 4-6 s
(Lambda -> SQS -> the same Lambda). Lambda's recursive-loop detection stops that chain
at the 17th hop unless the function's recursion config is ``Allow``; on a test deployment every
held start whose group stayed held for 16 re-polls was dropped there, 3 of 6
hour-complete starts among them. These tests pin that both the create and the update
path of ``_create_trigger_lambda`` set ``RecursiveLoop=Allow``, and that a refusal does
not fail the deploy.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import infra.provisioner as provisioner_module
from botocore.exceptions import ClientError
from infra.provisioner import PipelineProvisioner

FUNCTION = "mlake-dev-pipe-Live-abc-trigger"
ARN = f"arn:aws:lambda:us-east-1:123456789012:function:{FUNCTION}"


def _provisioner() -> PipelineProvisioner:
    return PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        resource_prefix="mlake",
        environment="dev",
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        iam_client=MagicMock(),
        sqs_client=MagicMock(),
        events_client=MagicMock(),
        s3_client=MagicMock(),
        logs_client=MagicMock(),
    )


def _error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "TestOperation")


def _create(provisioner: PipelineProvisioner) -> str:
    return provisioner._create_trigger_lambda(
        function_name=FUNCTION,
        role_arn="arn:aws:iam::123456789012:role/trigger",
        code_bucket="bucket",
        code_key="trigger.zip",
        layer_arns=[],
        environment={},
        pipeline_id="pipe-1",
    )


def test_a_new_trigger_lambda_allows_its_requeue_loop(monkeypatch) -> None:
    provisioner = _provisioner()
    monkeypatch.setattr(
        provisioner, "_create_function_when_role_assumable", lambda kwargs: {"FunctionArn": ARN}
    )

    assert _create(provisioner) == ARN
    provisioner._lambda.put_function_recursion_config.assert_called_once_with(
        FunctionName=FUNCTION, RecursiveLoop="Allow"
    )


def test_a_redeploy_repairs_an_existing_trigger_lambda(monkeypatch) -> None:
    provisioner = _provisioner()

    def conflict(kwargs):
        raise _error("ResourceConflictException")

    monkeypatch.setattr(provisioner, "_create_function_when_role_assumable", conflict)
    monkeypatch.setattr(provisioner, "_update_configuration_when_role_assumable", lambda kw: {})
    monkeypatch.setattr(provisioner, "_wait_for_function_updated", lambda name: None)
    provisioner._lambda.get_function.return_value = {"Configuration": {"FunctionArn": ARN}}

    assert _create(provisioner) == ARN
    provisioner._lambda.put_function_recursion_config.assert_called_once_with(
        FunctionName=FUNCTION, RecursiveLoop="Allow"
    )


def test_a_refused_recursion_config_is_logged_not_fatal(monkeypatch) -> None:
    provisioner = _provisioner()
    monkeypatch.setattr(
        provisioner, "_create_function_when_role_assumable", lambda kwargs: {"FunctionArn": ARN}
    )
    provisioner._lambda.put_function_recursion_config.side_effect = _error("AccessDeniedException")
    errors: list[str] = []
    monkeypatch.setattr(
        provisioner_module.logger, "error", lambda message, *a, **kw: errors.append(message)
    )

    assert _create(provisioner) == ARN
    assert any("recursive-loop detection" in message for message in errors)
