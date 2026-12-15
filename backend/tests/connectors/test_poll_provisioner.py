"""Provisioning a ``poll`` connector: a worker Lambda Scheduler ticks, on its own role.

No queue, event rule, event-source mapping, inventory, bucket notification or CORS —
the S3 machinery is absent by construction, and teardown removes the schedule first.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "test-connector")

import pytest
from api import provisioner as provisioner_module
from api.provisioner import ConnectorProvisioner
from botocore.exceptions import ClientError

CONNECTOR_ID = "abc12345-0000-4000-8000-000000000000"
ROLE_ARN = "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"
FUNCTION_ARN = "arn:aws:lambda:us-east-1:123456789012:function:ml-dev-connector-abc12345-poll"
TICK_ROLE = "arn:aws:iam::123456789012:role/ml-dev-connector-scheduler-tick"
STATE_PK = f"TENANT#t1#CONNECTOR#{CONNECTOR_ID}"


@pytest.fixture
def clients():
    iam = MagicMock()
    iam.create_role.return_value = {"Role": {"Arn": ROLE_ARN}}
    iam.get_role.return_value = {"Role": {"Arn": ROLE_ARN}}
    iam.exceptions.EntityAlreadyExistsException = type("EntityAlreadyExists", (Exception,), {})
    lam = MagicMock()
    lam.create_function.return_value = {"FunctionArn": FUNCTION_ARN}
    lam.get_function.return_value = {"Configuration": {"State": "Active"}}
    return {
        "iam": iam,
        "lambda": lam,
        "scheduler": MagicMock(),
        "sqs": MagicMock(),
        "events": MagicMock(),
        "s3": MagicMock(),
        "cloudwatch": MagicMock(),
        "logs": MagicMock(),
    }


@pytest.fixture
def prov(clients, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
    return ConnectorProvisioner(
        region="us-east-1",
        account_id="123456789012",
        sqs_client=clients["sqs"],
        events_client=clients["events"],
        s3_client=clients["s3"],
        scheduler_client=clients["scheduler"],
        lambda_client=clients["lambda"],
        cloudwatch_client=clients["cloudwatch"],
        iam_client=clients["iam"],
        logs_client=clients["logs"],
    )


def _kwargs(**overrides):
    kwargs = {
        "connector_id": CONNECTOR_ID,
        "tenant_id": "t1",
        "state_pk": STATE_PK,
        "connectors_table": "ml-dev-connectors",
        "platform_api_base_url": "https://api.example/v1",
        "connector_config": {"integrationId": "int-1", "completeAfterSeconds": 3600},
        "integration_ids": ["int-1"],
        "execute_api_arns": [
            "arn:aws:execute-api:us-east-1:123456789012:api1/v1/*/assets*",
            "arn:aws:execute-api:us-east-1:123456789012:api1/v1/POST/integrations/*/resolve",
        ],
        "version_s3_bucket": "artifacts",
        "version_s3_key": "connectors/tams/1.0.0/handler.zip",
        "deployed_version": "tams#1.0.0",
        "lambda_layers": ["arn:aws:lambda:us-east-1:123456789012:layer:shared:1"],
        "tick_role_arn": TICK_ROLE,
        "lambda_settings": {
            "runtime": "python3.13",
            "architecture": "arm64",
            "memory_mb": 512,
            "timeout_seconds": 60,
            "reserved_concurrency": None,
        },
        "required_environment": [
            "CONNECTOR_ID",
            "TENANT_ID",
            "CONNECTORS_TABLE",
            "CONNECTOR_STATE_PK",
            "PLATFORM_API_BASE_URL",
            "CONNECTOR_CONFIG",
        ],
    }
    kwargs.update(overrides)
    return kwargs


def _statements(clients) -> dict[str, dict]:
    document = json.loads(clients["iam"].put_role_policy.call_args.kwargs["PolicyDocument"])
    return {statement["Sid"]: statement for statement in document["Statement"]}


class TestProvision:
    def test_it_returns_what_the_record_keeps(self, prov) -> None:
        assert prov.provision_poll_connector(**_kwargs()) == {
            "lambdaFunctionName": "ml-dev-connector-abc12345-poll",
            "lambdaFunctionArn": FUNCTION_ARN,
            "connectorRoleArn": ROLE_ARN,
            "tickScheduleName": "ml-dev-connector-abc12345-tick",
            "deployedVersion": "tams#1.0.0",
        }

    def test_the_role_is_tagged_to_bind_the_connector_worker_identity(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        call = clients["iam"].create_role.call_args.kwargs
        assert call["RoleName"] == "ml-dev-connector-abc12345-role"
        tags = {tag["Key"]: tag["Value"] for tag in call["Tags"]}
        assert tags["ConnectorId"] == CONNECTOR_ID
        assert tags["TenantId"] == "t1"
        assert tags["ManagedBy"] == "medialake-connector-service"
        assert tags["media_lake_resource_prefix"] == "ml"
        assert tags["media_lake_env"] == "dev"
        trust = json.loads(call["AssumeRolePolicyDocument"])
        assert trust["Statement"][0]["Principal"] == {"Service": "lambda.amazonaws.com"}

    def test_the_role_reaches_its_partition_secret_api_and_itself_only(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        statements = _statements(clients)

        partition = statements["ConnectorPartition"]
        assert partition["Action"] == ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:PutItem"]
        assert partition["Resource"] == [
            "arn:aws:dynamodb:us-east-1:123456789012:table/ml-dev-connectors"
        ]
        assert partition["Condition"] == {
            "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [STATE_PK]}
        }
        secret = statements["IntegrationSecret0"]
        assert secret["Action"] == ["secretsmanager:GetSecretValue"]
        assert secret["Resource"] == [
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml-dev/t1/integration/int-1-??????"
        ]
        assert secret["Condition"]["StringEquals"] == {
            "secretsmanager:ResourceTag/tenant_id": "t1",
            "secretsmanager:ResourceTag/integration_id": "int-1",
        }
        assert statements["PlatformApiInvoke"]["Resource"] == _kwargs()["execute_api_arns"]
        assert statements["SelfInvoke"]["Resource"] == [FUNCTION_ARN]
        assert "IntegrationSecretKey" not in statements
        actions = {a for s in statements.values() for a in s["Action"]}
        assert not any(a.startswith(("sqs:", "s3:", "events:")) for a in actions)

    def test_a_customer_key_for_integration_secrets_is_decryptable_through_secrets_manager(
        self, prov, clients
    ) -> None:
        key = "arn:aws:kms:us-east-1:123456789012:key/k1"
        prov.provision_poll_connector(**_kwargs(integrations_cmk_arn=key))
        statement = _statements(clients)["IntegrationSecretKey"]
        assert statement["Resource"] == [key]
        assert statement["Condition"] == {
            "StringEquals": {"kms:ViaService": "secretsmanager.us-east-1.amazonaws.com"}
        }

    def test_the_worker_is_the_version_artifact_with_its_environment(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        call = clients["lambda"].create_function.call_args.kwargs
        assert call["FunctionName"] == "ml-dev-connector-abc12345-poll"
        assert call["Code"] == {
            "S3Bucket": "artifacts",
            "S3Key": "connectors/tams/1.0.0/handler.zip",
        }
        assert (call["Runtime"], call["Architectures"], call["MemorySize"], call["Timeout"]) == (
            "python3.13",
            ["arm64"],
            512,
            60,
        )
        assert call["Role"] == ROLE_ARN
        assert call["Layers"] == _kwargs()["lambda_layers"]
        env = call["Environment"]["Variables"]
        assert env["CONNECTOR_ID"] == CONNECTOR_ID
        assert env["TENANT_ID"] == "t1"
        assert env["CONNECTORS_TABLE"] == "ml-dev-connectors"
        assert env["CONNECTOR_STATE_PK"] == STATE_PK
        assert env["PLATFORM_API_BASE_URL"] == "https://api.example/v1"
        assert json.loads(env["CONNECTOR_CONFIG"]) == _kwargs()["connector_config"]
        assert env["DEPLOYED_VERSION"] == "tams#1.0.0"
        # The live-source metrics land in the namespace the metrics gateway reads.
        assert env["POWERTOOLS_METRICS_NAMESPACE"] == "MediaLake/Connectors"
        # The deployment's identifier, which a worker tags what it creates with.
        assert env["DEPLOYMENT_NAME"] == "ml-dev"
        clients["lambda"].put_function_concurrency.assert_not_called()

    def test_a_worker_publishing_its_events_gets_the_bus_and_conditional_writes(
        self, prov, clients
    ) -> None:
        prov.provision_poll_connector(
            **_kwargs(
                event_bus_name="ml-dev-events",
                published_detail_types=("TamsFlowSegmentsAdded", "TamsSourceIdle"),
            )
        )
        statements = _statements(clients)
        assert statements["ConnectorPartition"]["Action"] == [
            "dynamodb:Query",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
        ]
        publish = statements["PublishConnectorEvents"]
        assert publish["Condition"]["StringEquals"]["events:detail-type"] == [
            "TamsFlowSegmentsAdded",
            "TamsSourceIdle",
        ]
        env = clients["lambda"].create_function.call_args.kwargs["Environment"]["Variables"]
        assert env["EVENT_BUS_NAME"] == "ml-dev-events"
        # The same grant on the EventsV2 bus of that name, under the same condition.
        assert publish["Resource"] == [
            "arn:aws:events:us-east-1:123456789012:event-bus/ml-dev-events",
            "arn:aws:events:us-east-1:123456789012:event-busv2/ml-dev-events/*",
        ]

    def test_on_eventsv2_the_worker_gets_the_v2_bus_arn(self, prov, clients, monkeypatch) -> None:
        v2 = "arn:aws:events:us-east-1:123456789012:event-busv2/ml-dev-events/abcdefghijklmnopqrstuvwxy"
        monkeypatch.setenv("EVENT_BUS_ARN", v2)
        prov.provision_poll_connector(
            **_kwargs(event_bus_name="ml-dev-events", published_detail_types=("TamsSourceIdle",))
        )
        env = clients["lambda"].create_function.call_args.kwargs["Environment"]["Variables"]
        assert env["EVENT_BUS_ARN"] == v2

    def test_a_worker_keeping_rows_to_drop_may_delete_in_its_partition_only(
        self, prov, clients
    ) -> None:
        prov.provision_poll_connector(**_kwargs(delete_rows=True))
        partition = _statements(clients)["ConnectorPartition"]
        assert partition["Action"] == [
            "dynamodb:Query",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:DeleteItem",
        ]
        assert partition["Condition"] == {
            "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [STATE_PK]}
        }

    def test_a_worker_that_owns_state_updates_and_sweeps_its_rows_in_its_partition_only(
        self, prov, clients
    ) -> None:
        """A type declaring ``cleanup`` keeps rows it updates and sweeps on delete (one
        DeleteItem each: the boundary has no BatchWriteItem); the grant stays inside its own
        partition."""
        prov.provision_poll_connector(**_kwargs(owns_state=True))
        partition = _statements(clients)["ConnectorPartition"]
        assert partition["Action"] == [
            "dynamodb:Query",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
            "dynamodb:DeleteItem",
        ]
        assert partition["Condition"] == {
            "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [STATE_PK]}
        }

    def test_a_worker_that_owns_no_state_gets_no_batch_write(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        assert "dynamodb:BatchWriteItem" not in _statements(clients)["ConnectorPartition"]["Action"]

    def test_a_second_integration_gets_its_own_secret_grant(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs(integration_ids=["int-1", "int-write"]))
        statements = _statements(clients)
        assert statements["IntegrationSecret1"]["Resource"] == [
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml-dev/t1/integration/int-write-??????"
        ]
        assert (
            statements["IntegrationSecret1"]["Condition"]["StringEquals"][
                "secretsmanager:ResourceTag/integration_id"
            ]
            == "int-write"
        )

    def test_async_invocations_are_never_retried(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        clients["lambda"].put_function_event_invoke_config.assert_called_once_with(
            FunctionName="ml-dev-connector-abc12345-poll",
            MaximumRetryAttempts=0,
            MaximumEventAgeInSeconds=120,
        )

    def test_scheduler_ticks_it_every_minute(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        call = clients["scheduler"].create_schedule.call_args.kwargs
        assert call["Name"] == "ml-dev-connector-abc12345-tick"
        assert call["GroupName"] == "default"
        assert call["ScheduleExpression"] == "rate(1 minute)"
        assert call["State"] == "ENABLED"
        assert call["Target"]["Arn"] == FUNCTION_ARN
        assert call["Target"]["RoleArn"] == TICK_ROLE
        assert json.loads(call["Target"]["Input"]) == {"action": "tick", "intervalSeconds": 60}

    def test_a_declared_poll_interval_sets_the_tick(self, prov, clients) -> None:
        prov.provision_poll_connector(
            **_kwargs(connector_config={"integrationId": "int-1", "pollIntervalMinutes": 5})
        )
        call = clients["scheduler"].create_schedule.call_args.kwargs
        assert call["ScheduleExpression"] == "rate(5 minutes)"
        assert json.loads(call["Target"]["Input"]) == {"action": "tick", "intervalSeconds": 300}

    def test_a_webhook_mode_connector_ticks_at_its_poll_interval(self, prov, clients) -> None:
        # Nothing is committed yet: only the activation commit moves the tick.
        config = {
            "integrationId": "int-1",
            "ingestMode": "webhook",
            "pollIntervalMinutes": 2,
            "reconcileIntervalMinutes": 10,
        }
        prov.provision_poll_connector(**_kwargs(connector_config=config))
        call = clients["scheduler"].create_schedule.call_args.kwargs
        assert call["ScheduleExpression"] == "rate(2 minutes)"
        assert json.loads(call["Target"]["Input"]) == {"action": "tick", "intervalSeconds": 120}

    def test_none_of_the_s3_machinery_is_built(self, prov, clients) -> None:
        prov.provision_poll_connector(**_kwargs())
        clients["sqs"].create_queue.assert_not_called()
        clients["events"].put_rule.assert_not_called()
        clients["lambda"].create_event_source_mapping.assert_not_called()
        clients["s3"].put_bucket_notification_configuration.assert_not_called()
        clients["s3"].put_bucket_inventory_configuration.assert_not_called()
        clients["s3"].put_bucket_cors.assert_not_called()

    def test_a_schedule_left_by_an_earlier_attempt_is_updated(self, prov, clients) -> None:
        clients["scheduler"].create_schedule.side_effect = ClientError(
            {"Error": {"Code": "ConflictException", "Message": "exists"}}, "CreateSchedule"
        )
        prov.provision_poll_connector(**_kwargs())
        assert clients["scheduler"].update_schedule.call_args.kwargs["Target"]["Arn"] == (
            FUNCTION_ARN
        )

    def test_the_role_carries_the_connector_type_the_authorizer_forwards(
        self, prov, clients
    ) -> None:
        """``ConnectorType`` becomes ``callerConnectorType``."""
        prov.provision_poll_connector(**_kwargs(connector_type="tams"))
        tags = {t["Key"]: t["Value"] for t in clients["iam"].create_role.call_args.kwargs["Tags"]}
        assert tags["ConnectorType"] == "tams"

    def test_a_converged_role_gains_the_connector_type(self, prov, clients) -> None:
        clients["iam"].create_role.side_effect = clients[
            "iam"
        ].exceptions.EntityAlreadyExistsException()
        prov.provision_poll_connector(**_kwargs(connector_type="tams"))
        tags = {t["Key"]: t["Value"] for t in clients["iam"].tag_role.call_args.kwargs["Tags"]}
        assert tags["ConnectorType"] == "tams"
        assert tags["ConnectorId"] == CONNECTOR_ID

    def test_a_role_left_by_an_earlier_attempt_is_converged(self, prov, clients) -> None:
        clients["iam"].create_role.side_effect = clients[
            "iam"
        ].exceptions.EntityAlreadyExistsException()
        prov.provision_poll_connector(**_kwargs())
        clients["iam"].tag_role.assert_called_once()
        clients["iam"].put_role_policy.assert_called_once()

    def test_reserved_concurrency_is_applied_when_declared(self, prov, clients) -> None:
        prov.provision_poll_connector(
            **_kwargs(lambda_settings={"reserved_concurrency": 5, "memory_mb": 256})
        )
        clients["lambda"].put_function_concurrency.assert_called_once_with(
            FunctionName="ml-dev-connector-abc12345-poll", ReservedConcurrentExecutions=5
        )


class TestRefusals:
    def test_without_a_tick_role_nothing_is_built(self, prov, clients) -> None:
        with pytest.raises(ValueError, match="CONNECTOR_TICK_ROLE_ARN"):
            prov.provision_poll_connector(**_kwargs(tick_role_arn=""))
        clients["iam"].create_role.assert_not_called()

    def test_an_environment_the_platform_cannot_provide_is_refused(self, prov, clients) -> None:
        with pytest.raises(ValueError, match="STORE_URL"):
            prov.provision_poll_connector(
                **_kwargs(required_environment=["CONNECTOR_ID", "STORE_URL"])
            )
        clients["iam"].create_role.assert_not_called()

    def test_a_satellite_provisioner_refuses(self, prov, clients) -> None:
        prov._is_satellite = True
        with pytest.raises(ValueError, match="primary account"):
            prov.provision_poll_connector(**_kwargs())

    def test_a_failure_part_way_rolls_back_what_was_built(self, prov, clients) -> None:
        clients["scheduler"].create_schedule.side_effect = RuntimeError("scheduler down")
        with pytest.raises(RuntimeError, match="scheduler down"):
            prov.provision_poll_connector(**_kwargs())
        clients["lambda"].delete_function.assert_called_once_with(
            FunctionName="ml-dev-connector-abc12345-poll"
        )
        clients["iam"].delete_role.assert_called_once_with(
            RoleName="ml-dev-connector-abc12345-role"
        )
        clients["scheduler"].delete_schedule.assert_not_called()


class TestTeardown:
    def test_the_tick_goes_first_then_the_function_and_role(self, prov, clients) -> None:
        order = MagicMock()
        clients["scheduler"].delete_schedule.side_effect = lambda **_: order("schedule")
        clients["lambda"].delete_function.side_effect = lambda **_: order("function")
        clients["logs"].delete_log_group.side_effect = lambda **_: order("logs")
        clients["iam"].delete_role.side_effect = lambda **_: order("role")
        clients["iam"].list_role_policies.return_value = {"PolicyNames": ["p"]}

        retained = prov.deprovision_connector(
            CONNECTOR_ID,
            {
                "tickScheduleName": "ml-dev-connector-abc12345-tick",
                "lambdaFunctionName": "ml-dev-connector-abc12345-poll",
            },
        )

        assert [c.args[0] for c in order.call_args_list] == [
            "schedule",
            "function",
            "logs",
            "role",
        ]
        assert retained == []
        clients["logs"].delete_log_group.assert_called_once_with(
            logGroupName="/aws/lambda/ml-dev-connector-abc12345-poll"
        )
        clients["scheduler"].delete_schedule.assert_called_once_with(
            Name="ml-dev-connector-abc12345-tick", GroupName="default"
        )
        clients["sqs"].delete_queue.assert_not_called()

    def test_what_could_not_be_deleted_is_answered_and_what_was_gone_is_not(
        self, prov, clients
    ) -> None:
        def denied(op):
            return ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, op)

        def gone(op):
            return ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, op
            )

        clients["scheduler"].delete_schedule.side_effect = denied("DeleteSchedule")
        clients["lambda"].delete_function.side_effect = gone("DeleteFunction")
        clients["logs"].delete_log_group.side_effect = denied("DeleteLogGroup")
        clients["iam"].list_role_policies.side_effect = ClientError(
            {"Error": {"Code": "NoSuchEntity", "Message": "gone"}}, "ListRolePolicies"
        )

        retained = prov.deprovision_connector(
            CONNECTOR_ID,
            {
                "tickScheduleName": "ml-dev-connector-abc12345-tick",
                "lambdaFunctionName": "ml-dev-connector-abc12345-poll",
            },
        )

        assert retained == [
            ("scheduler_schedule", "ml-dev-connector-abc12345-tick"),
            ("log_group", "/aws/lambda/ml-dev-connector-abc12345-poll"),
        ]

    def test_a_failed_rollback_carries_what_it_left_behind(self, prov, clients) -> None:
        clients["scheduler"].create_schedule.side_effect = RuntimeError("scheduler down")
        clients["lambda"].delete_function.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "no"}}, "DeleteFunction"
        )

        with pytest.raises(RuntimeError) as caught:
            prov.provision_poll_connector(**_kwargs())

        assert getattr(caught.value, provisioner_module.RETAINED_ATTRIBUTE) == [
            ("lambda", "ml-dev-connector-abc12345-poll")
        ]

    def test_a_schedule_already_gone_is_not_an_error(self, prov, clients) -> None:
        clients["scheduler"].delete_schedule.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "DeleteSchedule"
        )
        prov.deprovision_connector(CONNECTOR_ID, {"tickScheduleName": "t"})


class TestPause:
    SCHEDULE = {
        "Name": "t",
        "GroupName": "default",
        "State": "ENABLED",
        "ScheduleExpression": "rate(1 minute)",
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "Target": {"Arn": FUNCTION_ARN, "RoleArn": TICK_ROLE, "Input": '{"action":"tick"}'},
        "Description": "Ticks",
        "Arn": "arn:aws:scheduler:us-east-1:123456789012:schedule/default/t",
    }

    def test_pausing_disables_the_schedule_keeping_its_definition(self, prov, clients) -> None:
        clients["scheduler"].get_schedule.return_value = dict(self.SCHEDULE)
        assert prov.set_tick_schedule_enabled("t", enabled=False) is True
        call = clients["scheduler"].update_schedule.call_args.kwargs
        assert call["State"] == "DISABLED"
        assert call["Target"] == self.SCHEDULE["Target"]
        assert call["ScheduleExpression"] == "rate(1 minute)"
        assert "Arn" not in call

    def test_a_schedule_already_in_that_state_is_left_alone(self, prov, clients) -> None:
        clients["scheduler"].get_schedule.return_value = dict(self.SCHEDULE)
        assert prov.set_tick_schedule_enabled("t", enabled=True) is True
        clients["scheduler"].update_schedule.assert_not_called()

    def test_no_schedule_is_false(self, prov, clients) -> None:
        clients["scheduler"].get_schedule.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "GetSchedule"
        )
        assert prov.set_tick_schedule_enabled("t", enabled=False) is False


class TestInterval:
    SCHEDULE = TestPause.SCHEDULE

    def test_the_tick_is_rescheduled_keeping_state_and_target(self, prov, clients) -> None:
        clients["scheduler"].get_schedule.return_value = {**self.SCHEDULE, "State": "DISABLED"}
        assert prov.set_tick_interval("t", minutes=15) is True
        call = clients["scheduler"].update_schedule.call_args.kwargs
        assert call["ScheduleExpression"] == "rate(15 minutes)"
        assert call["State"] == "DISABLED"  # a paused connector stays paused
        assert call["Target"]["Arn"] == FUNCTION_ARN
        assert call["Target"]["RoleArn"] == TICK_ROLE
        assert json.loads(call["Target"]["Input"]) == {"action": "tick", "intervalSeconds": 900}
        assert "Arn" not in call

    def test_an_unchanged_interval_is_left_alone(self, prov, clients) -> None:
        clients["scheduler"].get_schedule.return_value = {
            **self.SCHEDULE,
            "Target": {
                **self.SCHEDULE["Target"],
                "Input": '{"action": "tick", "intervalSeconds": 60}',
            },
        }
        assert prov.set_tick_interval("t", minutes=1) is True
        clients["scheduler"].update_schedule.assert_not_called()

    def test_no_schedule_is_false(self, prov, clients) -> None:
        clients["scheduler"].get_schedule.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "GetSchedule"
        )
        assert prov.set_tick_interval("t", minutes=5) is False


def test_refresh_rewrites_the_policy_and_the_identity_tags(prov, clients) -> None:
    prov.refresh_poll_role_policy(
        CONNECTOR_ID,
        tenant_id="t1",
        state_pk=STATE_PK,
        connectors_table="ml-dev-connectors",
        integration_ids=["int-1"],
        execute_api_arns=["arn:aws:execute-api:us-east-1:1:api/v1/*/assets*"],
    )
    assert _statements(clients)["SelfInvoke"]["Resource"] == [FUNCTION_ARN]
    clients["iam"].tag_role.assert_called_once()


def test_refresh_converges_the_connector_type_tag(prov, clients) -> None:
    prov.refresh_poll_role_policy(
        CONNECTOR_ID,
        tenant_id="t1",
        connector_type="tams",
        state_pk=STATE_PK,
        connectors_table="ml-dev-connectors",
        integration_ids=["int-1"],
        execute_api_arns=["arn:aws:execute-api:us-east-1:1:api/v1/*/assets*"],
    )
    tags = {t["Key"]: t["Value"] for t in clients["iam"].tag_role.call_args.kwargs["Tags"]}
    assert tags["ConnectorType"] == "tams"


def test_patching_sleep_is_not_needed_for_an_existing_role(prov, clients) -> None:
    with patch.object(provisioner_module.time, "sleep") as sleep:
        clients["iam"].create_role.side_effect = clients[
            "iam"
        ].exceptions.EntityAlreadyExistsException()
        prov.provision_poll_connector(**_kwargs())
    sleep.assert_not_called()
