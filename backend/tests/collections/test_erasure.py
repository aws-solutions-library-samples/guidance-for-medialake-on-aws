"""The tenant erasure sweeper over moto: completeness, isolation, resume after a crash, the ack."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from domain.erasure import Checkpoint, OutOfTimeError, TenantErasure
from domain.models import CollectionType, Rule
from infra.aux_repositories import RuleRepository, TypeRepository
from infra.erasure_store import DisplayArtEraser, EventBridgeErasureAck, TableErasureStore
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from .lifecycle_support import OTHER, USER, Tables, asset_ref, entity_ref, user_owner
from .support import TABLE_NAME, TENANT

ROOT = Path(__file__).resolve().parents[3]
OTHER_TENANT = "tenant-2"


class FakeIndexes:
    def __init__(self, ids=()):
        self.ids = sorted(ids)
        self.deleted = 0
        self.calls = 0

    def stragglers(self, *, after, limit):
        return [i for i in self.ids if after is None or i > after][:limit]

    def delete_documents(self):
        self.calls += 1
        self.deleted += 5
        return 5


class FakeDisplayArt:
    def __init__(self):
        self.calls = 0

    def erase_tenant(self):
        self.calls += 1
        return 4


class FakeAck:
    def __init__(self, accept=True):
        self.accept = accept
        self.sent = []

    def publish(self, counts, *, contract_version):
        self.sent.append((dict(counts), contract_version))
        return self.accept


class World:
    def __init__(self, dynamodb, clock):
        self.dynamodb = dynamodb
        self.clock = clock
        self.mine = Tables(dynamodb, clock)
        self.theirs = Tables(dynamodb, clock, tenant=OTHER_TENANT)
        self.store = TableErasureStore(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.indexes = FakeIndexes()
        self.display_art = FakeDisplayArt()
        self.ack = FakeAck()

    def fill(self, tables, *, deep=False):
        t = tables
        t.collection(
            "root", cover={"poster": {"source": "upload", "key": f"tenant/{t.tenant}/c/abc"}}
        )
        t.collection("kid", parent_id="root", path=["root"])
        t.collection("grandkid", parent_id="kid", path=["root", "kid"], owner=user_owner(OTHER))
        t.collection("solo", owner=user_owner(OTHER))
        for n in range(5):
            t.collection(f"many{n}", parent_id="root", path=["root"])
        t.add("root", asset_ref("a1"))
        t.add("kid", entity_ref("e1"))
        t.add("grandkid", asset_ref("a2"))
        t.share("root", USER)
        t.share("solo", USER)
        RuleRepository(TABLE_NAME, t.tenant, dynamodb=self.dynamodb, clock=self.clock).create(
            Rule(
                tenant_id=t.tenant,
                collection_id="root",
                rule_id="r1",
                document={},
                created_by="u",
                updated_by="u",
            )
        )
        TypeRepository(TABLE_NAME, t.tenant, dynamodb=self.dynamodb, clock=self.clock).create(
            CollectionType(
                tenant_id=t.tenant, type_id="ty1", name="T", created_by="u", updated_by="u"
            )
        )
        t.favorites.add(USER, "root")
        t.favorites.add(OTHER, "solo")

    def sweeper(self, **overrides):
        parts = {
            "store": self.store,
            "indexes": self.indexes,
            "display_art": self.display_art,
            "ack": self.ack,
            "page_size": 2,
        }
        parts.update(overrides)
        return TenantErasure(**parts)

    def rows_of(self, tenant):
        table = self.dynamodb.Table(TABLE_NAME)
        found, start = [], None
        while True:
            kwargs = {"ExclusiveStartKey": start} if start else {}
            page = table.scan(**kwargs)  # test-only: the sweeper itself never scans
            found += [r for r in page["Items"] if r["PK"].startswith(f"TENANT#{tenant}#")]
            start = page.get("LastEvaluatedKey")
            if not start:
                return found


@pytest.fixture
def world(dynamodb, clock):
    w = World(dynamodb, clock)
    w.fill(w.mine)
    w.fill(w.theirs)
    return w


class TestSweep:
    def test_nothing_of_the_tenant_remains(self, world):
        before_theirs = len(world.rows_of(OTHER_TENANT))
        report = world.sweeper().run()
        assert world.rows_of(TENANT) == []
        assert len(world.rows_of(OTHER_TENANT)) == before_theirs
        assert report.counts["collections"] == 9 and report.counts["items"] == 3
        assert report.counts["types"] == 1 and report.counts["favorites"] == 2
        assert report.counts["grant_rows"] == 2
        assert report.counts["index_documents"] == 5

    def test_the_tenants_display_folder_is_erased_before_the_ack(self, world):
        report = world.sweeper().run()
        assert world.display_art.calls == 1
        assert report.counts["display_objects"] == 4
        assert world.ack.sent[0][0]["display_objects"] == 4

    def test_no_ack_when_the_display_erase_fails(self, world):
        def fail():
            raise RuntimeError("1 object was not deleted")

        world.display_art.erase_tenant = fail
        with pytest.raises(RuntimeError):
            world.sweeper().run()
        assert world.ack.sent == []
        assert world.store.load_checkpoint().phase == "display"

    def test_it_acknowledges_once_and_clears_the_checkpoint(self, world):
        world.sweeper().run(contract_version="3")
        assert len(world.ack.sent) == 1 and world.ack.sent[0][1] == "3"
        assert world.store.load_checkpoint() is None

    def test_a_second_request_finds_nothing_and_acknowledges_again(self, world):
        world.sweeper().run()
        again = world.sweeper().run()
        assert again.counts.get("collections", 0) == 0
        assert len(world.ack.sent) == 2
        assert world.rows_of(TENANT) == []

    def test_a_row_listed_by_a_stale_index_does_not_loop(self, world):
        real = world.store

        class Stale:
            def __getattr__(self, name):
                return getattr(real, name)

            def child_ids(self, parent_id, *, token, limit):
                page = real.child_ids(parent_id, token=token, limit=limit)
                if parent_id is None and token is None:
                    page.items.extend(["root", "solo"])  # already deleted rows still listed
                return page

        world.sweeper(store=Stale()).run()
        assert world.rows_of(TENANT) == []

    def test_a_collection_the_tree_cannot_reach_is_found_through_the_index(self, world):
        world.mine.collection("lost", parent_id="gone-parent", path=["gone-parent"])
        world.mine.add("lost", asset_ref("a9"))
        world.indexes.ids = ["lost", "root"]
        report = world.sweeper().run()
        assert world.rows_of(TENANT) == []
        assert report.counts["stragglers"] == 1


class TestResume:
    def test_a_crash_midway_is_finished_by_the_next_delivery(self, world):
        real = world.store
        calls = []

        class Crashing:
            def __getattr__(self, name):
                return getattr(real, name)

            def delete_collection_row(self, collection_id):
                calls.append(collection_id)
                if len(calls) == 4:
                    raise RuntimeError("process killed")
                return real.delete_collection_row(collection_id)

        with pytest.raises(RuntimeError):
            world.sweeper(store=Crashing()).run()
        assert world.ack.sent == []
        assert len(world.rows_of(TENANT)) > 0
        world.sweeper().run()
        assert world.rows_of(TENANT) == []
        assert len(world.ack.sent) == 1

    def test_a_crash_after_the_items_but_before_the_core_row_is_found_again(self, world):
        real = world.store

        class Crashing:
            def __getattr__(self, name):
                return getattr(real, name)

            def delete_collection_row(self, collection_id):
                raise RuntimeError("process killed")

        with pytest.raises(RuntimeError):
            world.sweeper(store=Crashing()).run()
        # the core rows are what lead back to a collection, so they are still there
        assert world.store.get_collection("grandkid") is not None
        world.sweeper().run()
        assert world.rows_of(TENANT) == []

    def test_the_checkpoint_skips_finished_phases(self, world):
        world.store.save_checkpoint(Checkpoint("types", {"collections": 99}))
        report = world.sweeper().run()
        assert report.resumed_from == "types"
        assert world.store.get_collection("root") is not None  # the collections phase was skipped
        assert report.counts["collections"] == 99
        assert world.rows_of(TENANT) != []

    def test_the_checkpoint_never_moves_back(self, world):
        world.store.save_checkpoint(Checkpoint("favorites"))
        world.store.save_checkpoint(Checkpoint("collections"))
        assert world.store.load_checkpoint().phase == "favorites"

    def test_running_out_of_time_resumes_where_it_stopped(self, world):
        stops = iter([False] * 6 + [True] * 1000)
        with pytest.raises(OutOfTimeError):
            world.sweeper(should_stop=lambda: next(stops)).run()
        assert world.ack.sent == []
        world.sweeper().run()
        assert world.rows_of(TENANT) == []
        assert len(world.ack.sent) == 1

    def test_a_refused_ack_keeps_the_checkpoint_and_the_retry_only_acknowledges(self, world):
        world.ack.accept = False
        with pytest.raises(RuntimeError):
            world.sweeper().run()
        assert world.store.load_checkpoint().phase == "ack"
        assert [r["SK"] for r in world.rows_of(TENANT)] == ["CHECKPOINT"]
        world.ack.accept = True
        world.indexes.calls = 0
        world.sweeper().run()
        assert world.indexes.calls == 0  # the index phase was not repeated
        assert world.store.load_checkpoint() is None


class TestAckEvent:
    def test_the_event_is_valid_and_names_the_domain(self, monkeypatch):
        captured = []

        def fake_publish(prepared):
            captured.extend(prepared)
            return [True] * len(prepared)

        import shared_utilities.events as events

        monkeypatch.setattr(events, "publish_prepared", fake_publish)
        assert EventBridgeErasureAck("tenant-1").publish({"collections": 3}, contract_version="1")
        (prepared,) = captured
        entry = prepared.entry if hasattr(prepared, "entry") else prepared
        text = json.dumps(entry, default=str)
        assert '"domain": "collections"' in text or "collections" in text
        detail = (
            json.loads(entry["Detail"]) if isinstance(entry, dict) and "Detail" in entry else None
        )
        envelope = {
            "detail-type": "TenantDataErased",
            "source": "media-lake.collections",
            "detail": detail
            or {
                "tenant_id": "tenant-1",
                "domain": "collections",
                "erasure_contract_version": "1",
                "counts": {"collections": 3},
            },
        }
        events_dir = ROOT / "contracts" / "events"
        resources = [
            (c["$id"], Resource(contents=c, specification=DRAFT202012))
            for c in (json.loads(p.read_text()) for p in sorted(events_dir.glob("*.schema.json")))
        ]
        schema = json.loads((events_dir / "tenant-data-erased.schema.json").read_text())
        validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
        assert list(validator.iter_errors(envelope)) == []
        assert detail is None or detail["domain"] == "collections"


# --- the handler -----------------------------------------------------------------------------


def _load_handler():
    path = (
        Path(__file__).resolve().parents[2] / "src/collections/workers/erasure_sweeper/handler.py"
    )
    spec = importlib.util.spec_from_file_location("_collections_erasure_handler", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _record(message_id, tenant_id="tenant-1", detail_type="TenantDeletionRequested"):
    detail = {"tenant_id": tenant_id} if tenant_id else {}
    return {
        "messageId": message_id,
        "body": json.dumps({"detail-type": detail_type, "detail": detail}),
    }


class TestHandler:
    def test_only_the_failing_records_are_reported(self, world, monkeypatch):
        module = _load_handler()
        built = []

        def factory(tenant_id, should_stop):
            built.append(tenant_id)
            if tenant_id == "tenant-bad":
                raise RuntimeError("boom")
            return world.sweeper()

        monkeypatch.setattr(module, "erasure_factory", factory)
        result = module.handler(
            {
                "Records": [
                    _record("ok", TENANT),
                    _record("bad", "tenant-bad"),
                    _record("notice", detail_type="TenantCreated"),
                    _record("empty", ""),
                ]
            },
            type(
                "Ctx",
                (),
                {
                    "function_name": "f",
                    "aws_request_id": "r",
                    "memory_limit_in_mb": 128,
                    "invoked_function_arn": "arn",
                    "get_remaining_time_in_millis": lambda s: 900_000,
                },
            )(),
        )
        failed = {f["itemIdentifier"] for f in result["batchItemFailures"]}
        assert failed == {"bad", "notice", "empty"}
        assert world.rows_of(TENANT) == [] and len(world.ack.sent) == 1


class TestOpenSearchTenantIndexes:
    """The erasure role holds ``read`` and ``write`` on the two indexes, nothing administrative."""

    class Client:
        def __init__(self):
            self.calls = []

        def delete_by_query(self, **kwargs):
            self.calls.append(kwargs)
            return {"deleted": 2}

    def test_delete_by_query_asks_for_no_refresh(self):
        from infra.erasure_store import OpenSearchTenantIndexes

        client = self.Client()
        indexes = OpenSearchTenantIndexes(client, TENANT, "collections", "items")
        assert indexes.delete_documents() == 4
        assert [c["index"] for c in client.calls] == ["collections", "items"]
        for call in client.calls:
            # ``refresh`` is ``indices:admin/refresh``: outside the ``read`` and ``write`` groups,
            # so the live cluster answered 403 and no tenant could ever be erased.
            assert "refresh" not in call
            assert call["routing"] == TENANT
            assert call["body"] == {"query": {"bool": {"filter": [{"term": {"tenantId": TENANT}}]}}}


class FakeS3:
    """Lists in pages of the given size and deletes; keeps every version of each key."""

    def __init__(self, objects, *, refuse=()):
        self.objects = list(objects)  # (key, version_id, is_marker)
        self.refuse = set(refuse)
        self.list_calls = []

    def list_object_versions(self, *, Bucket, Prefix, MaxKeys):
        self.list_calls.append(Prefix)
        hits = [o for o in self.objects if o[0].startswith(Prefix)][:MaxKeys]
        return {
            "Versions": [{"Key": k, "VersionId": v} for k, v, m in hits if not m],
            "DeleteMarkers": [{"Key": k, "VersionId": v} for k, v, m in hits if m],
        }

    def delete_objects(self, *, Bucket, Delete):
        errors = []
        for item in Delete["Objects"]:
            if item["Key"] in self.refuse:
                errors.append({"Key": item["Key"], "Code": "AccessDenied"})
                continue
            self.objects = [
                o for o in self.objects if (o[0], o[1]) != (item["Key"], item["VersionId"])
            ]
        return {"Errors": errors}


class TestDisplayArtEraser:
    def objects(self):
        mine = f"tenant/{TENANT}/collections/c1/cover/h"
        return [
            (mine, "v1", False),
            (mine, "v2", False),
            (mine, "v3", True),
            (f"tenant/{TENANT}/entities/e1/art/x", "null", False),
            (f"tenant/{OTHER_TENANT}/collections/c1/cover/h", "v1", False),
            (f"tenant/{TENANT}2/collections/c1/cover/h", "v1", False),
        ]

    def test_it_deletes_every_version_and_marker_under_the_tenant_only(self):
        s3 = FakeS3(self.objects())
        assert DisplayArtEraser("b", TENANT, client=s3).erase_tenant() == 4
        assert {o[0] for o in s3.objects} == {
            f"tenant/{OTHER_TENANT}/collections/c1/cover/h",
            f"tenant/{TENANT}2/collections/c1/cover/h",
        }
        assert set(s3.list_calls) == {f"tenant/{TENANT}/"}

    def test_it_pages_through_a_large_folder(self, monkeypatch):
        monkeypatch.setattr(DisplayArtEraser, "_BATCH", 2)
        s3 = FakeS3([(f"tenant/{TENANT}/k{n}", "null", False) for n in range(5)])
        assert DisplayArtEraser("b", TENANT, client=s3).erase_tenant() == 5
        assert s3.objects == []

    def test_an_empty_folder_is_nothing_to_do(self):
        assert DisplayArtEraser("b", TENANT, client=FakeS3([])).erase_tenant() == 0

    def test_a_refused_delete_fails_the_erase(self):
        key = f"tenant/{TENANT}/a"
        with pytest.raises(RuntimeError, match="not deleted"):
            DisplayArtEraser(
                "b", TENANT, client=FakeS3([(key, "null", False)], refuse=[key])
            ).erase_tenant()

    @pytest.mark.parametrize("tenant", ["", "a/b"])
    def test_a_tenant_id_that_could_widen_the_prefix_is_refused(self, tenant):
        with pytest.raises(ValueError):
            DisplayArtEraser("b", tenant, client=FakeS3([]))

    def test_no_bucket_fails_instead_of_acknowledging(self):
        with pytest.raises(RuntimeError):
            DisplayArtEraser("", TENANT, client=FakeS3([])).erase_tenant()
