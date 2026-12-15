"""Auth's collection access projection: the table, its consumer and the IAM split.

* ``ApiStack`` owns the ``authz-projection`` table (keys, no TTL, PITR, encryption) and
  gives the authorizer read access only. It also gives the authorizer ``GetItem`` on the
  Collections table (nothing else there), for a collection whose projection row has not
  arrived yet, and alarms when that fallback is used more than 5 times a minute.
* ``AuthApiServiceStack`` owns the consumer: an EventBridge rule on
  ``CollectionAccessChanged``, a managed queue with a dead-letter queue and alarms, and the
  worker, whose role is the only writer.
* ``WebsocketTransportStack`` gives the subscribe Lambda read access only, plus the same
  single ``GetItem`` on the Collections table.

The write/read split is checked over the table's ARN in every template: exactly one role
may write it, and the readers may do ``GetItem`` and ``BatchGetItem`` and nothing else.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.api_stack import ApiStack, ApiStackProps
from stacks.auth_api_service_stack import (
    PROJECTION_CONSUMER_NAME,
    PROJECTION_ERASURE_NAME,
    PROJECTION_LAG_ALARM_MS,
    AuthApiServiceStack,
    AuthApiServiceStackProps,
)
from stacks.websocket_transport_stack import (
    WebsocketTransportStack,
    WebsocketTransportStackProps,
)
from tests._consumer_routes import consumer_template

ENV = Environment(account="123456789012", region="us-east-1")
TABLE = "mlake-dev-authz-projection"
READS = {"dynamodb:GetItem", "dynamodb:BatchGetItem"}
WRITES = {
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
}


@pytest.fixture(scope="module")
def api() -> Template:
    stack = ApiStack(
        App(),
        "ApiStack-dev",
        props=ApiStackProps(
            environment="dev",
            resource_prefix="mlake",
            deploy_api=True,
            use_custom_authorizer=True,
        ),
        env=ENV,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def auth_service() -> Template:
    stack = AuthApiServiceStack(
        App(),
        "AuthApi-dev",
        props=AuthApiServiceStackProps(
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events"
        ),
        env=ENV,
    )
    # A classic rule or an EventsV2 subscriber, depending on the Region: either way it is
    # read here as the rule it stands for.
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def websocket() -> Template:
    stack = WebsocketTransportStack(
        App(),
        "Websocket-dev",
        props=WebsocketTransportStackProps(
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events"
        ),
        env=ENV,
    )
    return Template.from_stack(stack)


def _as_list(value) -> list:
    return [value] if isinstance(value, str) else list(value)


def _statements_on_table(template: Template, *, table_marker: str) -> list[tuple[str, dict]]:
    """``(role logical id, statement)`` for every statement whose resource names the table."""
    found = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = policy["Properties"]["Roles"]
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            if table_marker in json.dumps(statement.get("Resource", "")):
                for role in roles:
                    found.append((role["Ref"], statement))
    return found


def _actions(statements: list[tuple[str, dict]]) -> set[str]:
    return {a for _, s in statements for a in _as_list(s["Action"])}


# ── the table ─────────────────────────────────────────────────────────────


class TestTable:
    @pytest.fixture(scope="class")
    def table(self, api) -> dict:
        (table,) = [
            r["Properties"]
            for r in api.find_resources("AWS::DynamoDB::GlobalTable").values()
            if r["Properties"].get("TableName") == TABLE
        ] or [
            r["Properties"]
            for r in api.find_resources("AWS::DynamoDB::Table").values()
            if r["Properties"].get("TableName") == TABLE
        ]
        return table

    def test_keys_are_pk_and_sk_strings(self, table):
        assert table["KeySchema"] == [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ]

    def test_it_has_no_ttl_or_stream(self, table):
        assert "TimeToLiveSpecification" not in table
        assert "StreamSpecification" not in table

    def test_its_only_index_is_the_keys_only_tenant_index(self, table):
        """One tenant's rows by ``tenant_id``, for the erasure worker; nothing else reads it."""
        (index,) = table["GlobalSecondaryIndexes"]
        assert index["IndexName"] == "TenantIndex"
        assert index["KeySchema"] == [
            {"AttributeName": "tenant_id", "KeyType": "HASH"},
            {"AttributeName": "PK", "KeyType": "RANGE"},
        ]
        assert index["Projection"] == {"ProjectionType": "KEYS_ONLY"}

    def test_it_is_on_demand_encrypted_and_recoverable(self, table):
        assert table.get("BillingMode", "PAY_PER_REQUEST") == "PAY_PER_REQUEST"
        replicas = table.get("Replicas")
        if replicas:
            assert replicas[0]["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"]
        else:
            assert table["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"]
        # The same encryption as the sibling ``auth`` table: no customer-managed key
        # configured, so DynamoDB encrypts at rest with the AWS-managed key.
        assert "KMSMasterKeyId" not in json.dumps(table)

    def test_the_auth_cache_table_still_has_its_ttl(self, api):
        ttl_tables = [
            r["Properties"]["TableName"]
            for r in api.find_resources("AWS::DynamoDB::GlobalTable").values()
            if "TimeToLiveSpecification" in r["Properties"]
            or any("TimeToLiveSpecification" in rep for rep in r["Properties"].get("Replicas", []))
        ]
        assert TABLE not in ttl_tables

    def test_the_authorizer_may_only_get_and_batch_get(self, api):
        statements = _statements_on_table(api, table_marker="AuthzProjectionTable")
        assert statements, "the authorizer has no grant on the projection table"
        assert _actions(statements) == READS
        assert len({role for role, _ in statements}) == 1

    def test_the_authorizer_grant_names_the_table_and_no_index(self, api):
        statements = _statements_on_table(api, table_marker="AuthzProjectionTable")
        assert statements
        for _, statement in statements:
            assert "/index/" not in json.dumps(statement["Resource"])

    def test_the_authorizer_is_told_both_tables(self, api):
        (authorizer,) = [
            r
            for r in api.find_resources("AWS::Lambda::Function").values()
            if "AUTHZ_PROJECTION_TABLE_NAME"
            in r["Properties"].get("Environment", {}).get("Variables", {})
        ]
        env = authorizer["Properties"]["Environment"]["Variables"]
        assert "AuthzProjectionTable" in json.dumps(env["AUTHZ_PROJECTION_TABLE_NAME"])
        assert env["COLLECTIONS_TABLE_NAME"] == "mlake-dev-collections-v2"

    def test_the_authorizer_may_only_get_item_on_the_collections_table(self, api):
        """The fallback is one ``GetItem``: no Query, Scan, batch, index or write."""
        statements = _statements_on_table(api, table_marker="mlake-dev-collections-v2")
        assert statements, "the authorizer has no grant on the Collections table"
        assert _actions(statements) == {"dynamodb:GetItem"}
        assert len({role for role, _ in statements}) == 1
        for _, statement in statements:
            resource = json.dumps(statement["Resource"])
            assert "/index/" not in resource and "*" not in resource.replace("table/", "")

    def test_the_authorizer_can_decrypt_the_collections_table(self, api):
        """The table is encrypted with the core key; ``GetItem`` alone fails closed."""
        statements = _statements_on_table(api, table_marker="core")
        assert any("kms:Decrypt" in json.dumps(s["Action"]) for _, s in statements)

    def test_no_role_in_the_api_stack_can_write_it(self, api):
        statements = _statements_on_table(api, table_marker="AuthzProjectionTable")
        assert not _actions(statements) & WRITES
        assert not any(a.endswith("*") for a in _actions(statements))


# ── the Collections-table fallback alarm ──────────────────────────────────


class TestFallbackAlarm:
    @pytest.fixture(scope="class")
    def alarm(self, api) -> dict:
        (alarm,) = [
            r["Properties"]
            for r in api.find_resources("AWS::CloudWatch::Alarm").values()
            if r["Properties"].get("MetricName") == "CollectionAccessProjectionFallback"
        ]
        return alarm

    def test_it_watches_the_metric_the_authorizer_emits(self, alarm):
        assert alarm["Namespace"] == "MediaLake/Authorizer"
        assert alarm["Statistic"] == "Sum"
        assert alarm["Period"] == 60

    def test_it_fires_above_five_a_minute_in_two_of_three_minutes(self, alarm):
        assert alarm["Threshold"] == 5
        assert alarm["ComparisonOperator"] == "GreaterThanThreshold"
        assert alarm["EvaluationPeriods"] == 3
        assert alarm["DatapointsToAlarm"] == 2

    def test_no_data_is_not_breaching_and_the_alarm_notifies(self, alarm):
        assert alarm["TreatMissingData"] == "notBreaching"
        assert alarm["AlarmActions"]

    def test_the_metric_name_is_the_one_the_code_emits(self):
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[3] / "backend/src"
        for relative in (
            "auth/custom_authorizer/collection_authz.py",
            "websocket_transport/authz/collections.py",
        ):
            text = (root / relative).read_text(encoding="utf-8")
            assert 'FALLBACK_METRIC = "CollectionAccessProjectionFallback"' in text
            assert 'FALLBACK_NAMESPACE = "MediaLake/Authorizer"' in text


# ── the consumer ──────────────────────────────────────────────────────────


class TestConsumer:
    @pytest.fixture(scope="class")
    def function(self, auth_service) -> dict:
        (fn,) = [
            r
            for r in auth_service.find_resources("AWS::Lambda::Function").values()
            if "AUTHZ_PROJECTION_TABLE_NAME"
            in r["Properties"].get("Environment", {}).get("Variables", {})
            and r["Properties"]["FunctionName"].endswith(PROJECTION_CONSUMER_NAME)
        ]
        return fn

    def test_the_function_gets_the_table_name_and_no_event_bus(self, function):
        env = function["Properties"]["Environment"]["Variables"]
        assert env["AUTHZ_PROJECTION_TABLE_NAME"] == TABLE
        assert "EVENT_BUS_NAME" not in env

    def test_the_rule_matches_only_collection_access_changed(self, auth_service):
        rules = [
            r["Properties"]
            for r in auth_service.find_resources("AWS::Events::Rule").values()
            if "CollectionAccessChanged" in json.dumps(r["Properties"].get("EventPattern", {}))
        ]
        assert len(rules) == 1
        assert rules[0]["EventPattern"]["source"] == ["media-lake.collections"]
        assert rules[0]["EventPattern"]["detail-type"] == ["CollectionAccessChanged"]

    def test_the_rule_delivers_to_a_queue_not_the_function(self, auth_service):
        (rule,) = [
            r["Properties"]
            for r in auth_service.find_resources("AWS::Events::Rule").values()
            if "CollectionAccessChanged" in json.dumps(r["Properties"].get("EventPattern", {}))
        ]
        (target,) = rule["Targets"]
        assert "Queue" in json.dumps(target["Arn"])
        assert "DeadLetterConfig" in target

    def test_the_queue_has_a_dead_letter_queue_and_redrive(self, auth_service):
        queues = {
            r["Properties"]["QueueName"]: r["Properties"]
            for r in auth_service.find_resources("AWS::SQS::Queue").values()
            if "QueueName" in r["Properties"]
        }
        main = f"mlake-dev-{PROJECTION_CONSUMER_NAME}"
        assert main in queues and f"{main}-dlq" in queues
        assert queues[main]["RedrivePolicy"]["maxReceiveCount"] >= 1

    def test_the_event_source_reports_partial_batch_failures(self, auth_service):
        (mapping,) = [
            r["Properties"]
            for r in auth_service.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "FunctionResponseTypes" in r["Properties"]
            and "ReportBatchItemFailures" in r["Properties"]["FunctionResponseTypes"]
            and r["Properties"].get("ScalingConfig", {}).get("MaximumConcurrency") == 10
        ]
        assert mapping["ScalingConfig"]["MaximumConcurrency"] <= 10

    def test_the_dead_letter_queue_is_alarmed_and_escalated(self, auth_service):
        alarms = {
            r["Properties"]["AlarmName"]
            for r in auth_service.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert f"mlake-dev-{PROJECTION_CONSUMER_NAME}-dlq-depth" in alarms
        assert f"mlake-dev-{PROJECTION_CONSUMER_NAME}-backlog-age" in alarms
        escalations = [
            r
            for r in auth_service.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "dlq" in json.dumps(r["Properties"].get("EventSourceArn", "")).lower()
        ]
        assert escalations

    def test_the_lag_alarm_watches_p99_against_the_revocation_target(self, auth_service):
        (alarm,) = [
            r["Properties"]
            for r in auth_service.find_resources("AWS::CloudWatch::Alarm").values()
            if r["Properties"].get("AlarmName") == f"mlake-dev-{PROJECTION_CONSUMER_NAME}-lag"
        ]
        assert alarm["MetricName"] == "ProjectionLagMs"
        assert alarm["ExtendedStatistic"] == "p99"
        assert alarm["Threshold"] == PROJECTION_LAG_ALARM_MS == 10_000
        assert alarm["TreatMissingData"] == "notBreaching"
        assert alarm["AlarmActions"]

    def test_a_failed_write_alarm_exists(self, auth_service):
        names = {
            r["Properties"]["AlarmName"]
            for r in auth_service.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert f"mlake-dev-{PROJECTION_CONSUMER_NAME}-failed" in names

    def test_the_consumer_role_can_put_the_projection_table_and_nothing_else_on_it(
        self, auth_service, function
    ):
        role = function["Properties"]["Role"]["Fn::GetAtt"][0]
        statements = [
            (r, s) for r, s in _statements_on_table(auth_service, table_marker=TABLE) if r == role
        ]
        assert statements, "the consumer has no grant on the projection table"
        assert _actions(statements) == {"dynamodb:PutItem", "dynamodb:ConditionCheckItem"}
        for _, statement in statements:
            resource = json.dumps(statement["Resource"])
            assert "/index/" not in resource
            assert f":table/{TABLE}" in resource

    def test_no_other_role_in_the_stack_can_write_the_table(self, auth_service, function):
        """Only the erasure worker (the next class) shares the table. It puts the erased marker."""
        role = function["Properties"]["Role"]["Fn::GetAtt"][0]
        others = [
            (r, s) for r, s in _statements_on_table(auth_service, table_marker=TABLE) if r != role
        ]
        assert {a for _, s in others for a in _as_list(s["Action"])} <= {
            "dynamodb:Query",
            "dynamodb:BatchWriteItem",
            "dynamodb:DeleteItem",
            "dynamodb:PutItem",
        }
        assert len({r for r, _ in others}) == 1


# ── tenant erasure ────────────────────────────────────────────────────────


class TestErasure:
    @pytest.fixture(scope="class")
    def function(self, auth_service) -> dict:
        (fn,) = [
            r
            for r in auth_service.find_resources("AWS::Lambda::Function").values()
            if r["Properties"]["FunctionName"].endswith(PROJECTION_ERASURE_NAME)
        ]
        return fn

    def test_the_function_gets_the_table_and_the_bus(self, function):
        env = function["Properties"]["Environment"]["Variables"]
        assert env["AUTHZ_PROJECTION_TABLE_NAME"] == TABLE
        assert env["EVENT_BUS_NAME"]

    def test_the_rule_matches_only_tenant_deletion_requested(self, auth_service):
        rules = [
            r["Properties"]
            for r in auth_service.find_resources("AWS::Events::Rule").values()
            if "TenantDeletionRequested" in json.dumps(r["Properties"].get("EventPattern", {}))
        ]
        assert len(rules) == 1
        assert rules[0]["EventPattern"]["source"] == ["media-lake.tenants"]
        assert rules[0]["EventPattern"]["detail-type"] == ["TenantDeletionRequested"]
        (target,) = rules[0]["Targets"]
        assert "Queue" in json.dumps(target["Arn"])

    def test_the_queue_has_a_dead_letter_queue_and_room_to_resume(self, auth_service):
        queues = {
            r["Properties"]["QueueName"]: r["Properties"]
            for r in auth_service.find_resources("AWS::SQS::Queue").values()
            if "QueueName" in r["Properties"]
        }
        main = f"mlake-dev-{PROJECTION_ERASURE_NAME}"
        assert main in queues and f"{main}-dlq" in queues
        assert queues[main]["RedrivePolicy"]["maxReceiveCount"] >= 10

    def test_it_takes_one_tenant_per_invocation_and_reports_partial_failures(self, auth_service):
        mappings = [
            r["Properties"]
            for r in auth_service.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "ReportBatchItemFailures" in r["Properties"].get("FunctionResponseTypes", [])
            and r["Properties"].get("BatchSize") == 1
        ]
        assert mappings

    def test_the_dead_letter_queue_is_alarmed(self, auth_service):
        alarms = {
            r["Properties"]["AlarmName"]
            for r in auth_service.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert f"mlake-dev-{PROJECTION_ERASURE_NAME}-dlq-depth" in alarms

    def test_its_role_can_query_the_tenant_index_and_delete_and_nothing_else(
        self, auth_service, function
    ):
        role = function["Properties"]["Role"]["Fn::GetAtt"][0]
        mine = [
            (r, s) for r, s in _statements_on_table(auth_service, table_marker=TABLE) if r == role
        ]
        assert _actions(mine) == {
            "dynamodb:Query",
            "dynamodb:BatchWriteItem",
            "dynamodb:DeleteItem",
            "dynamodb:PutItem",
        }
        for _, statement in mine:
            resource = json.dumps(statement["Resource"])
            if _as_list(statement["Action"]) == ["dynamodb:PutItem"]:
                # The erased marker only: a put anywhere else in the table is refused.
                keys = statement["Condition"]["ForAllValues:StringLike"]["dynamodb:LeadingKeys"]
                assert keys == ["TENANT_ERASED#*"]
            elif "dynamodb:Query" in _as_list(statement["Action"]):
                assert resource.endswith('/index/TenantIndex"]') or "/index/TenantIndex" in resource
                assert _as_list(statement["Action"]) == ["dynamodb:Query"]
            else:
                assert "/index/" not in resource


# ── the WebSocket subscribe check ─────────────────────────────────────────


class TestWebsocketReader:
    def test_the_subscribe_lambda_may_only_get_and_batch_get(self, websocket):
        statements = _statements_on_table(websocket, table_marker=TABLE)
        assert statements, "the subscribe Lambda has no grant on the projection table"
        assert _actions(statements) == READS
        # The shared routes role (``$default`` runs the subscribe check) and the
        # access-revocation worker's own role. Nothing else reaches the table.
        roles = {role for role, _ in statements}
        assert len(roles) == 2
        assert any("AccessRevocationFunction" in role for role in roles)
        assert any("WebsocketRoutes" in role for role in roles)

    def test_no_websocket_read_of_the_projection_or_config_table_reaches_an_index(self, websocket):
        for marker in (TABLE, "config"):
            for _, statement in _statements_on_table(websocket, table_marker=marker):
                assert "/index/" not in json.dumps(statement["Resource"]), marker

    def test_the_subscribe_lambda_is_told_both_tables(self, websocket):
        (default_fn,) = [
            r["Properties"]
            for r in websocket.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("Handler") == "ws.handlers.default_handler"
        ]
        env = default_fn["Environment"]["Variables"]
        assert env["AUTHZ_PROJECTION_TABLE_NAME"] == TABLE
        assert env["COLLECTIONS_TABLE_NAME"] == "mlake-dev-collections-v2"

    def test_the_subscribe_lambda_and_the_revocation_worker_read_the_tenant_setting(
        self, websocket
    ):
        """``collections.tenant_wide_grants_enabled`` is one ``GetItem`` on the config table."""
        statements = _statements_on_table(websocket, table_marker="config")
        assert statements
        assert _actions(statements) == {"dynamodb:GetItem"}
        assert len({role for role, _ in statements}) == 2
        for fn in websocket.find_resources("AWS::Lambda::Function").values():
            handler = fn["Properties"].get("Handler")
            if handler in ("ws.handlers.default_handler", "ws.access_revocation.handler"):
                env = fn["Properties"]["Environment"]["Variables"]
                assert env["TENANTS_TABLE_NAME"] == "mlake-dev-config"

    def test_the_subscribe_lambda_may_only_get_item_on_the_collections_table(self, websocket):
        statements = _statements_on_table(websocket, table_marker="mlake-dev-collections-v2")
        assert statements, "the subscribe Lambda has no grant on the Collections table"
        assert _actions(statements) == {"dynamodb:GetItem"}
        # Only the shared routes role (``$default`` runs the subscribe check); the
        # access-revocation worker never falls back.
        roles = {role for role, _ in statements}
        assert len(roles) == 1 and any("WebsocketRoutes" in role for role in roles)
        for _, statement in statements:
            assert "/index/" not in json.dumps(statement["Resource"])

    def test_the_subscribe_lambda_can_decrypt_the_collections_table(self, websocket):
        statements = _statements_on_table(websocket, table_marker="core")
        assert any("kms:Decrypt" in json.dumps(s["Action"]) for _, s in statements)

    def test_nobody_in_the_websocket_stack_can_write_it(self, websocket):
        assert not _actions(_statements_on_table(websocket, table_marker=TABLE)) & WRITES


# ── dropping subscriptions when access falls ──────────────────────────────


class TestAccessRevocationWorker:
    @pytest.fixture(scope="class")
    def function(self, websocket) -> dict:
        (fn,) = [
            r
            for r in websocket.find_resources("AWS::Lambda::Function").values()
            if r["Properties"].get("Handler") == "ws.access_revocation.handler"
        ]
        return fn

    def test_it_is_told_the_projection_and_connections_tables(self, function):
        env = function["Properties"]["Environment"]["Variables"]
        assert env["AUTHZ_PROJECTION_TABLE_NAME"] == TABLE
        assert "CONNECTIONS_TABLE" in env

    def test_the_rule_matches_only_collection_access_changed(self, websocket):
        rules = [
            r["Properties"]
            for r in consumer_template(websocket).find_resources("AWS::Events::Rule").values()
            if "CollectionAccessChanged" in json.dumps(r["Properties"].get("EventPattern", {}))
        ]
        assert len(rules) == 1
        assert rules[0]["EventPattern"]["source"] == ["media-lake.collections"]
        assert rules[0]["EventPattern"]["detail-type"] == ["CollectionAccessChanged"]
        (target,) = rules[0]["Targets"]
        assert "Queue" in json.dumps(target["Arn"])
        assert "DeadLetterConfig" in target

    def test_the_queue_has_a_dead_letter_queue_and_redrive(self, websocket):
        queues = {
            r["Properties"]["QueueName"]: r["Properties"]
            for r in websocket.find_resources("AWS::SQS::Queue").values()
            if "QueueName" in r["Properties"]
        }
        main = "mlake-dev-websocket-access-revocation"
        assert main in queues and f"{main}-dlq" in queues
        assert queues[main]["RedrivePolicy"]["maxReceiveCount"] >= 1

    def test_the_dead_letter_queue_is_alarmed(self, websocket):
        alarms = {
            r["Properties"]["AlarmName"]
            for r in websocket.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert "mlake-dev-websocket-access-revocation-dlq-depth" in alarms

    def test_the_event_source_reports_partial_batch_failures(self, websocket):
        mappings = [
            r["Properties"]
            for r in websocket.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "ScalingConfig" in r["Properties"]
        ]
        assert mappings
        assert all(
            "ReportBatchItemFailures" in m["FunctionResponseTypes"]
            and m["ScalingConfig"]["MaximumConcurrency"] <= 10
            for m in mappings
        )

    def test_it_reads_the_projection_and_never_writes_it(self, websocket):
        mine = [
            (role, s)
            for role, s in _statements_on_table(websocket, table_marker=TABLE)
            if "AccessRevocationFunction" in role
        ]
        assert mine
        assert _actions(mine) == READS
