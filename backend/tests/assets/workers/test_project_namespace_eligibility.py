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
        "major": 1,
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

    def test_an_asset_plane_block_writes_nothing(self, repo, lambda_context):
        """The asset indexer has no per-namespace gate to consult, so an asset-plane row
        would be a record nothing reads that implies a gate applies to assets."""
        worker.handler(_block_event(plane="asset"), lambda_context)

        repo.put_namespace_eligibility.assert_not_called()
        repo.upsert_schema_pointer.assert_not_called()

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

    def test_the_revision_keeps_the_packed_scale(self, repo, lambda_context):
        """Packed as ``major.0.0`` so the ordering key keeps the scale of existing rows."""
        repo.put_namespace_eligibility.return_value = True
        worker.handler(_block_event(major=3), lambda_context)

        _, row = repo.put_namespace_eligibility.call_args.args
        assert row["revision"] == 3_000_000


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
