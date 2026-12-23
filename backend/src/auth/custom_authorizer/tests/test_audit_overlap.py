"""The authorization audit overlaps the permit path and is joined, bounded, before return.

The audit ``PutEvents`` runs on ``handler._AUDIT_EXECUTOR`` from the moment a
decision is final, so it overlaps grants resolution and policy generation. Every
path waits for it (at most ``AUDIT_JOIN_TIMEOUT_SECONDS``) before returning, so the
container is not frozen mid-call, and an emission failure never changes the
decision. These drive the real handler with the IAM strategy stubbed as in
``test_handler_run_contract.py``.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import patch

import handler as handler_mod

from .signed_identity import CONTEXT, IDENTITY_HEADERS
from .test_handler_api_key_resource_scope import _effect, _FakeLambdaContext
from .test_handler_run_contract import _BASE, _strategy


def _event(method_path: str) -> dict:
    return {
        "type": "REQUEST",
        "methodArn": f"{_BASE}/{method_path}",
        "headers": {
            "Authorization": (
                "AWS4-HMAC-SHA256 Credential=AKIA.../..., SignedHeaders=host, Signature=x"
            ),
            "X-Source-Service": "pipeline-node",
            "X-Tenant-ID": "t1",
            **IDENTITY_HEADERS,
        },
        "requestContext": {**CONTEXT, "identity": {"sourceIp": "10.0.0.1"}},
    }


def _invoke(method_path: str, *, emit, grants=lambda **_kwargs: "[]") -> dict:
    with (
        patch.object(handler_mod, "STRATEGIES", [_strategy()]),
        patch.object(handler_mod, "emit_authorization_decision", emit),
        patch("grants_resolver.resolve_grants_context_field", grants),
        patch.dict("os.environ", {"AUDIT_MIN_SEVERITY": "info"}),
    ):
        return handler_mod.handler(_event(method_path), _FakeLambdaContext())


def test_a_permit_is_audited_once_and_the_audit_overlaps_grants_resolution():
    started = threading.Event()
    calls: list[dict] = []

    def emit(detail):
        calls.append(detail)
        started.set()

    def grants(**_kwargs):
        # The audit was started before grants resolution: it runs while this waits.
        assert started.wait(timeout=2), "audit did not start before grants resolution"
        return "[]"

    response = _invoke("POST/agents/tasks", emit=emit, grants=grants)

    assert _effect(response) == "Allow"
    assert len(calls) == 1
    assert calls[0]["decision"] == "Allow"


def test_a_deny_is_audited_once_before_the_handler_returns():
    calls: list[dict] = []
    response = _invoke("GET/agents/tasks", emit=calls.append)

    assert _effect(response) == "Deny"
    assert len(calls) == 1
    assert calls[0]["decision"] == "Deny"


def test_a_slow_put_events_holds_the_request_only_up_to_the_bound():
    release = threading.Event()
    done = threading.Event()

    def slow_emit(_detail):
        release.wait(timeout=5)
        done.set()

    began = time.monotonic()
    try:
        response = _invoke("POST/agents/tasks", emit=slow_emit)
        elapsed = time.monotonic() - began
    finally:
        release.set()

    assert _effect(response) == "Allow"
    assert elapsed < handler_mod.AUDIT_JOIN_TIMEOUT_SECONDS + 1.0
    # The emission is not abandoned: it finishes on the audit thread.
    assert done.wait(timeout=5)


def test_a_failed_emission_never_changes_the_decision():
    def boom(_detail):
        raise RuntimeError("EventBridge unavailable")

    assert _effect(_invoke("POST/agents/tasks", emit=boom)) == "Allow"
    assert _effect(_invoke("GET/agents/tasks", emit=boom)) == "Deny"


def test_the_join_waits_for_a_fast_emission():
    """The audit completes before the handler returns, so a freeze cannot lose it."""
    calls: list[dict] = []

    def emit(detail):
        time.sleep(0.05)
        calls.append(detail)

    _invoke("POST/agents/tasks", emit=emit)
    assert len(calls) == 1


def test_the_join_bound_is_250_ms():
    assert handler_mod.AUDIT_JOIN_TIMEOUT_SECONDS == 0.25
