"""The V2 catalog seeder — the thing that turns `catalog.py` into a deployed schema.

Before this worker existed the platform's catalog was code-only. On a live environment
`GET /schemas/fields|blocks` answered `items: 0`. A tenant could author its own fields — that
path was verified end to end — and everything the platform ships was absent.

Two properties carry the weight, and both are about what re-running must NOT do:

**Additive only.** Re-running adds what is new and rewrites nothing. A field is never updated in
place, because a published major snapshots its fields: mutating one changes what an
already-published major means, and a type change is a breaking mapping change that would need a
reindex. So the second run must be a pure no-op on everything the first wrote.

**Settings are written once.** A block's `applies_to` is written with the block and never rewritten,
because it is changed in place afterwards and a re-run must not undo that.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from domain.catalog import CANONICAL_FIELDS, SYSTEM_BLOCKS
from domain.errors import BlockNamespaceCollisionError
from domain.vocabulary import Origin, VersionStatus
from infra.constants import SYSTEM_TENANT_ID
from workers.seed_catalog.handler import seed


class _FakeTable:
    """A dict-backed stand-in that honours the key shape and the conditional put.

    The condition is EVALUATED rather than treated as "refuse any overwrite". It used to be the
    latter, and that made this fake disagree with DynamoDB on the one case the seeder depends on:
    ``claim_namespace``'s condition is ``attribute_not_exists(SK) OR block_id = :block_id``, so a
    re-claim by the SAME block is a no-op and only a DIFFERENT block collides. A fake that refuses
    both cannot tell an idempotent seeder run from a namespace collision — and idempotency across
    every deploy is the property the seeder is built around.
    """

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.put_calls = 0

    #: A `.meta.client.exceptions` shim, because the repository reads its conflict exception
    #: type off the table rather than importing botocore — which is what lets it work against
    #: both a resource and a stubbed table.
    @property
    def meta(self) -> Any:
        from botocore.exceptions import ClientError

        class _Exceptions:
            ConditionalCheckFailedException = ClientError

        class _Client:
            exceptions = _Exceptions

        class _Meta:
            client = _Client

        return _Meta

    def put_item(self, Item: dict[str, Any], **kwargs: Any) -> None:  # noqa: N803
        self.put_calls += 1
        key = (Item["PK"], Item["SK"])
        condition = kwargs.get("ConditionExpression")
        if condition and key in self.items and not self._condition_holds(condition, Item, kwargs):
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        self.items[key] = Item

    def _condition_holds(
        self, condition: str, item: dict[str, Any], kwargs: dict[str, Any]
    ) -> bool:
        """Whether a condition passes for an item that ALREADY exists.

        Only the shapes this repository actually writes are modelled, and an unrecognised
        condition fails closed — a fake that silently allowed an unmodelled condition would make
        the next conditional write untested while looking covered.
        """
        values = kwargs.get("ExpressionAttributeValues", {})
        for attribute, placeholder in (("block_id", ":block_id"),):
            clause = f"{attribute} = {placeholder}"
            if clause in condition and placeholder in values:
                existing = self.items[(item["PK"], item["SK"])]
                return existing.get(attribute) == values[placeholder]
        return False

    def update_item(self, Key: dict[str, str], **kwargs: Any) -> dict[str, Any]:  # noqa: N803
        """Only ``advance_seeded_major``'s update is modelled; any other fails closed."""
        from botocore.exceptions import ClientError

        item = self.items.get((Key["PK"], Key["SK"]))
        values = kwargs.get("ExpressionAttributeValues", {})
        expression = kwargs.get("UpdateExpression", "")
        condition = kwargs.get("ConditionExpression", "")
        if "latest_major = :m" not in expression or "ADD publish_seq :one" not in expression:
            raise NotImplementedError(expression)
        if item is None or (
            "latest_major < :m" in condition and item.get("latest_major", -1) >= values[":m"]
        ):
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        item["latest_major"] = values[":m"]
        item["updated_at"] = values[":now"]
        item["publish_seq"] = int(item.get("publish_seq", 0)) + values[":one"]
        item["revision"] = int(item.get("revision", 0)) + values[":one"]
        return {}

    def get_item(self, Key: dict[str, str], **_: Any) -> dict[str, Any]:  # noqa: N803
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": item} if item else {}

    def delete_item(self, Key: dict[str, str], **_: Any) -> dict[str, Any]:  # noqa: N803
        self.items.pop((Key["PK"], Key["SK"]), None)
        return {}

    def query(self, **kwargs: Any) -> dict[str, Any]:
        values = kwargs.get("ExpressionAttributeValues", {})
        index = kwargs.get("IndexName")
        if index:
            pk = values.get(":pk")
            return {"Items": [i for i in self.items.values() if i.get("GSI1PK") == pk]}
        pk, prefix = values.get(":pk"), values.get(":prefix", "")
        return {
            "Items": [
                i
                for (item_pk, sk), i in self.items.items()
                if item_pk == pk and sk.startswith(prefix)
            ]
        }


class _FakeDynamo:
    """Minimal `boto3.resource("dynamodb")` stand-in — the repository's injection point."""

    def __init__(self, table: _FakeTable) -> None:
        self._table = table

    def Table(self, _name: str) -> _FakeTable:  # noqa: N802 - boto3's casing
        return self._table


@pytest.fixture
def repository():
    from infra.record_repository import RecordRepository

    table = _FakeTable()
    return RecordRepository(table_name="fake", dynamodb_resource=_FakeDynamo(table))


def test_it_seeds_every_field_and_block_and_no_axis_profile_or_mount(repository) -> None:
    result = seed(repository)
    assert result["fields"]["added"] == len(CANONICAL_FIELDS)
    assert result["blocks"]["blocks_added"] == len(SYSTEM_BLOCKS)
    assert result["blocks"]["versions_added"] == len(SYSTEM_BLOCKS)
    assert set(result) == {"fields", "blocks"}
    prefixes = {sk.split("#", 1)[0] for _, sk in repository.table.items}
    assert prefixes.isdisjoint({"PROFILE", "AXIS", "PATHREMOVAL", "DEPENDENT"})


def test_it_writes_each_blocks_settings(repository) -> None:
    result = seed(repository)
    with_settings = [b for b in SYSTEM_BLOCKS if b.applies_to or b.loose_blob_index]
    assert result["blocks"]["settings_written"] == len(with_settings)
    for block in with_settings:
        config = repository.get_block_config(SYSTEM_TENANT_ID, block.block_id)
        assert config is not None
        assert config.applies_to == list(block.applies_to), block.namespace


def test_the_loose_blob_switch_is_on_for_open_technical_and_embedded_blocks_only(
    repository,
) -> None:
    seed(repository)
    for block in SYSTEM_BLOCKS:
        config = repository.get_block_config(SYSTEM_TENANT_ID, block.block_id)
        wanted = block.open and block.namespace.startswith(("technical.", "embedded."))
        assert block.loose_blob_index is wanted, block.namespace
        assert (config.loose_blob_index if config else False) is wanted, block.namespace
    namespaces = {b.namespace for b in SYSTEM_BLOCKS if b.loose_blob_index}
    assert {"technical.video", "embedded.exif"} <= namespaces


def test_it_stores_the_open_switch_on_the_version(repository) -> None:
    seed(repository)
    for block in SYSTEM_BLOCKS:
        version = repository.get_block_version(SYSTEM_TENANT_ID, block.block_id, block.major)
        assert version.open is block.open, block.namespace


def test_a_rerun_does_not_undo_a_settings_change(repository) -> None:
    from domain.records import BlockConfig

    seed(repository)
    block = next(b for b in SYSTEM_BLOCKS if b.namespace == "technical.audio")
    repository.put_block_config(SYSTEM_TENANT_ID, block.block_id, BlockConfig(applies_to=["audio"]))
    seed(repository)
    config = repository.get_block_config(SYSTEM_TENANT_ID, block.block_id)
    assert config.applies_to == ["audio"]


def test_everything_lands_in_the_system_partition_once(repository) -> None:
    """One copy, not one per tenant — the duplication the redesign removes."""
    seed(repository)
    partitions = {pk for pk, _ in repository.table.items}
    assert partitions == {f"TENANT#{SYSTEM_TENANT_ID}"}


def test_re_running_writes_nothing_new(repository) -> None:
    """The property that makes it safe on every deploy."""
    seed(repository)
    writes_after_first = repository.table.put_calls
    item_count = len(repository.table.items)

    second = seed(repository)

    assert len(repository.table.items) == item_count, "a re-run created records"
    assert second["fields"]["added"] == 0
    assert second["fields"]["skipped"] == len(CANONICAL_FIELDS)
    assert second["blocks"]["blocks_added"] == 0
    assert second["blocks"]["versions_added"] == 0
    assert second["blocks"]["settings_written"] == 0
    assert repository.table.put_calls == writes_after_first, "a re-run re-wrote a record"


def test_seeded_fields_are_system_origin_and_immutable(repository) -> None:
    """A platform field a tenant could edit is not a platform field."""
    seed(repository)
    field = repository.get_field(SYSTEM_TENANT_ID, CANONICAL_FIELDS[0].field_id)
    assert field is not None
    assert field.origin is Origin.SYSTEM
    # A system record carries NO ownerTenantId — the record validator refuses one, because a
    # platform field belongs to the platform rather than to whichever tenant seeded it. The
    # SYSTEM partition is where it LIVES; ownership is expressed by `origin` alone.
    assert field.owner_tenant_id is None
    assert field.immutable is True


def test_seeded_majors_are_active_not_draft(repository) -> None:
    """A draft is not resolvable, so it resolves nothing."""
    seed(repository)
    block = SYSTEM_BLOCKS[0]
    version = repository.get_block_version(SYSTEM_TENANT_ID, block.block_id, block.major)
    assert version is not None
    assert version.status is VersionStatus.ACTIVE
    assert version.field_snapshot, "an active major with no snapshot resolves no fields"
    assert len(version.fields) == len(block.field_ids)


def test_latest_major_starts_at_the_catalogs_major(repository) -> None:
    """Left at 0, the next authored major would collide with the seeded one and overwrite it."""
    seed(repository)
    for catalog_block in SYSTEM_BLOCKS:
        stored = repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
        assert stored is not None
        assert stored.latest_major == catalog_block.major, catalog_block.namespace


def test_per_file_blocks_are_seeded_as_representation_scope_blocks(repository) -> None:
    """The block's scope is what the editor keys on to force an embedded facet read-only."""
    from domain.catalog import REPRESENTATION_BLOCK_IDS
    from domain.vocabulary import Scope

    seed(repository)
    for block_id in REPRESENTATION_BLOCK_IDS:
        block = repository.get_block(SYSTEM_TENANT_ID, block_id)
        assert block.scope is Scope.REPRESENTATION, block.namespace


def test_delete_is_a_no_op() -> None:
    """Tearing the catalog out from under published majors would leave stored metadata without its block."""
    from unittest.mock import MagicMock

    from workers.seed_catalog.handler import handler

    context = MagicMock()
    context.function_name = "seed"
    context.memory_limit_in_mb = 512
    context.invoked_function_arn = "arn:aws:lambda:us-east-1:1:function:seed"
    context.aws_request_id = "r-1"
    result = handler({"RequestType": "Delete"}, context)
    assert result["Data"]["deleted"] is False


# ---------------------------------------------------------------------------
# The catalog's namespaces must be RESERVED, not merely occupied
# ---------------------------------------------------------------------------


class TestTheSeederClaimsEveryCatalogNamespace:
    """The claim row is the only thing that reserves a namespace, and the seeder used to write none.

    `claim_namespace` is what `POST /schemas/blocks` calls, so every API-authored block held a claim
    and none of the fourteen catalog blocks did. The platform's namespaces were unreserved: a tenant
    could create its own block at `technical.video`, and the cross-partition guard that exists to
    refuse that had nothing to read. Verified live twice — `201` before the guard was written and
    `201` after, because the guard was never the missing half.

    A namespace IS the identity and the generated mapping path, so two blocks at one
    namespace write into the same `metadata.{namespace}.*` path in one shared index.
    """

    def test_every_system_block_holds_its_namespace(self, repository):
        seed(repository)
        repo = repository
        for block in SYSTEM_BLOCKS:
            assert repo.get_namespace_claim(SYSTEM_TENANT_ID, block.namespace) == block.block_id, (
                f"{block.namespace} is unreserved, so a tenant can claim it"
            )

    def test_the_claim_count_matches_the_block_count(self, repository):
        seed(repository)
        table = repository.table
        claims = [k for k in table.items if k[1].startswith("NSCLAIM#")]
        assert len(claims) == len(SYSTEM_BLOCKS)

    def test_a_tenant_is_then_refused_that_namespace(self, repository):
        """The point of the claim, end to end within the repository."""
        seed(repository)
        repo = repository
        with pytest.raises(BlockNamespaceCollisionError):
            repo.claim_namespace("t-acme", SYSTEM_BLOCKS[0].namespace, "blk-someone-elses")

    def test_a_second_run_claims_nothing_new(self, repository):
        """A re-claim is idempotent at the conditional put, but it is still a write. Fourteen of
        them per deploy would break the "second run changes nothing" contract."""
        seed(repository)
        table = repository.table
        before = table.put_calls
        summary = seed(repository)
        assert table.put_calls == before, "a re-run re-wrote a claim"
        assert summary["blocks"]["claims_added"] == 0
        assert summary["blocks"]["claims_skipped"] == len(SYSTEM_BLOCKS)

    def test_claims_are_backfilled_for_an_environment_seeded_before_they_existed(self, repository):
        """The reason the claim is written outside the `blocks_added` branch. Such an environment
        holds the blocks and not the claims, and gating the claim on the block being new would
        leave exactly those environments unreserved forever."""
        seed(repository)
        table = repository.table
        for key in [k for k in list(table.items) if k[1].startswith("NSCLAIM#")]:
            del table.items[key]

        summary = seed(repository)
        assert summary["blocks"]["blocks_added"] == 0, "the blocks were already there"
        assert summary["blocks"]["claims_added"] == len(SYSTEM_BLOCKS)
        for block in SYSTEM_BLOCKS:
            assert (
                repository.get_namespace_claim(SYSTEM_TENANT_ID, block.namespace) == block.block_id
            )


# ---------------------------------------------------------------------------
# Writing the records is not publishing them
# ---------------------------------------------------------------------------


class TestTheSeederAnnouncesEveryMajor:
    """`BlockVersionPublished` is the ONE signal that makes a namespace usable, and the seeder
    emitted nothing — so on a fresh deployment the platform's own catalog was inert:

    * the projections are `dynamic: false` and the static mapping declares only
      `metadata.technical.*`, so no other seeded namespace's fields were in the index mapping. A
      value at an undeclared path is accepted, stored in `_source`, and never indexed — it reads as
      missing data rather than as a failure.
    * the four seeded SEGMENT lanes had no eligibility row, so the segment indexer refused every
      row with `NamespaceEligibilityUnknown`. Verified live: zero rows in the eligibility partition
      after a from-zero deploy.

    Both consumers were already built and wired to this event. Only the platform's fourteen blocks
    never sent it, because the seeder writes records directly instead of going through the publish
    route that announces.
    """

    def test_every_block_is_announced(self, repository):
        with patch("workers.seed_catalog.handler.record_event") as emit:
            summary = seed(repository)
        assert summary["blocks"]["announced"] == len(SYSTEM_BLOCKS)
        assert summary["blocks"]["announce_failures"] == 0
        assert emit.call_count == len(SYSTEM_BLOCKS)

    def test_the_segment_lanes_are_announced_with_their_plane(self, repository):
        """The plane is what routes the event: asset-plane blocks land in the asset projection,
        segment-plane in the segment one, and the segment plane is additionally what makes the
        assets domain write an eligibility row."""
        with patch("workers.seed_catalog.handler.record_event") as emit:
            seed(repository)
        planes = {call.args[0].namespace: call.args[0].plane for call in emit.call_args_list}
        segment_lanes = {b.namespace for b in SYSTEM_BLOCKS if str(b.plane) == "segment"}
        assert segment_lanes, "the catalog declares no segment lanes; this test proves nothing"
        for namespace in segment_lanes:
            assert planes[namespace] == "segment"

    def test_the_announcement_carries_a_mapping(self, repository):
        """The mapping travels in the event so no consumer has to read a Schema record back, and
        what gets applied is exactly what the publish decided on."""
        with patch("workers.seed_catalog.handler.record_event") as emit:
            seed(repository)
        mapped = [c.args[0] for c in emit.call_args_list if c.args[0].mapping.get("properties")]
        assert mapped, "no seeded block produced a mapping"
        assert all(event.queryable_fields is not None for event in mapped)

    def test_it_announces_under_the_system_sentinel(self, repository):
        """Not whichever tenant happened to deploy. The consumers fan out per tenant from here, so
        a tenant-scoped announcement would apply the platform's mapping to one projection only."""
        with patch("workers.seed_catalog.handler.record_event") as emit:
            seed(repository)
        assert {c.args[0].tenant_id for c in emit.call_args_list} == {SYSTEM_TENANT_ID}

    def test_an_already_seeded_environment_is_still_announced(self, repository):
        """The reason the announcement sits outside the `version is None` branch. Such an
        environment holds the versions and neither the mappings nor the eligibility, so gating the
        announcement on the version being new would leave exactly those environments dark."""
        with patch("workers.seed_catalog.handler.record_event"):
            seed(repository)
        with patch("workers.seed_catalog.handler.record_event") as emit:
            summary = seed(repository)
        assert summary["blocks"]["versions_added"] == 0, "already seeded"
        assert summary["blocks"]["announced"] == len(SYSTEM_BLOCKS)
        assert emit.call_count == len(SYSTEM_BLOCKS)

    def test_a_refused_publish_is_left_for_the_relay_and_never_raises(self, repository):
        """Every announcement is recorded in the outbox with its major; a bus outage leaves the
        rows for the relay. Raising would fail a custom resource whose writes all succeeded."""
        with patch(
            "shared_utilities.outbox.publish_prepared", side_effect=RuntimeError("bus down")
        ):
            summary = seed(repository)
        assert summary["blocks"]["announced"] == len(SYSTEM_BLOCKS)
        assert summary["blocks"]["announce_failures"] == 0
        assert summary["blocks"]["announce_pending"] == len(SYSTEM_BLOCKS)

    def test_the_mapping_comes_from_the_shared_domain_derivation(self, repository):
        """One derivation, not two. The publish route and this seeder must produce byte-identical
        mappings for identical declarations, or a seeded namespace and an authored one would be
        queryable in different ways with nothing to say so."""
        import domain.mapping_generator as generator

        with (
            patch("workers.seed_catalog.handler.record_event"),
            patch.object(
                generator, "generate_namespace_mapping", wraps=generator.generate_namespace_mapping
            ) as gen,
        ):
            seed(repository)
        assert gen.call_count >= len(SYSTEM_BLOCKS)


class TestAnUnmappableArrayFieldIsCompletedInPlace:
    """The one exception to "a field is never rewritten", and it is a COMPLETION not a change.

    An `array` with no `items` cannot be mapped at all, so the field is stored, declared, mounted and
    permanently unqueryable. `tags` and `keywords` shipped that way; correcting the catalog was not
    enough, because the seeder skipped both records as "already present" and the announcement kept
    failing on their two blocks. Backfilling `items` alters no type and no capability, and a major
    that could not be mapped described nothing queryable to begin with.
    """

    def _stored_array_without_items(self, repository):
        seed(repository)
        arrays = [f for f in CANONICAL_FIELDS if f.field_type == "array"]
        assert arrays, "no array fields in the catalog; this test proves nothing"
        target = arrays[0]
        stored = repository.get_field(SYSTEM_TENANT_ID, target.field_id)
        repository.put_field(
            SYSTEM_TENANT_ID, stored.model_copy(update={"constraints": {}}), expect_new=False
        )
        return target

    def test_a_missing_items_is_backfilled(self, repository):
        target = self._stored_array_without_items(repository)
        with patch("workers.seed_catalog.handler.record_event"):
            summary = seed(repository)
        assert summary["fields"]["completed"] == 1
        restored = repository.get_field(SYSTEM_TENANT_ID, target.field_id)
        assert restored.constraints.get("items") == target.item_type

    def test_the_backfill_unblocks_the_announcement(self, repository):
        """The whole point: with `items` absent the block's mapping cannot be generated, so its
        namespace is announced to nobody and never becomes queryable."""
        self._stored_array_without_items(repository)
        with patch("workers.seed_catalog.handler.record_event") as emit:
            summary = seed(repository)
        assert summary["blocks"]["announce_failures"] == 0
        assert summary["blocks"]["announced"] == len(SYSTEM_BLOCKS)
        assert emit.call_count == len(SYSTEM_BLOCKS)

    def test_a_complete_field_is_left_alone(self, repository):
        """Narrow on purpose: it can never retype or re-narrow a field that already declares one."""
        with patch("workers.seed_catalog.handler.record_event"):
            seed(repository)
        with patch("workers.seed_catalog.handler.record_event"):
            summary = seed(repository)
        assert summary["fields"]["completed"] == 0
        assert summary["fields"]["skipped"] == len(CANONICAL_FIELDS)

    def test_a_non_array_field_is_never_touched(self, repository):
        seed(repository)
        scalar = next(f for f in CANONICAL_FIELDS if f.field_type == "string")
        before = repository.get_field(SYSTEM_TENANT_ID, scalar.field_id)
        with patch("workers.seed_catalog.handler.record_event"):
            seed(repository)
        after = repository.get_field(SYSTEM_TENANT_ID, scalar.field_id)
        assert after.constraints == before.constraints
        assert after.type == before.type


def test_a_closed_enum_is_stored_with_its_values_under_the_record_models_key(repository):
    """The seeded record must carry the values the block compiler reads (``constraints.enum``)."""
    seed(repository)
    status = next(f for f in CANONICAL_FIELDS if f.name == "validationStatus")
    stored = repository.get_field(SYSTEM_TENANT_ID, status.field_id)
    assert stored.constraints.get("enum") == ["ok", "warnings", "errors"]


class TestANewCatalogMajorIsFollowed:
    """Bumping a system block's major in catalog.py must reach an already-seeded environment:
    new major published and latest_major moved."""

    def _bump(self, namespace: str):
        """Seed at the catalog's major, then pretend the catalog moved one major up."""
        import dataclasses

        from domain import catalog

        block = next(b for b in SYSTEM_BLOCKS if b.namespace == namespace)
        bumped = dataclasses.replace(block, major=block.major + 1)
        blocks = tuple(bumped if b is block else b for b in SYSTEM_BLOCKS)
        return (
            block,
            bumped,
            patch.multiple("workers.seed_catalog.handler", SYSTEM_BLOCKS=blocks),
            patch.object(catalog, "SYSTEM_BLOCKS", blocks),
        )

    def test_block_version_and_latest_major_advance(self, repository):
        seed(repository)
        block, bumped, p1, p2 = self._bump("subtitle.summary")
        with p1, p2:
            result = seed(repository)
        assert result["blocks"]["majors_advanced"] == 1
        assert repository.get_block_version(SYSTEM_TENANT_ID, block.block_id, bumped.major)
        assert repository.get_block_version(SYSTEM_TENANT_ID, block.block_id, block.major)
        assert repository.get_block(SYSTEM_TENANT_ID, block.block_id).latest_major == bumped.major

    def test_a_second_run_advances_nothing(self, repository):
        seed(repository)
        _block, _bumped, p1, p2 = self._bump("subtitle.summary")
        with p1, p2:
            seed(repository)
            again = seed(repository)
        assert again["blocks"]["majors_advanced"] == 0

    def test_a_major_is_never_moved_down(self, repository):
        """A catalog major LOWER than the stored one (a revert) moves nothing."""
        seed(repository)
        import dataclasses

        from domain import catalog

        block = next(b for b in SYSTEM_BLOCKS if b.namespace == "technical.audio")
        lowered = dataclasses.replace(block, major=block.major - 1)
        blocks = tuple(lowered if b is block else b for b in SYSTEM_BLOCKS)
        with (
            patch.multiple("workers.seed_catalog.handler", SYSTEM_BLOCKS=blocks),
            patch.object(catalog, "SYSTEM_BLOCKS", blocks),
        ):
            result = seed(repository)
        assert result["blocks"]["majors_advanced"] == 0
        assert repository.get_block(SYSTEM_TENANT_ID, block.block_id).latest_major == block.major


class TestSeederWritesCannotLowerCounters:
    """A seeder run from a stale read must not undo a tenant publish's counters."""

    def test_an_advance_after_a_tenant_publish_keeps_the_higher_counters(self, repository):
        seed(repository)
        block = SYSTEM_BLOCKS[0]
        stale = repository.get_block(SYSTEM_TENANT_ID, block.block_id)
        # A platform admin publishes two more majors after the seeder read the block.
        key = (f"TENANT#{SYSTEM_TENANT_ID}", f"BLOCK#{block.block_id}")
        stored = repository.table.items[key]
        stored["latest_major"] = block.major + 2
        stored["publish_seq"] = 9

        advanced = repository.advance_seeded_major(
            SYSTEM_TENANT_ID, block.block_id, block.major + 1, updated_at="2026-12-17T00:00:00Z"
        )

        assert advanced is False
        after = repository.get_block(SYSTEM_TENANT_ID, block.block_id)
        assert (after.latest_major, after.publish_seq) == (block.major + 2, 9)
        assert stale.publish_seq < after.publish_seq

    def test_an_advance_raises_both_counters_and_never_sets_them_from_a_read(self, repository):
        seed(repository)
        block = SYSTEM_BLOCKS[0]
        key = (f"TENANT#{SYSTEM_TENANT_ID}", f"BLOCK#{block.block_id}")
        repository.table.items[key]["publish_seq"] = 6

        assert repository.advance_seeded_major(
            SYSTEM_TENANT_ID, block.block_id, block.major + 1, updated_at="2026-12-17T00:00:00Z"
        )

        after = repository.get_block(SYSTEM_TENANT_ID, block.block_id)
        assert (after.latest_major, after.publish_seq) == (block.major + 1, 7)

    def test_a_block_that_exists_by_the_time_of_the_write_is_not_replaced(self, repository):
        from domain.errors import StalePreconditionError

        seed(repository)
        block = SYSTEM_BLOCKS[0]
        key = (f"TENANT#{SYSTEM_TENANT_ID}", f"BLOCK#{block.block_id}")
        repository.table.items[key]["publish_seq"] = 9
        existing = repository.get_block(SYSTEM_TENANT_ID, block.block_id)

        with pytest.raises(StalePreconditionError):
            repository.put_block(
                SYSTEM_TENANT_ID, existing.model_copy(update={"publish_seq": 1}), expect_new=True
            )
        assert repository.get_block(SYSTEM_TENANT_ID, block.block_id).publish_seq == 9

    def test_the_seeder_run_racing_a_publish_keeps_the_publish(self, repository):
        """The seeder's own read is stale: patch it to return the block as it was BEFORE a
        tenant publish, then run a seed whose catalog major is ahead."""
        seed(repository)
        block = SYSTEM_BLOCKS[0]
        key = (f"TENANT#{SYSTEM_TENANT_ID}", f"BLOCK#{block.block_id}")
        stale = repository.get_block(SYSTEM_TENANT_ID, block.block_id).model_copy(
            update={"latest_major": block.major - 1, "publish_seq": 1}
        )
        repository.table.items[key]["latest_major"] = block.major + 3
        repository.table.items[key]["publish_seq"] = 12
        real = repository.get_block
        calls = {"n": 0}

        def stale_first(tenant_id, block_id):
            calls["n"] += 1
            if block_id == block.block_id and calls["n"] <= 1:
                return stale
            return real(tenant_id, block_id)

        with patch.object(repository, "get_block", side_effect=stale_first):
            seed(repository)

        after = real(SYSTEM_TENANT_ID, block.block_id)
        assert (after.latest_major, after.publish_seq) == (block.major + 3, 12)
