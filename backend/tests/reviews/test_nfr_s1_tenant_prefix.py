"""Guardrail — every DynamoDB Query/GSI query is tenant-prefixed.

Two layers of teeth (mirrors ``backend/tests/guardrails`` style):

1. **Runtime spy** — every ``.query`` the reviews repository issues (base
   table + GSI2 + GSI4) is intercepted and its partition-key value asserted to
   start ``TENANT#{tenant}#``. This exercises the real key-building code path.
2. **Key-integrity unit** — the key helpers reject principal IDs containing
   ``#`` and always emit a ``TENANT#`` prefix.
3. **Cross-tenant service-principal create fails** — a create naming
   tenant B while its assets resolve only in tenant A fails at validation.
"""

from __future__ import annotations

import pytest
from domain.errors import AssetNotFoundError
from domain.models import Priority, Review, ReviewAsset, ReviewStatus
from infra import keys

from tests.reviews.conftest import TABLE_NAME


@pytest.fixture
def repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)


def _review(**kw) -> Review:
    base = {
        "review_id": "r1",
        "tenant_id": "tenant-A",
        "title": "x",
        "type_id": "general",
        "queue_id": "general",
        "priority": Priority.NORMAL,
        "assignees": ["u1"],
        "due_at": "2026-08-01T00:00:00Z",
        "version": 1,
        "created_by": "creator",
        "created_at": "2026-07-21T00:00:00Z",
        "assets": [ReviewAsset(asset_id="a1")],
    }
    base.update(kw)
    return Review(**base)


def _pk_of_query(kwargs) -> str:
    """Extract the partition-key VALUE from a query's KeyConditionExpression.

    All reviews queries use ``PK = :pk`` / ``GSI2PK = :pk`` / ``GSI4PK = :pk``
    (or ``begins_with``), binding the partition key to ``:pk`` in
    ``ExpressionAttributeValues``.
    """
    values = kwargs.get("ExpressionAttributeValues", {})
    # The partition binding is always ``:pk`` in this repository.
    assert ":pk" in values, f"query without a :pk partition binding: {kwargs}"
    return values[":pk"]


class _QuerySpy:
    """Wraps a boto3 Table, asserting every ``.query()`` PK starts TENANT#."""

    def __init__(self, table, seen: list[str]):
        self._table = table
        self._seen = seen

    def query(self, **kwargs):
        pk = _pk_of_query(kwargs)
        assert pk.startswith("TENANT#"), f"query PK not tenant-prefixed: {pk!r}"
        self._seen.append(pk)
        return self._table.query(**kwargs)

    def __getattr__(self, name):
        return getattr(self._table, name)


def test_every_query_partition_key_is_tenant_prefixed(repo):
    """Exercise every read path and assert TENANT# on each query PK."""
    repo.create_review(_review())
    seen: list[str] = []
    # Swap the table for a spy that policies every .query().
    repo._table = _QuerySpy(repo.table, seen)

    repo.list_assignment_rows("r1")
    repo.list_actor_candidates("u1")
    repo.list_queue_reviews("general")
    repo.list_queue_members("tenant-A", "general")
    repo.list_all_queue_members("tenant-A")
    repo.list_filters("tenant-A")
    repo.queue_has_open_reviews("general")
    repo.find_active_reviews_for_asset("tenant-A", "a1", "general")
    repo.find_reviews_referencing_asset("a1")
    repo.list_review_types("tenant-A")
    repo.list_queues("tenant-A")
    # IMPL-3 additive queries (annotations, comments, change requests).
    repo.list_annotations("r1")
    repo.list_comments("ann-1")
    repo.list_change_requests("r1")

    assert seen, "no queries were issued — the guardrail would pass vacuously"
    assert all(pk.startswith("TENANT#tenant-A#") for pk in seen)


def test_gsi_query_partition_keys_tenant_prefixed():
    """The GSI key builders emit TENANT#-prefixed partition keys."""
    assert keys.assignee_user_gsi2pk("t1", "u1").startswith("TENANT#t1#")
    assert keys.queue_work_gsi2pk("t1", "general").startswith("TENANT#t1#")
    assert keys.asset_gsi4pk("t1", "a1").startswith("TENANT#t1#")
    assert keys.review_pk("t1", "r1").startswith("TENANT#t1#")
    assert keys.review_types_pk("t1").startswith("TENANT#t1#")
    assert keys.review_queues_pk("t1").startswith("TENANT#t1#")
    assert keys.review_filters_pk("t1").startswith("TENANT#t1#")


# --- key-integrity: reject '#' in principal / entity IDs --------------------


@pytest.mark.parametrize(
    "builder",
    [
        lambda: keys.assignee_user_gsi2pk("t1", "u#evil"),
        lambda: keys.queue_work_gsi2pk("t1", "q#evil"),
        lambda: keys.asset_gsi4pk("t1", "a#evil"),
        lambda: keys.review_pk("t1", "r#evil"),
        lambda: keys.assignment_user_sk("u#evil"),
        lambda: keys.assignment_queue_sk("q#evil"),
        lambda: keys.queue_member_sk("q1", "team", "team#evil"),
        lambda: keys.review_filter_sk("f#evil"),
        lambda: keys.review_type_sk("type#evil"),
        lambda: keys.review_queue_sk("q#evil"),
    ],
)
def test_hash_in_id_rejected(builder):
    from shared_utilities.exceptions import ValidationError

    with pytest.raises(ValidationError):
        builder()


def test_tenant_with_hash_rejected():
    from shared_utilities.exceptions import ValidationError

    with pytest.raises(ValidationError):
        keys.review_pk("tenant#evil", "r1")


# --- Cross-tenant service-principal create fails --------------------


def test_service_principal_create_naming_wrong_tenant_fails_at_validation():
    """A create naming tenant B while assets resolve only in tenant A must fail.

    The asset-existence check runs inside the *claimed* tenant scope, so a
    forged tenant resolves no assets and fails with ASSET_NOT_FOUND.
    """
    from domain.access import AssetOwnerFacts
    from domain.models import CreatedByType, ReviewType
    from domain.services import (
        CreateReviewCommand,
        CreateReviewPorts,
        create_review,
    )

    class TenantScopedAssets:
        """Assets exist only in tenant A."""

        def asset_exists(self, tenant_id, asset_id):
            return tenant_id == "tenant-A"

        def owner_facts(self, tenant_id, asset_id):
            return AssetOwnerFacts()

    class Types:
        def get_review_type(self, tenant_id, type_id):
            return ReviewType(type_id="general", tenant_id=tenant_id, name="G")

    class Queues:
        def get_queue(self, tenant_id, queue_id):
            from domain.models import Queue

            return Queue(queue_id=queue_id, tenant_id=tenant_id, name="General")

        def create_queue(self, queue):
            return False

    class Dupes:
        def find_active_reviews_for_asset(self, *a):
            return []

    class Sched:
        def delete_both(self, **kw):
            pass

        def create_review_schedules(self, **kw):
            return "tr", "sr"

    class Repo:
        def create_review(self, review):
            return review

    class Events:
        def publish(self, event):
            pass

    class Clock:
        def now_iso(self):
            return "2026-07-21T00:00:00Z"

        def plus_hours_iso(self, hours):
            return "2026-07-22T00:00:00Z"

    class Ids:
        def new_review_id(self):
            return "rev_x"

    ports = CreateReviewPorts(
        types=Types(),
        queues=Queues(),
        assets=TenantScopedAssets(),
        duplicates=Dupes(),
        scheduler=Sched(),
        repo=Repo(),
        events=Events(),
        clock=Clock(),
        ids=Ids(),
    )
    cmd = CreateReviewCommand(
        title="cross-tenant attempt",
        type_id="general",
        assets=[ReviewAsset(asset_id="a1")],  # a1 belongs to tenant-A
        assignees=["u1"],
        created_by="service:workflow:pipe-1",
        created_by_type=CreatedByType.WORKFLOW,
    )
    # Creating in tenant-B (the forged tenant) must fail — a1 doesn't resolve there.
    with pytest.raises(AssetNotFoundError):
        create_review("tenant-B", cmd, ports)

    # Sanity: the same create SUCCEEDS in the correct tenant-A.
    review = create_review("tenant-A", cmd, ports)
    assert review.tenant_id == "tenant-A"
    assert review.status == ReviewStatus.PENDING


def test_queue_member_rows_never_read_as_queues():
    """Members share the queue partition; a QUEUE# listing must not see them."""
    sk = keys.queue_member_sk("general", "user", "u1")
    assert not sk.startswith("QUEUE#")
    assert sk.startswith(keys.queue_members_prefix("general"))
    assert not keys.queue_member_sk("general-2", "user", "u1").startswith(
        keys.queue_members_prefix("general")
    )
