"""Property-based tests for permission validation against the shared constants registry."""

import pytest
from domain.validation import (
    validate_permission_string,
    validate_permission_string_versioned,
    validate_permissions_dict,
    validate_permit_only,
    validate_schema_version,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.permissions import ACTIONS, RESOURCES, SCHEMA_VERSION, permission_granted

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Valid resources and actions drawn from the shared constants registry
_valid_resources = st.sampled_from(sorted(RESOURCES - {"*"}))
_valid_actions = st.sampled_from(sorted(ACTIONS - {"*"}))

# Invalid resource: text that is NOT in RESOURCES and is NOT "*"
_invalid_resource = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789_."),
    min_size=1,
    max_size=30,
).filter(lambda r: r not in RESOURCES and r != "*")

# Invalid action: text that is NOT in ACTIONS and is NOT "*"
_invalid_action = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789_"),
    min_size=1,
    max_size=30,
).filter(lambda a: a not in ACTIONS and a != "*")


# ---------------------------------------------------------------------------
# Permission validation against registry
# ---------------------------------------------------------------------------


class TestPermissionValidationAgainstRegistry:
    """Permission validation against registry.

    PS accepts string iff both resource and action are in shared constants
    registry (or wildcards).

    """

    @settings(max_examples=200)
    @given(resource=_valid_resources, action=_valid_actions)
    def test_valid_resource_and_action_accepted(self, resource: str, action: str) -> None:
        """For any resource from RESOURCES and action from ACTIONS,
        validate_permission_string should NOT raise."""
        validate_permission_string(f"{resource}:{action}")

    @settings(max_examples=200)
    @given(resource=_invalid_resource, action=_valid_actions)
    def test_invalid_resource_rejected(self, resource: str, action: str) -> None:
        """For any resource NOT in RESOURCES (and not *) with any action,
        validate_permission_string should raise ValueError."""
        with pytest.raises(ValueError, match="Invalid resource"):
            validate_permission_string(f"{resource}:{action}")

    @settings(max_examples=200)
    @given(resource=_valid_resources, action=_invalid_action)
    def test_invalid_action_rejected(self, resource: str, action: str) -> None:
        """For any resource in RESOURCES with an action NOT in ACTIONS (and not *),
        should raise ValueError."""
        with pytest.raises(ValueError, match="Invalid action"):
            validate_permission_string(f"{resource}:{action}")

    def test_wildcard_star_star_accepted(self) -> None:
        """Wildcard *:* should always be accepted."""
        validate_permission_string("*:*")


# ---------------------------------------------------------------------------
# AC #3 — wildcard / hierarchy forms accepted; malformed rejected
# ---------------------------------------------------------------------------


class TestWildcardAndHierarchyAcceptance:
    """AC #3: the sanctioned wildcard/hierarchy forms are valid inputs."""

    @pytest.mark.parametrize(
        "permission",
        [
            "assets:*",  # resource wildcard action
            "*:read",  # action wildcard resource
            "*:*",  # full tenant
            "teams.*:read",  # hierarchy pattern (prefix registered)
            "platform.*:*",  # platform full carve-out (seeded on admin set)
            "collections.*:list",  # another hierarchy pattern
        ],
    )
    def test_sanctioned_forms_accepted(self, permission: str) -> None:
        validate_permission_string(permission)

    @pytest.mark.parametrize(
        "permission",
        [
            "no-colon-here",  # missing separator
            "",  # empty
            "bogusresource:read",  # unknown resource
            "assets:bogusaction",  # unknown action
            "notregistered.*:read",  # hierarchy pattern with UNregistered prefix
        ],
    )
    def test_malformed_or_unknown_rejected(self, permission: str) -> None:
        with pytest.raises(ValueError):
            validate_permission_string(permission)


# ---------------------------------------------------------------------------
# AC #4 — schema version compatibility (fail-closed)
# ---------------------------------------------------------------------------


class TestSchemaVersionCompatibility:
    """AC #4: prior/current versions interpretable; unknown future rejected."""

    def test_current_version_accepted(self) -> None:
        validate_schema_version(SCHEMA_VERSION)

    def test_older_version_accepted(self) -> None:
        # A version <= current is interpretable (additive-only within a version).
        validate_schema_version(1)

    def test_future_version_rejected_fail_closed(self) -> None:
        with pytest.raises(ValueError, match="newer than"):
            validate_schema_version(SCHEMA_VERSION + 1)

    @pytest.mark.parametrize("bad", [0, -1])
    def test_non_positive_rejected(self, bad: int) -> None:
        with pytest.raises(ValueError):
            validate_schema_version(bad)

    def test_bool_rejected(self) -> None:
        # bool is an int subclass — must be rejected explicitly.
        with pytest.raises(ValueError, match="expected an integer"):
            validate_schema_version(True)  # type: ignore[arg-type]

    def test_versioned_entry_point_none_matches_unversioned(self) -> None:
        # schema_version=None behaves exactly like validate_permission_string.
        validate_permission_string_versioned("assets:read", None)
        with pytest.raises(ValueError):
            validate_permission_string_versioned("bogus:read", None)

    def test_versioned_entry_point_rejects_future_version_before_string(self) -> None:
        with pytest.raises(ValueError, match="newer than"):
            validate_permission_string_versioned("assets:read", SCHEMA_VERSION + 1)


# ---------------------------------------------------------------------------
# AC #3 — the dict validation entry point (used by domain services)
# ---------------------------------------------------------------------------


class TestValidatePermissionsDict:
    """AC #3: the dict entry point (used by ``permissions`` domain services when
    creating/updating a permission set) validates EVERY key, rejecting a set that
    contains any malformed or unknown capability."""

    def test_all_valid_dict_accepted(self) -> None:
        validate_permissions_dict(
            {"assets:read": True, "teams.members:add": True, "platform.*:*": False}
        )

    def test_rejects_when_any_key_is_invalid(self) -> None:
        # One bad key among valid ones must fail the whole dict (fail-closed).
        with pytest.raises(ValueError):
            validate_permissions_dict({"assets:read": True, "bogus:read": False})

    def test_rejects_malformed_key(self) -> None:
        with pytest.raises(ValueError):
            validate_permissions_dict({"no-colon-here": True})

    def test_empty_dict_is_noop(self) -> None:
        # No keys → nothing to reject.
        validate_permissions_dict({})


# ---------------------------------------------------------------------------
# AC #2 / #6 — permit-only author gate (property)
# ---------------------------------------------------------------------------


class TestPermitOnlyProperty:
    """AC #2/#6: any permissions dict containing at least one ``False`` value is
    always rejected by ``validate_permit_only``; any all-``True`` dict is always
    accepted. Keys are drawn from the valid registry so the property isolates the
    *value* gate (not the key gate)."""

    _valid_scope = st.builds(lambda r, a: f"{r}:{a}", _valid_resources, _valid_actions)

    @settings(max_examples=200)
    @given(
        permit=st.dictionaries(_valid_scope, st.just(True), max_size=6),
        deny=st.dictionaries(_valid_scope, st.just(False), min_size=1, max_size=4),
    )
    def test_any_false_entry_always_rejected(
        self, permit: dict[str, bool], deny: dict[str, bool]
    ) -> None:
        mixed = {**permit, **deny}
        # Ensure at least one False survived the merge (a key could collide).
        if not any(v is False for v in mixed.values()):
            return
        with pytest.raises(ValueError):
            validate_permit_only(mixed)

    @settings(max_examples=200)
    @given(permit=st.dictionaries(_valid_scope, st.just(True), max_size=8))
    def test_all_true_always_accepted(self, permit: dict[str, bool]) -> None:
        validate_permit_only(permit)


# ---------------------------------------------------------------------------
# AC #2 — a new capability is onboarded by registering DATA only,
# with zero edits to the engine (permission_granted / authorizer / pre-token).
# ---------------------------------------------------------------------------


class TestNoEngineReworkForNewCapability:
    """AC #2: register a brand-new (resource, action) in the catalog and show
    validation + matching accept it — WITHOUT touching permission_granted.

    We simulate "registering data" by adding to the in-memory RESOURCES/ACTIONS
    sets (exactly what a real catalog edit does) inside the test, then restoring
    them. The engine functions are used unmodified.
    """

    def test_new_capability_validates_and_matches_with_no_engine_change(self) -> None:
        new_resource = "widgets"
        new_action = "frobnicate"
        assert new_resource not in RESOURCES
        assert new_action not in ACTIONS

        RESOURCES.add(new_resource)
        ACTIONS.add(new_action)
        try:
            # (a) validation accepts the freshly-registered capability
            validate_permission_string(f"{new_resource}:{new_action}")
            # (b) matching (the UNCHANGED engine) grants it via a resource wildcard
            assert permission_granted([f"{new_resource}:*"], f"{new_resource}:{new_action}") is True
        finally:
            RESOURCES.discard(new_resource)
            ACTIONS.discard(new_action)

        # Registry restored — the new capability is gone again.
        assert new_resource not in RESOURCES
        assert new_action not in ACTIONS
