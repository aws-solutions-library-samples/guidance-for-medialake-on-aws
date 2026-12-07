"""Property-based test: EventBridge Detail payloads are uniformly snake_case.

**Event payload uniformity**

For every random event published via ``publish_event()`` with a stubbed
EventBridge client, this test asserts that:

* Every top-level key in the captured ``Detail`` JSON payload matches
  ``^[a-z][a-z0-9_]*$`` (snake_case).
* None of the legacy camelCase envelope keys (``eventId``, ``tenantId``,
  ``correlationId``, ``performedBy``) appear in the payload.
* The unconditional envelope keys ``event_id`` and ``timestamp`` are always
  present.
* ``tenant_id``, ``correlation_id``, ``performed_by`` appear iff the
  corresponding request-context value was set.

The test uses a fixed-shape dataclass for the event so hypothesis varies
only the *values* of the fields — not the field names themselves. The
property tested is that uniformity holds under value variation, regardless
of what request-context metadata is set.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from shared_utilities.events import publish_event
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

# ---------------------------------------------------------------------------
# Snake-case validator
# ---------------------------------------------------------------------------

_SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Sentinel camelCase keys that must NEVER appear in a Detail payload
# .
_CAMEL_CASE_SENTINELS = ("eventId", "tenantId", "correlationId", "performedBy")


# ---------------------------------------------------------------------------
# Fixed-shape event dataclass
#
# Per task guard rail: do NOT let hypothesis invent dataclass fields dynamically.
# Fix the shape and vary only the values. This test's property is that
# uniformity holds for ANY values, not that hypothesis can break the shape.
# ---------------------------------------------------------------------------


@dataclass
class ArbitraryEvent:
    """Event dataclass with a fixed snake_case field set.

    The ``source`` and ``detail_type`` fields are consumed by
    ``publish_event()`` as routing metadata (they go into the ``Entry``, not
    into ``Detail``). All other fields flow into the ``Detail`` payload.
    """

    source: str = "media-lake.test"
    detail_type: str = "ArbitraryEvent"
    item_id: str = ""
    payload_str: str = ""
    payload_int: int = 0
    payload_bool: bool = False
    tenant_id: str = ""


# ---------------------------------------------------------------------------
# Fixtures (autouse — run between hypothesis examples too)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_context():
    """Ensure request context is clean before/after each test invocation."""
    clear_request_context()
    yield
    clear_request_context()


@pytest.fixture(autouse=True)
def _reset_client():
    """Reset the module-level events client between test invocations."""
    import shared_utilities.events as events_mod

    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original


# ---------------------------------------------------------------------------
# Property test
# ---------------------------------------------------------------------------


# Hypothesis strategy: arbitrary value-only event, plus optional context metadata.
# None means "unset" for each optional context field so we exercise both branches
# of the envelope-injection guards in publish_event().
_text = st.text(max_size=40)
_none_or_text = st.one_of(st.none(), st.text(min_size=1, max_size=40))


@settings(
    max_examples=150,  # >= 100; margin for shrinking.
    suppress_health_check=[HealthCheck.function_scoped_fixture],
    deadline=None,
)
@given(
    item_id=_text,
    payload_str=_text,
    payload_int=st.integers(min_value=-(2**31), max_value=2**31 - 1),
    payload_bool=st.booleans(),
    event_tenant_id=_text,  # may be "" (no tenant on event)
    ctx_tenant_id=_none_or_text,
    ctx_correlation_id=_none_or_text,
    ctx_user_id=_none_or_text,
)
def test_events_uniform_snake_case(
    item_id: str,
    payload_str: str,
    payload_int: int,
    payload_bool: bool,
    event_tenant_id: str,
    ctx_tenant_id: str | None,
    ctx_correlation_id: str | None,
    ctx_user_id: str | None,
) -> None:
    """Every top-level key in a published Detail payload is snake_case."""
    # Reset the module-level client for this hypothesis example.
    # (The autouse fixture fires once per pytest test function, but hypothesis
    # runs many examples inside that one invocation — so we also reset here.)
    import shared_utilities.events as events_mod

    events_mod._events_client = None
    clear_request_context()

    # Seed the request context with the hypothesized values. An unset
    # (None) value means the corresponding envelope key should NOT be
    # injected,
    set_request_context(
        RequestContext(
            tenant_id=ctx_tenant_id or "",
            correlation_id=ctx_correlation_id or "",
            user_id=ctx_user_id or "",
        )
    )

    event = ArbitraryEvent(
        item_id=item_id,
        payload_str=payload_str,
        payload_int=payload_int,
        payload_bool=payload_bool,
        tenant_id=event_tenant_id,
    )

    with patch("shared_utilities.events._get_client") as mock_get_client:
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        result = publish_event(event, event_bus_name="test-bus")

    # publish_event must return a non-None event id for a valid publish.
    assert result is not None, "publish_event should return an event id"

    # Extract the Detail JSON from the captured put_events call.
    call_args = mock_client.put_events.call_args
    assert call_args is not None, "put_events should have been invoked"
    entries = call_args.kwargs["Entries"] if "Entries" in call_args.kwargs else call_args.args[0]
    assert len(entries) == 1
    detail = json.loads(entries[0]["Detail"])

    # --- Core assertion: all top-level keys are snake_case ---
    non_snake = [k for k in detail if not _SNAKE_CASE_RE.match(k)]
    assert not non_snake, (
        f"Non-snake_case keys in Detail payload: {non_snake!r}; full detail={detail!r}"
    )

    # --- legacy camelCase sentinels must never appear ---
    for sentinel in _CAMEL_CASE_SENTINELS:
        assert sentinel not in detail, (
            f"Legacy camelCase envelope key {sentinel!r} leaked into Detail: {detail!r}"
        )

    # --- event_id and timestamp always present ---
    assert "event_id" in detail, f"event_id missing from envelope: {detail!r}"
    assert "timestamp" in detail, f"timestamp missing from envelope: {detail!r}"

    # --- tenant_id iff context (or event) carries one ---
    # The dataclass always has a tenant_id field (possibly ""), so detail
    # always contains tenant_id regardless of context. The key must still
    # be snake_case (already asserted above). Just confirm the key is there
    # when either the dataclass or the context supplies a non-empty value.
    if event_tenant_id or ctx_tenant_id:
        assert "tenant_id" in detail, (
            f"tenant_id should be present when event or context has one: {detail!r}"
        )

    # --- correlation_id appears iff context set it ---
    if ctx_correlation_id:
        assert detail.get("correlation_id") == ctx_correlation_id, (
            f"correlation_id mismatch: expected {ctx_correlation_id!r}, got {detail!r}"
        )
    else:
        assert "correlation_id" not in detail, (
            f"correlation_id should not be injected when context has none: {detail!r}"
        )

    # --- performed_by appears iff context user_id set ---
    if ctx_user_id:
        assert detail.get("performed_by") == ctx_user_id, (
            f"performed_by mismatch: expected {ctx_user_id!r}, got {detail!r}"
        )
    else:
        assert "performed_by" not in detail, (
            f"performed_by should not be injected when context has no user_id: {detail!r}"
        )
