"""The authorizer and the shared signing helper agree on the relayed on-behalf-of context.

The authorizer bundle cannot import ``shared_utilities`` (layer isolation), so it carries its own
header names, team-id alphabet and cap. Services that relay a user's teams and admin flag build
the headers with ``shared_utilities.service_signing``. If the two drift, a relayed team is refused
(401) or silently narrowed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER = Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer"


@pytest.fixture
def authorizer_module():
    sys.path.insert(0, str(_AUTHORIZER))
    try:
        for name in ("strategies.iam_strategy", "strategies", "models"):
            sys.modules.pop(name, None)
        from strategies import iam_strategy  # noqa: PLC0415

        yield iam_strategy
    finally:
        sys.path.remove(str(_AUTHORIZER))
        for name in ("strategies.iam_strategy", "strategies", "models"):
            sys.modules.pop(name, None)


def test_header_names_and_cap_match(authorizer_module):
    from shared_utilities import service_signing as shared

    assert authorizer_module.ON_BEHALF_OF_TEAMS_HEADER == shared.ON_BEHALF_OF_TEAMS_HEADER
    assert authorizer_module.ON_BEHALF_OF_ADMIN_HEADER == shared.ON_BEHALF_OF_ADMIN_HEADER
    assert authorizer_module.MAX_ON_BEHALF_OF_TEAMS == shared.MAX_ON_BEHALF_OF_TEAMS


@pytest.mark.parametrize(
    "value",
    [
        "team-a",
        "team-a,team-b",
        " team-a , team-a ",
        "",
        "a b",
        "a;b",
        "-x",
        "x" * 129,
        "ok," + "y" * 200,
    ],
)
def test_both_parsers_accept_and_refuse_the_same_values(authorizer_module, value):
    from shared_utilities import service_signing as shared

    def outcome(parse):
        try:
            return parse(value)
        except ValueError:
            return ValueError

    assert outcome(authorizer_module.parse_on_behalf_of_teams) == outcome(
        shared.parse_on_behalf_of_teams
    )


def test_what_the_helper_emits_the_authorizer_accepts(authorizer_module):
    from shared_utilities.service_signing import (
        ON_BEHALF_OF_TEAMS_HEADER,
        on_behalf_of_context_headers,
    )

    teams = [f"team-{i}" for i in range(80)] + ["bad id", "also,bad", "team-1"]
    emitted = on_behalf_of_context_headers(teams)[ON_BEHALF_OF_TEAMS_HEADER]
    parsed = authorizer_module.parse_on_behalf_of_teams(emitted)
    assert parsed == [f"team-{i}" for i in range(50)]
