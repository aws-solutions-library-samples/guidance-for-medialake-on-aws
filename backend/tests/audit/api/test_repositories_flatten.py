"""Parity: the API's DDB-fallback flattening must match the index worker's.

A single event can be served from either store (the index, or DynamoDB when the
index misses). If the two flatteners disagree, the same event renders
differently depending on which store answered — so this pins them to each
other, input by input, rather than each to its own expectations.
"""

import pytest

from audit.api.repositories import _flatten
from audit.workers.index_audit_events.search_gateway import _flatten_activity

ACTIVITY = {
    "actor": {"id": "user:u-1", "type": "user", "label": "Jane Doe"},
    "action": "deleted",
    "resource": {"type": "asset", "id": "a-99", "label": "clip.mp4"},
    "severity": "warning",
}


@pytest.mark.parametrize(
    "detail",
    [
        {"activity": ACTIVITY},
        # Un-annotated event with an envelope actor: the deprecation fallback.
        {"performed_by": "user:u-9", "foo": "bar"},
        # Un-annotated event with nothing to fall back on.
        {},
        # Severity outside the four levels is clamped, not passed through.
        {"activity": {**ACTIVITY, "severity": "shocking"}},
        # Partial activity blocks.
        {"activity": {"actor": {"label": "no id"}}},
        {"activity": {"action": "updated"}},
        {"activity": {**ACTIVITY, "resource": {"id": "r-1"}}},
    ],
)
def test_api_fallback_flatten_matches_the_index_worker(detail):
    assert _flatten(detail) == _flatten_activity(detail)
