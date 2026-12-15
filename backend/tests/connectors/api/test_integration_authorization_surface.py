"""A connector whose integration needs a new sign-in says so on its wire."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from connectors.api import handler

LOST = {"state": "lost", "integration_id": "int-box-1", "at": "2026-12-09T10:00:00.000000Z"}
POLL = {
    "connector_id": "87fd5f29-cfd6-4f5d-b295-c5bab86f6d17",
    "tenant_id": "t1",
    "name": "Store",
    "connector_type": "box",
    "created_at": "2026-11-03T03:10:22Z",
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


def test_the_summary_and_detail_carry_the_marker_in_camel_case(repository) -> None:
    expected = {"state": "lost", "integrationId": "int-box-1", "at": LOST["at"]}
    assert handler._to_summary({**POLL, "authorization": LOST})["authorization"] == expected
    assert handler._to_detail({**POLL, "authorization": LOST})["authorization"] == expected


def test_a_connector_without_the_marker_has_no_field(repository) -> None:
    assert "authorization" not in handler._to_summary(POLL)
