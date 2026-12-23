"""Unit tests for the project_namespace_eligibility worker.

The worker projects a segment-plane ``BlockVersionPublished`` into the lane's eligibility
row in the Asset table. It must: write the row for a segment-plane block, write nothing for
an asset-plane one, ignore every other detail-type, and report an unidentifiable lane as a
batch item failure.
"""

import json
import os
from unittest.mock import patch

import pytest

# boto3 resource creation (AssetRepository at import time) needs a region.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from workers.project_namespace_eligibility import handler as worker  # noqa: E402

_TENANT = "t-123"


def _record(detail: dict, *, detail_type: str = "BlockVersionPublished", message_id: str = "m1"):
    body = {
        "source": "media-lake.schema",
        "detail-type": detail_type,
        "detail": detail,
    }
    return {"messageId": message_id, "body": json.dumps(body)}


def _sqs_event(detail: dict, *, detail_type: str = "BlockVersionPublished", message_id: str = "m1"):
    return {"Records": [_record(detail, detail_type=detail_type, message_id=message_id)]}


@pytest.fixture
def repo():
    with patch.object(worker, "_repository") as mock_repo:
        mock_repo.put_namespace_eligibility.return_value = True
        yield mock_repo


def _block_detail(**overrides) -> dict:
    detail = {
        "tenant_id": _TENANT,
        "block_id": "blk-scenes-mood",
        "namespace": "scenes.mood",
        "version": "1.0.0",
        "major": 1,
        "minor": 0,
        "patch": 0,
        "publish_seq": 1,
        "plane": "segment",
        "queryable_fields": ["mood", "intensity"],
        "mapping": {
            "properties": {
                "mood": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                "intensity": {"type": "integer"},
            }
        },
    }
    detail.update(overrides)
    return detail


def _block_event(**overrides):
    return _sqs_event(_block_detail(**overrides), detail_type="BlockVersionPublished")


class TestASegmentPlaneBlockPublishOpensTheLane:
    """Without this row every piece of a lane can be in place — mapping applied, fields
    bound, profile enabled — and the segment indexer still refuses every row with
    `NamespaceEligibilityUnknown`."""

    def test_it_writes_an_indexed_eligibility_row(self, repo, lambda_context):
        repo.put_namespace_eligibility.return_value = True
        worker.handler(_block_event(), lambda_context)

        repo.put_namespace_eligibility.assert_called_once()
        tenant, row = repo.put_namespace_eligibility.call_args.args
        assert tenant == _TENANT
        assert row["namespace"] == "scenes.mood"
        assert row["scope"] == "asset"
        assert row["grain"] == "segment"
        assert row["is_eligible"] is True
        assert row["is_indexed"] is True
        assert row["not_indexed_reason"] is None

    def test_text_fields_come_from_the_mapping_not_the_declaration(self, repo, lambda_context):
        """The mapping is what the index can actually serve. A declaration-derived answer
        could report a lane retrievable while its only text leaf came out a `keyword`."""
        repo.put_namespace_eligibility.return_value = True
        worker.handler(_block_event(), lambda_context)

        _, row = repo.put_namespace_eligibility.call_args.args
        assert row["text_fields"] == ["mood"]
        assert row["queryable_fields"] == ["intensity", "mood"]

    def test_a_keyword_only_block_is_eligible_but_not_indexed(self, repo, lambda_context):
        """A lane with queryable keywords but no analyzed surface can never be retrieved by a
        lexical channel, so its rows could only narrow a candidate set they cannot join."""
        repo.put_namespace_eligibility.return_value = True
        worker.handler(
            _block_event(mapping={"properties": {"region": {"type": "keyword"}}}),
            lambda_context,
        )

        _, row = repo.put_namespace_eligibility.call_args.args
        assert row["is_eligible"] is True
        assert row["is_indexed"] is False
        assert "no retrieval text surface" in row["not_indexed_reason"]

    def test_no_schema_pointer_is_written(self, repo, lambda_context):
        """A block mints no `(schemaId, major)` pointer: a block reaches an asset through a
        profile mount, which the Schema Service resolves."""
        repo.put_namespace_eligibility.return_value = True
        worker.handler(_block_event(), lambda_context)

        repo.upsert_schema_pointer.assert_not_called()

    def test_an_asset_plane_block_writes_a_row_that_is_not_a_gate(self, repo, lambda_context):
        """An asset-plane row carries the named fields, the open flag and the loose-blob switch
        for the asset indexer; it is not a segment lane, so it is neither eligible nor indexed."""
        worker.handler(
            _block_event(
                plane="asset",
                scope="asset",
                open=True,
                loose_blob_index=True,
                field_types={"mood": "string", "intensity": "integer"},
            ),
            lambda_context,
        )

        row = repo.put_namespace_eligibility.call_args.args[1]
        assert row["field_types"] == {"mood": "string", "intensity": "integer"}
        assert row["open"] is True and row["loose_blob_index"] is True
        assert row["is_eligible"] is False and row["is_indexed"] is False

    @pytest.mark.parametrize("scope", ["entity", "relationship", "collection"])
    def test_a_block_of_another_scope_writes_nothing(self, repo, lambda_context, scope):
        worker.handler(_block_event(plane="asset", scope=scope), lambda_context)

        repo.put_namespace_eligibility.assert_not_called()

    def test_a_settings_change_moves_the_switch_in_place(self, repo, lambda_context):
        repo.set_namespace_loose_blob_index.return_value = True
        detail = {
            "tenant_id": _TENANT,
            "namespace": "acme.editorial",
            "scope": "asset",
            "publish_seq": 7,
            "changed": ["loose_blob_index"],
            "loose_blob_index": True,
        }
        result = worker.handler(
            _sqs_event(detail, detail_type="BlockSettingsUpdated"), lambda_context
        )

        assert result["batchItemFailures"] == []
        repo.set_namespace_loose_blob_index.assert_called_once_with(
            _TENANT, "acme.editorial", enabled=True, revision=7
        )

    def test_a_settings_change_of_another_scope_is_ignored(self, repo, lambda_context):
        detail = {
            "tenant_id": _TENANT,
            "namespace": "entity.person",
            "scope": "entity",
            "publish_seq": 7,
            "loose_blob_index": True,
        }
        worker.handler(_sqs_event(detail, detail_type="BlockSettingsUpdated"), lambda_context)

        repo.set_namespace_loose_blob_index.assert_not_called()

    @pytest.mark.parametrize("bad", [{"namespace": ""}, {"tenant_id": ""}])
    def test_an_unidentifiable_lane_fails_the_record(self, repo, lambda_context, bad):
        """Paired with a good record so the batch has a survivor — Powertools raises
        BatchProcessingError only when EVERY record fails."""
        repo.put_namespace_eligibility.return_value = True
        event = {
            "Records": [
                _record(_block_detail(), message_id="ok"),
                _record(
                    _block_detail(**bad),
                    detail_type="BlockVersionPublished",
                    message_id="bad",
                ),
            ]
        }
        response = worker.handler(event, lambda_context)
        assert response["batchItemFailures"] == [{"itemIdentifier": "bad"}]

    def test_the_revision_is_the_blocks_publish_seq(self, repo, lambda_context):
        """A minor of major 3 must outrank the row major 3's first publish wrote, which a key
        built from the major alone could not do."""
        repo.put_namespace_eligibility.return_value = True
        worker.handler(
            _block_event(major=3, minor=1, version="3.1.0", publish_seq=7), lambda_context
        )

        _, row = repo.put_namespace_eligibility.call_args.args
        assert row["revision"] == 7


class TestOnlyTheBlockPublishIsConsumed:
    @pytest.mark.parametrize(
        "detail_type", ["SchemaVersionPublished", "BlockDeprecated", "BlockVersionArchived"]
    )
    def test_every_other_detail_type_writes_nothing(self, repo, lambda_context, detail_type):
        response = worker.handler(
            _sqs_event(_block_detail(), detail_type=detail_type), lambda_context
        )
        assert response["batchItemFailures"] == []
        repo.put_namespace_eligibility.assert_not_called()
        repo.upsert_schema_pointer.assert_not_called()

    def test_a_stale_rejection_is_not_a_batch_failure(self, repo, lambda_context):
        repo.put_namespace_eligibility.return_value = False
        response = worker.handler(_block_event(), lambda_context)
        assert response["batchItemFailures"] == []

    def test_a_repository_error_is_a_batch_failure(self, repo, lambda_context):
        repo.put_namespace_eligibility.side_effect = [True, RuntimeError("throttled")]
        event = {
            "Records": [
                _record(_block_detail(), message_id="ok"),
                _record(_block_detail(), message_id="bad"),
            ]
        }
        response = worker.handler(event, lambda_context)
        assert response["batchItemFailures"] == [{"itemIdentifier": "bad"}]
