"""``/search/providers``: region gating, singleton, accepted-not-completed mutations.

The store is moto DynamoDB (the real singleton transaction); the event bus is a
captured list. The worker is NOT in the loop — these tests are about what the
handler records and publishes, which is the whole of its contract.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    ProviderResources,
    ProviderStatus,
    SearchProvider,
)
from moto import mock_aws

from shared_utilities import EventTypes

TABLE = "search-config-test"
_ROUTE = "routes.providers"


def _api_event(method: str, path: str, body: dict | None = None, path_params: dict | None = None):
    resource = path
    for key, value in (path_params or {}).items():
        resource = resource.replace(value, f"{{{key}}}")
    return {
        "httpMethod": method,
        "path": path,
        "resource": resource,
        "pathParameters": path_params,
        "queryStringParameters": {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": resource,
        },
        "stageVariables": None,
    }


@pytest.fixture
def wired(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("SEARCH_CONFIG_TABLE_NAME", TABLE)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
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
        from infra import provider_store

        provider_store._dynamodb = None
        provider_store._client = None
        import handler  # noqa: F401 - registers routes

        published: list = []
        with (
            patch(f"{_ROUTE}.get_current_context") as ctx_fn,
            patch(
                f"{_ROUTE}.publish_event", side_effect=lambda e, **_: published.append(e) or "id"
            ),
        ):
            ctx = MagicMock()
            ctx.tenant_id = "t-1"
            ctx.user_id = "u-1"
            ctx.has_permission.return_value = True
            ctx_fn.return_value = ctx
            yield provider_store, published
        provider_store._dynamodb = None
        provider_store._client = None


def _resolve(event):
    from handler import app

    response = app.resolve(event, None)
    return response["statusCode"], json.loads(response["body"]) if response.get("body") else {}


def _seed(store, **overrides) -> SearchProvider:
    base = {
        "tenant_id": "t-1",
        "provider_id": "sp-1",
        "kind": PROVIDER_BEDROCK_MANAGED_KB,
        "name": "Marengo KB",
        "region": "us-east-1",
        "created_at": "2026-09-17T00:00:00+00:00",
        "updated_at": "2026-09-17T00:00:00+00:00",
    }
    base.update(overrides)
    return store.create_provider(SearchProvider(**base))


class TestList:
    def test_empty_tenant_reports_availability(self, wired):
        status, body = _resolve(_api_event("GET", "/search/providers"))
        assert status == 200
        assert body["data"]["items"] == []
        availability = body["meta"]["summary"]["availability"]
        assert availability["available"] is True
        assert availability["kind"] == PROVIDER_BEDROCK_MANAGED_KB
        assert body["meta"]["summary"]["limits"]["maxProvidersPerTenant"] == 1

    def test_unsupported_region_is_reported_with_a_reason(self, wired, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "us-west-2")
        _, body = _resolve(_api_event("GET", "/search/providers"))
        availability = body["meta"]["summary"]["availability"]
        assert availability["available"] is False
        assert availability["region"] == "us-west-2"
        assert availability["reason"]

    def test_lists_the_tenants_provider_in_camel_case(self, wired):
        store, _ = wired
        _seed(
            store,
            status=ProviderStatus.READY,
            resources=ProviderResources(knowledge_base_id="KB1", documents_indexed=3),
        )
        _, body = _resolve(_api_event("GET", "/search/providers"))
        item = body["data"]["items"][0]
        assert item["providerId"] == "sp-1"
        assert item["status"] == "ready"
        assert item["queryable"] is True
        assert item["resources"]["knowledgeBaseId"] == "KB1"
        assert item["sync"]["documentsIndexed"] == 3
        assert item["settings"]["videoSegmentation"] == {"method": "dynamic", "durationSec": 4}


class TestCreate:
    def test_accepts_writes_provisioning_and_publishes(self, wired):
        store, published = wired
        status, body = _resolve(
            _api_event(
                "POST",
                "/search/providers",
                {"name": "Marengo KB", "videoSegmentation": {"method": "fixed", "durationSec": 6}},
            )
        )
        assert status == 202
        data = body["data"]
        assert data["status"] == "provisioning"
        assert data["region"] == "us-east-1"
        assert data["settings"]["videoSegmentation"] == {"method": "fixed", "durationSec": 6}
        assert data["settings"]["audioSegmentation"] == {"method": "dynamic", "durationSec": 4}
        assert data["settings"]["includeImages"] is True
        assert data["settings"]["rerank"] == "none"
        stored = store.get_provider("t-1", data["providerId"])
        assert stored is not None and stored.created_by == "u-1"
        assert [e.detail_type for e in published] == [EventTypes.SEARCH_PROVIDER_REQUESTED]
        assert published[0].provider_id == data["providerId"]

    def test_unsupported_region_is_refused_and_nothing_is_written(self, wired, monkeypatch):
        """A disabled button is not an access control."""
        store, published = wired
        monkeypatch.setenv("AWS_REGION", "eu-central-1")
        status, body = _resolve(_api_event("POST", "/search/providers", {"name": "x"}))
        assert status == 400
        assert body["error"]["code"] == "UNSUPPORTED_REGION"
        assert store.list_providers("t-1") == []
        assert published == []

    def test_second_provider_is_a_409_and_publishes_nothing(self, wired):
        store, published = wired
        _seed(store)
        status, body = _resolve(_api_event("POST", "/search/providers", {"name": "another"}))
        assert status == 409
        assert body["error"]["code"] == "PROVIDER_EXISTS"
        assert published == []

    @pytest.mark.parametrize(
        ("body", "code"),
        [
            ({"name": ""}, "INVALID_NAME"),
            ({"name": "x", "videoSegmentation": {"durationSec": 99}}, "INVALID_SEGMENTATION"),
            ({"name": "x", "audioSegmentation": {"method": "random"}}, "INVALID_SEGMENTATION"),
            ({"name": "x", "rerank": "amazon"}, "INVALID_RERANK"),
            ({"name": "x", "retrieveDepth": 0}, "INVALID_RETRIEVE_DEPTH"),
            ({"name": "x", "kind": "coactive"}, "UNKNOWN_PROVIDER_KIND"),
        ],
    )
    def test_invalid_bodies_are_400_with_stable_codes(self, wired, body, code):
        store, published = wired
        status, resp = _resolve(_api_event("POST", "/search/providers", body))
        assert status == 400, resp
        assert resp["error"]["code"] == code
        assert store.list_providers("t-1") == [] and published == []


class TestGetDeleteSync:
    def test_get_returns_the_row_and_404s_when_absent(self, wired):
        store, _ = wired
        _seed(store)
        status, body = _resolve(
            _api_event("GET", "/search/providers/sp-1", path_params={"provider_id": "sp-1"})
        )
        assert status == 200 and body["data"]["providerId"] == "sp-1"
        status, _ = _resolve(
            _api_event("GET", "/search/providers/nope", path_params={"provider_id": "nope"})
        )
        assert status == 404

    def test_delete_marks_deleting_keeps_the_slot_and_publishes(self, wired):
        store, published = wired
        _seed(
            store, status=ProviderStatus.READY, resources=ProviderResources(knowledge_base_id="KB1")
        )
        status, body = _resolve(
            _api_event("DELETE", "/search/providers/sp-1", path_params={"provider_id": "sp-1"})
        )
        assert status == 202
        assert body["data"]["status"] == "deleting"
        assert store.get_provider("t-1", "sp-1").status is ProviderStatus.DELETING
        assert store.get_active_provider_id("t-1") == "sp-1"  # slot held until the KB is gone
        assert [e.detail_type for e in published] == [EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED]

    def test_delete_is_idempotent_while_deleting(self, wired):
        store, published = wired
        _seed(store, status=ProviderStatus.DELETING)
        status, _ = _resolve(
            _api_event("DELETE", "/search/providers/sp-1", path_params={"provider_id": "sp-1"})
        )
        assert status == 202
        assert store.get_provider("t-1", "sp-1").revision == 1  # no pointless rewrite
        assert len(published) == 1

    def test_sync_on_a_ready_provider_publishes(self, wired):
        store, published = wired
        _seed(
            store, status=ProviderStatus.READY, resources=ProviderResources(knowledge_base_id="KB1")
        )
        status, _ = _resolve(
            _api_event("POST", "/search/providers/sp-1/sync", path_params={"provider_id": "sp-1"})
        )
        assert status == 202
        assert [e.detail_type for e in published] == [EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED]
        assert published[0].performed_by == "u-1"

    @pytest.mark.parametrize(
        ("status", "code"),
        [
            (ProviderStatus.PROVISIONING, "PROVIDER_NOT_READY"),
            (ProviderStatus.FAILED, "PROVIDER_NOT_SYNCABLE"),
            (ProviderStatus.DELETING, "PROVIDER_NOT_SYNCABLE"),
        ],
    )
    def test_sync_is_refused_when_it_cannot_run(self, wired, status, code):
        store, published = wired
        _seed(store, status=status)
        http, body = _resolve(
            _api_event("POST", "/search/providers/sp-1/sync", path_params={"provider_id": "sp-1"})
        )
        assert http == 409 and body["error"]["code"] == code
        assert published == []


class TestStaleStatusIsReconciled:
    """A row stuck on an in-flight job asks the worker to check, rather than lying for ever.

    The poll chain is the only thing that learns a job finished. When it stops early the row
    reads IN_PROGRESS indefinitely — on a test deployment 82 indexed documents were reported as 21 with
    "Syncing" on screen after Bedrock had finished. Reads now publish the ordinary sync
    request for a row silent for ten minutes, and the worker's existing reconcile repairs it.
    """

    @staticmethod
    def _stuck(store, *, minutes_ago: int, job_status: str = "IN_PROGRESS"):
        from datetime import UTC, datetime, timedelta

        from domain.search_provider import ProviderResources, ProviderStatus

        stamp = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
        return _seed(
            store,
            status=ProviderStatus.INITIAL_SYNC,
            updated_at=stamp,
            resources=ProviderResources(
                knowledge_base_id="KB1",
                data_source_id="DS1",
                last_ingestion_job_id="JOB1",
                last_ingestion_status=job_status,
            ),
        )

    def test_a_long_silent_in_flight_row_publishes_one_sync_request_on_get(self, wired):
        store, published = wired
        self._stuck(store, minutes_ago=30)
        status, _ = _resolve(
            _api_event("GET", "/search/providers/sp-1", path_params={"provider_id": "sp-1"})
        )
        assert status == 200
        assert [e.detail_type for e in published] == [EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED]
        assert published[0].performed_by == "system:stale-status-reconcile"

    def test_the_list_route_nudges_too(self, wired):
        store, published = wired
        self._stuck(store, minutes_ago=30)
        _resolve(_api_event("GET", "/search/providers"))
        assert [e.detail_type for e in published] == [EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED]

    def test_a_recently_polled_row_is_left_alone(self, wired):
        store, published = wired
        self._stuck(store, minutes_ago=2)
        _resolve(_api_event("GET", "/search/providers/sp-1", path_params={"provider_id": "sp-1"}))
        assert published == []

    def test_a_finished_job_is_never_nudged(self, wired):
        store, published = wired
        self._stuck(store, minutes_ago=600, job_status="COMPLETE")
        _resolve(_api_event("GET", "/search/providers/sp-1", path_params={"provider_id": "sp-1"}))
        assert published == []

    def test_repeated_reads_of_a_stuck_row_nudge_once_per_window(self, wired):
        """Every GET and list of a stuck row used to publish another sync request."""
        store, published = wired
        self._stuck(store, minutes_ago=30)
        get = _api_event("GET", "/search/providers/sp-1", path_params={"provider_id": "sp-1"})
        for _ in range(5):
            _resolve(get)
        _resolve(_api_event("GET", "/search/providers"))
        assert [e.detail_type for e in published] == [EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED]

    def test_the_claim_does_not_conflict_with_the_workers_revisioned_write(self, wired):
        """The stamp is a side attribute: the worker's optimistic write on `revision` must
        still land after a reader nudged."""
        store, _published = wired
        seeded = self._stuck(store, minutes_ago=30)
        _resolve(_api_event("GET", "/search/providers/sp-1", path_params={"provider_id": "sp-1"}))
        current = store.get_provider("t-1", "sp-1")
        assert current.revision == seeded.revision
        store.update_provider(current, expected_revision=current.revision)  # must not raise
