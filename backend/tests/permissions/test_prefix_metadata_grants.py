"""Prefix metadata grants, and the pre-authorization conflict.

Prefix matching exists for a **behavioural** reason, not a scale one. With only
all-or-enumerate available, an admin who wants "everything the editorial team creates"
either re-edits the permission set on every namespace addition or grants `*`. They grant
`*` — which silently removes the boundary grants exist to draw.

9.1a is the harder half: the existence check's stated purpose is anti-pre-authorization,
and a prefix grant *is* pre-authorization by design. The two features contradict each
other for prefix entries specifically.
"""

from __future__ import annotations

import pytest

from shared_utilities.metadata_grants import (
    MAX_NAMESPACES_PER_GRANT,
    MAX_UNIQUE_NAMESPACES,
    NAMESPACE_WILDCARD,
    MetadataGrant,
    grants_allow,
    is_prefix_entry,
    namespace_under_prefix,
    prefix_of,
    validate_metadata_grants,
)


def _grant(namespaces, actions=("write",), scopes=None) -> MetadataGrant:
    payload = {"namespaces": list(namespaces), "actions": list(actions)}
    if scopes is not None:
        payload["scopes"] = list(scopes)
    return MetadataGrant.model_validate(payload)


def _allows(grant: MetadataGrant, namespace: str, action: str = "write") -> bool:
    return grants_allow(
        [grant],
        action,
        namespace,
        "asset",
        grant_tenant_id="t1",
        resource_tenant_id="t1",
    )


# --------------------------------------------------------------------------- #
# The matching
# --------------------------------------------------------------------------- #


class TestPrefixMatching:
    def test_a_prefix_covers_a_child(self) -> None:
        assert _allows(_grant(["acme.editorial.*"]), "acme.editorial.news") is True

    def test_a_prefix_covers_a_grandchild(self) -> None:
        assert _allows(_grant(["acme.*"]), "acme.editorial.news") is True

    def test_a_prefix_covers_its_own_root(self) -> None:
        """Excluding it would force an admin wanting both to list the exact name AND the
        prefix, when the natural reading is that a subtree includes its root."""
        assert _allows(_grant(["acme.editorial.*"]), "acme.editorial") is True

    def test_a_prefix_does_not_cover_a_sibling(self) -> None:
        assert _allows(_grant(["acme.editorial.*"]), "acme.finance.ledger") is False

    def test_matching_is_on_a_dot_boundary(self) -> None:
        """A bare `startswith` would grant `acme.editorialarchive`, one character from
        `acme.editorial` — the sort of over-grant nobody reviewing the set would spot."""
        assert _allows(_grant(["acme.editorial.*"]), "acme.editorialarchive") is False

    def test_an_exact_entry_still_works(self) -> None:
        assert _allows(_grant(["acme.editorial"]), "acme.editorial") is True
        assert _allows(_grant(["acme.editorial"]), "acme.editorial.news") is False

    def test_the_global_wildcard_still_works(self) -> None:
        assert _allows(_grant([NAMESPACE_WILDCARD]), "anything.at.all") is True

    def test_the_global_wildcard_is_not_treated_as_a_prefix(self) -> None:
        """Folding them together would make `*` a prefix of everything and quietly change
        what the existing wildcard means."""
        assert is_prefix_entry(NAMESPACE_WILDCARD) is False
        assert namespace_under_prefix("x", NAMESPACE_WILDCARD) is False

    def test_a_prefix_grant_still_respects_the_action(self) -> None:
        """Prefix matching widens WHERE, never WHAT."""
        assert _allows(_grant(["acme.*"], actions=["write"]), "acme.x", action="promote") is False

    def test_a_prefix_grant_still_respects_the_scope(self) -> None:
        grant = _grant(["acme.*"], scopes=["entity"])
        assert (
            grants_allow(
                [grant],
                "write",
                "acme.x",
                "asset",
                grant_tenant_id="t1",
                resource_tenant_id="t1",
            )
            is False
        )

    def test_a_prefix_grant_is_still_cross_tenant_denied(self) -> None:
        """The fail-closed order is unchanged; prefix matching sits inside it."""
        assert (
            grants_allow(
                [_grant(["acme.*"])],
                "write",
                "acme.x",
                "asset",
                grant_tenant_id="t1",
                resource_tenant_id="t2",
            )
            is False
        )


class TestPrefixHelpers:
    def test_is_prefix_entry(self) -> None:
        assert is_prefix_entry("a.*") is True
        assert is_prefix_entry("a") is False
        assert is_prefix_entry("*") is False

    def test_prefix_of_strips_the_trailing_wildcard(self) -> None:
        assert prefix_of("acme.editorial.*") == "acme.editorial"

    def test_namespace_under_prefix_requires_a_prefix_entry(self) -> None:
        """Passing an exact entry returns False rather than doing an equality check —
        otherwise a caller could get exact matching from the prefix helper and the two
        code paths would silently overlap."""
        assert namespace_under_prefix("acme.editorial", "acme.editorial") is False


# --------------------------------------------------------------------------- #
# Malformed entries are refused at authoring
# --------------------------------------------------------------------------- #


class TestMalformedEntriesAreRefused:
    def test_an_interior_wildcard_is_refused(self) -> None:
        """`acme.*.news` reads as a pattern and is not one: only a trailing `.*` is
        matched, so it would silently match NOTHING while the admin believed a grant was
        in place."""
        with pytest.raises(ValueError, match="somewhere other"):
            validate_metadata_grants([_grant(["acme.*.news"])])

    def test_a_wildcard_off_the_dot_boundary_is_refused(self) -> None:
        """`acme*` reads as covering `acme.editorial` and would not."""
        with pytest.raises(ValueError, match="somewhere other"):
            validate_metadata_grants([_grant(["acme*"])])

    def test_two_wildcards_are_refused(self) -> None:
        with pytest.raises(ValueError, match="more than one"):
            validate_metadata_grants([_grant(["a.*.b.*"])])

    def test_a_rootless_prefix_is_refused(self) -> None:
        """`.*` is the global wildcard written in a way that hides it."""
        with pytest.raises(ValueError, match="prefix with no root"):
            validate_metadata_grants([_grant([".*"])])

    def test_the_refusal_points_at_the_global_wildcard_when_that_was_meant(self) -> None:
        with pytest.raises(ValueError) as caught:
            validate_metadata_grants([_grant([".*"])])
        assert "reviewable as what it is" in str(caught.value)

    def test_a_well_formed_prefix_passes(self) -> None:
        validate_metadata_grants([_grant(["acme.editorial.*"])])

    def test_the_global_wildcard_passes(self) -> None:
        validate_metadata_grants([_grant([NAMESPACE_WILDCARD])])

    def test_an_exact_name_passes(self) -> None:
        validate_metadata_grants([_grant(["acme.editorial"])])


class TestTheAuthoringBoundsAreUnchanged:
    def test_they_are_bounds_on_one_permission_set_not_a_namespace_ceiling(self) -> None:
        """Prefix matching removes the pressure to raise these, which is the point — a
        prefix entry is ONE entry however many namespaces it covers."""
        assert MAX_NAMESPACES_PER_GRANT == 1_000
        assert MAX_UNIQUE_NAMESPACES == 10_000

    def test_one_prefix_entry_costs_one_slot(self) -> None:
        grant = _grant(["acme.*"])
        assert len(grant.namespaces) == 1
