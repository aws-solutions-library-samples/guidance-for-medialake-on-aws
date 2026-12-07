"""Tests for the notifications per-user subscribe-authorizer hook."""

from __future__ import annotations

from authz import notifications
from transport.authorizer import authorize_subscription, clear_registry


class TestNotificationsSubscribeHook:
    def setup_method(self) -> None:
        clear_registry()
        notifications.register()

    def test_authorizes_own_user_channel(self) -> None:
        assert authorize_subscription(
            "notifications:user:u-1", connection_tenant="t-1", connection_user="u-1"
        )

    def test_denies_other_user_channel(self) -> None:
        assert not authorize_subscription(
            "notifications:user:u-2", connection_tenant="t-1", connection_user="u-1"
        )

    def test_denies_without_tenant_or_user(self) -> None:
        assert not authorize_subscription(
            "notifications:user:u-1", connection_tenant="", connection_user="u-1"
        )
        assert not authorize_subscription(
            "notifications:user:u-1", connection_tenant="t-1", connection_user=""
        )

    def test_denies_wrong_scope_or_domain(self) -> None:
        # The tenant scope is authorized generically by the base authorizer
        # (id == connection tenant), not by this per-domain hook.
        assert authorize_subscription(
            "notifications:tenant:t-1", connection_tenant="t-1", connection_user="u-1"
        )
        # A different domain's user channel is not this hook's concern.
        assert not authorize_subscription(
            "executions:user:u-1", connection_tenant="t-1", connection_user="u-1"
        )
