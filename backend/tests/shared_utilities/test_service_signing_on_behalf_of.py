"""The relayed on-behalf-of context headers: what a service puts on a signed call."""

from __future__ import annotations

import pytest

from shared_utilities.service_signing import (
    MAX_ON_BEHALF_OF_TEAMS,
    on_behalf_of_context_headers,
    parse_on_behalf_of_teams,
)


def test_nothing_to_relay_adds_no_headers():
    assert on_behalf_of_context_headers() == {}
    assert on_behalf_of_context_headers([], is_tenant_admin=False) == {}


def test_teams_are_joined_deduplicated_and_unsafe_ids_dropped():
    headers = on_behalf_of_context_headers(["a", "b", "a", "x y", "p,q", "", None, 3])
    assert headers == {"X-On-Behalf-Of-Teams": "a,b"}


def test_the_admin_flag_is_only_ever_true():
    assert on_behalf_of_context_headers([], is_tenant_admin=True) == {
        "X-On-Behalf-Of-Admin": "true"
    }


def test_the_team_list_is_capped_at_what_the_authorizer_accepts():
    headers = on_behalf_of_context_headers([f"t{i}" for i in range(MAX_ON_BEHALF_OF_TEAMS + 10)])
    assert len(headers["X-On-Behalf-Of-Teams"].split(",")) == MAX_ON_BEHALF_OF_TEAMS


def test_parse_round_trips_and_refuses_the_malformed():
    assert parse_on_behalf_of_teams("a, b,a,,") == ["a", "b"]
    for bad in ("a b", "a;b", "é", "-a"):
        with pytest.raises(ValueError):
            parse_on_behalf_of_teams(bad)
    with pytest.raises(ValueError):
        parse_on_behalf_of_teams(",".join(f"t{i}" for i in range(MAX_ON_BEHALF_OF_TEAMS + 1)))
