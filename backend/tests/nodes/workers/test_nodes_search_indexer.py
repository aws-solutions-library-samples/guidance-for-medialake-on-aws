"""Node-preset search indexer — row filtering, document mapping, batch failures.

The indexer is the only writer to ``nodes-presets``, so three things have to hold or
the projection silently diverges from DynamoDB:

* it indexes preset POINTER rows and nothing else (version children and node rows
  would corrupt the index's identity space);
* a soft-deleted preset stays indexed carrying ``deleted: true`` — removing it would
  throw away the only thing the tombstone bought;
* a failed record is REPORTED, so the event source retries that record instead of
  discarding the batch.

"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.workers.nodes_search_indexer.handler import (  # noqa: E402
    _is_preset_pointer,
    _process_record,
    to_preset_document,
)

TENANT_PK = "TENANT#tenant-aaaa#NODES"
SYSTEM_PK = "SYSTEM#NODES"
POINTER_SK = "PRESET#mediaconvert-submit#web-proxy"
VERSION_SK = "PRESET#mediaconvert-submit#web-proxy#VERSION#1.0.0"
NODE_SK = "NODE#mediaconvert-submit"


def _row(**overrides):
    row = {
        "preset_id": "web-proxy",
        "node_id": "mediaconvert-submit",
        "name": "Web Proxy",
        "description": "A proxy",
        "icon": "video",
        "origin": "tenant",
        "owner_tenant_id": "tenant-aaaa",
        "tags": ["proxy", "web"],
        "node_version_range": "^2.0.0",
        "target_node_version": "2.0.0",
        "partial": False,
        # DynamoDB hands numbers back as Decimal — OpenSearch wants plain ints.
        "revision": Decimal("3"),
        "latest_version": None,
        "deprecated": False,
        "deleted": False,
        "created_by": "user-1",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
        "configuration": {"codec": "H264"},
    }
    row.update(overrides)
    return row


def _stream_record(event_name: str, pk: str, sk: str, image: dict | None = None):
    """A DynamoDB Streams record in the wire shape (attribute-value encoded)."""

    def encode(value):
        if isinstance(value, bool):
            return {"BOOL": value}
        if isinstance(value, (int, float, Decimal)):
            return {"N": str(value)}
        if isinstance(value, list):
            return {"L": [encode(v) for v in value]}
        if isinstance(value, dict):
            return {"M": {k: encode(v) for k, v in value.items()}}
        if value is None:
            return {"NULL": True}
        return {"S": str(value)}

    record = {
        "eventName": event_name,
        "dynamodb": {
            "Keys": {"PK": {"S": pk}, "SK": {"S": sk}},
            "SequenceNumber": "42",
        },
    }
    if image is not None:
        record["dynamodb"]["NewImage"] = {k: encode(v) for k, v in image.items()}
    return record


class TestRowFiltering:
    @pytest.mark.parametrize(
        ("sk", "expected"),
        [
            (POINTER_SK, True),
            # Immutable bodies nobody searches; indexing them would put several
            # documents in the index for one preset.
            (VERSION_SK, False),
            # Node definitions belong to the `nodes` index, owned by the seeder.
            (NODE_SK, False),
            ("", False),
        ],
    )
    def test_only_preset_pointer_rows_are_indexed(self, sk, expected):
        assert _is_preset_pointer(sk) is expected

    def test_a_version_child_is_skipped_without_touching_the_gateway(self):
        gateway = MagicMock()
        _process_record(_stream_record("INSERT", SYSTEM_PK, VERSION_SK, _row()), gateway)
        gateway.index_preset.assert_not_called()
        gateway.delete_preset.assert_not_called()


class TestDocumentMapping:
    def test_maps_a_row_to_its_document(self):
        doc = to_preset_document(_row(), TENANT_PK, POINTER_SK)
        assert doc["doc_key"] == f"{TENANT_PK}#{POINTER_SK}"
        assert doc["preset_id"] == "web-proxy"
        assert doc["origin"] == "tenant"
        assert doc["owner_tenant_id"] == "tenant-aaaa"
        assert doc["tags"] == ["proxy", "web"]

    def test_decimal_revision_becomes_a_plain_int(self):
        """OpenSearch cannot serialize Decimal; the field is mapped `integer`."""
        doc = to_preset_document(_row(revision=Decimal("7")), TENANT_PK, POINTER_SK)
        assert doc["revision"] == 7
        assert isinstance(doc["revision"], int)

    def test_a_row_predating_a_field_gets_the_domain_default(self):
        """An older row with no `deleted` attribute must read as NOT deleted."""
        row = _row()
        del row["deleted"]
        del row["deprecated"]
        doc = to_preset_document(row, TENANT_PK, POINTER_SK)
        assert doc["deleted"] is False
        assert doc["deprecated"] is False

    def test_configuration_is_carried_for_source_not_dropped(self):
        # Not indexed (enabled: false in the mapping) but must still be in _source so
        # a search hit returns the whole preset.
        doc = to_preset_document(_row(), TENANT_PK, POINTER_SK)
        assert doc["configuration"] == {"codec": "H264"}

    def test_empty_timestamps_become_null_not_empty_string(self):
        """The fields are mapped `date`; "" is not a parseable date."""
        doc = to_preset_document(_row(created_at="", updated_at=""), TENANT_PK, POINTER_SK)
        assert doc["created_at"] is None
        assert doc["updated_at"] is None

    def test_a_system_preset_has_no_owner_tenant(self):
        # This is what makes the shared catalog visible to every tenant.
        doc = to_preset_document(_row(origin="system", owner_tenant_id=None), SYSTEM_PK, POINTER_SK)
        assert doc["owner_tenant_id"] is None
        assert doc["origin"] == "system"

    def test_a_non_dict_copied_from_is_dropped_rather_than_indexed(self):
        doc = to_preset_document(_row(copied_from="corrupt"), TENANT_PK, POINTER_SK)
        assert doc["copied_from"] is None


class TestStreamEvents:
    def test_insert_indexes_the_document(self):
        gateway = MagicMock()
        _process_record(_stream_record("INSERT", TENANT_PK, POINTER_SK, _row()), gateway)
        doc = gateway.index_preset.call_args[0][0]
        assert doc["doc_key"] == f"{TENANT_PK}#{POINTER_SK}"

    def test_a_soft_deleted_preset_stays_INDEXED_carrying_the_flag(self):
        """Removing it would defeat the tombstone.

        The document is what a provenance read resolves to, and every search already
        filters `deleted: false` — so deleting it here would lose the preset's name
        while gaining nothing.
        """
        gateway = MagicMock()
        _process_record(
            _stream_record("MODIFY", TENANT_PK, POINTER_SK, _row(deleted=True)), gateway
        )
        gateway.delete_preset.assert_not_called()
        assert gateway.index_preset.call_args[0][0]["deleted"] is True

    def test_remove_deletes_the_document(self):
        gateway = MagicMock()
        _process_record(_stream_record("REMOVE", TENANT_PK, POINTER_SK), gateway)
        gateway.delete_preset.assert_called_once_with(f"{TENANT_PK}#{POINTER_SK}")

    def test_an_insert_with_no_image_is_skipped_not_crashed(self):
        gateway = MagicMock()
        _process_record(_stream_record("INSERT", TENANT_PK, POINTER_SK, None), gateway)
        gateway.index_preset.assert_not_called()


class TestBatchFailureReporting:
    def _handler(self, monkeypatch, gateway):
        import nodes.workers.nodes_search_indexer.handler as mod

        monkeypatch.setattr(mod, "_get_gateway", lambda: gateway)
        return mod.handler

    def test_a_failing_record_is_reported_so_it_is_retried(self, monkeypatch):
        """Under ReportBatchItemFailures an UNreported exception discards the batch."""
        gateway = MagicMock()
        gateway.index_preset.side_effect = RuntimeError("opensearch down")
        handler = self._handler(monkeypatch, gateway)

        result = handler(
            {"Records": [_stream_record("INSERT", TENANT_PK, POINTER_SK, _row())]},
            MagicMock(),
        )
        assert result["batchItemFailures"] == [{"itemIdentifier": "42"}]

    def test_one_bad_record_does_not_take_the_good_ones_with_it(self, monkeypatch):
        gateway = MagicMock()
        gateway.index_preset.side_effect = [None, RuntimeError("boom"), None]
        handler = self._handler(monkeypatch, gateway)

        records = [
            _stream_record("INSERT", TENANT_PK, "PRESET#n#a", _row(preset_id="a")),
            _stream_record("INSERT", TENANT_PK, "PRESET#n#b", _row(preset_id="b")),
            _stream_record("INSERT", TENANT_PK, "PRESET#n#c", _row(preset_id="c")),
        ]
        result = handler({"Records": records}, MagicMock())

        assert gateway.index_preset.call_count == 3
        assert len(result["batchItemFailures"]) == 1

    def test_a_clean_batch_reports_no_failures(self, monkeypatch):
        gateway = MagicMock()
        handler = self._handler(monkeypatch, gateway)
        result = handler(
            {"Records": [_stream_record("INSERT", TENANT_PK, POINTER_SK, _row())]},
            MagicMock(),
        )
        assert result["batchItemFailures"] == []

    def test_an_empty_event_is_a_no_op(self, monkeypatch):
        gateway = MagicMock()
        handler = self._handler(monkeypatch, gateway)
        assert handler({"Records": []}, MagicMock()) == {"batchItemFailures": []}
