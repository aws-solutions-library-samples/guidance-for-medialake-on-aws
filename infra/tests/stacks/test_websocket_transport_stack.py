"""CDK tests for WebsocketTransportStack.

The realtime fan-out queue is the hop between a published
``RealtimePublishRequested`` event and the WebSocket frame a user sees, so its
event source is tuned for latency, not throughput.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.websocket_transport_stack import (
    WebsocketTransportStack,
    WebsocketTransportStackProps,
)


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    stack = WebsocketTransportStack(
        app,
        "WebsocketTransport-dev",
        props=WebsocketTransportStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def _fanout_mapping(template: Template) -> dict:
    mappings = template.find_resources(
        "AWS::Lambda::EventSourceMapping",
        {
            "Properties": {
                "FunctionName": {"Ref": Match.string_like_regexp("RealtimeFanoutFunction")}
            }
        },
    )
    assert len(mappings) == 1, mappings
    return next(iter(mappings.values()))["Properties"]


def test_realtime_fanout_invokes_without_a_batching_window(template):
    """A batching window on this queue delayed pickup by up to 20 s.

    Measured on a test deployment with frames sent to an idle queue: batch size 25 with a
    1 s window gave pickup of 0.3-20.5 s (median 4 s); batch size 10 with no
    window gave 0.32-0.43 s. A size above 10 forces a window of at least 1 s,
    so the batch size is capped at 10 as well.
    """
    props = _fanout_mapping(template)
    assert props.get("MaximumBatchingWindowInSeconds", 0) == 0
    assert props["BatchSize"] <= 10


def test_realtime_fanout_still_reports_partial_batch_failures(template):
    """One bad frame must not re-deliver the rest of the batch."""
    assert _fanout_mapping(template)["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
