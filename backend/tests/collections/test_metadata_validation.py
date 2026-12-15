"""Collection metadata against the Schema block of the type (R-T3, R-T5), block majors and
``upgrade-type``."""

from __future__ import annotations

import pytest
from domain.errors import (
    CollectionNotFoundError,
    CollectionStateError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
    VersionConflictError,
)
from domain.metadata_validation import MAX_REPORTED_ERRORS, MetadataValidator
from domain.models import CollectionType, GrantLevel, TypeBlockRef

from shared_utilities.exceptions import ForbiddenError
from shared_utilities.schema_client import SchemaUnavailableError

from .service_support import OTHER, OWNER, FakeBlockSource, block_source, grant_to, make
from .support import TENANT


def block_type(namespace="demo_ns", major=2, **extra) -> CollectionType:
    return CollectionType(
        tenant_id=TENANT,
        type_id="demo",
        name="Demo",
        block=TypeBlockRef(namespace=namespace, major=major),
        created_by="u",
        updated_by="u",
        **extra,
    )


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class TestValidator:
    def test_valid_metadata_passes(self):
        validator = MetadataValidator(block_source())
        validator.validate(TENANT, block_type(), 2, {"title": "A", "year": 2001})

    def test_a_violation_names_every_path(self):
        validator = MetadataValidator(block_source())
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, block_type(), 1, {"year": 1800, "color": "x"})
        e = err.value
        assert (e.error_code, e.field, e.status_code) == (
            "METADATA_VALIDATION_FAILED",
            "metadata",
            400,
        )
        paths = {d["path"] for d in e.details["errors"]}
        assert "year" in paths and "" in paths  # the minimum, and the unexpected property
        assert e.details["errorCount"] == 2

    def test_a_major_two_requirement_does_not_apply_to_major_one(self):
        validator = MetadataValidator(block_source())
        validator.validate(TENANT, block_type(), 1, {})
        with pytest.raises(CollectionValidationError):
            validator.validate(TENANT, block_type(), 2, {})

    def test_reported_errors_are_capped_but_counted(self):
        source = FakeBlockSource()
        source.add(
            "many",
            1,
            {"type": "object", "properties": {f"f{n}": {"type": "string"} for n in range(40)}},
        )
        validator = MetadataValidator(source)
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, block_type("many", 1), 1, {f"f{n}": n for n in range(40)})
        assert len(err.value.details["errors"]) == MAX_REPORTED_ERRORS
        assert err.value.details["errorCount"] == 40

    def test_a_type_without_a_block_takes_no_metadata(self):
        validator = MetadataValidator(block_source())
        no_block = CollectionType(
            tenant_id=TENANT, type_id="default", name="Default", created_by="u", updated_by="u"
        )
        validator.validate(TENANT, no_block, None, {})
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, no_block, None, {"free": "form"})
        assert err.value.error_code == "METADATA_VALIDATION_FAILED"

    def test_a_schema_that_is_not_json_schema_is_a_block_error(self):
        source = FakeBlockSource()
        source.add("bad", 1, {"type": "no-such-type"})
        with pytest.raises(CollectionValidationError) as err:
            MetadataValidator(source).validate(TENANT, block_type("bad", 1), 1, {})
        assert err.value.error_code == "TYPE_BLOCK_INVALID"

    def test_schema_unavailable_propagates_as_503(self):
        source = block_source()
        source.down = True
        with pytest.raises(SchemaUnavailableError) as err:
            MetadataValidator(source).validate(TENANT, block_type(), 2, {"title": "x"})
        assert err.value.status_code == 503


class TestValidatorCache:
    """The compiled validator is kept 60 seconds, keyed by the schema's content hash."""

    def test_one_validator_serves_every_check_inside_the_window(self):
        clock = Clock()
        validator = MetadataValidator(block_source(), clock=clock)
        built = []
        original = type(validator)._validator

        def spy(self, *a):
            result = original(self, *a)
            built.append(id(result))
            return result

        type(validator)._validator = spy
        try:
            for _ in range(3):
                validator.validate(TENANT, block_type(), 2, {"title": "x"})
        finally:
            type(validator)._validator = original
        assert len(set(built)) == 1

    def test_it_is_rebuilt_after_sixty_seconds(self):
        clock = Clock()
        validator = MetadataValidator(block_source(), clock=clock)
        first = validator._validator(TENANT, "demo_ns", 2)
        clock.now = 59
        assert validator._validator(TENANT, "demo_ns", 2) is first
        clock.now = 61
        assert validator._validator(TENANT, "demo_ns", 2) is not first

    def test_different_content_hashes_do_not_share_a_validator(self):
        validator = MetadataValidator(block_source())
        assert validator._validator(TENANT, "demo_ns", 1) is not validator._validator(
            TENANT, "demo_ns", 2
        )

    def test_the_cache_is_bounded(self):
        source = FakeBlockSource()
        for n in range(100):
            source.add(f"ns{n}", 1, {"type": "object"})
        validator = MetadataValidator(source)
        for n in range(100):
            validator._validator(TENANT, f"ns{n}", 1)
        assert len(validator._validators) <= 64


class TestCreateAndUpdateAgainstTheBlock:
    def test_a_write_that_violates_the_block_is_refused_and_stores_nothing(self, service, repo):
        with pytest.raises(CollectionValidationError) as err:
            service.create(OWNER, name="A", type_id="demo", metadata={"year": 1800})
        assert err.value.error_code == "METADATA_VALIDATION_FAILED"
        assert repo.get("c001") is None

    def test_the_collection_keeps_the_major_it_was_created_with(self, service):
        made = make(service, type_id="demo", metadata={"title": "x"})
        assert made.block_major == 2 and made.type_id == "demo"

    def test_default_collections_carry_no_metadata(self, service):
        with pytest.raises(CollectionValidationError):
            service.create(OWNER, name="A", metadata={"free": 1})
        assert service.create(OWNER, name="A").collection.metadata == {}

    def test_an_update_is_checked_against_the_stored_major(self, service):
        a = make(service, type_id="demo", metadata={"title": "x"})
        with pytest.raises(CollectionValidationError):
            service.update(OWNER, a.collection_id, expected_version=1, metadata={"year": 2000})
        ok = service.update(
            OWNER, a.collection_id, expected_version=1, metadata={"title": "y", "year": 2000}
        )
        assert ok.collection.metadata == {"title": "y", "year": 2000}

    def test_renaming_does_not_consult_schema(self, service, repo):
        a = make(service, type_id="demo", metadata={"title": "x"})
        service._metadata._source.down = True  # noqa: SLF001
        assert service.update(OWNER, a.collection_id, expected_version=1, name="B")

    def test_unknown_type_on_create(self, service):
        with pytest.raises(CollectionTypeNotFoundError):
            service.create(OWNER, name="A", type_id="missing")


def old_collection(service, repo, _unused=None):
    """A collection written when ``demo`` was at major 1, whose type has since moved to 2."""
    created = make(service, type_id="demo", metadata={"title": "x"})
    repo.update(
        created.collection_id,
        expected_version=1,
        changes={"block_major": 1, "metadata": {"year": 2001}},
        updated_by="x",
    )
    return created.collection_id


class TestUpgradeType:
    def test_it_moves_to_the_newer_major_when_the_metadata_satisfies_it(self, service, repo):
        cid = old_collection(service, repo)
        repo.update(cid, expected_version=2, changes={"metadata": {"title": "t"}}, updated_by="x")
        upgraded = service.upgrade_type(OWNER, cid, major=2).collection
        assert upgraded.block_major == 2 and upgraded.version == 4
        assert repo.get(cid).block_major == 2

    def test_metadata_that_fails_the_newer_major_blocks_the_upgrade(self, service, repo):
        cid = old_collection(service, repo)  # holds {"year": 2001}, no title
        with pytest.raises(CollectionValidationError) as err:
            service.upgrade_type(OWNER, cid, major=2)
        assert err.value.error_code == "METADATA_VALIDATION_FAILED"
        assert repo.get(cid).block_major == 1

    def test_the_target_must_be_newer_and_not_beyond_the_type(self, service, repo):
        cid = old_collection(service, repo)
        repo.update(cid, expected_version=2, changes={"metadata": {"title": "t"}}, updated_by="x")
        for major, code in (
            (1, "TYPE_MAJOR_NOT_NEWER"),
            (3, "TYPE_MAJOR_BEYOND_TYPE"),
        ):
            with pytest.raises(CollectionValidationError) as err:
                service.upgrade_type(OWNER, cid, major=major)
            assert err.value.error_code == code
        with pytest.raises(CollectionValidationError):
            service.upgrade_type(OWNER, cid, major=0)

    def test_a_type_without_a_block_has_nothing_to_upgrade(self, service):
        a = make(service)
        with pytest.raises(CollectionValidationError) as err:
            service.upgrade_type(OWNER, a.collection_id, major=2)
        assert err.value.error_code == "TYPE_HAS_NO_BLOCK"

    def test_it_needs_edit_rights_and_an_active_collection(self, service, repo):
        cid = old_collection(service, repo)
        repo.update(cid, expected_version=2, changes={"metadata": {"title": "t"}}, updated_by="x")
        grant_to(repo, cid, "u-other", GrantLevel.CONTRIBUTOR)
        with pytest.raises(ForbiddenError):
            service.upgrade_type(OTHER, cid, major=2)
        with pytest.raises(CollectionNotFoundError):
            service.upgrade_type(OWNER, "missing", major=2)
        service.delete(OWNER, cid)
        with pytest.raises(CollectionStateError):
            service.upgrade_type(OWNER, cid, major=2)

    def test_a_stale_expected_version_conflicts(self, service, repo):
        cid = old_collection(service, repo)
        repo.update(cid, expected_version=2, changes={"metadata": {"title": "t"}}, updated_by="x")
        with pytest.raises(VersionConflictError):
            service.upgrade_type(OWNER, cid, major=2, expected_version=1)
