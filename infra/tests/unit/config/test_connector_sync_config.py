"""The connector_sync deploy-config block: how a sync's backlog is fed downstream.

A sync has two Lambdas. The intake Lambda is created per sync with reserved
concurrency, so S3 Batch's calls (one per object) are never throttled by the rest
of the account; it only queues objects. The shared consumer reads that queue, and
its settings decide how fast the backlog reaches the connector worker and the
pipelines.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import MergedConfig
from config.models.yaml_models import ConnectorSyncConfig


def test_defaults() -> None:
    cfg = ConnectorSyncConfig()
    assert cfg.intake_reserved_concurrency == 300
    assert cfg.consumer_max_concurrency == 100
    assert cfg.consumer_reserved_concurrency is None
    assert cfg.consumer_batch_size == 10
    assert cfg.consumer_batching_window_seconds == 1
    assert cfg.lookup_concurrency == 8
    assert cfg.failed_sync_retention_days == 7
    assert MergedConfig.model_fields["connector_sync"].default_factory() == cfg


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("intake_reserved_concurrency", 0),
        ("intake_reserved_concurrency", 901),
        ("consumer_max_concurrency", 1),  # SQS event sources allow 2..1000
        ("consumer_max_concurrency", 1001),
        ("consumer_batch_size", 0),
        ("consumer_batch_size", 10001),
        ("consumer_batching_window_seconds", 301),
        ("lookup_concurrency", 0),
        ("lookup_concurrency", 65),
        ("failed_sync_retention_days", 0),
        ("failed_sync_retention_days", 15),  # the queues keep messages 14 days
    ],
)
def test_out_of_range_is_refused(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        ConnectorSyncConfig(**{field: value})


def test_a_batch_over_ten_needs_a_batching_window() -> None:
    """SQS refuses a batch size above 10 on an event source without a window."""
    with pytest.raises(ValidationError, match="batching window"):
        ConnectorSyncConfig(consumer_batch_size=50, consumer_batching_window_seconds=0)
    assert ConnectorSyncConfig(consumer_batch_size=50, consumer_batching_window_seconds=2)


def test_a_consumer_reservation_must_cover_its_concurrency() -> None:
    """A reservation below MaximumConcurrency throttles the consumer's own polls."""
    with pytest.raises(ValidationError, match="consumer_reserved_concurrency"):
        ConnectorSyncConfig(consumer_max_concurrency=100, consumer_reserved_concurrency=50)
    assert ConnectorSyncConfig(consumer_max_concurrency=50, consumer_reserved_concurrency=50)


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        ConnectorSyncConfig(fifo=True)  # type: ignore[call-arg]
