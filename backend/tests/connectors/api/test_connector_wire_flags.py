"""A connector's wire says what was provisioned: ``hasQueue`` and ``hasBreaker``.

The UI renders queue, DLQ and Human Review cards only for a connector with a queue, and
the circuit-breaker badge only once the worker recorded a breaker state, so neither shows
a measured-looking zero for something that does not exist (a poll connector has neither).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from connectors.api import handler

POLL = {
    "connector_id": "87fd5f29-cfd6-4f5d-b295-c5bab86f6d17",
    "tenant_id": "t1",
    "name": "Store",
    "connector_type": "tams",
    "lambda_function_name": "ml-dev-connector-87fd5f29-poll",
    "created_at": "2026-11-03T03:10:22Z",
}
QUEUED = {
    **POLL,
    "connector_type": "s3",
    "sqs_queue_url": "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-87fd5f29-ingestion",
}


@pytest.fixture
def repository(monkeypatch):
    repository = MagicMock()
    repository.get_breaker_state.return_value = None
    monkeypatch.setattr(handler, "repository", repository)
    monkeypatch.setattr(handler, "declaration_for", lambda _item: handler.ConnectorDeclaration())
    monkeypatch.setattr(handler, "buffered_event_count", lambda _sqs, _url: 0)
    monkeypatch.setattr(handler, "_get_sqs_client", lambda: MagicMock())
    return repository


def test_a_poll_connector_has_no_queue_and_no_breaker(repository) -> None:
    assert handler._to_summary(POLL)["hasQueue"] is False
    detail = handler._to_detail(POLL)
    assert detail["hasQueue"] is False
    assert detail["hasBreaker"] is False
    repository.get_breaker_state.assert_called_once_with("t1", POLL["connector_id"])


def test_a_queue_fed_connector_has_a_queue(repository) -> None:
    assert handler._to_summary(QUEUED)["hasQueue"] is True
    assert handler._to_detail(QUEUED)["hasQueue"] is True


def test_a_recorded_breaker_state_is_a_breaker(repository) -> None:
    repository.get_breaker_state.return_value = {"state": "closed"}
    assert handler._to_detail(QUEUED)["hasBreaker"] is True


LANDING = {
    **POLL,
    "connector_type": "fake-landing",
    "landing_bucket_name": "ml-dev-connector-87fd5f29-x1a2b3c4",
    "landing_bucket_region": "us-west-2",
    "source_storage": {"provider": "gcs", "bucket": "their-bucket", "account": "proj-1"},
    "first_copy_started_at": "2026-12-19T01:00:00+00:00",
}


class TestStorageOnTheWire:
    """``landingBucket`` and ``sourceStorage`` say where files come from and land;
    ``firstCopyStartedAt`` is what the web app reads to offer Start copy."""

    def test_a_landing_connector_carries_its_bucket_and_its_source(self, repository) -> None:
        for view in (handler._to_summary(LANDING), handler._to_detail(LANDING)):
            assert view["landingBucket"] == {
                "name": "ml-dev-connector-87fd5f29-x1a2b3c4",
                "region": "us-west-2",
            }
            assert view["sourceStorage"] == {
                "provider": "gcs",
                "bucket": "their-bucket",
                "account": "proj-1",
            }
            assert view["firstCopyStartedAt"] == "2026-12-19T01:00:00+00:00"

    def test_a_connector_without_them_carries_none_of_the_keys(self, repository) -> None:
        for view in (handler._to_summary(POLL), handler._to_detail(POLL)):
            assert "landingBucket" not in view
            assert "sourceStorage" not in view
            assert "firstCopyStartedAt" not in view

    def test_the_bucket_name_alone_is_enough_without_a_region(self, repository) -> None:
        item = {k: v for k, v in LANDING.items() if k != "landing_bucket_region"}
        assert handler._to_summary(item)["landingBucket"] == {
            "name": LANDING["landing_bucket_name"]
        }

    def test_a_source_without_a_provider_is_left_out(self, repository) -> None:
        item = {**LANDING, "source_storage": {"bucket": "their-bucket"}}
        assert "sourceStorage" not in handler._to_summary(item)

    def test_empty_values_are_dropped_from_the_source(self, repository) -> None:
        item = {**LANDING, "source_storage": {"provider": "gcs", "bucket": "", "account": None}}
        assert handler._to_summary(item)["sourceStorage"] == {"provider": "gcs"}
