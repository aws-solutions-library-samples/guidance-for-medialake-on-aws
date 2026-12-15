"""Unit tests for the ``sagemaker-async`` driver.

The conformance suite (``driver_conformance/``) covers the conformance properties. These tests
pin the SageMaker-specific behaviour behind them: names, request shapes, failure
classification, scaling idempotency, the upgrade outcomes, the cleanup not-found
shapes, invocation outcomes, the quota/cost estimator and registry-before-create.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from models.runtime.drivers.base import (
    SAGEMAKER_NAME_MAX,
    DeploymentRecord,
    InvocationRequest,
    LatencyEstimate,
    Observed,
    Plan,
    RegistryRow,
)
from models.runtime.drivers.sagemaker_async import (
    SageMakerAsyncDriver,
    SageMakerAsyncSettings,
    classify,
    names,
)
from models.runtime.drivers.sagemaker_async.cleanup import (
    CLEANUP_ORDER,
    CleanupTimeout,
    SageMakerCleanup,
    target_extra,
)
from models.runtime.drivers.sagemaker_async.clients import SageMakerClients, is_not_found
from models.runtime.drivers.sagemaker_async.driver import (
    BUNDLE_DIGEST_ENV,
    OFFLINE_ENV,
    accelerator_for,
    is_graviton,
)
from models.runtime.drivers.sagemaker_async.invocation import (
    TableRoutingGate,
    decode_token,
    inference_id_for,
)
from models.runtime.drivers.sagemaker_async.quota_cost import SageMakerQuotaCost, hourly_price
from models.runtime.errors import (
    CapabilityRefusedError,
    DriverError,
    ErrorCode,
    NamingError,
)

from .conftest import as_experimental
from .driver_conformance.sagemaker_async_harness import SM_CONFIG, SageMakerAsyncHarness
from .sagemaker_fake_cloud import SageMakerFakeCloud

ABSENT = Observed(phase="absent")
_ALLOWED = re.compile(r"^[a-zA-Z0-9-]+$")
H = SageMakerAsyncHarness()


def _driver(cloud: SageMakerFakeCloud, **kw: Any) -> SageMakerAsyncDriver:
    d = H.driver(cloud)
    for key, value in kw.items():
        setattr(d, key, value)
    return d  # type: ignore[return-value]


def _install(
    cloud: SageMakerFakeCloud | None = None, **spec_overrides: Any
) -> tuple[SageMakerFakeCloud, SageMakerAsyncDriver, DeploymentRecord, Plan]:
    cloud = cloud or H.new_cloud()
    driver = _driver(cloud)
    spec = H.spec(**spec_overrides)
    plan = driver.plan(spec, ABSENT, H.location)
    driver.provision(plan)
    return cloud, driver, H.record(spec, plan), plan


def _step(plan: Plan, operation: str, nth: int = 0) -> Any:
    return [s for s in plan.steps if s.params["operation"] == operation][nth]


def _client_error(code: str, message: str, status: int = 400) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "Op",
    )


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def _names(**kw: Any) -> names.DeploymentNames:
    args = {
        "resource_prefix": "ml",
        "environment": "dev",
        "display_slug": "moss-transcribe-diarize-0-9b",
        "installation_id": "01JABCDEFGHJKMNPQRSTVWXYZ0",
        "source_key": "package:moss-transcribe-diarize-0-9b#default",
        "deployment_id": "01JDEPLOY00000000000000000",
        "model_hash": "m0123456789",
        "config_hash": "c0123456789",
        **kw,
    }
    return names.deployment_names(**args)


def test_every_name_is_short_namespaced_and_distinct() -> None:
    n = _names()
    values = list(n.physical_names().values())
    assert len(set(values)) == len(values)
    for value in values:
        assert value.startswith("ml-dev-model-") and _ALLOWED.match(value)
        assert len(value) <= SAGEMAKER_NAME_MAX
    assert n.model.endswith("-m0123456789") and n.endpoint_config.endswith("-c0123456789")
    # The endpoint carries no version or content hash: it belongs to the Deployment.
    assert re.fullmatch(r"ml-dev-model-moss-transcribe-diariz-[0-9a-f]{10}", n.endpoint)
    assert n.resource_id == f"endpoint/{n.endpoint}/variant/AllTraffic"


def test_longest_prefix_and_environment_truncate_only_the_slug() -> None:
    # The longest {prefix}-{env} the model/config names fit: 33 + "-model-" (7) +
    # "<digest10>" + "-<hash11>" = 62, with the readable slug dropped entirely.
    prefix, env = "medialake-prefix", "environment-name"
    n = _names(resource_prefix=prefix, environment=env)
    for value in n.physical_names().values():
        assert len(value) <= SAGEMAKER_NAME_MAX and value.startswith(f"{prefix}-{env}-model-")
    assert n.model.endswith("-m0123456789")
    assert n.endpoint.startswith(f"{prefix}-{env}-model-moss-")  # the endpoint keeps a slug
    with pytest.raises(NamingError) as exc:
        _names(resource_prefix="p" * 25, environment="e" * 20)
    assert exc.value.code is ErrorCode.NAME_TOO_LONG


def test_a_unicode_hub_repo_slug_is_sanitized() -> None:
    n = _names(display_slug="black-forest-labs/FLUX.1-schnell@main ünïcödé ✓")
    for value in n.physical_names().values():
        assert _ALLOWED.match(value) and len(value) <= SAGEMAKER_NAME_MAX
    assert n.endpoint.startswith("ml-dev-model-black-forest-labs-flux-")


def test_names_differ_per_deployment_and_change_with_content() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)
    a = d.plan(H.spec(), ABSENT, H.location).physical_names
    b = d.plan(H.spec(deployment_id="01JOTHERDEPLOYMENT"), ABSENT, H.location).physical_names
    assert set(a.values()).isdisjoint(b.values())
    upgraded = d.plan(H.spec("1.1.0"), ABSENT, H.location).physical_names
    assert upgraded["endpointName"] == a["endpointName"]
    assert upgraded["modelName"] != a["modelName"]
    assert upgraded["endpointConfigName"] != a["endpointConfigName"]
    retyped = d.plan(
        H.spec(config={**SM_CONFIG, "instance_types": ["ml.g6.xlarge"]}), ABSENT, H.location
    ).physical_names
    assert retyped["modelName"] == a["modelName"]
    assert retyped["endpointConfigName"] != a["endpointConfigName"]


def test_a_forced_hash_collision_is_name_conflict_not_a_suffix(monkeypatch) -> None:
    cloud, _, _, first = _install()
    from models.runtime.drivers.sagemaker_async import driver as driver_module

    monkeypatch.setattr(driver_module, "content_hash", lambda kind, _material: kind + "0" * 10)
    d = _driver(cloud)
    collided = d.plan(H.spec(image_uri=H.spec("9.9.9").image_uri), ABSENT, H.location)
    original = d.plan(H.spec(), ABSENT, H.location)
    assert collided.physical_names["modelName"] == original.physical_names["modelName"]
    collided_name = original.physical_names["modelName"]
    cloud.models[collided_name] = {
        **cloud.models[first.physical_names["modelName"]],
        "ModelName": collided_name,
        "ModelArn": cloud.arn("model", collided_name),
    }
    # Owned by us (same tags): only the content differs, as in a real hash collision.
    cloud.tags[cloud.arn("model", collided_name)] = dict(
        cloud.tags[cloud.arn("model", first.physical_names["modelName"])]
    )
    d.provision(original)  # same content: reused, not a conflict
    with pytest.raises(NamingError, match="different content") as exc:
        d.provision(collided)
    assert exc.value.code is ErrorCode.NAME_CONFLICT
    assert not any(n.endswith(("-2", "-1")) for n in cloud.resource_names())


def test_an_endpoint_owned_by_someone_else_is_name_conflict() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)
    plan = d.plan(H.spec(), ABSENT, H.location)
    endpoint = plan.physical_names["endpointName"]
    cloud.endpoints[endpoint] = {
        "EndpointName": endpoint,
        "EndpointArn": cloud.arn("endpoint", endpoint),
        "EndpointConfigName": "foreign",
        "EndpointStatus": "InService",
        "desired": 1,
        "current": 1,
    }
    cloud.tags[cloud.arn("endpoint", endpoint)] = {"medialake:deployment": "other-dev"}
    with pytest.raises(NamingError) as exc:
        d.provision(plan)
    assert exc.value.code is ErrorCode.NAME_CONFLICT
    assert ("register", endpoint) not in cloud.calls


def test_io_paths_follow_the_audio_models_contract() -> None:
    io = names.io_paths(bucket="b", io_root="audio-models", model_id="moss-transcribe-diarize-0-9b")
    assert io.descriptor() == {
        "bucket": "b",
        "inputPrefix": "audio-models/moss-transcribe-diarize-0-9b/async-input",
        "outputPrefix": "audio-models/moss-transcribe-diarize-0-9b/async-output",
        "failurePrefix": "audio-models/moss-transcribe-diarize-0-9b/async-failure",
    }
    odd = names.io_paths(bucket="b", io_root="audio-models", model_id="org/repo#v")
    assert re.fullmatch(r"audio-models/h[0-9a-f]{20}/async-input", odd.input_prefix)


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


def test_create_model_is_vpc_pinned_offline_and_digest_anchored() -> None:
    cloud, _, _, plan = _install()
    model = cloud.models[plan.physical_names["modelName"]]
    assert model["ExecutionRoleArn"] == H.settings.execution_role_arn
    assert model["VpcConfig"] == {
        "Subnets": ["subnet-0model0a", "subnet-0model0b"],
        "SecurityGroupIds": ["sg-0model"],
    }
    container = model["PrimaryContainer"]
    assert "@sha256:" in container["Image"]
    spec = H.spec()
    assert container["ModelDataSource"] == {
        "S3DataSource": {
            "S3Uri": spec.bundle_uri,
            "S3DataType": "S3Prefix",
            "CompressionType": "None",
        }
    }
    digest = re.search(r"sha256/([0-9a-f]{64})/", spec.bundle_uri or "").group(1)  # type: ignore[union-attr]
    # The offline flags, the bundle trust anchor and what today's serving images read.
    assert container["Environment"] == {
        **OFFLINE_ENV,
        "AUDIO_MODEL_ID": spec.model_id,
        "AUDIO_MODEL_VERSION": spec.version,
        "SERVING_IMAGE_URI": spec.image_uri,
        BUNDLE_DIGEST_ENV: digest,
    }
    assert cloud.tags[model["ModelArn"]] == {
        "medialake:deployment": "ml-dev",
        "medialake:resource-owner": "runtime-models",
        "medialake:location": "home",
    }


def test_endpoint_config_carries_kms_topics_and_the_provision_timeout() -> None:
    cloud, _, _, plan = _install()
    config = cloud.configs[plan.physical_names["endpointConfigName"]]
    (variant,) = config["ProductionVariants"]
    assert variant == {
        "VariantName": "AllTraffic",
        "InitialInstanceCount": 1,
        "InstanceType": "ml.g5.xlarge",
        "VariantInstanceProvisionTimeoutInSeconds": 1800,
        "ModelName": plan.physical_names["modelName"],
    }
    out = config["AsyncInferenceConfig"]["OutputConfig"]
    assert out == {
        "S3OutputPath": "s3://ml-dev-pipeline-data/audio-models/moss-transcribe-diarize-0-9b/async-output/",
        "S3FailurePath": "s3://ml-dev-pipeline-data/audio-models/moss-transcribe-diarize-0-9b/async-failure/",
        "KmsKeyId": H.settings.kms_key_arn,
    }
    # Completion is read from the paths; no SNS publish from the isolated subnets (0.8).
    assert "NotificationConfig" not in out
    assert config["AsyncInferenceConfig"]["ClientConfig"] == {
        "MaxConcurrentInvocationsPerInstance": 2
    }


def test_several_instance_types_become_instance_pools_in_priority_order() -> None:
    config = {
        **SM_CONFIG,
        "instance_types": ["ml.g5.xlarge", "ml.g6.xlarge"],
        "provision_timeout_seconds": 60,
    }
    plan = _driver(H.new_cloud()).plan(H.spec(config=config), ABSENT, H.location)
    (variant,) = _step(plan, "create_endpoint_config").params["request"]["ProductionVariants"]
    assert "InstanceType" not in variant
    assert variant["InstancePools"] == [
        {"InstanceType": "ml.g5.xlarge", "Priority": 1},
        {"InstanceType": "ml.g6.xlarge", "Priority": 2},
    ]
    assert variant["VariantInstanceProvisionTimeoutInSeconds"] == 300  # boto3 minimum
    assert [q.quota for q in plan.quota_requests] == [
        "ml.g5.xlarge for endpoint usage",
        "ml.g6.xlarge for endpoint usage",
    ]


def test_an_unpinned_image_or_bundle_is_refused_at_plan() -> None:
    d = _driver(H.new_cloud())
    with pytest.raises(DriverError) as exc:
        d.plan(H.spec(image_uri="repo/moss:latest"), ABSENT, H.location)
    assert exc.value.code is ErrorCode.IMAGE_UNPINNED
    with pytest.raises(DriverError) as exc:
        d.plan(H.spec(bundle_uri="s3://bucket/models/x/"), ABSENT, H.location)
    assert exc.value.code is ErrorCode.DRIVER_CONFIG_INVALID


def test_the_provisioning_deadline_is_the_timeout_plus_30_minutes() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)
    result = d.provision(d.plan(H.spec(), ABSENT, H.location))
    assert result.provisioning_deadline_seconds == 1800 + 30 * 60


# ---------------------------------------------------------------------------
# Registry before create (AGENTS.md backend rule 17)
# ---------------------------------------------------------------------------


def test_every_row_is_registered_before_its_create_call() -> None:
    cloud, _, _, plan = _install()
    calls = cloud.calls
    created = [n for op, n in calls if op == "create"]
    assert len(created) == 6
    for name in created:
        assert calls.index(("register", name)) < calls.index(("create", name)), name
    for call in cloud.registry_calls:
        assert call["service"] == "models"
        assert call["region"] == "eu-west-1" and call["account_id"] == "123456789012"
        assert call["parent_entity_id"] == "01JDEPLOYMENT"
    target = next(c for c in cloud.registry_calls if c["resource_type"] == "autoscaling_target")
    assert target["extra"] == target_extra(plan.physical_names["endpointName"])
    assert {c["resource_type"] for c in cloud.registry_calls} == set(CLEANUP_ORDER)


def test_a_registry_failure_stops_the_create() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)

    class Broken:
        def register_platform(self, **_kw: Any) -> None:
            raise RuntimeError("dynamodb unavailable")

    d._registry_arg = Broken()  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="dynamodb"):
        d.provision(d.plan(H.spec(), ABSENT, H.location))
    assert not cloud.resource_names()


# ---------------------------------------------------------------------------
# Scaling (SageMakerModel parity) and InService deferral
# ---------------------------------------------------------------------------


def test_scaling_reproduces_sagemaker_model() -> None:
    cloud, _, _, plan = _install()
    rid = f"endpoint/{plan.physical_names['endpointName']}/variant/AllTraffic"
    target = cloud.targets[rid]
    assert (target["MinCapacity"], target["MaxCapacity"]) == (0, 2)
    assert target["ScalableDimension"] == "sagemaker:variant:DesiredInstanceCount"
    policies = {name: p for (r, name), p in cloud.policies.items() if r == rid}
    backlog = policies[plan.physical_names["backlogPolicyName"]]
    tt = backlog["TargetTrackingScalingPolicyConfiguration"]
    assert tt["TargetValue"] == 5.0
    assert tt["CustomizedMetricSpecification"]["MetricName"] == "ApproximateBacklogSizePerInstance"
    assert (tt["ScaleInCooldown"], tt["ScaleOutCooldown"]) == (300, 60)
    wake = cloud.alarms[plan.physical_names["wakeAlarmName"]]
    assert wake["MetricName"] == "HasBacklogWithoutCapacity" and wake["Threshold"] == 1.0
    assert wake["AlarmActions"] == [policies[plan.physical_names["wakePolicyName"]]["PolicyARN"]]
    idle = cloud.alarms[plan.physical_names["idleAlarmName"]]
    assert idle["MetricName"] == "ApproximateBacklogSize"
    assert (idle["EvaluationPeriods"], idle["DatapointsToAlarm"]) == (15, 15)
    assert idle["TreatMissingData"] == "notBreaching"
    idle_policy = policies[plan.physical_names["idlePolicyName"]]["StepScalingPolicyConfiguration"]
    assert idle_policy["AdjustmentType"] == "ExactCapacity"


def test_scaling_is_idempotent() -> None:
    cloud, d, record, plan = _install()
    puts_before = sum(
        1
        for _, m in cloud.api_calls
        if m in ("put_scaling_policy", "register_scalable_target", "put_metric_alarm")
    )
    again = d.provision(plan)
    puts_after = sum(
        1
        for _, m in cloud.api_calls
        if m in ("put_scaling_policy", "register_scalable_target", "put_metric_alarm")
    )
    assert puts_after == puts_before and not again.created
    # A lost policy is re-put on the next pass, nothing else is touched.
    rid = f"endpoint/{plan.physical_names['endpointName']}/variant/AllTraffic"
    del cloud.policies[(rid, plan.physical_names["wakePolicyName"])]
    replan = d.plan(H.spec(), d.observe(record), H.location)
    assert [s.params["operation"] for s in replan.steps] == ["put_policies"]
    d.provision(replan)
    assert (rid, plan.physical_names["wakePolicyName"]) in cloud.policies


def test_scaling_waits_for_in_service() -> None:
    cloud = H.new_cloud()
    cloud.endpoint_ready_after_describes = 3
    d = _driver(cloud)
    plan = d.plan(H.spec(), ABSENT, H.location)
    first = d.provision(plan)
    assert len(first.created) == 3 and len(first.deferred) == 3  # target (+policies), 2 alarms
    assert not cloud.targets and not cloud.alarms
    record = H.record(H.spec(), plan)
    assert d.observe(record).phase in ("provisioning", "ready")
    while d.observe(record).phase != "ready":
        pass
    second = d.provision(d.plan(H.spec(), d.observe(record), H.location))
    assert not second.deferred and len(second.created) == 3
    assert not d.plan(H.spec(), d.observe(record), H.location).steps


# ---------------------------------------------------------------------------
# Failure classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "Unable to provision requested ML compute capacity. Please retry using a different ML instance type.",
        "We currently do not have sufficient capacity in the Availability Zone you requested.",
        "InsufficientInstanceCapacity: ml.g5.xlarge",
        "Insufficient capacity for ml.g6.xlarge",
    ],
)
def test_capacity_failures_wait_for_capacity(reason: str) -> None:
    fc = classify.classify_failure(reason)
    assert fc.kind == "waiting_for_capacity" and fc.retry_after_seconds == 15 * 60


@pytest.mark.parametrize(
    "reason",
    [
        "The primary container for production variant AllTraffic did not pass the ping health check.",
        "ResourceLimitExceeded: account-level service limit 'ml.g5.xlarge for endpoint usage' is 0",
        None,
    ],
)
def test_other_failures_are_failed(reason: str | None) -> None:
    fc = classify.classify_failure(reason)
    assert fc.kind == "failed" and fc.retry_after_seconds is None and fc.reason


def test_capacity_backoff_doubles_from_15_minutes_and_caps_at_6_hours() -> None:
    assert [classify.capacity_backoff_seconds(a) for a in range(7)] == [
        900,
        1800,
        3600,
        7200,
        14400,
        21600,
        21600,
    ]
    assert classify.capacity_backoff_seconds(10_000) == 21600


def test_observe_reports_a_capacity_failure_and_provision_retries_it() -> None:
    cloud, d, record, plan = _install()
    endpoint = cloud.endpoints[plan.physical_names["endpointName"]]
    endpoint["EndpointStatus"] = "Failed"
    endpoint["FailureReason"] = "Unable to provision requested ML compute capacity."
    observed = d.observe(record)
    assert observed.phase == "failed" and observed.failure_kind == "waiting_for_capacity"
    assert observed.reason and observed.reason.startswith("waiting_for_capacity: ")
    assert d.probe(record).health == "unhealthy"
    cloud.calls.clear()
    replan = d.plan(H.spec(), observed, H.location)
    assert [s.params["operation"] for s in replan.steps] == ["create_endpoint"]
    result = d.provision(replan)
    name = plan.physical_names["endpointName"]
    assert result.created == [name]
    # Delete, wait until not found, then create (a Failed endpoint cannot update).
    ops = [(op, n) for op, n in cloud.calls if n == name]
    assert ops == [("delete", name), ("register", name), ("create", name)]
    assert d.observe(record).phase == "ready"


T0 = datetime(2026, 12, 1, 4, 21, tzinfo=UTC)


def _creating(minutes: int, **cloud_kw: Any) -> tuple[SageMakerFakeCloud, Any, Any, Any]:
    """An endpoint ``Creating`` since T0, observed ``minutes`` later."""
    cloud = H.new_cloud()
    cloud.endpoint_ready_after_describes = 10_000
    cloud.endpoint_creation_time = T0
    for key, value in cloud_kw.items():
        setattr(cloud, key, value)
    cloud_, d, record, plan = _install(cloud)
    d._clock = lambda: T0 + timedelta(minutes=minutes)
    return cloud_, d, record, plan


def test_launch_state_is_pure() -> None:
    ls = classify.launch_state
    assert ls(age_seconds=3000, deadline_seconds=900, instance_started=True) == "started"
    assert ls(age_seconds=60, deadline_seconds=900, instance_started=False) == "launching"
    assert ls(age_seconds=300, deadline_seconds=900, instance_started=False) == "waiting"
    assert ls(age_seconds=900, deadline_seconds=900, instance_started=False) == "stalled"
    assert ls(age_seconds=9000, deadline_seconds=0, instance_started=False) == "waiting"


def test_a_creating_endpoint_with_no_instance_past_the_deadline_is_a_capacity_stall() -> None:
    _, d, record, _ = _creating(41)
    observed = d.observe(record)
    assert observed.phase == "failed" and observed.failure_kind == "waiting_for_capacity"
    assert observed.capacity_stall is True
    assert observed.reason and observed.reason.startswith(
        "waiting_for_capacity: no GPU capacity for"
    )
    assert "ml.g5" in observed.reason or "ml." in observed.reason
    assert "after 41 min" in observed.reason


def test_a_slow_instance_pool_fallback_is_not_cut_short() -> None:
    # dev17: an InstancePools create showed its first log stream 34 min in.
    _, d, record, _ = _creating(35)
    observed = d.observe(record)
    assert observed.phase == "provisioning" and not observed.capacity_stall


def test_a_started_instance_is_never_a_stall_however_late() -> None:
    cloud, d, record, plan = _creating(240)
    cloud.endpoint_log_streams[plan.physical_names["endpointName"]] = ["AllTraffic/i-0abc"]
    observed = d.observe(record)
    assert observed.phase == "provisioning" and not observed.capacity_stall
    assert observed.reason is None


def test_a_running_instance_count_is_never_a_stall() -> None:
    cloud, d, record, plan = _creating(240)
    cloud.endpoints[plan.physical_names["endpointName"]]["current"] = 1
    assert d.observe(record).phase == "provisioning"


def test_an_unreadable_log_group_is_not_a_stall() -> None:
    _, d, record, _ = _creating(
        240, logs_error=_client_error("AccessDeniedException", "not allowed")
    )
    observed = d.observe(record)
    assert observed.phase == "provisioning" and not observed.capacity_stall


def test_a_creating_endpoint_early_says_it_waits_for_a_machine() -> None:
    cloud, d, record, _ = _creating(5)
    observed = d.observe(record)
    assert observed.phase == "provisioning" and not observed.capacity_stall
    assert observed.reason and observed.reason.startswith(
        "waiting for a machine since 2026-12-01 04:21 UTC, trying ml."
    )
    # Under two minutes nothing is said, and CloudWatch is not asked.
    d._clock = lambda: T0 + timedelta(minutes=1)
    cloud.api_calls.clear()
    assert d.observe(record).reason is None
    assert ("logs", "describe_log_streams") not in cloud.api_calls


def test_the_launch_deadline_is_a_profile_setting() -> None:
    _, d, record, _ = _creating(41)
    longer = record.model_copy(
        update={"config": {**record.config, "capacity_launch_deadline_seconds": 3600}}
    )
    assert d.observe(longer).phase == "provisioning"
    off = record.model_copy(
        update={"config": {**record.config, "capacity_launch_deadline_seconds": 0}}
    )
    assert d.observe(off).phase == "provisioning"


@pytest.mark.parametrize(
    ("status", "phase"),
    [
        ("Creating", "provisioning"),
        ("Updating", "updating"),
        ("RollingBack", "updating"),
        ("Deleting", "deleting"),
        ("InService", "ready"),
        ("Failed", "failed"),
        ("UpdateRollbackFailed", "failed"),
        (None, "absent"),
    ],
)
def test_status_phases(status: str | None, phase: str) -> None:
    assert classify.phase_for_status(status) == phase


# ---------------------------------------------------------------------------
# Upgrade
# ---------------------------------------------------------------------------


def test_upgrade_applied_keeps_scaling_and_defers_the_old_model_and_config() -> None:
    cloud, d, record, plan = _install()
    cloud.update_mode = "pending"
    started = d.upgrade(record, H.spec("1.1.0"))
    assert started.state == "pending" and not started.succeeded
    update = next(s for s in started.plan.steps if s.params["operation"] == "update_endpoint")
    assert update.params["request"]["RetainAllVariantProperties"] is True
    assert not [s for s in started.plan.steps if s.action == "delete"]
    endpoint = cloud.endpoints[plan.physical_names["endpointName"]]
    assert d.upgrade_outcome(record, H.spec("1.1.0")).state == "pending"
    endpoint["EndpointConfigName"], endpoint["EndpointStatus"] = endpoint["pending"], "InService"
    done = d.upgrade_outcome(record, H.spec("1.1.0"))
    assert done.state == "applied" and done.succeeded and not done.previous_version_preserved
    assert {r.physical_id for r in done.deferred_cleanup} == {
        plan.physical_names["modelName"],
        plan.physical_names["endpointConfigName"],
    }
    assert len(cloud.targets) == 1 and len(cloud.alarms) == 2


def test_upgrade_rolled_back_reports_upgrade_rolled_back_and_restores_scaling() -> None:
    cloud, d, record, plan = _install(config={**SM_CONFIG, "instance_types": ["ml.g5.xlarge"]})
    cloud.update_mode = "rollback"
    new_config = {**SM_CONFIG, "instance_types": ["ml.g6.xlarge"]}
    started = d.upgrade(record, H.spec("1.1.0", config=new_config))
    assert started.state == "pending"
    update = next(s for s in started.plan.steps if s.params["operation"] == "update_endpoint")
    assert update.params["request"]["RetainAllVariantProperties"] is False
    # Scaling was removed before UpdateEndpoint (the fake, like AWS, refuses otherwise).
    assert [s.action for s in started.plan.steps].count("delete") == 3
    assert not cloud.targets and not cloud.alarms
    outcome = d.upgrade_outcome(record, H.spec("1.1.0", config=new_config))
    assert outcome.state == "rolled_back" and outcome.error_code == "UPGRADE_ROLLED_BACK"
    assert outcome.previous_version_preserved and not outcome.succeeded
    new_names = started.plan.physical_names
    assert {r.physical_id for r in outcome.deferred_cleanup} == {
        new_names["modelName"],
        new_names["endpointConfigName"],
    }
    assert len(cloud.targets) == 1 and len(cloud.alarms) == 2  # restored
    assert d.observe(record).versions == ["1.0.0"]
    assert ("autoscaling_target", plan.physical_names["scalableTargetName"]) in cloud.registry


def test_an_instance_type_change_without_teardown_would_be_refused() -> None:
    cloud, d, record, _ = _install()
    new = H.spec("1.1.0", config={**SM_CONFIG, "instance_types": ["ml.g6.xlarge"]})
    built = d._build(new, H.location)
    for step in built.steps[:2]:
        d._run_step(record.deployment_id, step)
    with pytest.raises(ClientError, match="deregistered as scalable targets"):
        cloud.clients().sagemaker.update_endpoint(
            EndpointName=record.physical_names["endpointName"],
            EndpointConfigName=built.names.endpoint_config,
            RetainAllVariantProperties=False,
        )


def test_upgrade_failed_during_update_is_a_rollback() -> None:
    cloud, d, record, _ = _install()
    cloud.update_mode = "rollback_failed"
    d.upgrade(record, H.spec("1.1.0"))
    outcome = d.upgrade_outcome(record, H.spec("1.1.0"))
    assert outcome.state == "failed" and outcome.error_code == "UPGRADE_ROLLED_BACK"
    assert outcome.previous_version_preserved


def test_an_upgrade_that_cannot_create_leaves_no_new_row() -> None:
    cloud, d, record, _ = _install()
    rows = set(cloud.registry)
    cloud.fail_all_creates = True
    result = d.upgrade(record, H.spec("1.1.0"))
    assert result.state == "failed" and result.previous_version_preserved
    assert set(cloud.registry) == rows
    assert d.observe(record).versions == ["1.0.0"]


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "message", "expected"),
    [
        ("ValidationException", 'Could not find endpoint "arn:aws:sagemaker:x".', True),
        ("ValidationException", "Could not find model", True),
        ("ResourceNotFound", "gone", True),
        ("ObjectNotFoundException", "No scalable target registered", True),
        ("ValidationException", "No scalable target found for service namespace", True),
        ("NoSuchKey", "The specified key does not exist.", True),
        ("ValidationException", "Cannot update in-progress endpoint", False),
        ("ThrottlingException", "Rate exceeded", False),
    ],
)
def test_not_found_shapes(code: str, message: str, expected: bool) -> None:
    assert is_not_found(_client_error(code, message)) is expected


def test_cleanup_order_matches_the_sweeper() -> None:
    from shared_utilities.runtime_registry import deletion_order_for

    ranks = [deletion_order_for(t) for t in CLEANUP_ORDER]
    assert ranks == sorted(ranks) and len(set(ranks)) == len(ranks)
    assert SageMakerCleanup.resource_types == CLEANUP_ORDER


def test_cleanup_of_missing_resources_is_success() -> None:
    cloud = H.new_cloud()
    cleanup = SageMakerCleanup(cloud.clients(), sleep=cloud.sleep)
    for rtype, pid, extra in [
        ("cloudwatch_alarm", "ml-dev-model-x-wakealarm", {}),
        ("autoscaling_target", "ml-dev-model-x-scaling", target_extra("ml-dev-model-x")),
        ("sagemaker_endpoint", "ml-dev-model-x", {}),
        ("sagemaker_endpoint_config", "ml-dev-model-x-c1", {}),
        ("sagemaker_model", "ml-dev-model-x-m1", {}),
    ]:
        row = RegistryRow(resource_type=rtype, physical_id=pid, parent_entity_id="d", extra=extra)
        cleanup.delete(row)
        assert cleanup.exists(row) is False


def test_a_target_row_without_extra_is_refused() -> None:
    cleanup = SageMakerCleanup(H.new_cloud().clients())
    row = RegistryRow(resource_type="autoscaling_target", physical_id="x", parent_entity_id="d")
    with pytest.raises(ValueError, match="missing extra"):
        cleanup.delete(row)


def test_delete_of_a_deployment_without_recorded_names_is_a_no_op() -> None:
    """A build that failed before the names were written: nothing was ever created."""
    cloud, d, record, _ = _install()
    cloud.calls.clear()
    result = d.delete(record.model_copy(update={"physical_names": {}}))
    assert result.deleted == [] and result.remaining_registry_rows == []
    assert cloud.calls == []


def test_delete_waits_for_the_endpoint_to_be_gone() -> None:
    cloud, d, record, _ = _install()
    cloud.delete_lingers_describes = 3
    result = d.delete(record)
    assert not result.remaining_registry_rows
    assert [op for op, _ in cloud.calls].count("sleep") == 3
    assert cloud.clock_seconds == 45


def test_in_flight_idle_reads_the_backlog_metric() -> None:
    cloud, d, record, plan = _install()
    cloud.async_backlog = 0
    assert d.in_flight_idle(record) is True
    cloud.async_backlog = 2
    assert d.in_flight_idle(record) is False
    cloud.async_backlog = None  # scaled to zero: the metric publishes no datapoint
    assert d.in_flight_idle(record) is True
    cloud.backlog_unreadable = True  # unknown is not idle
    assert d.in_flight_idle(record) is False


def test_in_flight_idle_for_a_failed_or_missing_endpoint() -> None:
    cloud, d, record, plan = _install()
    cloud.async_backlog = 5
    cloud.endpoints[plan.physical_names["endpointName"]]["EndpointStatus"] = "Failed"
    assert d.in_flight_idle(record) is True
    del cloud.endpoints[plan.physical_names["endpointName"]]
    assert d.in_flight_idle(record) is True


def test_delete_treats_an_endpoint_deleted_by_hand_as_gone() -> None:
    """The endpoint was deleted outside the platform: the rest is removed, nothing is pending."""
    cloud, d, record, plan = _install()
    del cloud.endpoints[plan.physical_names["endpointName"]]
    result = d.delete(record)
    assert result.remaining_registry_rows == []
    assert plan.physical_names["endpointConfigName"] not in cloud.configs


def test_delete_removes_a_failed_endpoint_and_its_config() -> None:
    cloud, d, record, plan = _install()
    cloud.endpoints[plan.physical_names["endpointName"]]["EndpointStatus"] = "Failed"
    result = d.delete(record)
    assert result.remaining_registry_rows == []
    assert plan.physical_names["endpointName"] not in cloud.endpoints
    assert plan.physical_names["endpointConfigName"] not in cloud.configs


def test_delete_waits_out_an_in_progress_update_then_deletes() -> None:
    """Found live in a gate run: an async endpoint scaling in is ``Updating``, and
    DeleteEndpoint is rejected "Cannot update in-progress endpoint" until it settles."""
    cloud, d, record, plan = _install()
    cloud.busy_for_describes = 2
    result = d.delete(record)
    assert not result.remaining_registry_rows
    assert plan.physical_names["endpointName"] not in cloud.endpoints
    assert [op for op, _ in cloud.calls].count("sleep") == 2


def test_an_endpoint_that_stays_in_progress_keeps_its_rows() -> None:
    cloud, d, record, plan = _install()
    cloud.busy_for_describes = 10_000
    d._delete_timeout = 60  # type: ignore[attr-defined]
    d._cache.pop("cleanup", None)  # type: ignore[attr-defined]
    result = d.delete(record)
    remaining = {r.physical_id for r in result.remaining_registry_rows}
    assert plan.physical_names["endpointName"] in remaining
    assert plan.physical_names["endpointConfigName"] in cloud.configs


def test_a_creating_endpoint_never_outlasts_the_deploy_worker() -> None:
    """Found live on dev: an uninstall reached an endpoint still ``Creating`` (retrying
    for GPU capacity), waited the old 900 s default inside the five-minute deploy worker
    and died holding the Model lock. The default bounds the whole delete, settle wait
    and gone wait together, to well under the worker's time."""
    cloud, d, record, plan = _install()
    cloud.busy_for_describes = 10_000
    d._cache.pop("cleanup", None)  # type: ignore[attr-defined]
    start = cloud.clock_seconds
    result = d.delete(record)
    assert plan.physical_names["endpointName"] in {
        r.physical_id for r in result.remaining_registry_rows
    }
    assert cloud.clock_seconds - start <= 120


def test_the_gone_wait_shares_the_settle_wait_bound() -> None:
    cloud, d, record, plan = _install()
    cloud.busy_for_describes = 4  # settles after a minute of 15 s polls
    cloud.delete_lingers_describes = 10_000
    d._delete_timeout = 90  # type: ignore[attr-defined]
    d._cache.pop("cleanup", None)  # type: ignore[attr-defined]
    start = cloud.clock_seconds
    d.delete(record)
    assert cloud.clock_seconds - start <= 90


def test_a_stuck_endpoint_keeps_its_rows_and_everything_downstream() -> None:
    cloud, d, record, plan = _install()
    cloud.delete_lingers_describes = 10_000
    d._delete_timeout = 60  # type: ignore[attr-defined]
    d._cache.pop("cleanup", None)  # type: ignore[attr-defined]
    result = d.delete(record)
    remaining = {r.physical_id for r in result.remaining_registry_rows}
    assert remaining == {
        plan.physical_names["endpointName"],
        plan.physical_names["endpointConfigName"],
        plan.physical_names["modelName"],
    }
    assert plan.physical_names["endpointConfigName"] in cloud.configs  # not deleted under it
    with pytest.raises(CleanupTimeout):
        SageMakerCleanup(
            cloud.clients(), sleep=cloud.sleep, endpoint_wait_seconds=0
        ).wait_endpoint_gone(plan.physical_names["endpointName"])


def test_delete_also_removes_the_config_the_endpoint_actually_uses() -> None:
    cloud, d, record, plan = _install()
    d.upgrade(record, H.spec("1.1.0"))  # update_mode apply: the endpoint now serves 1.1.0
    assert d.observe(record).versions == []  # the record still names 1.0.0
    result = d.delete(record)
    assert not result.remaining_registry_rows
    assert not cloud.models and not cloud.configs and not cloud.endpoints
    assert not cloud.registry


# ---------------------------------------------------------------------------
# Invocation
# ---------------------------------------------------------------------------

REQ = InvocationRequest(
    input_location="s3://ml-dev-pipeline-data/audio-models/moss-transcribe-diarize-0-9b/async-input/a.json",
    output_prefix="s3://ml-dev-pipeline-data/audio-models/moss-transcribe-diarize-0-9b/async-output/job-1",
)


def test_submit_accepted_carries_the_output_and_failure_locations() -> None:
    cloud, d, record, _ = _install()
    result = d.invocation.submit(record, REQ, "key-1")
    assert result.outcome == "accepted" and result.handle is not None
    token = decode_token(result.handle.token)
    assert token is not None
    base = "s3://ml-dev-pipeline-data/audio-models/moss-transcribe-diarize-0-9b"
    assert token["o"] == f"{base}/async-output/job-1/key-1.out"
    assert token["f"] == f"{base}/async-failure/job-1/key-1.out"
    assert d.invocation.check(result.handle).state == "succeeded"
    assert d.invocation.fetch(result.handle).output_location == token["o"]
    invokes = [m for _, m in cloud.api_calls if m == "invoke_endpoint_async"]
    replay = d.invocation.submit(record, REQ, "key-1")
    assert replay.handle == result.handle
    assert [m for _, m in cloud.api_calls if m == "invoke_endpoint_async"] == invokes


def test_submit_outcomes_by_error_shape() -> None:
    cloud, d, record, _ = _install()
    inv = d.invocation
    cloud.invoke_error = _client_error("ValidationError", "Endpoint x not found", 400)
    assert inv.submit(record, REQ, "k-400").outcome == "not_accepted"
    cloud.invoke_error = _client_error("ModelNotReadyException", "not ready", 429)
    assert inv.submit(record, REQ, "k-429").outcome == "not_accepted"
    cloud.invoke_error = _client_error("InternalFailure", "boom", 500)
    five = inv.submit(record, REQ, "k-500")
    assert five.outcome == "ambiguous" and five.handle is not None
    cloud.invoke_error = ReadTimeoutError(endpoint_url="https://x")  # type: ignore[assignment]
    timeout = inv.submit(record, REQ, "k-timeout")
    assert timeout.outcome == "ambiguous" and timeout.handle is not None
    assert inv.check(timeout.handle).state == "pending"
    cloud.invoke_error = EndpointConnectionError(endpoint_url="https://x")  # type: ignore[assignment]
    never = inv.submit(record, REQ, "k-conn")
    assert never.outcome == "not_accepted" and never.handle is None


def test_check_failed_and_fetch_inline_outside_the_requested_prefix() -> None:
    cloud, d, record, _ = _install()
    cloud.invocation_mode = "fail"
    failed = d.invocation.submit(record, REQ, "k-fail")
    assert d.invocation.check(failed.handle).state == "failed"  # type: ignore[arg-type]
    cloud.invocation_mode = "succeed"
    other = InvocationRequest(input_location="s3://in/x.json", output_prefix="s3://elsewhere/p")
    result = d.invocation.submit(record, other, "k-other")
    out = d.invocation.fetch(result.handle)  # type: ignore[arg-type]
    assert out.output_location is None and out.inline is not None
    assert out.inline["body"] == {"inferenceId": "k-other"}
    assert out.inline["outputLocation"].endswith("/async-output/k-other.out")


def test_long_keys_become_a_stable_inference_id() -> None:
    long_key = "x" * 200
    assert inference_id_for(long_key) == inference_id_for(long_key)
    assert len(inference_id_for(long_key)) <= 64 and inference_id_for("ok-1") == "ok-1"
    assert inference_id_for("has space") != "has space"


def test_the_production_gate_never_refuses_by_itself() -> None:
    gate = TableRoutingGate()
    _, _, record, _ = _install()
    gate.stop(record)
    assert gate.is_stopped(record) is False


# ---------------------------------------------------------------------------
# Quota / cost / latency
# ---------------------------------------------------------------------------


def test_quota_is_unknown_without_a_usage_metric_or_when_unreadable() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)
    plan = d.plan(H.spec(), ABSENT, H.location)
    cloud.quota_has_usage_metric = False
    (check,) = d.quota_cost.preflight(H.location, plan).quota_checks
    assert check.available is None and check.ok is None
    cloud.quota_has_usage_metric, cloud.quota_unreadable = True, True
    (check,) = d.quota_cost.preflight(H.location, plan).quota_checks
    assert check.ok is None
    cloud.quota_unreadable, cloud.quota_usage = False, 10.0
    (check,) = d.quota_cost.preflight(H.location, plan).quota_checks
    assert check.available == 0 and check.ok is False and check.required == 1


def test_every_quota_page_is_requested_at_the_api_maximum_of_100() -> None:
    class Quotas:
        def __init__(self) -> None:
            self.max_results: list[int | None] = []

        def list_service_quotas(self, **kw: Any) -> dict[str, Any]:
            assert kw["ServiceCode"] == "sagemaker"
            self.max_results.append(kw.get("MaxResults"))
            i = int(kw.get("NextToken") or 0)
            return {
                "Quotas": [{"QuotaName": f"q{i}"}],
                **({"NextToken": str(i + 1)} if i < 2 else {}),
            }

    quotas = Quotas()
    clients = SageMakerClients("eu-west-1", overrides={"service_quotas": quotas})
    adapter = SageMakerQuotaCost(clients)
    plan = _driver(H.new_cloud()).plan(H.spec(), ABSENT, H.location)
    adapter.preflight(H.location, plan)
    assert quotas.max_results == [100, 100, 100]  # preflight: first page and every NextToken page
    quotas.max_results.clear()
    adapter.endpoint_quota_report(["ml.g5.xlarge"])
    assert quotas.max_results == [100, 100, 100]  # the satellite preview report


def test_cost_is_priced_from_the_price_list_or_unpriced() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)
    plan = d.plan(H.spec(), ABSENT, H.location)
    assert d.quota_cost.preflight(H.location, plan).cost == "unpriced"
    cloud.prices[("eu-west-1", "ml.g5.xlarge")] = 1.623
    cost = d.quota_cost.preflight(H.location, plan).cost
    assert cost != "unpriced" and cost.runtime_per_hour == pytest.approx(1.623)  # type: ignore[union-attr]
    assert cost.fixed_per_month == 0.0  # type: ignore[union-attr] — scale to zero


def test_hourly_price_ignores_non_hosting_products() -> None:
    training = {
        "product": {"attributes": {"usagetype": "EU-Train:ml.g5.xlarge"}},
        "terms": {"OnDemand": {"t": {"priceDimensions": {"d": {"pricePerUnit": {"USD": "9.9"}}}}}},
    }
    assert hourly_price([json.dumps(training)]) is None


def test_latency_is_unknown_unless_every_component_is_measured() -> None:
    cloud = H.new_cloud()
    partial = LatencyEstimate(warm_p50_ms=100, warm_p95_ms=200)
    full = LatencyEstimate(
        warm_p50_ms=100,
        warm_p95_ms=200,
        cold_start_p50_ms=60_000,
        cold_start_p95_ms=90_000,
        transfer_p50_ms=50,
        transfer_p95_ms=80,
    )
    for measured, expected in ((None, "unknown"), (partial, "unknown"), (full, full)):
        d = SageMakerAsyncDriver(
            H.settings,
            clients=cloud.clients(),
            registry=cloud.resource_registry,
            driver_registry=H.registry,
            measured_latency=measured,
        )
        plan = d.plan(H.spec(), ABSENT, H.location)
        assert d.quota_cost.preflight(H.location, plan).latency == expected


# ---------------------------------------------------------------------------
# Validate
# ---------------------------------------------------------------------------


def test_validate_refuses_without_side_effects() -> None:
    cloud = H.new_cloud()
    d = _driver(cloud)
    assert d.validate(H.config, H.location, "package", H.image_key).driver == "sagemaker-async"
    with pytest.raises(CapabilityRefusedError):
        d.validate(H.capability_refused_config(), H.location, "package", H.image_key)
    graviton = {**H.config, "instance_types": ["ml.c7g.xlarge"]}
    with pytest.raises(DriverError) as exc:
        d.validate(graviton, H.location, "package", H.image_key)
    assert exc.value.code is ErrorCode.IMAGE_CONTRACT_MISMATCH
    with pytest.raises(DriverError) as exc:
        d.validate({**H.config, "unknown": 1}, H.location, "package", H.image_key)
    assert exc.value.code is ErrorCode.DRIVER_CONFIG_INVALID
    prod = H.location.model_copy(update={"environment": "prod"})
    # Accepted at a gate review: prod validates; as an experimental entry it would not.
    assert d.validate(H.config, prod, "package", H.image_key).driver == "sagemaker-async"
    experimental = SageMakerAsyncDriver(
        H.settings,
        clients=cloud.clients(),
        driver_registry=as_experimental(H.registry),
        experimental_drivers=("sagemaker-async",),
    )
    with pytest.raises(DriverError) as exc:
        experimental.validate(H.config, prod, "package", H.image_key)
    assert exc.value.code is ErrorCode.DRIVER_NOT_ACCEPTED
    disabled = SageMakerAsyncDriver(
        H.settings,
        clients=cloud.clients(),
        driver_registry=H.registry,
        experimental_drivers=("sagemaker-async",),
        enabled_drivers=("lambda-container",),
    )
    with pytest.raises(DriverError) as exc:
        disabled.validate(H.config, H.location, "package", H.image_key)
    assert exc.value.code is ErrorCode.DRIVER_NOT_ACCEPTED
    assert cloud.mutations == 0 and not cloud.api_calls


@pytest.mark.parametrize(
    ("instance_type", "accelerator", "graviton"),
    [
        ("ml.g5.xlarge", "nvidia-gpu", False),
        ("ml.g6e.xlarge", "nvidia-gpu", False),
        ("ml.p4d.24xlarge", "nvidia-gpu", False),
        ("ml.g4ad.xlarge", "amd-gpu", False),
        ("ml.inf2.xlarge", "aws-inferentia", False),
        ("ml.trn1.2xlarge", "aws-trainium", False),
        ("ml.m5.xlarge", "none", False),
        ("ml.c6gn.xlarge", "none", True),
        ("ml.m6gd.large", "none", True),
        ("ml.zz9.large", "unknown", False),
    ],
)
def test_instance_families(instance_type: str, accelerator: str, graviton: bool) -> None:
    assert accelerator_for(instance_type) == accelerator
    assert is_graviton(instance_type) is graviton


def test_a_plan_for_another_location_is_refused() -> None:
    d = _driver(H.new_cloud())
    other = H.location.model_copy(update={"region": "us-east-1"})
    with pytest.raises(DriverError) as exc:
        d.plan(H.spec(), ABSENT, other)
    assert exc.value.code is ErrorCode.DRIVER_NOT_ACCEPTED


# ---------------------------------------------------------------------------
# Drain and descriptor
# ---------------------------------------------------------------------------


def test_drain_makes_no_platform_call_and_returns_the_in_flight_bound() -> None:
    cloud, d, record, _ = _install()
    api_before = list(cloud.api_calls)
    result = d.drain(record)
    assert cloud.api_calls == api_before
    assert result.waited_seconds == 60 and result.in_flight_bound_seconds == 3600
    assert result.drain_bound_seconds == 3660


def test_descriptor_matches_section_7_2() -> None:
    _, d, record, plan = _install()
    desc = d.build_descriptor(record, d.observe(record))
    assert desc.mode == "async" and desc.endpoint_name == plan.physical_names["endpointName"]
    assert desc.io == {
        "bucket": "ml-dev-pipeline-data",
        "inputPrefix": "audio-models/moss-transcribe-diarize-0-9b/async-input",
        "outputPrefix": "audio-models/moss-transcribe-diarize-0-9b/async-output",
        "failurePrefix": "audio-models/moss-transcribe-diarize-0-9b/async-failure",
    }
    assert desc.billing == {
        "basis": "instance_hour",
        "instanceType": "ml.g5.xlarge",
        "region": "eu-west-1",
        "accountId": "123456789012",
    }
    assert desc.invocation_timeout_seconds == 3600 and desc.function_alias_arn is None


def test_descriptor_lists_every_pool_type_in_order_and_keeps_the_first_as_instance_type() -> None:
    config = {**SM_CONFIG, "instance_types": ["ml.p5.4xlarge", "ml.p4de.24xlarge"]}
    _, d, record, _ = _install(config=config)
    billing = d.build_descriptor(record, d.observe(record)).billing
    assert billing["instanceType"] == "ml.p5.4xlarge"
    assert billing["instanceTypes"] == "ml.p5.4xlarge,ml.p4de.24xlarge"


# ---------------------------------------------------------------------------
# Settings and clients
# ---------------------------------------------------------------------------


def test_settings_from_the_worker_environment() -> None:
    env = {
        "MODELCTL_EXEC_ROLE_ARN": "arn:aws:iam::123456789012:role/ml-dev-modelctl-sagemaker-async-exec",
        "MODEL_SUBNET_IDS": "subnet-a,subnet-b",
        "MODEL_SECURITY_GROUP_ID": "sg-1",
        "MODELCTL_ASYNC_SUCCESS_TOPIC_ARN": "arn:aws:sns:eu-west-1:123456789012:s",
        "MODELCTL_ASYNC_FAILURE_TOPIC_ARN": "arn:aws:sns:eu-west-1:123456789012:f",
        "RESOURCE_PREFIX": "ml",
        "ENVIRONMENT": "dev",
        "AWS_REGION": "eu-west-1",
        "MODELCTL_IO_BUCKET": "ml-dev-pipeline-data",
        "MODELCTL_KMS_KEY_ARN": "arn:aws:kms:eu-west-1:123456789012:key/k",
    }
    s = SageMakerAsyncSettings.from_env(env)
    assert s.subnet_ids == ("subnet-a", "subnet-b") and s.account_id == "123456789012"
    assert s.deployment_tag == "ml-dev"
    with pytest.raises(DriverError, match="MODELCTL_IO_BUCKET"):
        SageMakerAsyncSettings.from_env({k: v for k, v in env.items() if k != "MODELCTL_IO_BUCKET"})


def test_clients_are_lazy_and_runtime_does_not_retry() -> None:
    built: list[tuple[str, str, Any]] = []

    def factory(service: str, region: str, config: Any) -> object:
        built.append((service, region, config))
        return object()

    clients = SageMakerClients("eu-west-1", factory=factory)
    assert not built
    _ = clients.runtime, clients.pricing, clients.sagemaker
    assert [(s, r) for s, r, _ in built] == [
        ("sagemaker-runtime", "eu-west-1"),
        ("pricing", "us-east-1"),
        ("sagemaker", "eu-west-1"),
    ]
    assert built[0][2].retries["max_attempts"] == 1
    with pytest.raises(ValueError):
        SageMakerClients("eu-west-1", overrides={"lambda": object()})


def test_upgrade_that_changes_only_scaling_config_converges_the_alarms() -> None:
    """Gate-run regression: 1.0.0 -> 1.0.1 changed only scale_in_idle_minutes; the idle
    alarm kept the old evaluation window because present alarms were skipped."""
    cloud, d, record, _plan = _install()
    idle = next(n for n in cloud.alarms if n.endswith("-idlealarm"))
    before = cloud.alarms[idle]["EvaluationPeriods"]
    cloud.update_mode = "pending"
    target = H.spec("1.1.0", config={**SM_CONFIG, "scale_in_idle_minutes": 10})
    d.upgrade(record, target)
    endpoint = cloud.endpoints[record.physical_names["endpointName"]]
    endpoint["EndpointConfigName"], endpoint["EndpointStatus"] = endpoint["pending"], "InService"
    assert d.upgrade_outcome(record, target).state == "applied"
    after = cloud.alarms[idle]
    assert after["EvaluationPeriods"] == 10 != before
    assert after["AlarmActions"], "the re-put alarm still points at its scaling policy"


def test_an_inference_ami_version_reaches_the_variant() -> None:
    """vllm-async: the vLLM DLC needs CUDA 13, which ml.g5's default host image lacks."""
    config = {**SM_CONFIG, "inference_ami_version": "al2023-ami-sagemaker-inference-gpu-4-1"}
    plan = _driver(H.new_cloud()).plan(H.spec(config=config), ABSENT, H.location)
    (variant,) = _step(plan, "create_endpoint_config").params["request"]["ProductionVariants"]
    assert variant["InferenceAmiVersion"] == "al2023-ami-sagemaker-inference-gpu-4-1"
    default = _driver(H.new_cloud()).plan(H.spec(), ABSENT, H.location)
    (variant,) = _step(default, "create_endpoint_config").params["request"]["ProductionVariants"]
    assert "InferenceAmiVersion" not in variant


def test_an_unknown_inference_ami_version_is_refused() -> None:
    config = {**SM_CONFIG, "inference_ami_version": "my-own-ami"}
    with pytest.raises(DriverError) as exc:
        _driver(H.new_cloud()).plan(H.spec(config=config), ABSENT, H.location)
    assert exc.value.code is ErrorCode.DRIVER_CONFIG_INVALID


def test_the_schema_s_ami_versions_are_ones_sagemaker_knows() -> None:
    import json

    import botocore.session

    from tests.models.runtime.paths import REPO_ROOT

    schema = json.loads(
        (REPO_ROOT / "extensions/model-runtime-drivers/sagemaker-async/1.schema.json").read_text()
    )
    model = botocore.session.get_session().get_service_model("sagemaker")
    known = set(model.shape_for("ProductionVariantInferenceAmiVersion").enum)
    assert set(schema["properties"]["inference_ami_version"]["enum"]) <= known


# ---------------------------------------------------------------------------
# Pools and endpoint quota headroom
# ---------------------------------------------------------------------------


def _foreign_endpoint(cloud: SageMakerFakeCloud, instance_type: str, count: int = 1) -> None:
    """An endpoint of someone else's holding ``count`` instances of ``instance_type``."""
    cloud.configs["other-config"] = {
        "ProductionVariants": [{"VariantName": "AllTraffic", "InstanceType": instance_type}]
    }
    cloud.endpoints["other-endpoint"] = {
        "EndpointName": "other-endpoint",
        "EndpointArn": cloud.arn("endpoint", "other-endpoint"),
        "EndpointConfigName": "other-config",
        "EndpointStatus": "InService",
        "desired": count,
        "current": count,
    }


def _created_variant(cloud: SageMakerFakeCloud) -> dict[str, Any]:
    (config,) = [c for n, c in cloud.configs.items() if n != "other-config"]
    return config["ProductionVariants"][0]


POOL = {**SM_CONFIG, "instance_types": ["ml.g5.xlarge", "ml.g6.xlarge"]}


def test_a_pool_type_without_quota_headroom_is_dropped_at_create_time() -> None:
    cloud = H.new_cloud()
    cloud.quota_by_type = {"ml.g5.xlarge": 1}
    _foreign_endpoint(cloud, "ml.g5.xlarge")
    _install(cloud, config=POOL)
    variant = _created_variant(cloud)
    assert variant["InstanceType"] == "ml.g6.xlarge" and "InstancePools" not in variant


def test_the_pool_keeps_its_order_and_stays_a_pool_when_two_types_have_headroom() -> None:
    cloud = H.new_cloud()
    cloud.quota_by_type = {"ml.g6.xlarge": 1}
    _foreign_endpoint(cloud, "ml.g6.xlarge")
    config = {**POOL, "instance_types": ["ml.g5.xlarge", "ml.g6.xlarge", "ml.m5.xlarge"]}
    _install(cloud, config=config)
    assert _created_variant(cloud)["InstancePools"] == [
        {"InstanceType": "ml.g5.xlarge", "Priority": 1},
        {"InstanceType": "ml.m5.xlarge", "Priority": 2},
    ]


def test_a_pool_with_no_headroom_anywhere_is_refused_before_anything_is_created() -> None:
    cloud = H.new_cloud()
    cloud.endpoint_quota = 0
    driver = _driver(cloud)
    plan = driver.plan(H.spec(config=POOL), ABSENT, H.location)
    with pytest.raises(DriverError, match="no instance type in the pool") as err:
        driver.provision(plan)
    assert err.value.code == ErrorCode.QUOTA_EXCEEDED
    assert not [c for n, c in cloud.configs.items()]


def test_an_unreadable_quota_leaves_the_pool_as_planned() -> None:
    cloud = H.new_cloud()
    cloud.quota_unreadable = True
    _install(cloud, config=POOL)
    assert [p["InstanceType"] for p in _created_variant(cloud)["InstancePools"]] == [
        "ml.g5.xlarge",
        "ml.g6.xlarge",
    ]


def test_a_pooled_endpoint_still_starting_counts_against_its_first_pool_type() -> None:
    cloud = H.new_cloud()
    cloud.quota_by_type = {"ml.g5.xlarge": 1}
    _foreign_endpoint(cloud, "ml.g5.xlarge", count=0)
    cloud.configs["other-config"]["ProductionVariants"] = [
        {
            "VariantName": "AllTraffic",
            "InstancePools": [
                {"InstanceType": "ml.g5.xlarge", "Priority": 1},
                {"InstanceType": "ml.g6.xlarge", "Priority": 2},
            ],
        }
    ]
    cloud.endpoints["other-endpoint"].update(EndpointStatus="Creating", desired=1, until_ready=0)
    _install(cloud, config=POOL)
    assert _created_variant(cloud)["InstanceType"] == "ml.g6.xlarge"


def test_descriptor_carries_each_pool_types_hardware_facts() -> None:
    config = {**SM_CONFIG, "instance_types": ["ml.p5.4xlarge", "ml.p4de.24xlarge"]}
    _, d, record, _ = _install(config=config)
    facts = json.loads(d.build_descriptor(record, d.observe(record)).billing["instancePoolFacts"])
    assert facts["ml.p5.4xlarge"]["gpuCount"] == 1
    assert facts["ml.p4de.24xlarge"] == {
        "gpuCount": 8,
        "vramBytes": 80 * 10**9,
        "hostMemoryBytes": 1_152 * 10**9,
    }


def test_a_single_type_descriptor_has_no_pool_facts() -> None:
    _, d, record, _ = _install()
    assert "instancePoolFacts" not in d.build_descriptor(record, d.observe(record)).billing
