"""A minted ``relationship_id`` is the edge's identity.

Identity used to be ``(edge_type, source, target)``, which makes "two edges of one
type to one target" unrepresentable — the second write silently overwrote the
first. That is E9: two independently revocable licence contracts from one asset to
one distributor are two edges, and both must exist.

Uniqueness does not disappear, it becomes a **declared per-type policy**. The
tests below assert both halves: a ``multi_instance`` type permits N, and a
``single_instance`` type still permits exactly one — enforced by a conditional put
on a claim row, because a read-then-write would let two concurrent creates both
succeed and record an asset as a duplicate of two different canonicals.
"""

from __future__ import annotations

import boto3
import pytest
from domain.relationship_service import (
    RELATIONSHIP_UNIQUENESS,
    RelationshipAlreadyExists,
    RelationshipUniqueness,
    add_relationship,
    new_relationship,
    uniqueness_for,
)
from infra import keys
from infra.repositories import AssetRepository
from moto import mock_aws

TABLE = "test-assets-table"
TENANT = "t-1"


def _create_table(dynamodb) -> None:
    dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    """A Moto-backed repository.

    ``infra.repositories._dynamodb`` is reset to ``None`` because the module
    caches its boto3 resource: a resource built before the mock was active
    carries real credentials and every write fails with
    ``UnrecognizedClientException``. Same shape as the existing repository
    fixtures for the same reason.
    """
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        yield AssetRepository(TABLE)


class TestIdentityIsTheMintedId:
    def test_two_edges_of_one_type_to_one_target_both_exist(self, repo) -> None:
        """E9's core claim, against storage rather than against a key function."""
        first = new_relationship(
            source_asset_id="a-1", target_asset_id="dist-7", edge_type="licensed_under"
        )
        second = new_relationship(
            source_asset_id="a-1", target_asset_id="dist-7", edge_type="licensed_under"
        )
        repo.put_relationship(TENANT, first)
        repo.put_relationship(TENANT, second)
        rels = repo.list_relationships(TENANT, "a-1")
        assert {r["relationship_id"] for r in rels} == {
            first["relationship_id"],
            second["relationship_id"],
        }

    def test_the_sort_key_carries_the_id_not_the_target(self) -> None:
        assert keys.sk_relationship("licensed_under", "rel-1") == "REL#licensed_under#rel-1"
        assert "dist-7" not in keys.sk_relationship("licensed_under", "rel-1")

    def test_a_minted_id_is_opaque_and_prefixed(self) -> None:
        """Opaque means nothing in it is derived from what it points at.

        The source and target are deliberately non-hex strings, because the body is
        hex — asserting "'a' not in the body" would fail on a hex digit rather than
        on a leaked identifier, which is a test that reports the wrong thing.
        """
        rel = new_relationship(
            source_asset_id="source-zulu", target_asset_id="target-quebec", edge_type="USES"
        )
        body = rel["relationship_id"].removeprefix("rel_")
        assert rel["relationship_id"].startswith("rel_")
        assert len(body) == 16
        assert all(character in "0123456789abcdef" for character in body)
        for leaked in ("source-zulu", "target-quebec", "USES", "zulu", "quebec"):
            assert leaked not in rel["relationship_id"]

    def test_a_supplied_id_is_used_verbatim_so_a_replay_is_idempotent(self, repo) -> None:
        rel = new_relationship(
            source_asset_id="a-1",
            target_asset_id="dist-7",
            edge_type="licensed_under",
            relationship_id="rel-fixed",
        )
        repo.put_relationship(TENANT, rel)
        repo.put_relationship(TENANT, rel)
        assert len(repo.list_relationships(TENANT, "a-1")) == 1


class TestPerTypeUniqueness:
    def test_duplicate_of_is_single_instance(self) -> None:
        """A statement about identity, so it can only be true once."""
        assert uniqueness_for("DUPLICATE_OF") is RelationshipUniqueness.SINGLE_INSTANCE

    def test_the_contract_style_types_are_multi_instance(self) -> None:
        assert uniqueness_for("ATTACHES_TO") is RelationshipUniqueness.MULTI_INSTANCE
        assert uniqueness_for("GROUPED_WITH") is RelationshipUniqueness.MULTI_INSTANCE

    def test_an_undeclared_type_defaults_to_multi_instance(self) -> None:
        """The safe direction: a wrong "exactly one" default would drop writes."""
        assert uniqueness_for("licensed_under") is RelationshipUniqueness.MULTI_INSTANCE
        assert "licensed_under" not in RELATIONSHIP_UNIQUENESS

    def test_a_second_single_instance_edge_to_one_target_is_refused(self, repo) -> None:
        first = new_relationship(
            source_asset_id="a-1", target_asset_id="canonical", edge_type="DUPLICATE_OF"
        )
        second = new_relationship(
            source_asset_id="a-1", target_asset_id="canonical", edge_type="DUPLICATE_OF"
        )
        repo.put_relationship(TENANT, first)
        with pytest.raises(RelationshipAlreadyExists) as exc:
            repo.put_relationship(TENANT, second)
        assert "single_instance" in str(exc.value)

    def test_a_single_instance_replay_of_the_same_edge_is_not_a_conflict(self, repo) -> None:
        """A retried create must be a no-op, not a 409 the caller cannot resolve."""
        rel = new_relationship(
            source_asset_id="a-1",
            target_asset_id="canonical",
            edge_type="DUPLICATE_OF",
            relationship_id="rel-fixed",
        )
        repo.put_relationship(TENANT, rel)
        repo.put_relationship(TENANT, rel)
        assert len(repo.list_relationships(TENANT, "a-1")) == 1

    def test_a_single_instance_edge_to_a_DIFFERENT_target_is_allowed(self, repo) -> None:
        """The constraint is per target, not per type — an asset may use many assets."""
        repo.put_relationship(
            TENANT,
            new_relationship(
                source_asset_id="a-1", target_asset_id="canon-1", edge_type="DUPLICATE_OF"
            ),
        )
        repo.put_relationship(
            TENANT,
            new_relationship(
                source_asset_id="a-1", target_asset_id="canon-2", edge_type="DUPLICATE_OF"
            ),
        )
        assert len(repo.list_relationships(TENANT, "a-1")) == 2


class TestClaimRowsAreInvisibleToCallers:
    def test_a_claim_row_is_not_returned_as_an_edge(self, repo) -> None:
        """A caller counting edges must not count constraints."""
        repo.put_relationship(
            TENANT,
            new_relationship(
                source_asset_id="a-1", target_asset_id="canon", edge_type="DUPLICATE_OF"
            ),
        )
        rels = repo.list_relationships(TENANT, "a-1")
        assert len(rels) == 1
        assert all(r.get("entity_type") != "relationship_claim" for r in rels)

    def test_the_claim_prefix_cannot_collide_with_the_edge_prefix(self) -> None:
        """``RELCLAIM#`` does not begin with ``REL#`` — the '#' is at a different index."""
        assert not keys.sk_relationship_claim("USES", "a-2").startswith("REL#")


class TestDeleteIsByIdentity:
    def test_deleting_one_of_two_edges_leaves_the_other(self, repo) -> None:
        first = new_relationship(
            source_asset_id="a-1", target_asset_id="dist-7", edge_type="licensed_under"
        )
        second = new_relationship(
            source_asset_id="a-1", target_asset_id="dist-7", edge_type="licensed_under"
        )
        repo.put_relationship(TENANT, first)
        repo.put_relationship(TENANT, second)
        repo.delete_relationship(TENANT, "a-1", first["relationship_id"])
        remaining = repo.list_relationships(TENANT, "a-1")
        assert [r["relationship_id"] for r in remaining] == [second["relationship_id"]]

    def test_deleting_a_single_instance_edge_releases_its_claim(self, repo) -> None:
        """Otherwise the target is permanently unlinkable — a claim with no edge."""
        rel = new_relationship(
            source_asset_id="a-1", target_asset_id="canon", edge_type="DUPLICATE_OF"
        )
        repo.put_relationship(TENANT, rel)
        repo.delete_relationship(TENANT, "a-1", rel["relationship_id"])
        # Re-linking must now succeed.
        repo.put_relationship(
            TENANT,
            new_relationship(
                source_asset_id="a-1", target_asset_id="canon", edge_type="DUPLICATE_OF"
            ),
        )
        assert len(repo.list_relationships(TENANT, "a-1")) == 1

    def test_deleting_an_unknown_id_is_a_no_op(self, repo) -> None:
        repo.delete_relationship(TENANT, "a-1", "rel-nope")
        assert repo.list_relationships(TENANT, "a-1") == []


class TestTheReverseLookupSurvives:
    def test_two_edges_to_one_target_are_two_index_entries(self, repo) -> None:
        """The delete-integrity guard reads GSI1; one overwriting the other would hide an edge."""
        first = new_relationship(
            source_asset_id="a-1", target_asset_id="dist-7", edge_type="licensed_under"
        )
        second = new_relationship(
            source_asset_id="a-1", target_asset_id="dist-7", edge_type="licensed_under"
        )
        repo.put_relationship(TENANT, first)
        repo.put_relationship(TENANT, second)
        hits = repo.find_relationships_to(TENANT, "dist-7")
        assert {h["relationship_id"] for h in hits} == {
            first["relationship_id"],
            second["relationship_id"],
        }


class TestTheDomainServiceStillGuards:
    def test_a_self_reference_is_still_refused(self, repo) -> None:
        with pytest.raises(ValueError, match="itself"):
            add_relationship(
                repo,
                tenant_id=TENANT,
                source_asset_id="a-1",
                target_asset_id="a-1",
                edge_type="USES",
                metadata={},
                user_id="u-1",
            )

    def test_a_missing_source_is_still_refused(self, repo) -> None:
        with pytest.raises(ValueError, match="source asset"):
            add_relationship(
                repo,
                tenant_id=TENANT,
                source_asset_id="nope",
                target_asset_id="a-2",
                edge_type="USES",
                metadata={},
                user_id="u-1",
            )

    def test_the_edge_records_its_declared_policy(self, repo) -> None:
        """Stored so a reader can see the rule without importing the table."""
        rel = new_relationship(
            source_asset_id="a-1", target_asset_id="canon", edge_type="DUPLICATE_OF"
        )
        assert rel["uniqueness"] == "single_instance"


class TestDerivedFromEdge:
    """``DERIVED_FROM`` — a new asset produced by altering another's content.

    The line against a Representation is whether the CONTENT changed: a different
    container or codec is a representation of the same asset, while an edit (an AI
    modification, a reframe) is a new asset pointing back at its source.
    """

    def test_is_multi_instance(self):
        # One source legitimately yields many derivatives — several crops, a
        # background removal and an upscale of one photo are four independent
        # works. single_instance would make the second silently replace the first.
        assert uniqueness_for("DERIVED_FROM") is RelationshipUniqueness.MULTI_INSTANCE

    def test_policy_is_declared_not_inherited(self):
        # The default for an unlisted type is already multi_instance, so this
        # asserts the intent is on the record rather than accidental.
        assert "DERIVED_FROM" in RELATIONSHIP_UNIQUENESS

    def test_identity_statements_stay_single_instance(self):
        # Adding an edge type must not have loosened the one that is a statement
        # about identity, which the dedup path assumes.
        assert uniqueness_for("DUPLICATE_OF") is RelationshipUniqueness.SINGLE_INSTANCE


class TestVersionOfEdgeIsRetired:
    """Versions live inside one asset (representation versions), so the cross-asset
    ``VERSION_OF`` edge is refused like any unknown type."""

    def test_the_request_model_rejects_version_of(self) -> None:
        from domain.models import CreateRelationshipRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            CreateRelationshipRequest(target_asset_id="a-2", type="VERSION_OF")

    def test_the_type_is_absent_from_the_enum_and_the_policy_table(self) -> None:
        from domain.models import RelationshipType

        assert "VERSION_OF" not in {t.value for t in RelationshipType}
        assert "VERSION_OF" not in RELATIONSHIP_UNIQUENESS
