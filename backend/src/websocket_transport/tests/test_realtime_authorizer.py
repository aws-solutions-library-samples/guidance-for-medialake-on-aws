"""Tests for the per-domain subscribe-authorizer hook."""

from __future__ import annotations

import pytest

from transport.authorizer import (
    authorize_subscription,
    clear_registry,
    register_subscribe_authorizer,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    clear_registry()
    yield
    clear_registry()


def test_malformed_channel_denied():
    assert authorize_subscription("nope", connection_tenant="t1", connection_user="u1") is False


def test_no_tenant_denied():
    register_subscribe_authorizer("executions", lambda *_a: True)
    assert (
        authorize_subscription("executions:asset:a1", connection_tenant="", connection_user="u1")
        is False
    )


def test_unregistered_domain_fails_closed():
    # No hook registered for 'executions' → deny (fail-closed).
    assert (
        authorize_subscription("executions:asset:a1", connection_tenant="t1", connection_user="u1")
        is False
    )


def test_registered_hook_decision_used():
    calls = []

    def _hook(channel, tenant, user):
        calls.append((channel, tenant, user))
        return channel.endswith("allowed")

    register_subscribe_authorizer("executions", _hook)
    assert (
        authorize_subscription(
            "executions:asset:allowed", connection_tenant="t1", connection_user="u1"
        )
        is True
    )
    assert (
        authorize_subscription(
            "executions:asset:denied", connection_tenant="t1", connection_user="u1"
        )
        is False
    )
    # Hook received the authenticated connection tenant/user (not from the channel).
    assert calls[0] == ("executions:asset:allowed", "t1", "u1")


def test_hook_can_enforce_tenant_match():
    # A hook that resolves resource tenant and enforces resource-tenant match
    # (the shape the pipelines domain uses via its authorize_subscribe).
    def _hook(_channel, conn_tenant, _user):
        # resource resolved to tenant 't1'; a t2 connection must be denied.
        resource_tenant = "t1"
        return resource_tenant == conn_tenant

    register_subscribe_authorizer("executions", _hook)
    assert (
        authorize_subscription(
            "executions:execution:e1", connection_tenant="t1", connection_user="u1"
        )
        is True
    )
    assert (
        authorize_subscription(
            "executions:execution:e1", connection_tenant="t2", connection_user="u1"
        )
        is False
    )
