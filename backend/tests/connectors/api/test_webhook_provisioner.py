"""The webhook-mode resources the provisioner creates and deletes."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from connectors.api import provisioner as provisioner_module
from connectors.api.provisioner import ConnectorProvisioner

# The provisioner's own binding (the Lambda layout imports ``domain`` bare), so its
# exception class is the one ``pytest.raises`` matches.
hooks = provisioner_module.hooks

CID = "c0ffee12-3456-4789-abcd-ef0123456789"
TENANT = "tenant-a"
ACCOUNT = "123456789012"
SECRET_NAME = f"ml-dev/{TENANT}/connector/{CID}/webhook-key"
SECRET_ARN = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:{SECRET_NAME}-AbC123"


def _error(code: str, message: str = "refused") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "Op")


@pytest.fixture
def prov() -> ConnectorProvisioner:
    sqs = MagicMock()
    sqs.create_queue.side_effect = lambda QueueName, **_: {
        "QueueUrl": f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{QueueName}"
    }
    sqs.get_queue_attributes.side_effect = lambda QueueUrl, **_: {
        "Attributes": {"QueueArn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:{QueueUrl.rsplit('/', 1)[-1]}"}
    }
    secrets = MagicMock()
    secrets.get_random_password.return_value = {"RandomPassword": "k" * 64}
    secrets.create_secret.return_value = {"ARN": SECRET_ARN}
    return ConnectorProvisioner(
        region="us-east-1",
        account_id=ACCOUNT,
        sqs_client=sqs,
        lambda_client=MagicMock(),
        iam_client=MagicMock(),
        logs_client=MagicMock(),
        scheduler_client=MagicMock(),
        secretsmanager_client=secrets,
    )


class TestQueues:
    def test_the_hooks_queue_is_fifo_encrypted_and_redrives_after_five(self, prov) -> None:
        queue = prov.create_hooks_queue(
            CID, TENANT, dlq_arn="arn:dlq", timeout_seconds=60, remaining_ms=lambda: 300_000
        )
        kwargs = prov.sqs.create_queue.call_args.kwargs
        assert kwargs["QueueName"] == "ml-dev-connector-c0ffee12-hooks.fifo"
        attributes = kwargs["Attributes"]
        assert attributes["FifoQueue"] == "true"
        assert attributes["ContentBasedDeduplication"] == "false"
        assert attributes["SqsManagedSseEnabled"] == "true"
        assert attributes["MessageRetentionPeriod"] == "86400"
        assert attributes["VisibilityTimeout"] == "360"
        assert json.loads(attributes["RedrivePolicy"]) == {
            "deadLetterTargetArn": "arn:dlq",
            "maxReceiveCount": 5,
        }
        assert queue["arn"].endswith(":ml-dev-connector-c0ffee12-hooks.fifo")

    def test_the_dlq_keeps_fourteen_days_and_is_tagged_for_the_dlq_views(self, prov) -> None:
        prov.create_hooks_dlq(CID, TENANT)
        kwargs = prov.sqs.create_queue.call_args.kwargs
        assert kwargs["QueueName"] == "ml-dev-connector-c0ffee12-hooks-dlq.fifo"
        assert kwargs["Attributes"]["MessageRetentionPeriod"] == "1209600"
        assert kwargs["tags"]["medialake:replay-target"] == "ml-dev-connector-c0ffee12-hooks.fifo"

    def test_a_recently_deleted_name_is_waited_out_once(self, prov) -> None:
        sleep = MagicMock()
        created = {"QueueUrl": "https://sqs.us-east-1.amazonaws.com/1/q.fifo"}
        prov.sqs.create_queue.side_effect = [
            _error("AWS.SimpleQueueService.QueueDeletedRecently"),
            created,
        ]
        prov.create_hooks_dlq(CID, TENANT, remaining_ms=lambda: 280_000, sleep=sleep)
        sleep.assert_called_once_with(65)
        assert prov.sqs.create_queue.call_count == 2

    def test_a_second_refusal_is_queue_recently_deleted(self, prov) -> None:
        prov.sqs.create_queue.side_effect = [
            _error("QueueDeletedRecently"),
            _error("QueueDeletedRecently"),
        ]
        with pytest.raises(hooks.WebhookStepFailed) as failed:
            prov.create_hooks_dlq(CID, TENANT, remaining_ms=lambda: 280_000, sleep=MagicMock())
        assert failed.value.reason == "QUEUE_RECENTLY_DELETED"

    def test_too_little_time_left_fails_without_sleeping(self, prov) -> None:
        sleep = MagicMock()
        prov.sqs.create_queue.side_effect = [_error("QueueDeletedRecently")]
        with pytest.raises(hooks.WebhookStepFailed) as failed:
            prov.create_hooks_dlq(CID, TENANT, remaining_ms=lambda: 239_999, sleep=sleep)
        assert failed.value.reason == "QUEUE_RECENTLY_DELETED"
        sleep.assert_not_called()

    def test_the_visibility_follows_the_worker_timeout(self, prov) -> None:
        assert prov.set_hooks_visibility_timeout("https://q", 90) == 540
        prov.sqs.set_queue_attributes.assert_called_once_with(
            QueueUrl="https://q", Attributes={"VisibilityTimeout": "540"}
        )

    def test_a_queue_already_gone_counts_as_deleted(self, prov) -> None:
        prov.sqs.delete_queue.side_effect = _error("AWS.SimpleQueueService.NonExistentQueue")
        assert prov.delete_hooks_queue("https://q")


class TestKeySecret:
    def _create(self, prov, **kwargs) -> str:
        return prov.create_webhook_key_secret(
            tenant_id=TENANT,
            connector_id=CID,
            ingress_role_name="ml-dev-webhooks-ingress",
            sleep=kwargs.pop("sleep", MagicMock()),
        )

    def test_a_new_key_with_its_tags_and_resource_policy(self, prov) -> None:
        assert self._create(prov) == SECRET_ARN
        sm = prov.secretsmanager
        sm.get_random_password.assert_called_once_with(PasswordLength=64, ExcludePunctuation=True)
        created = sm.create_secret.call_args.kwargs
        assert created["Name"] == SECRET_NAME
        assert json.loads(created["SecretString"]) == {"value": "k" * 64}
        tags = {t["Key"]: t["Value"] for t in created["Tags"]}
        assert tags["tenant_id"] == TENANT
        assert tags["connector_id"] == CID
        assert tags["media_lake_service"] == "connectors"
        policy = sm.put_resource_policy.call_args.kwargs
        assert policy["SecretId"] == SECRET_ARN
        assert policy["BlockPublicPolicy"] is True
        assert policy["ResourcePolicy"] == hooks.key_secret_policy(
            account_id=ACCOUNT,
            worker_role_name="ml-dev-connector-c0ffee12-role",
            ingress_role_name="ml-dev-webhooks-ingress",
        )
        sm.get_secret_value.assert_not_called()

    def test_a_name_still_reserved_is_retried_with_backoff(self, prov) -> None:
        sleep = MagicMock()
        sm = prov.secretsmanager
        sm.describe_secret.return_value = {"ARN": SECRET_ARN}
        sm.create_secret.side_effect = [
            _error("InvalidRequestException", "scheduled for deletion"),
            _error("InvalidRequestException", "scheduled for deletion"),
            {"ARN": SECRET_ARN},
        ]
        assert self._create(prov, sleep=sleep) == SECRET_ARN
        assert [c.args[0] for c in sleep.call_args_list] == [1, 2]
        sm.restore_secret.assert_not_called()

    def test_a_leftover_deleted_without_forcing_is_restored_only_to_force_delete_it(
        self, prov
    ) -> None:
        sm = prov.secretsmanager
        sm.describe_secret.return_value = {"ARN": SECRET_ARN, "DeletedDate": "2026-11-01"}
        sm.create_secret.side_effect = [
            _error("InvalidRequestException", "scheduled for deletion"),
            {"ARN": SECRET_ARN},
        ]
        self._create(prov)
        sm.restore_secret.assert_called_once_with(SecretId=SECRET_NAME)
        sm.delete_secret.assert_called_once_with(
            SecretId=SECRET_NAME, ForceDeleteWithoutRecovery=True
        )
        # Never reused: the second create writes a fresh value, never PutSecretValue.
        sm.put_secret_value.assert_not_called()
        assert sm.create_secret.call_count == 2

    def test_a_name_that_stays_taken_is_webhook_key_name_in_use(self, prov) -> None:
        sleep = MagicMock()
        sm = prov.secretsmanager
        sm.describe_secret.return_value = {"ARN": SECRET_ARN}
        sm.create_secret.side_effect = _error("InvalidRequestException", "scheduled")
        with pytest.raises(hooks.WebhookStepFailed) as failed:
            self._create(prov, sleep=sleep)
        assert failed.value.reason == "WEBHOOK_KEY_NAME_IN_USE"
        assert [c.args[0] for c in sleep.call_args_list] == [1, 2, 4, 8]

    def test_a_live_leftover_of_this_connector_is_force_deleted_and_replaced(self, prov) -> None:
        sm = prov.secretsmanager
        sm.describe_secret.return_value = {
            "ARN": SECRET_ARN,
            "Tags": [
                {"Key": "tenant_id", "Value": TENANT},
                {"Key": "connector_id", "Value": CID},
            ],
        }
        sm.create_secret.side_effect = [_error("ResourceExistsException"), {"ARN": "arn:new"}]
        assert self._create(prov) == "arn:new"
        sm.delete_secret.assert_called_once_with(
            SecretId=SECRET_NAME, ForceDeleteWithoutRecovery=True
        )
        sm.put_secret_value.assert_not_called()

    @pytest.mark.parametrize(
        "tags",
        [[], [{"Key": "tenant_id", "Value": TENANT}, {"Key": "connector_id", "Value": "other"}]],
        ids=["missing", "other-connector"],
    )
    def test_a_live_secret_that_is_not_ours_is_left_alone(self, prov, tags) -> None:
        sm = prov.secretsmanager
        sm.describe_secret.return_value = {"ARN": SECRET_ARN, "Tags": tags}
        sm.create_secret.side_effect = [_error("ResourceExistsException")]
        with pytest.raises(hooks.WebhookStepFailed) as failed:
            self._create(prov)
        assert failed.value.reason == "WEBHOOK_KEY_NAME_IN_USE"
        sm.delete_secret.assert_not_called()

    def test_a_policy_that_cannot_be_attached_deletes_the_new_secret(self, prov) -> None:
        sm = prov.secretsmanager
        sm.put_resource_policy.side_effect = _error("AccessDeniedException")
        with pytest.raises(ClientError):
            self._create(prov)
        sm.delete_secret.assert_called_once_with(
            SecretId=SECRET_ARN, ForceDeleteWithoutRecovery=True
        )

    def test_every_delete_is_forced(self, prov) -> None:
        assert prov.delete_webhook_key_secret(SECRET_ARN)
        prov.secretsmanager.delete_secret.assert_called_once_with(
            SecretId=SECRET_ARN, ForceDeleteWithoutRecovery=True
        )
        prov.secretsmanager.delete_secret.side_effect = _error("ResourceNotFoundException")
        assert prov.delete_webhook_key_secret(SECRET_ARN)


class TestMappingAndWorker:
    def test_the_hooks_mapping_is_created_disabled(self, prov) -> None:
        prov.lambda_client.create_event_source_mapping.return_value = {"UUID": "esm-1"}
        assert (
            prov.create_hooks_event_source_mapping(queue_arn="arn:q", function_name="fn") == "esm-1"
        )
        prov.lambda_client.create_event_source_mapping.assert_called_once_with(
            EventSourceArn="arn:q",
            FunctionName="fn",
            BatchSize=10,
            Enabled=False,
            FunctionResponseTypes=["ReportBatchItemFailures"],
        )

    def test_a_mapping_is_disabled_before_it_is_deleted(self, prov) -> None:
        assert prov.delete_hooks_mapping("esm-1")
        calls = [c[0] for c in prov.lambda_client.method_calls]
        assert calls == ["update_event_source_mapping", "delete_event_source_mapping"]

    def test_a_mapping_still_disabling_is_deleted_once_it_settles(self, prov) -> None:
        # Seen live: the delete sent straight after the disable is refused while the
        # mapping is Disabling, which left the mapping behind after a switch to poll.
        in_use = _error("ResourceInUseException", "Cannot delete the event source mapping")
        prov.lambda_client.delete_event_source_mapping.side_effect = [in_use, in_use, {}]
        slept: list[float] = []

        assert prov.delete_hooks_mapping("esm-1", sleep=slept.append)
        assert prov.lambda_client.delete_event_source_mapping.call_count == 3
        assert slept == [provisioner_module.HOOKS_MAPPING_DELETE_DELAY_SECONDS] * 2

    def test_a_mapping_that_stays_in_use_is_retained(self, prov) -> None:
        prov.lambda_client.delete_event_source_mapping.side_effect = _error(
            "ResourceInUseException"
        )
        slept: list[float] = []

        assert not prov.delete_hooks_mapping("esm-1", sleep=slept.append)
        attempts = provisioner_module.HOOKS_MAPPING_DELETE_ATTEMPTS
        assert prov.lambda_client.delete_event_source_mapping.call_count == attempts
        assert len(slept) == attempts - 1

    def test_any_other_delete_failure_is_not_retried(self, prov) -> None:
        prov.lambda_client.delete_event_source_mapping.side_effect = _error("AccessDeniedException")
        slept: list[float] = []

        assert not prov.delete_hooks_mapping("esm-1", sleep=slept.append)
        prov.lambda_client.delete_event_source_mapping.assert_called_once()
        assert slept == []

    def test_deprovision_can_keep_the_worker(self, prov) -> None:
        prov.deprovision_connector(
            CID,
            {"lambdaFunctionName": "fn", "tickScheduleName": "tick"},
            keep_worker=True,
        )
        prov.lambda_client.delete_function.assert_not_called()
        prov.logs.delete_log_group.assert_not_called()
        prov.iam.delete_role.assert_not_called()
        prov.scheduler.delete_schedule.assert_called_once()

    def test_the_worker_is_deleted_function_log_group_role(self, prov) -> None:
        prov.iam.list_role_policies.return_value = {"PolicyNames": ["p"]}
        assert prov.delete_worker(CID, "fn") == []
        prov.lambda_client.delete_function.assert_called_once_with(FunctionName="fn")
        prov.logs.delete_log_group.assert_called_once_with(logGroupName="/aws/lambda/fn")
        prov.iam.delete_role.assert_called_once_with(RoleName="ml-dev-connector-c0ffee12-role")


class TestWorkerRolePolicy:
    def _policy(self, prov, **hooks_inputs) -> list[dict]:
        document = prov._poll_role_policy_document(
            CID,
            tenant_id=TENANT,
            state_pk="TENANT#tenant-a#CONNECTOR#c",
            connectors_table="connectors",
            function_name="fn",
            integration_ids=[],
            execute_api_arns=[],
            **hooks_inputs,
        )
        return json.loads(document)["Statement"]

    def test_a_worker_that_publishes_its_events_may_put_only_its_own(self, prov) -> None:
        from connectors.domain.published_events import published_detail_types

        types = published_detail_types("tams")
        statements = {
            s["Sid"]: s
            for s in self._policy(
                prov, event_bus_name="ml-dev-events", published_detail_types=types
            )
        }
        publish = statements["PublishConnectorEvents"]
        assert publish["Action"] == ["events:PutEvents"]
        assert publish["Resource"] == [
            f"arn:aws:events:us-east-1:{ACCOUNT}:event-bus/ml-dev-events",
            f"arn:aws:events:us-east-1:{ACCOUNT}:event-busv2/ml-dev-events/*",
        ]
        assert publish["Condition"] == {
            "StringEquals": {
                "events:source": ["media-lake.connectors"],
                "events:detail-type": sorted(types),
            }
        }
        assert len(types) == 11 and all(t.startswith("Tams") for t in types)
        assert "TamsDerivedSourceCreated" not in types  # a pipeline node's, not the worker's
        assert "dynamodb:UpdateItem" in statements["ConnectorPartition"]["Action"]

    def test_no_publish_grant_without_a_bus_or_detail_types(self, prov) -> None:
        for inputs in (
            {},
            {"event_bus_name": "ml-dev-events"},
            {"event_bus_name": "ml-dev-events", "published_detail_types": ()},
        ):
            statements = {s["Sid"]: s for s in self._policy(prov, **inputs)}
            assert "PublishConnectorEvents" not in statements
            assert "dynamodb:UpdateItem" not in statements["ConnectorPartition"]["Action"]

    def test_no_hooks_grants_in_poll_mode(self, prov) -> None:
        sids = {s["Sid"] for s in self._policy(prov)}
        assert not sids & {"HooksQueue", "WebhookKey", "WebhookKeyGenerate"}

    def test_webhook_mode_grants_its_own_queue_and_key_only(self, prov) -> None:
        queue_arn = f"arn:aws:sqs:us-east-1:{ACCOUNT}:ml-dev-connector-c0ffee12-hooks.fifo"
        statements = {
            s["Sid"]: s
            for s in self._policy(
                prov, hooks_queue_arn=queue_arn, webhook_key_secret_name=SECRET_NAME
            )
        }
        assert statements["HooksQueue"]["Resource"] == [queue_arn]
        assert sorted(statements["HooksQueue"]["Action"]) == [
            "sqs:ChangeMessageVisibility",
            "sqs:DeleteMessage",
            "sqs:GetQueueAttributes",
            "sqs:ReceiveMessage",
            "sqs:SendMessage",
        ]
        assert statements["WebhookKey"]["Resource"] == [
            f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:{SECRET_NAME}-??????"
        ]
        assert sorted(statements["WebhookKey"]["Action"]) == [
            "secretsmanager:DescribeSecret",
            "secretsmanager:GetSecretValue",
            "secretsmanager:PutSecretValue",
        ]
        assert statements["WebhookKeyGenerate"] == {
            "Sid": "WebhookKeyGenerate",
            "Effect": "Allow",
            "Action": ["secretsmanager:GetRandomPassword"],
            "Resource": ["*"],
        }
