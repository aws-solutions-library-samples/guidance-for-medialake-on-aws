"""Collections workers — cleanup, purge sweep, index projection, rule evaluator.

The behaviour worth pinning:

* Cleanup is **purge-driven**: a trash event must NOT touch membership (that is
  decision 9.2 — trash is reversible, so the read path hides it instead).
* The index worker projects only core rows and flattens the core-row sharing maps
  into a queryable ``sharedWith`` array.
* The evaluator compiles rules to OpenSearch queries, and an uncompilable rule
  matches nothing rather than everything.

Every worker's module is literally named ``handler``, so they are loaded here from
an explicit path under a unique module name — importing them as ``handler`` makes
whichever landed in ``sys.modules`` first win, which silently tests the wrong
worker.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

_WORKERS = Path(__file__).resolve().parents[2] / "src" / "collections" / "workers"

TABLE = "test-collections-workers"
TENANT = "tenant-1"
OWNER = "user-owner"


def _load_worker(name: str) -> ModuleType:
    """Load ``workers/{name}/handler.py`` under a unique module name."""
    path = _WORKERS / name / "handler.py"
    module_name = f"_collections_worker_{name}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _create_table(dynamodb):
    return dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI4SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def seeded(monkeypatch):
    """A table with one collection containing two assets."""
    monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)

        from domain.models import Collection, CollectionItem, get_current_timestamp
        from infra.repositories import CollectionsRepository

        repo = CollectionsRepository(TABLE, TENANT)
        now = get_current_timestamp()
        repo.create_collection(
            Collection(
                tenant_id=TENANT,
                collection_id="coll-1",
                name="C1",
                owner_id=OWNER,
                created_at=now,
                created_by=OWNER,
                updated_at=now,
                updated_by=OWNER,
            )
        )
        for asset_id in ("a-1", "a-2"):
            repo.add_item(
                CollectionItem(
                    tenant_id=TENANT,
                    collection_id="coll-1",
                    ref={"kind": "asset", "assetId": asset_id},
                    ref_key=f"ASSET#{asset_id}",
                    added_at=now,
                    added_by=OWNER,
                )
            )
        # A segment of a-1 too: one asset, two rows in one collection.
        repo.add_item(
            CollectionItem(
                tenant_id=TENANT,
                collection_id="coll-1",
                ref={
                    "kind": "asset_segment",
                    "assetId": "a-1",
                    "extent": {
                        "kind": "time_range",
                        "timeRange": {
                            "start_time": {"value": 1, "rate": 1},
                            "duration": {"value": 1, "rate": 1},
                        },
                    },
                },
                ref_key="ASEG#a-1#T#0000000001000000#0000000002000000",
                added_at=now,
                added_by=OWNER,
            )
        )
        repo.adjust_counts("coll-1", asset_delta=3)
        yield repo


# --- asset cleanup ---------------------------------------------------------


def _event(detail_type, detail):
    return {"detail-type": detail_type, "detail": detail}


class TestAssetCleanup:
    @pytest.fixture
    def cleanup(self, seeded):
        return _load_worker("asset_cleanup"), seeded

    def test_purge_removes_membership(self, cleanup):
        worker, repo = cleanup
        result = worker.handler(
            _event("AssetPermanentlyDeleted", {"tenant_id": TENANT, "asset_id": "a-1"}),
            MagicMock(),
        )
        assert result["status"] == "ok"
        # Both of a-1's rows (the whole asset and its segment) go; the count drops by 2 once.
        assert result["removed"] == 2
        assert repo.list_all_item_keys("coll-1") == {"ASSET#a-2"}
        assert repo.get_collection("coll-1").asset_count == 1

    def test_trash_is_a_noop(self, cleanup):
        """Decision 9.2 — trash is reversible, so membership is preserved."""
        worker, repo = cleanup
        result = worker.handler(
            _event("AssetSoftDeletedToTrash", {"tenant_id": TENANT, "asset_id": "a-1"}),
            MagicMock(),
        )
        assert result["status"] == "skipped"
        assert repo.list_all_item_keys("coll-1") == {
            "ASSET#a-1",
            "ASSET#a-2",
            "ASEG#a-1#T#0000000001000000#0000000002000000",
        }

    def test_restore_is_a_noop(self, cleanup):
        worker, repo = cleanup
        result = worker.handler(
            _event("AssetRestoredFromTrash", {"tenant_id": TENANT, "asset_id": "a-1"}),
            MagicMock(),
        )
        assert result["status"] == "skipped"
        assert repo.list_all_item_keys("coll-1") == {
            "ASSET#a-1",
            "ASSET#a-2",
            "ASEG#a-1#T#0000000001000000#0000000002000000",
        }

    def test_connector_object_deleted_removes_membership(self, cleanup):
        worker, repo = cleanup
        result = worker.handler(
            _event("ObjectDeleted", {"tenant_id": TENANT, "inventory_id": "a-2"}),
            MagicMock(),
        )
        assert result["removed"] == 1
        assert repo.list_all_item_keys("coll-1") == {
            "ASSET#a-1",
            "ASEG#a-1#T#0000000001000000#0000000002000000",
        }

    def test_camel_case_detail_accepted(self, cleanup):
        worker, _ = cleanup
        result = worker.handler(
            _event("AssetPermanentlyDeleted", {"tenantId": TENANT, "assetId": "a-1"}),
            MagicMock(),
        )
        assert result["removed"] == 2

    def test_malformed_event_is_reported_not_retried(self, cleanup):
        worker, _ = cleanup
        result = worker.handler(_event("AssetPermanentlyDeleted", {"asset_id": "a-1"}), MagicMock())
        assert result["status"] == "invalid"

    def test_unknown_detail_type_ignored(self, cleanup):
        worker, _ = cleanup
        assert worker.handler(_event("SomethingElse", {}), MagicMock())["status"] == "ignored"

    def test_asset_in_no_collection_is_harmless(self, cleanup):
        worker, _ = cleanup
        result = worker.handler(
            _event("AssetPermanentlyDeleted", {"tenant_id": TENANT, "asset_id": "ghost"}),
            MagicMock(),
        )
        assert result["removed"] == 0

    def test_counts_decrement(self, cleanup):
        worker, repo = cleanup
        worker.handler(
            _event("AssetPermanentlyDeleted", {"tenant_id": TENANT, "asset_id": "a-1"}),
            MagicMock(),
        )
        assert repo.get_collection("coll-1").asset_count == 1

    def test_asset_removed_from_every_collection(self, cleanup):
        """GSI4 fan-out: one purge clears membership everywhere."""
        worker, repo = cleanup
        from domain.models import Collection, CollectionItem, get_current_timestamp

        now = get_current_timestamp()
        repo.create_collection(
            Collection(
                tenant_id=TENANT,
                collection_id="coll-2",
                name="C2",
                owner_id=OWNER,
                created_at=now,
                created_by=OWNER,
                updated_at=now,
                updated_by=OWNER,
            )
        )
        repo.add_item(
            CollectionItem(
                tenant_id=TENANT,
                collection_id="coll-2",
                ref={"kind": "asset", "assetId": "a-1"},
                ref_key="ASSET#a-1",
                added_at=now,
            )
        )
        result = worker.handler(
            _event("AssetPermanentlyDeleted", {"tenant_id": TENANT, "asset_id": "a-1"}),
            MagicMock(),
        )
        assert result["removed"] == 3


# --- index worker ----------------------------------------------------------


class TestStreamImageDecoding:
    """Every DynamoDB attribute type must decode to a plain value.

    An unhandled envelope fell through to the generic-mapping branch and was
    indexed as a nested object like ``{"NS": ["1"]}`` instead of its value —
    a silently wrong search document rather than a visible failure.
    """

    @pytest.fixture
    def plain(self, monkeypatch):
        monkeypatch.setenv("OPENSEARCH_COLLECTION_INDEX", "collections-0001")
        fake_module = MagicMock()
        fake_module.get_client = lambda *a, **k: MagicMock()
        monkeypatch.setitem(sys.modules, "opensearch_client", fake_module)
        return _load_worker("index_collections")._plain

    def test_string_and_number(self, plain):
        assert plain({"S": "hello"}) == "hello"
        assert plain({"N": "42"}) == 42
        assert plain({"N": "1.5"}) == 1.5

    def test_bool_and_null(self, plain):
        assert plain({"BOOL": True}) is True
        assert plain({"NULL": True}) is None

    def test_list_and_map_recurse(self, plain):
        assert plain({"L": [{"S": "a"}, {"N": "2"}]}) == ["a", 2]
        assert plain({"M": {"k": {"S": "v"}}}) == {"k": "v"}

    def test_string_set(self, plain):
        assert sorted(plain({"SS": ["b", "a"]})) == ["a", "b"]

    def test_number_set_decodes_to_numbers(self, plain):
        """Previously produced {"NS": [...]} — a wrong document."""
        assert sorted(plain({"NS": ["2", "1"]})) == [1, 2]

    def test_binary_and_binary_set(self, plain):
        assert plain({"B": b"raw"}) == b"raw"
        assert plain({"BS": [b"x"]}) == [b"x"]

    def test_nested_number_set_inside_a_map(self, plain):
        assert plain({"M": {"sizes": {"NS": ["3", "4"]}}}) == {"sizes": [3, 4]}

    def test_unknown_envelope_still_indexes(self, plain):
        """Deliberately not raised: that would DLQ the record."""
        assert plain({"XX": "?"}) == {"XX": "?"}


class TestIndexWorker:
    @pytest.fixture
    def worker(self, monkeypatch):
        monkeypatch.setenv("OPENSEARCH_COLLECTION_INDEX", "collections-0001")
        client = MagicMock()
        fake_module = MagicMock()
        fake_module.get_client = lambda *a, **k: client
        monkeypatch.setitem(sys.modules, "opensearch_client", fake_module)
        return _load_worker("index_collections"), client

    def _record(self, event_name, sk="META#CORE", new_image=None, old_image=None):
        dynamodb: dict = {
            "Keys": {"SK": {"S": sk}, "PK": {"S": "TENANT#t#COLLECTION#c"}},
            "SequenceNumber": "1",
        }
        if new_image is not None:
            dynamodb["NewImage"] = new_image
        if old_image is not None:
            dynamodb["OldImage"] = old_image
        return {"eventName": event_name, "dynamodb": dynamodb}

    def _image(self, **overrides):
        image = {
            "tenant_id": {"S": TENANT},
            "collection_id": {"S": "coll-1"},
            "name": {"S": "C1"},
            "asset_count": {"N": "2"},
        }
        image.update(overrides)
        return image

    def test_insert_is_indexed(self, worker):
        index_worker, client = worker
        result = index_worker.handler(
            {"Records": [self._record("INSERT", new_image=self._image())]}, MagicMock()
        )
        assert result["batchItemFailures"] == []
        kwargs = client.index.call_args.kwargs
        assert kwargs["id"] == f"{TENANT}#coll-1"
        assert kwargs["body"]["name"] == "C1"
        assert kwargs["body"]["asset_count"] == 2

    def test_non_core_rows_are_skipped(self, worker):
        index_worker, client = worker
        index_worker.handler(
            {"Records": [self._record("INSERT", sk="ASSET#a-1", new_image=self._image())]},
            MagicMock(),
        )
        client.index.assert_not_called()

    def test_remove_deletes_document(self, worker):
        index_worker, client = worker
        index_worker.handler(
            {"Records": [self._record("REMOVE", old_image=self._image())]}, MagicMock()
        )
        client.delete.assert_called_once()

    def test_sharing_maps_flatten_into_shared_with(self, worker):
        """ "Shared with me" must be queryable without reading every collection."""
        index_worker, client = worker
        image = self._image(
            shared_with_users={"M": {"user-b": {"M": {"permission": {"S": "editor"}}}}},
            shared_with_teams={"M": {"team-x": {"M": {"permission": {"S": "viewer"}}}}},
        )
        index_worker.handler({"Records": [self._record("MODIFY", new_image=image)]}, MagicMock())
        body = client.index.call_args.kwargs["body"]
        shared = {
            (s["principalType"], s["principalId"], s["permission"]) for s in body["sharedWith"]
        }
        assert shared == {("user", "user-b", "editor"), ("team", "team-x", "viewer")}
        # The raw maps must not leak into the index document.
        assert "shared_with_users" not in body

    def test_failure_is_reported_for_retry(self, worker):
        index_worker, client = worker
        client.index.side_effect = RuntimeError("opensearch down")
        result = index_worker.handler(
            {"Records": [self._record("INSERT", new_image=self._image())]}, MagicMock()
        )
        assert result["batchItemFailures"] == [{"itemIdentifier": "1"}]

    def test_missing_document_on_delete_is_tolerated(self, worker):
        index_worker, client = worker
        client.delete.side_effect = RuntimeError("index_not_found_exception 404")
        result = index_worker.handler(
            {"Records": [self._record("REMOVE", old_image=self._image())]}, MagicMock()
        )
        assert result["batchItemFailures"] == []

    def test_document_id_is_tenant_scoped(self, worker):
        """The _id must be tenant-scoped so two tenants cannot collide."""
        index_worker, client = worker
        index_worker.handler(
            {
                "Records": [
                    self._record("INSERT", new_image=self._image(tenant_id={"S": "other-tenant"}))
                ]
            },
            MagicMock(),
        )
        assert client.index.call_args.kwargs["id"] == "other-tenant#coll-1"


# --- purge sweep -----------------------------------------------------------


class TestPurgeSweep:
    @pytest.fixture
    def purge(self, seeded):
        return _load_worker("purge_sweep"), seeded

    def test_expired_collection_is_hard_deleted(self, purge):
        worker, repo = purge
        repo.soft_delete_collection("coll-1", OWNER)
        repo.update_collection("coll-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})
        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())
        assert result["purged"] == 1
        assert repo.find_collection("coll-1") is None

    def test_unexpired_collection_is_kept(self, purge):
        worker, repo = purge
        repo.soft_delete_collection("coll-1", OWNER)
        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())
        assert result["purged"] == 0

    def test_purging_releases_cover_art_so_it_can_be_reclaimed(self, purge, monkeypatch):
        """A purged collection's cover objects must be TAGGED, or they leak forever.

        The Display bucket's lifecycle rule reclaims only objects tagged
        ``medialake-superseded``. Deleting the row that referenced an object without
        tagging it leaves an orphan nothing will ever reclaim — it outlives the
        deployment, and `cdk destroy` cannot remove it either because CloudFormation
        does not own it.

        Found by deploying to a real environment and observing that deleted
        collections left untagged objects in the bucket while deleted ENTITIES did
        not (entities release theirs via ``release_key_art``).
        """
        worker, repo = purge
        tagged: list[tuple[str, str]] = []
        monkeypatch.setattr(
            worker,
            "mark_superseded",
            lambda *, bucket, key: (tagged.append((bucket, key)), True)[1],
        )
        monkeypatch.setenv("DISPLAY_BUCKET", "test-display-bucket")

        repo.update_collection(
            "coll-1",
            {
                "cover_art": {
                    "poster": {
                        "mediaPath": "/media/display/tenant/t1/collection/coll-1/poster/aaa.webp",
                        "objectKey": "tenant/t1/collection/coll-1/poster/aaa.webp",
                    },
                    "banner": {
                        "mediaPath": "/media/display/tenant/t1/collection/coll-1/banner/bbb.webp",
                        "objectKey": "tenant/t1/collection/coll-1/banner/bbb.webp",
                    },
                }
            },
        )
        repo.soft_delete_collection("coll-1", OWNER)
        repo.update_collection("coll-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})

        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())

        assert result["purged"] == 1
        assert result["art_released"] == 2, "every cover slot must be released"
        assert {key for _, key in tagged} == {
            "tenant/t1/collection/coll-1/poster/aaa.webp",
            "tenant/t1/collection/coll-1/banner/bbb.webp",
        }
        assert all(bucket == "test-display-bucket" for bucket, _ in tagged)

    def test_a_soft_deleted_collection_keeps_its_cover_art(self, purge, monkeypatch):
        """Release happens at PURGE, not at soft-delete.

        A soft-deleted collection is recoverable for 30 days, and a recovered
        collection must still have its cover — so tagging at soft-delete would
        schedule art that is about to be needed again.
        """
        worker, repo = purge
        tagged: list[str] = []
        monkeypatch.setattr(
            worker, "mark_superseded", lambda *, bucket, key: (tagged.append(key), True)[1]
        )
        monkeypatch.setenv("DISPLAY_BUCKET", "test-display-bucket")

        repo.update_collection(
            "coll-1",
            {"cover_art": {"poster": {"objectKey": "tenant/t1/collection/coll-1/poster/aaa.webp"}}},
        )
        repo.soft_delete_collection("coll-1", OWNER)  # NOT yet expired

        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())

        assert result["purged"] == 0
        assert tagged == [], "soft delete must not release art"

    def test_a_purge_still_succeeds_when_tagging_fails(self, purge, monkeypatch):
        """Bookkeeping must never block the purge.

        A missed tag costs one lingering object; a failed purge costs the sweep's
        forward progress and retries the whole collection every run.
        """
        worker, repo = purge
        monkeypatch.setattr(worker, "mark_superseded", lambda *, bucket, key: False)
        monkeypatch.setenv("DISPLAY_BUCKET", "test-display-bucket")

        repo.update_collection(
            "coll-1",
            {"cover_art": {"poster": {"objectKey": "tenant/t1/collection/coll-1/poster/aaa.webp"}}},
        )
        repo.soft_delete_collection("coll-1", OWNER)
        repo.update_collection("coll-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})

        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())

        assert result["purged"] == 1
        assert result["art_released"] == 0
        assert repo.find_collection("coll-1") is None

    def test_purge_without_a_display_bucket_configured_is_not_an_error(self, purge, monkeypatch):
        """A deployment without presentation art configured must still purge."""
        worker, repo = purge
        monkeypatch.delenv("DISPLAY_BUCKET", raising=False)
        repo.soft_delete_collection("coll-1", OWNER)
        repo.update_collection("coll-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})

        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())

        assert result["purged"] == 1
        assert result["art_released"] == 0

    def test_active_collection_is_never_purged(self, purge):
        worker, repo = purge
        result = worker.handler({"tenant_ids": [TENANT]}, MagicMock())
        assert result["purged"] == 0
        assert repo.find_collection("coll-1") is not None

    def test_bare_schedule_fans_out_across_tenants(self, purge):
        """A bare schedule must actually sweep, not no-op.

        The tenant is derived from each row, so the fan-out never trusts a
        caller-supplied tenant.
        """
        worker, repo = purge
        repo.soft_delete_collection("coll-1", OWNER)
        repo.update_collection("coll-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})

        result = worker.handler({}, MagicMock())
        assert result["status"] == "ok"
        assert result["tenants"] == 1
        assert result["purged"] == 1
        assert repo.find_collection("coll-1") is None

    def test_bare_schedule_with_no_collections_is_a_clean_noop(self, monkeypatch):
        """No collections at all is genuinely nothing to do, not a failure."""
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            worker = _load_worker("purge_sweep")
            result = worker.handler({}, MagicMock())
            assert result["status"] == "ok"
            assert result["tenants"] == 0
            assert result["purged"] == 0

    def test_purge_removes_child_rows_too(self, purge):
        worker, repo = purge
        repo.soft_delete_collection("coll-1", OWNER)
        repo.update_collection("coll-1", {"scheduled_purge_at": "2000-01-01T00:00:00Z"})
        result = worker.handler({"tenant_id": TENANT}, MagicMock())
        # core row + 2 asset members
        assert result["rows_deleted"] >= 3


# --- rule evaluator query compilation -------------------------------------


class TestRuleQueryCompilation:
    @pytest.fixture
    def evaluator(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE)
        fake_module = MagicMock()
        fake_module.get_client = lambda *a, **k: MagicMock()
        monkeypatch.setitem(sys.modules, "opensearch_client", fake_module)
        # The fan-out path scans the real table, so the handler tests below need
        # one to exist even when they assert an empty sweep.
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            yield _load_worker("rule_evaluator")

    def _rule(self, conditions, logical_operator="AND"):
        from domain.models import CollectionRule, RuleCondition

        return CollectionRule(
            tenant_id=TENANT,
            collection_id="coll-1",
            rule_id="r-1",
            conditions=[RuleCondition(**c) for c in conditions],
            logical_operator=logical_operator,
        )

    def test_equals_becomes_term(self, evaluator):
        query = evaluator.build_query(
            self._rule(
                [{"field": "metadata.department", "operator": "equals", "value": "Marketing"}]
            )
        )
        assert query["query"]["bool"]["must"] == [{"term": {"metadata.department": "Marketing"}}]

    def test_in_becomes_terms(self, evaluator):
        query = evaluator.build_query(
            self._rule([{"field": "type", "operator": "in", "value": ["video", "image"]}])
        )
        assert query["query"]["bool"]["must"] == [{"terms": {"type": ["video", "image"]}}]

    def test_range_operators(self, evaluator):
        query = evaluator.build_query(
            self._rule([{"field": "created_at", "operator": "gte", "value": "2024-01-01"}])
        )
        assert query["query"]["bool"]["must"] == [{"range": {"created_at": {"gte": "2024-01-01"}}}]

    def test_exists_operator(self, evaluator):
        query = evaluator.build_query(self._rule([{"field": "tags", "operator": "exists"}]))
        assert query["query"]["bool"]["must"] == [{"exists": {"field": "tags"}}]

    def test_or_uses_minimum_should_match(self, evaluator):
        query = evaluator.build_query(
            self._rule(
                [
                    {"field": "a", "operator": "equals", "value": 1},
                    {"field": "b", "operator": "equals", "value": 2},
                ],
                logical_operator="OR",
            )
        )
        bool_body = query["query"]["bool"]
        assert len(bool_body["should"]) == 2
        assert bool_body["minimum_should_match"] == 1

    def test_uncompilable_rule_matches_nothing(self, evaluator):
        """A rule we cannot compile must match nothing, never everything."""
        query = evaluator.build_query(
            self._rule([{"field": "a", "operator": "regex_unsupported", "value": 1}])
        )
        assert query["query"]["bool"]["must_not"] == [{"match_all": {}}]

    def test_not_equals_negates(self, evaluator):
        query = evaluator.build_query(
            self._rule([{"field": "status", "operator": "not_equals", "value": "draft"}])
        )
        clause = query["query"]["bool"]["must"][0]
        assert clause["bool"]["must_not"] == [{"term": {"status": "draft"}}]

    def test_contains_becomes_match(self, evaluator):
        query = evaluator.build_query(
            self._rule([{"field": "description", "operator": "contains", "value": "beach"}])
        )
        assert query["query"]["bool"]["must"] == [{"match": {"description": "beach"}}]

    def test_not_in_negates_terms(self, evaluator):
        query = evaluator.build_query(
            self._rule([{"field": "type", "operator": "not_in", "value": ["audio"]}])
        )
        clause = query["query"]["bool"]["must"][0]
        assert clause["bool"]["must_not"] == [{"terms": {"type": ["audio"]}}]

    def test_bare_schedule_fans_out_instead_of_no_op(self, evaluator):
        """A bare schedule must sweep across tenants, not evaluate nothing."""
        result = evaluator.handler({}, MagicMock())
        assert result["status"] == "ok"
        # No collections exist in this fixture's table, so nothing is evaluated —
        # but the status proves the fan-out ran rather than bailing out.
        assert result["evaluated"] == 0

    def test_collection_ids_without_a_tenant_are_refused(self, evaluator):
        """Never guess a tenant scope for caller-supplied collection ids."""
        result = evaluator.handler({"collection_ids": ["c-1"]}, MagicMock())
        assert result["status"] == "invalid"
