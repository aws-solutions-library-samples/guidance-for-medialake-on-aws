"""Provisioning a landing connector: one bucket, an ingest function, a control function.

The bucket is real (moto), so every setting is read back from S3 itself. The other
services are stand-ins that record their calls, like the queue and poll shape tests.
"""

from __future__ import annotations

import json
import os
import sys
from unittest.mock import MagicMock

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "test-connector")

import boto3
import pytest
from api import provisioner as provisioner_module
from api.provisioner import ConnectorProvisioner
from botocore.exceptions import ClientError
from moto import mock_aws

# The provisioner imports the plan modules by their runtime (bare) names, so the tests take
# them from the provisioner: a context variable set on another copy of the module would
# never be seen by the run.
connector_plans = sys.modules[provisioner_module.run_plan.__module__]
landing_plan = sys.modules[provisioner_module.landing_plan.__module__]
PollWorkerSpec = connector_plans.PollWorkerSpec
QueueWorkerSpec = connector_plans.QueueWorkerSpec
LandingWorkerSpec = landing_plan.LandingWorkerSpec

ACCOUNT = "123456789012"
REGION = "us-east-1"
CONNECTOR_ID = "abc12345-0000-4000-8000-000000000000"
TENANT_ID = "t1"
KMS_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/11111111-2222-3333-4444-555555555555"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/ml-dev-connector-abc12345-role"
INGEST_ARN = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:ml-dev-connector-abc12345-ingest"
CONTROL_ARN = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:ml-dev-connector-abc12345-poll"
TICK_ROLE = f"arn:aws:iam::{ACCOUNT}:role/ml-dev-connector-scheduler-tick"
BUS = "ml-dev-bus"


class Clients:
    """The services the plan calls besides S3, as recording stand-ins."""

    def __init__(self) -> None:
        self.iam = MagicMock()
        self.iam.create_role.return_value = {"Role": {"Arn": ROLE_ARN}}
        self.iam.get_role.return_value = {"Role": {"Arn": ROLE_ARN}}
        self.iam.exceptions.EntityAlreadyExistsException = type("Exists", (Exception,), {})
        self.lam = MagicMock()
        self.lam.get_function.return_value = {"Configuration": {"State": "Active"}}
        self.lam.create_event_source_mapping.side_effect = lambda **kw: {
            "UUID": f"esm-{kw['EventSourceArn'].rsplit(':', 1)[-1]}"
        }

        def create_function(**kwargs):
            name = kwargs["FunctionName"]
            return {"FunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}"}

        self.lam.create_function.side_effect = create_function
        self.sqs = MagicMock()
        self.sqs.create_queue.side_effect = lambda **kw: {
            "QueueUrl": f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{kw['QueueName']}"
        }
        self.sqs.get_queue_attributes.side_effect = lambda **kw: {
            "Attributes": {
                "QueueArn": f"arn:aws:sqs:{REGION}:{ACCOUNT}:{kw['QueueUrl'].rsplit('/', 1)[-1]}"
            }
        }
        self.events = MagicMock()
        self.scheduler = MagicMock()
        self.cloudwatch = MagicMock()
        self.logs = MagicMock()


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
    with mock_aws():
        yield Clients()


@pytest.fixture
def s3():
    return boto3.client("s3", region_name=REGION)


@pytest.fixture
def prov(aws, s3):
    return ConnectorProvisioner(
        region=REGION,
        account_id=ACCOUNT,
        sqs_client=aws.sqs,
        events_client=aws.events,
        s3_client=s3,
        scheduler_client=aws.scheduler,
        lambda_client=aws.lam,
        cloudwatch_client=aws.cloudwatch,
        iam_client=aws.iam,
        logs_client=aws.logs,
    )


def landing_name(prov) -> str:
    return prov._names.landing_bucket(CONNECTOR_ID, account_id=ACCOUNT, region=REGION)


def make_spec(prov, *, functions=(), endpoint=None, dedup=None, **overrides) -> LandingWorkerSpec:
    bucket = landing_name(prov)
    ingest_config = {"prefixFilter": {"include": [], "exclude": []}}
    if dedup:
        ingest_config["dedupStrategy"] = dedup
    queue = QueueWorkerSpec(
        connector_id=CONNECTOR_ID,
        tenant_id=TENANT_ID,
        bucket_name=bucket,
        bucket_region=REGION,
        event_bus_name=BUS,
        version_s3_bucket="artifacts",
        version_s3_key="connectors/s3/1.1.0/handler.zip",
        deployed_version="s3#1.1.0",
        connector_config=ingest_config,
        asset_service_url="https://api.example/v1",
        asset_api_execute_arn=f"arn:aws:execute-api:{REGION}:{ACCOUNT}:api1/v1/*/assets*",
        health_sns_topic_arn=f"arn:aws:sns:{REGION}:{ACCOUNT}:health",
        connector_type="fake-landing",
    )
    poll = PollWorkerSpec(
        connector_id=CONNECTOR_ID,
        tenant_id=TENANT_ID,
        state_pk=f"TENANT#{TENANT_ID}#CONNECTOR#{CONNECTOR_ID}",
        connectors_table="ml-dev-connectors",
        platform_api_base_url="https://api.example/v1",
        connector_config={"sourceBucket": "src"},
        integration_ids=(),
        execute_api_arns=(f"arn:aws:execute-api:{REGION}:{ACCOUNT}:api1/v1/*/assets*",),
        version_s3_bucket="artifacts",
        version_s3_key="connectors/fake-landing/1.0.0/handler.zip",
        deployed_version="fake-landing#1.0.0",
        lambda_layers=(),
        tick_role_arn=TICK_ROLE,
        connector_type="fake-landing",
        functions=tuple(functions),
    )
    base = {
        "connector_id": CONNECTOR_ID,
        "tenant_id": TENANT_ID,
        "bucket_name": bucket,
        "bucket_region": REGION,
        "kms_key_arn": KMS_KEY,
        "queue": queue,
        "poll": poll,
        "endpoint": endpoint,
    }
    base.update(overrides)
    return LandingWorkerSpec(**base)


def test_the_plan_runs_in_the_order_of_the_design(prov, aws):
    steps: list[str] = []
    with connector_plans.step_hook(steps.append):
        prov.provision_landing_connector(make_spec(prov))
    assert steps == [
        "landing_bucket",
        "landing_dead_letter_queue",
        "landing_dlq_escalator",
        "landing_ingestion_queue",
        "landing_s3_event_route",
        "landing_worker_function_queues",
        "landing_worker_role",
        "landing_ingest_function",
        "landing_ingest_trigger",
        "landing_bucket_event_notifications",
        "landing_control_function",
        "landing_worker_functions",
        "landing_tick_schedule",
        "landing_error_alarm",
    ]
    assert steps == connector_plans.counted_steps(landing_plan.landing_plan(endpoint=False))


def test_a_type_with_an_endpoint_has_the_endpoint_step_before_the_tick(prov, aws):
    made: list[str] = []

    def endpoint(run) -> None:
        # Runs once the control function exists and before the schedule does.
        assert run.values["function_name"] == "ml-dev-connector-abc12345-poll"
        assert "tick_schedule_name" not in run.values
        made.append("endpoint")
        run.created["webhookEndpointId"] = "ep-1"
        run.created["webhookEndpointUrl"] = "https://hooks.example/hooks/ep-1"

    steps: list[str] = []
    with connector_plans.step_hook(steps.append):
        result = prov.provision_landing_connector(make_spec(prov, endpoint=endpoint))
    assert made == ["endpoint"]
    assert steps.index("landing_endpoint") == steps.index("landing_worker_functions") + 1
    assert steps.index("landing_tick_schedule") == steps.index("landing_endpoint") + 1
    assert result["webhookEndpointId"] == "ep-1"
    assert steps == connector_plans.counted_steps(landing_plan.landing_plan(endpoint=True))


def test_the_plan_is_chosen_by_the_endpoint_not_by_a_name():
    with_endpoint = connector_plans.counted_steps(landing_plan.landing_plan(endpoint=True))
    without = connector_plans.counted_steps(landing_plan.landing_plan(endpoint=False))
    assert [s for s in with_endpoint if s not in without] == ["landing_endpoint"]


# --------------------------------------------------------------------------- the bucket


class TestLandingBucket:
    """Each setting of design 4.2, read back from S3 itself."""

    @pytest.fixture(autouse=True)
    def _provisioned(self, prov, s3):
        prov.provision_landing_connector(make_spec(prov))
        self.name = landing_name(prov)
        self.s3 = s3

    def test_it_is_named_by_the_naming_rule_and_made_in_the_deployment_region(self):
        assert self.name == "ml-dev-connector-abc12345-x" + self.name[-7:]
        assert self.s3.get_bucket_location(Bucket=self.name)["LocationConstraint"] in (None, REGION)

    def test_public_access_is_blocked_in_all_four_ways(self):
        block = self.s3.get_public_access_block(Bucket=self.name)["PublicAccessBlockConfiguration"]
        assert block == {
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        }

    def test_default_encryption_is_the_deployments_kms_key_with_a_bucket_key(self):
        rules = self.s3.get_bucket_encryption(Bucket=self.name)[
            "ServerSideEncryptionConfiguration"
        ]["Rules"]
        assert len(rules) == 1
        assert rules[0]["ApplyServerSideEncryptionByDefault"] == {
            "SSEAlgorithm": "aws:kms",
            "KMSMasterKeyID": KMS_KEY,
        }
        assert rules[0]["BucketKeyEnabled"] is True

    def test_versioning_is_on(self):
        assert self.s3.get_bucket_versioning(Bucket=self.name)["Status"] == "Enabled"

    def test_the_policy_is_exactly_one_statement_that_refuses_plain_http(self):
        policy = json.loads(self.s3.get_bucket_policy(Bucket=self.name)["Policy"])
        assert len(policy["Statement"]) == 1
        (statement,) = policy["Statement"]
        assert statement["Effect"] == "Deny"
        assert statement["Principal"] == "*"
        assert statement["Action"] == "s3:*"
        assert statement["Resource"] == [f"arn:aws:s3:::{self.name}", f"arn:aws:s3:::{self.name}/*"]
        assert statement["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}

    def test_eventbridge_notifications_are_on(self, prov, s3):
        # moto does not return this setting, so the call that writes it is recorded.
        calls = []

        def record(**kwargs):
            calls.append(kwargs)
            return s3.put_bucket_notification_configuration(**kwargs)

        prov._s3 = _Wrapped(
            s3,
            put_bucket_notification_configuration=record,
            get_bucket_notification_configuration=lambda **_kw: {},
        )
        prov._enable_eventbridge_on_bucket(self.name)
        assert calls[0]["Bucket"] == self.name
        assert calls[0]["NotificationConfiguration"] == {"EventBridgeConfiguration": {}}

    def test_unfinished_multipart_uploads_are_aborted_after_seven_days(self):
        rules = self.s3.get_bucket_lifecycle_configuration(Bucket=self.name)["Rules"]
        assert len(rules) == 1
        assert rules[0]["Status"] == "Enabled"
        assert rules[0]["AbortIncompleteMultipartUpload"] == {"DaysAfterInitiation": 7}
        assert "Expiration" not in rules[0]
        assert "Transitions" not in rules[0]

    def test_it_carries_the_connector_and_tenant_tags(self):
        tags = {
            t["Key"]: t["Value"] for t in self.s3.get_bucket_tagging(Bucket=self.name)["TagSet"]
        }
        assert tags["ConnectorId"] == CONNECTOR_ID
        assert tags["TenantId"] == TENANT_ID
        assert tags["ManagedBy"] == "medialake-connector-service"


class TestLandingBucketRefusals:
    def test_a_deployment_with_no_encryption_key_makes_no_bucket(self, prov, s3):
        with pytest.raises(ValueError, match="LANDING_BUCKET_KMS_KEY_ARN"):
            prov.provision_landing_connector(make_spec(prov, kms_key_arn=""))
        assert s3.list_buckets()["Buckets"] == []

    def test_a_name_outside_this_deployment_is_refused(self, prov, s3):
        with pytest.raises(ValueError, match="not a connector bucket"):
            prov.provision_landing_connector(make_spec(prov, bucket_name="other-bucket"))
        assert s3.list_buckets()["Buckets"] == []

    def test_another_accounts_bucket_is_never_written_to(self, prov, aws):
        class Denied:
            """An S3 whose HeadBucket says the bucket exists but is not ours."""

            def __init__(self) -> None:
                self.calls: list[str] = []

            def head_bucket(self, **_kw):
                raise ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadBucket")

            def __getattr__(self, name):
                def call(**_kw):
                    self.calls.append(name)
                    return {}

                return call

        denied = Denied()
        prov._s3 = denied
        with pytest.raises(ClientError):
            prov.provision_landing_connector(make_spec(prov))
        assert denied.calls == []


class TestIdempotentRetry:
    def test_a_second_run_leaves_the_same_bucket_with_the_same_settings(self, prov, s3):
        prov.provision_landing_connector(make_spec(prov))
        name = landing_name(prov)
        _put(s3, name, "kept.bin")
        prov.provision_landing_connector(make_spec(prov))
        # Nothing was emptied or recreated, and no setting doubled.
        assert _read(s3, name, "kept.bin") == b"x"
        assert len(json.loads(s3.get_bucket_policy(Bucket=name)["Policy"])["Statement"]) == 1
        assert len(s3.get_bucket_lifecycle_configuration(Bucket=name)["Rules"]) == 1
        assert s3.get_bucket_versioning(Bucket=name)["Status"] == "Enabled"

    def test_a_retry_repairs_a_setting_an_earlier_run_never_reached(self, prov, s3):
        name = landing_name(prov)
        s3.create_bucket(Bucket=name)  # a run that died right after the create
        prov.provision_landing_connector(make_spec(prov))
        assert s3.get_bucket_versioning(Bucket=name)["Status"] == "Enabled"
        assert "Rules" in s3.get_bucket_lifecycle_configuration(Bucket=name)


# --------------------------------------------------------------------------- rollback


def _put(s3, bucket: str, key: str) -> None:
    """An object in the bucket. moto applies the bucket policy to its own plain-http test
    calls, so the deny-non-TLS statement is lifted for the write; a run restores it."""
    s3.delete_bucket_policy(Bucket=bucket)
    s3.put_object(Bucket=bucket, Key=key, Body=b"x")


def _read(s3, bucket: str, key: str) -> bytes:
    """An object's bytes, with the bucket policy lifted for the read (see :func:`_put`)."""
    try:
        policy = s3.get_bucket_policy(Bucket=bucket)["Policy"]
    except ClientError:
        policy = ""
    if policy:
        s3.delete_bucket_policy(Bucket=bucket)
    try:
        return s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    finally:
        if policy:
            s3.put_bucket_policy(Bucket=bucket, Policy=policy)


def _fail_creating(aws, suffix: str, *, before=None):
    original = aws.lam.create_function.side_effect

    def create_function(**kwargs):
        if kwargs["FunctionName"].endswith(suffix):
            if before is not None:
                before()
            raise RuntimeError("boom")
        return original(**kwargs)

    aws.lam.create_function.side_effect = create_function


class TestRollback:
    def test_a_failure_removes_what_was_made_and_the_empty_bucket(self, prov, aws, s3):
        _fail_creating(aws, "-poll")
        with pytest.raises(RuntimeError, match="boom"):
            prov.provision_landing_connector(make_spec(prov))
        assert s3.list_buckets()["Buckets"] == []
        # The ingest function, its mapping and the queues went too.
        aws.lam.delete_function.assert_any_call(FunctionName="ml-dev-connector-abc12345-ingest")
        aws.lam.delete_event_source_mapping.assert_called()
        assert aws.sqs.delete_queue.call_count >= 2
        aws.iam.delete_role.assert_called_once_with(RoleName="ml-dev-connector-abc12345-role")

    def test_a_bucket_with_something_in_it_is_not_emptied_and_is_reported_kept(self, prov, aws, s3):
        name = landing_name(prov)
        _fail_creating(aws, "-poll", before=lambda: _put(s3, name, "copy.bin"))
        with pytest.raises(RuntimeError, match="boom") as failure:
            prov.provision_landing_connector(make_spec(prov))
        assert _read(s3, name, "copy.bin") == b"x"
        assert ("s3_bucket", name) in failure.value.retained_resources

    def test_a_bucket_an_earlier_run_made_is_not_this_runs_to_delete(self, prov, aws, s3):
        name = landing_name(prov)
        s3.create_bucket(Bucket=name)
        _fail_creating(aws, "-poll")
        with pytest.raises(RuntimeError, match="boom"):
            prov.provision_landing_connector(make_spec(prov))
        assert [b["Name"] for b in s3.list_buckets()["Buckets"]] == [name]

    def test_a_failure_on_a_bucket_setting_removes_the_bucket_it_made(self, prov, aws, s3):
        def refuse(**_kwargs):
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "no"}}, "PutBucketPolicy"
            )

        prov._s3 = _Wrapped(s3, put_bucket_policy=refuse)
        with pytest.raises(ClientError):
            prov.provision_landing_connector(make_spec(prov))
        assert s3.list_buckets()["Buckets"] == []
        aws.sqs.create_queue.assert_not_called()  # nothing after the bucket ran


class _Wrapped:
    """An S3 client whose named calls are replaced."""

    def __init__(self, real, **overrides):
        self._real = real
        self._overrides = overrides

    def __getattr__(self, name):
        return self._overrides.get(name) or getattr(self._real, name)


# --------------------------------------------------------------------- what is made


def _calls(aws, name):
    return {c.kwargs["FunctionName"]: c.kwargs for c in aws.lam.create_function.call_args_list}


def _variables(kwargs):
    return kwargs["Environment"]["Variables"]


class TestWhatIsMade:
    def test_the_result_names_what_the_record_keeps(self, prov, aws):
        result = prov.provision_landing_connector(make_spec(prov))
        bucket = landing_name(prov)
        assert result["landingBucketName"] == bucket
        assert result["landingBucketRegion"] == REGION
        assert result["ingestFunctionName"] == "ml-dev-connector-abc12345-ingest"
        assert result["ingestFunctionArn"].endswith(":function:ml-dev-connector-abc12345-ingest")
        # ``lambda_function_name`` is the control worker, as for the poll shape.
        assert result["lambdaFunctionName"] == "ml-dev-connector-abc12345-poll"
        assert result["connectorRoleArn"] == ROLE_ARN
        assert result["tickScheduleName"] == "ml-dev-connector-abc12345-tick"
        assert result["deployedVersion"] == "fake-landing#1.0.0"
        for key in (
            "sqsQueueUrl",
            "sqsQueueArn",
            "dlqTier1Url",
            "dlqTier1Arn",
            "eventSourceMappingUUID",
        ):
            assert result[key]

    def test_both_functions_share_the_one_role(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        functions = _calls(aws, None)
        assert {kw["Role"] for kw in functions.values()} == {ROLE_ARN}
        assert aws.iam.create_role.call_count == 1

    def test_the_ingest_function_is_the_pinned_package_and_the_control_function_the_types(
        self, prov, aws
    ):
        prov.provision_landing_connector(make_spec(prov))
        functions = _calls(aws, None)
        assert functions["ml-dev-connector-abc12345-ingest"]["Code"] == {
            "S3Bucket": "artifacts",
            "S3Key": "connectors/s3/1.1.0/handler.zip",
        }
        assert functions["ml-dev-connector-abc12345-poll"]["Code"] == {
            "S3Bucket": "artifacts",
            "S3Key": "connectors/fake-landing/1.0.0/handler.zip",
        }

    def test_the_ingest_functions_settings_are_only_the_filter_and_the_dedup_strategy(
        self, prov, aws
    ):
        prov.provision_landing_connector(make_spec(prov, dedup="prevent"))
        env = _variables(_calls(aws, None)["ml-dev-connector-abc12345-ingest"])
        assert json.loads(env["CONNECTOR_CONFIG"]) == {
            "dedupStrategy": "prevent",
            "prefixFilter": {"exclude": [], "include": []},
        }
        assert "LANDING_BUCKET" not in env

    def test_without_a_dedup_setting_the_filter_is_all_there_is(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        env = _variables(_calls(aws, None)["ml-dev-connector-abc12345-ingest"])
        assert json.loads(env["CONNECTOR_CONFIG"]) == {
            "prefixFilter": {"exclude": [], "include": []}
        }

    def test_the_control_function_and_each_declared_function_know_the_landing_bucket(
        self, prov, aws
    ):
        from connectors.domain.declaration import WorkerFunction

        fn = WorkerFunction(name="copy", handler="copy_handler.handler")
        prov.provision_landing_connector(make_spec(prov, functions=(fn,)))
        functions = _calls(aws, None)
        bucket = landing_name(prov)
        assert _variables(functions["ml-dev-connector-abc12345-poll"])["LANDING_BUCKET"] == bucket
        declared = functions["ml-dev-connector-abc12345-fn-copy"]
        assert _variables(declared)["LANDING_BUCKET"] == bucket
        assert _variables(declared)["WORKER_FUNCTION"] == "copy"
        # The control worker reaches the function through its queue.
        assert "COPY_QUEUE_URL" in _variables(functions["ml-dev-connector-abc12345-poll"])

    def test_the_ingest_queue_is_routed_from_the_landing_bucket(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        rule = aws.events.put_rule.call_args.kwargs
        assert json.loads(rule["EventPattern"])["detail"]["bucket"]["name"] == [landing_name(prov)]

    def test_the_control_worker_is_ticked_by_a_schedule(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        schedule = aws.scheduler.create_schedule.call_args.kwargs
        assert schedule["Name"] == "ml-dev-connector-abc12345-tick"
        assert schedule["Target"]["Arn"].endswith(":function:ml-dev-connector-abc12345-poll")

    def test_the_alarm_watches_the_ingest_function(self, prov, aws):
        result = prov.provision_landing_connector(make_spec(prov))
        alarm = aws.cloudwatch.put_metric_alarm.call_args.kwargs
        assert alarm["Dimensions"] == [
            {"Name": "FunctionName", "Value": "ml-dev-connector-abc12345-ingest"}
        ]
        assert result["errorAlarmName"]


class TestDelete:
    """Design 4.12: everything goes except the landing bucket."""

    def _resources(self, prov, **extra):
        base = "ml-dev-connector-abc12345"
        return {
            "sqsQueueUrl": f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{base}-ingestion",
            "dlqTier1Url": f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{base}-dlq",
            "eventSourceMappingUUID": "esm-ingest",
            "lambdaFunctionName": f"{base}-poll",
            "ingestFunctionName": f"{base}-ingest",
            "tickScheduleName": f"{base}-tick",
            "landingBucketName": landing_name(prov),
            "tenantId": TENANT_ID,
            **extra,
        }

    def test_the_functions_queues_schedule_and_role_are_removed(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        aws.lam.reset_mock()
        aws.sqs.reset_mock()
        retained = prov.deprovision_connector(CONNECTOR_ID, self._resources(prov))
        deleted = {c.kwargs["FunctionName"] for c in aws.lam.delete_function.call_args_list}
        assert deleted == {"ml-dev-connector-abc12345-poll", "ml-dev-connector-abc12345-ingest"}
        assert aws.sqs.delete_queue.call_count == 2
        aws.scheduler.delete_schedule.assert_called_once()
        aws.iam.delete_role.assert_called_with(RoleName="ml-dev-connector-abc12345-role")
        # Only the bucket is left.
        assert retained == [("s3_bucket", landing_name(prov))]

    def test_the_landing_bucket_and_its_copies_are_kept(self, prov, aws, s3):
        prov.provision_landing_connector(make_spec(prov))
        name = landing_name(prov)
        _put(s3, name, "copy.bin")
        prov.deprovision_connector(CONNECTOR_ID, self._resources(prov))
        assert [b["Name"] for b in s3.list_buckets()["Buckets"]] == [name]
        assert _read(s3, name, "copy.bin") == b"x"

    def test_even_an_empty_landing_bucket_is_kept_by_a_delete(self, prov, aws, s3):
        prov.provision_landing_connector(make_spec(prov))
        retained = prov.deprovision_connector(CONNECTOR_ID, self._resources(prov))
        assert [b["Name"] for b in s3.list_buckets()["Buckets"]] == [landing_name(prov)]
        assert ("s3_bucket", landing_name(prov)) in retained

    def test_a_connector_with_no_landing_bucket_reports_none(self, prov, aws):
        resources = self._resources(prov)
        del resources["landingBucketName"]
        assert prov.deprovision_connector(CONNECTOR_ID, resources) == []

    def test_the_endpoint_its_queues_and_its_key_are_removed_with_it(self, prov, aws):
        revoked = []
        prov.endpoint_revoker = lambda tenant, endpoint: revoked.append((tenant, endpoint))
        resources = self._resources(
            prov,
            hooksMappingUUID="esm-hooks",
            webhookEndpointId="ep-1",
            hooksQueueUrl=f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/ml-dev-connector-abc12345-hooks.fifo",
            hooksDlqUrl=f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/ml-dev-connector-abc12345-hooks-dlq.fifo",
            webhookKeySecretArn=f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:k-AbC123",
        )
        prov._secretsmanager = MagicMock()
        prov.delete_hooks_mapping = MagicMock(return_value=True)
        prov.deprovision_connector(CONNECTOR_ID, resources)
        prov.delete_hooks_mapping.assert_called_once_with("esm-hooks")
        assert revoked == [(TENANT_ID, "ep-1")]
        urls = {c.kwargs["QueueUrl"] for c in aws.sqs.delete_queue.call_args_list}
        assert any(u.endswith("-hooks.fifo") for u in urls)
        assert any(u.endswith("-hooks-dlq.fifo") for u in urls)
        prov._secretsmanager.delete_secret.assert_called_once()

    def test_a_worker_kept_for_its_deactivation_leaves_the_hooks_to_it(self, prov, aws):
        revoked = []
        prov.endpoint_revoker = lambda tenant, endpoint: revoked.append(endpoint)
        resources = self._resources(prov, webhookEndpointId="ep-1", hooksMappingUUID="esm-hooks")
        prov.delete_hooks_mapping = MagicMock(return_value=True)
        prov.deprovision_connector(CONNECTOR_ID, resources, keep_worker=True)
        assert revoked == []
        prov.delete_hooks_mapping.assert_not_called()
        # The ingest function is not the worker, so it goes either way.
        deleted = {c.kwargs["FunctionName"] for c in aws.lam.delete_function.call_args_list}
        assert deleted == {"ml-dev-connector-abc12345-ingest"}

    def test_an_endpoint_that_cannot_be_revoked_does_not_stop_the_delete(self, prov, aws):
        def refuse(_tenant, _endpoint):
            raise RuntimeError("webhooks service down")

        prov.endpoint_revoker = refuse
        retained = prov.deprovision_connector(
            CONNECTOR_ID, self._resources(prov, webhookEndpointId="ep-1")
        )
        aws.iam.delete_role.assert_called()
        assert ("s3_bucket", landing_name(prov)) in retained

    def test_a_rollback_with_an_endpoint_revokes_it(self, prov, aws):
        revoked = []
        prov.endpoint_revoker = lambda tenant, endpoint: revoked.append((tenant, endpoint))

        def endpoint(run) -> None:
            run.created["webhookEndpointId"] = "ep-1"

        aws.scheduler.create_schedule.side_effect = RuntimeError("scheduler down")
        with pytest.raises(RuntimeError, match="scheduler down"):
            prov.provision_landing_connector(make_spec(prov, endpoint=endpoint))
        assert revoked == [(TENANT_ID, "ep-1")]


class TestRole:
    def test_the_policy_attached_is_the_landing_policy_document(self, prov, aws):
        from connectors.domain.role_policies import (
            LandingWorkerGrants,
            PolicyScope,
            PollWorkerGrants,
            QueueWorkerGrants,
            landing_policy_document,
        )

        prov.provision_landing_connector(make_spec(prov))
        attached = aws.iam.put_role_policy.call_args.kwargs
        assert attached["RoleName"] == "ml-dev-connector-abc12345-role"
        assert attached["PolicyName"] == "ml-dev-connector-abc12345-policy"
        base = "ml-dev-connector-abc12345"
        expected = landing_policy_document(
            PolicyScope(
                region=REGION,
                account=ACCOUNT,
                deployment="ml-dev",
                log_group_wildcard=f"/aws/lambda/{base}-*",
            ),
            LandingWorkerGrants(
                queue=QueueWorkerGrants(
                    bucket_name=landing_name(prov),
                    queue_arn=f"arn:aws:sqs:{REGION}:{ACCOUNT}:{base}-ingestion",
                    dlq_t1_arn=f"arn:aws:sqs:{REGION}:{ACCOUNT}:{base}-dlq",
                    event_bus_name=BUS,
                    asset_api_execute_arn=f"arn:aws:execute-api:{REGION}:{ACCOUNT}:api1/v1/*/assets*",
                ),
                poll=PollWorkerGrants(
                    tenant_id=TENANT_ID,
                    state_pk=f"TENANT#{TENANT_ID}#CONNECTOR#{CONNECTOR_ID}",
                    connectors_table="ml-dev-connectors",
                    function_name=f"{base}-poll",
                    execute_api_arns=(f"arn:aws:execute-api:{REGION}:{ACCOUNT}:api1/v1/*/assets*",),
                ),
            ),
        )
        assert attached["PolicyDocument"] == expected

    def test_the_role_carries_the_boundary_and_identity_tags(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        created = aws.iam.create_role.call_args.kwargs
        assert created["PermissionsBoundary"].endswith("ml-dev-connector-role-boundary")
        tags = {t["Key"]: t["Value"] for t in created["Tags"]}
        assert tags["ConnectorId"] == CONNECTOR_ID
        assert tags["TenantId"] == TENANT_ID
        assert tags["ConnectorType"] == "fake-landing"

    def test_every_s3_statement_is_limited_to_the_landing_bucket(self, prov, aws):
        prov.provision_landing_connector(make_spec(prov))
        document = json.loads(aws.iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        bucket = landing_name(prov)
        for statement in document["Statement"]:
            actions = statement["Action"]
            actions = [actions] if isinstance(actions, str) else actions
            if any(a.startswith("s3:") for a in actions):
                resources = statement["Resource"]
                resources = [resources] if isinstance(resources, str) else resources
                assert all(
                    r in (f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*") for r in resources
                ), statement["Sid"]

    def test_an_endpoint_type_names_the_hooks_queue_and_key_before_they_exist(self, prov, aws):
        spec = make_spec(prov, endpoint=lambda run: None)
        poll = spec.poll.__class__(
            **{
                **spec.poll.__dict__,
                "hooks_queue_arn": f"arn:aws:sqs:{REGION}:{ACCOUNT}:ml-dev-connector-abc12345-hooks.fifo",
                "webhook_key_secret_name": f"ml-dev/{TENANT_ID}/connector/{CONNECTOR_ID}/webhook-key",
            }
        )
        spec = LandingWorkerSpec(**{**spec.__dict__, "poll": poll})
        prov.provision_landing_connector(spec)
        document = json.loads(aws.iam.put_role_policy.call_args.kwargs["PolicyDocument"])
        by_sid = {s["Sid"]: s for s in document["Statement"]}
        assert by_sid["HooksQueue"]["Resource"] == [
            f"arn:aws:sqs:{REGION}:{ACCOUNT}:ml-dev-connector-abc12345-hooks.fifo"
        ]
        assert by_sid["WebhookKey"]["Resource"] == [
            f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:"
            f"ml-dev/{TENANT_ID}/connector/{CONNECTOR_ID}/webhook-key-??????"
        ]
