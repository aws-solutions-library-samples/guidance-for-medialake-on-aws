"""Edge-authorizer mappings for the runtime admin routes (``modelctl-api``, task 1.0c).

Runtime models: ``GET /models/runtime/locations*`` is
``platform.locations:read`` and ``GET /models/runtime/drivers`` is
``platform.models:read``, both in the platform carve-out, so a tenant ``*:*`` (which
grants every non-platform scope) is refused on each route while the explicit scope and
``platform.*:*`` are accepted. adds the installation, preview, Deployment and
Rollout reads (``platform.models:read``) and every mutation (``platform.models:manage``).

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

from permissions import ACTIONS, RESOURCES, permission_granted  # noqa: E402

IID = "01JC0000000000000000000001"
PID = "01JC0000000000000000000002"
DID = "01JC0000000000000000000003"
RID = "01JC0000000000000000000004"

ROUTES = [
    ("GET", "models/runtime/locations", "platform.locations:read"),
    ("GET", "models/runtime/locations/home", "platform.locations:read"),
    ("GET", "models/runtime/locations/loc-eu-central-1-a", "platform.locations:read"),
    ("GET", "models/runtime/drivers", "platform.models:read"),
    # task 1.5 — reads
    ("GET", "models/runtime", "platform.models:read"),
    ("GET", f"models/runtime/{IID}", "platform.models:read"),
    ("GET", f"models/runtime/placement-previews/{PID}", "platform.models:read"),
    ("GET", f"models/runtime/{IID}/deployments/{DID}", "platform.models:read"),
    ("GET", f"models/runtime/{IID}/rollouts/{RID}", "platform.models:read"),
    # task 1.5 — mutations
    ("POST", "models/runtime/placement-previews", "platform.models:manage"),
    ("POST", "models/runtime/install", "platform.models:manage"),
    ("POST", f"models/runtime/{IID}/upgrade", "platform.models:manage"),
    ("POST", f"models/runtime/{IID}/retry", "platform.models:manage"),
    ("DELETE", f"models/runtime/{IID}", "platform.models:manage"),
    ("DELETE", f"models/runtime/{IID}/versions/1.0.0", "platform.models:manage"),
]
IDS = [f"{m} {p}" for m, p, _ in ROUTES]


@pytest.mark.parametrize(("method", "path", "expected"), ROUTES, ids=IDS)
def test_route_resolves_to_its_platform_scope(method: str, path: str, expected: str) -> None:
    assert get_required_permission(method, path) == expected


@pytest.mark.parametrize(("method", "path", "expected"), ROUTES, ids=IDS)
def test_tenant_star_star_is_refused(method: str, path: str, expected: str) -> None:
    required = get_required_permission(method, path)
    assert not permission_granted(["*:*"], required)
    assert not permission_granted(["*:read"], required)
    assert not permission_granted(["*:*", "models:*"], required)


@pytest.mark.parametrize(("method", "path", "expected"), ROUTES, ids=IDS)
def test_explicit_scope_and_platform_wildcard_are_accepted(
    method: str, path: str, expected: str
) -> None:
    required = get_required_permission(method, path)
    assert permission_granted([expected], required)
    assert permission_granted(["platform.*:*"], required)


def test_location_and_model_scopes_do_not_imply_each_other() -> None:
    assert not permission_granted(["platform.models:read"], "platform.locations:read")
    assert not permission_granted(["platform.locations:read"], "platform.models:read")
    assert not permission_granted(["platform.locations:read"], "platform.locations:manage")


def test_the_new_families_are_registered_scopes() -> None:
    """Both families are catalog resources and their verbs are catalog actions."""
    for family in ("platform.locations", "platform.models"):
        assert family in RESOURCES, family
    assert {"read", "manage"} <= ACTIONS


def test_health_route_is_mapped_like_every_domain_self_test() -> None:
    assert get_required_permission("GET", "models/runtime/health") == "platform.observability:read"


def test_runtime_routes_never_fall_through_to_the_tenant_models_scopes() -> None:
    """The nested mount must not inherit ``models:*`` from a ``models/*`` pattern."""
    for method, path, _ in ROUTES:
        assert not get_required_permission(method, path).startswith("models")


def test_read_scope_does_not_grant_manage() -> None:
    """``platform.models:read`` never satisfies a runtime mutation."""
    for method, path, expected in ROUTES:
        if expected == "platform.models:manage":
            required = get_required_permission(method, path)
            assert not permission_granted(["platform.models:read"], required), (method, path)
            assert permission_granted(["platform.models:manage"], required), (method, path)


def test_literal_runtime_routes_out_rank_the_installation_wildcard() -> None:
    """``drivers``/``locations``/``health`` keep their own scopes next to ``models/runtime/*``."""
    assert get_required_permission("GET", "models/runtime/drivers") == "platform.models:read"
    assert get_required_permission("GET", "models/runtime/locations") == "platform.locations:read"
    assert get_required_permission("GET", "models/runtime/health") == "platform.observability:read"
    assert get_required_permission("PATCH", f"models/runtime/{IID}") == "NOT_FOUND"
