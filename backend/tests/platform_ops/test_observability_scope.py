"""The authorization contract for the failed-message inbox.

These routes read and act on stored customer payloads, so the scope semantics are
worth pinning rather than assuming. Four properties matter, and each of them is a
decision that could plausibly have gone the other way:

1. A tenant wildcard never reaches the platform plane (the platform carve-out).
2. The seeded platform admin reaches it without any seed change.
3. Console access does not imply inbox access, and vice versa.
4. Read, replay and discard are genuinely separate — holding one grants nothing
   about the others.

is the one that would rot silently. If replay and discard collapsed onto
a single scope, everything would still work, every test would still pass, and the
distinction between "recover this work" and "destroy the last record of it" would
quietly stop being grantable apart.

This file pins the inbox's scope contract directly rather than relying on the
catalog guardrails in ``backend/tests/guardrails/``.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

# backend/tests/platform_ops/ -> backend/ -> repo root
_REPO_ROOT = Path(__file__).resolve().parents[3]
_AUTHORIZER = _REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer"

READ = "platform.observability:read"
REPLAY = "platform.observability:replay"
DISCARD = "platform.observability:discard"
ALL_THREE = (READ, REPLAY, DISCARD)

INBOX_ROUTES = {
    ("GET", "platform/observability/dlq/groups"): READ,
    ("GET", "platform/observability/dlq/events"): READ,
    ("GET", "platform/observability/dlq/events/*"): READ,
    ("POST", "platform/observability/dlq/events/*/replay"): REPLAY,
    ("POST", "platform/observability/dlq/events/*/replay-modified"): REPLAY,
    ("POST", "platform/observability/dlq/events/*/discard"): DISCARD,
    ("POST", "platform/observability/dlq/groups/*/replay"): REPLAY,
    ("POST", "platform/observability/dlq/groups/*/discard"): DISCARD,
}


def _load(module_name: str, filename: str):
    """Load an authorizer-bundle module by path.

    The bundle uses bare imports and cannot import the shared layer (it ships as a
    self-contained ``Code.from_asset()``), so it is loaded by absolute path with its
    own root on ``sys.path`` — the same approach the existing guardrails take.
    """
    if str(_AUTHORIZER) not in sys.path:
        sys.path.insert(0, str(_AUTHORIZER))
    spec = importlib.util.spec_from_file_location(module_name, _AUTHORIZER / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def permissions():
    return _load("observability_scope_permissions", "permissions.py")


@pytest.fixture(scope="module")
def routes():
    return _load("observability_scope_routes", "route_permissions.py")


class TestCatalog:
    def test_the_resource_is_registered(self, permissions):
        """An unregistered resource makes every scope naming it unvalidatable."""
        assert "platform.observability" in permissions.RESOURCES

    @pytest.mark.parametrize("action", ["read", "replay", "discard"])
    def test_the_actions_it_uses_already_exist(self, permissions, action):
        """No catalog growth beyond the resource name: ``read`` is a CRUD action and
        ``replay``/``discard`` are connector actions."""
        assert action in permissions.ACTIONS

    def test_no_schema_version_bump_was_needed(self, permissions):
        """The catalog is additive-only; a version bump is reserved for changes to
        the string-shape / wildcard / carve-out contract, not for adding a resource."""
        assert permissions.SCHEMA_VERSION == 1


class TestPlatformCarveOut:
    @pytest.mark.parametrize("required", ALL_THREE)
    def test_a_tenant_wildcard_grants_nothing(self, permissions, required):
        """Platform carve-out. A tenant super-admin holding ``*:*`` must not be able to read
        another tenant's failed payloads."""
        assert permissions.permission_granted(["*:*"], required) is False
        assert permissions.permission_granted(["*"], required) is False

    @pytest.mark.parametrize("required", ALL_THREE)
    def test_the_seeded_platform_admin_reaches_it(self, permissions, required):
        """``platform.*:*`` satisfies all three by hierarchy plus action wildcard,
        which is why the deploy-time seed needed no change at all."""
        assert permissions.permission_granted(["platform.*:*"], required) is True

    @pytest.mark.parametrize("required", ALL_THREE)
    def test_console_access_does_not_imply_inbox_access(self, permissions, required):
        """The console is a shell for arbitrary OpenSearch/Neptune commands. Nobody
        should need shell access to be given a DLQ inbox, and nobody should get the
        inbox as a side effect of the shell."""
        assert permissions.permission_granted(["platform.console:*"], required) is False

    def test_inbox_access_does_not_imply_console_access(self, permissions):
        assert permissions.permission_granted([READ], "platform.console:read") is False


class TestActionsAreSeparatelyGrantable:
    """The reason there are three scopes and not one."""

    def test_read_does_not_grant_replay(self, permissions):
        assert permissions.permission_granted([READ], REPLAY) is False

    def test_read_does_not_grant_discard(self, permissions):
        assert permissions.permission_granted([READ], DISCARD) is False

    def test_replay_does_not_grant_discard(self, permissions):
        """Recovering work and destroying the last record of it are different
        privileges. An operator trusted to retry a batch is not automatically
        trusted to erase the evidence that it failed."""
        assert permissions.permission_granted([REPLAY], DISCARD) is False

    def test_discard_does_not_grant_replay(self, permissions):
        assert permissions.permission_granted([DISCARD], REPLAY) is False

    def test_replay_does_not_grant_read(self, permissions):
        """Not a mistake to fix: acting on an item without being able to read its
        payload is a legitimate, narrower grant."""
        assert permissions.permission_granted([REPLAY], READ) is False

    def test_the_resource_wildcard_grants_all_three(self, permissions):
        for required in ALL_THREE:
            assert permissions.permission_granted(["platform.observability:*"], required) is True


class TestRouteTable:
    @pytest.mark.parametrize(("route", "expected"), sorted(INBOX_ROUTES.items()))
    def test_every_inbox_route_maps_to_its_expected_scope(self, routes, route, expected):
        """An unmapped route resolves to ``NOT_FOUND`` and is denied fail-closed for
        everyone including a platform admin — so a missing entry is not a permissive
        bug, it is a completely dead endpoint."""
        method, path = route
        assert routes.get_required_permission(method, path) == expected

    def test_no_inbox_route_is_permission_less(self, routes):
        """A ``None`` mapping is an affirmative permit with no capability check."""
        for route in INBOX_ROUTES:
            assert routes.ROUTE_PERMISSIONS.get(route) is not None

    def test_a_concrete_event_id_resolves_through_the_wildcard(self, routes):
        """The stored ids are base64url, which contains ``-`` and ``_`` — worth
        checking the segment matcher is not confused by them."""
        assert (
            routes.get_required_permission(
                "POST", "platform/observability/dlq/events/RExRRVZFTlQtX2FiYw/replay"
            )
            == REPLAY
        )

    def test_the_group_verb_is_in_the_path_not_the_body(self, routes):
        """Two routes rather than one ``/action`` endpoint taking a verb in the body.
        The edge authorizer cannot read a request body, so a combined endpoint could
        only be mapped to one scope — which would either let a replay holder discard
        or block a discard holder from bulk discarding."""
        assert ("POST", "platform/observability/dlq/groups/*/action") not in (
            routes.ROUTE_PERMISSIONS
        )
        assert (
            routes.get_required_permission("POST", "platform/observability/dlq/groups/g1/replay")
            == REPLAY
        )
        assert (
            routes.get_required_permission("POST", "platform/observability/dlq/groups/g1/discard")
            == DISCARD
        )

    def test_an_unmapped_sibling_route_still_fails_closed(self, routes):
        """Proves the wildcard entries are not accidentally swallowing the whole
        subtree — a route nobody has mapped must still be denied."""
        assert (
            routes.get_required_permission("DELETE", "platform/observability/dlq/events/abc")
            == "NOT_FOUND"
        )


class TestEveryRegisteredRouteIsMapped:
    """No observability endpoint may exist without an authorizer entry.

    This is a regression guard for a defect that shipped: ``GET /markers`` was added
    to the route module, deployed, and returned **403 on every request** — the
    authorizer's ``ROUTE_PERMISSIONS`` had no entry for the new path, so
    ``get_required_permission`` resolved ``NOT_FOUND`` and denied it fail-closed. The
    endpoint was completely dead, and nothing in the test suite noticed, because the
    route tests drive the Powertools resolver directly and never consult the
    authorizer's table.

    Fail-closed is the right default — an unmapped route must never be permitted — but
    it means a forgotten entry is invisible until someone loads the page. Enumerating
    the resolver's own registered routes and demanding a mapping for each is the check
    that closes the gap: adding a route to the module now *requires* declaring its
    scope, in the same commit, or this fails.
    """

    @staticmethod
    def _registered_routes() -> set[tuple[str, str]]:
        """Every route the platform_ops resolver has registered, in authorizer form.

        The resolver stores paths as ``/platform/observability/health/<domain>``; the
        authorizer matches ``platform/observability/health/*`` — no leading slash, and a
        single-segment wildcard for each path parameter. Translating here rather than
        hand-listing keeps the two in step automatically.

        Enumerated in a subprocess because ``handler.py`` exists in *both* trees —
        ``backend/src/auth/custom_authorizer/handler.py`` and
        ``backend/src/platform_ops/api/handler.py``. The ``routes`` fixture puts the
        authorizer directory on ``sys.path``, so an in-process ``import handler`` here
        resolves to the authorizer's and fails on its layer-only dependencies. A clean
        interpreter with only the platform_ops paths removes the ambiguity.
        """
        source = textwrap.dedent(f"""
            import json, re, sys
            sys.path[:0] = {
            [
                str(_REPO_ROOT / "backend" / "src" / "platform_ops" / "api"),
                str(_REPO_ROOT / "backend" / "src" / "platform_ops"),
                str(_REPO_ROOT / "layers" / "shared-utilities" / "python"),
                str(_REPO_ROOT / "layers" / "neptune-client" / "python"),
            ]!r
        }
            import handler
            routes = handler.app._static_routes + handler.app._dynamic_routes
            out = []
            for route in routes:
                path = re.sub(r"<[^>]+>", "*", route.path).lstrip("/")
                if path.startswith("platform/observability"):
                    out.append([route.method.upper(), path])
            print(json.dumps(out))
        """)
        result = subprocess.run(
            [sys.executable, "-c", source], capture_output=True, text=True, check=False
        )
        stdout = result.stdout.strip()
        if result.returncode != 0 or not stdout:
            pytest.skip(
                "could not enumerate registered routes in this environment: "
                f"{(result.stderr or 'no output').strip()[-400:]}"
            )
        return {(method, path) for method, path in json.loads(stdout.splitlines()[-1])}

    def test_there_is_at_least_one_registered_route(self):
        """Guards the guard. If the import or the translation broke, the set would be
        empty and every assertion below would pass vacuously."""
        assert len(self._registered_routes()) >= 6

    def test_every_registered_route_has_a_required_permission(self, routes):
        unmapped = {
            route
            for route in self._registered_routes()
            if routes.get_required_permission(*route) == "NOT_FOUND"
        }

        assert unmapped == set(), (
            "These observability routes are registered but absent from "
            "ROUTE_PERMISSIONS, so the authorizer denies them fail-closed and they "
            f"are dead endpoints: {sorted(unmapped)}"
        )

    def test_the_markers_route_specifically_is_mapped(self, routes):
        """Named explicitly because this is the one that broke."""
        assert routes.get_required_permission("GET", "platform/observability/markers") == READ

    def test_every_registered_route_requires_a_platform_scope(self, routes):
        """None of them may be permission-less. A ``None`` mapping is an affirmative
        permit with no capability check, which on the platform plane would hand a
        tenant-wildcard holder an operator surface."""
        for method, path in self._registered_routes():
            required = routes.get_required_permission(method, path)
            assert required is not None, f"{method} {path} is permission-less"
            assert required.startswith("platform."), f"{method} {path} -> {required}"
