"""A brand-new tenant must be able to use the service immediately.

`seed_default_type` existed from the start but **nothing in the service or the
infrastructure ever called it** — only test fixtures did. Every other test in this
suite seeds the type in its fixture, which is precisely why none of them caught it.

On a fresh deployment the consequence was total: the health route
returned 200 and every `POST /collections` returned

    404 COLLECTION_TYPE_NOT_FOUND: Collection type 'default' does not exist

so no collection could be created at all. These tests deliberately use a tenant
whose default type has NOT been seeded, so they fail if the on-demand seeding is
ever removed.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from .test_service import TABLE, _caller, _create_table  # noqa: F401

FRESH_TENANT = "tenant-never-seeded"


@pytest.fixture
def fresh():
    """Service for a tenant with no seeded type — no seed_default_type call."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        from domain.services import CollectionsService
        from infra.repositories import CollectionsRepository

        repo = CollectionsRepository(TABLE, FRESH_TENANT)
        # Deliberately NOT calling service.seed_default_type().
        yield CollectionsService(repo, _Recorder()), repo


class _Recorder:
    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event: object) -> None:
        self.events.append(event)


class TestFreshTenantNeedsNoManualSeeding:
    def test_create_collection_succeeds_on_an_unseeded_tenant(self, fresh):
        service, _ = fresh
        collection = service.create_collection(
            caller=_caller(), tenant_id=FRESH_TENANT, name="First ever"
        )
        assert collection.collection_id
        assert collection.collection_type_id == "default"

    def test_the_default_type_is_created_as_a_system_type(self, fresh):
        service, repo = fresh
        service.create_collection(caller=_caller(), tenant_id=FRESH_TENANT, name="First ever")
        seeded = repo.get_collection_type("default")
        assert seeded is not None
        assert seeded.is_system is True
        assert seeded.tenant_id == FRESH_TENANT

    def test_seeding_is_idempotent_across_repeated_creates(self, fresh):
        service, repo = fresh
        for i in range(3):
            service.create_collection(caller=_caller(), tenant_id=FRESH_TENANT, name=f"C{i}")
        types = [t for t in repo.list_collection_types() if t.type_id == "default"]
        assert len(types) == 1, "the default type must not be duplicated"

    def test_listing_types_is_never_empty(self, fresh):
        """An empty list leaves the UI type picker blank with no way forward."""
        service, _ = fresh
        types = service.list_collection_types()
        assert any(t.type_id == "default" for t in types)

    def test_an_unknown_type_is_still_rejected(self, fresh):
        """Seeding must not turn a genuine bad request into a silent success."""
        from domain.errors import CollectionTypeNotFoundError

        service, _ = fresh
        with pytest.raises(CollectionTypeNotFoundError):
            service.create_collection(
                caller=_caller(),
                tenant_id=FRESH_TENANT,
                name="Bad type",
                collection_type_id="no-such-type",
            )

    def test_seeding_does_not_leak_across_tenants(self, fresh):
        """The seeded type belongs to the tenant that triggered it."""
        from infra.repositories import CollectionsRepository

        service, _ = fresh
        service.create_collection(caller=_caller(), tenant_id=FRESH_TENANT, name="First ever")
        other = CollectionsRepository(TABLE, "some-other-tenant")
        assert other.get_collection_type("default") is None
