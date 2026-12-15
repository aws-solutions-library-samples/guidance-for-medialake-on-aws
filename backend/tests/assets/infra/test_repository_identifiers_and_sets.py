"""Moto-backed: asset identifiers and producer-owned relationship sets.

The two invariants that matter are structural, so they are checked against a real table:
a pointer and its mirror never come apart (a lookup can always be undone by a replace),
and a producer's set edges stay out of the asset tree a ``GET /assets/{id}`` reads.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"
T = "tenant-1"


def _create_table(ddb):
    return ddb.create_table(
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
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


def _core(repo, asset_id, **extra):
    repo.put_meta_core(
        T, asset_id, {"asset_id": asset_id, "tenant_id": T, "title": asset_id, **extra}
    )


def _pointer_assets(repo, scope, value):
    from domain.asset_identifiers import normalise

    found = repo.lookup_identifiers(T, scope, [normalise(value)])
    return sorted(row["asset_id"] for row in found[normalise(value)])


class TestIdentifiers:
    def test_a_replace_sets_each_named_scope_and_leaves_the_rest(self, repo):
        _core(repo, "a1")
        repo.replace_asset_identifiers(T, "a1", {"reel": ["A001"], "tape": ["T-9"]})
        repo.replace_asset_identifiers(T, "a1", {"reel": ["A002", "a001"]})

        mirrors = {(r["scope"], r["value"]) for r in repo.list_asset_identifiers(T, "a1")}
        # `a001` is A001 normalised, kept with its new spelling; `tape` was not named.
        assert mirrors == {("reel", "A002"), ("reel", "a001"), ("tape", "T-9")}
        assert _pointer_assets(repo, "reel", "A001") == ["a1"]
        assert _pointer_assets(repo, "reel", "A002") == ["a1"]

    def test_clearing_a_scope_removes_its_pointers_too(self, repo):
        _core(repo, "a1")
        repo.replace_asset_identifiers(T, "a1", {"reel": ["A001"]})
        repo.replace_asset_identifiers(T, "a1", {"reel": []})
        assert repo.list_asset_identifiers(T, "a1") == []
        assert _pointer_assets(repo, "reel", "A001") == []

    def test_one_value_names_every_asset_that_carries_it(self, repo):
        for asset_id in ("a1", "a2"):
            _core(repo, asset_id)
            repo.replace_asset_identifiers(T, asset_id, {"reel": ["A001"]})
        assert _pointer_assets(repo, "reel", " a001 ") == ["a1", "a2"]

    def test_a_purge_takes_the_pointers_with_it(self, repo):
        _core(repo, "a1")
        repo.replace_asset_identifiers(T, "a1", {"clip-name": ["A001C003"]})
        repo.permanently_delete(T, "a1")
        assert _pointer_assets(repo, "clip-name", "A001C003") == []

    def test_the_mirrors_stay_out_of_the_asset_tree(self, repo):
        _core(repo, "a1")
        repo.replace_asset_identifiers(T, "a1", {"reel": ["A001"]})
        assert {row.get("entity_type") for row in repo.get_asset_tree(T, "a1")} == {"asset_core"}

    def test_a_mint_commits_the_registration_identifiers_with_the_asset(self, repo):
        repo.mint_asset_atomic(
            T,
            "a1",
            core={"asset_id": "a1", "tenant_id": T, "title": "A001C003.mov"},
            representation={"representation_id": "r1"},
            component={"component_id": "c1"},
            location={"location_id": "l1"},
            provider="s3",
            uri="s3://bucket/dailies/A001C003.mov",
            identifiers={"filename": "A001C003.mov", "clip-name": "A001C003"},
        )
        assert _pointer_assets(repo, "clip-name", "a001c003") == ["a1"]
        assert _pointer_assets(repo, "filename", "A001C003.MOV") == ["a1"]


class TestCoresInBatch:
    def test_existing_cores_are_returned_by_id_and_missing_ones_are_absent(self, repo):
        _core(repo, "a1")
        _core(repo, "a2", is_deleted=True)
        cores = repo.find_meta_cores(T, ["a1", "a2", "nope", "a1"])
        assert sorted(cores) == ["a1", "a2"]
        assert cores["a2"]["is_deleted"] is True


class TestRelationshipSets:
    def _edge(self, target, producer="edl:e1", **metadata):
        from domain.relationship_sets import set_relationship_id

        return {
            "relationship_id": set_relationship_id(T, "DERIVED_FROM", "cut", target, producer),
            "source_asset_id": "cut",
            "target_asset_id": target,
            "edge_type": "DERIVED_FROM",
            "uniqueness": "multi_instance",
            "metadata": metadata,
            "producer": producer,
        }

    def test_a_set_is_read_back_by_type_and_producer_only(self, repo):
        repo.write_relationship_set(
            T,
            puts=[self._edge("c1"), self._edge("c2", producer="edl:e2")],
            deletes=[],
        )
        # A hand-made edge of the same type is not part of any producer's set.
        repo.put_relationship(
            T,
            {
                "relationship_id": "rel_hand",
                "source_asset_id": "cut",
                "target_asset_id": "c3",
                "edge_type": "DERIVED_FROM",
                "uniqueness": "multi_instance",
                "metadata": {},
            },
        )
        rows = repo.list_relationship_set(T, "cut", "DERIVED_FROM", "edl:e1")
        assert [row["target_asset_id"] for row in rows] == ["c1"]

    def test_deleting_from_a_set_removes_the_edge_and_its_reverse_index_entry(self, repo):
        edge = self._edge("c1")
        repo.write_relationship_set(T, puts=[edge], deletes=[])
        assert len(repo.find_relationships_to(T, "c1")) == 1
        repo.write_relationship_set(T, puts=[], deletes=[edge])
        assert repo.list_relationship_set(T, "cut", "DERIVED_FROM", "edl:e1") == []
        assert repo.find_relationships_to(T, "c1") == []

    def test_set_edges_stay_out_of_the_asset_tree_and_hand_made_ones_stay_in(self, repo):
        _core(repo, "cut")
        repo.write_relationship_set(T, puts=[self._edge("c1")], deletes=[])
        repo.put_relationship(
            T,
            {
                "relationship_id": "rel_hand",
                "source_asset_id": "cut",
                "target_asset_id": "c3",
                "edge_type": "REFERENCES",
                "uniqueness": "multi_instance",
                "metadata": {},
            },
        )
        tree = repo.get_asset_tree(T, "cut")
        assert sorted(
            row.get("relationship_id", "")
            for row in tree
            if row.get("entity_type") == "relationship"
        ) == ["rel_hand"]
        # The relationships route still lists both.
        assert len(repo.list_relationships(T, "cut")) == 2
