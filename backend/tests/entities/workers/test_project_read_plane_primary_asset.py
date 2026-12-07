"""Unit tests for the primary-asset lifecycle legs of the read-plane projector.

The unlink leg lives in the API route (``routes/relationships.py``); asset
DELETION happens in the assets domain, so the trash/purge/restore legs live
here — the entities-domain consumer of those events:

- ``AssetMovedToTrash`` / ``AssetPermanentlyDeleted`` → besides tombstoning the
  display snapshot, re-point ``primary_asset_id`` on every entity whose primary
  the asset was: promote the oldest remaining LIVE linked asset, else clear.
  Without this, an entity whose primary was deleted showed a monogram forever
  even with other live linked images.
- ``AssetRestoredFromTrash`` → re-fill cleared primary slots on linked entities
  (conditional first-link-wins write — never clobbers an existing choice).
- Direct-invoke ``{"reconcile_primary_assets": {"tenant_id": ...}}`` → the
  repair sweep for the best-effort event hooks: assign absent primaries where
  live links exist, re-point dead or unlinked primaries.

"""

import json
from unittest.mock import ANY, call, patch

import pytest

_TENANT_ID = "tenant-abc"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_repository():
    """Patch the worker's module-level EntityRepository instance."""
    with patch("workers.project_read_plane.logic._repository") as mock:
        mock.get_asset_predicate_fields.return_value = None
        yield mock


@pytest.fixture
def mock_gateway():
    """Patch the worker's search gateway module wholesale."""
    with patch("workers.project_read_plane.logic.search_gateway") as mock:
        yield mock


@pytest.fixture
def mock_assets():
    """Patch the assets API client; the tombstone display stays the real one."""
    from workers.project_read_plane import assets_gateway

    with patch("workers.project_read_plane.logic.assets_gateway") as mock:
        mock.tombstone_display.side_effect = assets_gateway.tombstone_display
        mock.fetch_link_snapshot.return_value = None
        yield mock


def _make_sqs_event(envelopes: list[dict]) -> dict:
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(env),
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
            for i, env in enumerate(envelopes)
        ]
    }


def _envelope(detail_type: str, detail: dict) -> dict:
    return {
        "id": "evt-1",
        "source": "media-lake.assets",
        "detail-type": detail_type,
        "detail": detail,
        "time": "2026-01-01T00:00:00Z",
    }


def _trash_event(asset_id: str = "a-dead") -> dict:
    return _make_sqs_event(
        [_envelope("AssetMovedToTrash", {"tenant_id": _TENANT_ID, "asset_id": asset_id})]
    )


def _asset_link_row(asset_id: str, created_at: str, relationship_id: str) -> dict:
    """A row as ``list_relationships`` returns it for an asset→entity link."""
    return {
        "relationship_id": relationship_id,
        "relationship_type": "depicts",
        "source_id": asset_id,
        "source_type": "asset",
        "target_id": "e-1",
        "target_type": "person",
        "created_at": created_at,
    }


def _snapshot(asset_id: str, *, status: str = "active") -> dict:
    """The assets API's link snapshot of one asset."""
    return {
        "display": {
            "title": "Shot",
            "subtitle": None,
            "thumbnail": f"/media/thumb/{asset_id}.jpg",
            "type": "image",
            "tombstone": status in {"trashed", "purging", "deleted"},
            "status": status,
        },
        "predicates": {},
    }


class TestTombstoneRepointsPrimary:
    """AssetMovedToTrash / AssetPermanentlyDeleted → re-point affected primaries."""

    def test_promotes_oldest_live_remaining_link(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter(["e-1"])
        mock_repository.get.return_value = {
            "entity_id": "e-1",
            "primary_asset_id": "a-dead",
            "status": "active",
        }
        mock_repository.list_relationships.return_value = [
            _asset_link_row("a-dead", "2026-01-01T00:00:00+00:00", "rel-1"),
            _asset_link_row("a-live", "2026-01-02T00:00:00+00:00", "rel-2"),
        ]
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: _snapshot(aid)

        result = handler(_trash_event("a-dead"), lambda_context)

        assert result["batchItemFailures"] == []
        # The display snapshot is still tombstoned (the pre-existing behavior).
        mock_gateway.tombstone_endpoint.assert_called_once_with(
            _TENANT_ID, "a-dead", "source", status="trashed"
        )
        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-dead", new_asset_id="a-live", ctx=ANY
        )

    def test_skips_dead_candidates_and_promotes_the_first_live_one(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """An asset trashed EARLIER (never re-pointed, it was not primary then)
        must not be promoted now; nor may a fabricated id with no asset doc."""
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter(["e-1"])
        mock_repository.get.return_value = {"entity_id": "e-1", "primary_asset_id": "a-dead"}
        mock_repository.list_relationships.return_value = [
            _asset_link_row("a-dead", "2026-01-01T00:00:00+00:00", "rel-1"),
            _asset_link_row("a-trashed-earlier", "2026-01-02T00:00:00+00:00", "rel-2"),
            _asset_link_row("a-fabricated", "2026-01-03T00:00:00+00:00", "rel-3"),
            _asset_link_row("a-live", "2026-01-04T00:00:00+00:00", "rel-4"),
        ]
        docs = {
            "a-trashed-earlier": _snapshot("a-trashed-earlier", status="deleted"),
            "a-live": _snapshot("a-live"),
            # a-fabricated: no document at all (purged, or an id that never existed)
        }
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: docs.get(aid)

        handler(_trash_event("a-dead"), lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-dead", new_asset_id="a-live", ctx=ANY
        )

    def test_clears_when_no_live_candidate_remains(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter(["e-1"])
        mock_repository.get.return_value = {"entity_id": "e-1", "primary_asset_id": "a-dead"}
        mock_repository.list_relationships.return_value = [
            _asset_link_row("a-dead", "2026-01-01T00:00:00+00:00", "rel-1"),
        ]
        mock_assets.fetch_link_snapshot.return_value = None

        handler(_trash_event("a-dead"), lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-dead", new_asset_id=None, ctx=ANY
        )

    def test_never_promotes_the_tombstoned_asset_itself_even_if_its_doc_reads_live(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """Cross-domain ordering: this worker can consume the trash event BEFORE
        the assets indexer flips the search doc to status=deleted. The event is
        the truth here — the asset is excluded by id, not by its doc's status."""
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter(["e-1"])
        mock_repository.get.return_value = {"entity_id": "e-1", "primary_asset_id": "a-dead"}
        mock_repository.list_relationships.return_value = [
            _asset_link_row("a-dead", "2026-01-01T00:00:00+00:00", "rel-1"),
        ]
        # The doc still reads active — the indexer hasn't caught up.
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: _snapshot(aid)

        handler(_trash_event("a-dead"), lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-dead", new_asset_id=None, ctx=ANY
        )

    def test_entities_whose_primary_is_a_different_asset_are_untouched(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter(["e-1", "e-2"])
        items = {
            "e-1": {"entity_id": "e-1", "primary_asset_id": "a-other"},
            "e-2": {"entity_id": "e-2"},  # no primary at all
        }
        mock_repository.get.side_effect = lambda _t, eid: items.get(eid)

        result = handler(_trash_event("a-dead"), lambda_context)

        assert result["batchItemFailures"] == []
        mock_repository.repoint_primary_asset.assert_not_called()
        mock_repository.list_relationships.assert_not_called()

    def test_one_entity_failing_does_not_skip_the_rest_but_fails_the_record(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """Per-entity failures are collected: the healthy entity is still
        re-pointed, and the record fails so SQS retries (every step is
        idempotent — the conditional writes no-op on the second pass). With a
        single-record batch, powertools surfaces the all-failed batch as
        ``BatchProcessingError``."""
        from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter(["e-boom", "e-ok"])

        def _get(_t, eid):
            if eid == "e-boom":
                raise RuntimeError("dynamo hiccup")
            return {"entity_id": eid, "primary_asset_id": "a-dead"}

        mock_repository.get.side_effect = _get
        mock_repository.list_relationships.return_value = [
            _asset_link_row("a-dead", "2026-01-01T00:00:00+00:00", "rel-1"),
        ]
        mock_assets.fetch_link_snapshot.return_value = None

        with pytest.raises(BatchProcessingError):
            handler(_trash_event("a-dead"), lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-ok", expected_asset_id="a-dead", new_asset_id=None, ctx=ANY
        )

    def test_purge_takes_the_same_path_as_trash(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.return_value = iter([])
        event = _make_sqs_event(
            [_envelope("AssetPermanentlyDeleted", {"tenant_id": _TENANT_ID, "asset_id": "a-gone"})]
        )

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_gateway.tombstone_endpoint.assert_called_once_with(
            _TENANT_ID, "a-gone", "source", status="gone"
        )
        mock_gateway.iter_distinct_ids.assert_called_once()


class TestRestoreRefillsPrimary:
    """AssetRestoredFromTrash → conditional re-fill of cleared primary slots."""

    def test_refills_every_linked_entity_via_the_conditional_write(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-back")
        mock_gateway.iter_distinct_ids.return_value = iter(["e-1", "e-2"])

        event = _make_sqs_event(
            [_envelope("AssetRestoredFromTrash", {"tenant_id": _TENANT_ID, "asset_id": "a-back"})]
        )
        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # The refresh leg still runs (pre-existing behavior).
        mock_gateway.update_asset_source.assert_called_once()
        # The conditional write is the guard: entities that kept or re-chose a
        # primary in the meantime are untouched by construction.
        assert mock_repository.set_primary_asset_if_absent.call_args_list == [
            call(_TENANT_ID, "e-1", "a-back", ctx=ANY),
            call(_TENANT_ID, "e-2", "a-back", ctx=ANY),
        ]

    def test_other_refresh_events_do_not_touch_primaries(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1")
        event = _make_sqs_event(
            [_envelope("AssetMetadataUpdated", {"tenant_id": _TENANT_ID, "asset_id": "a-1"})]
        )

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_repository.set_primary_asset_if_absent.assert_not_called()


class TestReconcilePrimaryAssets:
    """Direct-invoke repair sweep — the healer for the best-effort event hooks."""

    def _wire_scan(self, mock_repository, forwards: list[dict]):
        mock_repository.scan_relationships.return_value = (forwards, None)

    @staticmethod
    def _forward_asset_link(
        asset_id: str, entity_id: str, created_at: str, relationship_id: str
    ) -> dict:
        """A forward ``REL#`` row: source = asset, target = entity."""
        return {
            "relationship_id": relationship_id,
            "relationship_type": "depicts",
            "source_id": asset_id,
            "source_type": "asset",
            "target_id": entity_id,
            "target_type": "person",
            "created_at": created_at,
        }

    def test_requires_tenant_id(self, mock_repository, mock_gateway, mock_assets, lambda_context):
        from workers.project_read_plane.handler import handler

        with pytest.raises(ValueError, match="tenant_id"):
            handler({"reconcile_primary_assets": {}}, lambda_context)

    def test_assigns_absent_primary_from_oldest_live_link(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """The stranded case: the link-create auto-assign failed silently and
        nothing ever healed it — the single-image entity showed a monogram
        indefinitely."""
        from workers.project_read_plane.handler import handler

        self._wire_scan(
            mock_repository,
            [
                self._forward_asset_link("a-new", "e-1", "2026-02-01T00:00:00+00:00", "rel-2"),
                self._forward_asset_link("a-old", "e-1", "2026-01-01T00:00:00+00:00", "rel-1"),
            ],
        )
        mock_repository.get.return_value = {"entity_id": "e-1", "status": "active"}
        mock_repository.set_primary_asset_if_absent.return_value = True
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: _snapshot(aid)

        result = handler({"reconcile_primary_assets": {"tenant_id": _TENANT_ID}}, lambda_context)

        mock_repository.set_primary_asset_if_absent.assert_called_once_with(
            _TENANT_ID, "e-1", "a-old", ctx=ANY
        )
        assert result["assigned"] == 1
        assert result["repointed"] == 0

    def test_repoints_a_dead_primary_to_the_oldest_other_live_link(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """The fabricated-id case: a bogus asset id occupied the slot (link
        creation checks no asset existence by design) — re-point to a real one."""
        from workers.project_read_plane.handler import handler

        self._wire_scan(
            mock_repository,
            [
                self._forward_asset_link("a-bogus", "e-1", "2026-01-01T00:00:00+00:00", "rel-1"),
                self._forward_asset_link("a-real", "e-1", "2026-01-02T00:00:00+00:00", "rel-2"),
            ],
        )
        mock_repository.get.return_value = {"entity_id": "e-1", "primary_asset_id": "a-bogus"}
        mock_repository.repoint_primary_asset.return_value = True
        docs = {"a-real": _snapshot("a-real")}
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: docs.get(aid)

        result = handler({"reconcile_primary_assets": {"tenant_id": _TENANT_ID}}, lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-bogus", new_asset_id="a-real", ctx=ANY
        )
        assert result["repointed"] == 1

    def test_repoints_an_unlinked_primary(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """The failed-unlink-re-point case: the primary is live but no longer
        among the entity's links."""
        from workers.project_read_plane.handler import handler

        self._wire_scan(
            mock_repository,
            [self._forward_asset_link("a-linked", "e-1", "2026-01-02T00:00:00+00:00", "rel-2")],
        )
        mock_repository.get.return_value = {"entity_id": "e-1", "primary_asset_id": "a-unlinked"}
        mock_repository.repoint_primary_asset.return_value = True
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: _snapshot(aid)

        result = handler({"reconcile_primary_assets": {"tenant_id": _TENANT_ID}}, lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-unlinked", new_asset_id="a-linked", ctx=ANY
        )
        assert result["repointed"] == 1

    def test_clears_when_nothing_live_remains(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        self._wire_scan(
            mock_repository,
            [self._forward_asset_link("a-dead", "e-1", "2026-01-01T00:00:00+00:00", "rel-1")],
        )
        mock_repository.get.return_value = {"entity_id": "e-1", "primary_asset_id": "a-dead"}
        mock_repository.repoint_primary_asset.return_value = True
        mock_assets.fetch_link_snapshot.return_value = None

        result = handler({"reconcile_primary_assets": {"tenant_id": _TENANT_ID}}, lambda_context)

        mock_repository.repoint_primary_asset.assert_called_once_with(
            _TENANT_ID, "e-1", expected_asset_id="a-dead", new_asset_id=None, ctx=ANY
        )
        assert result["cleared"] == 1

    def test_healthy_entities_and_deleted_entities_are_untouched(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        self._wire_scan(
            mock_repository,
            [
                self._forward_asset_link("a-1", "e-healthy", "2026-01-01T00:00:00+00:00", "rel-1"),
                self._forward_asset_link("a-2", "e-deleted", "2026-01-01T00:00:00+00:00", "rel-2"),
            ],
        )
        items = {
            "e-healthy": {"entity_id": "e-healthy", "primary_asset_id": "a-1"},
            "e-deleted": {"entity_id": "e-deleted", "status": "deleted"},
        }
        mock_repository.get.side_effect = lambda _t, eid: items.get(eid)
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: _snapshot(aid)

        result = handler({"reconcile_primary_assets": {"tenant_id": _TENANT_ID}}, lambda_context)

        mock_repository.set_primary_asset_if_absent.assert_not_called()
        mock_repository.repoint_primary_asset.assert_not_called()
        assert result["entities_examined"] == 1  # the deleted entity is skipped
        assert result["assigned"] == result["repointed"] == result["cleared"] == 0

    def test_lost_conditional_writes_are_not_counted_as_healed(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """A lost condition means a concurrent writer (event hook or human PUT)
        already fixed the entity — the sweep must not claim the heal."""
        from workers.project_read_plane.handler import handler

        self._wire_scan(
            mock_repository,
            [self._forward_asset_link("a-1", "e-1", "2026-01-01T00:00:00+00:00", "rel-1")],
        )
        mock_repository.get.return_value = {"entity_id": "e-1"}
        mock_repository.set_primary_asset_if_absent.return_value = False
        mock_assets.fetch_link_snapshot.side_effect = lambda _t, aid, _fields: _snapshot(aid)

        result = handler({"reconcile_primary_assets": {"tenant_id": _TENANT_ID}}, lambda_context)

        assert result["assigned"] == 0
