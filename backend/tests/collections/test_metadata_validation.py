"""Collection metadata against the newest live major of the type's Schema block (R-T3, R-T5).

A type binds a namespace, not a major, so a collection stores no major and every write is
checked against whatever major is live now."""

from __future__ import annotations

import pytest
from domain.errors import (
    CollectionTypeNotFoundError,
    CollectionValidationError,
)
from domain.metadata_validation import MAX_REPORTED_ERRORS, MetadataValidator
from domain.models import CollectionType, TypeBlockRef

from shared_utilities.schema_client import SchemaUnavailableError

from .service_support import OWNER, FakeBlockSource, block_source, make
from .support import TENANT


def block_type(namespace="demo_ns", **extra) -> CollectionType:
    return CollectionType(
        tenant_id=TENANT,
        type_id="demo",
        name="Demo",
        block=TypeBlockRef(namespace=namespace),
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
        validator.validate(TENANT, block_type(), {"title": "A", "year": 2001})

    def test_a_violation_names_every_path(self):
        validator = MetadataValidator(block_source())
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, block_type(), {"title": "t", "year": 1800, "color": "x"})
        e = err.value
        assert (e.error_code, e.field, e.status_code) == (
            "METADATA_VALIDATION_FAILED",
            "metadata",
            400,
        )
        paths = {d["path"] for d in e.details["errors"]}
        assert "year" in paths and "" in paths  # the minimum, and the unexpected property
        assert e.details["errorCount"] == 2

    def test_the_newest_live_major_is_the_one_checked(self):
        """``demo`` major 2 requires ``title``; major 1 did not. The newest wins."""
        source = block_source()
        validator = MetadataValidator(source)
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, block_type(), {})
        assert "demo_ns@2" in str(err.value)
        source.add("demo_ns", 3, {"type": "object"})
        MetadataValidator(source).validate(TENANT, block_type(), {})

    def test_reported_errors_are_capped_but_counted(self):
        source = FakeBlockSource()
        source.add(
            "many",
            1,
            {"type": "object", "properties": {f"f{n}": {"type": "string"} for n in range(40)}},
        )
        validator = MetadataValidator(source)
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, block_type("many"), {f"f{n}": n for n in range(40)})
        assert len(err.value.details["errors"]) == MAX_REPORTED_ERRORS
        assert err.value.details["errorCount"] == 40

    def test_a_type_without_a_block_takes_no_metadata(self):
        validator = MetadataValidator(block_source())
        no_block = CollectionType(
            tenant_id=TENANT, type_id="default", name="Default", created_by="u", updated_by="u"
        )
        validator.validate(TENANT, no_block, {})
        with pytest.raises(CollectionValidationError) as err:
            validator.validate(TENANT, no_block, {"free": "form"})
        assert err.value.error_code == "METADATA_VALIDATION_FAILED"

    def test_a_schema_that_is_not_json_schema_is_a_block_error(self):
        source = FakeBlockSource()
        source.add("bad", 1, {"type": "no-such-type"})
        with pytest.raises(CollectionValidationError) as err:
            MetadataValidator(source).validate(TENANT, block_type("bad"), {})
        assert err.value.error_code == "TYPE_BLOCK_INVALID"

    def test_schema_unavailable_propagates_as_503(self):
        source = block_source()
        source.down = True
        with pytest.raises(SchemaUnavailableError) as err:
            MetadataValidator(source).validate(TENANT, block_type(), {"title": "x"})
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
            built.append(id(result[0]))
            return result

        type(validator)._validator = spy
        try:
            for _ in range(3):
                validator.validate(TENANT, block_type(), {"title": "x"})
        finally:
            type(validator)._validator = original
        assert len(set(built)) == 1

    def test_it_is_rebuilt_after_sixty_seconds(self):
        clock = Clock()
        validator = MetadataValidator(block_source(), clock=clock)
        first = validator._validator(TENANT, "demo_ns")[0]
        clock.now = 59
        assert validator._validator(TENANT, "demo_ns")[0] is first
        clock.now = 61
        assert validator._validator(TENANT, "demo_ns")[0] is not first

    def test_different_content_hashes_do_not_share_a_validator(self):
        validator = MetadataValidator(block_source())
        assert (
            validator._validator(TENANT, "demo_ns")[0]
            is not validator._validator(TENANT, "open_ns")[0]
        )

    def test_the_cache_is_bounded(self):
        source = FakeBlockSource()
        for n in range(100):
            source.add(f"ns{n}", 1, {"type": "object"})
        validator = MetadataValidator(source)
        for n in range(100):
            validator._validator(TENANT, f"ns{n}")
        assert len(validator._validators) <= 64


class TestCreateAndUpdateAgainstTheBlock:
    def test_a_write_that_violates_the_block_is_refused_and_stores_nothing(self, service, repo):
        with pytest.raises(CollectionValidationError) as err:
            service.create(OWNER, name="A", type_id="demo", metadata={"year": 1800})
        assert err.value.error_code == "METADATA_VALIDATION_FAILED"
        assert repo.get("c001") is None

    def test_the_collection_stores_no_major(self, service):
        made = make(service, type_id="demo", metadata={"title": "x"})
        assert made.type_id == "demo"
        assert "block_major" not in made.model_dump()

    def test_default_collections_carry_no_metadata(self, service):
        with pytest.raises(CollectionValidationError):
            service.create(OWNER, name="A", metadata={"free": 1})
        assert service.create(OWNER, name="A").collection.metadata == {}

    def test_an_update_is_checked_against_the_newest_live_major(self, service):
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


def test_there_is_no_upgrade_type(service):
    """A type follows its block's newest live major, so there is nothing to move a collection to."""
    assert not hasattr(service, "upgrade_type")
