"""Unit tests for the test cleanup worker.

Uses mocked AWS clients (not moto) because moto does not model the
Resource Groups Tagging API for Lambda / SFN / EventBridge. The handler
is built around a single boto3 call (``get_resources``) per service so
unit-level coverage via ``unittest.mock`` is the pragmatic choice.

"""

from __future__ import annotations

import importlib
import os
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _lambda_context() -> SimpleNamespace:
    return SimpleNamespace(
        function_name="test-cleanup-test",
        memory_limit_in_mb=1024,
        invoked_function_arn=("arn:aws:lambda:us-east-1:123456789012:function:test-cleanup-test"),
        aws_request_id="test-request-id",
        get_remaining_time_in_millis=lambda: 30000,
    )


@pytest.fixture
def handler_module():
    os.environ["RESOURCE_PREFIX"] = "mlake"
    os.environ["ENVIRONMENT"] = "dev"
    os.environ["AWS_REGION"] = "us-east-1"
    import pipelines.workers.test_cleanup.handler as handler_module

    importlib.reload(handler_module)
    return handler_module


def _tag_mapping(arn: str, *, ttl_offset_seconds: int) -> dict:
    """Build a ResourceTagMapping entry tagged ``mlake:test=true``."""
    ttl_epoch = int(time.time()) + ttl_offset_seconds
    return {
        "ResourceARN": arn,
        "Tags": [
            {"Key": "mlake:test", "Value": "true"},
            {"Key": "mlake:ttl", "Value": str(ttl_epoch)},
        ],
    }


def _mock_tagging_paginator(pages: list[dict]) -> MagicMock:
    paginator = MagicMock()
    paginator.paginate.return_value = iter(pages)
    return paginator


def _tagging_client_with(pages: list[dict]) -> MagicMock:
    client = MagicMock()
    client.get_paginator.return_value = _mock_tagging_paginator(pages)
    return client


def test_deletes_expired_lambda_and_state_machine(handler_module):
    expired_lambda = "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-test-fn-001"
    expired_sfn = "arn:aws:states:us-east-1:123456789012:stateMachine:mlake-dev-pipe-test-sfn-001"

    pages = [
        {
            "ResourceTagMappingList": [
                _tag_mapping(expired_lambda, ttl_offset_seconds=-60),
                _tag_mapping(expired_sfn, ttl_offset_seconds=-120),
            ],
        }
    ]

    tagging = _tagging_client_with(pages)
    lambda_client = MagicMock()
    sfn_client = MagicMock()
    events_client = MagicMock()

    handler_module._get_tagging_client = lambda override=None: tagging
    handler_module._get_lambda_client = lambda override=None: lambda_client
    handler_module._get_sfn_client = lambda override=None: sfn_client
    handler_module._get_events_client = lambda override=None: events_client

    result = handler_module.handler({}, _lambda_context())

    assert result["candidates"] == 2
    assert result["deleted"] == 2
    assert result["failed"] == 0
    lambda_client.delete_function.assert_called_once_with(FunctionName=expired_lambda)
    sfn_client.delete_state_machine.assert_called_once_with(stateMachineArn=expired_sfn)


def test_skips_resources_whose_ttl_has_not_elapsed(handler_module):
    future_lambda = "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-test-future"

    pages = [
        {
            "ResourceTagMappingList": [
                _tag_mapping(future_lambda, ttl_offset_seconds=+600),
            ],
        }
    ]

    tagging = _tagging_client_with(pages)
    lambda_client = MagicMock()
    sfn_client = MagicMock()
    events_client = MagicMock()

    handler_module._get_tagging_client = lambda override=None: tagging
    handler_module._get_lambda_client = lambda override=None: lambda_client
    handler_module._get_sfn_client = lambda override=None: sfn_client
    handler_module._get_events_client = lambda override=None: events_client

    result = handler_module.handler({}, _lambda_context())

    assert result["candidates"] == 0
    assert result["deleted"] == 0
    lambda_client.delete_function.assert_not_called()


def test_events_rule_targets_are_removed_before_rule_deletion(handler_module):
    rule_arn = (
        "arn:aws:events:us-east-1:123456789012:rule/mlake-dev-events/mlake-dev-pipe-test-rule"
    )

    pages = [{"ResourceTagMappingList": [_tag_mapping(rule_arn, ttl_offset_seconds=-10)]}]

    tagging = _tagging_client_with(pages)
    lambda_client = MagicMock()
    sfn_client = MagicMock()

    events_client = MagicMock()
    list_targets_paginator = MagicMock()
    list_targets_paginator.paginate.return_value = iter(
        [{"Targets": [{"Id": "t-1"}, {"Id": "t-2"}]}]
    )
    events_client.get_paginator.return_value = list_targets_paginator

    handler_module._get_tagging_client = lambda override=None: tagging
    handler_module._get_lambda_client = lambda override=None: lambda_client
    handler_module._get_sfn_client = lambda override=None: sfn_client
    handler_module._get_events_client = lambda override=None: events_client

    result = handler_module.handler({}, _lambda_context())

    assert result["deleted"] == 1
    events_client.remove_targets.assert_called_once_with(
        Rule="mlake-dev-pipe-test-rule",
        EventBusName="mlake-dev-events",
        Ids=["t-1", "t-2"],
    )
    events_client.delete_rule.assert_called_once_with(
        Name="mlake-dev-pipe-test-rule",
        EventBusName="mlake-dev-events",
    )


def test_resource_not_found_counts_as_success(handler_module):
    expired_lambda = (
        "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-test-already-gone"
    )

    pages = [{"ResourceTagMappingList": [_tag_mapping(expired_lambda, ttl_offset_seconds=-10)]}]

    tagging = _tagging_client_with(pages)
    lambda_client = MagicMock()

    class ResourceNotFoundException(Exception):
        pass

    lambda_client.delete_function.side_effect = ResourceNotFoundException("function does not exist")

    handler_module._get_tagging_client = lambda override=None: tagging
    handler_module._get_lambda_client = lambda override=None: lambda_client
    handler_module._get_sfn_client = lambda override=None: MagicMock()
    handler_module._get_events_client = lambda override=None: MagicMock()

    result = handler_module.handler({}, _lambda_context())

    assert result["deleted"] == 1
    assert result["failed"] == 0


def test_skips_resources_missing_ttl_tag(handler_module):
    arn = "arn:aws:lambda:us-east-1:123456789012:function:mlake-dev-pipe-test-no-ttl"

    pages = [
        {
            "ResourceTagMappingList": [
                {
                    "ResourceARN": arn,
                    "Tags": [{"Key": "mlake:test", "Value": "true"}],
                }
            ]
        }
    ]

    tagging = _tagging_client_with(pages)
    lambda_client = MagicMock()

    handler_module._get_tagging_client = lambda override=None: tagging
    handler_module._get_lambda_client = lambda override=None: lambda_client
    handler_module._get_sfn_client = lambda override=None: MagicMock()
    handler_module._get_events_client = lambda override=None: MagicMock()

    result = handler_module.handler({}, _lambda_context())

    assert result["candidates"] == 0
    lambda_client.delete_function.assert_not_called()
