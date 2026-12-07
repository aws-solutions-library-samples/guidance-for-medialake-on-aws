"""Tests for shared_utilities.metadata_grants — the metadata-grants
vocabulary, validation, and deny-by-default matcher.

Mirrors the pipeline_grants coverage: a matcher truth table (deny-by-default,
wildcard, scope filtering, collection hard-deny, cross-tenant deny) plus
author-time validation cases and the Cedar-forward vocabulary contract
(addendum).
"""

import pytest
from shared_utilities.metadata_grants import (
    DORMANT_SCOPES,
    METADATA_ACTIONS,
    METADATA_SCOPES,
    MetadataGrant,
    grants_allow,
    validate_metadata_grants,
)

T = "tenant-a"
OTHER_T = "tenant-b"


def _allow(grants, action, namespace, scope, gt=T, rt=T) -> bool:
    return grants_allow(grants, action, namespace, scope, grant_tenant_id=gt, resource_tenant_id=rt)


# ---------------------------------------------------------------------------
# Vocabulary contract
# ---------------------------------------------------------------------------


class TestVocabulary:
    def test_actions_are_exactly_the_cedar_named_three(self) -> None:
        # Named identically to the future Cedar actions — do NOT rename.
        assert frozenset({"write", "promote", "rollback"}) == METADATA_ACTIONS

    def test_scopes_vocabulary(self) -> None:
        assert frozenset({"asset", "entity", "relationship", "collection"}) == METADATA_SCOPES

    def test_collection_is_dormant(self) -> None:
        assert frozenset({"collection"}) == DORMANT_SCOPES


# ---------------------------------------------------------------------------
# Matcher truth table
# ---------------------------------------------------------------------------


class TestGrantsAllow:
    def test_deny_by_default_no_grants(self) -> None:
        assert _allow([], "write", "descriptive", "asset") is False

    def test_named_namespace_named_action(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["descriptive"])]
        assert _allow(g, "write", "descriptive", "asset") is True

    def test_action_not_granted_is_denied(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["descriptive"])]
        assert _allow(g, "promote", "descriptive", "asset") is False

    def test_namespace_not_granted_is_denied(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["descriptive"])]
        assert _allow(g, "write", "rights", "asset") is False

    def test_namespace_wildcard_matches_any_namespace(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]
        assert _allow(g, "write", "anything", "asset") is True
        assert _allow(g, "write", "rights", "entity") is True

    def test_absent_scopes_covers_all_active_scopes(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]
        assert _allow(g, "write", "ns", "asset") is True
        assert _allow(g, "write", "ns", "entity") is True
        assert _allow(g, "write", "ns", "relationship") is True

    def test_scope_filtering_narrows_to_listed_scopes(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"], scopes=["asset"])]
        assert _allow(g, "write", "ns", "asset") is True
        assert _allow(g, "write", "ns", "entity") is False

    def test_multiple_grants_union(self) -> None:
        g = [
            MetadataGrant(actions=["write"], namespaces=["descriptive"]),
            MetadataGrant(actions=["promote", "rollback"], namespaces=["rights"]),
        ]
        assert _allow(g, "write", "descriptive", "asset") is True
        assert _allow(g, "promote", "rights", "asset") is True
        assert _allow(g, "rollback", "rights", "asset") is True
        assert _allow(g, "write", "rights", "asset") is False

    def test_unknown_action_fails_closed(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]
        assert _allow(g, "delete", "ns", "asset") is False

    def test_unknown_scope_fails_closed(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]
        assert _allow(g, "write", "ns", "workflow") is False


# ---------------------------------------------------------------------------
# Collection hard-deny (scaffolding)
# ---------------------------------------------------------------------------


class TestCollectionHardDeny:
    def test_collection_scope_denied_even_with_explicit_grant(self) -> None:
        # A grant that explicitly names the collection scope still cannot
        # authorize it — dormant-deny until the collections workstream flips it.
        g = [MetadataGrant(actions=["write"], namespaces=["*"], scopes=["collection"])]
        assert _allow(g, "write", "ns", "collection") is False

    def test_collection_scope_denied_with_wildcard_all_scopes_grant(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]  # absent scopes = all
        assert _allow(g, "write", "ns", "collection") is False


# ---------------------------------------------------------------------------
# Strict tenant binding — cross-tenant deny
# ---------------------------------------------------------------------------


class TestTenantBinding:
    def test_same_tenant_allows(self) -> None:
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]
        assert _allow(g, "write", "ns", "asset", gt=T, rt=T) is True

    def test_cross_tenant_denied_even_with_wildcard_grant(self) -> None:
        # The single most important deny: a permission set in tenant A can never
        # authorize a write to a resource in tenant B.
        g = [MetadataGrant(actions=["write"], namespaces=["*"])]
        assert _allow(g, "write", "ns", "asset", gt=T, rt=OTHER_T) is False

    def test_cross_tenant_deny_takes_precedence_over_everything(self) -> None:
        g = [MetadataGrant(actions=["write", "promote", "rollback"], namespaces=["*"])]
        for action in ("write", "promote", "rollback"):
            assert _allow(g, action, "ns", "entity", gt=T, rt=OTHER_T) is False


# ---------------------------------------------------------------------------
# Author-time validation
# ---------------------------------------------------------------------------


class TestValidate:
    def test_valid_grant_passes(self) -> None:
        validate_metadata_grants([MetadataGrant(actions=["write"], namespaces=["descriptive"])])

    def test_valid_grant_from_dict(self) -> None:
        validate_metadata_grants([{"actions": ["promote"], "namespaces": ["*"]}])

    def test_empty_actions_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one action"):
            validate_metadata_grants([MetadataGrant(actions=[], namespaces=["*"])])

    def test_unknown_action_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown action"):
            validate_metadata_grants([MetadataGrant(actions=["delete"], namespaces=["*"])])

    def test_empty_namespaces_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one namespace"):
            validate_metadata_grants([MetadataGrant(actions=["write"], namespaces=[])])

    def test_blank_namespace_rejected(self) -> None:
        with pytest.raises(ValueError, match="normalized"):
            validate_metadata_grants([MetadataGrant(actions=["write"], namespaces=["  "])])

    def test_unnormalized_namespace_rejected(self) -> None:
        with pytest.raises(ValueError, match="normalized"):
            validate_metadata_grants([MetadataGrant(actions=["write"], namespaces=[" rights"])])

    def test_empty_scopes_list_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one scope"):
            validate_metadata_grants(
                [MetadataGrant(actions=["write"], namespaces=["*"], scopes=[])]
            )

    def test_unknown_scope_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown scope"):
            validate_metadata_grants(
                [MetadataGrant(actions=["write"], namespaces=["*"], scopes=["workflow"])]
            )

    def test_none_scopes_is_valid(self) -> None:
        # ``scopes=None`` (absent) is the "all scopes" form and must validate.
        validate_metadata_grants([MetadataGrant(actions=["write"], namespaces=["*"], scopes=None)])
