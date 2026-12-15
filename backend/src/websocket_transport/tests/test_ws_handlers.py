"""Tests for the WebSocket route handlers ($connect/$disconnect/$default)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from ws import handlers


def _ctx() -> MagicMock:
    return MagicMock()


def _event(connection_id: str = "c1", body: dict | None = None, authorizer: dict | None = None):
    evt: dict = {"requestContext": {"connectionId": connection_id}}
    if authorizer is not None:
        evt["requestContext"]["authorizer"] = authorizer
    if body is not None:
        evt["body"] = json.dumps(body)
    return evt


class TestConnect:
    def test_stores_connection_with_verified_identity(self, monkeypatch) -> None:
        repo = MagicMock()
        monkeypatch.setattr(handlers, "_connection_repo", repo)
        resp = handlers.connect(_event(authorizer={"userId": "u-1", "tenantId": "t-1"}), _ctx())
        assert resp["statusCode"] == 200
        repo.store_connection.assert_called_once()
        kwargs = repo.store_connection.call_args.kwargs
        assert kwargs["user_id"] == "u-1"
        assert kwargs["tenant_id"] == "t-1"

    def test_keeps_the_teams_the_connection_was_opened_with(self, monkeypatch) -> None:
        repo = MagicMock()
        monkeypatch.setattr(handlers, "_connection_repo", repo)
        handlers.connect(
            _event(authorizer={"userId": "u-1", "tenantId": "t-1", "teams": "team-a,team-b"}),
            _ctx(),
        )
        assert repo.store_connection.call_args.kwargs["teams"] == "team-a,team-b"

    def test_a_connection_without_teams_stores_none(self, monkeypatch) -> None:
        repo = MagicMock()
        monkeypatch.setattr(handlers, "_connection_repo", repo)
        handlers.connect(_event(authorizer={"userId": "u-1", "tenantId": "t-1"}), _ctx())
        assert repo.store_connection.call_args.kwargs["teams"] == ""

    def test_fails_closed_without_user(self, monkeypatch) -> None:
        repo = MagicMock()
        monkeypatch.setattr(handlers, "_connection_repo", repo)
        resp = handlers.connect(_event(authorizer={}), _ctx())
        assert resp["statusCode"] == 401
        repo.store_connection.assert_not_called()


class TestDisconnect:
    def test_cleans_subscriptions_then_removes_connection(self, monkeypatch) -> None:
        repo = MagicMock()
        registry = MagicMock()
        registry.cleanup_connection.return_value = 2
        monkeypatch.setattr(handlers, "_connection_repo", repo)
        monkeypatch.setattr(handlers, "_registry", registry)
        resp = handlers.disconnect(_event(), _ctx())
        assert resp["statusCode"] == 200
        registry.cleanup_connection.assert_called_once_with("c1")
        repo.remove_connection.assert_called_once_with("c1")


class TestDefault:
    def test_heartbeat(self, monkeypatch) -> None:
        repo = MagicMock()
        monkeypatch.setattr(handlers, "_connection_repo", repo)
        resp = handlers.default_handler(_event(body={"type": "heartbeat"}), _ctx())
        assert resp["statusCode"] == 200
        repo.update_heartbeat.assert_called_once_with("c1")

    def test_invalid_json(self) -> None:
        evt = {"requestContext": {"connectionId": "c1"}, "body": "{not json"}
        resp = handlers.default_handler(evt, _ctx())
        assert resp["statusCode"] == 400

    def test_unknown_action(self) -> None:
        resp = handlers.default_handler(_event(body={"type": "nope"}), _ctx())
        assert resp["statusCode"] == 400

    def test_registered_action_hook(self, monkeypatch) -> None:
        called = {}

        def _hook(event, connection_id, body):
            called["args"] = (connection_id, body)
            return {"statusCode": 202}

        handlers.register_action("test_action", _hook)
        try:
            resp = handlers.default_handler(
                _event(body={"action": "test_action", "notificationId": "n-1"}), _ctx()
            )
            assert resp["statusCode"] == 202
            assert called["args"][0] == "c1"
            assert called["args"][1]["notificationId"] == "n-1"
        finally:
            handlers._ACTION_HOOKS.pop("test_action", None)
