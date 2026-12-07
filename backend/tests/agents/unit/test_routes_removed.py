"""The routes this change removes are no longer served.

The legacy invoke / task-prepare / task-completion / invocation-completion /
invocation-read / selectable / lifecycle-action / history / cost-facts routes
leave with their handlers (ISPEC "What lands in the change"). Powertools answers
an unrouted path with 404, so a request to any removed path must not reach a
handler. The canonical run-contract routes above replace them.
"""

from __future__ import annotations

import pytest

REMOVED = [
    ("POST", "/agents/a-1/invoke"),
    ("POST", "/agents/a-1/actions"),
    ("POST", "/agents/tasks/inv-1/completion"),
    ("POST", "/agents/invocations/inv-1/completion"),
    ("GET", "/agents/selectable"),
    ("GET", "/agents/sessions/s-1/history"),
    ("POST", "/agents/a-1/cost-facts"),
]


@pytest.mark.parametrize(("method", "path"), REMOVED)
def test_removed_route_not_served(invoke, agents_backend, claims, method, path):
    resp = invoke(method, path, claims=claims(tenant="t-1", user="u-1"))
    assert resp["statusCode"] == 404, f"{method} {path} should be unrouted (removed)"
