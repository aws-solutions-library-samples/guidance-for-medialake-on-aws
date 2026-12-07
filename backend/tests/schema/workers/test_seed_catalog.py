"""The V2 catalog seeder — the thing that turns `catalog.py` into a deployed schema.

Before this worker existed the platform's catalog was code-only. On a live environment
`GET /schemas/fields|blocks|profiles` answered `items: 0` and `POST /compositions/resolve`
refused with `SCHEMA-001`, because no profile resolved. A tenant could author its own fields —
that path was verified end to end — and everything the platform ships was absent.

Two properties carry the weight, and both are about what re-running must NOT do:

**Additive only.** Re-running adds what is new and rewrites nothing. A field is never updated in
place, because a published major snapshots its fields: mutating one changes what an
already-published major means, and a type change is a breaking mapping change that would need a
reindex. So the second run must be a pure no-op on everything the first wrote.

**Deterministic mount ids.** A random id per run would add the same mount again under a new key,
and a profile with two mounts of one block at one path compiles that block twice. So the id is
derived from `(profile, block, path)` — the tuple that makes a mount unique.

Also pinned: the axis id is OPAQUE. `catalog.CatalogProfile.axis` is the readable string
`"mediaType"`, which the axis route refuses (`SCHEMA-040`), so the catalog as declared could not
be created through the API it seeds. The seeder resolves that to a fixed opaque id rather than
leaving the mismatch in place.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from domain.catalog import CANONICAL_FIELDS, PROFILES, RETIRED_PROFILES, SYSTEM_BLOCKS
from domain.errors import BlockNamespaceCollisionError
from domain.identifiers import mint_id
from domain.vocabulary import Origin, VersionStatus
from infra.constants import SYSTEM_TENANT_ID
from workers.seed_catalog.handler import MEDIA_TYPE_AXIS_ID, seed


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


def test_it_seeds_every_field_block_profile_and_the_axis(repository) -> None:
    result = seed(repository)
    assert result["fields"]["added"] == len(CANONICAL_FIELDS)
    assert result["blocks"]["blocks_added"] == len(SYSTEM_BLOCKS)
    assert result["blocks"]["versions_added"] == len(SYSTEM_BLOCKS)
    assert result["profiles"]["profiles_added"] == len(PROFILES)
    assert result["axis"] == "created"
    assert result["profiles"]["mounts_added"] > 0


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
    assert second["profiles"]["profiles_added"] == 0
    assert second["profiles"]["mounts_added"] == 0
    assert second["axis"] == "skipped"
    assert repository.table.put_calls == writes_after_first, "a re-run re-wrote a record"


def test_a_second_run_does_not_duplicate_mounts(repository) -> None:
    """Deterministic mount ids: a duplicate mount compiles its block twice."""
    seed(repository)
    mounts = {sk for _, sk in repository.table.items if "#MOUNT#" in sk or "MOUNT#" in sk}
    seed(repository)
    assert {sk for _, sk in repository.table.items if "#MOUNT#" in sk or "MOUNT#" in sk} == mounts


def test_every_seeded_mount_id_is_a_unique_opaque_manifest_literal() -> None:
    """A re-run must find the mount it wrote, so each id is a literal in the manifest.

    ``technical.audio`` is mounted by both ``audio`` and ``video`` at the same path, so a
    mount id cannot be the block and path alone or the two would collide into one mount.
    """
    from domain.catalog import PROFILES, SEGMENT_LANE_MOUNTS, lane_mount_id
    from domain.identifiers import validate_supplied_id

    ids = [m.mount_id for p in PROFILES for m in p.mounts]
    ids += [lane_mount_id(name, ns) for ns, names in SEGMENT_LANE_MOUNTS.items() for name in names]
    assert len(ids) == len(set(ids))
    for mount_id in ids:
        validate_supplied_id(mount_id, expected_prefix="mnt-")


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
    """A draft is not pinnable or resolvable, so a mount against one resolves nothing."""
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


def test_the_axis_id_is_opaque(repository) -> None:
    """`SCHEMA-040` refuses a readable id, so `axis="mediaType"` could not be seeded as-is."""
    assert MEDIA_TYPE_AXIS_ID.startswith("axs-")
    assert "mediaType" not in MEDIA_TYPE_AXIS_ID
    seed(repository)
    axis = repository.get_axis(SYSTEM_TENANT_ID, MEDIA_TYPE_AXIS_ID)
    assert axis is not None
    assert axis.exclusive is True
    assert set(axis.values) == {p.axis_value for p in PROFILES}
    assert axis.fallback_value == "other"


def test_every_profile_binds_that_axis(repository) -> None:
    seed(repository)
    for catalog_profile in PROFILES:
        stored = repository.get_profile(SYSTEM_TENANT_ID, catalog_profile.profile_id)
        assert stored is not None
        assert stored.axis_id == MEDIA_TYPE_AXIS_ID
        assert stored.axis_value == catalog_profile.axis_value
        assert stored.mounts, f"{catalog_profile.name} seeded with no mounts"


def test_segment_lane_mounts_carry_no_purposes(repository) -> None:
    """Spans sit on the asset timeline, shared across representations."""
    from domain.catalog import SEGMENT_BLOCK_IDS

    seed(repository)
    for catalog_profile in PROFILES:
        stored = repository.get_profile(SYSTEM_TENANT_ID, catalog_profile.profile_id)
        for mount in stored.mounts:
            if mount.block_id in SEGMENT_BLOCK_IDS:
                assert not mount.purposes, f"{mount.path} carries purposes"


def test_embedded_facets_are_seeded_as_representation_scope_blocks(repository) -> None:
    """The block's scope is what the editor keys on to force an embedded facet read-only."""
    from domain.catalog import EMBEDDED_BLOCK_IDS
    from domain.vocabulary import Scope

    seed(repository)
    for block_id in EMBEDDED_BLOCK_IDS:
        block = repository.get_block(SYSTEM_TENANT_ID, block_id)
        assert block.scope is Scope.REPRESENTATION, block.namespace


def test_delete_is_a_no_op() -> None:
    """Tearing the catalog out from under published majors would dangle every mount."""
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

    def test_the_announcement_carries_a_mapping_and_the_field_ids(self, repository):
        """Both travel in the event so no consumer has to read a Schema record back — and so what
        gets applied is exactly what the publish decided on."""
        with patch("workers.seed_catalog.handler.record_event") as emit:
            seed(repository)
        mapped = [c.args[0] for c in emit.call_args_list if c.args[0].mapping.get("properties")]
        assert mapped, "no seeded block produced a mapping"
        event = mapped[0]
        assert event.field_ids, (
            "a binding is keyed by minted field id; without these it cannot bind"
        )
        assert all(fid.startswith("fld-") for fid in event.field_ids.values())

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


# ---------------------------------------------------------------------------------------------
# Retirement (catalog.RETIRED_PROFILES) and axis reconciliation
# ---------------------------------------------------------------------------------------------


def _plant_retired_profile(repository, entry) -> int:
    """Seed a retired profile the way an OLD catalog would have: row + core mounts.
    Returns how many mounts were planted."""
    from domain.catalog import CORE_BLOCK_IDS
    from domain.records import Mount, SchemaProfile

    repository.put_profile(
        SYSTEM_TENANT_ID,
        SchemaProfile(
            profile_id=entry.profile_id,
            display_name=entry.name,
            axis_id=MEDIA_TYPE_AXIS_ID,
            axis_value=entry.name,
            assignment="derived",
            origin=Origin.SYSTEM,
            created_at="2026-08-27T00:00:00Z",
            updated_at="2026-08-27T00:00:00Z",
            created_by="seed",
        ),
    )
    for block_id in CORE_BLOCK_IDS:
        repository.put_mount(
            SYSTEM_TENANT_ID,
            entry.profile_id,
            Mount(
                mount_id=mint_id("mnt-"),
                kind="path",
                block_id=block_id,
                major=1,
                path=block_id,
                cardinality="one",
            ),
        )
    return len(CORE_BLOCK_IDS)


class TestRetiredProfilesAreRemoved:
    """An environment seeded by an older catalog converges on what a fresh one gets."""

    def test_a_retired_profile_and_all_its_mounts_are_deleted(self, repository):
        planted = sum(_plant_retired_profile(repository, e) for e in RETIRED_PROFILES)
        result = seed(repository)
        assert result["retired"] == {
            "profiles_retired": len(RETIRED_PROFILES),
            "mounts_removed": planted,
            "already_absent": 0,
        }
        for entry in RETIRED_PROFILES:
            assert repository.get_profile(SYSTEM_TENANT_ID, entry.profile_id) is None
            # No orphan mounts left under the id either — the half that is invisible.
            assert repository.list_mounts(SYSTEM_TENANT_ID, entry.profile_id) == []

    def test_a_fresh_environment_retires_nothing(self, repository):
        result = seed(repository)
        assert result["retired"]["profiles_retired"] == 0
        assert result["retired"]["already_absent"] == len(RETIRED_PROFILES)

    def test_retiring_is_idempotent(self, repository):
        for entry in RETIRED_PROFILES:
            _plant_retired_profile(repository, entry)
        seed(repository)
        second = seed(repository)
        assert second["retired"]["profiles_retired"] == 0
        assert second["retired"]["mounts_removed"] == 0

    def test_active_profiles_are_untouched(self, repository):
        seed(repository)
        before = {p.profile_id: len(p.mounts) for p in repository.list_profiles(SYSTEM_TENANT_ID)}
        for entry in RETIRED_PROFILES:
            _plant_retired_profile(repository, entry)
        seed(repository)
        after = {p.profile_id: len(p.mounts) for p in repository.list_profiles(SYSTEM_TENANT_ID)}
        assert after == before

    def test_nothing_outside_the_system_partition_is_deleted(self, repository):
        """The seeder's IAM fence is the real guarantee; this pins the code's intent too."""
        table = repository.table
        tenant_key = ("TENANT#acme", "PROFILE#" + RETIRED_PROFILES[0].profile_id)
        table.items[tenant_key] = {"PK": tenant_key[0], "SK": tenant_key[1], "Type": "PROFILE"}
        _plant_retired_profile(repository, RETIRED_PROFILES[0])
        seed(repository)
        assert tenant_key in table.items


class TestTheAxisValueSetFollowsTheCatalog:
    """The axis used to be written once and never again. Both directions were wrong on an
    upgraded environment: a profile added later was never offered, and a retired one was
    offered forever."""

    def _axis(self, repository):
        return repository.get_axis(SYSTEM_TENANT_ID, MEDIA_TYPE_AXIS_ID)

    def test_a_fresh_axis_carries_every_profile_value(self, repository):
        seed(repository)
        assert self._axis(repository).values == [p.axis_value for p in PROFILES]

    def test_a_stale_axis_is_reconciled(self, repository):
        seed(repository)
        stale = self._axis(repository).model_copy(
            update={
                # The value set an environment seeded by the pre-migration catalog holds:
                # design and code present, timed_text/model/project absent.
                "values": [
                    "audio",
                    "video",
                    "image",
                    "document",
                    "archive",
                    "design",
                    "code",
                    "data",
                    "other",
                ]
            }
        )
        repository.put_axis(SYSTEM_TENANT_ID, stale)
        result = seed(repository)
        assert result["axis"] == "updated"
        values = self._axis(repository).values
        assert values == [p.axis_value for p in PROFILES]
        assert "design" not in values and "code" not in values

    def test_reconciling_keeps_the_rest_of_the_record(self, repository):
        seed(repository)
        first = self._axis(repository)
        repository.put_axis(
            SYSTEM_TENANT_ID, first.model_copy(update={"values": ["video", "other"]})
        )
        seed(repository)
        second = self._axis(repository)
        assert (second.created_at, second.fallback_value, second.exclusive) == (
            first.created_at,
            first.fallback_value,
            first.exclusive,
        )

    def test_an_up_to_date_axis_is_left_alone(self, repository):
        seed(repository)
        assert seed(repository)["axis"] == "skipped"


def test_a_closed_enum_is_stored_with_its_values_under_the_record_models_key(repository):
    """The seeded record must carry the values the block compiler reads (``constraints.enum``)."""
    seed(repository)
    status = next(f for f in CANONICAL_FIELDS if f.name == "validationStatus")
    stored = repository.get_field(SYSTEM_TENANT_ID, status.field_id)
    assert stored.constraints.get("enum") == ["ok", "warnings", "errors"]


class TestANewCatalogMajorIsFollowed:
    """Bumping a system block's major in catalog.py must reach an already-seeded environment:
    new major published, latest_major moved, the SYSTEM profiles' mounts moved to it."""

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

    def test_block_version_latest_major_and_mounts_advance(self, repository):
        seed(repository)
        block, bumped, p1, p2 = self._bump("subtitle.summary")
        with p1, p2:
            result = seed(repository)
        assert result["blocks"]["majors_advanced"] == 1
        assert repository.get_block_version(SYSTEM_TENANT_ID, block.block_id, bumped.major)
        assert repository.get_block_version(SYSTEM_TENANT_ID, block.block_id, block.major)
        assert repository.get_block(SYSTEM_TENANT_ID, block.block_id).latest_major == bumped.major
        timed_text = next(p for p in PROFILES if p.name == "timed_text")
        mounts = repository.list_mounts(SYSTEM_TENANT_ID, timed_text.profile_id)
        pinned = [m for m in mounts if m.block_id == block.block_id]
        assert [m.major for m in pinned] == [bumped.major]
        assert result["profiles"]["mounts_advanced"] >= 1

    def test_a_second_run_advances_nothing(self, repository):
        seed(repository)
        _block, _bumped, p1, p2 = self._bump("subtitle.summary")
        with p1, p2:
            seed(repository)
            again = seed(repository)
        assert again["blocks"]["majors_advanced"] == 0
        assert again["profiles"]["mounts_advanced"] == 0

    def test_a_mount_is_never_moved_down(self, repository):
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
        assert result["profiles"]["mounts_advanced"] == 0
        assert repository.get_block(SYSTEM_TENANT_ID, block.block_id).latest_major == block.major
