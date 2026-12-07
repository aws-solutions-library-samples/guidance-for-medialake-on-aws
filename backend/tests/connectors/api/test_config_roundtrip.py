"""A connector's settings round-trip verbatim: stored, served and updated under the
declared names (live-source-connector).

The settings are the user's data. They are never snake-cased into DynamoDB nor
camelCased onto the wire, so a key a type declares — or a key inside a free-form map —
comes back exactly as it went in. The platform's own nested attributes keep their
snake_case storage.
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock

from connectors.api.models import ConnectorSummary, QueueStats
from connectors.api.repository import ConnectorRepository, _dynamodb_to_native
from shared_utilities import json_response, to_camel_case_dict

SETTINGS = {
    "bucketName": "media-bucket",
    "prefixFilter": {"include": ["media/"], "exclude": ["media/tmp/"]},
    "maxConcurrency": 5,
    # A free-form map's keys are the user's: they must survive in both directions.
    "labels": {"cost_centre": "news", "team_id": "a"},
    "ratio": 0.5,
}

#: What the route serves verbatim (handler.CONNECTOR_PRESERVE_KEYS).
PRESERVE = frozenset({"config", "configSchema", "sourceConfigSchema", "default", "defaults"})


def _repository() -> ConnectorRepository:
    repository = object.__new__(ConnectorRepository)
    repository._connectors_table = MagicMock()
    return repository


class TestStorage:
    def test_create_stores_the_settings_verbatim(self):
        repository = _repository()
        # No connector is registered on the bucket yet.
        repository._connectors_table.get_item.return_value = {}

        item = repository.create_connector(
            "tenant-1",
            {"name": "S3", "connector_type": "s3", "config": SETTINGS},
            "user-1",
        )

        # The record is written in one transaction with its storage registration (and
        # any outbox rows); the first item is the record.
        transact = repository._connectors_table.meta.client.transact_write_items
        stored = transact.call_args.kwargs["TransactItems"][0]["Put"]["Item"]
        assert stored["config"]["prefixFilter"] == {
            "include": ["media/"],
            "exclude": ["media/tmp/"],
        }
        assert stored["config"]["labels"] == {"cost_centre": "news", "team_id": "a"}
        # DynamoDB takes no floats; what the caller gets back is plain JSON again.
        assert stored["config"]["ratio"] == Decimal("0.5")
        assert item["config"] == SETTINGS
        assert stored["ownership"] == "customer"
        # Nothing per type is written beside the settings.
        assert not {"bucket_name", "prefix_filter", "tams_config", "upload_permission"} & set(
            stored
        )

    def test_update_stores_the_settings_verbatim_and_platform_maps_snake_cased(self):
        repository = _repository()
        repository._connectors_table.update_item.return_value = {"Attributes": {}}

        repository.update_connector(
            "tenant-1",
            "connector-1",
            {"config": SETTINGS, "health_check": {"lastCheck": "now", "score": 0.9}},
            "user-1",
        )

        request = repository._connectors_table.update_item.call_args.kwargs
        values = request["ExpressionAttributeValues"]
        assert values[":val_config"]["labels"] == {"cost_centre": "news", "team_id": "a"}
        assert values[":val_config"]["prefixFilter"]["include"] == ["media/"]
        assert values[":val_health_check"] == {"last_check": "now", "score": Decimal("0.9")}
        assert request["ExpressionAttributeNames"]["#config"] == "config"

    def test_dynamodb_numbers_return_as_native_json_numbers(self):
        native = _dynamodb_to_native({"config": {"n": Decimal("15"), "r": Decimal("1.5")}})
        assert native == {"config": {"n": 15, "r": 1.5}}
        assert type(native["config"]["n"]) is int

    def test_explicit_none_removes_an_optional_stored_field(self):
        repository = _repository()
        repository._connectors_table.update_item.return_value = {"Attributes": {"status": "active"}}

        repository.update_connector(
            "tenant-1",
            "connector-1",
            {"status": "active", "status_message": None},
            "user-1",
        )

        request = repository._connectors_table.update_item.call_args.kwargs
        assert request["UpdateExpression"].endswith(" REMOVE status_message")
        assert ":val_status_message" not in request["ExpressionAttributeValues"]


class TestTheWire:
    def test_the_settings_are_served_verbatim(self):
        summary = ConnectorSummary(
            connectorId="c1",
            name="n",
            connectorType="s3",
            status="active",
            config=SETTINGS,
            createdAt="2026-07-09T00:00:00Z",
        ).model_dump(mode="json", exclude_none=True)

        body = json.loads(json_response(summary, preserve_keys=PRESERVE).body)

        assert body["data"]["config"] == SETTINGS
        assert body["data"]["connectorId"] == "c1"

    def test_without_preservation_the_users_keys_would_be_rewritten(self):
        """Why the routes pass ``preserve_keys``: the API's camelCasing is recursive."""
        assert to_camel_case_dict({"config": SETTINGS})["config"]["labels"] == {
            "costCentre": "news",
            "teamId": "a",
        }


class TestQueueStatsRoundTrip:
    """Stamped snake_case queue_stats round-trip into the camelCase QueueStats model."""

    STORED_STATS = {
        "queue_depth": 12,
        "sqs_dlq_depth": 1,
        "lambda_dlq_depth": 2,
        "human_review_pending": 3,
        "sampled_at": "2026-07-20T00:00:00+00:00",
    }

    def test_queue_stats_survive_camelize(self):
        qs = QueueStats(**to_camel_case_dict(self.STORED_STATS))
        assert (qs.queueDepth, qs.sqsDlqDepth, qs.lambdaDlqDepth, qs.humanReviewPending) == (
            12,
            1,
            2,
            3,
        )

    def test_absent_stats_serialize_as_missing(self):
        dumped = ConnectorSummary(
            connectorId="c1",
            name="n",
            connectorType="s3",
            status="active",
            createdAt="2026-07-09T00:00:00Z",
        ).model_dump(mode="json", exclude_none=True)
        assert "queueStats" not in dumped  # absent until the first sample lands
