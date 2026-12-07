"""Tests for notifications preserved as one channel + subscribe wiring."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from ws.subscribe import (
    connection_identity,
    handle_subscribe,
    handle_unsubscribe,
    is_user_notification_channel,
    user_channel,
)


class TestUserChannel:
    def test_user_channel_shape(self):
        assert user_channel("u1") == "notifications:user:u1"

    def test_is_user_notification_channel(self):
        assert is_user_notification_channel("notifications:user:u1") is True
        assert is_user_notification_channel("executions:asset:a1") is False


def _event() -> dict:
    return {
        "requestContext": {
            "connectionId": "c1",
            "authorizer": {"tenantId": "t1", "userId": "u1"},
        }
    }


class TestConnectionIdentity:
    def test_reads_tenant_and_user_from_authorizer(self):
        assert connection_identity(_event()) == ("t1", "u1")

    def test_missing_authorizer_returns_empty(self):
        assert connection_identity({"requestContext": {}}) == ("", "")


class TestSubscribe:
    def test_authorized_records_subscription(self):
        # handle_subscribe does `from .authorizer import authorize_subscription`
        # at call time, so patching the source module binds correctly.
        with patch("transport.authorizer.authorize_subscription", return_value=True):
            registry = MagicMock()
            resp = handle_subscribe(
                _event(), "c1", {"channel": "executions:asset:a1"}, registry=registry
            )
            assert resp["statusCode"] == 200
            registry.subscribe.assert_called_once_with("t1", "executions:asset:a1", "c1")

    def test_denied_returns_403_no_write(self):
        with patch("transport.authorizer.authorize_subscription", return_value=False):
            registry = MagicMock()
            resp = handle_subscribe(
                _event(), "c1", {"channel": "executions:execution:e1"}, registry=registry
            )
            assert resp["statusCode"] == 403
            registry.subscribe.assert_not_called()

    def test_missing_channel_400(self):
        registry = MagicMock()
        resp = handle_subscribe(_event(), "c1", {}, registry=registry)
        assert resp["statusCode"] == 400
        registry.subscribe.assert_not_called()

    def test_unsubscribe_removes(self):
        registry = MagicMock()
        resp = handle_unsubscribe(
            _event(), "c1", {"channel": "executions:asset:a1"}, registry=registry
        )
        assert resp["statusCode"] == 200
        registry.unsubscribe.assert_called_once_with("t1", "executions:asset:a1", "c1")
