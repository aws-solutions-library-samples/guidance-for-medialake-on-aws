"""Property-based tests for compute_resolved_permissions."""

import importlib.util
import os

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Explicitly load the resolve_team_permissions worker handler by file path
# to avoid conflicts with the custom_authorizer handler.py that may also
# be on sys.path via the auth conftest.py.
# ---------------------------------------------------------------------------
_WORKER_HANDLER_PATH = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "src",
        "permissions",
        "workers",
        "resolve_team_permissions",
        "handler.py",
    )
)
_spec = importlib.util.spec_from_file_location("_resolution_handler", _WORKER_HANDLER_PATH)
_resolution_handler = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_resolution_handler)
compute_resolved_permissions = _resolution_handler.compute_resolved_permissions

from domain.models import PermissionSet, PermissionSetStatus

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Permission key: non-empty alphanumeric with dots and colons (e.g. "assets:read")
_perm_key = st.from_regex(r"[a-z][a-z0-9\.]{0,19}:[a-z][a-z0-9_]{0,19}", fullmatch=True)

# A permissions dict: keys are permission strings, values are booleans
_permissions_dict = st.dictionaries(
    keys=_perm_key,
    values=st.booleans(),
    min_size=0,
    max_size=15,
)

# A single active PermissionSet
_permission_set = st.builds(
    PermissionSet,
    permission_set_id=st.from_regex(r"ps-[a-z0-9]{8}", fullmatch=True),
    tenant_id=st.just("tenant-test"),
    name=st.from_regex(r"[A-Za-z ]{1,20}", fullmatch=True),
    permissions=_permissions_dict,
    status=st.just(PermissionSetStatus.ACTIVE),
)

# A list of PermissionSets
_permission_set_list = st.lists(_permission_set, min_size=0, max_size=8)


# ---------------------------------------------------------------------------
# Deny precedence in permission resolution
# ---------------------------------------------------------------------------


class TestDenyPrecedence:
    """Deny precedence in permission resolution.

    If any PermissionSet has a key with `false`, resolved permissions SHALL NOT
    contain that key regardless of other PermissionSet allows.

    """

    @settings(max_examples=200)
    @given(permission_sets=_permission_set_list)
    def test_denied_keys_never_in_resolved(self, permission_sets: list) -> None:
        """Any key denied by any PS must be absent from the resolved output."""
        # Collect all denied keys across all permission sets
        denied_keys: set[str] = set()
        for ps in permission_sets:
            for key, allowed in ps.permissions.items():
                if not allowed:
                    denied_keys.add(key)

        resolved = compute_resolved_permissions(permission_sets)

        for key in denied_keys:
            assert key not in resolved, f"Denied key {key!r} found in resolved permissions"

    @settings(max_examples=200)
    @given(
        allow_perms=_permissions_dict,
        deny_key=_perm_key,
    )
    def test_single_deny_overrides_multiple_allows(self, allow_perms: dict, deny_key: str) -> None:
        """A key denied in one PS is excluded even if allowed in others."""
        # PS1: allows the deny_key
        ps_allow = PermissionSet(
            permission_set_id="ps-allow001",
            tenant_id="tenant-test",
            name="Allower",
            permissions={**allow_perms, deny_key: True},
        )
        # PS2: denies the deny_key
        ps_deny = PermissionSet(
            permission_set_id="ps-deny0001",
            tenant_id="tenant-test",
            name="Denier",
            permissions={deny_key: False},
        )

        resolved = compute_resolved_permissions([ps_allow, ps_deny])
        assert deny_key not in resolved


# ---------------------------------------------------------------------------
# Resolution worker idempotency
# ---------------------------------------------------------------------------


class TestResolutionIdempotency:
    """Resolution worker idempotency.

    Running resolution twice with the same inputs produces identical output.

    """

    @settings(max_examples=200)
    @given(permission_sets=_permission_set_list)
    def test_idempotent_output(self, permission_sets: list) -> None:
        """compute_resolved_permissions is a pure function — same input, same output."""
        result1 = compute_resolved_permissions(permission_sets)
        result2 = compute_resolved_permissions(permission_sets)
        assert result1 == result2

    @settings(max_examples=200)
    @given(permission_sets=_permission_set_list)
    def test_output_is_sorted(self, permission_sets: list) -> None:
        """Resolved permissions are always returned in sorted order."""
        resolved = compute_resolved_permissions(permission_sets)
        assert resolved == sorted(resolved)
