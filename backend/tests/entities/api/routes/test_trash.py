"""Trash, restore, purge and merge redirects on moto."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.activity import make_test_ctx
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-1"


@pytest.fixture()
def repo(monkeypatch):
    import api.handler  # noqa: F401
    from infra import entity_writes, identity_repository, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(identity_repository, "_resource", None)
        monkeypatch.setattr(identity_repository, "_dynamodb_client", None)
        tables = create_entity_tables(monkeypatch)
        r = repositories.EntityRepository()
        r.tables = tables
        yield r


def _make(repo, entity_id, type_="person"):
    repo.create(
        {"tenant_id": T, "entity_id": entity_id, "name": entity_id, "entity_type_id": type_},
        ctx=make_test_ctx(),
    )


def _link(repo, source, target):
    from domain.relationship_identity import relationship_id_for

    rid = relationship_id_for(
        tenant_id=T, relationship_type="knows", source_id=source, target_id=target, metadata={}
    )
    repo.create_relationship(
        T,
        relationship_id=rid,
        relationship_type="knows",
        source_id=source,
        source_type="person",
        target_id=target,
        target_type="person",
        metadata={},
        ctx=make_test_ctx(),
    )
    return rid


class TestTrash:
    def test_delete_fixes_purge_at_and_lists_in_trash(self, repo):
        _make(repo, "e1")
        after = repo.soft_delete(T, "e1", ctx=make_test_ctx(), retention_days=3)
        assert after["status"] == "deleted"
        deleted = datetime.fromisoformat(after["deleted_at"].replace("Z", "+00:00"))
        purge = datetime.fromisoformat(after["purge_at"].replace("Z", "+00:00"))
        assert purge - deleted == timedelta(days=3)
        assert repo.list_trash(T, limit=10) == [f"{after['purge_at']}#e1"]
        assert T in repo.trash_tenants()
        assert repo.count_trash(T, until="~") == (1, f"{after['purge_at']}#e1")

    def test_restore_brings_it_back_and_leaves_trash(self, repo):
        from domain.write_errors import EntityWriteError

        _make(repo, "e1")
        with pytest.raises(EntityWriteError) as exc:
            repo.restore(T, "e1", ctx=make_test_ctx())
        assert exc.value.code == "NOT_IN_TRASH"
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        after = repo.restore(T, "e1", ctx=make_test_ctx())
        assert after["status"] == "active" and "purge_at" not in after
        assert repo.list_trash(T, limit=10) == []
        core = next(
            r for r in partition(repo.tables.data, ek.entity_pk(T, "e1")) if r["SK"] == "CORE"
        )
        assert "TRASH_PK" not in core
        kinds = [
            r["kind"] for r in partition(repo.tables.data, ek.entity_pk(T, "e1")) if r.get("kind")
        ]
        assert "entity.restored" in kinds

    def test_a_purging_entity_cannot_be_restored(self, repo):
        from domain.write_errors import EntityWriteError
        from infra.identity_repository import IdentityRepository

        _make(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        job = IdentityRepository().purge_job_item(
            T, "e1", reason="permanent_delete", requested_by={"type": "user"}
        )
        assert repo.claim_purge(T, "e1", ctx=make_test_ctx(), job=job, from_trash=True) is True
        assert repo.claim_purge(T, "e1", ctx=make_test_ctx(), job=job, from_trash=True) is False
        with pytest.raises(EntityWriteError) as exc:
            repo.restore(T, "e1", ctx=make_test_ctx())
        assert exc.value.code == "ENTITY_PURGING"

    def test_only_trash_entries_can_be_claimed_from_trash(self, repo):
        from infra.identity_repository import IdentityRepository

        _make(repo, "e1")
        job = IdentityRepository().purge_job_item(
            T, "e1", reason="permanent_delete", requested_by={"type": "user"}
        )
        assert repo.claim_purge(T, "e1", ctx=make_test_ctx(), job=job, from_trash=True) is False


class TestPurge:
    def test_the_saga_removes_the_partition_and_core_last(self, repo, monkeypatch):
        from infra.identity_repository import IdentityRepository
        from workers.erasure import handler, purge_jobs

        for name in ("e1", "e2"):
            _make(repo, name)
        _link(repo, "e1", "e2")
        repo.soft_delete(T, "e1", ctx=make_test_ctx(), retention_days=1)

        published = []
        monkeypatch.setattr(handler, "publish_event", published.append)
        monkeypatch.setattr(handler, "_entities", repo)
        monkeypatch.setattr(handler, "_identity", IdentityRepository())
        monkeypatch.setattr(purge_jobs, "_entities", repo)
        monkeypatch.setattr(purge_jobs, "_identity", IdentityRepository())
        monkeypatch.setattr(handler.clients, "delete_faces", lambda *a, **k: 0)
        # Every projection is already gone: the verifier (inside the VPC) answers "nothing".
        monkeypatch.setattr(handler.clients, "projections_pending", lambda *a, **k: [])
        monkeypatch.setattr(handler.clients, "delete_prefix", lambda *a, **k: 0, raising=False)
        for name in dir(handler.clients):
            if name.startswith(("delete_", "redact_")) and callable(getattr(handler.clients, name)):
                monkeypatch.setattr(handler.clients, name, lambda *a, **k: 0)

        # not due yet
        assert purge_jobs.sweep(now=datetime.now(UTC))["claimed"] == 0
        counts = purge_jobs.sweep(now=datetime.now(UTC) + timedelta(days=2))
        assert counts["claimed"] == 1 and counts["oldest_overdue_seconds"] > 0

        jobs = purge_jobs.resume(handler.purge_identity, remaining_ms=lambda: 10**9)
        assert jobs == {"started": 1, "completed": 1, "failed": 0}
        assert partition(repo.tables.data, ek.entity_pk(T, "e1")) == []
        # the survivor kept no copy of the link and recorded an id-only removal
        e2 = partition(repo.tables.data, ek.entity_pk(T, "e2"))
        assert not any(r["SK"].startswith("REL#") for r in e2)
        assert any(r.get("kind") == "relationship.removed" for r in e2)
        assert [e.detail_type for e in published] == [
            "EntityPurging",
            "EntityDeleted",
            "EntityPurged",
        ]
        record = IdentityRepository().get_erasure_record(T, "e1")
        assert record["status"] == "completed" and record["reason"] == "trash_expired"
        assert "JOB_PK" not in record
        assert IdentityRepository().due_purge_jobs() == []


def _all_pages(repo, entity_id, **filters):
    """Every row of an entity's relationships, following the cursor to the end."""
    rows, cursor = repo.page_relationships_with_merged(T, entity_id, **filters)
    while cursor:
        page, cursor = repo.page_relationships_with_merged(T, entity_id, cursor=cursor, **filters)
        rows.extend(page)
    return rows


class TestMergeRedirects:
    def test_a_survivor_reads_its_losers_links_once_with_resolved_ends(self, repo):
        for name in ("a", "b", "c"):
            _make(repo, name)
        _link(repo, "b", "c")  # the loser's link
        _link(repo, "a", "c")  # the same link on the survivor
        repo.merge_into(T, "b", "a", {}, ctx=make_test_ctx())
        assert repo.merged_losers(T, "a") == ["b"]
        assert repo.resolve_survivor(T, "b") == "a"
        rows = _all_pages(repo, "a")
        assert [(r["source_id"], r["target_id"]) for r in rows] == [("a", "c")]

    def test_a_direction_filter_keeps_one_side_of_the_survivor_and_its_losers(self, repo):
        for name in ("a", "b", "c", "d"):
            _make(repo, name)
        _link(repo, "b", "c")  # the loser's outgoing link
        _link(repo, "d", "b")  # an incoming link on the loser
        repo.merge_into(T, "b", "a", {}, ctx=make_test_ctx())

        outgoing = _all_pages(repo, "a", directions=frozenset({"outgoing", "self"}))
        incoming = _all_pages(repo, "a", directions=frozenset({"incoming", "self"}))

        assert [(r["source_id"], r["target_id"]) for r in outgoing] == [("a", "c")]
        assert [(r["source_id"], r["target_id"]) for r in incoming] == [("d", "a")]

    def test_counterparts_resolve_in_one_batch_and_only_a_merged_one_walks(self, repo):
        """A hub entity's list read one GetItem per counterpart and answered 504."""
        names = ["hub", "m", "s", *(f"p{i}" for i in range(12))]
        for name in names:
            _make(repo, name)
        for i in range(12):
            _link(repo, f"p{i}", "hub")
        _link(repo, "m", "hub")
        repo.merge_into(T, "m", "s", {}, ctx=make_test_ctx())  # a counterpart merged elsewhere

        real_get = repo.get
        walked: list[str] = []

        def counting_get(tenant_id, entity_id, **kwargs):
            walked.append(entity_id)
            return real_get(tenant_id, entity_id, **kwargs)

        with patch.object(repo, "get", side_effect=counting_get):
            rows = _all_pages(repo, "hub")

        assert sorted(r["source_id"] for r in rows) == sorted(["s", *(f"p{i}" for i in range(12))])
        assert walked == ["m", "s"]


#: The organisation entity that timed out on a test deployment held 1,718 links.
_HUB_DEGREE = 1718


def _hub(repo):
    """An organisation linked from 1,718 assets plus two people, one link merged in.

    The asset links are written straight to the table (both copies, as
    ``create_relationship`` writes them): 1,718 transactional writes are minutes on
    moto, and the read path is what is under test. Each carries ~1 KB of metadata, as a
    pipeline's link does, so the hub's partition spans more than one DynamoDB page.
    """
    from domain.relationship_identity import relationship_id_for
    from infra.repositories import EntityRepository

    for name in ("org", "alice", "bob", "org-dup"):
        _make(repo, name, "organization" if name.startswith("org") else "person")
    with repo.tables.data.batch_writer() as batch:
        for i in range(_HUB_DEGREE):
            link = {
                "tenant_id": T,
                "relationship_id": relationship_id_for(
                    tenant_id=T,
                    relationship_type="mentions",
                    source_id=f"asset-{i:04d}",
                    target_id="org",
                    metadata={},
                ),
                "relationship_type": "mentions",
                "source_id": f"asset-{i:04d}",
                "source_type": "asset",
                "target_id": "org",
                "target_type": "organization",
                "metadata": {"evidence": "x" * 1000},
            }
            for row in EntityRepository._direction_rows(link):
                batch.put_item(Item=row)
    _link(repo, "alice", "org-dup")  # reaches the hub through the merge below
    repo.merge_into(T, "org-dup", "org", {}, ctx=make_test_ctx())
    rid = relationship_id_for(
        tenant_id=T,
        relationship_type="affiliated-with",
        source_id="bob",
        target_id="org",
        metadata={},
    )
    repo.create_relationship(
        T,
        relationship_id=rid,
        relationship_type="affiliated-with",
        source_id="bob",
        source_type="person",
        target_id="org",
        target_type="organization",
        metadata={},
        ctx=make_test_ctx(),
    )


class TestHighDegreeRelationships:
    """``GET /entities/{id}/relationships`` of a 1,718-link entity answered 504 every time.

    Every call loaded the whole partition, resolved and decorated every row, and
    ignored ``pageSize``. A page now costs the same whatever the degree.
    """

    @pytest.fixture(autouse=True)
    def hub(self, repo):
        _hub(repo)

    @pytest.fixture()
    def counted(self, repo, monkeypatch):
        from infra import repositories

        real = repositories._table
        calls: list[dict] = []

        class Counting:
            def __init__(self, table):
                self._table = table

            def __getattr__(self, name):
                return getattr(self._table, name)

            def query(self, **kwargs):
                calls.append(kwargs)
                return self._table.query(**kwargs)

        monkeypatch.setattr(repositories, "_table", lambda: Counting(real()))
        return calls

    def test_walking_every_page_returns_every_link_once(self, repo, counted):
        seen: list[str] = []
        pages = 0
        rows, cursor = repo.page_relationships_with_merged(T, "org", page_size=500)
        while True:
            pages += 1
            assert len(rows) <= 500
            seen.extend(r["relationship_id"] for r in rows)
            if not cursor:
                break
            rows, cursor = repo.page_relationships_with_merged(
                T, "org", page_size=500, cursor=cursor
            )
        # 1,718 asset links, bob's, and alice's through the merged org-dup.
        assert len(seen) == len(set(seen)) == _HUB_DEGREE + 2
        assert pages == 4

    def test_one_page_reads_a_bounded_number_of_query_pages(self, repo, counted):
        from infra.repositories import _RELATIONSHIP_PAGE_QUERIES

        counted.clear()
        rows, cursor = repo.page_relationships_with_merged(T, "org", page_size=100)
        relationship_queries = [c for c in counted if "Limit" in c]
        assert len(rows) == 100 and cursor
        assert relationship_queries and all(c["Limit"] <= 100 for c in relationship_queries)
        assert len(relationship_queries) <= _RELATIONSHIP_PAGE_QUERIES

    def test_a_counterpart_and_type_filter_answers_without_returning_the_rest(self, repo, counted):
        """materialize-entity-graph asks "is bob already affiliated with org?"."""
        from infra.repositories import _RELATIONSHIP_PAGE_QUERIES

        counted.clear()
        rows = _all_pages(repo, "org", relationship_type="affiliated-with", counterpart_id="bob")
        assert [(r["source_id"], r["target_id"]) for r in rows] == [("bob", "org")]
        # Two partitions (org and the merged org-dup), each within the page budget.
        relationship_queries = [c for c in counted if "FilterExpression" in c]
        assert len(relationship_queries) <= 2 * _RELATIONSHIP_PAGE_QUERIES

    def test_a_counterpart_merged_into_the_hub_side_is_found_by_its_survivor(self, repo):
        rows = _all_pages(repo, "org", counterpart_id="alice")
        assert [(r["source_id"], r["target_id"]) for r in rows] == [("alice", "org")]

    def test_a_filtered_page_stops_at_the_query_budget_and_resumes(self, repo, monkeypatch):
        from infra import repositories

        monkeypatch.setattr(repositories, "_RELATIONSHIP_PAGE_QUERIES", 1)
        rows, cursor = repo.page_relationships_with_merged(
            T, "org", relationship_type="affiliated-with"
        )
        assert cursor, "one 1 MB page cannot cover the hub, so the page must hand back a cursor"
        found = list(rows)
        while cursor:
            rows, cursor = repo.page_relationships_with_merged(
                T, "org", relationship_type="affiliated-with", cursor=cursor
            )
            found.extend(rows)
        assert [(r["source_id"], r["target_id"]) for r in found] == [("bob", "org")]

    def test_a_cursor_cannot_address_another_partition(self, repo):
        import base64
        import json as _json

        forged = base64.urlsafe_b64encode(
            _json.dumps({"p": 0, "sk": "REL#", "PK": "TENANT#other#ENTITY#x"}).encode()
        ).decode()
        rows, _ = repo.page_relationships_with_merged(T, "alice", cursor=forged)
        assert all("alice" in (r["source_id"], r["target_id"]) for r in rows)

    def test_a_merge_lifts_a_keep_separate_decision(self, repo):
        from infra.identity_repository import IdentityRepository

        for name in ("a", "b"):
            _make(repo, name)
        IdentityRepository().put_match_exclusion(
            T,
            entity_a="a",
            entity_b="b",
            scope="tenant",
            expires_at="9999",
            decided_by={"kind": "user"},
            ctx=make_test_ctx(),
        )
        repo.merge_into(T, "b", "a", {}, ctx=make_test_ctx())
        for pk in (ek.entity_pk(T, "a"), ek.entity_pk(T, "b")):
            assert not any(
                r["SK"].startswith("MATCH-EXCLUSION#") for r in partition(repo.tables.data, pk)
            )


class TestRoutes:
    def _call(self, method, path, body=None, *, granted=("entities:restore", "entities:purge")):
        from api.handler import handler

        ctx = MagicMock(tenant_id=T, user_id="u-1", principal_type="user", principal_id="u-1")
        event = {
            "httpMethod": method,
            "path": path,
            "headers": {"content-type": "application/json"},
            "pathParameters": None,
            "queryStringParameters": None,
            "requestContext": {
                "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u-1"}},
                "requestId": "r",
            },
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
        }
        with patch("routes.trash.get_current_context", return_value=ctx):
            response = handler(event, MagicMock())
        payload = json.loads(response["body"])
        return response["statusCode"], payload.get("data") or payload.get("error")

    def test_list_restore_and_type_check(self, repo):
        from routes import trash

        _make(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        trash._repository = repo
        status, data = self._call("GET", "/entities/trash")
        assert status == 200 and [i["entityId"] for i in data["items"]] == ["e1"]
        assert data["items"][0]["purgeAt"]

        with patch.object(trash, "_type_available", return_value=False):
            status, error = self._call("POST", "/entities/e1/restore")
        assert (status, error["code"]) == (409, "ENTITY_TYPE_UNAVAILABLE")
        with (
            patch.object(trash, "_type_available", return_value=True),
            patch.object(trash, "_repair_graph_links"),
        ):
            status, data = self._call("POST", "/entities/e1/restore")
        assert status == 200 and data["status"] == "active"

    def test_empty_trash_preview_and_changed_trash(self, repo):
        from routes import trash

        trash._repository = repo
        for name in ("e1", "e2"):
            _make(repo, name)
            repo.soft_delete(T, name, ctx=make_test_ctx())
        status, preview = self._call("POST", "/entities/trash/empty/preview")
        assert status == 200 and preview["count"] == 2 and preview["token"]

        repo.restore(T, "e2", ctx=make_test_ctx())
        status, error = self._call("POST", "/entities/trash/empty", {"token": preview["token"]})
        assert (status, error["code"]) == (409, "TRASH_CHANGED")

        _, preview = self._call("POST", "/entities/trash/empty/preview")
        with patch.object(trash, "_start_worker", return_value=True) as start:
            status, data = self._call("POST", "/entities/trash/empty", {"token": preview["token"]})
        assert status == 202 and data["count"] == 1
        assert start.call_args.args[0]["action"] == "empty-trash"

        status, _ = self._call("POST", "/entities/trash/empty", {"token": preview["token"] + "x"})
        assert status == 400

    def test_empty_trash_preview_is_as_of_now_not_a_purge_date(self, repo):
        """The confirmation names the snapshot time. The furthest purge date is a month
        ahead and read as one ("as of next month") on a test deployment."""
        from datetime import UTC, datetime

        from routes import trash

        trash._repository = repo
        _make(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        before = datetime.now(UTC)
        status, preview = self._call("POST", "/entities/trash/empty/preview")
        assert status == 200
        as_of = datetime.fromisoformat(preview["asOf"].replace("Z", "+00:00"))
        assert abs((as_of - before).total_seconds()) < 60
        assert "cutoff" not in preview
        assert "#" not in preview["latestPurgeAt"]
        assert datetime.fromisoformat(preview["latestPurgeAt"]) > as_of
        assert preview["expiresAt"] > 0

    def test_empty_trash_preview_latest_purge_is_null_when_trash_is_empty(self, repo):
        from routes import trash

        trash._repository = repo
        status, preview = self._call("POST", "/entities/trash/empty/preview")
        assert status == 200
        assert (preview["count"], preview["token"], preview["latestPurgeAt"]) == (0, None, None)

    def test_empty_trash_preview_reports_the_latest_purge_time(self, repo):
        from routes import trash

        trash._repository = repo
        for name in ("e1", "e2"):
            _make(repo, name)
            repo.soft_delete(T, name, ctx=make_test_ctx())
        _, preview = self._call("POST", "/entities/trash/empty/preview")
        _, last = repo.count_trash(T, until="~")
        assert preview["latestPurgeAt"] == last.split("#", 1)[0]

    def test_permanent_delete_claims_and_is_idempotent(self, repo):
        from infra.identity_repository import IdentityRepository
        from routes import trash

        trash._repository = repo
        trash._identity = IdentityRepository()
        _make(repo, "e1")
        with patch.object(trash, "_start_worker", return_value=True):
            status, error = self._call("POST", "/entities/e1/purge")
            assert (status, error["code"]) == (409, "NOT_IN_TRASH")
            repo.soft_delete(T, "e1", ctx=make_test_ctx())
            status, job = self._call("POST", "/entities/e1/purge")
            assert status == 202 and job["reason"] == "permanent_delete"
            status, again = self._call("POST", "/entities/e1/purge")
            assert status == 202 and again["startedAt"] == job["startedAt"]
        status, job = self._call("GET", "/entities/e1/purge")
        assert status == 200 and job["status"] == "in_progress"

    def test_erasure_needs_the_name_and_works_from_any_state(self, repo):
        from infra.identity_repository import IdentityRepository
        from routes import trash

        trash._repository = repo
        trash._identity = IdentityRepository()
        _make(repo, "e1")  # live, not in Trash
        with patch.object(trash, "_start_worker", return_value=True) as start:
            assert self._call("POST", "/entities/e1/erase", {"confirmName": "nope"})[0] == 400
            status, job = self._call("POST", "/entities/e1/erase", {"confirmName": "e1"})
            assert status == 202 and job["reason"] == "erasure"
            assert start.call_args.args[0] == {
                "action": "purge-run",
                "tenantId": T,
                "entityId": "e1",
            }
            # repeat: same job, no name needed
            status, again = self._call("POST", "/entities/e1/erase")
            assert status == 202 and again["startedAt"] == job["startedAt"]
        core = next(
            r for r in partition(repo.tables.data, ek.entity_pk(T, "e1")) if r["SK"] == "CORE"
        )
        assert core["status"] == "purging"
