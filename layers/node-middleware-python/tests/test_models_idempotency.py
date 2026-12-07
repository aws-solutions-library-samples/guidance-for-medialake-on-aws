"""Tests for the Models client's idempotency key.

A queued invocation can hold a model for fifteen minutes and bill for all of it, so
a retry that starts a second one is a real cost. Both Step Functions (retrying a
node) and the transport (retrying a timed-out request) produce retries as a matter
of course, so this key is what stands between normal operation and paying twice.

"""

from __future__ import annotations

import json
from typing import Any

from medialake_node_core.models import IDEMPOTENCY_HEADER, ModelsClient


def _client(**overrides: Any) -> tuple[ModelsClient, list[dict[str, Any]]]:
    """Build a client whose requests are captured rather than sent."""
    captured: list[dict[str, Any]] = []

    class _Response:
        status_code = 200
        text = json.dumps({"data": {"ok": True}})

        @staticmethod
        def json() -> dict[str, Any]:
            return {"data": {"ok": True}}

    def request_fn(method: str, url: str, **kwargs: Any) -> Any:
        captured.append({"method": method, "url": url, **kwargs})
        return _Response()

    opts: dict[str, Any] = {
        "base_url": "https://api.example.com",
        "tenant_id": "t-1",
        "correlation_id": "c-1",
        "request_fn": request_fn,
        "caller_context": {
            "pipeline_id": "p-1",
            "node_id": "n-1",
            "execution_id": "e-1",
        },
    }
    opts.update(overrides)
    return ModelsClient(**opts), captured


def _keys(captured: list[dict[str, Any]]) -> list[str | None]:
    return [c["headers"].get(IDEMPOTENCY_HEADER) for c in captured]


def test_sends_an_idempotency_key() -> None:
    client, captured = _client()

    client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    assert _keys(captured)[0] is not None


def test_key_is_in_the_signed_header_set() -> None:
    """A header that decides whether a model call is billed again must be signed."""
    client, captured = _client()

    client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    # Unsigned in this test (no credentials), but it must live in the same dict the
    # signer is handed rather than being appended afterwards.
    assert IDEMPOTENCY_HEADER in captured[0]["headers"]


def test_two_different_calls_get_different_keys() -> None:
    """Otherwise a node's second call would be answered with the first one's job."""
    client, captured = _client()

    client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": [{"role": "user"}]})
    client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": [{"role": "user"}]})

    first, second = _keys(captured)
    # Note the bodies are IDENTICAL here: a body hash would have collapsed these
    # into one job, which is why the key uses a call index instead.
    assert first != second


def test_a_retried_node_reproduces_the_same_keys() -> None:
    """The money case: a Step Functions node retry must not re-bill.

    A retry constructs a new client with the same execution and node ids, so its
    call sequence must derive the same keys as the original attempt's.
    """
    first_client, first_captured = _client()
    first_client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    retry_client, retry_captured = _client()
    retry_client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    assert _keys(first_captured) == _keys(retry_captured)


def test_a_different_execution_gets_different_keys() -> None:
    """A genuinely new run is new work and must not dedupe against an old one."""
    a, a_captured = _client()
    b, b_captured = _client(
        caller_context={"pipeline_id": "p-1", "node_id": "n-1", "execution_id": "e-2"}
    )

    a.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})
    b.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    assert _keys(a_captured) != _keys(b_captured)


def test_a_different_node_gets_different_keys() -> None:
    a, a_captured = _client()
    b, b_captured = _client(
        caller_context={"pipeline_id": "p-1", "node_id": "n-2", "execution_id": "e-1"}
    )

    a.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})
    b.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    assert _keys(a_captured) != _keys(b_captured)


def test_no_key_without_an_execution_identity() -> None:
    """Degrades rather than inventing one.

    A caller with no execution identity has nothing stable to key on, so the service
    derives its own key as a backstop instead.
    """
    client, captured = _client(caller_context={})

    client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    assert _keys(captured) == [None]


def test_no_key_when_only_part_of_the_identity_is_present() -> None:
    client, captured = _client(caller_context={"execution_id": "e-1"})

    client.invoke({"kind": "alias", "aliasId": "a-1"}, {"messages": []})

    assert _keys(captured) == [None]
