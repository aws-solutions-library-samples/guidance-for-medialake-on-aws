"""Consumers never rebuild a projection from a late event.

Covers the embedding worker, the graph sync worker, the read-plane projector (the
"In trash" link status) and the shared ``projection_state`` rule they restate or use.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from tests._support.activity import make_test_ctx
from tests.entities.workers.conftest import T, claim_for_purge, make_entity

_EMBED = "workers.update_entity_embedding.handler"


class TestProjectionState:
    @pytest.mark.parametrize(
        ("core", "expected"),
        [
            (None, "gone"),
            ({}, "gone"),
            ({"status": "purging"}, "gone"),
            ({"status": "deleted"}, "trashed"),
            ({"status": "active"}, "live"),
            ({"name": "no status at all"}, "live"),
        ],
    )
    def test_the_rule(self, core, expected):
        from domain.events import projection_state

        assert projection_state(core) == expected


class TestEmbeddingWorker:
    @pytest.mark.parametrize("status", ["active", "deleted", "purging", None])
    def test_the_restated_rule_agrees_with_projection_state(self, status):
        from domain.events import PROJECTION_LIVE, projection_state
        from workers.update_entity_embedding.handler import _is_searchable

        core = {"name": "x", **({"status": status} if status else {})}
        assert _is_searchable(core) == (projection_state(core) == PROJECTION_LIVE)

    def test_a_purging_entity_is_not_searchable_so_a_late_update_cannot_recreate_its_vector(self):
        from workers.update_entity_embedding.handler import _is_searchable

        assert _is_searchable({"name": "x", "status": "purging"}) is False

    def test_a_merged_entity_is_still_not_searchable(self):
        from workers.update_entity_embedding.handler import _is_searchable

        assert _is_searchable({"name": "x", "status": "active", "merged_into": "y"}) is False

    def test_a_late_update_for_a_purging_entity_removes_the_vector_without_calling_bedrock(self):
        from workers.update_entity_embedding import handler as h

        opensearch, bedrock = MagicMock(), MagicMock()
        table = MagicMock()
        table.get_item.return_value = {"Item": {"name": "Ada", "status": "purging"}}
        with (
            patch(f"{_EMBED}._get_dynamodb_table", return_value=table),
            patch(f"{_EMBED}._get_opensearch_client", return_value=opensearch),
            patch(f"{_EMBED}._get_bedrock_client", return_value=bedrock),
        ):
            assert h._sync_entity(T, "e1") == "removed"
        bedrock.invoke_model.assert_not_called()
        opensearch.index.assert_not_called()
        opensearch.delete.assert_called_once()

    def test_a_late_update_for_an_entity_whose_core_is_gone_removes_the_vector(self):
        from workers.update_entity_embedding import handler as h

        opensearch = MagicMock()
        table = MagicMock()
        table.get_item.return_value = {}
        with (
            patch(f"{_EMBED}._get_dynamodb_table", return_value=table),
            patch(f"{_EMBED}._get_opensearch_client", return_value=opensearch),
        ):
            assert h._sync_entity(T, "e1") == "removed"
        opensearch.index.assert_not_called()

    @pytest.mark.parametrize(
        "event", ["EntityDeleted", "EntityTrashed", "EntityPurging", "EntityPurged"]
    )
    def test_removal_events_delete_the_vector(self, event):
        from workers.update_entity_embedding import handler as h

        body = {"detail-type": event, "detail": {"tenant_id": T, "entity_id": "e1"}}
        with patch(f"{_EMBED}._delete_vector") as delete, patch(f"{_EMBED}._sync_entity") as sync:
            h._process_record({"body": json.dumps(body)})
        delete.assert_called_once_with(T, "e1")
        sync.assert_not_called()

    def test_a_restore_re_syncs_the_vector_from_the_row(self):
        from workers.update_entity_embedding import handler as h

        body = {"detail-type": "EntityRestored", "detail": {"tenant_id": T, "entity_id": "e1"}}
        with (
            patch(f"{_EMBED}._delete_vector") as delete,
            patch(f"{_EMBED}._sync_entity", return_value="indexed") as sync,
        ):
            h._process_record({"body": json.dumps(body)})
        sync.assert_called_once_with(T, "e1")
        delete.assert_not_called()

    def test_the_embedding_lambda_reads_metadata_through_the_entities_domain_layer(self):
        """It ships WITH that layer (``EntityEmbeddingFn`` has ``domain_layer``, pinned in
        ``infra/tests/stacks/test_entity_service_stack.py``) so the own-type description
        is read through the same repository the indexer uses."""
        import inspect

        from workers.update_entity_embedding import handler as h

        assert "from infra.repositories import" in inspect.getsource(h)


class TestGraphSyncGuard:
    @pytest.fixture()
    def graph(self, monkeypatch):
        from workers.graph_sync import handler as h

        run = MagicMock()
        monkeypatch.setattr(h, "_run_query", run)
        monkeypatch.setattr(h, "_entities_table", None)
        return h, run

    def _detail(self):
        return {"tenant_id": T, "entity_id": "e1", "name": "Ada", "entity_type": "person"}

    def test_without_the_opt_in_the_worker_behaves_as_before(self, graph, monkeypatch):
        h, run = graph
        monkeypatch.delenv("GRAPH_SYNC_CHECK_ENTITY_STATE", raising=False)
        monkeypatch.setattr(h, "_entity_core", MagicMock(side_effect=AssertionError))
        h._handle_entity_updated(self._detail())
        run.assert_called_once()

    @pytest.mark.parametrize("core", [None, {"status": "purging"}, {"status": "deleted"}])
    @pytest.mark.parametrize("handler_name", ["_handle_entity_created", "_handle_entity_updated"])
    def test_a_gone_trashed_or_purging_entity_gets_no_vertex(
        self, graph, monkeypatch, core, handler_name
    ):
        h, run = graph
        monkeypatch.setenv("GRAPH_SYNC_CHECK_ENTITY_STATE", "1")
        monkeypatch.setattr(h, "_entity_core", lambda *_a: core)
        getattr(h, handler_name)(self._detail())
        run.assert_not_called()

    def test_a_live_entity_still_gets_its_vertex(self, graph, monkeypatch):
        h, run = graph
        monkeypatch.setenv("GRAPH_SYNC_CHECK_ENTITY_STATE", "1")
        monkeypatch.setattr(h, "_entity_core", lambda *_a: {"status": "active"})
        h._handle_entity_updated(self._detail())
        run.assert_called_once()

    def test_a_failed_state_read_fails_the_record_so_it_is_retried(self, graph, monkeypatch):
        h, run = graph
        monkeypatch.setenv("GRAPH_SYNC_CHECK_ENTITY_STATE", "1")
        monkeypatch.setattr(h, "_entity_core", MagicMock(side_effect=RuntimeError("denied")))
        with pytest.raises(RuntimeError):
            h._handle_entity_created(self._detail())
        run.assert_not_called()

    def test_delete_still_removes_the_vertex(self, graph, monkeypatch):
        h, run = graph
        monkeypatch.setenv("GRAPH_SYNC_CHECK_ENTITY_STATE", "1")
        h._handle_entity_deleted({"tenant_id": T, "entity_id": "e1"})
        run.assert_called_once()


class TestLinksToTrashShowInTrash:
    """Trash and restore repair the counterpart's status on links, without Activity."""

    @pytest.fixture()
    def plane(self, moto_repo, monkeypatch):
        from workers.project_read_plane import logic

        gateway = MagicMock()
        monkeypatch.setattr(logic, "_repository", moto_repo)
        monkeypatch.setattr(logic, "search_gateway", gateway)
        return logic, gateway, moto_repo

    def _updates(self, gateway):
        return {c.args[2]: c.args[3] for c in gateway.update_endpoint_display.call_args_list}

    def test_a_trashed_entity_reads_in_trash_on_both_link_sides(self, plane):
        logic, gateway, repo = plane
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        logic.process_event("ev", T, "EntityDeleted", {"entity_id": "e1"})
        displays = self._updates(gateway)
        assert set(displays) == {"source", "target"}
        for display in displays.values():
            assert display["status"] == "trashed" and display["tombstone"] is True
            # The snapshot survives: Trash is recoverable, so the name is still shown.
            assert display["title"] == "Name e1"

    def test_restore_clears_it(self, plane):
        logic, gateway, repo = plane
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        repo.restore(T, "e1", ctx=make_test_ctx())
        logic.process_event("ev", T, "EntityRestored", {"entity_id": "e1"})
        for display in self._updates(gateway).values():
            assert display["status"] == "active" and display["tombstone"] is False

    def test_a_purging_entity_reads_gone_not_in_trash(self, plane):
        logic, gateway, repo = plane
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        claim_for_purge(repo, "e1")
        logic.process_event("ev", T, "EntityPurging", {"entity_id": "e1"})
        for display in self._updates(gateway).values():
            assert display["status"] == "gone" and display["tombstone"] is True

    def test_an_absent_entity_is_tombstoned_as_gone(self, plane):
        logic, gateway, _repo = plane
        logic.process_event("ev", T, "EntityDeleted", {"entity_id": "never"})
        calls = gateway.tombstone_endpoint.call_args_list
        assert [(c.args[2], c.kwargs["status"]) for c in calls] == [
            ("source", "gone"),
            ("target", "gone"),
        ]

    def test_repair_writes_no_activity(self, plane):
        logic, _gateway, repo = plane
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        before = _activity_rows(repo)
        logic.process_event("ev", T, "EntityDeleted", {"entity_id": "e1"})
        logic.process_event("ev", T, "EntityRestored", {"entity_id": "e1"})
        assert _activity_rows(repo) == before

    def test_an_asset_sourced_edge_carries_the_entity_status_when_projected(
        self, plane, monkeypatch
    ):
        logic, gateway, repo = plane
        make_entity(repo, "e1")
        repo.soft_delete(T, "e1", ctx=make_test_ctx())
        assets = MagicMock()
        assets.fetch_link_snapshot.return_value = None
        assets.tombstone_display.return_value = {"tombstone": True, "status": "gone"}
        monkeypatch.setattr(logic, "assets_gateway", assets)
        forward = {
            "tenant_id": T,
            "relationship_id": "r1",
            "relationship_type": "appears_in",
            "source_id": "a1",
            "source_type": "asset",
            "target_id": "e1",
            "target_type": "person",
        }
        logic._project_forward_row(T, forward, predicate_fields=[])
        doc = gateway.index_relationship.call_args.args[0]
        assert doc["target_display"]["status"] == "trashed"
        assert doc["source_display"]["status"] == "gone"

    def test_the_gateway_scripts_set_the_status(self):
        from workers.project_read_plane import search_gateway as gw

        client = MagicMock()
        client.update_by_query.return_value = {}
        with patch.object(gw, "_get_client", return_value=client):
            gw.tombstone_endpoint(T, "e1", "target", status="trashed")
        body = client.update_by_query.call_args.kwargs["body"]
        assert body["script"]["params"] == {"status": "trashed"}
        # Tenant and kind scoping from content_indexes; the endpoint term from the caller.
        assert body["query"]["bool"]["filter"] == [
            {"term": {"tenant_id": T}},
            {"term": {"document_kind": "relationship"}},
        ]
        assert body["query"]["bool"]["must"] == [
            {"bool": {"filter": [{"term": {"target_id": "e1"}}]}}
        ]


def _activity_rows(repo) -> int:
    from shared_utilities import entity_keys as ek
    from tests._support.entity_tables import partition

    return sum(1 for r in partition(repo.tables.data, ek.entity_pk(T, "e1")) if r.get("kind"))


class TestActivityRelayNeverIndexesForAPurgedEntity:
    """A late Activity row must not put a document back after the purge removed them all."""

    @pytest.fixture()
    def relay(self, moto_repo):
        from workers.activity_relay import logic, sinks

        from shared_utilities import entity_keys as ek

        indexed: list[dict] = []

        def index(rows):
            indexed.extend(rows)
            return [True] * len(rows)

        make_entity(moto_repo, "live")
        make_entity(moto_repo, "gone")
        claim_for_purge(moto_repo, "gone", from_trash=False)
        rows = {}
        for entity_id in ("live", "gone"):
            for item in _partition(moto_repo, entity_id):
                if item["SK"].startswith("ACT#") and item.get("RELAY_INDEX_PK"):
                    rows.setdefault(entity_id, []).append(item)
        assert rows["live"] and rows["gone"], "setup must leave Activity pending for both"
        sink_set = logic.Sinks(
            publish=lambda e: [True] * len(e),
            index=index,
            table=moto_repo.tables.data,
            purged=sinks.purged_partitions,
        )
        return logic, sink_set, rows, indexed, ek, moto_repo

    def test_a_live_entitys_rows_are_indexed_and_a_purging_entitys_are_not(self, relay):
        logic, sink_set, rows, indexed, ek, _repo = relay
        failed = logic.deliver([*rows["live"], *rows["gone"]], sink_set)
        assert failed == []
        assert {r["entity_id"] for r in indexed} == {"live"}

    def test_the_skipped_rows_are_cleared_so_the_sweeper_does_not_retry_them_forever(self, relay):
        logic, sink_set, rows, _indexed, _ek, repo = relay
        logic.deliver(rows["gone"], sink_set)
        for item in _partition(repo, "gone"):
            if item["SK"].startswith("ACT#"):
                assert "RELAY_INDEX_PK" not in item

    def test_a_row_for_an_entity_whose_core_is_gone_is_not_indexed_either(self, relay):
        logic, sink_set, _rows, indexed, _ek, _repo = relay
        orphan = {
            "PK": f"TENANT#{T}#ENTITY#purged",
            "SK": "ACT#2026-11-17T00:00:00.000000Z#op-1",
            "RELAY_INDEX_PK": "RELAY#index#00",
            "RELAY_INDEX_SK": "2026-11-17T00:00:00.000000Z",
            "entity_id": "purged",
            "activity_id": "op-1#purged",
        }
        # ``_clear`` of a row that no longer exists is a harmless conditional failure.
        assert logic.deliver([orphan], sink_set) == []
        assert indexed == []

    def test_when_the_state_check_fails_nothing_is_indexed_and_the_rows_stay_pending(self, relay):
        logic, sink_set, rows, indexed, _ek, _repo = relay

        def broken(_rows):
            raise RuntimeError("throttled")

        sink_set.purged = broken
        failed = logic.deliver(rows["live"], sink_set)
        assert indexed == []
        assert len(failed) == len(rows["live"])

    def test_without_a_state_check_rows_are_indexed_as_before(self, relay):
        logic, sink_set, rows, indexed, _ek, _repo = relay
        sink_set.purged = None
        logic.deliver(rows["gone"], sink_set)
        assert {r["entity_id"] for r in indexed} == {"gone"}

    def test_purged_partitions_reports_only_entity_partitions_that_are_gone(self, relay):
        _logic, _sinks, rows, _indexed, _ek, _repo = relay
        from workers.activity_relay import sinks

        probe = [*rows["live"], *rows["gone"], {"PK": "SYSTEM#x", "SK": "ACT#y"}]
        assert sinks.purged_partitions(probe) == {rows["gone"][0]["PK"]}


def _partition(repo, entity_id):
    from shared_utilities import entity_keys as ek
    from tests._support.entity_tables import partition

    return partition(repo.tables.data, ek.entity_pk(T, entity_id))
