"""EntityRepository on the two-table layout, against moto.

Replaces the old mock-based relationship tests, which pinned the single-table
``REL#{source}#{id}`` / ``RELIN#{target}#{id}`` pair and the counter bumps.
"""

from __future__ import annotations

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as keys
from tests._support.entity_tables import create_entity_tables, partition
from tests.entities.domain.metadata_fakes import AcceptingValidator

T = "tenant-a"


def C():
    from domain.activity import ActivityContext

    return ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": "u1"}})


@pytest.fixture()
def tables(monkeypatch):
    from infra import entity_writes, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        yield create_entity_tables(monkeypatch)


@pytest.fixture()
def repo(tables):
    from infra.repositories import EntityRepository

    return EntityRepository()


def _entity(repo, entity_id: str, **extra):
    return repo.create(
        {
            "tenant_id": T,
            "entity_id": entity_id,
            "entity_type_id": "person",
            "name": entity_id,
            **extra,
        },
        ctx=C(),
        if_absent=True,
    )


def _link(
    repo, rel_id: str, source: str, target: str, *, source_type="person", target_type="person", **kw
):
    return repo.create_relationship(
        T,
        relationship_id=rel_id,
        relationship_type="knows",
        source_id=source,
        source_type=source_type,
        target_id=target,
        target_type=target_type,
        metadata={"confidence": 0.5},
        ctx=C(),
        **kw,
    )


class TestCore:
    def test_create_writes_core_in_the_entity_partition(self, repo, tables):
        created = _entity(repo, "e1", PK="TENANT#evil", SK="ENTITY#evil", score=0.25)
        assert "PK" not in created and "ENUM_PK" not in created
        rows = {r["SK"]: r for r in partition(tables.data, keys.entity_pk(T, "e1"))}
        row = rows["CORE"]
        assert "CORE#V#000000000001" in rows
        assert row["ENUM_PK"].startswith(f"TENANT#{T}#SHARD#")
        assert repo.get(T, "e1")["score"] == pytest.approx(0.25)

    def test_every_change_writes_a_version_and_an_activity_row(self, repo, tables):
        _entity(repo, "e1")
        after = repo.update(T, "e1", {"name": "New"}, ctx=C())
        assert after["core_version"] == 2
        rows = partition(tables.data, keys.entity_pk(T, "e1"))
        acts = [r for r in rows if r["SK"].startswith("ACT#")]
        assert [a["kind"] for a in acts] == ["entity.created", "entity.updated"]
        assert acts[1]["changed_fields"] == ["name"] and acts[1]["to_version"] == 2
        assert {"CORE#V#000000000001", "CORE#V#000000000002"} <= {r["SK"] for r in rows}

    def test_a_stale_expected_version_is_refused(self, repo):
        from domain.write_errors import EntityWriteError

        _entity(repo, "e1")
        repo.update(T, "e1", {"name": "A"}, ctx=C())
        with pytest.raises(EntityWriteError) as info:
            repo.update(T, "e1", {"name": "B"}, ctx=C(), expected_version=1)
        assert info.value.code == "VERSION_CONFLICT"

    def test_trashed_entities_refuse_ordinary_writes(self, repo):
        from domain.write_errors import EntityWriteError

        _entity(repo, "e1")
        assert repo.soft_delete(T, "e1", ctx=C())["status"] == "deleted"
        with pytest.raises(EntityWriteError) as info:
            repo.update(T, "e1", {"name": "x"}, ctx=C())
        assert info.value.code == "ENTITY_TRASHED"

    def test_create_if_absent_converges(self, repo):
        assert _entity(repo, "e1") is not None
        assert _entity(repo, "e1") is None

    def test_update_returns_none_for_a_missing_entity(self, repo):
        assert repo.update(T, "missing", {"name": "x"}, ctx=C()) is None

    def test_update_strips_keys_and_cannot_move_the_entity(self, repo):
        _entity(repo, "e1")
        updated = repo.update(T, "e1", {"name": "New", "entity_id": "other", "lat": 1.5}, ctx=C())
        assert updated["name"] == "New" and updated["entity_id"] == "e1"
        assert "PK" not in updated

    def test_batch_get(self, repo):
        for e in ("e1", "e2"):
            _entity(repo, e)
        assert set(repo.batch_get(T, ["e1", "e2", "missing", "e1"])) == {"e1", "e2"}

    def test_merge_refuses_a_merged_survivor(self, repo):
        from infra.repositories import MergeTargetMergedError

        for e in ("a", "b", "c"):
            _entity(repo, e)
        repo.merge_into(T, "b", "c", {}, ctx=C())
        with pytest.raises(MergeTargetMergedError):
            repo.merge_into(T, "a", "b", {}, ctx=C())
        assert repo.merge_into(T, "missing", "c", {}, ctx=C()) is None

    def test_merge_writes_a_redirect_and_activity_on_both(self, repo, tables):
        _entity(repo, "a")
        _entity(repo, "b")
        repo.merge_into(T, "a", "b", {}, ctx=C())
        survivor = {r["SK"]: r for r in partition(tables.data, keys.entity_pk(T, "b"))}
        assert "MERGED#a" in survivor
        assert any(r.get("kind") == "entity.absorbed" for r in survivor.values())
        loser = repo.get(T, "a")
        assert loser["lifecycle_state"] == "merged" and loser["merged_into"] == "b"

    def test_enumeration_visits_every_entity_once_across_pages(self, repo):
        created = {f"e{i}" for i in range(40)}
        for e in created:
            _entity(repo, e)
        seen: list[str] = []
        cursor = None
        while True:
            ids, cursor = repo.enumerate_entity_ids(T, cursor=cursor, limit=7)
            seen.extend(ids)
            if cursor is None:
                break
        assert sorted(seen) == sorted(created)


class TestMetadata:
    def test_create_writes_initial_namespaces_and_get_assembles_them(self, repo, tables):
        created = _entity(repo, "e1", metadata={"bio": {"born": 1970}})
        assert created["metadata"] == {"bio": {"born": 1970}}
        core = tables.data.get_item(Key={"PK": keys.entity_pk(T, "e1"), "SK": "CORE"})["Item"]
        assert "metadata" not in core
        assert repo.get(T, "e1")["metadata"] == {"bio": {"born": 1970}}
        assert "metadata" not in repo.get(T, "e1", with_metadata=False)
        sks = {r["SK"] for r in partition(tables.data, keys.entity_pk(T, "e1"))}
        assert {"META#A#bio", "META#V#bio#000000000001"} <= sks

    def test_write_metadata_commits_versions_alias_and_activity(self, repo, tables):
        from domain.metadata_write import MetadataWrite

        _entity(repo, "e1")
        rows = repo.write_metadata(
            T,
            "e1",
            [
                MetadataWrite(
                    namespace="bio",
                    alias={"production": 1, "latest": 1, "production_value": {"a": 1}},
                    version=1,
                    record={"value": {"a": 1}},
                ),
                MetadataWrite(
                    namespace="loose", alias={"production_value": {"b": 2}, "versioned": False}
                ),
            ],
            ctx=C(),
        )
        assert [r["namespace"] for r in rows] == ["bio", "loose"]
        assert len({r["activity_id"] for r in rows}) == 2
        assert repo.get(T, "e1")["metadata"] == {"bio": {"a": 1}, "loose": {"b": 2}}
        assert [v["meta_version"] for v in repo.list_meta_versions(T, "e1", "bio")] == [1]

    def test_a_moved_alias_cancels_the_write(self, repo):
        from domain.metadata_write import MetadataWrite
        from domain.write_errors import ConditionFailed

        _entity(repo, "e1", metadata={"bio": {"a": 1}})
        stale = MetadataWrite(
            namespace="bio",
            alias={"production": 2, "latest": 2, "production_value": {"a": 2}},
            expected_latest=0,
            version=2,
            record={"value": {"a": 2}},
        )
        with pytest.raises(ConditionFailed) as info:
            repo.write_metadata(T, "e1", [stale], ctx=C())
        assert info.value.label == "alias:bio"
        assert repo.get(T, "e1")["metadata"] == {"bio": {"a": 1}}

    def test_metadata_cannot_go_through_core_update(self, repo):
        _entity(repo, "e1")
        with pytest.raises(ValueError):
            repo.update(T, "e1", {"metadata": {}}, ctx=C())


class TestRelationships:
    def test_a_link_records_primary_and_mirror_activity(self, repo, tables):
        _entity(repo, "a")
        _entity(repo, "b")
        _link(repo, "rel-1", "a", "b")
        acts = {
            r["entity_id"]: r
            for pk in (keys.entity_pk(T, "a"), keys.entity_pk(T, "b"))
            for r in partition(tables.data, pk)
            if r.get("kind") == "relationship.added"
        }
        assert (acts["a"]["role"], acts["b"]["role"]) == ("primary", "mirror")
        assert acts["a"]["operation_id"] == acts["b"]["operation_id"]
        assert acts["a"]["related"] == [{"kind": "entity", "id": "b", "role": "target"}]

    def test_a_link_to_a_trashed_entity_is_refused_but_removal_is_not(self, repo):
        from domain.write_errors import EntityWriteError

        _entity(repo, "a")
        _entity(repo, "b")
        _link(repo, "rel-1", "a", "b")
        repo.soft_delete(T, "b", ctx=C())
        with pytest.raises(EntityWriteError) as info:
            _link(repo, "rel-2", "a", "b", if_absent=True)
        assert info.value.code == "ENTITY_TRASHED"
        assert repo.delete_relationship(T, "a", "rel-1", ctx=C()) is not None

    def test_a_link_writes_one_row_in_each_endpoint_and_no_counter(self, repo, tables):
        _entity(repo, "a")
        _entity(repo, "b")
        row = _link(repo, "rel-1", "a", "b")
        assert row["direction"] == "outgoing" and "PK" not in row
        (src,) = [
            r for r in partition(tables.data, keys.entity_pk(T, "a")) if r["SK"] == "REL#rel-1"
        ]
        (dst,) = [
            r for r in partition(tables.data, keys.entity_pk(T, "b")) if r["SK"] == "REL#rel-1"
        ]
        assert (src["direction"], dst["direction"]) == ("outgoing", "incoming")
        assert "relationship_count" not in repo.get(T, "a")

    def test_either_endpoint_reads_and_deletes(self, repo, tables):
        _entity(repo, "a")
        _entity(repo, "b")
        _link(repo, "rel-1", "a", "b")
        assert repo.get_relationship(T, "b", "rel-1")["source_id"] == "a"
        assert repo.delete_relationship(T, "b", "rel-1", ctx=C())["relationship_id"] == "rel-1"
        assert repo.list_relationships(T, "a") == [] and repo.list_relationships(T, "b") == []
        assert repo.delete_relationship(T, "a", "rel-1", ctx=C()) is None

    def test_a_non_member_cannot_see_or_delete_the_link(self, repo):
        for e in ("a", "b", "c"):
            _entity(repo, e)
        _link(repo, "rel-1", "a", "b")
        assert repo.get_relationship(T, "c", "rel-1") is None
        assert repo.delete_relationship(T, "c", "rel-1", ctx=C()) is None

    def test_if_absent_converges_on_the_existing_link(self, repo):
        _entity(repo, "a")
        _entity(repo, "b")
        assert _link(repo, "rel-1", "a", "b", if_absent=True) is not None
        assert _link(repo, "rel-1", "a", "b", if_absent=True) is None

    def test_a_missing_entity_endpoint_cancels_the_write(self, repo):
        from domain.write_errors import EntityWriteError

        _entity(repo, "a")
        with pytest.raises(EntityWriteError):
            _link(repo, "rel-1", "a", "missing", if_absent=True)
        assert repo.list_relationships(T, "a") == []

    def test_self_link_is_one_row_counted_in_both_roles(self, repo, tables):
        _entity(repo, "a")
        _link(repo, "rel-1", "a", "a")
        rels = [
            r for r in partition(tables.data, keys.entity_pk(T, "a")) if r["SK"].startswith("REL#")
        ]
        assert [r["direction"] for r in rels] == ["self"]
        assert repo.count_relationships_of_type(T, "a", "knows", as_source=True) == 1
        assert repo.count_relationships_of_type(T, "a", "knows", as_source=False) == 1
        repo.delete_relationship(T, "a", "rel-1", ctx=C())
        assert repo.list_relationships(T, "a") == []

    def test_direction_filters_and_cardinality_counts(self, repo):
        for e in ("a", "b", "c"):
            _entity(repo, e)
        _link(repo, "r1", "a", "b")
        _link(repo, "r2", "c", "a")
        assert [r["relationship_id"] for r in repo.list_outgoing_relationships(T, "a")] == ["r1"]
        assert [r["relationship_id"] for r in repo.list_incoming_relationships(T, "a")] == ["r2"]
        assert repo.count_relationships_of_type(T, "a", "knows", as_source=True) == 1
        assert repo.count_relationships_of_type(T, "a", "other", as_source=True) == 0

    def test_asset_links_live_in_the_asset_partition(self, repo, tables):
        _entity(repo, "e1")
        _link(repo, "rel-a", "asset-1", "e1", source_type="asset")
        assert [r["relationship_id"] for r in repo.list_asset_relationships(T, "asset-1")] == [
            "rel-a"
        ]
        assert {r["PK"] for r in partition(tables.data, keys.asset_pk(T, "asset-1"))} == {
            keys.asset_pk(T, "asset-1")
        }
        assert repo.delete_asset_relationship(T, "asset-1", "rel-a", ctx=C()) is not None
        assert repo.list_relationships(T, "e1") == []

    def test_rebuild_feed_emits_each_link_exactly_once(self, repo):
        for e in ("a", "b", "c"):
            _entity(repo, e)
        _link(repo, "r1", "a", "b")
        _link(repo, "r2", "b", "b")
        _link(repo, "r3", "asset-1", "c", source_type="asset")
        seen: list[str] = []
        cursor = None
        while True:
            rows, cursor = repo.scan_relationships(T, limit=10, cursor=cursor)
            seen.extend(r["relationship_id"] for r in rows)
            if cursor is None:
                break
        assert sorted(seen) == ["r1", "r2", "r3"]


class TestPrimaryAsset:
    def test_conditional_assignment(self, repo):
        _entity(repo, "e1", entity_type_id="organization")
        assert repo.set_primary_asset_if_absent(T, "e1", "a1", ctx=C())
        assert not repo.set_primary_asset_if_absent(T, "e1", "a2", ctx=C())
        assert not repo.repoint_primary_asset(
            T, "e1", expected_asset_id="a2", new_asset_id="a3", ctx=C()
        )
        assert repo.repoint_primary_asset(
            T, "e1", expected_asset_id="a1", new_asset_id=None, ctx=C()
        )
        assert "primary_asset_id" not in repo.get(T, "e1")

    def test_a_person_is_never_auto_assigned_a_primary(self, repo):
        """A frame of some programme is not a portrait: only a human sets a person's."""
        _entity(repo, "p1")
        assert not repo.set_primary_asset_if_absent(T, "p1", "a1", ctx=C())
        assert "primary_asset_id" not in repo.get(T, "p1")

    def test_a_persons_chosen_primary_clears_instead_of_promoting(self, repo):
        _entity(repo, "p1", primary_asset_id="chosen")
        assert repo.repoint_primary_asset(
            T, "p1", expected_asset_id="chosen", new_asset_id="other", ctx=C()
        )
        assert "primary_asset_id" not in repo.get(T, "p1")


class TestControlTable:
    def test_catalog_rows_live_in_the_control_table(self, repo, tables):
        repo.upsert_entity_type(
            T,
            "blk-person",
            slug="person",
            display_name="Person",
            origin="tenant",
            source_updated_at="2026-01-01T00:00:00Z",
            major_statuses={"1": "active"},
        )
        assert repo.get_entity_type(T, "blk-person") is not None
        assert partition(tables.control, keys.tenant_pk(T))
        assert not tables.data.scan()["Items"]

    def test_the_resolvable_major_lives_on_the_type_row(self, repo, tables):
        """``GET /entities?type=`` reads field capabilities from this major, so it is written
        with the row and re-derived when a version event changes the statuses."""
        repo.upsert_entity_type(
            "SYSTEM",
            "blk-loc",
            slug="location",
            display_name="Location",
            origin="system",
            source_updated_at="2026-01-01T00:00:00Z",
            major_statuses={"1": "active", "3": "active"},
        )
        row = repo.get_entity_type_by_slug(T, "location")
        assert row["resolvable_major"] == 3

        assert repo.set_entity_type_majors(
            "SYSTEM", "blk-loc", {"1": "active", "3": "deprecated"}, expected_revision=None
        )
        row = repo.get_entity_type("SYSTEM", "blk-loc")
        assert row["resolvable_major"] == 1
        assert row["majors_revision"] == 1

        # Every major archived: no resolvable major at all.
        assert repo.set_entity_type_majors("SYSTEM", "blk-loc", {}, expected_revision=1)
        assert "resolvable_major" not in repo.get_entity_type("SYSTEM", "blk-loc")

    def test_a_relationship_row_carries_its_resolvable_major_the_same_way(self, repo, tables):
        repo.upsert_relationship_type(
            T,
            "blk-rel",
            name="memberOf",
            display_name="Member Of",
            major_statuses={"1": "active", "2": "active"},
        )
        row = repo.get_relationship_type(T, "blk-rel")
        assert row["resolvable_major"] == 2

        assert repo.set_relationship_type_majors(
            T, "blk-rel", {"1": "active", "2": "deprecated"}, expected_revision=None
        )
        row = repo.get_relationship_type(T, "blk-rel", consistent=True)
        assert row["resolvable_major"] == 1
        assert row["majors_revision"] == 1
        # The write touched the row it names and no entity-type row appeared beside it.
        assert repo.get_entity_type(T, "blk-rel") is None
        assert (
            repo.set_relationship_type_majors(
                T, "blk-none", {"1": "active"}, expected_revision=None
            )
            is False
        )

    def test_a_stale_revision_loses_and_is_retried(self, repo, tables):
        from botocore.exceptions import ClientError

        repo.upsert_entity_type(
            T, "blk-p", slug="p", display_name="P", major_statuses={"1": "active"}
        )
        assert repo.set_entity_type_majors(T, "blk-p", {"1": "active"}, expected_revision=None)
        with pytest.raises(ClientError):
            repo.set_entity_type_majors(T, "blk-p", {}, expected_revision=None)

    def test_a_tombstone_is_never_given_majors(self, repo, tables):
        repo.upsert_entity_type(T, "blk-gone", slug="gone", display_name="Gone")
        repo.remove_entity_type(T, "blk-gone", removed_at="2026-01-02T00:00:00Z")
        assert (
            repo.set_entity_type_majors(T, "blk-gone", {"1": "active"}, expected_revision=None)
            is False
        )
        assert (
            repo.set_entity_type_majors(T, "blk-never", {"1": "active"}, expected_revision=None)
            is False
        )
        assert repo.get_entity_type(T, "blk-never") is None


class TestMetadataServiceEndToEnd:
    """The real metadata service over the real repository, against moto."""

    class _Direct:
        def resolve(self, applied_schemas, namespace):  # noqa: ARG002
            return {"write_mode": "direct"}

    class _Gated:
        def resolve(self, applied_schemas, namespace):  # noqa: ARG002
            return {"write_mode": "review"}

    def _patch(self, repo, patch, resolver):
        from domain.metadata_service import apply_metadata_patch

        return apply_metadata_patch(
            repo,
            tenant_id=T,
            entity_id="e1",
            patch=patch,
            user_id="u1",
            write_mode_resolver=resolver,
            validator=AcceptingValidator(),
            ctx=C(),
        )

    def test_patch_versions_assembles_and_records_one_row_per_namespace(self, repo, tables):
        _entity(repo, "e1", metadata={"bio": {"born": 1970}})
        result = self._patch(repo, {"bio": {"city": "Oslo"}, "extra": {"x": 1}}, self._Direct())
        assert result.created_versions == {"bio": 2, "extra": 1}
        assert repo.get(T, "e1")["metadata"] == {
            "bio": {"born": 1970, "city": "Oslo"},
            "extra": {"x": 1},
        }
        acts = [
            r
            for r in partition(tables.data, keys.entity_pk(T, "e1"))
            if r.get("kind") == "metadata.written"
        ]
        assert sorted(a["namespace"] for a in acts) == ["bio", "extra"]
        assert len({a["operation_id"] for a in acts}) == 2

    def test_a_candidate_leaves_production_untouched_until_promoted(self, repo):
        from domain.metadata_service import repoint_production

        _entity(repo, "e1", metadata={"bio": {"born": 1970}})
        self._patch(repo, {"bio": {"born": 1971}}, self._Gated())
        assert repo.get(T, "e1")["metadata"]["bio"] == {"born": 1970}
        res = repoint_production(
            repo,
            tenant_id=T,
            entity_id="e1",
            namespace="bio",
            n=2,
            user_id="u2",
            action="promote",
            ctx=C(),
        )
        assert res == {"from_version": 1, "to_version": 2, "value": {"born": 1971}}
        assert repo.get(T, "e1")["metadata"]["bio"] == {"born": 1971}
        assert "candidate" not in repo.get_meta_alias(T, "e1", "bio")

    def test_a_concurrent_writer_is_absorbed_by_re_planning(self, repo, monkeypatch):
        from domain.metadata_write import MetadataWrite

        _entity(repo, "e1", metadata={"bio": {"a": 1}})
        real = repo.write_metadata
        raced = []

        def racing(*args, **kwargs):
            if not raced:
                raced.append(1)
                real(
                    T,
                    "e1",
                    [
                        MetadataWrite(
                            namespace="bio",
                            alias={"production": 2, "latest": 2, "production_value": {"a": 2}},
                            expected_latest=1,
                            version=2,
                            record={"value": {"a": 2}},
                        )
                    ],
                    ctx=C(),
                )
            return real(*args, **kwargs)

        monkeypatch.setattr(repo, "write_metadata", racing)
        result = self._patch(repo, {"bio": {"b": 3}}, self._Direct())
        assert result.created_versions == {"bio": 3}
        assert repo.get(T, "e1")["metadata"]["bio"] == {"a": 2, "b": 3}

    def test_writes_to_a_trashed_entity_are_refused(self, repo):
        from domain.write_errors import EntityWriteError

        _entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=C())
        with pytest.raises(EntityWriteError) as info:
            self._patch(repo, {"bio": {"x": 1}}, self._Direct())
        assert info.value.code == "ENTITY_TRASHED"
