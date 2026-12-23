"""Every API route a domain declares must appear in the authorizer's route table.

This test exists because the failure it catches is silent, total, and has now
happened at least four times in this repository. The authorizer is fail-closed:
``get_required_permission`` returns ``"NOT_FOUND"`` for an unmapped route and the
edge denies with 403 before the handler is ever entered. So forgetting a line in
``route_permissions.py`` does not degrade a feature — it removes it, for every
caller including a platform administrator, while the code, the tests, the deploy,
and the CloudFormation output all still look completely healthy.

``route_permissions.py`` itself records the previous occurrences in comments
("Previously UNMAPPED → NOT_FOUND → fail-closed DENY (403) ... so the whole
Platform Config surface 403'd"), and ``require_observability_access`` in
platform_ops predicted the next one: "A route added without a table entry fails
closed here rather than being open ... since the table is the easier of the two
to forget." Both were written after the fact. Neither could prevent a recurrence,
because nothing compared the routes that exist to the routes that are mapped.
This does.

Routes are read statically from the ``@app.<verb>("...")`` decorators rather than
by importing the handlers, so the check needs no AWS environment and cannot be
defeated by an import-time failure in an unrelated domain.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from route_permissions import get_required_permission

_BACKEND_SRC = Path(__file__).resolve().parents[2] / "src"

_DECORATOR = re.compile(
    r"""@app\.(get|post|put|patch|delete)\(\s*["']([^"']+)["']""",
    re.VERBOSE,
)

# Routes that are intentionally absent from the table. Being unmapped is their
# authorization design, not an oversight, so each entry must say why.
#
# Keep this list empty by default. An entry here means "a JWT can never reach
# this route", which is only a safe thing to want when some *other* mechanism
# admits the intended caller. If you cannot name that mechanism, the route needs
# a table entry instead.
# It is currently EMPTY, which is the intended steady state. Its one entry was
# ``POST /internal/migrations/*/batch`` (AWS_IAM at API Gateway, invoke pinned by
# resource policy to the migration coordinator's execution role); that route was removed
# with the V1 migration subsystem, so no route now relies on table-absence for its
# authorization.
_INTENTIONALLY_UNMAPPED: dict[tuple[str, str], str] = {}


def _declared_routes() -> list[tuple[str, str, str]]:
    """Return ``(method, normalized_path, source_file)`` for every declared route."""
    found: list[tuple[str, str, str]] = []
    for path in sorted(_BACKEND_SRC.glob("*/api/**/*.py")):
        if "__pycache__" in path.parts:
            continue
        for match in _DECORATOR.finditer(path.read_text(encoding="utf-8")):
            method = match.group(1).upper()
            # Powertools declares path params as <name>; the table wildcards them.
            normalized = re.sub(r"<[^>]+>", "*", match.group(2)).lstrip("/")
            found.append((method, normalized, str(path.relative_to(_BACKEND_SRC))))
    return found


class TestRoutePermissionCoverage:
    def test_some_routes_were_discovered(self) -> None:
        """Guard the guard.

        A regex that silently stops matching would turn this whole file into a
        test that always passes, which is worse than not having it: it would
        report the invariant as held while checking nothing.
        """
        assert len(_declared_routes()) > 400

    def test_every_declared_route_is_mapped_or_documented(self) -> None:
        unmapped = [
            (method, path, source)
            for method, path, source in _declared_routes()
            if get_required_permission(method, path) == "NOT_FOUND"
            and (method, path) not in _INTENTIONALLY_UNMAPPED
        ]

        assert not unmapped, (
            "These routes are declared but absent from ROUTE_PERMISSIONS, so the "
            "authorizer will deny them 403 for every caller before the handler "
            "runs:\n"
            + "\n".join(f"  {m:6s} {p:<50s} ({s})" for m, p, s in sorted(unmapped))
            + "\n\nAdd an entry to route_permissions.py (matching the scope the "
            "handler itself gates on), or, if the route is deliberately "
            "unreachable by JWT, add it to _INTENTIONALLY_UNMAPPED with the "
            "mechanism that admits its real caller."
        )

    def test_documented_exceptions_are_still_unmapped(self) -> None:
        """An exception that stops being an exception must be removed.

        If someone later maps one of these, the allowlist entry becomes a stale
        claim that a route is IAM-only when it is now reachable by capability —
        exactly the kind of drift that makes an allowlist dangerous.

        The allowlist may legitimately be empty (every route is mapped), so this
        loops over it instead of parametrizing: an empty set passes, it does not skip.
        """
        stale = [
            (method, path)
            for method, path in sorted(_INTENTIONALLY_UNMAPPED)
            if get_required_permission(method, path) != "NOT_FOUND"
        ]
        assert not stale, (
            f"{stale} are in _INTENTIONALLY_UNMAPPED but now resolve to a "
            "permission. Delete the allowlist entries."
        )


class TestOutboundPathsAreServedRoutes:
    """Paths our own code CALLS must be paths the API SERVES.

    The coverage test above runs one direction: every route that exists is
    mapped. This runs the other: every path a shared client hardcodes resolves to
    a real route. That direction was missing, and it cost the cost feature its
    prices.

    ``shared_utilities.rates`` asked for ``/v1/pricing/rates``. Nothing serves
    that; the Models domain serves ``/v1/models/pricing/rates``. API Gateway
    answers an unmatched path with 403, ``RatesClient._request`` treats any
    failure as "no rate published", and the caller faithfully records
    PRICING_UNAVAILABLE. So the entire pricing path worked, reported no errors,
    and priced everything at zero. Its own unit test asserted the wrong path,
    because it pinned the client's constant instead of the server's contract.
    """

    def test_the_rates_client_asks_for_a_route_that_exists(self) -> None:
        from shared_utilities.rates import _RATES_PATH

        # The client composes its URL as MEDIALAKE_API_ENDPOINT + _RATES_PATH,
        # and that env var is the full stage URL, so the path itself must not
        # carry a stage segment. Assert both halves: no stage prefix here, and
        # the remainder is a real route.
        assert not _RATES_PATH.startswith("/v1"), (
            f"{_RATES_PATH!r} carries a stage prefix, but MEDIALAKE_API_ENDPOINT "
            "already ends in the stage — the composed URL would be /v1/v1/..., "
            "which API Gateway answers with 403."
        )
        path = _RATES_PATH.lstrip("/")
        assert get_required_permission("GET", path) != "NOT_FOUND", (
            f"shared_utilities.rates requests {_RATES_PATH!r}, which is not a "
            "route in ROUTE_PERMISSIONS. API Gateway answers an unmatched path "
            "with 403, and the rates client reports any failure as 'no rate "
            "published' — so this misconfiguration does not raise, it silently "
            "prices all consumption at zero."
        )

    def test_the_rates_capability_matches_what_callers_are_granted(self) -> None:
        """Pins the route's permission to the grant that must accompany it.

        Reaching this route needs two things: the path (above) and the capability.
        Every service that prices its own cost facts reads rates over SigV4, so its
        registry entry in ``api_stack._seed_service_registry`` must include this
        capability — ``agents-api`` and ``pipeline-node`` both do. The registry is a
        dict inside a CDK stack and cannot be imported here, so this test cannot
        assert the grant directly; what it can do is fail loudly if the route's
        required permission ever changes, which is the moment those grants become
        wrong. An unseeded or under-granted caller gets a 403 that the rates client
        reports as "no rate published", i.e. silently priced at zero.
        """
        from shared_utilities.rates import _RATES_PATH

        assert get_required_permission("GET", _RATES_PATH.lstrip("/")) == "models:read", (
            "The rates route's required permission changed. Update the "
            "'agents-api' and 'pipeline-node' entries in "
            "api_stack._seed_service_registry to match, or their rate lookups "
            "will 403 and every cost fact will be recorded PRICING_UNAVAILABLE."
        )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "assets/a-123/trash"),
        ("POST", "assets/bulk/trash"),
        ("POST", "assets/a-123/restore"),
    ],
)
def test_asset_trash_and_restore_routes_require_assets_delete(method, path):
    """Trashing many is not a broader authority than one; restore is the same authority."""
    assert get_required_permission(method, path) == "assets:delete"


@pytest.mark.parametrize(
    ("method", "path", "permission"),
    [
        ("POST", "assets/a-123/archive", "assets:update"),
        ("POST", "assets/a-123/unarchive", "assets:update"),
        ("GET", "assets/a-123/holds", "assets:read"),
        ("POST", "assets/a-123/holds", "assets:hold"),
        ("POST", "assets/a-123/holds/h1/release", "assets:hold"),
    ],
)
def test_asset_lifecycle_and_hold_routes(method, path, permission):
    assert get_required_permission(method, path) == permission


@pytest.mark.parametrize(
    ("method", "path"),
    [("DELETE", "entities/e-123"), ("POST", "entities/bulk/delete")],
)
def test_both_entity_delete_routes_require_entities_delete(method, path):
    """Deleting many entities is not a broader authority than deleting one."""
    assert get_required_permission(method, path) == "entities:delete"
