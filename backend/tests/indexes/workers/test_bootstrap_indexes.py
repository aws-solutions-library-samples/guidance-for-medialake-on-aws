"""Tests for the vector plane bootstrap seeder.

The seeder is bundled with ``Code.from_asset(.../workers/bootstrap_indexes)`` and
gets **no layers**, so it cannot import ``vector_keys``, the domain models, or
``shared_utilities``. Two consequences drive this file:

1. **Its key helpers are a duplicate of ``infra/vector_keys.py``** and are therefore
   drift-tested here by calling both implementations. That duplication is the last
   one left; the records themselves are no longer duplicated at all — they arrive as
   a synth-generated ``Declarations`` property. The previous version hand-copied the
   records, and the copy drifted: ``is_default`` was hardcoded ``True`` for every
   record, which held only until two records shared a modality.
2. **Its payload contract is load-bearing.** The seeder writes whatever synth hands
   it, so an unparseable or mis-typed payload is a silent bad-data path rather than
   a crash. The parse is pinned in both directions.

step 1.6)**
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# Path setup — mirrors the sibling worker tests.
# ---------------------------------------------------------------------------
_src = str(Path(__file__).resolve().parents[3] / "src")
_indexes_src = str(Path(__file__).resolve().parents[3] / "src" / "indexes")
for p in (_src, _indexes_src):
    if p not in sys.path:
        sys.path.insert(0, p)

from infra import vector_keys  # noqa: E402
from infra.vector_mappings import (  # noqa: E402
    SYSTEM_VECTOR_INDEXES,
    SYSTEM_VECTOR_ROUTES,
    index_record,
)

from indexes.workers.bootstrap_indexes import handler as seeder  # noqa: E402

_TENANT = "default"
_TABLE = "test-config-table"
_BUCKET = "ml2-test-s3-vectors"


def _declarations() -> dict:
    """The payload synth builds, reproduced from the canonical declarations."""
    return {
        "indexes": [index_record(d, bucket_name=_BUCKET) for d in SYSTEM_VECTOR_INDEXES],
        "routes": list(SYSTEM_VECTOR_ROUTES),
    }


def _payload() -> str:
    return json.dumps(_declarations(), sort_keys=True)


def _create_config_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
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
    return ddb.Table(_TABLE)


def _event(request_type: str = "Create", **overrides) -> dict:
    props = {"CONFIG_TABLE_NAME": _TABLE, "Declarations": _payload(), "Version": "3"}
    props.update(overrides)
    return {"RequestType": request_type, "ResourceProperties": props}


# ---------------------------------------------------------------------------
# 1. Key helper drift — the one remaining duplication
# ---------------------------------------------------------------------------


class TestKeyHelpersMatchVectorKeys:
    """Every inlined key helper must agree with ``infra/vector_keys.py``.

    Compared by calling both rather than by comparing source, so a change to either
    side fails. A divergence here does not raise anywhere — it writes rows under
    keys the repositories never query, so the seed appears to succeed and every
    route resolves to nothing.
    """

    @pytest.mark.parametrize("tenant", ["default", "t-123", "tenant-with-dashes"])
    def test_index_pk(self, tenant: str) -> None:
        assert seeder._index_pk(tenant) == vector_keys.index_pk(tenant)

    @pytest.mark.parametrize("index_id", ["vidx-video-visual-segment", "vidx-text-asset"])
    def test_index_sk(self, index_id: str) -> None:
        assert seeder._index_sk(index_id) == vector_keys.index_sk(index_id)

    @pytest.mark.parametrize("tenant", ["default", "t-123"])
    def test_index_gsi1pk(self, tenant: str) -> None:
        assert seeder._index_gsi1pk(tenant) == vector_keys.index_gsi1pk(tenant)

    @pytest.mark.parametrize("dimension", [1, 384, 512, 4096, 99999])
    def test_index_gsi1sk(self, dimension: int) -> None:
        assert seeder._index_gsi1sk("active", dimension, "vidx-x") == vector_keys.index_gsi1sk(
            "active", dimension, "vidx-x"
        )

    @pytest.mark.parametrize("tenant", ["default", "t-123"])
    def test_route_pk(self, tenant: str) -> None:
        assert seeder._route_pk(tenant) == vector_keys.route_pk(tenant)

    @pytest.mark.parametrize("route_id", ["vroute-video-visual-segment", "vroute-text-asset"])
    def test_route_sk(self, route_id: str) -> None:
        assert seeder._route_sk(route_id) == vector_keys.route_sk(route_id)

    @pytest.mark.parametrize("tenant", ["default", "t-123"])
    def test_route_gsi1pk(self, tenant: str) -> None:
        assert seeder._route_gsi1pk(tenant) == vector_keys.route_gsi1pk(tenant)

    @pytest.mark.parametrize("dimension", [1, 384, 512, 4096])
    def test_route_gsi1sk(self, dimension: int) -> None:
        assert seeder._route_gsi1sk(
            "video", "visual", "segment", dimension, "vroute-x"
        ) == vector_keys.route_gsi1sk("video", "visual", "segment", dimension, "vroute-x")

    def test_the_dimension_segment_is_zero_padded_the_same_width(self) -> None:
        """Padding width is what makes lexical order equal numeric order.

        Asserted independently of the helpers above because a width change on one
        side would still pass those (both sides would render the same *call*), while
        every already-written sort key in the table would sort against the new ones
        wrongly.
        """
        assert seeder._dim(512) == "DIM#00512"
        assert seeder._dim(512) < seeder._dim(1024)
        assert seeder._dim(84) < seeder._dim(512)


# ---------------------------------------------------------------------------
# 2. Payload contract
# ---------------------------------------------------------------------------


class TestPayloadParsing:
    def test_parses_the_synth_payload(self) -> None:
        indexes, routes, _search = seeder._parse_declarations(_payload())
        assert len(indexes) == len(SYSTEM_VECTOR_INDEXES)
        assert len(routes) == len(SYSTEM_VECTOR_ROUTES)

    def test_numbers_survive_as_numbers(self) -> None:
        """The reason the payload is a JSON string and not structured properties.

        CloudFormation coerces every scalar in custom resource properties to a
        string. A dimension arriving as ``"512"`` would be written to DynamoDB as a
        string, and then every numeric comparison and every zero-padded sort key
        built from it is wrong in a way that still looks like data.
        """
        indexes, routes, _search = seeder._parse_declarations(_payload())
        for record in indexes:
            assert isinstance(record["geometry"]["dimension"], int), (
                f"{record['index_id']}: dimension arrived as {type(record['geometry']['dimension'])}"
            )
        for record in routes:
            assert isinstance(record["dimension"], int)
            assert isinstance(record["is_default"], bool)

    @pytest.mark.parametrize("raw", ["", None])
    def test_missing_payload_raises(self, raw) -> None:
        """Absent declarations must fail loudly, not seed nothing successfully.

        Seeding zero records and reporting success is the worst outcome: the deploy
        goes green and every vector route is unresolvable.
        """
        with pytest.raises(ValueError, match="Declarations"):
            seeder._parse_declarations(raw)

    def test_unparseable_payload_raises(self) -> None:
        with pytest.raises(ValueError, match="not valid JSON"):
            seeder._parse_declarations("{not json")

    def test_non_object_payload_raises(self) -> None:
        with pytest.raises(ValueError, match="must be a JSON object"):
            seeder._parse_declarations("[1, 2, 3]")

    def test_non_list_members_raise(self) -> None:
        with pytest.raises(ValueError, match="must all be lists"):
            seeder._parse_declarations(json.dumps({"indexes": {}, "routes": []}))

    def test_absent_members_default_to_empty(self) -> None:
        """A payload with no routes is legal; a payload with a wrong-typed one is not."""
        indexes, routes, _search = seeder._parse_declarations(json.dumps({"indexes": []}))
        assert indexes == []
        assert routes == []


class TestFloatConversion:
    """DynamoDB rejects Python floats, and ``weight`` is a float inside a list of maps."""

    def test_floats_become_decimal(self) -> None:
        assert seeder._floats_to_decimal(1.0) == Decimal("1.0")
        assert isinstance(seeder._floats_to_decimal(1.0), Decimal)

    def test_conversion_reaches_nested_lists_of_maps(self) -> None:
        """Where the real one lives: ``targets[].weight``.

        A top-level-only conversion passes a naive test and still fails on the real
        records, because the only float in them is two levels down.
        """
        converted = seeder._floats_to_decimal({"targets": [{"weight": 1.0}]})
        assert isinstance(converted["targets"][0]["weight"], Decimal)

    def test_conversion_goes_through_str_not_the_float(self) -> None:
        """``Decimal(1.1)`` carries binary float error past 38 significant digits.

        DynamoDB rejects that outright, so the difference between ``Decimal(str(v))``
        and ``Decimal(v)`` is the difference between a write and a 400.
        """
        assert seeder._floats_to_decimal(1.1) == Decimal("1.1")
        assert len(str(seeder._floats_to_decimal(1.1))) < 38

    def test_ints_and_bools_are_left_alone(self) -> None:
        """``bool`` is an ``int`` subclass; converting it would write 1/0 for true/false."""
        assert seeder._floats_to_decimal(512) == 512
        assert seeder._floats_to_decimal(True) is True
        assert seeder._floats_to_decimal(False) is False


# ---------------------------------------------------------------------------
# 3. Seeding behaviour, against moto
# ---------------------------------------------------------------------------


@mock_aws
class TestSeeding:
    def test_writes_every_index_and_route(self) -> None:
        table = _create_config_table()
        declarations = _declarations()

        tally = seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        assert tally["indexes_written"] == len(SYSTEM_VECTOR_INDEXES)
        assert tally["routes_written"] == len(SYSTEM_VECTOR_ROUTES)
        assert tally["indexes_skipped"] == 0
        assert tally["routes_skipped"] == 0
        assert table.scan()["Count"] == len(SYSTEM_VECTOR_INDEXES) + len(SYSTEM_VECTOR_ROUTES)

    def test_seeded_records_are_readable_by_the_repositories_keys(self) -> None:
        """The end-to-end point of the drift test: the rows are where readers look."""
        table = _create_config_table()
        declarations = _declarations()
        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        for record in SYSTEM_VECTOR_INDEXES:
            item = table.get_item(
                Key={
                    "PK": vector_keys.index_pk(_TENANT),
                    "SK": vector_keys.index_sk(record["index_id"]),
                }
            ).get("Item")
            assert item, f"{record['index_id']} not found under the repository's keys"
            assert item["entity_type"] == "VECTOR_INDEX"

        for record in SYSTEM_VECTOR_ROUTES:
            item = table.get_item(
                Key={
                    "PK": vector_keys.route_pk(_TENANT),
                    "SK": vector_keys.route_sk(record["route_id"]),
                }
            ).get("Item")
            assert item, f"{record['route_id']} not found under the repository's keys"
            assert item["entity_type"] == "VECTOR_ROUTE"

    def test_seeded_indexes_are_active_not_declared(self) -> None:
        """The physical index genuinely exists by the time this runs.

        ``DataPlaneStack`` creates both the OpenSearch k-NN indexes and the S3
        Vectors indexes, and it is upstream of ``IndexServiceStack``. Seeding
        ``declared`` — which is what ``index_record`` defaults to — would leave
        every route unresolvable, because nothing else promotes them.
        """
        table = _create_config_table()
        declarations = _declarations()
        assert all(r["status"] == "declared" for r in declarations["indexes"]), (
            "precondition: index_record should default to 'declared'"
        )

        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        for record in SYSTEM_VECTOR_INDEXES:
            item = table.get_item(
                Key={
                    "PK": vector_keys.index_pk(_TENANT),
                    "SK": vector_keys.index_sk(record["index_id"]),
                }
            )["Item"]
            assert item["status"] == "active", f"{record['index_id']} seeded as {item['status']}"
            assert item["GSI1SK"].startswith("STATUS#active#"), (
                f"{record['index_id']}: GSI1SK status segment disagrees with the status "
                "attribute, so a status-filtered query would miss it"
            )

    def test_is_default_is_taken_from_the_record_not_hardcoded(self) -> None:
        """The exact bug the previous seeder shipped.

        Ordinal 2 shares ``(video, visual, segment)`` with ordinal 1 and is
        deliberately non-default. Hardcoding ``True`` would put two defaults on one
        3-tuple, which makes an underspecified resolve ambiguous.
        """
        table = _create_config_table()
        declarations = _declarations()
        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        defaults = Counter()
        for record in SYSTEM_VECTOR_ROUTES:
            item = table.get_item(
                Key={
                    "PK": vector_keys.route_pk(_TENANT),
                    "SK": vector_keys.route_sk(record["route_id"]),
                }
            )["Item"]
            assert item["is_default"] == record["is_default"], (
                f"{record['route_id']}: is_default was rewritten"
            )
            if item["is_default"]:
                defaults[(item["modality"], item["representation"], item["granularity"])] += 1

        assert not [k for k, n in defaults.items() if n > 1], (
            f"more than one default route per 3-tuple after seeding: {defaults}"
        )

    def test_weight_is_stored_as_a_number(self) -> None:
        """A float that reached DynamoDB unconverted would have failed the write."""
        table = _create_config_table()
        declarations = _declarations()
        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        item = table.get_item(
            Key={
                "PK": vector_keys.route_pk(_TENANT),
                "SK": vector_keys.route_sk(SYSTEM_VECTOR_ROUTES[0]["route_id"]),
            }
        )["Item"]
        assert item["targets"][0]["weight"] == Decimal("1.0")

    def test_re_running_is_idempotent(self) -> None:
        """A second deploy must not duplicate or mutate anything.

        The custom resource re-invokes on every declaration change, so re-runs are
        the normal case, not the exception.
        """
        table = _create_config_table()
        declarations = _declarations()

        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])
        first = table.scan()["Items"]
        second_tally = seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])
        second = table.scan()["Items"]

        assert len(first) == len(second)
        # Written again, not skipped: version is still 1, so the condition passes.
        # What matters is the row count and the identity of the rows, not the tally.
        assert second_tally["indexes_written"] == len(SYSTEM_VECTOR_INDEXES)
        assert {(i["PK"], i["SK"]) for i in first} == {(i["PK"], i["SK"]) for i in second}

    def test_an_operator_edited_record_is_not_overwritten(self) -> None:
        """Version guard: a deliberate operational change survives the next deploy.

        Repointing a route's targets is the sanctioned way to run a cutover. If an
        unrelated deploy reverted it, the cutover would silently roll back — and the
        vectors written in between would be split across two indexes.
        """
        table = _create_config_table()
        declarations = _declarations()
        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        route_id = SYSTEM_VECTOR_ROUTES[0]["route_id"]
        key = {"PK": vector_keys.route_pk(_TENANT), "SK": vector_keys.route_sk(route_id)}
        edited = table.get_item(Key=key)["Item"]
        edited["version"] = 2
        edited["targets"][0]["read_target"] = "vec-osm-0099-read"
        table.put_item(Item=edited)

        tally = seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        assert tally["routes_skipped"] >= 1
        still_edited = table.get_item(Key=key)["Item"]
        assert still_edited["version"] == 2
        assert still_edited["targets"][0]["read_target"] == "vec-osm-0099-read"

    def test_indexes_are_written_before_routes(self) -> None:
        """A route pointing at an index record that does not exist yet is broken.

        Ordering does not make the pair atomic, but it makes the transient state the
        harmless one — an index nothing routes to — rather than a resolvable route
        with no index behind it.
        """
        table = MagicMock()
        table.meta.client.exceptions.ConditionalCheckFailedException = RuntimeError
        declarations = _declarations()

        with pytest.MonkeyPatch.context() as mp:
            resource = MagicMock()
            resource.Table.return_value = table
            mp.setattr(seeder.boto3, "resource", lambda *a, **k: resource)
            seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        entity_order = [c.kwargs["Item"]["entity_type"] for c in table.put_item.call_args_list]
        assert entity_order == sorted(entity_order, key=lambda e: e != "VECTOR_INDEX"), (
            f"routes were interleaved with or written before indexes: {entity_order}"
        )


# ---------------------------------------------------------------------------
# 4. CloudFormation lifecycle
# ---------------------------------------------------------------------------


@mock_aws
class TestHandlerLifecycle:
    def test_create_seeds(self) -> None:
        table = _create_config_table()
        result = seeder.handler(_event("Create"), None)

        assert result["PhysicalResourceId"]
        assert table.scan()["Count"] == len(SYSTEM_VECTOR_INDEXES) + len(SYSTEM_VECTOR_ROUTES)

    def test_update_seeds_too(self) -> None:
        """An Update is how a declaration change reaches a deployed environment."""
        table = _create_config_table()
        seeder.handler(_event("Update"), None)
        assert table.scan()["Count"] == len(SYSTEM_VECTOR_INDEXES) + len(SYSTEM_VECTOR_ROUTES)

    def test_delete_is_a_no_op_and_retains_records(self) -> None:
        """Retirement in this plane is a status change plus a TTL, never a delete.

        A stack teardown must not become the single code path that hard-deletes
        registry history.
        """
        table = _create_config_table()
        seeder.handler(_event("Create"), None)
        before = table.scan()["Count"]

        result = seeder.handler(
            {"RequestType": "Delete", "PhysicalResourceId": "pid-1", "ResourceProperties": {}},
            None,
        )

        assert result["PhysicalResourceId"] == "pid-1"
        assert table.scan()["Count"] == before

    def test_delete_does_not_need_the_declarations(self) -> None:
        """A Delete arrives with whatever properties the last successful create had.

        Reading ``Declarations`` on the delete path would make teardown fail on any
        stack created before the property existed.
        """
        _create_config_table()
        result = seeder.handler({"RequestType": "Delete"}, None)
        assert result["PhysicalResourceId"] == "bootstrap-vector-plane"

    def test_a_missing_declarations_property_fails_the_deploy(self) -> None:
        """Loud failure beats a green deploy with an empty registry."""
        _create_config_table()
        with pytest.raises(ValueError, match="Declarations"):
            seeder.handler(_event("Create", Declarations=""), None)

    def test_physical_resource_id_is_stable_across_updates(self) -> None:
        """A changed physical id makes CloudFormation DELETE the old resource.

        On this resource the delete is a no-op, so the damage would be limited —
        but the replacement would also re-run the create against a table that
        already has the rows, and any future non-no-op delete would then destroy
        them.
        """
        _create_config_table()
        created = seeder.handler(_event("Create"), None)
        updated = seeder.handler(
            {**_event("Update"), "PhysicalResourceId": created["PhysicalResourceId"]}, None
        )
        assert updated["PhysicalResourceId"] == created["PhysicalResourceId"]


# ---------------------------------------------------------------------------
# 5. No hard deletes anywhere in the seeder
# ---------------------------------------------------------------------------


class TestSeededRecordsValidateAgainstTheDomainModels:
    """A seeded row must be hydratable by the repositories that read it.

    The seeder has no schema of its own — no layers, so it cannot import the models —
    and it writes whatever synth hands it. Without this check, a record that cannot
    become a ``VectorIndex`` is discovered by the API on first read, long after the
    deploy went green. ``SYSTEM_VECTOR_INDEXES`` shipped without placement blocks at
    one point and would have failed exactly here.

    The payload's own shape (serializability, size, the construct passing it) is pinned
    in ``infra/tests/test_vector_plane_topology.py``; what needs the models is here,
    where the bare-name sys.path they expect is already set up.
    """

    def test_every_index_record_validates(self) -> None:
        from domain.vector_index import VectorIndex

        for record in _declarations()["indexes"]:
            VectorIndex.model_validate(record)

    def test_every_route_record_validates(self) -> None:
        from domain.vector_route import VectorRoute

        for record in _declarations()["routes"]:
            VectorRoute.model_validate(record)

    @mock_aws
    def test_what_the_seeder_actually_wrote_validates(self) -> None:
        """Validated after the round trip, not just before it.

        The pre-write check passes on the declarations; this one passes on the DynamoDB
        item, which has been through ``_floats_to_decimal``, gained six bookkeeping
        fields and had ``status`` rewritten. Any of those could produce a row the model
        rejects while the declaration itself is fine.
        """
        from domain.vector_index import VectorIndex
        from domain.vector_route import VectorRoute

        table = _create_config_table()
        declarations = _declarations()
        seeder._seed(_TABLE, declarations["indexes"], declarations["routes"])

        for item in table.scan()["Items"]:
            stripped = {k: v for k, v in item.items() if k not in {"PK", "SK", "GSI1PK", "GSI1SK"}}
            if item["entity_type"] == "VECTOR_INDEX":
                VectorIndex.model_validate(stripped)
            else:
                VectorRoute.model_validate(stripped)


class TestNoHardDeletes:
    def test_the_seeder_never_calls_delete_item_or_batch_writer(self) -> None:
        """Asserted against the source, because the delete path is a no-op by omission.

        Matched as ``.delete_item(`` and ``batch_writer`` rather than as bare
        substrings so this test cannot be satisfied — or broken — by prose in a
        docstring that happens to mention deletion.
        """
        source = Path(seeder.__file__).read_text(encoding="utf-8")
        assert ".delete_item(" not in source
        assert "batch_writer" not in source


# ---------------------------------------------------------------------------
# System SEARCH_INDEX records
#
# The registry was empty on every fresh deployment: the OpenSearch provisioner
# created the physical indices and registered none of them, so
# `GET /indexes/search-indexes` returned `items: []` and the Indexes page had no
# rows. These records are what close that gap, and the test that matters is the
# round-trip one — a row the seeder writes but the repository cannot read would
# leave the page just as empty while the deploy went green.
# ---------------------------------------------------------------------------

_SEARCH_INDEX_DECLARATIONS = [
    {
        "index_id": "asset-search",
        "name": "asset-search",
        "description": "System OpenSearch projection 'asset-search' (revision 1).",
        "index_type": "keyword",
        "storage_backend": "opensearch",
        "physical_index_name": "asset-search-000001",
        "is_default": True,
        "keyword_config": {"schemaId": "asset-search", "schemaVersion": 1},
    },
    {
        "index_id": "segment-search",
        "name": "segment-search",
        "description": "System OpenSearch projection 'segment-search' (revision 1).",
        "index_type": "keyword",
        "storage_backend": "opensearch",
        "physical_index_name": "segment-search-000001",
        "is_default": True,
        "keyword_config": {"schemaId": "segment-search", "schemaVersion": 1},
    },
]


def _search_payload() -> str:
    return json.dumps(
        {"indexes": [], "routes": [], "search_indexes": _SEARCH_INDEX_DECLARATIONS},
        sort_keys=True,
    )


class TestSearchIndexKeyHelpersMatchTheRepository:
    """The seeder duplicates the repository's key construction and cannot import it.

    `backend/src/indexes/infra/repositories.py` is what the API reads with. A
    mismatch does not fail loudly — it writes rows the registry cannot see, so the
    seed reports success and the page stays empty. Hence pinning each one.
    """

    def test_pk_is_the_system_settings_partition(self) -> None:
        assert seeder._search_pk("default") == "TENANT#default#SYSTEM_SETTINGS"

    def test_sk_is_prefixed(self) -> None:
        assert seeder._search_sk("asset-search") == "SEARCH_INDEX#asset-search"

    def test_gsi1_matches_the_documented_pattern(self) -> None:
        assert seeder._search_gsi1pk("t-1", "keyword") == "TENANT#t-1#INDEX_TYPE#keyword"
        assert seeder._search_gsi1sk("active", "asset-search") == "STATUS#active#asset-search"


class TestSearchIndexParsing:
    def test_absent_search_indexes_is_legal_and_means_empty(self) -> None:
        """A deployment predating this key must still seed its vector plane."""
        indexes, routes, search_indexes = seeder._parse_declarations(_payload())
        assert search_indexes == []
        assert indexes and routes

    def test_a_wrong_type_is_refused_rather_than_coerced(self) -> None:
        payload = json.dumps({"indexes": [], "routes": [], "search_indexes": {}})
        with pytest.raises(ValueError, match="must all be lists"):
            seeder._parse_declarations(payload)

    def test_search_indexes_are_parsed(self) -> None:
        _indexes, _routes, search_indexes = seeder._parse_declarations(_search_payload())
        assert [r["index_id"] for r in search_indexes] == ["asset-search", "segment-search"]


class TestSearchIndexItemShape:
    def test_it_is_marked_system_and_provisioned_by_the_system(self) -> None:
        """`delete_search_index` refuses `is_system`, which is the only thing
        protecting a projection the provisioner owns from an API caller."""
        item = seeder._search_index_item(_SEARCH_INDEX_DECLARATIONS[0], now="2026-01-01T00:00:00Z")
        assert item["is_system"] is True
        assert item["provisioning_mode"] == "system"

    def test_it_carries_id_for_domain_hydration(self) -> None:
        """The domain model's field is `id`; the declaration's is `index_id`.
        Without the alias the record hydrates with an empty id."""
        item = seeder._search_index_item(_SEARCH_INDEX_DECLARATIONS[0], now="2026-01-01T00:00:00Z")
        assert item["id"] == "asset-search"

    def test_the_physical_name_is_the_revision_index_not_an_alias(self) -> None:
        """An alias is a movable pointer: a row naming one still reads as correct
        after a reindex repointed it at a different index."""
        item = seeder._search_index_item(_SEARCH_INDEX_DECLARATIONS[0], now="2026-01-01T00:00:00Z")
        assert item["physical_index_name"] == "asset-search-000001"
        assert not item["physical_index_name"].endswith(("-read", "-write"))


@mock_aws
class TestSearchIndexSeeding:
    def test_records_land_and_are_readable_by_the_REPOSITORY(self) -> None:
        """The round trip that proves the page will populate.

        Writing rows is not the goal; rows the API can list are. This drives the
        real `SearchIndexRepository.list_indexes`, so a key or field mismatch fails
        here rather than showing up as a still-empty page after a deploy.
        """
        _create_config_table()
        seeder.handler(_event(Declarations=_search_payload()), None)

        from infra.repositories import SearchIndexRepository

        items, _cursor = SearchIndexRepository(_TABLE).list_indexes(tenant_id="default")

        assert {i.id for i in items} == {"asset-search", "segment-search"}
        asset = next(i for i in items if i.id == "asset-search")
        assert asset.is_system is True
        assert asset.status == "active"
        assert asset.index_type == "keyword"
        assert asset.storage_backend == "opensearch"
        assert asset.physical_index_name == "asset-search-000001"

    def test_the_tally_reports_what_it_wrote(self) -> None:
        _create_config_table()
        result = seeder.handler(_event(Declarations=_search_payload()), None)
        assert result["Data"]["search_indexes_written"] == "2"
        assert result["Data"]["search_indexes_skipped"] == "0"

    def test_reseeding_an_untouched_record_is_idempotent(self) -> None:
        _create_config_table()
        seeder.handler(_event(Declarations=_search_payload()), None)
        again = seeder.handler(_event("Update", Declarations=_search_payload()), None)
        # Version is still 1, so the guard permits the rewrite rather than skipping.
        assert again["Data"]["search_indexes_written"] == "2"

        from infra.repositories import SearchIndexRepository

        items, _ = SearchIndexRepository(_TABLE).list_indexes(tenant_id="default")
        assert len(items) == 2, "re-running the resource must not duplicate rows"

    def test_an_operator_edit_is_not_reverted(self) -> None:
        """Same version guard the vector records use: a record whose version an
        operator advanced is skipped, not overwritten."""
        table = _create_config_table()
        seeder.handler(_event(Declarations=_search_payload()), None)
        table.update_item(
            Key={
                "PK": seeder._search_pk("default"),
                "SK": seeder._search_sk("asset-search"),
            },
            UpdateExpression="SET version = :v, #n = :n",
            ExpressionAttributeNames={"#n": "name"},
            ExpressionAttributeValues={":v": 2, ":n": "operator renamed this"},
        )

        result = seeder.handler(_event("Update", Declarations=_search_payload()), None)
        assert result["Data"]["search_indexes_skipped"] == "1"

        from infra.repositories import SearchIndexRepository

        items, _ = SearchIndexRepository(_TABLE).list_indexes(tenant_id="default")
        asset = next(i for i in items if i.id == "asset-search")
        assert asset.name == "operator renamed this"

    def test_the_vector_plane_still_seeds_alongside(self) -> None:
        """The new key must not displace what the resource already did."""
        _create_config_table()
        payload = json.dumps(
            {**_declarations(), "search_indexes": _SEARCH_INDEX_DECLARATIONS},
            sort_keys=True,
        )
        result = seeder.handler(_event(Declarations=payload), None)
        assert int(result["Data"]["indexes_written"]) > 0
        assert int(result["Data"]["routes_written"]) > 0
        assert result["Data"]["search_indexes_written"] == "2"
