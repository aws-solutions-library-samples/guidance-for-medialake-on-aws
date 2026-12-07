"""Executions subscribe-authorizer hook — the channel-scope allowlist.

The shared authorizer fails closed for any scope the hook does not name, so a
scope missing here is a live view that can never subscribe (403 on every
attempt, with no server-side error to find). Pinned per scope so a new channel
family — ``correlation`` (news-persona decomposition, E-5) being the latest —
is a deliberate line here rather than a surprise in the browser console.
"""

from __future__ import annotations

import pytest

from authz import executions
from transport.authorizer import authorize_subscription, clear_registry

TENANT = "t-1"
USER = "u-1"


@pytest.fixture
def wired():
    clear_registry()
    executions.register()
    yield
    clear_registry()


@pytest.mark.parametrize(
    "scope", ["execution", "pipeline", "asset", "tenant", "rungroup", "correlation"]
)
def test_every_executions_scope_is_subscribable_by_a_tenant_member(wired, scope):
    channel = f"executions:{scope}:{TENANT if scope == 'tenant' else 'x-1'}"
    assert authorize_subscription(channel, connection_tenant=TENANT, connection_user=USER)


def test_correlation_channel_carries_the_story_id(wired):
    assert authorize_subscription(
        "executions:correlation:corr-abc", connection_tenant=TENANT, connection_user=USER
    )


def test_unknown_scope_is_denied(wired):
    assert not authorize_subscription(
        "executions:secret:x", connection_tenant=TENANT, connection_user=USER
    )


def test_missing_tenant_is_denied(wired):
    assert not authorize_subscription(
        "executions:correlation:corr-abc", connection_tenant="", connection_user=USER
    )


def test_malformed_channel_is_denied(wired):
    assert not authorize_subscription("executions", connection_tenant=TENANT, connection_user=USER)
