"""Property-based tests for parse_permission."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.jwt_claims import JWTClaims
from shared_utilities.permissions import matches_resource, parse_permission

# Strategy: arbitrary strings that do NOT contain a colon
_no_colon = st.text(
    alphabet=st.characters(blacklist_characters=":"),
    min_size=1,
)


class TestParsePermissionProperties:
    """Permission string parse round-trip."""

    @settings(max_examples=200)
    @given(resource=_no_colon, action=_no_colon)
    def test_round_trip(self, resource: str, action: str) -> None:
        """For any valid resource r (no colon) and action a (no colon),
        parse_permission(f"{r}:{a}") returns (r, a).

        """
        result = parse_permission(f"{resource}:{action}")
        assert result == (resource, action)

    @settings(max_examples=200)
    @given(s=st.text(alphabet=st.characters(blacklist_characters=":")))
    def test_no_colon_raises(self, s: str) -> None:
        """For any string without a colon, parse_permission raises ValueError."""
        with pytest.raises(ValueError, match="missing ':' separator"):
            parse_permission(s)


# ---------------------------------------------------------------------------
# Strategies for matches_resource tests
# ---------------------------------------------------------------------------

# Resource segment: non-empty, no colons, no dots, no asterisks
_resource_segment = st.text(
    alphabet=st.characters(
        whitelist_categories=("L", "N"),  # letters + digits only
        blacklist_characters=":.*",
    ),
    min_size=1,
    max_size=20,
)

# Full resource string: non-empty, no colons, no asterisks (dots allowed)
_resource_no_wildcard = st.text(
    alphabet=st.characters(blacklist_characters=":*"),
    min_size=1,
    max_size=40,
)


class TestMatchesResourceProperties:
    """matches_resource correctness."""

    @settings(max_examples=200)
    @given(r=_resource_no_wildcard)
    def test_reflexivity(self, r: str) -> None:
        """matches_resource(r, r) returns True for any resource string r."""
        assert matches_resource(r, r) is True

    @settings(max_examples=200)
    @given(t=_resource_no_wildcard)
    def test_global_wildcard(self, t: str) -> None:
        """matches_resource("*", t) returns True for any target t."""
        assert matches_resource("*", t) is True

    @settings(max_examples=200)
    @given(prefix=_resource_segment, sub=_resource_segment)
    def test_hierarchy_wildcard_matches_sub(self, prefix: str, sub: str) -> None:
        """matches_resource(f"{p}.*", f"{p}.{s}") returns True."""
        assert matches_resource(f"{prefix}.*", f"{prefix}.{sub}") is True

    @settings(max_examples=200)
    @given(prefix=_resource_segment)
    def test_hierarchy_wildcard_matches_prefix(self, prefix: str) -> None:
        """matches_resource(f"{p}.*", p) returns True."""
        assert matches_resource(f"{prefix}.*", prefix) is True

    @settings(max_examples=200)
    @given(a=_resource_segment, b=_resource_segment)
    def test_non_match_distinct_strings(self, a: str, b: str) -> None:
        """Distinct non-wildcard strings return False."""
        from hypothesis import assume

        assume(a != b)
        assert matches_resource(a, b) is False


class TestActionWildcardSubResourceBoundary:
    """Action wildcard does not cross sub-resource boundary.

    User with `r:*` is granted `r:{any}` but NOT `r.s:{any}`.
    User with `r.*:*` is granted both.

    """

    @settings(max_examples=200)
    @given(r=_resource_segment, action=_resource_segment)
    def test_action_wildcard_grants_same_resource(self, r: str, action: str) -> None:
        """User with r:* is granted r:{any_action}."""
        # r:* means the resource part is exactly r — matches_resource(r, r) is True
        assert matches_resource(r, r) is True

    @settings(max_examples=200)
    @given(r=_resource_segment, s=_resource_segment)
    def test_action_wildcard_does_not_cross_boundary(self, r: str, s: str) -> None:
        """User with r:* is NOT granted r.s:{any} — the resource r does not
        match the sub-resource r.s.

        """
        sub_resource = f"{r}.{s}"
        # Exact resource r does NOT match sub-resource r.s
        assert matches_resource(r, sub_resource) is False

    @settings(max_examples=200)
    @given(r=_resource_segment, s=_resource_segment, action=_resource_segment)
    def test_hierarchy_wildcard_grants_both(self, r: str, s: str, action: str) -> None:
        """User with r.*:* is granted both r:{any} and r.s:{any}."""
        pattern = f"{r}.*"
        sub_resource = f"{r}.{s}"
        # r.* matches the parent resource r
        assert matches_resource(pattern, r) is True
        # r.* matches the sub-resource r.s
        assert matches_resource(pattern, sub_resource) is True


# ---------------------------------------------------------------------------
# has_permission correctness
# ---------------------------------------------------------------------------

# Strategy: permission part (resource or action) — non-empty, no colons, no commas, no asterisks
_perm_part = st.text(
    alphabet=st.characters(
        whitelist_categories=("L", "N"),  # letters + digits
        blacklist_characters=":,*",
    ),
    min_size=1,
    max_size=20,
)

# Strategy: a well-formed permission string "resource:action"
_permission_str = st.builds(lambda r, a: f"{r}:{a}", _perm_part, _perm_part)

# Strategy: a list of well-formed permission strings
_permission_list = st.lists(_permission_str, min_size=0, max_size=20)


def _make_claims(permissions: list[str]) -> JWTClaims:
    """Construct a minimal JWTClaims instance with the given permissions."""
    return JWTClaims(
        sub="test-user",
        email="test@example.com",
        email_verified=True,
        given_name=None,
        family_name=None,
        teams=[],
        tenant_id="tenant-1",
        permissions=permissions,
        iat=0,
        exp=0,
        iss="",
    )


class TestHasPermissionProperties:
    """has_permission correctness."""

    @settings(max_examples=200)
    @given(perm=_permission_str, extra=_permission_list)
    def test_exact_match_returns_true(self, perm: str, extra: list[str]) -> None:
        """If `p` is in the permissions list, has_permission(p) returns True."""
        claims = _make_claims([perm] + extra)
        assert claims.has_permission(perm) is True

    @settings(max_examples=200)
    @given(perm=_permission_str, extra=_permission_list)
    def test_admin_wildcard_returns_true(self, perm: str, extra: list[str]) -> None:
        """If `*:*` is in the permissions list, has_permission(p) returns True
        for any permission p outside the ``platform`` namespace.

        The strategy can draw ``platform`` as the resource, and the platform
        carve-out in ``permission_granted`` deliberately denies that to a tenant
        ``*:*``; the carve-out is asserted on its own below.

        """
        from hypothesis import assume

        assume(perm.split(":", 1)[0] != "platform")
        claims = _make_claims(["*:*"] + extra)
        assert claims.has_permission(perm) is True

    @settings(max_examples=50)
    @given(action=_perm_part, extra=_permission_list)
    def test_admin_wildcard_never_grants_platform(self, action: str, extra: list[str]) -> None:
        """A tenant ``*:*`` never satisfies a ``platform:{action}`` permission
        unless an explicit platform grant is also held."""
        from hypothesis import assume

        assume(not any(p.split(":", 1)[0] == "platform" for p in extra))
        claims = _make_claims(["*:*"] + extra)
        assert claims.has_permission(f"platform:{action}") is False

    @settings(max_examples=200)
    @given(resource=_perm_part, action=_perm_part, extra=_permission_list)
    def test_action_wildcard_returns_true(
        self, resource: str, action: str, extra: list[str]
    ) -> None:
        """If `{resource}:*` is in the permissions list, has_permission returns
        True for `{resource}:{any_action}`.

        """
        claims = _make_claims([f"{resource}:*"] + extra)
        assert claims.has_permission(f"{resource}:{action}") is True

    @settings(max_examples=200)
    @given(
        resource=_perm_part,
        action=_perm_part,
        other_perms=_permission_list,
    )
    def test_no_match_returns_false(
        self, resource: str, action: str, other_perms: list[str]
    ) -> None:
        """If the permission is not in the list, and no wildcard covers it,
        has_permission returns False.

        """
        from hypothesis import assume

        target = f"{resource}:{action}"
        # Filter out anything that would grant access to target
        filtered = [p for p in other_perms if p != target and p != "*:*" and p != f"{resource}:*"]
        assume(target not in filtered)
        claims = _make_claims(filtered)
        assert claims.has_permission(target) is False
