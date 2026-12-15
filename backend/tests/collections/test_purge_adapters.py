"""The purge worker's adapters and handler: the Scheduler schedules and their registry rows, the
index query, the signed Search call, cover tagging and the SQS contract."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from domain import keys
from domain.purge import PurgeOutcome, PurgeResult
from infra.purge_adapters import OpenSearchSubtreeIndex, SearchSavedMatches
from infra.purge_scheduler import SchedulerPurgeScheduler, at_expression, schedule_name
from workers.purge import handler as purge_handler

from shared_utilities.runtime_registry import ResourceType, build_resource_sk, build_tenant_pk

from .support import TABLE_NAME, TENANT

GROUP = "mlake-dev-collections-purge"
QUEUE_ARN = "arn:aws:sqs:us-east-1:111111111111:mlake-dev-collections-purge"
ROLE_ARN = "arn:aws:iam::111111111111:role/delivery"
RUN_AT = datetime(2026, 7, 1, 12, 30, 5, tzinfo=UTC)


def _scheduler(dynamodb, client=None) -> SchedulerPurgeScheduler:
    from shared_utilities.runtime_registry import RuntimeResourceRegistry

    return SchedulerPurgeScheduler(
        group_name=GROUP,
        queue_arn=QUEUE_ARN,
        role_arn=ROLE_ARN,
        table_name=TABLE_NAME,
        client=client or boto3.client("scheduler", region_name="us-east-1"),
        registry=RuntimeResourceRegistry(table=dynamodb.Table(TABLE_NAME)),
    )


@pytest.fixture
def real_scheduler(dynamodb):
    client = boto3.client("scheduler", region_name="us-east-1")
    client.create_schedule_group(Name=GROUP)
    return _scheduler(dynamodb, client), client


def _registry_row(dynamodb, tenant, name):
    key = {
        "PK": build_tenant_pk(tenant),
        "SK": build_resource_sk("collections", ResourceType.SCHEDULER_SCHEDULE, name),
    }
    return dynamodb.Table(TABLE_NAME).get_item(Key=key).get("Item")


class TestScheduleName:
    def test_it_is_deterministic_and_inside_the_group_prefix(self):
        one = schedule_name(GROUP, "t1", "c1")
        assert one == schedule_name(GROUP, "t1", "c1")
        assert one.startswith(f"{GROUP}-")
        assert one != schedule_name(GROUP, "t1", "c2")
        assert one != schedule_name(GROUP, "t2", "c1")

    def test_it_fits_the_scheduler_limit_for_long_ids(self):
        name = schedule_name(GROUP, "t" * 36, "c" * 36)
        assert len(name) <= 64

    def test_a_group_name_that_leaves_no_room_is_refused(self):
        with pytest.raises(ValueError):
            schedule_name("g" * 60, "t", "c")

    def test_the_at_expression_is_utc(self):
        assert at_expression(RUN_AT) == "at(2026-07-01T12:30:05)"
        eastern = datetime.fromisoformat("2026-07-01T08:30:05-04:00")
        assert at_expression(eastern) == "at(2026-07-01T12:30:05)"
        with pytest.raises(ValueError):
            at_expression(datetime(2026, 7, 1))


class TestSchedulerAdapter:
    def test_schedule_creates_a_one_shot_schedule_to_the_queue_and_registers_it(
        self, real_scheduler, dynamodb
    ):
        adapter, client = real_scheduler
        adapter.schedule(TENANT, "c1", RUN_AT)
        name = schedule_name(GROUP, TENANT, "c1")
        schedule = client.get_schedule(Name=name, GroupName=GROUP)
        assert schedule["ScheduleExpression"] == "at(2026-07-01T12:30:05)"
        assert schedule["Target"]["Arn"] == QUEUE_ARN
        assert schedule["Target"]["RoleArn"] == ROLE_ARN
        assert json.loads(schedule["Target"]["Input"]) == {
            "tenant_id": TENANT,
            "collection_id": "c1",
        }
        assert schedule["ActionAfterCompletion"] == "DELETE"
        row = _registry_row(dynamodb, TENANT, name)
        assert row["extra"] == {"group_name": GROUP}
        assert row["physical_id"] == name
        assert row["parent_entity_id"] == "c1"

    def test_scheduling_again_moves_the_existing_schedule(self, real_scheduler):
        adapter, client = real_scheduler
        adapter.schedule(TENANT, "c1", RUN_AT)
        later = datetime(2026, 8, 1, tzinfo=UTC)
        adapter.schedule(TENANT, "c1", later)
        name = schedule_name(GROUP, TENANT, "c1")
        assert client.get_schedule(Name=name, GroupName=GROUP)["ScheduleExpression"] == (
            "at(2026-08-01T00:00:00)"
        )
        assert len(client.list_schedules(GroupName=GROUP)["Schedules"]) == 1

    def test_cancel_deletes_the_schedule_and_its_registry_row(self, real_scheduler, dynamodb):
        adapter, client = real_scheduler
        adapter.schedule(TENANT, "c1", RUN_AT)
        adapter.cancel(TENANT, "c1")
        assert client.list_schedules(GroupName=GROUP)["Schedules"] == []
        assert _registry_row(dynamodb, TENANT, schedule_name(GROUP, TENANT, "c1")) is None

    def test_cancel_is_idempotent(self, real_scheduler):
        adapter, _ = real_scheduler
        adapter.cancel(TENANT, "never-scheduled")
        adapter.schedule(TENANT, "c1", RUN_AT)
        adapter.cancel(TENANT, "c1")
        adapter.cancel(TENANT, "c1")

    def test_a_cancel_failure_other_than_not_found_is_raised(self, dynamodb):
        class Client:
            def delete_schedule(self, **_):
                raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "DeleteSchedule")

        with pytest.raises(ClientError):
            _scheduler(dynamodb, Client()).cancel(TENANT, "c1")

    def test_a_create_failure_other_than_a_conflict_is_raised(self, dynamodb):
        class Client:
            def create_schedule(self, **_):
                raise ClientError({"Error": {"Code": "ValidationException"}}, "CreateSchedule")

        with pytest.raises(ClientError):
            _scheduler(dynamodb, Client()).schedule(TENANT, "c1", RUN_AT)

    def test_a_registry_failure_does_not_fail_the_schedule(self, real_scheduler):
        adapter, client = real_scheduler

        class Broken:
            def register(self, **_):
                raise RuntimeError("table is down")

            def deregister(self, **_):
                raise RuntimeError("table is down")

        adapter._registry = Broken()
        adapter.schedule(TENANT, "c1", RUN_AT)
        assert len(client.list_schedules(GroupName=GROUP)["Schedules"]) == 1
        adapter.cancel(TENANT, "c1")
        assert client.list_schedules(GroupName=GROUP)["Schedules"] == []

    def test_the_registry_rows_do_not_look_like_collection_rows(self, real_scheduler, dynamodb):
        adapter, _ = real_scheduler
        adapter.schedule(TENANT, "c1", RUN_AT)
        row = _registry_row(dynamodb, TENANT, schedule_name(GROUP, TENANT, "c1"))
        assert row["SK"].startswith("RESOURCE#")
        with pytest.raises(ValueError):
            keys.collection_id_from_pk(row["PK"])

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("COLLECTIONS_PURGE_SCHEDULE_GROUP", GROUP)
        monkeypatch.setenv("COLLECTIONS_PURGE_QUEUE_ARN", QUEUE_ARN)
        monkeypatch.setenv("COLLECTIONS_PURGE_DELIVERY_ROLE_ARN", ROLE_ARN)
        monkeypatch.setenv("COLLECTIONS_TABLE_NAME", TABLE_NAME)
        adapter = SchedulerPurgeScheduler.from_env()
        assert adapter._group == GROUP


class TestSubtreeIndex:
    def test_it_queries_by_path_with_search_after_and_the_tenants_routing(self):
        calls = []

        class Client:
            def search(self, **kwargs):
                calls.append(kwargs)
                return {
                    "hits": {
                        "hits": [
                            {"fields": {"collectionId": ["a"]}},
                            {"fields": {"collectionId": ["b"]}},
                            {"fields": {}},
                        ]
                    }
                }

        index = OpenSearchSubtreeIndex(Client(), "idx")
        assert index.descendant_ids("t1", "root", after="x", size=50) == ["a", "b"]
        call = calls[0]
        assert call["index"] == "idx"
        assert call["routing"] == "t1"
        body = call["body"]
        assert {"term": {"tenantId": "t1"}} in body["query"]["bool"]["filter"]
        assert {"term": {"path": "root"}} in body["query"]["bool"]["filter"]
        assert body["search_after"] == ["x"]
        assert body["size"] == 50

    def test_the_first_page_has_no_search_after(self):
        seen = []

        class Client:
            def search(self, **kwargs):
                seen.append(kwargs["body"])
                return {}

        assert (
            OpenSearchSubtreeIndex(Client(), "idx").descendant_ids(
                "t1", "root", after=None, size=10
            )
            == []
        )
        assert "search_after" not in seen[0]


class _Http:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def delete(self, path, *, headers=None, timeout=None):
        self.calls.append((path, headers, timeout))
        if self.error:
            raise self.error
        return SimpleNamespace(status_code=202)


class TestSearchSavedMatches:
    def _client(self, http):
        return SearchSavedMatches(
            http_client=http,
            base_url=lambda: "https://api.example.test/v1",
            signer=lambda method, url, tenant: {
                "X-Signed-For": f"{method} {url} {tenant}",
                "X-Source-Service": "collections-service",
            },
        )

    def test_it_sends_a_signed_delete_for_the_owner_ref(self):
        http = _Http()
        self._client(http).deregister("t1", "collection:c1:rule:r1")
        path, headers, _ = http.calls[0]
        assert path == "/search/saved-matches/collection:c1:rule:r1"
        assert headers["X-Source-Service"] == "collections-service"
        assert headers["X-Signed-For"] == (
            "DELETE https://api.example.test/v1/search/saved-matches/collection:c1:rule:r1 t1"
        )

    def test_a_404_is_done(self):
        from shared_utilities.http_exceptions import HttpNotFoundError

        self._client(_Http(HttpNotFoundError("gone"))).deregister("t1", "collection:c1:rule:r1")

    def test_any_other_failure_is_raised_so_the_run_retries(self):
        with pytest.raises(RuntimeError):
            self._client(_Http(RuntimeError("503"))).deregister("t1", "collection:c1:rule:r1")

    def test_the_default_signer_carries_the_service_identity_and_the_tenant(self, monkeypatch):
        captured = {}

        def fake(method, url, *, headers=None, **_):
            captured.update(method=method, url=url, headers=headers)
            return {"Authorization": "signed"}

        monkeypatch.setattr("shared_utilities.service_signing.signed_platform_headers", fake)
        client = SearchSavedMatches(base_url=lambda: "https://api.example.test/v1")
        assert client._headers("https://api.example.test/v1/x", "t9") == {"Authorization": "signed"}
        assert captured["method"] == "DELETE"
        assert captured["headers"] == {
            "X-Source-Service": "collections-service",
            "X-Tenant-ID": "t9",
        }


class _Plan:
    def __init__(self, result=None, error=None):
        self.result = result or PurgeResult(PurgeOutcome.PURGED, collections=3)
        self.error = error
        self.runs = []

    def run(self, tenant_id, collection_id):
        self.runs.append((tenant_id, collection_id))
        if self.error:
            raise self.error
        return self.result


class _Context:
    def __init__(self, remaining_ms=900_000):
        self.remaining_ms = remaining_ms
        self.function_name = "purge"
        self.memory_limit_in_mb = 128
        self.invoked_function_arn = "arn:aws:lambda:us-east-1:111111111111:function:purge"
        self.aws_request_id = "req"

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


def _event(*bodies):
    return {"Records": [{"messageId": f"m{n}", "body": b} for n, b in enumerate(bodies)]}


def _msg(tenant="t1", collection="c1"):
    return json.dumps({"tenant_id": tenant, "collection_id": collection})


class TestHandler:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "purge")

    def _run(self, monkeypatch, event, plan, context=None):
        seen = {}

        def factory(tenant_id, has_time):
            seen["tenant"] = tenant_id
            seen["has_time"] = has_time
            return plan

        monkeypatch.setattr(purge_handler, "plan_factory", factory)
        return purge_handler.handler(event, context or _Context()), seen

    def test_a_finished_run_is_acknowledged(self, monkeypatch):
        plan = _Plan()
        out, seen = self._run(monkeypatch, _event(_msg("t1", "c1")), plan)
        assert out == {"batchItemFailures": []}
        assert plan.runs == [("t1", "c1")]
        assert seen["tenant"] == "t1"

    @pytest.mark.parametrize(
        "outcome", [PurgeOutcome.GONE, PurgeOutcome.NOT_DELETED, PurgeOutcome.NOT_DUE]
    )
    def test_a_run_with_nothing_to_do_is_acknowledged(self, monkeypatch, outcome):
        out, _ = self._run(monkeypatch, _event(_msg()), _Plan(PurgeResult(outcome)))
        assert out == {"batchItemFailures": []}

    def test_an_incomplete_run_is_reported_failed_so_it_is_retried(self, monkeypatch):
        out, _ = self._run(monkeypatch, _event(_msg()), _Plan(PurgeResult(PurgeOutcome.INCOMPLETE)))
        assert out == {"batchItemFailures": [{"itemIdentifier": "m0"}]}

    def test_a_failing_run_is_reported_failed(self, monkeypatch):
        out, _ = self._run(monkeypatch, _event(_msg()), _Plan(error=RuntimeError("boom")))
        assert out == {"batchItemFailures": [{"itemIdentifier": "m0"}]}

    @pytest.mark.parametrize(
        "body",
        ["not json", "[]", "{}", '{"tenant_id": "t"}', '{"tenant_id": "", "collection_id": "c"}'],
    )
    def test_an_unreadable_message_is_reported_failed_not_dropped(self, monkeypatch, body):
        plan = _Plan()
        out, _ = self._run(monkeypatch, _event(body), plan)
        assert out == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
        assert plan.runs == []

    def test_each_record_is_isolated(self, monkeypatch):
        class Plan:
            def run(self, tenant_id, collection_id):
                if collection_id == "bad":
                    raise RuntimeError("boom")
                return PurgeResult(PurgeOutcome.PURGED)

        out, _ = self._run(
            monkeypatch, _event(_msg(collection="bad"), _msg(collection="ok")), Plan()
        )
        assert out == {"batchItemFailures": [{"itemIdentifier": "m0"}]}

    def test_an_empty_batch_reports_nothing(self, monkeypatch):
        assert self._run(monkeypatch, {}, _Plan())[0] == {"batchItemFailures": []}

    def test_the_time_check_leaves_a_margin_before_the_timeout(self, monkeypatch):
        _, seen = self._run(monkeypatch, _event(_msg()), _Plan(), _Context(300_000))
        assert seen["has_time"]() is True
        _, seen = self._run(monkeypatch, _event(_msg()), _Plan(), _Context(60_000))
        assert seen["has_time"]() is False

    def test_parse_message(self):
        assert purge_handler.parse_message(_msg("t", "c")) == ("t", "c")
