"""Unit tests for ConnectorProvisioner (Gap 2).

Tests runtime provisioning of SQS queues, EventBridge rules,
and scheduled sync for per-connector infrastructure.

Every connector provisions its OWN Worker Lambda from a published
Version Catalog artifact on its OWN scoped role — there is no shared ``ConnectorLambdaRole``
and no shared-Lambda fallback. The Harness has a single Tier-1 SQS DLQ (no Tier-2), and the
Worker has no Lambda ``DeadLetterConfig`` (it never fires for SQS event-source mappings).
"""

import fnmatch
import json
import os
from unittest.mock import MagicMock, patch

# setdefault, not assignment: these are process-global and this module used to
# force POWERTOOLS_DEV on, which switches Powertools to pretty-printed logs for
# every test in the same process and broke sibling suites that assert on log
# output.
os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "test-connector")

import pytest

# ``api.provisioner`` rather than a bare ``provisioner`` import: the connectors
# conftest already puts backend/src/connectors on sys.path (so the runtime-style
# ``from domain.naming import ...`` inside the module resolves). Inserting
# connectors/api onto sys.path as well, as this module used to, makes the bare
# name ``repository`` resolve to connectors/api/repository.py for the whole
# process — which is what broke the config domain's ConfigRepository import.
from api.provisioner import ConnectorProvisioner, PlatformBucketError  # noqa: E402

# Every connector now provisions its own Worker from a published version artifact —
# there is NO shared-Lambda fallback. These kwargs supply that artifact.
VERSION_KWARGS = {
    "version_s3_bucket": "artifact-bucket",
    "version_s3_key": "connectors/s3/2.0.0.zip",
    "deployed_version": "s3#2.0.0",
}


@pytest.fixture
def mock_sqs():
    sqs = MagicMock()
    sqs.create_queue.return_value = {"QueueUrl": "https://sqs.us-east-1.amazonaws.com/123/test-q"}
    sqs.get_queue_attributes.return_value = {
        "Attributes": {"QueueArn": "arn:aws:sqs:us-east-1:123:test-q"}
    }
    return sqs


@pytest.fixture
def mock_events():
    return MagicMock()


@pytest.fixture
def mock_s3():
    s3 = MagicMock()
    s3.get_bucket_notification_configuration.return_value = {}
    return s3


@pytest.fixture
def mock_scheduler():
    return MagicMock()


@pytest.fixture
def mock_lambda():
    mock = MagicMock()
    mock.create_event_source_mapping.return_value = {"UUID": "esm-uuid-123"}
    mock.create_function.return_value = {
        "FunctionArn": "arn:aws:lambda:us-east-1:123:function:test-fn"
    }
    mock.get_function.return_value = {"Configuration": {"State": "Active"}}
    return mock


@pytest.fixture
def mock_iam():
    """Mock IAM client for per-connector role creation.

    ``provision_connector`` always creates a scoped per-connector IAM role via
    ``_create_connector_role``, so the role-creation surface must be mocked.
    """
    iam = MagicMock()
    iam.create_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"}
    }
    iam.get_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"}
    }
    iam.exceptions.EntityAlreadyExistsException = type(
        "EntityAlreadyExistsException", (Exception,), {}
    )
    return iam


@pytest.fixture
def provisioner(mock_sqs, mock_events, mock_s3, mock_scheduler, mock_lambda, mock_iam, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with patch("provisioner.time.sleep"):
        prov = ConnectorProvisioner(
            region="us-east-1",
            # Explicit account_id avoids a real STS GetCallerIdentity call when the
            # per-connector IAM role policy is built.
            account_id="123456789012",
            sqs_client=mock_sqs,
            events_client=mock_events,
            s3_client=mock_s3,
            scheduler_client=mock_scheduler,
            lambda_client=mock_lambda,
            iam_client=mock_iam,
            logs_client=MagicMock(),
        )
        yield prov


CONNECTOR_ID = "abc12345-6789-0000-0000-000000000000"
TENANT_ID = "tenant-1"
BUCKET_NAME = "my-bucket"
BUCKET_REGION = "us-east-1"


def _provision(provisioner, **overrides):
    """Provision with the mandatory version artifact plus any overrides."""
    kwargs = {
        "connector_id": CONNECTOR_ID,
        "tenant_id": TENANT_ID,
        "bucket_name": BUCKET_NAME,
        "bucket_region": BUCKET_REGION,
        "event_bus_name": "test-event-bus",
        **VERSION_KWARGS,
    }
    kwargs.update(overrides)
    return provisioner.provision_connector(**kwargs)


class TestProvisionConnector:
    """Tests for provision_connector method."""

    def test_creates_two_sqs_queues(self, provisioner, mock_sqs):
        _provision(provisioner)
        # Tier-1 DLQ + ingestion queue = 2 create_queue calls (no Tier-2).
        assert mock_sqs.create_queue.call_count == 2

    def test_creates_eventbridge_rule(self, provisioner, mock_events):
        _provision(provisioner)
        mock_events.put_rule.assert_called_once()
        mock_events.put_targets.assert_called_once()

    def test_rule_targets_only_ingestion_queue_without_stats_env(
        self, provisioner, mock_events, monkeypatch
    ):
        # Without QUEUE_STATS_TRIGGER_QUEUE_ARN configured, the rule carries the
        # ingestion queue target only (backward-compatible provisioning path).
        monkeypatch.delenv("QUEUE_STATS_TRIGGER_QUEUE_ARN", raising=False)
        _provision(provisioner)
        targets = mock_events.put_targets.call_args.kwargs["Targets"]
        assert len(targets) == 1
        assert targets[0]["Id"] == "connector-abc12345"

    def test_rule_adds_arrival_side_queue_stats_target(self, provisioner, mock_events, monkeypatch):
        # With the sampler trigger queue configured, the SAME per-connector rule
        # also nudges the queue-stats sampler with a static tenant/connector
        # payload, so the live gauge samples on ARRIVAL (not only after the
        # Worker drains via ObjectIngested).
        stats_arn = "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-queue-stats"
        monkeypatch.setenv("QUEUE_STATS_TRIGGER_QUEUE_ARN", stats_arn)
        _provision(provisioner)
        targets = mock_events.put_targets.call_args.kwargs["Targets"]
        assert [t["Id"] for t in targets] == [
            "connector-abc12345",
            "connector-abc12345-stats",
        ]
        stats_target = targets[1]
        assert stats_target["Arn"] == stats_arn
        # The static template must parse into the exact trigger shape
        # parse_trigger() accepts: {"detail": {tenant_id, connector_id}}.
        payload = json.loads(stats_target["InputTransformer"]["InputTemplate"])
        assert payload == {"detail": {"tenant_id": TENANT_ID, "connector_id": CONNECTOR_ID}}

    @pytest.mark.parametrize(
        "stats_arn",
        [
            # The hub's trigger queue seen from a satellite account's rule: EventBridge
            # rejects a cross-account SQS target without a RoleArn, which rolled the
            # whole connector back ("RoleArn is required for target ...").
            "arn:aws:sqs:us-east-1:210987654321:ml-dev-connector-queue-stats",
            # Same account, another Region: EventBridge has no cross-Region SQS targets.
            "arn:aws:sqs:eu-west-1:123456789012:ml-dev-connector-queue-stats",
        ],
    )
    def test_rule_skips_a_stats_queue_it_cannot_target(
        self, provisioner, mock_events, monkeypatch, stats_arn
    ):
        monkeypatch.setenv("QUEUE_STATS_TRIGGER_QUEUE_ARN", stats_arn)
        _provision(provisioner)
        targets = mock_events.put_targets.call_args.kwargs["Targets"]
        assert [t["Id"] for t in targets] == ["connector-abc12345"]

    def test_enables_eventbridge_on_bucket(self, provisioner, mock_s3):
        _provision(provisioner)
        mock_s3.put_bucket_notification_configuration.assert_called_once()

    def test_returns_resource_identifiers(self, provisioner):
        result = _provision(provisioner)
        assert "sqsQueueUrl" in result
        assert "sqsQueueArn" in result
        assert "dlqTier1Url" in result
        assert "eventBridgeRuleName" in result
        # No Tier-2 SQS queue is provisioned.
        assert "dlqTier2Url" not in result
        assert "dlqTier2Arn" not in result

    def test_event_pattern_includes_bucket(self, provisioner, mock_events):
        _provision(provisioner)
        call_args = mock_events.put_rule.call_args
        pattern = json.loads(call_args.kwargs.get("EventPattern", "{}"))
        assert pattern["detail"]["bucket"]["name"] == ["my-bucket"]

    def test_event_pattern_includes_prefix(self, provisioner, mock_events):
        _provision(provisioner, prefix="media/")
        call_args = mock_events.put_rule.call_args
        pattern = json.loads(call_args.kwargs.get("EventPattern", "{}"))
        assert pattern["detail"]["object"]["key"] == [{"prefix": "media/"}]

    def test_skips_eventbridge_if_already_enabled(self, provisioner, mock_s3):
        mock_s3.get_bucket_notification_configuration.return_value = {
            "EventBridgeConfiguration": {}
        }
        _provision(provisioner)
        mock_s3.put_bucket_notification_configuration.assert_not_called()

    def test_redrive_policy_on_ingestion_queue(self, provisioner, mock_sqs):
        _provision(provisioner, max_receive_count=5)
        # Second create_queue call is the ingestion queue (first is the Tier-1 DLQ).
        ingestion_call = mock_sqs.create_queue.call_args_list[1]
        redrive = json.loads(ingestion_call.kwargs["Attributes"]["RedrivePolicy"])
        assert redrive["maxReceiveCount"] == 5

    def test_sets_sqs_queue_policy_for_eventbridge(self, provisioner, mock_sqs):
        _provision(provisioner)
        mock_sqs.set_queue_attributes.assert_called_once()
        call_args = mock_sqs.set_queue_attributes.call_args
        policy = json.loads(call_args.kwargs["Attributes"]["Policy"])
        assert policy["Statement"][0]["Principal"]["Service"] == "events.amazonaws.com"
        assert policy["Statement"][0]["Action"] == "sqs:SendMessage"

    def test_raises_without_version_artifact_no_shared_fallback(self, provisioner, mock_lambda):
        """No shared-Lambda fallback — a version artifact is mandatory."""
        with pytest.raises(ValueError, match="version artifact"):
            provisioner.provision_connector(
                connector_id=CONNECTOR_ID,
                tenant_id=TENANT_ID,
                bucket_name=BUCKET_NAME,
                bucket_region=BUCKET_REGION,
                event_bus_name="test-event-bus",
            )
        mock_lambda.create_event_source_mapping.assert_not_called()
        mock_lambda.create_function.assert_not_called()

    def test_creates_per_connector_lambda(self, provisioner, mock_lambda):
        mock_lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:ml-dev-connector-abc12345-ingest"
        }
        mock_lambda.get_function.return_value = {"Configuration": {"State": "Active"}}
        result = _provision(provisioner)
        mock_lambda.create_function.assert_called_once()
        create_kwargs = mock_lambda.create_function.call_args.kwargs
        assert create_kwargs["FunctionName"] == "ml-dev-connector-abc12345-ingest"
        assert create_kwargs["Runtime"] == "python3.13"
        assert create_kwargs["Architectures"] == ["arm64"]
        assert result.get("lambdaFunctionName") == "ml-dev-connector-abc12345-ingest"
        assert result.get("deployedVersion") == "s3#2.0.0"
        # ESM should also be created using the new Lambda ARN.
        mock_lambda.create_event_source_mapping.assert_called_once()

    def test_worker_has_no_dead_letter_config(self, provisioner, mock_lambda):
        """The Worker has no Lambda DeadLetterConfig (it never fires for SQS ESM)."""
        mock_lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:ml-dev-connector-abc12345-ingest"
        }
        mock_lambda.get_function.return_value = {"Configuration": {"State": "Active"}}
        _provision(provisioner)
        create_kwargs = mock_lambda.create_function.call_args.kwargs
        assert "DeadLetterConfig" not in create_kwargs

    def test_scoped_role_grants_execute_api_when_arn_supplied(self, provisioner, mock_iam):
        """The per-connector role can invoke the Asset Service (execute-api) — there is
        no shared role that carries this grant."""
        _provision(
            provisioner,
            asset_api_execute_arn="arn:aws:execute-api:us-east-1:123456789012:restid/v1/*/assets*",
        )
        mock_iam.put_role_policy.assert_called_once()
        policy = json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        sids = {s.get("Sid") for s in policy["Statement"]}
        assert "AssetServiceInvoke" in sids
        invoke = next(s for s in policy["Statement"] if s.get("Sid") == "AssetServiceInvoke")
        assert invoke["Action"] == ["execute-api:Invoke"]
        assert invoke["Resource"] == [
            "arn:aws:execute-api:us-east-1:123456789012:restid/v1/*/assets*"
        ]

    def test_scoped_role_sqs_grant_excludes_tier2(self, provisioner, mock_iam):
        """The scoped role's SQS grant targets only the ingestion queue + Tier-1 DLQ."""
        _provision(provisioner)
        policy = json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        sqs_stmt = next(s for s in policy["Statement"] if s.get("Sid") == "SQSAccess")
        # Exactly two ARNs: ingestion queue + Tier-1 DLQ (no Tier-2).
        assert len(sqs_stmt["Resource"]) == 2
        # The worker defers a refused object (ROOT_NOT_ACCEPTING) on its own queue.
        assert "sqs:ChangeMessageVisibility" in sqs_stmt["Action"]

    def test_human_review_grant_and_env_when_table_supplied(
        self, provisioner, mock_iam, mock_lambda
    ):
        """Same-account provisioning grants the scoped role Human Review
        DynamoDB write + passes HUMAN_REVIEW_TABLE to the Worker."""
        _provision(provisioner, human_review_table="ml-dev-human-review")
        policy = json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        hr_stmt = next(s for s in policy["Statement"] if s.get("Sid") == "HumanReviewWrite")
        assert "dynamodb:PutItem" in hr_stmt["Action"]
        assert hr_stmt["Resource"] == [
            "arn:aws:dynamodb:us-east-1:123456789012:table/ml-dev-human-review"
        ]
        env = mock_lambda.create_function.call_args.kwargs["Environment"]["Variables"]
        assert env["HUMAN_REVIEW_TABLE"] == "ml-dev-human-review"

    def test_ingest_lambda_gets_the_sdk_retry_policy(self, provisioner, mock_lambda):
        """The per-connector ingest Lambda carries the same retry policy as CDK functions.

        Its timeout defaults to 300 s, so it gets the background budget.
        """
        _provision(provisioner)
        kwargs = mock_lambda.create_function.call_args.kwargs
        env = kwargs["Environment"]["Variables"]
        assert kwargs["Timeout"] == 300
        assert (env["AWS_RETRY_MODE"], env["AWS_MAX_ATTEMPTS"]) == ("standard", "8")
        assert env["CONNECTOR_ID"]

    def test_no_human_review_grant_when_table_absent(self, provisioner, mock_iam):
        """Cross-account (no table supplied) → no Human Review grant (Worker falls back)."""
        _provision(provisioner)
        policy = json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        assert not [s for s in policy["Statement"] if s.get("Sid") == "HumanReviewWrite"]

    def test_checksum_compute_enqueue_grant_and_env_when_queue_supplied(
        self, provisioner, mock_iam, mock_lambda
    ):
        """Same-account provisioning grants the scoped role SendMessage on the
        compute queue + passes CHECKSUM_COMPUTE_QUEUE_URL to the Worker."""
        _provision(
            provisioner,
            checksum_compute_queue_url="https://sqs/ml-dev-checksum-compute",
            checksum_compute_queue_arn="arn:aws:sqs:us-east-1:123456789012:ml-dev-checksum-compute",
        )
        policy = json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        stmt = next(s for s in policy["Statement"] if s.get("Sid") == "ChecksumComputeEnqueue")
        assert stmt["Action"] == ["sqs:SendMessage"]
        assert stmt["Resource"] == ["arn:aws:sqs:us-east-1:123456789012:ml-dev-checksum-compute"]
        env = mock_lambda.create_function.call_args.kwargs["Environment"]["Variables"]
        assert env["CHECKSUM_COMPUTE_QUEUE_URL"] == "https://sqs/ml-dev-checksum-compute"

    def test_no_checksum_compute_grant_when_queue_absent(self, provisioner, mock_iam):
        """Cross-account (no queue supplied) → no enqueue grant."""
        _provision(provisioner)
        policy = json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        assert not [s for s in policy["Statement"] if s.get("Sid") == "ChecksumComputeEnqueue"]

    def test_raises_when_per_connector_lambda_create_fails(self, provisioner, mock_lambda):
        """Per-connector Lambda creation failure is fatal — no silent fallback."""
        mock_lambda.create_function.side_effect = Exception("Access denied")
        with pytest.raises(RuntimeError, match="Per-connector Lambda creation failed"):
            _provision(provisioner)
        # No ESM is created because provisioning aborts before that step.
        mock_lambda.create_event_source_mapping.assert_not_called()

    def test_waits_for_lambda_active_state(self, provisioner, mock_lambda):
        mock_lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:ml-dev-connector-abc12345-ingest"
        }
        # Simulate Pending → Active transition.
        mock_lambda.get_function.side_effect = [
            {"Configuration": {"State": "Pending"}},
            {"Configuration": {"State": "Active"}},
        ]
        result = _provision(provisioner)
        assert mock_lambda.get_function.call_count == 2
        assert result.get("lambdaFunctionName") == "ml-dev-connector-abc12345-ingest"


class TestDeprovisionConnector:
    """Tests for deprovision_connector method."""

    def test_removes_eventbridge_targets_and_rule(self, provisioner, mock_events):
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {"eventBridgeRuleName": "ml-dev-connector-abc12345-rule"},
        )
        mock_events.remove_targets.assert_called_once()
        mock_events.delete_rule.assert_called_once()

    def test_deletes_sqs_queues_including_legacy_tier2(self, provisioner, mock_sqs):
        """Deprovision still tolerates a legacy ``dlqTier2Url`` so connectors that predate the single DLQ tier
        can be fully torn down."""
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {
                "sqsQueueUrl": "https://sqs/q1",
                "dlqTier1Url": "https://sqs/q2",
                "dlqTier2Url": "https://sqs/q3",
            },
        )
        assert mock_sqs.delete_queue.call_count == 3

    def test_handles_missing_resources_gracefully(self, provisioner, mock_events, mock_sqs):
        # Should not raise even with empty resources
        provisioner.deprovision_connector("abc12345", {})
        mock_events.remove_targets.assert_not_called()
        mock_sqs.delete_queue.assert_not_called()

    def test_deletes_event_source_mapping(self, provisioner, mock_lambda):
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {"eventSourceMappingUUID": "esm-uuid-123"},
        )
        mock_lambda.delete_event_source_mapping.assert_called_once_with(UUID="esm-uuid-123")

    def test_deletes_per_connector_lambda(self, provisioner, mock_lambda):
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {"lambdaFunctionName": "ml-dev-connector-abc12345-ingest"},
        )
        mock_lambda.delete_function.assert_called_once_with(
            FunctionName="ml-dev-connector-abc12345-ingest"
        )

    def test_skips_lambda_deletion_when_no_function_name(self, provisioner, mock_lambda):
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {"eventBridgeRuleName": "ml-dev-connector-abc12345-rule"},
        )
        mock_lambda.delete_function.assert_not_called()

    def test_handles_lambda_deletion_failure_gracefully(self, provisioner, mock_lambda):
        mock_lambda.delete_function.side_effect = Exception("ResourceNotFoundException")
        # Should not raise
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {"lambdaFunctionName": "ml-dev-connector-abc12345-ingest"},
        )

    def test_deletes_the_dlq_escalator_mapping(self, provisioner, mock_lambda):
        """The escalator subscription must go too, or it is left pointing at a queue
        this teardown is about to delete."""
        provisioner.deprovision_connector(
            CONNECTOR_ID,
            {
                "eventSourceMappingUUID": "esm-worker",
                "dlqEscalatorMappingUUID": "esm-escalator",
            },
        )
        deleted = {
            call.kwargs["UUID"] for call in mock_lambda.delete_event_source_mapping.call_args_list
        }
        assert deleted == {"esm-worker", "esm-escalator"}


class TestDlqEscalatorAttachment:
    """The per-connector Tier-1 DLQ is subscribed to the platform escalator at provision
    time, because CDK cannot: the queue does not exist until a connector is created.
    Without it a connector's exhausted messages would be the only ones on the platform
    that never reach the failed-message inbox.
    """

    ESCALATOR_ARN = "arn:aws:lambda:us-east-1:123:function:ml-dev-dlq-escalator"

    def test_subscribes_the_tier1_dlq_to_the_escalator(self, provisioner, mock_lambda):
        mock_lambda.create_event_source_mapping.side_effect = [
            {"UUID": "esm-escalator"},
            {"UUID": "esm-worker"},
        ]
        with patch.dict(os.environ, {"ESCALATOR_FUNCTION_ARN": self.ESCALATOR_ARN}):
            result = _provision(provisioner)

        escalator_call = mock_lambda.create_event_source_mapping.call_args_list[0]
        assert escalator_call.kwargs["FunctionName"] == self.ESCALATOR_ARN
        assert escalator_call.kwargs["EventSourceArn"] == "arn:aws:sqs:us-east-1:123:test-q"
        # Reported back so the connector record can carry it to teardown.
        assert result["dlqEscalatorMappingUUID"] == "esm-escalator"

    def test_skips_attachment_when_the_escalator_arn_is_unset(self, provisioner, mock_lambda):
        """Provisioning still succeeds — a connector that ingests without an inbox
        subscription is better than a connector that cannot be created."""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ESCALATOR_FUNCTION_ARN", None)
            result = _provision(provisioner)

        assert "dlqEscalatorMappingUUID" not in result
        # Only the ingestion queue → Worker mapping was created.
        assert mock_lambda.create_event_source_mapping.call_count == 1

    def test_attachment_failure_does_not_fail_provisioning(self, provisioner, mock_lambda):
        mock_lambda.create_event_source_mapping.side_effect = [
            Exception("ResourceConflictException"),
            {"UUID": "esm-worker"},
        ]
        with patch.dict(os.environ, {"ESCALATOR_FUNCTION_ARN": self.ESCALATOR_ARN}):
            result = _provision(provisioner)

        assert "dlqEscalatorMappingUUID" not in result
        assert result["eventSourceMappingUUID"] == "esm-worker"

    def test_satellite_connectors_are_not_attached_to_the_hub_escalator(
        self, provisioner, mock_lambda
    ):
        """An SQS event source must live in the same account as its consuming Lambda,
        so a satellite DLQ cannot feed the hub escalator.

        Exercised against the attachment step directly: the satellite provisioning path
        copies the Worker artifact with real S3 credentials, which a unit test has none of.
        """
        provisioner._is_satellite = True
        created: dict = {}
        with patch.dict(os.environ, {"ESCALATOR_FUNCTION_ARN": self.ESCALATOR_ARN}):
            provisioner._attach_dlq_escalator(
                "arn:aws:sqs:eu-west-1:999:satellite-dlq", CONNECTOR_ID, created
            )

        assert created == {}
        mock_lambda.create_event_source_mapping.assert_not_called()


class TestTheWorkerGetsItsSettings:
    """The validated ``config`` reaches the Worker as CONNECTOR_CONFIG."""

    def test_the_settings_are_one_environment_variable(self, provisioner, mock_lambda):
        _provision(
            provisioner,
            connector_config={"bucketName": "my-bucket", "dedupStrategy": "prevent"},
        )
        env = mock_lambda.create_function.call_args.kwargs["Environment"]["Variables"]
        assert json.loads(env["CONNECTOR_CONFIG"]) == {
            "bucketName": "my-bucket",
            "dedupStrategy": "prevent",
        }
        # The variables that carried settings before the declared model are gone.
        assert not {"PREFIX_FILTER", "DEDUP_CONFIG", "QUOTA_CHECK_FALLBACK"} & set(env)

    def test_max_concurrency_caps_the_event_source_at_create(self, provisioner, mock_lambda):
        _provision(provisioner, max_concurrency=7)
        esm = mock_lambda.create_event_source_mapping.call_args.kwargs
        assert esm["ScalingConfig"] == {"MaximumConcurrency": 7}

    def test_no_cap_leaves_the_event_source_uncapped(self, provisioner, mock_lambda):
        _provision(provisioner)
        assert "ScalingConfig" not in mock_lambda.create_event_source_mapping.call_args.kwargs


class TestScheduledSync:
    """Tests for scheduled sync provisioning (Gap 7)."""

    def test_creates_schedule(self, provisioner, mock_scheduler):
        name = provisioner.provision_scheduled_sync(
            connector_id=CONNECTOR_ID,
            cron_expression="0 2 * * 0",
            sync_lambda_arn="arn:aws:lambda:us-east-1:123:function:sync",
            role_arn="arn:aws:iam::123:role/scheduler",
            tenant_id="tenant-1",
            bucket_name="media-bucket",
        )
        mock_scheduler.create_schedule.assert_called_once()
        assert "ml-dev-connector" in name
        target_input = json.loads(
            mock_scheduler.create_schedule.call_args.kwargs["Target"]["Input"]
        )
        # The sync engine needs the tenant and bucket; a schedule without them fails.
        assert target_input == {
            "connectorId": CONNECTOR_ID,
            "tenantId": "tenant-1",
            "bucketName": "media-bucket",
            "type": "full",
        }

    def test_removes_schedule(self, provisioner, mock_scheduler):
        provisioner.remove_scheduled_sync(CONNECTOR_ID)
        mock_scheduler.delete_schedule.assert_called_once()

    def test_remove_handles_missing_schedule(self, provisioner, mock_scheduler):
        mock_scheduler.delete_schedule.side_effect = Exception("not found")
        # Should not raise
        provisioner.remove_scheduled_sync("abc12345")


class TestBuildEventPattern:
    """Tests for _build_event_pattern static method."""

    def test_basic_pattern(self):
        pattern = json.loads(ConnectorProvisioner._build_event_pattern("my-bucket"))
        assert pattern["source"] == ["aws.s3"]
        assert "Object Created" in pattern["detail-type"]
        assert pattern["detail"]["bucket"]["name"] == ["my-bucket"]
        assert "object" not in pattern["detail"]

    def test_pattern_with_prefix(self):
        pattern = json.loads(ConnectorProvisioner._build_event_pattern("my-bucket", "media/"))
        assert pattern["detail"]["object"]["key"] == [{"prefix": "media/"}]


class TestProvisionAlarm:
    """Tests for alarm and inventory wiring in provision_connector."""

    def test_provisions_error_alarm_when_sns_arn_provided(self, provisioner, mock_sqs, mock_lambda):
        mock_lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:ml-dev-connector-abc12345-ingest"
        }
        mock_lambda.get_function.return_value = {"Configuration": {"State": "Active"}}

        mock_cw = MagicMock()
        provisioner._cloudwatch = mock_cw

        result = _provision(
            provisioner,
            health_sns_topic_arn="arn:aws:sns:us-east-1:123:health-topic",
        )
        mock_cw.put_metric_alarm.assert_called_once()
        alarm_kwargs = mock_cw.put_metric_alarm.call_args.kwargs
        assert alarm_kwargs["AlarmName"] == "ml-dev-connector-abc12345-error-alarm"
        assert "arn:aws:sns:us-east-1:123:health-topic" in alarm_kwargs["AlarmActions"]
        assert "errorAlarmName" in result

    def test_skips_alarm_when_no_sns_arn(self, provisioner, mock_sqs, mock_lambda):
        mock_lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:ml-dev-connector-abc12345-ingest"
        }
        mock_lambda.get_function.return_value = {"Configuration": {"State": "Active"}}

        mock_cw = MagicMock()
        provisioner._cloudwatch = mock_cw

        result = _provision(provisioner, health_sns_topic_arn="")
        mock_cw.put_metric_alarm.assert_not_called()
        assert "errorAlarmName" not in result

    def test_provisions_no_inventory_configuration(self, provisioner, mock_sqs, mock_s3):
        """Nothing reads an inventory report: sync lists the bucket through S3 Batch."""
        result = _provision(provisioner)
        mock_s3.put_bucket_inventory_configuration.assert_not_called()
        assert "inventoryConfigId" not in result

    def test_alarm_failure_does_not_break_provisioning(self, provisioner, mock_sqs, mock_lambda):
        mock_lambda.create_function.return_value = {
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:ml-dev-connector-abc12345-ingest"
        }
        mock_lambda.get_function.return_value = {"Configuration": {"State": "Active"}}

        mock_cw = MagicMock()
        mock_cw.put_metric_alarm.side_effect = Exception("CloudWatch error")
        provisioner._cloudwatch = mock_cw

        # Should not raise — alarm failure is non-fatal
        result = _provision(
            provisioner,
            health_sns_topic_arn="arn:aws:sns:us-east-1:123:health-topic",
        )
        assert "sqsQueueUrl" in result
        assert "errorAlarmName" not in result


class TestRolePolicyConvergence:
    """The scoped role reads SSE-KMS objects, and an existing role picks up new grants.

    Observed live: the managed-intake Worker's role had no ``kms:Decrypt``, so
    ``GetObjectAttributes`` on the platform's own SSE-KMS uploads bucket was refused and
    every object registered with no checksum. The role's policy was written once, at
    creation, so adding the grant to the builder alone would never have reached it.
    """

    ROLE_INPUTS = {
        "bucket_name": BUCKET_NAME,
        # The mocked SQS answers both queues with the same ARN.
        "queue_arn": "arn:aws:sqs:us-east-1:123:test-q",
        "dlq_t1_arn": "arn:aws:sqs:us-east-1:123:test-q",
        "event_bus_name": "test-event-bus",
        "asset_api_execute_arn": "arn:aws:execute-api:us-east-1:123456789012:restid/v1/*/assets*",
        "human_review_table": "ml-dev-human-review",
        "checksum_compute_queue_arn": "arn:aws:sqs:us-east-1:123456789012:ml-dev-checksum-compute",
    }

    @staticmethod
    def _policy(mock_iam) -> dict:
        return json.loads(mock_iam.put_role_policy.call_args.kwargs["PolicyDocument"])

    def test_the_role_can_decrypt_through_s3_and_nothing_else(self, provisioner, mock_iam):
        _provision(provisioner)
        stmt = next(
            s for s in self._policy(mock_iam)["Statement"] if s.get("Sid") == "KmsDecryptViaS3"
        )
        assert stmt["Action"] == ["kms:Decrypt"]
        assert stmt["Resource"] == ["arn:aws:kms:us-east-1:123456789012:key/*"]
        # Only as S3's agent: the role cannot decrypt anything directly.
        assert stmt["Condition"] == {
            "StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}
        }

    def test_a_role_that_already_exists_is_given_the_current_policy(self, provisioner, mock_iam):
        mock_iam.create_role.side_effect = mock_iam.exceptions.EntityAlreadyExistsException()
        _provision(provisioner)
        mock_iam.put_role_policy.assert_called_once()
        assert "KmsDecryptViaS3" in {s.get("Sid") for s in self._policy(mock_iam)["Statement"]}
        mock_iam.get_role.assert_called_once()

    def test_a_new_role_may_prove_connector_worker(self, provisioner, mock_iam):
        """service-caller-proof section 9: the connector calls the API as connector-worker."""
        _provision(provisioner)
        tags = {t["Key"]: t["Value"] for t in mock_iam.create_role.call_args.kwargs["Tags"]}
        assert tags["MediaLakeServiceCaller"] == "connector-worker"
        assert tags["TenantId"]

    def test_an_existing_role_is_tagged(self, provisioner, mock_iam):
        mock_iam.create_role.side_effect = mock_iam.exceptions.EntityAlreadyExistsException()
        _provision(provisioner)
        tags = mock_iam.tag_role.call_args.kwargs["Tags"]
        assert {"Key": "MediaLakeServiceCaller", "Value": "connector-worker"} in tags

    def test_a_refresh_tags_the_role(self, provisioner, mock_iam):
        provisioner.refresh_connector_role_policy(CONNECTOR_ID, **self.ROLE_INPUTS)
        tags = mock_iam.tag_role.call_args.kwargs["Tags"]
        assert {"Key": "MediaLakeServiceCaller", "Value": "connector-worker"} in tags

    def test_a_refresh_writes_exactly_what_a_new_role_gets(self, provisioner, mock_iam):
        inputs = dict(self.ROLE_INPUTS)
        _provision(
            provisioner,
            asset_api_execute_arn=inputs["asset_api_execute_arn"],
            human_review_table=inputs["human_review_table"],
            checksum_compute_queue_url="https://sqs/ml-dev-checksum-compute",
            checksum_compute_queue_arn=inputs["checksum_compute_queue_arn"],
        )
        created = mock_iam.put_role_policy.call_args.kwargs
        mock_iam.put_role_policy.reset_mock()

        provisioner.refresh_connector_role_policy(CONNECTOR_ID, **inputs)

        refreshed = mock_iam.put_role_policy.call_args.kwargs
        assert refreshed["RoleName"] == created["RoleName"]
        assert refreshed["PolicyName"] == created["PolicyName"]
        assert json.loads(refreshed["PolicyDocument"]) == json.loads(created["PolicyDocument"])
        # A refresh never touches the role itself.
        mock_iam.create_role.assert_called_once()


V2_ARN = "arn:aws:events:us-east-1:123456789012:event-busv2/ml-dev-events/abcdefghijklmnopqrstuvwxy"
SUB_ARN = "arn:aws:events:us-east-1:123456789012:subscriber/ml-dev-connector-abc12345-rule/zzzzzzzzzzzzzzzzzzzzzzzzz"


class TestEventsV2Routes:
    """Where the deployment runs EventsV2, S3 events reach the connector through
    subscribers on the V2 bus (aws.s3 event source), not a default-bus rule."""

    @pytest.fixture
    def v2(self, provisioner, monkeypatch):
        from infra.connector_routes import ConnectorRouteConfig, ConnectorRoutes

        monkeypatch.setenv(
            "QUEUE_STATS_TRIGGER_QUEUE_ARN", "arn:aws:sqs:us-east-1:123456789012:stats"
        )
        client = MagicMock()
        client.create_subscriber.return_value = {"SubscriberArn": SUB_ARN}
        provisioner._routes = ConnectorRoutes(
            ConnectorRouteConfig(V2_ARN, "arn:aws:iam::123456789012:role/delivery", "arn:dlq"),
            client=client,
            sleep=lambda s: None,
        )
        return client

    def test_two_subscribers_and_no_classic_rule(self, provisioner, mock_events, v2):
        result = _provision(provisioner)
        mock_events.put_rule.assert_not_called()
        mock_events.put_targets.assert_not_called()
        calls = [c.kwargs for c in v2.create_subscriber.call_args_list]
        assert [c["Name"] for c in calls] == [
            "ml-dev-connector-abc12345-rule",
            "ml-dev-connector-abc12345-rule-stats",
        ]
        main, stats = calls
        assert json.loads(main["FilterConfiguration"]["Filters"][0]["Pattern"])["detail"] == {
            "bucket": {"name": [BUCKET_NAME]}
        }
        assert "aws:EventId" in main["Transformer"]["JsonataConfiguration"]["Expression"]
        assert stats["InvokeConfiguration"]["TargetArn"].endswith(":stats")
        assert TENANT_ID in stats["Transformer"]["JsonataConfiguration"]["Expression"]
        assert result["eventBridgeSubscriberArns"] == f"{SUB_ARN},{SUB_ARN}"
        assert result["eventBridgeRuleName"] == ""

    def test_no_queue_policy_for_a_rule_that_does_not_exist(self, provisioner, mock_sqs, v2):
        _provision(provisioner)
        for call in mock_sqs.set_queue_attributes.call_args_list:
            assert "Policy" not in call.kwargs["Attributes"]

    def test_deprovision_deletes_the_subscribers(self, provisioner, v2):
        provisioner.deprovision_connector(
            CONNECTOR_ID, {"eventBridgeSubscriberArns": f"{SUB_ARN},{SUB_ARN}x"}
        )
        assert [c.kwargs["SubscriberArn"] for c in v2.delete_subscriber.call_args_list] == [
            SUB_ARN,
            f"{SUB_ARN}x",
        ]

    def test_a_prefix_change_refilters_the_subscribers(self, provisioner, mock_events, v2):
        provisioner.update_connector_filter(
            rule_name="", bucket_name=BUCKET_NAME, prefix="raw/", subscriber_arns=SUB_ARN
        )
        (call,) = v2.update_subscriber.call_args_list
        pattern = json.loads(call.kwargs["FilterConfiguration"]["Filters"][0]["Pattern"])
        assert pattern["detail"]["object"] == {"key": [{"prefix": "raw/"}]}
        mock_events.put_rule.assert_not_called()

    def test_a_concurrent_modification_is_retried(self, provisioner, v2):
        from botocore.exceptions import ClientError

        v2.create_subscriber.side_effect = [
            ClientError({"Error": {"Code": "ConcurrentModificationException"}}, "CreateSubscriber"),
            {"SubscriberArn": SUB_ARN},
            {"SubscriberArn": SUB_ARN},
        ]
        _provision(provisioner)
        assert v2.create_subscriber.call_count == 3


def test_the_connector_envelope_expression_matches_the_cdk_one():
    import ast
    from pathlib import Path

    from infra.connector_routes import ENVELOPE_JSONATA

    src = (Path(__file__).resolve().parents[3] / "infra/constants/_events.py").read_text()
    (node,) = [
        n
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "ENVELOPE_JSONATA"
    ]
    assert ast.literal_eval(node.value) == ENVELOPE_JSONATA


def test_a_connector_in_another_region_keeps_its_classic_rule(monkeypatch):
    """The primary V2 bus ingests only its own Region's S3 events (aws.s3 event
    source), so a connector in another Region gets no V2 routes: it keeps the
    classic rule on that Region's default bus."""
    monkeypatch.setenv("EVENT_BUS_ARN", V2_ARN)  # us-east-1
    monkeypatch.setenv("CONNECTOR_DELIVERY_ROLE_ARN", "arn:aws:iam::123456789012:role/delivery")
    prov = ConnectorProvisioner(region="eu-west-1", account_id="123456789012")
    assert prov._connector_routes() is None
    # Deleting subscribers a record names still works from any Region.
    assert prov._connector_routes(required=True) is not None


def test_a_connector_in_the_bus_region_uses_subscribers(monkeypatch):
    monkeypatch.setenv("EVENT_BUS_ARN", V2_ARN)
    monkeypatch.setenv("CONNECTOR_DELIVERY_ROLE_ARN", "arn:aws:iam::123456789012:role/delivery")
    prov = ConnectorProvisioner(region="us-east-1", account_id="123456789012")
    assert prov._connector_routes() is not None


class TestRoleBoundary:
    """Same-account connector roles are created and widened only under the boundary.

    IAM refuses the API's CreateRole/PutRolePolicy on a connector role that does not
    carry ``CONNECTOR_ROLE_BOUNDARY_ARN``, so the code
    must pass it at creation and set it on an existing role BEFORE any policy write.
    """

    BOUNDARY = "arn:aws:iam::123456789012:policy/ml-dev-connector-role-boundary"
    ROLE_INPUTS = TestRolePolicyConvergence.ROLE_INPUTS

    @pytest.fixture(autouse=True)
    def _boundary_env(self, monkeypatch):
        monkeypatch.setenv("CONNECTOR_ROLE_BOUNDARY_ARN", self.BOUNDARY)

    def test_a_new_role_is_created_with_the_boundary(self, provisioner, mock_iam):
        _provision(provisioner)
        assert mock_iam.create_role.call_args.kwargs["PermissionsBoundary"] == self.BOUNDARY
        mock_iam.put_role_permissions_boundary.assert_not_called()

    def test_an_existing_role_gets_the_boundary_before_its_policy(self, provisioner, mock_iam):
        mock_iam.create_role.side_effect = mock_iam.exceptions.EntityAlreadyExistsException()
        _provision(provisioner)
        names = [c[0] for c in mock_iam.method_calls]
        assert names.index("put_role_permissions_boundary") < names.index("put_role_policy")
        mock_iam.put_role_permissions_boundary.assert_called_once_with(
            RoleName="ml-dev-connector-abc12345-role", PermissionsBoundary=self.BOUNDARY
        )

    def test_a_refresh_sets_the_boundary_before_the_policy(self, provisioner, mock_iam):
        provisioner.refresh_connector_role_policy(CONNECTOR_ID, **self.ROLE_INPUTS)
        names = [c[0] for c in mock_iam.method_calls]
        assert names[:2] == ["put_role_permissions_boundary", "put_role_policy"]

    @pytest.mark.parametrize("value", [None, "", "arn:aws:iam::123:policy/short-account"])
    def test_a_missing_or_malformed_boundary_fails_before_any_iam_call(
        self, provisioner, mock_iam, monkeypatch, value
    ):
        # By name, not identity: other suites reload ``api.provisioner``, which
        # replaces the class object this module would otherwise import.
        if value is None:
            monkeypatch.delenv("CONNECTOR_ROLE_BOUNDARY_ARN")
        else:
            monkeypatch.setenv("CONNECTOR_ROLE_BOUNDARY_ARN", value)
        with pytest.raises(RuntimeError, match="CONNECTOR_ROLE_BOUNDARY_ARN") as refresh:
            provisioner.refresh_connector_role_policy(CONNECTOR_ID, **self.ROLE_INPUTS)
        assert type(refresh.value).__name__ == "ConnectorRoleBoundaryError"
        with pytest.raises(RuntimeError, match="CONNECTOR_ROLE_BOUNDARY_ARN") as create:
            provisioner._create_connector_role(
                CONNECTOR_ID,
                TENANT_ID,
                BUCKET_NAME,
                "arn:aws:sqs:us-east-1:123456789012:q",
                "arn:aws:sqs:us-east-1:123456789012:dlq",
                "test-event-bus",
            )
        assert type(create.value).__name__ == "ConnectorRoleBoundaryError"
        assert mock_iam.method_calls == []

    def test_a_satellite_role_carries_no_boundary_from_this_account(
        self, provisioner, mock_iam, monkeypatch
    ):
        monkeypatch.delenv("CONNECTOR_ROLE_BOUNDARY_ARN")
        provisioner._is_satellite = True
        provisioner._create_connector_role(
            CONNECTOR_ID,
            TENANT_ID,
            BUCKET_NAME,
            "arn:aws:sqs:us-east-1:123456789012:q",
            "arn:aws:sqs:us-east-1:123456789012:dlq",
            "test-event-bus",
        )
        assert "PermissionsBoundary" not in mock_iam.create_role.call_args.kwargs
        mock_iam.create_role.side_effect = mock_iam.exceptions.EntityAlreadyExistsException()
        provisioner.refresh_connector_role_policy(CONNECTOR_ID, **self.ROLE_INPUTS)
        mock_iam.put_role_permissions_boundary.assert_not_called()


ACCOUNT = "123456789012"
STEM = "ml-dev"
EVENT_BUS = "ml-dev-events"
CHECKSUM_QUEUE_ARN = f"arn:aws:sqs:us-east-1:{ACCOUNT}:ml-dev-connector-checksum-compute"
HUMAN_REVIEW_TABLE = "ml-dev-connector-human-review"
MANAGED_BUCKET = "ml-dev-uploads-1234567-us-east-1"
#: The shape ``PlatformBuckets.arn_patterns`` produces (a subset is enough here).
PLATFORM_PATTERNS = [
    "arn:aws:s3:::ml-dev-uploads-1234567-*",
    "arn:aws:s3:::ml-dev-reports-1234567-*",
    "arn:aws:s3:::ml-dev-derived-1234567-*",
    "arn:aws:s3:::cdk-*",
]


def _connector_boundary():
    from tests._support.iam_policy_subset import render

    return render(
        "backend/src/connectors/api/connector_role_boundary.json",
        {
            "Account": ACCOUNT,
            "Stem": STEM,
            "EventBusName": EVENT_BUS,
            "ChecksumComputeQueueArn": CHECKSUM_QUEUE_ARN,
            "HumanReviewTableArn": f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/{HUMAN_REVIEW_TABLE}",
            "ManagedIntakeBucket": MANAGED_BUCKET,
            "PlatformBucketArnPatterns": PLATFORM_PATTERNS,
        },
    )


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
@pytest.mark.parametrize("upload_permission", ["read_only", "read_write"])
@pytest.mark.parametrize("prefix", [None, "incoming/raw/"])
@pytest.mark.parametrize("asset_api", [False, True])
@pytest.mark.parametrize("human_review", [False, True])
@pytest.mark.parametrize("checksum", [False, True])
@pytest.mark.parametrize("part_ingest", [False, True])
def test_the_boundary_allows_every_grant_a_connector_role_gets(
    monkeypatch,
    region,
    upload_permission,
    prefix,
    asset_api,
    human_review,
    checksum,
    part_ingest,
):
    """Every inline document the provisioner can write fits the deployed boundary, so
    a grant it would cap fails here instead of a production ingest with AccessDenied."""
    from tests._support.iam_policy_subset import assert_allowed

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    prov = ConnectorProvisioner(region=region, account_id=ACCOUNT)
    base = prov._names.base(CONNECTOR_ID)
    document = prov._connector_role_policy_document(
        CONNECTOR_ID,
        bucket_name="customer-media",
        queue_arn=f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-ingestion",
        dlq_t1_arn=f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-dlq",
        event_bus_name=EVENT_BUS,
        asset_api_execute_arn=(
            f"arn:aws:execute-api:us-east-1:{ACCOUNT}:restid/v1/*/assets*" if asset_api else ""
        ),
        human_review_table_arn=(
            f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/{HUMAN_REVIEW_TABLE}"
            if human_review
            else ""
        ),
        checksum_compute_queue_arn=CHECKSUM_QUEUE_ARN if checksum else "",
        upload_permission=upload_permission,
        prefix=prefix,
        part_ingest=part_ingest,
    )
    assert_allowed(_connector_boundary(), json.loads(document)["Statement"])


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
@pytest.mark.parametrize("webhook", [False, True])
@pytest.mark.parametrize("publish", [False, True])
@pytest.mark.parametrize("delete_rows", [False, True])
@pytest.mark.parametrize("cmk", [False, True])
@pytest.mark.parametrize("integrations", [0, 2])
@pytest.mark.parametrize("functions", [False, True])
def test_the_boundary_allows_every_grant_a_poll_connector_role_gets(
    monkeypatch, region, webhook, publish, delete_rows, cmk, integrations, functions
):
    """The poll-shape document fits the boundary too, every optional grant included."""
    from tests._support.iam_policy_subset import assert_allowed

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    prov = ConnectorProvisioner(region=region, account_id=ACCOUNT)
    base = prov._names.base(CONNECTOR_ID)
    document = prov._poll_role_policy_document(
        CONNECTOR_ID,
        tenant_id=TENANT_ID,
        state_pk=f"TENANT#{TENANT_ID}#CONNECTOR#{CONNECTOR_ID}",
        connectors_table=f"{STEM}-connectors",
        function_name=prov._names.poll_lambda(CONNECTOR_ID),
        integration_ids=[f"int-{n}" for n in range(integrations)],
        execute_api_arns=[f"arn:aws:execute-api:us-east-1:{ACCOUNT}:restid/v1/*/assets*"],
        integrations_cmk_arn=f"arn:aws:kms:{region}:{ACCOUNT}:key/k" if cmk else "",
        delete_rows=delete_rows,
        hooks_queue_arn=f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-hooks.fifo" if webhook else "",
        webhook_key_secret_name=(
            f"{STEM}/{TENANT_ID}/connector/{CONNECTOR_ID}/webhook-key" if webhook else ""
        ),
        event_bus_name=EVENT_BUS if publish else "",
        published_detail_types=("TamsSourceIdle",) if publish else (),
        function_queue_arns=[f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-fn-copy"] if functions else (),
    )
    assert_allowed(_connector_boundary(), json.loads(document)["Statement"])


def test_the_boundary_check_catches_a_grant_outside_it(monkeypatch):
    """The subset check is live against this boundary: an IAM grant is capped."""
    from tests._support.iam_policy_subset import uncovered

    assert uncovered(
        _connector_boundary(),
        [{"Effect": "Allow", "Action": "iam:PutRolePolicy", "Resource": "*"}],
    )


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
@pytest.mark.parametrize("hooks", [False, True])
@pytest.mark.parametrize("publish", [False, True])
@pytest.mark.parametrize("functions", [False, True])
@pytest.mark.parametrize("asset_api", [False, True])
@pytest.mark.parametrize("human_review", [False, True])
@pytest.mark.parametrize("checksum", [False, True])
def test_the_boundary_allows_every_grant_a_landing_connector_role_gets(
    monkeypatch, region, hooks, publish, functions, asset_api, human_review, checksum
):
    """The landing policy fits the deployed boundary, every optional grant included, and
    the landing bucket's name is outside the platform bucket patterns that cap it."""
    from connectors.domain.role_policies import (
        LandingWorkerGrants,
        PollWorkerGrants,
        QueueWorkerGrants,
    )
    from tests._support.iam_policy_subset import assert_allowed

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    prov = ConnectorProvisioner(region=region, account_id=ACCOUNT)
    base = prov._names.base(CONNECTOR_ID)
    bucket = prov._names.landing_bucket(CONNECTOR_ID, account_id=ACCOUNT, region=region)
    grants = LandingWorkerGrants(
        queue=QueueWorkerGrants(
            bucket_name=bucket,
            queue_arn=f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-ingestion",
            dlq_t1_arn=f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-dlq",
            event_bus_name=EVENT_BUS,
            asset_api_execute_arn=(
                f"arn:aws:execute-api:us-east-1:{ACCOUNT}:restid/v1/*/assets*" if asset_api else ""
            ),
            human_review_table_arn=(
                f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/{HUMAN_REVIEW_TABLE}"
                if human_review
                else ""
            ),
            checksum_compute_queue_arn=CHECKSUM_QUEUE_ARN if checksum else "",
        ),
        poll=PollWorkerGrants(
            tenant_id=TENANT_ID,
            state_pk=f"TENANT#{TENANT_ID}#CONNECTOR#{CONNECTOR_ID}",
            connectors_table=f"{STEM}-connectors",
            function_name=prov._names.poll_lambda(CONNECTOR_ID),
            execute_api_arns=(f"arn:aws:execute-api:us-east-1:{ACCOUNT}:restid/v1/*/assets*",),
            hooks_queue_arn=f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-hooks.fifo" if hooks else "",
            webhook_key_secret_name=(
                f"{STEM}/{TENANT_ID}/connector/{CONNECTOR_ID}/webhook-key" if hooks else ""
            ),
            event_bus_name=EVENT_BUS if publish else "",
            published_detail_types=("SomeEvent",) if publish else (),
            function_queue_arns=(
                (f"arn:aws:sqs:{region}:{ACCOUNT}:{base}-fn-copy",) if functions else ()
            ),
        ),
    )
    document = prov._landing_role_policy_document(CONNECTOR_ID, grants)
    assert_allowed(_connector_boundary(), json.loads(document)["Statement"])


def test_the_landing_bucket_name_matches_no_platform_bucket_pattern():
    """Platform wildcards exclude ``{prefix}-{env}-{name}-{account7}-*``; a landing bucket
    must stay outside them, or the Assets service, pipelines and nodes could not read it."""
    prov = ConnectorProvisioner(region="us-east-1", account_id=ACCOUNT)
    bucket = prov._names.landing_bucket(CONNECTOR_ID, account_id=ACCOUNT, region="us-east-1")
    arn = f"arn:aws:s3:::{bucket}"
    for pattern in [*PLATFORM_PATTERNS, f"arn:aws:s3:::ml-dev-*-{ACCOUNT[:7]}-*"]:
        assert not fnmatch.fnmatchcase(arn, pattern), pattern
        assert not fnmatch.fnmatchcase(f"{arn}/key", pattern), pattern


AZURE_AUDIENCE = "api://AzureADTokenExchange"


def _token_statement(condition=None, *, audience=AZURE_AUDIENCE):
    """An inline ``sts:GetWebIdentityToken`` grant; ``condition`` replaces the default one."""
    statement = {
        "Effect": "Allow",
        "Action": ["sts:GetWebIdentityToken"],
        "Resource": ["*"],
    }
    if condition is None:
        condition = {
            "ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [audience]},
            "Null": {"sts:IdentityTokenAudience": "false"},
        }
    if condition:
        statement["Condition"] = condition
    return statement


def test_the_boundary_has_one_web_identity_token_statement_for_the_azure_audience_only():
    """``sts:GetWebIdentityToken`` is in the boundary for one audience and nothing else in sts.

    The audience key is multivalued: ``ForAllValues`` holds every requested audience to the
    one allowed, and ``Null: false`` requires an audience to be named.
    """
    statements = _connector_boundary()["Statement"]
    sts = [s for s in statements if any(a.startswith("sts:") for a in s["Action"])]

    assert len(sts) == 1
    assert sts[0]["Effect"] == "Allow"
    assert sts[0]["Action"] == ["sts:GetWebIdentityToken"]
    assert sts[0]["Condition"] == {
        "ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [AZURE_AUDIENCE]},
        "Null": {"sts:IdentityTokenAudience": "false"},
    }


def test_the_boundary_caps_the_token_grant_that_tests_only_one_requested_audience():
    """A plain ``StringEquals`` on the multivalued key is not the boundary's test."""
    from tests._support.iam_policy_subset import uncovered

    plain = {"StringEquals": {"sts:IdentityTokenAudience": [AZURE_AUDIENCE]}}
    assert uncovered(_connector_boundary(), [_token_statement(condition=plain)])


def test_the_boundary_caps_the_token_grant_that_does_not_require_an_audience():
    """``ForAllValues`` alone passes a request that names no audience."""
    from tests._support.iam_policy_subset import uncovered

    no_null = {"ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [AZURE_AUDIENCE]}}
    assert uncovered(_connector_boundary(), [_token_statement(condition=no_null)])


def test_the_boundary_allows_the_token_grant_with_the_azure_audience():
    from tests._support.iam_policy_subset import assert_allowed

    assert_allowed(_connector_boundary(), [_token_statement()])


def test_the_boundary_allows_the_token_grant_the_landing_policy_builds():
    from types import SimpleNamespace

    from connectors.domain import role_policies
    from tests._support.iam_policy_subset import assert_allowed

    statements = role_policies._web_identity_token(
        None, SimpleNamespace(token_audience=AZURE_AUDIENCE)
    )

    assert len(statements) == 1
    assert_allowed(_connector_boundary(), statements)


@pytest.mark.parametrize(
    "audience",
    ["api://other", "api://AzureADTokenExchange2", "api://azureadtokenexchange", "*", "api://*"],
)
def test_the_boundary_caps_the_token_grant_for_any_other_audience(audience):
    from tests._support.iam_policy_subset import uncovered

    assert uncovered(_connector_boundary(), [_token_statement(audience=audience)])


def test_the_boundary_caps_the_token_grant_with_no_audience_condition():
    from tests._support.iam_policy_subset import uncovered

    assert uncovered(_connector_boundary(), [_token_statement(condition={})])


def test_the_boundary_caps_the_token_grant_with_a_condition_on_something_else():
    from tests._support.iam_policy_subset import uncovered

    other = {"StringEquals": {"sts:SigningAlgorithm": "RS256"}}
    assert uncovered(_connector_boundary(), [_token_statement(condition=other)])


@pytest.mark.parametrize(
    "action", ["sts:AssumeRole", "sts:GetCallerIdentity", "sts:TagGetWebIdentityToken", "sts:*"]
)
def test_the_boundary_allows_no_other_sts_action(action):
    from tests._support.iam_policy_subset import uncovered

    statement = {**_token_statement(), "Action": [action]}
    assert uncovered(_connector_boundary(), [statement])


def test_the_boundary_caps_a_landing_role_that_asks_for_more_than_the_landing_grants(monkeypatch):
    """The boundary is not a blank cheque on connector buckets: a bucket-level write the
    landing policy never asks for is capped."""
    from tests._support.iam_policy_subset import uncovered

    prov = ConnectorProvisioner(region="us-east-1", account_id=ACCOUNT)
    bucket = prov._names.landing_bucket(CONNECTOR_ID, account_id=ACCOUNT, region="us-east-1")
    for action in ("s3:DeleteBucket", "s3:PutBucketPolicy", "s3:PutBucketVersioning"):
        assert uncovered(
            _connector_boundary(),
            [
                {
                    "Effect": "Allow",
                    "Action": action,
                    "Resource": [f"arn:aws:s3:::{bucket}"],
                }
            ],
        ), action


def _policy(prov, bucket_name, **overrides):
    base = prov._names.base(CONNECTOR_ID)
    kwargs = {
        "bucket_name": bucket_name,
        "queue_arn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:{base}-ingestion",
        "dlq_t1_arn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:{base}-dlq",
        "event_bus_name": EVENT_BUS,
        "upload_permission": "read_write",
    }
    kwargs.update(overrides)
    return json.loads(prov._connector_role_policy_document(CONNECTOR_ID, **kwargs))


def _s3_resources(document):
    out = []
    for statement in document["Statement"]:
        actions = statement["Action"]
        actions = [actions] if isinstance(actions, str) else actions
        if any(a.lower().startswith("s3:") for a in actions):
            resources = statement["Resource"]
            out += [resources] if isinstance(resources, str) else list(resources)
    return out


def _reaches_platform(resource):
    import fnmatch

    return any(fnmatch.fnmatchcase(resource, p) for p in PLATFORM_PATTERNS)


class TestGeneratedPolicyStaysOffPlatformBuckets:
    """A connector role names its bucket, so it reaches a platform bucket only by being
    pointed at one. The managed intake bucket is the single allowed name."""

    @pytest.fixture
    def prov(self, monkeypatch):
        monkeypatch.setenv("RESOURCE_PREFIX", "ml")
        monkeypatch.setenv("ENVIRONMENT", "dev")
        return ConnectorProvisioner(region="us-east-1", account_id=ACCOUNT)

    def test_a_customer_bucket_policy_reaches_no_platform_bucket(self, prov):
        document = _policy(prov, "customer-media", prefix="incoming/")
        resources = _s3_resources(document)
        assert resources
        assert not [r for r in resources if _reaches_platform(r)]

    def test_the_managed_intake_policy_reaches_only_its_own_bucket(self, prov):
        document = _policy(prov, MANAGED_BUCKET)
        reached = {r for r in _s3_resources(document) if _reaches_platform(r)}
        # By asset root, never the whole bucket: scratch/ is agent scratch, not assets.
        assert reached == {
            f"arn:aws:s3:::{MANAGED_BUCKET}",
            f"arn:aws:s3:::{MANAGED_BUCKET}/user/*",
            f"arn:aws:s3:::{MANAGED_BUCKET}/shared/*",
        }

    @pytest.mark.parametrize(
        "bucket",
        [
            "ml-dev-reports-1234567-us-east-1",
            "ml-dev-derived-1234567-eu-west-1",
            "cdk-hnb659fds-assets-1234567-us-east-1",
        ],
    )
    def test_a_connector_on_another_platform_bucket_is_refused(self, prov, bucket):
        with pytest.raises(PlatformBucketError):
            _policy(prov, bucket)

    @pytest.mark.parametrize("missing", ["PLATFORM_BUCKET_ARN_PATTERNS", "MANAGED_INTAKE_BUCKET"])
    def test_a_missing_input_fails_closed(self, prov, monkeypatch, missing):
        monkeypatch.delenv(missing)
        with pytest.raises(PlatformBucketError):
            _policy(prov, "customer-media")

    def test_the_boundary_covers_the_managed_intake_policy_and_a_customer_policy(self, prov):
        from tests._support.iam_policy_subset import assert_allowed

        for bucket in ("customer-media", MANAGED_BUCKET):
            assert_allowed(_connector_boundary(), _policy(prov, bucket)["Statement"])

    @pytest.mark.parametrize(
        "bucket", ["ml-dev-reports-1234567-us-east-1", "ml-dev-derived-1234567-x"]
    )
    def test_the_boundary_caps_a_policy_that_names_another_platform_bucket(self, bucket):
        """Even if the guard were bypassed, IAM would drop the grant."""
        from tests._support.iam_policy_subset import uncovered

        statement = {
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject"],
            "Resource": [f"arn:aws:s3:::{bucket}/*"],
        }
        assert uncovered(_connector_boundary(), [statement])


def test_a_poll_role_has_no_s3_access_and_no_copy_target_rule(monkeypatch):
    """The poll-shape worker role has no S3 statement at all: the copy target rule
    (``CopyTargetWrites``, ``CopyTargetKmsViaS3``) is gone. A copying type is a landing
    connector, whose one role writes the landing bucket only (``test_role_policies_landing``)."""
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    prov = ConnectorProvisioner(region="us-east-1", account_id=ACCOUNT)
    document = prov._poll_role_policy_document(
        CONNECTOR_ID,
        tenant_id=TENANT_ID,
        state_pk=f"TENANT#{TENANT_ID}#CONNECTOR#{CONNECTOR_ID}",
        connectors_table=f"{STEM}-connectors",
        function_name=prov._names.poll_lambda(CONNECTOR_ID),
        integration_ids=[],
        execute_api_arns=[],
    )
    statements = {s["Sid"]: s for s in json.loads(document)["Statement"]}
    assert not [s for s in statements.values() if any(a.startswith("s3:") for a in s["Action"])]
    assert not {"CopyTargetWrites", "CopyTargetKmsViaS3"} & set(statements)
    with pytest.raises(TypeError):
        prov._poll_role_policy_document(
            CONNECTOR_ID,
            tenant_id=TENANT_ID,
            state_pk="pk",
            connectors_table="t",
            function_name="f",
            integration_ids=[],
            execute_api_arns=[],
            copy_bucket="media",
            copy_prefix="in/",
        )


def test_the_boundary_allows_a_poll_role_with_signing_keys_on_its_integration(monkeypatch):
    """A type whose signing keys are on its integration has the hooks queue and no key
    secret; its role (the integration's secret, the hooks queue) fits."""
    from tests._support.iam_policy_subset import assert_allowed

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    prov = ConnectorProvisioner(region="us-east-1", account_id=ACCOUNT)
    base = prov._names.base(CONNECTOR_ID)
    document = prov._poll_role_policy_document(
        CONNECTOR_ID,
        tenant_id=TENANT_ID,
        state_pk=f"TENANT#{TENANT_ID}#CONNECTOR#{CONNECTOR_ID}",
        connectors_table=f"{STEM}-connectors",
        function_name=prov._names.poll_lambda(CONNECTOR_ID),
        integration_ids=["int-1"],
        execute_api_arns=[f"arn:aws:execute-api:us-east-1:{ACCOUNT}:restid/v1/*/assets*"],
        owns_state=True,
        hooks_queue_arn=f"arn:aws:sqs:us-east-1:{ACCOUNT}:{base}-hooks.fifo",
        webhook_key_secret_name="",
        function_queue_arns=[f"arn:aws:sqs:us-east-1:{ACCOUNT}:{base}-fn-copy"],
    )
    statements = json.loads(document)["Statement"]
    sids = {s["Sid"] for s in statements}
    assert "HooksQueue" in sids and not sids & {"WebhookKey", "WebhookKeyGenerate"}
    assert_allowed(_connector_boundary(), statements)
