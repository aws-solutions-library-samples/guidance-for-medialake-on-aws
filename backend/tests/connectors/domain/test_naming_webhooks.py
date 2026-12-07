"""Names of a connector's webhook resources: they must match what the ingress accepts."""

from __future__ import annotations

import re

from connectors.domain.naming import ConnectorResourceNames

_NAMES = ConnectorResourceNames("ml", "dev9")
_CONNECTOR = "0123abcd-4567-89ef-0123-456789abcdef"


def test_the_hooks_queues_are_fifo_and_carry_the_deployment_stem():
    assert _NAMES.hooks_queue(_CONNECTOR) == "ml-dev9-connector-0123abcd-hooks.fifo"
    assert _NAMES.hooks_dlq(_CONNECTOR) == "ml-dev9-connector-0123abcd-hooks-dlq.fifo"
    for name in (_NAMES.hooks_queue(_CONNECTOR), _NAMES.hooks_dlq(_CONNECTOR)):
        assert name.startswith("ml-dev9-")
        assert len(name) <= 80  # the SQS name limit


def test_the_key_secret_uses_the_swept_path_and_the_full_connector_id():
    assert (
        _NAMES.webhook_key_secret("tenant-1", _CONNECTOR)
        == f"ml-dev9/tenant-1/connector/{_CONNECTOR}/webhook-key"
    )


def test_the_names_are_the_ones_the_webhooks_ingress_accepts():
    # webhooks.domain.management.ConnectorEndpointRules derives the same two names; the
    # ingress refuses any other queue or secret for a connector endpoint.
    queue_url = f"https://sqs.us-east-1.amazonaws.com/123456789012/{_NAMES.hooks_queue(_CONNECTOR)}"
    assert queue_url.endswith(f"-connector-{_CONNECTOR[:8]}-hooks.fifo")
    arn = (
        "arn:aws:secretsmanager:us-east-1:123456789012:secret:"
        f"{_NAMES.webhook_key_secret('tenant-1', _CONNECTOR)}-AbC123"
    )
    assert re.match(
        rf"^arn:aws:secretsmanager:us-east-1:123456789012:secret:"
        rf"ml-dev9/tenant-1/connector/{re.escape(_CONNECTOR)}/webhook-key-[A-Za-z0-9]{{6}}$",
        arn,
    )
