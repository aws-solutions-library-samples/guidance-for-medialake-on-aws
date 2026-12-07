"""Moto-backed tests for ViewsRepository (entity-views table adapter).

Pins the occ semantics as CONDITIONAL WRITES (never read-then-write):
create-over-existing → ENTITYVIEW-004 naming the draft author; stale-revision
save → ENTITYVIEW-003 carrying the current revision; save-with-no-draft →
ENTITYVIEW-006. Plus the tenant-partition list (begins_with VIEW#) and its
structural tenant isolation.
"""

import boto3
import pytest
from domain.errors import (
    DraftAlreadyExistsError,
    DraftRevisionConflictError,
    ViewNotFoundError,
)
from domain.view_definitions import build_draft_row, next_revision
from moto import mock_aws

TABLE = "test-entity-views-table"

_TENANT_A = "tenant-a"
_TENANT_B = "tenant-b"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", TABLE)


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.views_repository as _repo_mod

        _repo_mod._dynamodb_resource = None
        _repo_mod._ll_client = None
        from infra.views_repository import ViewsRepository

        yield ViewsRepository()


def _definition(entity_type_id: str = "person") -> dict:
    return {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "sections": [{"id": "sec-1", "component": "metadata-table"}],
    }


def _row(entity_type_id: str = "person", *, revision: int = 1, actor: str = "user-1", **kw):
    return build_draft_row(
        entity_type_id=entity_type_id,
        scope="tenant",
        definition=_definition(entity_type_id),
        revision=revision,
        actor=actor,
        now="2026-08-09T00:00:00Z",
        **kw,
    )


class TestDraftCreate:
    def test_create_and_get_round_trip(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)

        draft = repo.get_draft(_TENANT_A, "person")

        assert draft is not None
        assert draft["entity_type_id"] == "person"
        assert int(draft["revision"]) == 1
        assert draft["definition"]["entityTypeId"] == "person"
        assert draft["tenant_id"] == _TENANT_A

    def test_create_over_existing_draft_raises_004_naming_author(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(actor="alice"), expected_revision=None)

        with pytest.raises(DraftAlreadyExistsError) as exc_info:
            repo.put_draft(_TENANT_A, "person", _row(actor="bob"), expected_revision=None)

        assert exc_info.value.error_code == "ENTITYVIEW-004"
        assert exc_info.value.details["draftAuthor"] == "alice"
        assert exc_info.value.details["draftUpdatedAt"] == "2026-08-09T00:00:00Z"
        # The loser never overwrote the winner.
        assert repo.get_draft(_TENANT_A, "person")["updated_by"] == "alice"

    def test_same_type_different_tenants_do_not_conflict(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        repo.put_draft(_TENANT_B, "person", _row(), expected_revision=None)

        assert repo.get_draft(_TENANT_A, "person") is not None
        assert repo.get_draft(_TENANT_B, "person") is not None


class TestDraftOccSave:
    def test_save_at_current_revision_increments(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(revision=1), expected_revision=None)

        repo.put_draft(
            _TENANT_A,
            "person",
            _row(revision=next_revision(1), actor="user-2"),
            expected_revision=1,
        )

        draft = repo.get_draft(_TENANT_A, "person")
        assert int(draft["revision"]) == 2
        assert draft["updated_by"] == "user-2"

    def test_stale_revision_raises_003_with_current_revision(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(revision=1), expected_revision=None)
        repo.put_draft(_TENANT_A, "person", _row(revision=2, actor="winner"), expected_revision=1)

        with pytest.raises(DraftRevisionConflictError) as exc_info:
            repo.put_draft(
                _TENANT_A, "person", _row(revision=2, actor="loser"), expected_revision=1
            )

        assert exc_info.value.error_code == "ENTITYVIEW-003"
        assert exc_info.value.details["currentRevision"] == 2
        assert exc_info.value.details["updatedBy"] == "winner"
        # Never merged: the winner's write stands.
        assert repo.get_draft(_TENANT_A, "person")["updated_by"] == "winner"

    def test_save_with_no_draft_raises_006(self, repo):
        with pytest.raises(ViewNotFoundError) as exc_info:
            repo.put_draft(_TENANT_A, "person", _row(revision=2), expected_revision=1)

        assert exc_info.value.error_code == "ENTITYVIEW-006"


class TestDraftDelete:
    def test_delete_existing_returns_true(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)

        assert repo.delete_draft(_TENANT_A, "person") is True
        assert repo.get_draft(_TENANT_A, "person") is None

    def test_delete_missing_returns_false(self, repo):
        assert repo.delete_draft(_TENANT_A, "person") is False

    def test_delete_is_tenant_scoped(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)

        assert repo.delete_draft(_TENANT_B, "person") is False
        assert repo.get_draft(_TENANT_A, "person") is not None


class TestActivePointer:
    def test_get_active_none_when_absent(self, repo):
        assert repo.get_active(_TENANT_A, "person") is None


class TestListViews:
    def test_lists_only_the_callers_partition(self, repo):
        repo.put_draft(_TENANT_A, "person", _row("person"), expected_revision=None)
        repo.put_draft(_TENANT_A, "location", _row("location"), expected_revision=None)
        repo.put_draft(_TENANT_B, "person", _row("person"), expected_revision=None)

        items, next_cursor = repo.list_views_for_tenant(_TENANT_A)

        assert next_cursor is None
        assert {i["entity_type_id"] for i in items} == {"person", "location"}
        assert all(i["PK"] == f"TENANT#{_TENANT_A}" for i in items)

    def test_cursor_pagination_round_trip(self, repo):
        for slug in ("alpha", "beta", "gamma"):
            repo.put_draft(_TENANT_A, slug, _row(slug), expected_revision=None)

        first, cursor = repo.list_views_for_tenant(_TENANT_A, limit=2)
        assert len(first) == 2
        assert cursor is not None

        rest, last_cursor = repo.list_views_for_tenant(_TENANT_A, limit=2, cursor=cursor)
        assert {i["entity_type_id"] for i in first} | {i["entity_type_id"] for i in rest} == {
            "alpha",
            "beta",
            "gamma",
        }
        assert (
            last_cursor is None
            or repo.list_views_for_tenant(_TENANT_A, limit=2, cursor=last_cursor)[0] == []
        )

    def test_list_sees_only_view_rows(self, repo):
        """A foreign SK prefix in the same partition never leaks into the list."""
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).put_item(
            Item={"PK": f"TENANT#{_TENANT_A}", "SK": "OTHER#row", "junk": True}
        )

        items, _ = repo.list_views_for_tenant(_TENANT_A)

        assert [i["SK"] for i in items] == ["VIEW#person#DRAFT"]


def test_float_definition_values_round_trip(repo):
    """DynamoDB rejects bare floats — the adapter converts, the read returns."""
    row = _row()
    row["definition"]["sections"][0]["bindings"] = {"threshold": 0.75}

    repo.put_draft(_TENANT_A, "person", row, expected_revision=None)

    draft = repo.get_draft(_TENANT_A, "person")
    assert float(draft["definition"]["sections"][0]["bindings"]["threshold"]) == 0.75


# ---------------------------------------------------------------------------
# Lifecycle: publish transaction, version reads, archive, rollback
# ---------------------------------------------------------------------------

from domain.errors import PublishVersionConflictError  # noqa: E402
from domain.view_definitions import (  # noqa: E402
    build_active_row,
    build_version_row,
)

_NOW = "2026-08-09T12:00:00Z"


def _version_row(entity_type_id: str = "person", *, version: int, draft: dict, actor="publisher"):
    return build_version_row(
        entity_type_id=entity_type_id,
        scope="tenant",
        definition=draft["definition"],
        version=version,
        actor=actor,
        now=_NOW,
        draft_row=draft,
    )


def _active_row(entity_type_id: str = "person", *, version: int, definition: dict):
    return build_active_row(
        entity_type_id=entity_type_id,
        scope="tenant",
        definition=definition,
        version=version,
        published_by="publisher",
        published_at=_NOW,
    )


def _publish(repo, entity_type_id: str = "person", *, tenant: str = _TENANT_A) -> int:
    """Create-a-draft-then-publish helper; returns the published version."""
    draft = repo.get_draft(tenant, entity_type_id)
    if draft is None:
        repo.put_draft(tenant, entity_type_id, _row(entity_type_id), expected_revision=None)
        draft = repo.get_draft(tenant, entity_type_id)
    version = (
        max([int(r["version"]) for r in repo.list_versions(tenant, entity_type_id)], default=0) + 1
    )
    return repo.publish_transaction(
        tenant,
        entity_type_id,
        version_row=_version_row(entity_type_id, version=version, draft=draft),
        active_row=_active_row(entity_type_id, version=version, definition=draft["definition"]),
        expected_draft_revision=int(draft["revision"]),
    )


class TestPublishTransaction:
    def test_happy_path_mints_version_swaps_active_consumes_draft(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(actor="alice"), expected_revision=None)
        draft = repo.get_draft(_TENANT_A, "person")

        published = repo.publish_transaction(
            _TENANT_A,
            "person",
            version_row=_version_row(version=1, draft=draft),
            active_row=_active_row(version=1, definition=draft["definition"]),
            expected_draft_revision=1,
        )

        assert published == 1
        version = repo.get_version(_TENANT_A, "person", 1)
        assert version is not None
        assert version["row_kind"] == "VERSION"
        assert int(version["version"]) == 1
        assert version["definition"] == draft["definition"]
        assert version["created_by"] == "publisher"
        active = repo.get_active(_TENANT_A, "person")
        assert active is not None
        assert int(active["version"]) == 1
        assert active["definition"] == draft["definition"]  # embedded snapshot
        assert repo.get_draft(_TENANT_A, "person") is None  # draft consumed

    def test_stale_draft_revision_rejects_whole_transaction(self, repo):
        """Crash-window: a mid-publish save rejects ALL three writes —
        no VERSION row, no ACTIVE swap, the winner's draft untouched."""
        repo.put_draft(_TENANT_A, "person", _row(revision=1), expected_revision=None)
        draft = repo.get_draft(_TENANT_A, "person")
        # A save lands between the publish's validate-read and its transaction.
        repo.put_draft(_TENANT_A, "person", _row(revision=2, actor="winner"), expected_revision=1)

        with pytest.raises(DraftRevisionConflictError) as exc_info:
            repo.publish_transaction(
                _TENANT_A,
                "person",
                version_row=_version_row(version=1, draft=draft),
                active_row=_active_row(version=1, definition=draft["definition"]),
                expected_draft_revision=1,
            )

        assert exc_info.value.error_code == "ENTITYVIEW-003"
        assert exc_info.value.details["currentRevision"] == 2
        # No dangling pointer states: nothing was written, the draft survives.
        assert repo.get_version(_TENANT_A, "person", 1) is None
        assert repo.get_active(_TENANT_A, "person") is None
        assert repo.get_draft(_TENANT_A, "person")["updated_by"] == "winner"

    def test_publish_with_no_draft_is_006(self, repo):
        """Double publish: the first consumed the draft; the loser gets 006."""
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        draft = repo.get_draft(_TENANT_A, "person")
        repo.publish_transaction(
            _TENANT_A,
            "person",
            version_row=_version_row(version=1, draft=draft),
            active_row=_active_row(version=1, definition=draft["definition"]),
            expected_draft_revision=1,
        )

        with pytest.raises(ViewNotFoundError) as exc_info:
            repo.publish_transaction(
                _TENANT_A,
                "person",
                version_row=_version_row(version=2, draft=draft),
                active_row=_active_row(version=2, definition=draft["definition"]),
                expected_draft_revision=1,
            )

        assert exc_info.value.error_code == "ENTITYVIEW-006"
        # The published state is untouched by the failed second attempt.
        assert int(repo.get_active(_TENANT_A, "person")["version"]) == 1
        assert repo.get_version(_TENANT_A, "person", 2) is None

    def test_version_collision_recomputes_fresh_max_once(self, repo):
        """A seeded VERSION row at the computed n (draft untouched) → the
        repository recomputes max+1 from a fresh read and lands on n+1."""
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        draft = repo.get_draft(_TENANT_A, "person")
        # Seed VERSION#1 directly (installer-style write that never touched the draft).
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT_A}",
                "SK": "VIEW#person#VERSION#1",
                "row_kind": "VERSION",
                "entity_type_id": "person",
                "version": 1,
                "created_by": "seeder",
            }
        )

        published = repo.publish_transaction(
            _TENANT_A,
            "person",
            version_row=_version_row(version=1, draft=draft),  # stale computation
            active_row=_active_row(version=1, definition=draft["definition"]),
            expected_draft_revision=1,
        )

        assert published == 2
        assert repo.get_version(_TENANT_A, "person", 2) is not None
        assert int(repo.get_active(_TENANT_A, "person")["version"]) == 2
        assert repo.get_draft(_TENANT_A, "person") is None
        # The seeded row is untouched (versions are immutable).
        assert repo.get_version(_TENANT_A, "person", 1)["created_by"] == "seeder"

    def test_second_collision_is_typed_008_and_writes_nothing(self, repo, monkeypatch):
        """The recompute retries ONCE; a second collision is ENTITYVIEW-008."""
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        draft = repo.get_draft(_TENANT_A, "person")
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT_A}",
                "SK": "VIEW#person#VERSION#1",
                "row_kind": "VERSION",
                "entity_type_id": "person",
                "version": 1,
            }
        )
        # Force the recompute to land on the SAME colliding version (a racing
        # publisher winning the recomputed slot too).
        monkeypatch.setattr(repo, "list_versions", lambda *a, **k: [])

        with pytest.raises(PublishVersionConflictError) as exc_info:
            repo.publish_transaction(
                _TENANT_A,
                "person",
                version_row=_version_row(version=1, draft=draft),
                active_row=_active_row(version=1, definition=draft["definition"]),
                expected_draft_revision=1,
            )

        assert exc_info.value.error_code == "ENTITYVIEW-008"
        # Retry-safe: the transaction never committed — draft intact, no ACTIVE.
        assert repo.get_draft(_TENANT_A, "person") is not None
        assert repo.get_active(_TENANT_A, "person") is None

    def test_transaction_conflict_reasons_map_to_typed_008_not_500(self, repo, monkeypatch):
        """In-flight contention losers cancel with ``TransactionConflict``
        reason codes (no condition failed) — repeated conflict is the typed
        retryable ENTITYVIEW-008, never an unmapped ClientError → 500."""
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        draft = repo.get_draft(_TENANT_A, "person")

        import infra.views_repository as _repo_mod

        # The module's cached low-level client — the same instance
        # _transact_publish resolves, so its exceptions class catches ours.
        client = _repo_mod._client()
        conflict = client.exceptions.TransactionCanceledException(
            {
                "Error": {
                    "Code": "TransactionCanceledException",
                    "Message": "Transaction cancelled, please refer cancellation reasons",
                },
                "CancellationReasons": [
                    {"Code": "TransactionConflict"},
                    {"Code": "TransactionConflict"},
                    {"Code": "TransactionConflict"},
                ],
            },
            "TransactWriteItems",
        )

        def _always_conflict(*_args, **_kwargs):
            raise conflict

        monkeypatch.setattr(client, "transact_write_items", _always_conflict)

        with pytest.raises(PublishVersionConflictError) as exc_info:
            repo.publish_transaction(
                _TENANT_A,
                "person",
                version_row=_version_row(version=1, draft=draft),
                active_row=_active_row(version=1, definition=draft["definition"]),
                expected_draft_revision=1,
            )

        assert exc_info.value.error_code == "ENTITYVIEW-008"


class TestVersionReads:
    def test_get_version_none_when_absent(self, repo):
        assert repo.get_version(_TENANT_A, "person", 1) is None

    def test_list_versions_scoped_to_one_entity_type(self, repo):
        _publish(repo, "person")
        repo.put_draft(_TENANT_A, "person", _row(revision=1), expected_revision=None)
        _publish(repo, "person")
        _publish(repo, "location")

        versions = repo.list_versions(_TENANT_A, "person")

        assert sorted(int(v["version"]) for v in versions) == [1, 2]
        assert all(v["entity_type_id"] == "person" for v in versions)

    def test_list_versions_is_tenant_scoped(self, repo):
        _publish(repo, "person", tenant=_TENANT_A)

        assert repo.list_versions(_TENANT_B, "person") == []


class TestArchiveActive:
    def test_archive_returns_removed_row_and_type_re_resolves_to_none(self, repo):
        _publish(repo, "person")

        removed = repo.archive_active(_TENANT_A, "person")

        assert int(removed["version"]) == 1
        assert repo.get_active(_TENANT_A, "person") is None  # re-resolve semantics
        # History survives archive — rollback re-promotes from it.
        assert repo.get_version(_TENANT_A, "person", 1) is not None

    def test_archive_with_no_active_is_typed_006(self, repo):
        with pytest.raises(ViewNotFoundError) as exc_info:
            repo.archive_active(_TENANT_A, "person")

        assert exc_info.value.error_code == "ENTITYVIEW-006"

    def test_archive_is_tenant_scoped(self, repo):
        _publish(repo, "person", tenant=_TENANT_A)

        with pytest.raises(ViewNotFoundError):
            repo.archive_active(_TENANT_B, "person")
        assert repo.get_active(_TENANT_A, "person") is not None


class TestPutActive:
    def test_rollback_write_overwrites_the_pointer(self, repo):
        _publish(repo, "person")
        repo.put_draft(_TENANT_A, "person", _row(revision=1), expected_revision=None)
        _publish(repo, "person")
        target = repo.get_version(_TENANT_A, "person", 1)

        repo.put_active(
            _TENANT_A,
            "person",
            _active_row(version=1, definition=target["definition"]),
        )

        active = repo.get_active(_TENANT_A, "person")
        assert int(active["version"]) == 1
        assert active["definition"] == target["definition"]
        # No new VERSION row was minted by the re-promote.
        assert sorted(int(v["version"]) for v in repo.list_versions(_TENANT_A, "person")) == [1, 2]


class TestListRowKindFilter:
    """VERSION/FLAGS/WIZARD rows are excluded server-side, not client-side."""

    def _seed_internal_rows(self, count: int = 8) -> None:
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        for n in range(1, count + 1):
            table.put_item(
                Item={
                    "PK": f"TENANT#{_TENANT_A}",
                    "SK": f"VIEW#person#VERSION#{n}",
                    "row_kind": "VERSION",
                    "entity_type_id": "person",
                    "version": n,
                }
            )
        table.put_item(
            Item={
                "PK": f"TENANT#{_TENANT_A}",
                "SK": "VIEW#person#FLAGS",
                "row_kind": "FLAGS",
                "entity_type_id": "person",
            }
        )
        table.put_item(
            Item={
                "PK": f"TENANT#{_TENANT_A}",
                "SK": "VIEW#person#WIZARD",
                "row_kind": "WIZARD",
                "entity_type_id": "person",
            }
        )

    def test_internal_row_kinds_never_surface(self, repo):
        repo.put_draft(_TENANT_A, "person", _row(), expected_revision=None)
        self._seed_internal_rows()

        items, _ = repo.list_views_for_tenant(_TENANT_A)

        assert [i["SK"] for i in items] == ["VIEW#person#DRAFT"]

    def test_cursor_walk_reaches_every_listed_row_despite_thin_pages(self, repo):
        """DynamoDB filters AFTER Limit — a page may thin, but the cursor
        passes through so walking pages yields every DRAFT/ACTIVE row."""
        for slug in ("alpha", "beta", "gamma"):
            repo.put_draft(_TENANT_A, slug, _row(slug), expected_revision=None)
        self._seed_internal_rows()  # VERSION#1..8 sort between the drafts

        seen: list[str] = []
        cursor = None
        pages = 0
        while True:
            items, cursor = repo.list_views_for_tenant(_TENANT_A, limit=2, cursor=cursor)
            seen.extend(i["SK"] for i in items)
            pages += 1
            assert pages < 20, "cursor walk did not terminate"
            if cursor is None:
                break

        assert sorted(seen) == [
            "VIEW#alpha#DRAFT",
            "VIEW#beta#DRAFT",
            "VIEW#gamma#DRAFT",
        ]
        assert all("VERSION" not in sk and "FLAGS" not in sk and "WIZARD" not in sk for sk in seen)
