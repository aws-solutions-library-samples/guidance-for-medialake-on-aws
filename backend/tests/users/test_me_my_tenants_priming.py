"""GET /me/tenants must resolve every tenant's name in ONE cross-domain round trip.

The switcher renders a row per membership, and each row needs a name and branding that
live in the tenants domain. Reading them per row cost one signed request per tenant —
each with its own TLS handshake — where the direct table read it replaced cost a single
query. That is a latency regression introduced by respecting the domain boundary, and
priming is what pays it back.

So this is a performance CONTRACT, asserted structurally: the route must hand every id
it is about to render to ``prime_tenant_displays`` before the loop, and it must do so
once. Nothing about the rendered output would change if priming were deleted — the
per-id fallback returns identical names — which is exactly why it needs a test. The
only symptom of a regression is that the switcher gets slower.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, call, patch

import routes.me_tenants as tenants_route  # noqa: E402


def _ctx(user_id="u-1"):
    c = MagicMock()
    c.user_id = user_id
    c.tenant_id = None
    c.email = "u-1@example.com"
    return c


def _repo_with(tenant_ids, active=None):
    repo = MagicMock()
    repo.get_user_memberships.return_value = [
        {"tenant_id": tid, "role": "viewer", "joined_at": "2026-01-01T00:00:00Z"}
        for tid in tenant_ids
    ]
    repo.get_active_tenant.return_value = {"tenant_id": active} if active else None
    repo.get_tenant.side_effect = lambda tid: {
        "id": tid,
        "name": f"Name of {tid}",
        "isDefault": False,
        "branding": {"logoUrl": None, "primaryColor": None, "appName": None},
    }
    return repo


def _invoke(repo):
    with (
        patch.object(tenants_route, "_repository", repo),
        patch.object(tenants_route, "get_current_context", return_value=_ctx()),
    ):
        response = tenants_route.get_my_tenants()
    return json.loads(response.body) if hasattr(response, "body") else response


def test_it_primes_every_tenant_it_is_about_to_render():
    repo = _repo_with(["a", "b", "c"])

    _invoke(repo)

    repo.prime_tenant_displays.assert_called_once()
    primed = repo.prime_tenant_displays.call_args[0][0]
    assert sorted(primed) == ["a", "b", "c"], (
        f"primed {primed}; every id about to be rendered must be in the single batch, "
        "or the rows left out each cost their own round trip"
    )


def test_it_primes_before_reading_any_tenant():
    # Ordering is the whole mechanism: priming after the loop would issue the batch
    # request AND N per-id requests, which is worse than not batching at all.
    repo = _repo_with(["a", "b"])
    order = []
    repo.prime_tenant_displays.side_effect = lambda ids: order.append("prime")
    repo.get_tenant.side_effect = lambda tid: (
        order.append(f"get:{tid}") or {"name": f"Name of {tid}"}
    )

    _invoke(repo)

    assert order[0] == "prime", f"call order was {order}; prime must come first"
    assert order.count("prime") == 1


def test_it_primes_once_regardless_of_membership_count():
    repo = _repo_with([f"t{i}" for i in range(25)])

    _invoke(repo)

    assert repo.prime_tenant_displays.call_count == 1


def test_the_rows_still_carry_the_resolved_names():
    # The optimisation must not change the answer.
    repo = _repo_with(["a", "b"], active="a")

    body = _invoke(repo)

    # json_response wraps a list under data.items (the platform list envelope).
    rows = body["data"]["items"]
    assert [row["name"] for row in rows] == ["Name of a", "Name of b"]
    assert [row["isActive"] for row in rows] == [True, False]


def test_a_user_with_no_memberships_primes_nothing_and_renders_nothing():
    repo = _repo_with([])

    body = _invoke(repo)

    assert body["data"]["items"] == []
    # An empty prime is harmless, but it must not make a request; the repository method
    # short-circuits on an empty list, so either not-called or called-with-[] is fine.
    if repo.prime_tenant_displays.called:
        assert repo.prime_tenant_displays.call_args == call([])
