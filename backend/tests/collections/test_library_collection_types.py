"""Reference-library collection types.

``voice``, ``character`` and ``style`` are system types seeded beside ``default`` and shown or
usable only while the tenant's flag for them is on. The gate is read-time, so turning a flag on
needs no re-seed. A catalog or service built without a policy reader knows ``default`` only.
Which media a library takes is the type's ``allowed_media_types``, checked on add by
``CollectionTypeRules`` (covered in ``test_type_rules.py``).
"""

from __future__ import annotations

import pytest
from domain.defaults import DEFAULT_TYPE_ID
from domain.errors import CollectionTypeNotFoundError, CollectionValidationError
from domain.metadata_validation import MetadataValidator
from domain.types_service import TypeCatalog, TypesService
from infra.aux_repositories import TypeRepository
from infra.library_policy import LibraryPolicy

from .service_support import OWNER, block_source, build_service
from .support import TABLE_NAME, TENANT


class _Policy:
    def __init__(self, enabled: set[str]) -> None:
        self.enabled = enabled

    def is_type_enabled(self, type_id: str) -> bool:
        return type_id not in {"voice", "character", "style"} or type_id in self.enabled


class _Usage:
    def count(self, tenant_id, type_id):
        return 0


@pytest.fixture
def type_repo(dynamodb, clock):
    return TypeRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


def types_service(type_repo, policy=None):
    return TypesService(
        type_repo,
        tenant_id=TENANT,
        usage=_Usage(),
        validator=MetadataValidator(block_source()),
        library_enabled=policy.is_type_enabled if policy else None,
    )


def ids(types) -> set[str]:
    return {t.type_id for t in types.list().items}


def test_library_types_are_seeded_as_system_types_with_allowed_media_types(type_repo):
    types_service(type_repo, _Policy({"voice", "character", "style"})).list()
    voice = type_repo.get("voice")
    assert voice is not None and voice.is_system
    assert voice.allowed_media_types == ["audio", "video"]
    assert type_repo.get("character").allowed_media_types == ["image", "video"]
    assert type_repo.get("style").allowed_media_types == ["image"]


def test_without_a_policy_reader_only_the_default_type_exists(type_repo):
    assert ids(types_service(type_repo)) == {DEFAULT_TYPE_ID}
    assert type_repo.get("voice") is None


def test_a_flagged_off_library_type_is_hidden_and_not_found(type_repo):
    gated = types_service(type_repo, _Policy({"voice"}))
    assert ids(gated) == {DEFAULT_TYPE_ID, "voice"}
    with pytest.raises(CollectionTypeNotFoundError):
        gated.get("style")
    assert gated.get("voice").type_id == "voice"


def test_turning_a_flag_on_later_needs_no_reseed(type_repo):
    assert "style" not in ids(types_service(type_repo, _Policy(set())))
    assert "style" in ids(types_service(type_repo, _Policy({"style"})))


def test_the_catalog_seeds_a_library_type_for_collection_creation(type_repo):
    assert TypeCatalog(type_repo, TENANT).get(TENANT, "voice") is None
    catalog = TypeCatalog(type_repo, TENANT, library_enabled=_Policy({"voice"}).is_type_enabled)
    assert catalog.get(TENANT, "voice").is_system


def test_creating_a_collection_of_a_flagged_off_library_is_refused(
    repo, searcher, depth, scheduler, dynamodb
):
    off = build_service(
        repo, searcher, depth, scheduler, library_enabled=_Policy({"voice"}).is_type_enabled
    )
    # The service test catalog has no library seed; seed through the catalog the service uses.
    seeded = TypeCatalog(
        TypeRepository(TABLE_NAME, TENANT, dynamodb=dynamodb),
        TENANT,
        library_enabled=_Policy({"voice"}).is_type_enabled,
    )
    seeded.ensure_libraries()
    with pytest.raises(CollectionValidationError, match="'style' library is not enabled"):
        off.create(OWNER, name="Looks", type_id="style")


def test_the_policy_reads_the_tenant_flags_and_fails_closed(monkeypatch):
    monkeypatch.setattr("infra.library_policy.service_url", lambda base, path: f"{base}{path}")
    flags = {"data": {"featureFlags": {"voiceLibrary": True, "styleLibrary": False}}}
    policy = LibraryPolicy(TENANT, fetch=lambda url, tenant: flags, configured=lambda: True)
    assert policy.is_type_enabled("voice") is True
    assert policy.is_type_enabled("style") is False
    assert policy.is_type_enabled("character") is False  # absent flag is off
    assert policy.is_type_enabled("default") is True and policy.is_type_enabled("custom") is True

    down = LibraryPolicy(TENANT, fetch=lambda url, tenant: None, configured=lambda: True)
    assert down.is_type_enabled("voice") is False
    unconfigured = LibraryPolicy(TENANT, fetch=lambda url, tenant: flags, configured=lambda: False)
    assert unconfigured.is_type_enabled("voice") is False
