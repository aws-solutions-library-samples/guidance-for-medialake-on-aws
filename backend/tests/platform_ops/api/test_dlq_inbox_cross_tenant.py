"""The inbox reaches every tenant's failures, end to end against moto.

Regression for the operator path the notifications runbook relies on ("replay from
Platform > Observability"): the default views were tenant-partitioned, a tenant-less
request resolved to the unattributed ``PLATFORM`` scope, and an item could only be
opened, replayed or discarded with a ``?tenantId=`` the UI never sent — so every
tenant-attributed failure was invisible and, if found, unactionable.

Driven through the real resolver and the real repository so the event id's key
encoding, the status index and the tenant filter are all exercised together.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from infra.dlq_events_repository import DlqEventsRepository
from moto import mock_aws

from shared_utilities.dlq_events import build_dlq_event_item

TABLE_NAME = "ml2-dev-platform-dlq-events"
REGION = "us-east-1"
MAIN_QUEUE = "ml2-dev-notification-entity-views-bridge"
GROUPS = "/platform/observability/dlq/groups"
EVENTS = "/platform/observability/dlq/events"


def _create_table(resource) -> None:
    resource.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": name, "AttributeType": "S"}
            for name in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK")
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": index,
                "KeySchema": [
                    {"AttributeName": f"{index}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{index}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
            for index in ("GSI1", "GSI2", "GSI3")
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _event(method: str, path: str, query: dict[str, str] | None = None, body: Any = None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "body": json.dumps(body if body is not None else {}) if method == "POST" else None,
        "isBase64Encoded": False,
        "requestContext": {
            "requestId": "test-request",
            "stage": "v1",
            "httpMethod": method,
            "path": f"/v1{path}",
            "resourcePath": path,
            "identity": {"sourceIp": "127.0.0.1"},
            "authorizer": {"principalId": "op-1", "tenantId": "default", "principalType": "USER"},
        },
    }


@pytest.fixture
def inbox(monkeypatch):
    """Real routes over a moto table seeded with failures from two tenants and none."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name=REGION)
        _create_table(dynamodb)
        sqs = boto3.client("sqs", region_name=REGION)
        queue_url = sqs.create_queue(QueueName=MAIN_QUEUE)["QueueUrl"]

        import handler as handler_module
        from routes import dlq as module
        from services import dlq_inbox

        from shared_utilities.request_context import RequestContext

        monkeypatch.setattr(dlq_inbox, "_sqs_client", sqs)
        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        monkeypatch.setattr(
            module,
            "require_observability_access",
            lambda: RequestContext(
                user_id="op-1",
                tenant_id="default",
                permissions=[
                    "platform.observability:read",
                    "platform.observability:replay",
                    "platform.observability:discard",
                ],
            ),
        )
        repository = DlqEventsRepository(TABLE_NAME, dynamodb_resource=dynamodb)
        monkeypatch.setattr(module, "_repository", repository)

        for tenant in ("t-a", "t-b", None):
            repository.upsert(
                build_dlq_event_item(
                    tenant_id=tenant,
                    domain="notifications",
                    dedupe_key=f"evt-{tenant}",
                    failure_class="delivery",
                    error_code="NO_PERMISSIONS",
                    retryability="retryable",
                    severity="CRITICAL",
                    queue_name=f"{MAIN_QUEUE}-dlq",
                    replay_target_url=queue_url,
                    original_message='{"detail-type":"EntityViewPublished"}',
                )
            )

        context = SimpleNamespace(
            function_name="test",
            memory_limit_in_mb=256,
            invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
            aws_request_id="test-request",
            get_remaining_time_in_millis=lambda: 30000,
        )

        def call(method, path, query=None, body=None):
            response = handler_module.app.resolve(_event(method, path, query, body), context)
            return response["statusCode"], json.loads(response["body"] or "{}")

        yield SimpleNamespace(call=call, sqs=sqs, queue_url=queue_url, repository=repository)


def _events(inbox, **query) -> list[dict[str, Any]]:
    status, body = inbox.call("GET", EVENTS, query or None)
    assert status == 200, body
    return body["data"]["items"]


class TestDefaultViewsSpanTenants:
    def test_groups_count_every_tenant(self, inbox):
        status, body = inbox.call("GET", GROUPS)
        assert status == 200, body
        [group] = body["data"]["groups"]
        assert group["count"] == 3
        assert body["data"]["totalItems"] == 3

    def test_events_list_every_tenant(self, inbox):
        assert sorted(item["tenantId"] for item in _events(inbox)) == ["", "t-a", "t-b"]

    def test_tenant_id_narrows_to_one_partition(self, inbox):
        assert [item["tenantId"] for item in _events(inbox, tenantId="t-a")] == ["t-a"]
        status, body = inbox.call("GET", GROUPS, {"tenantId": "t-b"})
        assert body["data"]["groups"][0]["count"] == 1

    def test_platform_selects_the_unattributed_partition(self, inbox):
        assert [item["tenantId"] for item in _events(inbox, tenantId="PLATFORM")] == [""]

    def test_a_group_drill_down_lists_every_tenant(self, inbox):
        status, body = inbox.call("GET", GROUPS)
        group_id = body["data"]["groups"][0]["groupId"]
        assert len(_events(inbox, groupId=group_id)) == 3


class TestItemsAreAddressableByIdAlone:
    def _tenant_item(self, inbox) -> dict[str, Any]:
        return next(item for item in _events(inbox) if item["tenantId"] == "t-a")

    def test_detail_opens_without_a_tenant(self, inbox):
        item = self._tenant_item(inbox)
        status, body = inbox.call("GET", f"{EVENTS}/{item['eventId']}")
        assert status == 200, body
        assert body["data"]["tenantId"] == "t-a"
        assert body["data"]["originalMessage"] == '{"detail-type":"EntityViewPublished"}'

    def test_discard_without_a_tenant(self, inbox):
        item = self._tenant_item(inbox)
        status, body = inbox.call(
            "POST", f"{EVENTS}/{item['eventId']}/discard", body={"reason": "qa: duplicate event"}
        )
        assert status == 200, body
        assert [row["tenantId"] for row in _events(inbox, status="discarded")] == ["t-a"]

    def test_replay_without_a_tenant_reaches_the_source_queue(self, inbox):
        item = self._tenant_item(inbox)
        status, body = inbox.call("POST", f"{EVENTS}/{item['eventId']}/replay")
        assert status == 200, body
        messages = inbox.sqs.receive_message(
            QueueUrl=inbox.queue_url, MessageAttributeNames=["All"]
        ).get("Messages", [])
        assert len(messages) == 1
        assert messages[0]["MessageAttributes"]["tenant_id"]["StringValue"] == "t-a"

    def test_the_same_item_cannot_be_replayed_twice(self, inbox):
        item = self._tenant_item(inbox)
        assert inbox.call("POST", f"{EVENTS}/{item['eventId']}/replay")[0] == 200
        assert inbox.call("POST", f"{EVENTS}/{item['eventId']}/replay")[0] == 409

    def test_a_tenant_query_parameter_is_ignored_by_item_routes(self, inbox):
        """The id is the address; a stray (or stale) tenantId cannot redirect it."""
        item = self._tenant_item(inbox)
        status, body = inbox.call("GET", f"{EVENTS}/{item['eventId']}", {"tenantId": "t-b"})
        assert status == 200 and body["data"]["tenantId"] == "t-a"

    @pytest.mark.parametrize("bad", ["!!!!", "VEVOQU5UI3QtYQ"])  # junk; a PK with no SK
    def test_a_malformed_id_is_a_400(self, inbox, bad):
        assert inbox.call("GET", f"{EVENTS}/{bad}")[0] == 400

    def test_group_discard_spans_tenants_and_respects_a_tenant_filter(self, inbox):
        status, body = inbox.call("GET", GROUPS)
        group_id = body["data"]["groups"][0]["groupId"]
        status, body = inbox.call(
            "POST",
            f"{GROUPS}/{group_id}/discard",
            {"tenantId": "t-b"},
            body={"reason": "qa: tenant-scoped cleanup"},
        )
        assert status == 200, body
        assert body["data"]["summary"]["discarded"] == 1
        assert [row["tenantId"] for row in _events(inbox, status="discarded")] == ["t-b"]
        assert len(_events(inbox)) == 2
