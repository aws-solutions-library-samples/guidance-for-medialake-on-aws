"""Type CRUD over a moto table: the default seed, system immutability, the in-use check, block
binding and the metadata validation that rides on a type (R-T1..R-T5)."""

from __future__ import annotations

import pytest
from domain.defaults import DEFAULT_TYPE_ID
from domain.errors import (
    CollectionTypeConflictError,
    CollectionTypeImmutableError,
    CollectionTypeInUseError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
    VersionConflictError,
)
from domain.metadata_validation import MetadataValidator
from domain.types_service import TypeCatalog, TypesService
from infra.aux_repositories import TypeRepository

from shared_utilities.schema_client import SchemaUnavailableError

from .service_support import block_source
from .support import TABLE_NAME, TENANT


class FakeUsage:
    """Collections per type, as the index would count them."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail = False

    def count(self, tenant_id, type_id):
        self.calls.append((tenant_id, type_id))
        if self.fail:
            raise RuntimeError("index unavailable")
        return self.counts.get(type_id, 0)


@pytest.fixture
def type_repo(dynamodb, clock):
    return TypeRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


@pytest.fixture
def usage():
    return FakeUsage()


@pytest.fixture
def source():
    return block_source()


@pytest.fixture
def types(type_repo, usage, source):
    return TypesService(
        type_repo, tenant_id=TENANT, usage=usage, validator=MetadataValidator(source)
    )


def make(types, type_id="voice", **fields):
    fields.setdefault("name", "Voice training set")
    return types.create("u-admin", type_id=type_id, **fields)


class TestDefaultType:
    def test_it_is_seeded_on_first_use_and_only_once(self, types, type_repo):
        assert type_repo.get(DEFAULT_TYPE_ID) is None
        first = types.get(DEFAULT_TYPE_ID)
        assert first.is_system and first.block is None and first.version == 1
        again = types.get(DEFAULT_TYPE_ID)
        assert again.created_at == first.created_at and again.version == 1

    def test_a_list_starts_with_it_even_before_any_read(self, types):
        assert [t.type_id for t in types.list().items] == [DEFAULT_TYPE_ID]

    def test_the_lookup_seeds_it_for_collection_creation(self, type_repo):
        catalog = TypeCatalog(type_repo, TENANT)
        assert catalog.get(TENANT, DEFAULT_TYPE_ID).is_system
        assert catalog.get(TENANT, "missing") is None

    def test_it_is_not_seeded_over_an_edit_of_the_row(self, types, type_repo):
        types.get(DEFAULT_TYPE_ID)
        type_repo.update(
            DEFAULT_TYPE_ID, expected_version=1, changes={"description": "kept"}, updated_by="x"
        )
        assert types.get(DEFAULT_TYPE_ID).description == "kept"

    def test_the_lookup_refuses_another_tenant(self, type_repo):
        with pytest.raises(ValueError):
            TypeCatalog(type_repo, TENANT).get("tenant-2", DEFAULT_TYPE_ID)


class TestSystemTypeIsImmutable:
    def test_update_is_refused(self, types):
        with pytest.raises(CollectionTypeImmutableError) as err:
            types.update("u", DEFAULT_TYPE_ID, expected_version=1, changes={"name": "Mine"})
        assert err.value.error_code == "COLLECTION_TYPE_IMMUTABLE"
        assert types.get(DEFAULT_TYPE_ID).name == "Default"

    def test_delete_is_refused_without_asking_the_index(self, types, usage):
        with pytest.raises(CollectionTypeImmutableError):
            types.delete(DEFAULT_TYPE_ID)
        assert usage.calls == []
        assert types.get(DEFAULT_TYPE_ID)

    def test_it_cannot_be_created_over(self, types):
        with pytest.raises(CollectionTypeImmutableError):
            make(types, DEFAULT_TYPE_ID)


class TestCreate:
    def test_the_whole_record_round_trips(self, types, type_repo):
        created = make(
            types,
            "voice-training-set",
            description="Clips and transcripts.",
            icon="mic",
            color="violet",
            allowed_item_kinds=["asset", "asset_segment", "asset"],
            allowed_media_types=["Audio", "audio"],
            no_duplicate_assets=True,
            block={"namespace": "open_ns", "major": 1},
            actions={
                "toolbar": [
                    {
                        "id": "export",
                        "label_key": "ACTIONS.EXPORT",
                        "requires": "collections:read",
                        "target": {"kind": "pipeline", "pipeline_id": "p"},
                    }
                ]
            },
        )
        stored = type_repo.get("voice-training-set")
        assert stored == created
        assert [k.value for k in stored.allowed_item_kinds] == ["asset", "asset_segment"]
        assert stored.allowed_media_types == ["audio"]
        assert stored.no_duplicate_assets and not stored.versioned and not stored.is_system
        assert (stored.block.namespace, stored.block.major) == ("open_ns", 1)
        assert stored.actions.toolbar[0].target.input == "collection"
        assert stored.created_by == "u-admin"

    def test_a_type_id_of_128_characters_is_kept_and_129_is_not(self, types):
        assert make(types, "t" * 128).type_id == "t" * 128
        with pytest.raises(CollectionValidationError) as err:
            make(types, "t" * 129)
        assert err.value.field == "typeId"

    @pytest.mark.parametrize("type_id", ["", "has space", "-lead", "a/b", "a#b"])
    def test_a_type_id_is_a_token(self, types, type_id):
        with pytest.raises(CollectionValidationError):
            make(types, type_id)

    def test_a_duplicate_id_conflicts(self, types):
        make(types)
        with pytest.raises(CollectionTypeConflictError):
            make(types, name="Other")

    def test_versioned_is_always_off(self, types):
        with pytest.raises(CollectionValidationError) as err:
            make(types, versioned=True)
        assert err.value.field == "versioned"

    def test_bad_fields(self, types):
        for fields in (
            {"name": " "},
            {"allowed_item_kinds": ["movie"]},
            {"allowed_item_kinds": "asset"},
            {"allowed_media_types": ["Not A Type!"]},
            {"allowed_media_types": ["a"] * 21},
            {"no_duplicate_assets": "yes"},
            {"icon": "not an icon"},
            {"block": {"namespace": "open_ns"}},
            {"block": {"namespace": "open_ns", "major": 0}},
            {"block": {"namespace": "open_ns", "major": 1, "extra": 1}},
        ):
            with pytest.raises(CollectionValidationError):
                make(types, **fields)

    def test_an_invalid_action_is_refused(self, types):
        with pytest.raises(CollectionValidationError) as err:
            make(types, actions={"toolbar": [{"id": "x"}]})
        assert err.value.error_code == "INVALID_ACTION"

    def test_the_block_must_exist_and_resolve(self, types):
        for block in ({"namespace": "nope", "major": 1}, {"namespace": "open_ns", "major": 9}):
            with pytest.raises(CollectionValidationError) as err:
                make(types, block=block)
            assert err.value.error_code == "TYPE_BLOCK_INVALID"

    def test_schema_being_down_refuses_rather_than_binding_blind(self, types, source):
        source.down = True
        with pytest.raises(SchemaUnavailableError):
            make(types, block={"namespace": "open_ns", "major": 1})


class TestUpdate:
    def test_changes_bump_the_version_and_apply(self, types):
        make(types)
        updated = types.update(
            "u2", "voice", expected_version=1, changes={"name": "Voices", "color": "teal"}
        )
        assert (updated.name, updated.color, updated.version, updated.updated_by) == (
            "Voices",
            "teal",
            2,
            "u2",
        )

    def test_a_stale_version_conflicts(self, types):
        make(types)
        types.update("u", "voice", expected_version=1, changes={"name": "A"})
        with pytest.raises(VersionConflictError):
            types.update("u", "voice", expected_version=1, changes={"name": "B"})

    def test_unknown_type_and_empty_change(self, types):
        with pytest.raises(CollectionTypeNotFoundError):
            types.update("u", "nope", expected_version=1, changes={"name": "x"})
        make(types)
        with pytest.raises(CollectionValidationError):
            types.update("u", "voice", expected_version=1, changes={})
        with pytest.raises(CollectionValidationError):
            types.update("u", "voice", expected_version=1, changes={"is_system": True})

    def test_actions_are_revalidated(self, types):
        make(types)
        with pytest.raises(CollectionValidationError):
            types.update("u", "voice", expected_version=1, changes={"actions": {"toolbar": [{}]}})

    def test_the_block_major_may_rise_but_not_fall(self, types):
        make(types, block={"namespace": "demo_ns", "major": 1})
        raised = types.update(
            "u",
            "voice",
            expected_version=1,
            changes={"block": {"namespace": "demo_ns", "major": 2}},
        )
        assert raised.block.major == 2
        with pytest.raises(CollectionValidationError) as err:
            types.update(
                "u",
                "voice",
                expected_version=2,
                changes={"block": {"namespace": "demo_ns", "major": 1}},
            )
        assert err.value.error_code == "TYPE_BLOCK_MAJOR_LOWERED"

    def test_a_raised_major_must_exist_in_schema(self, types):
        make(types, block={"namespace": "demo_ns", "major": 1})
        with pytest.raises(CollectionValidationError) as err:
            types.update(
                "u",
                "voice",
                expected_version=1,
                changes={"block": {"namespace": "demo_ns", "major": 5}},
            )
        assert err.value.error_code == "TYPE_BLOCK_INVALID"

    def test_binding_replacing_or_removing_a_block_is_free_until_collections_use_it(
        self, types, usage
    ):
        make(types)
        bound = types.update(
            "u",
            "voice",
            expected_version=1,
            changes={"block": {"namespace": "open_ns", "major": 1}},
        )
        swapped = types.update(
            "u",
            "voice",
            expected_version=bound.version,
            changes={"block": {"namespace": "demo_ns", "major": 1}},
        )
        usage.counts["voice"] = 3
        with pytest.raises(CollectionTypeInUseError):
            types.update(
                "u",
                "voice",
                expected_version=swapped.version,
                changes={"block": {"namespace": "open_ns", "major": 1}},
            )
        with pytest.raises(CollectionTypeInUseError):
            types.update("u", "voice", expected_version=swapped.version, changes={"block": None})
        # Other fields stay editable while the type is in use, and so does a rising major.
        assert types.update(
            "u", "voice", expected_version=swapped.version, changes={"name": "Renamed"}
        )


class TestDelete:
    def test_an_unused_type_is_deleted(self, types, type_repo, usage):
        make(types)
        types.delete("voice")
        assert type_repo.get("voice") is None
        assert usage.calls == [(TENANT, "voice")]

    def test_a_type_in_use_is_refused_with_the_catalog_code(self, types, type_repo, usage):
        make(types)
        usage.counts["voice"] = 1
        with pytest.raises(CollectionTypeInUseError) as err:
            types.delete("voice")
        assert err.value.error_code == "COLLECTION_TYPE_IN_USE"
        assert err.value.status_code == 409
        assert type_repo.get("voice") is not None

    def test_a_failed_count_never_deletes_on_a_guess(self, types, type_repo, usage):
        make(types)
        usage.fail = True
        with pytest.raises(RuntimeError):
            types.delete("voice")
        assert type_repo.get("voice") is not None

    def test_unknown_type(self, types):
        with pytest.raises(CollectionTypeNotFoundError):
            types.delete("nope")


class TestList:
    def test_types_come_back_by_name_and_page(self, types):
        make(types, "b", name="Bravo")
        make(types, "a", name="Alpha")
        names = [t.name for t in types.list().items]
        assert names == ["Alpha", "Bravo", "Default"]
        first = types.list(limit=2)
        assert [t.name for t in first.items] == ["Alpha", "Bravo"] and first.next_token
        rest = types.list(limit=2, token=first.next_token)
        assert [t.name for t in rest.items] == ["Default"]
