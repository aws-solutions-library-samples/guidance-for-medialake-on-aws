"""Moto-backed tests for the vector index and route repositories.

These run against a real (mocked) DynamoDB rather than a fake, because the three
things most likely to be wrong here are all things a fake would happily accept:

* **The GSI1 query actually hits GSI1.** A key condition that does not match the
  index's key schema fails at query time, not at write time — so only a real table
  catches it.
* **Optimistic concurrency actually rejects.** A `ConditionExpression` typo passes
  every unit test and then never guards anything.
* **`begins_with` on the composite selector actually narrows.** The prefix logic is
  tested in isolation elsewhere; this is where it meets a sort key.

There is deliberately no `delete_item` anywhere in either repository, and
:class:`TestNothingIsEverHardDeleted` asserts that rather than trusting it.
"""

from __future__ import annotations

import boto3
import pytest
from domain.vector_index import IndexStatus, VectorIndex, VectorIndexError
from domain.vector_route import (
    RouteAmbiguousError,
    RouteNotFoundError,
    VectorRoute,
)
from infra.vector_index_repository import SYSTEM_ORDINAL_CEILING, VectorIndexRepository
from infra.vector_keys import INDEX_SEQUENCE_SK, index_pk
from infra.vector_mappings import SYSTEM_VECTOR_INDEXES, SYSTEM_VECTOR_ROUTES, index_record
from infra.vector_route_repository import VectorRouteRepository
from moto import mock_aws

from shared_utilities.exceptions import ConflictError, NotFoundError

_TABLE = "test-config-table"
_TENANT = "default"


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=_TABLE,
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


def _index(**overrides: object) -> VectorIndex:
    payload: dict = {
        "index_id": "vidx-a",
        "ordinal": 101,
        "slug": "video-visual-segment",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": {"dimension": 512, "similarity_metric": "cosine"},
        "backend": "opensearch",
        "opensearch": {
            "concrete_index": "vec-osm-0101-r001",
            "read_alias": "vec-osm-0101-read",
            "write_alias": "vec-osm-0101-write",
        },
        "status": "declared",
    }
    payload.update(overrides)
    return VectorIndex.model_validate(payload)


def _route(**overrides: object) -> VectorRoute:
    payload: dict = {
        "route_id": "vroute-a",
        "alias": "video-visual-segment",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "dimension": 512,
        "is_default": True,
        "targets": [
            {
                "index_id": "vidx-a",
                "target_kind": "opensearch_alias",
                "read_target": "vec-osm-0101-read",
                "write_target": "vec-osm-0101-write",
                "role": "read_write",
            }
        ],
        "write_index_id": "vidx-a",
        "query_strategy": "single",
        "status": "active",
    }
    payload.update(overrides)
    return VectorRoute.model_validate(payload)


# ---------------------------------------------------------------------------
# Index repository
# ---------------------------------------------------------------------------


class TestIndexRoundTrip:
    @mock_aws
    def test_put_then_get(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        fetched = repo.get_index(_TENANT, "vidx-a")
        assert fetched.index_id == "vidx-a"
        assert fetched.geometry.dimension == 512
        assert fetched.version == 1

    @mock_aws
    def test_placement_survives_the_round_trip(self) -> None:
        """A nested Pydantic model through DynamoDB and back is where an
        `exclude_none` or a Decimal coercion would silently drop an address."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        fetched = repo.get_index(_TENANT, "vidx-a")
        assert fetched.opensearch is not None
        assert fetched.opensearch.write_alias == "vec-osm-0101-write"
        assert fetched.write_target == "vec-osm-0101-write"

    @mock_aws
    def test_structural_keys_do_not_reach_the_model(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        fetched = repo.get_index(_TENANT, "vidx-a")
        dumped = fetched.model_dump()
        for leaked in ("PK", "SK", "GSI1PK", "GSI1SK", "entity_type", "tenant_id", "ttl"):
            assert leaked not in dumped

    @mock_aws
    def test_a_duplicate_put_conflicts(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        with pytest.raises(ConflictError, match="already exists"):
            repo.put_index(_index(), tenant_id=_TENANT)

    @mock_aws
    def test_a_missing_index_raises_not_found(self) -> None:
        _create_config_table()
        with pytest.raises(NotFoundError, match="not found"):
            VectorIndexRepository(_TABLE).get_index(_TENANT, "vidx-nope")

    @mock_aws
    def test_tenants_are_isolated(self) -> None:
        """The partition key is the isolation boundary; a leak here is a
        cross-tenant read."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        with pytest.raises(NotFoundError):
            repo.get_index("other-tenant", "vidx-a")


class TestOrdinalAllocation:
    @mock_aws
    def test_ordinals_are_monotonic(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        allocated = [repo.allocate_ordinal(_TENANT) for _ in range(5)]
        assert allocated == sorted(allocated)
        assert len(set(allocated)) == 5

    @mock_aws
    def test_the_first_allocation_clears_the_system_range(self) -> None:
        """THE reason for the offset.

        `ADD` on a missing attribute starts from 0, so a naive first allocation
        returns 1 — a SYSTEM ordinal, whose physical names are already taken.
        """
        _create_config_table()
        first = VectorIndexRepository(_TABLE).allocate_ordinal(_TENANT)
        assert first > SYSTEM_ORDINAL_CEILING

    @mock_aws
    def test_no_allocation_can_collide_with_a_system_declaration(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        system_ordinals = {d["ordinal"] for d in SYSTEM_VECTOR_INDEXES}
        allocated = {repo.allocate_ordinal(_TENANT) for _ in range(20)}
        assert allocated.isdisjoint(system_ordinals)

    @mock_aws
    def test_allocation_is_independent_of_any_records_lifecycle(self) -> None:
        """An ordinal drives every physical name, so it must never be handed out
        again after the index using it is retired — a stale alias or a cached route
        target would then point at unrelated vectors."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        first = repo.allocate_ordinal(_TENANT)
        repo.put_index(_index(index_id="vidx-x", ordinal=first, status="active"), tenant_id=_TENANT)
        repo.retire_index(_TENANT, "vidx-x", expected_version=1, current_status="active")

        assert repo.allocate_ordinal(_TENANT) > first

    @mock_aws
    def test_tenants_get_independent_counters(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        assert repo.allocate_ordinal("a") == repo.allocate_ordinal("b")

    @mock_aws
    def test_the_counter_row_is_not_listed_as_an_index(self) -> None:
        """The unprefixed sequence SK earning its keep: a counter row hydrated as a
        `VectorIndex` would fail validation on a record nobody created."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.allocate_ordinal(_TENANT)
        repo.put_index(_index(), tenant_id=_TENANT)

        records, _ = repo.list_indexes(_TENANT)
        assert [r.index_id for r in records] == ["vidx-a"]

    @mock_aws
    def test_the_counter_row_exists_and_is_tagged(self) -> None:
        table = _create_config_table()
        VectorIndexRepository(_TABLE).allocate_ordinal(_TENANT)
        item = table.get_item(Key={"PK": index_pk(_TENANT), "SK": INDEX_SEQUENCE_SK})["Item"]
        assert item["entity_type"] == "VECTOR_INDEX_SEQUENCE"


class TestIndexListing:
    @mock_aws
    def test_lists_every_index_for_a_tenant(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        for n in range(3):
            repo.put_index(_index(index_id=f"vidx-{n}", ordinal=101 + n), tenant_id=_TENANT)

        records, cursor = repo.list_indexes(_TENANT)
        assert len(records) == 3
        assert cursor is None

    @mock_aws
    def test_status_filtering_uses_gsi1(self) -> None:
        """A key condition against GSI1's key schema — which only a real table
        validates."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(index_id="vidx-a", ordinal=101), tenant_id=_TENANT)
        repo.put_index(_index(index_id="vidx-b", ordinal=102, status="active"), tenant_id=_TENANT)

        active, _ = repo.list_indexes(_TENANT, status="active")
        assert [r.index_id for r in active] == ["vidx-b"]

    @mock_aws
    def test_backend_filtering(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        repo.put_index(
            _index(
                index_id="vidx-s3",
                ordinal=102,
                backend="s3_vector",
                opensearch=None,
                s3_vector={"index_name": "vec-s3-0102"},
            ),
            tenant_id=_TENANT,
        )

        s3, _ = repo.list_indexes(_TENANT, backend="s3_vector")
        assert [r.index_id for r in s3] == ["vidx-s3"]

    @mock_aws
    def test_pagination_returns_a_usable_cursor(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        for n in range(5):
            repo.put_index(_index(index_id=f"vidx-{n}", ordinal=101 + n), tenant_id=_TENANT)

        first, cursor = repo.list_indexes(_TENANT, limit=2)
        assert len(first) == 2
        assert cursor
        second, _ = repo.list_indexes(_TENANT, limit=2, cursor=cursor)
        assert {r.index_id for r in first}.isdisjoint({r.index_id for r in second})


class TestIndexStatusTransitions:
    @mock_aws
    def test_a_legal_transition_bumps_the_version(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        updated = repo.update_status(
            _TENANT,
            "vidx-a",
            IndexStatus.PROVISIONING.value,
            expected_version=1,
            current_status="declared",
        )
        assert updated.status == "provisioning"
        assert updated.version == 2

    @mock_aws
    def test_an_illegal_transition_is_refused_before_the_write(self) -> None:
        """The record must not move to a status nothing expects — and the error
        should name both states, which a bare condition failure cannot."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with pytest.raises(VectorIndexError, match="cannot move"):
            repo.update_status(
                _TENANT,
                "vidx-a",
                IndexStatus.ACTIVE.value,
                expected_version=1,
                current_status="declared",
            )
        assert repo.get_index(_TENANT, "vidx-a").status == "declared"

    @mock_aws
    def test_gsi1sk_is_rebuilt_so_the_row_moves_partitions(self) -> None:
        """Status leads GSI1SK, so a status change that did not rebuild it would
        leave the row findable only under its OLD status."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        repo.update_status(
            _TENANT, "vidx-a", "provisioning", expected_version=1, current_status="declared"
        )

        assert repo.list_indexes(_TENANT, status="declared")[0] == []
        moved, _ = repo.list_indexes(_TENANT, status="provisioning")
        assert [r.index_id for r in moved] == ["vidx-a"]

    @mock_aws
    def test_a_stale_version_conflicts(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        repo.update_status(
            _TENANT, "vidx-a", "provisioning", expected_version=1, current_status="declared"
        )

        with pytest.raises(ConflictError, match="version conflict"):
            repo.update_status(
                _TENANT, "vidx-a", "active", expected_version=1, current_status="provisioning"
            )

    @mock_aws
    def test_a_conflict_on_a_missing_record_is_a_not_found(self) -> None:
        """Returning 409 for a record that never existed sends a caller looking for
        a concurrent writer that is not there."""
        _create_config_table()
        with pytest.raises(NotFoundError):
            VectorIndexRepository(_TABLE).update_status(
                _TENANT, "vidx-nope", "provisioning", expected_version=1
            )

    @mock_aws
    def test_the_full_cutover_path(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        repo.update_status(
            _TENANT, "vidx-a", "provisioning", expected_version=1, current_status="declared"
        )
        active = repo.update_status(
            _TENANT, "vidx-a", "active", expected_version=2, current_status="provisioning"
        )
        assert active.accepts_writes

        draining = repo.update_status(
            _TENANT, "vidx-a", "draining", expected_version=3, current_status="active"
        )
        assert draining.is_readable
        assert not draining.accepts_writes

        retired = repo.retire_index(
            _TENANT, "vidx-a", expected_version=4, current_status="draining"
        )
        assert retired.status == "retired"


class TestIndexMetadataUpdates:
    @mock_aws
    def test_name_and_description_are_mutable(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        updated = repo.update_metadata(
            _TENANT, "vidx-a", expected_version=1, name="Renamed", description="Why"
        )
        assert (updated.name, updated.description) == ("Renamed", "Why")

    @mock_aws
    def test_replicas_are_mutable_because_opensearch_accepts_them_live(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        updated = repo.update_metadata(_TENANT, "vidx-a", expected_version=1, replicas=2)
        assert updated.opensearch is not None
        assert updated.opensearch.replicas == 2

    @mock_aws
    def test_geometry_is_not_reachable_through_this_method(self) -> None:
        """Every geometry field is creation-time-only in OpenSearch, so accepting a
        change would record a geometry the physical index does not have — and the
        next reader would trust the record."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with pytest.raises(TypeError):
            repo.update_metadata(  # type: ignore[call-arg]
                _TENANT, "vidx-a", expected_version=1, dimension=1024
            )
        assert repo.get_index(_TENANT, "vidx-a").geometry.dimension == 512

    @mock_aws
    def test_an_empty_update_is_refused(self) -> None:
        """Otherwise it would bump the version for nothing, invalidating a caller's
        token with no change to show for it."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with pytest.raises(ValueError, match="nothing to change"):
            repo.update_metadata(_TENANT, "vidx-a", expected_version=1)


class TestSystemSeeding:
    @mock_aws
    def test_a_first_seed_writes(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        assert repo.upsert_system_index(_index(), tenant_id=_TENANT) is True

    @mock_aws
    def test_a_reseed_is_idempotent(self) -> None:
        """The Custom Resource re-runs on every Version bump, so this happens on
        every deploy."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.upsert_system_index(_index(), tenant_id=_TENANT)
        assert repo.upsert_system_index(_index(), tenant_id=_TENANT) is True
        assert repo.get_index(_TENANT, "vidx-a").version == 1

    @mock_aws
    def test_an_operator_edit_survives_a_reseed(self) -> None:
        """Without the version guard a redeploy silently reverts whatever anyone
        fixed by hand — and the CR reports success either way."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.upsert_system_index(_index(), tenant_id=_TENANT)
        repo.update_metadata(_TENANT, "vidx-a", expected_version=1, name="Operator Renamed")

        assert repo.upsert_system_index(_index(), tenant_id=_TENANT) is False
        assert repo.get_index(_TENANT, "vidx-a").name == "Operator Renamed"

    @mock_aws
    def test_every_shipped_declaration_seeds_and_reads_back(self) -> None:
        """End to end over exactly what a fresh deploy writes."""
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        for declaration in SYSTEM_VECTOR_INDEXES:
            record = VectorIndex.model_validate(index_record(declaration, bucket_name="ml-vectors"))
            assert repo.upsert_system_index(record, tenant_id=_TENANT) is True

        records, _ = repo.list_indexes(_TENANT, limit=100)
        assert {r.index_id for r in records} == {d["index_id"] for d in SYSTEM_VECTOR_INDEXES}


# ---------------------------------------------------------------------------
# Route repository
# ---------------------------------------------------------------------------


class TestRouteRoundTrip:
    @mock_aws
    def test_put_then_get(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)

        fetched = repo.get_route(_TENANT, "vroute-a")
        assert fetched.alias == "video-visual-segment"
        assert len(fetched.targets) == 1

    @mock_aws
    def test_targets_survive_the_round_trip(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)

        target = repo.get_route(_TENANT, "vroute-a").targets[0]
        assert target.target_kind == "opensearch_alias"
        assert target.write_target == "vec-osm-0101-write"

    @mock_aws
    def test_a_null_write_index_id_survives_exclude_none(self) -> None:
        """`write_index_id: None` is MEANINGFUL — it marks a read-only query view.

        `model_dump(exclude_none=True)` would drop it, and the record would then
        hydrate with the default (also None) purely by luck. Asserted because the
        luck runs out the moment the default changes.
        """
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(
            _route(
                route_id="vroute-view",
                alias="visual-any-asset",
                targets=[
                    {
                        "index_id": "vidx-a",
                        "target_kind": "opensearch_alias",
                        "read_target": "vec-osm-0101-read",
                        "role": "read_only",
                    }
                ],
                write_index_id=None,
                query_strategy="fan_out_max",
            ),
            tenant_id=_TENANT,
        )

        fetched = repo.get_route(_TENANT, "vroute-view")
        assert fetched.write_index_id is None
        assert fetched.write_target is None

    @mock_aws
    def test_a_duplicate_put_conflicts(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)
        with pytest.raises(ConflictError, match="already exists"):
            repo.put_route(_route(), tenant_id=_TENANT)


class TestRouteResolution:
    def _seed(self, repo: VectorRouteRepository) -> None:
        repo.put_route(_route(), tenant_id=_TENANT)
        repo.put_route(
            _route(
                route_id="vroute-shot",
                alias="video-visual-segment-shot",
                dimension=384,
                is_default=False,
            ),
            tenant_id=_TENANT,
        )
        repo.put_route(
            _route(
                route_id="vroute-image",
                alias="image-visual-asset",
                modality="image",
                granularity="asset",
            ),
            tenant_id=_TENANT,
        )

    @mock_aws
    def test_a_fully_specified_selector_resolves_exactly(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)

        route = repo.resolve(
            _TENANT,
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=384,
        )
        assert route.alias == "video-visual-segment-shot"

    @mock_aws
    def test_the_non_default_route_is_reachable_by_dimension(self) -> None:
        """The payoff of putting dimension in the selector: a non-default route on a
        shared 3-tuple stays addressable, with no `shot` granularity invented."""
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)

        route = repo.resolve(
            _TENANT,
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=384,
        )
        assert route.is_default is False

    @mock_aws
    def test_an_underspecified_selector_falls_back_to_the_default(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)

        route = repo.resolve(
            _TENANT, modality="video", representation="visual", granularity="segment"
        )
        assert route.dimension == 512

    @mock_aws
    def test_modality_alone_resolves_when_unambiguous(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)
        assert repo.resolve(_TENANT, modality="image").alias == "image-visual-asset"

    @mock_aws
    def test_begins_with_narrows_at_all_four_specificities(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)

        assert len(repo.find_by_selector(_TENANT, modality="video")) == 2
        assert len(repo.find_by_selector(_TENANT, modality="image")) == 1
        assert len(repo.find_by_selector(_TENANT, modality="video", representation="visual")) == 2
        assert (
            len(
                repo.find_by_selector(
                    _TENANT,
                    modality="video",
                    representation="visual",
                    granularity="segment",
                    dimension=512,
                )
            )
            == 1
        )

    @mock_aws
    def test_nothing_matching_raises_not_found(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)
        with pytest.raises(RouteNotFoundError, match="audio"):
            repo.resolve(_TENANT, modality="audio")

    @mock_aws
    def test_active_route_found_behind_many_disabled_ones(self) -> None:
        """DynamoDB applies Limit to EVALUATED items before the status filter.
        Disabled routes stay in GSI1, so once 25 of them sorted ahead of an active
        route under the same selector prefix the active one became invisible."""
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        # GSI1SK ends in route_id, so "vroute-00".."vroute-29" sort before "vroute-zz".
        for i in range(30):
            repo.put_route(
                _route(
                    route_id=f"vroute-{i:02d}",
                    alias=f"video-visual-segment-{i:02d}",
                    is_default=False,
                    status="disabled",
                ),
                tenant_id=_TENANT,
            )
        repo.put_route(
            _route(route_id="vroute-zz", alias="video-visual-segment-live"), tenant_id=_TENANT
        )

        found = repo.find_by_selector(_TENANT, modality="video")
        assert [r.route_id for r in found] == ["vroute-zz"]
        assert repo.resolve(_TENANT, modality="video").route_id == "vroute-zz"

    @mock_aws
    def test_a_disabled_route_is_skipped(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)
        repo.set_status(_TENANT, "vroute-a", "disabled", expected_version=1)

        with pytest.raises(RouteNotFoundError):
            repo.resolve(_TENANT, modality="video")

    @mock_aws
    def test_two_defaults_on_one_selector_raise_rather_than_tie_break(self) -> None:
        """THE regression.

        The replaced implementation sorted on `(not is_default, not is_system,
        created_at)` and took the first — resolving a registry mistake by write
        order, so it stayed invisible until vectors were in the wrong graph.
        """
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)
        repo.put_route(
            _route(route_id="vroute-dup", alias="dup", dimension=1024, is_default=True),
            tenant_id=_TENANT,
        )

        with pytest.raises(RouteAmbiguousError, match="2 active routes"):
            repo.resolve(_TENANT, modality="video")

    @mock_aws
    def test_the_ambiguity_error_names_every_candidate(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)
        repo.put_route(
            _route(route_id="vroute-dup", alias="dup", dimension=1024, is_default=True),
            tenant_id=_TENANT,
        )

        with pytest.raises(RouteAmbiguousError, match="dim=1024"):
            repo.resolve(_TENANT, modality="video")

    @mock_aws
    def test_a_selector_gap_raises(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)
        with pytest.raises(ValueError, match="left to right"):
            repo.resolve(_TENANT, modality="video", granularity="segment")

    @mock_aws
    def test_resolution_is_tenant_scoped(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        self._seed(repo)
        with pytest.raises(RouteNotFoundError):
            repo.resolve("other-tenant", modality="video")


class TestRouteRepointing:
    @mock_aws
    def test_targets_write_id_and_strategy_move_in_one_write(self) -> None:
        """Repointing targets separately from `write_index_id` leaves a window where
        the route names a write target that is no longer in its target list, and a
        writer arriving then has nowhere valid to go."""
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)

        updated = repo.replace_targets(
            _TENANT,
            "vroute-a",
            targets=[
                {
                    "index_id": "vidx-b",
                    "target_kind": "opensearch_alias",
                    "read_target": "vec-osm-0102-read",
                    "write_target": "vec-osm-0102-write",
                    "role": "read_write",
                },
                {
                    "index_id": "vidx-a",
                    "target_kind": "opensearch_alias",
                    "read_target": "vec-osm-0101-read",
                    "role": "read_only",
                },
            ],
            write_index_id="vidx-b",
            query_strategy="fan_out_max",
            expected_version=1,
        )

        assert updated.write_index_id == "vidx-b"
        assert updated.query_strategy == "fan_out_max"
        assert len(updated.read_targets) == 2
        assert updated.version == 2

    @mock_aws
    def test_a_repoint_that_breaks_invariant_2_fails_on_read_back(self) -> None:
        """The result is re-validated through `VectorRoute`, so a repoint naming a
        read-only write target fails here rather than at the next write."""
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)

        with pytest.raises(Exception, match="read_only target"):
            repo.replace_targets(
                _TENANT,
                "vroute-a",
                targets=[
                    {
                        "index_id": "vidx-a",
                        "target_kind": "opensearch_alias",
                        "read_target": "vec-osm-0101-read",
                        "role": "read_only",
                    }
                ],
                write_index_id="vidx-a",
                query_strategy="single",
                expected_version=1,
            )

    @mock_aws
    def test_a_stale_version_conflicts(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(), tenant_id=_TENANT)
        repo.set_status(_TENANT, "vroute-a", "disabled", expected_version=1)

        with pytest.raises(ConflictError, match="version conflict"):
            repo.set_status(_TENANT, "vroute-a", "active", expected_version=1)


class TestRouteSeeding:
    @mock_aws
    def test_every_shipped_route_seeds_and_resolves(self) -> None:
        """End to end over exactly what a fresh deploy writes."""
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        for declaration in SYSTEM_VECTOR_ROUTES:
            assert (
                repo.upsert_system_route(VectorRoute.model_validate(declaration), tenant_id=_TENANT)
                is True
            )

        assert repo.resolve(_TENANT, modality="image").alias == "image-visual-asset"
        assert repo.resolve(_TENANT, modality="text").alias == "text-asset"
        assert (
            repo.resolve(
                _TENANT,
                modality="video",
                representation="visual",
                granularity="segment",
            ).alias
            == "video-visual-segment"
        )
        assert (
            repo.resolve(
                _TENANT,
                modality="video",
                representation="visual",
                granularity="segment",
                dimension=384,
            ).alias
            == "video-visual-segment-shot"
        )

    @mock_aws
    def test_an_operator_repoint_survives_a_reseed(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        route = VectorRoute.model_validate(SYSTEM_VECTOR_ROUTES[0])
        repo.upsert_system_route(route, tenant_id=_TENANT)
        repo.set_status(_TENANT, route.route_id, "disabled", expected_version=1)

        assert repo.upsert_system_route(route, tenant_id=_TENANT) is False
        assert repo.get_route(_TENANT, route.route_id).status == "disabled"


class TestNothingIsEverHardDeleted:
    """A hard delete of either record makes the vectors it addressed unreachable
    with no record of what they were.

    Asserted against the source rather than trusted, because `delete_item` is one
    line and reads as the obvious thing to write.
    """

    def test_neither_repository_calls_delete_item(self) -> None:
        """Greps for a CALL (``.delete_item(``), not a mention.

        The docstrings deliberately explain why there is no hard delete, so a
        substring search for ``delete_item`` matches the explanation and passes for
        the wrong reason — which is worse than not having the test.
        """
        from pathlib import Path

        root = Path(__file__).resolve().parents[3] / "src" / "indexes" / "infra"
        for name in ("vector_index_repository.py", "vector_route_repository.py"):
            source = (root / name).read_text()
            assert ".delete_item(" not in source, f"{name} performs a hard delete"
            assert "batch_writer" not in source, f"{name} may delete via a batch writer"

    @mock_aws
    def test_a_retired_index_is_still_readable(self) -> None:
        _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(status="active"), tenant_id=_TENANT)
        repo.retire_index(_TENANT, "vidx-a", expected_version=1, current_status="active")

        assert repo.get_index(_TENANT, "vidx-a").status == "retired"

    @mock_aws
    def test_a_retired_index_carries_a_ttl(self) -> None:
        """Retention long enough to answer "what was in that index?" after someone
        notices it is gone."""
        table = _create_config_table()
        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(status="active"), tenant_id=_TENANT)
        repo.retire_index(_TENANT, "vidx-a", expected_version=1, current_status="active")

        item = table.get_item(Key={"PK": index_pk(_TENANT), "SK": "VECTOR_INDEX#vidx-a"})["Item"]
        assert int(item["ttl"]) > 0


class TestAliasIsReservedAtomically:
    """The alias is the data-plane address and ``find_by_alias`` refuses to
    resolve when two ACTIVE routes share one — so a second create with the same
    alias used to return 201 and break every write through it. The alias is now
    reserved in the same transaction as the route write, released on disable and
    re-claimed on enable."""

    @mock_aws
    def test_second_active_route_with_the_same_alias_is_409(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(route_id="vroute-a"), tenant_id=_TENANT)

        with pytest.raises(ConflictError, match="alias"):
            repo.put_route(_route(route_id="vroute-b", is_default=False), tenant_id=_TENANT)

        # Nothing half-written: the loser's route row does not exist.
        with pytest.raises(NotFoundError):
            repo.get_route(_TENANT, "vroute-b")
        assert repo.find_by_alias(_TENANT, "video-visual-segment").route_id == "vroute-a"

    @mock_aws
    def test_disabling_releases_the_alias_for_a_new_route(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        first = repo.put_route(_route(route_id="vroute-a"), tenant_id=_TENANT)
        repo.set_status(_TENANT, "vroute-a", "disabled", expected_version=first.version)

        second = repo.put_route(_route(route_id="vroute-b"), tenant_id=_TENANT)

        assert repo.find_by_alias(_TENANT, "video-visual-segment").route_id == second.route_id

    @mock_aws
    def test_re_enabling_while_another_route_holds_the_alias_is_409(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        first = repo.put_route(_route(route_id="vroute-a"), tenant_id=_TENANT)
        disabled = repo.set_status(_TENANT, "vroute-a", "disabled", expected_version=first.version)
        repo.put_route(_route(route_id="vroute-b"), tenant_id=_TENANT)

        with pytest.raises(ConflictError, match="held by another"):
            repo.set_status(_TENANT, "vroute-a", "active", expected_version=disabled.version)

        assert repo.get_route(_TENANT, "vroute-a").status == "disabled"

    @mock_aws
    def test_re_enabling_a_route_that_still_holds_its_alias_is_fine(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        first = repo.put_route(_route(route_id="vroute-a"), tenant_id=_TENANT)
        disabled = repo.set_status(_TENANT, "vroute-a", "disabled", expected_version=first.version)

        enabled = repo.set_status(_TENANT, "vroute-a", "active", expected_version=disabled.version)

        assert enabled.status == "active"
        assert repo.find_by_alias(_TENANT, "video-visual-segment").route_id == "vroute-a"

    @mock_aws
    def test_the_reservation_row_is_invisible_to_the_route_listing(self) -> None:
        _create_config_table()
        repo = VectorRouteRepository(_TABLE)
        repo.put_route(_route(route_id="vroute-a"), tenant_id=_TENANT)

        routes, _cursor = repo.list_routes(_TENANT, limit=50)

        assert [r.route_id for r in routes] == ["vroute-a"]
