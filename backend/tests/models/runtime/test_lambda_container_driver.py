"""``lambda-container`` driver specifics beyond the conformance suite."""

from __future__ import annotations

import pytest

from models.runtime.drivers.base import ImageKey, Location, Observed
from models.runtime.drivers.lambda_container.clients import call_with_retry
from models.runtime.drivers.lambda_container.driver import (
    BUNDLE_DIGEST_ENV,
    BUNDLE_URI_ENV,
    PROVISIONING_DEADLINE_SECONDS,
)
from models.runtime.drivers.lambda_container.names import ALIAS
from models.runtime.errors import DriverError, ErrorCode, NamingError

from .driver_conformance.lambda_container_harness import LambdaContainerHarness
from .lambda_fake_cloud import LambdaFakeCloud, _error

ABSENT = Observed(phase="absent")


@pytest.fixture
def h() -> LambdaContainerHarness:
    return LambdaContainerHarness()


def _install(h: LambdaContainerHarness, cloud: LambdaFakeCloud, version: str = "1.0.0"):
    driver = h.driver(cloud)
    spec = h.spec(version)
    plan = driver.plan(spec, ABSENT, h.location)
    result = driver.provision(plan)
    return driver, spec, h.record(spec, plan), result


def test_the_function_is_an_image_in_the_model_vpc_with_its_own_log_group(h) -> None:
    cloud = h.new_cloud()
    _, spec, record, result = _install(h, cloud)
    req = cloud.requests["create_function"][0]
    assert req["PackageType"] == "Image"
    assert req["Code"] == {"ImageUri": spec.image_uri}
    assert req["Architectures"] == ["arm64"]
    assert req["Role"] == h.settings.execution_role_arn
    assert req["VpcConfig"] == {
        "SubnetIds": ["subnet-0model0a", "subnet-0model0b"],
        "SecurityGroupIds": ["sg-0model"],
    }
    assert (req["MemorySize"], req["Timeout"], req["EphemeralStorage"]) == (
        4096,
        900,
        {"Size": 2048},
    )
    assert req["LoggingConfig"]["LogGroup"] == record.physical_names["logGroupName"]
    assert set(req["Tags"]) == {
        "medialake:deployment",
        "medialake:resource-owner",
        "medialake:location",
    }
    env = req["Environment"]["Variables"]
    assert env["HF_HUB_OFFLINE"] == "1"
    # The identity the serving images report (live check: the stub echoed its default).
    assert (env["AUDIO_MODEL_ID"], env["AUDIO_MODEL_VERSION"]) == (spec.model_id, spec.version)
    assert len(env[BUNDLE_DIGEST_ENV]) == 64 and env[BUNDLE_URI_ENV].endswith("/")
    group = cloud.log_groups[record.physical_names["logGroupName"]]
    assert group["retentionInDays"] == 30 and group["tags"] == req["Tags"]
    fn = cloud.functions[record.physical_names["functionName"]]
    assert fn["aliases"][ALIAS]["FunctionVersion"] == "1"
    assert fn["concurrency"] == 2
    assert result.deferred == [] and result.provisioning_deadline_seconds is None


def test_names_fit_lambda_and_the_registry_namespace(h) -> None:
    long_slug = "a-very-long-display-slug-for-a-runtime-model-that-keeps-going"
    plan = h.driver(h.new_cloud()).plan(h.spec(display_slug=long_slug), ABSENT, h.location)
    function = plan.physical_names["functionName"]
    assert len(function) <= 64 and function.startswith("ml-dev-model-")
    log_group = plan.physical_names["logGroupName"]
    assert len(log_group) <= 64 and log_group.endswith("-logs")
    assert log_group.removesuffix("-logs").rsplit("-", 1)[1] == function.rsplit("-", 1)[1]


def test_a_weightless_package_gets_no_bundle_environment(h) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    spec = h.spec(bundle_uri=None)
    driver.provision(driver.plan(spec, ABSENT, h.location))
    env = cloud.requests["create_function"][0]["Environment"]["Variables"]
    assert BUNDLE_DIGEST_ENV not in env and BUNDLE_URI_ENV not in env


def test_a_pending_function_defers_the_alias_and_sets_a_deadline(h) -> None:
    cloud = h.new_cloud()
    cloud.pending_reads = 10_000  # never Active within the wait
    driver, spec, record, result = _install(h, cloud)
    assert result.deferred == ["publish_version", "set_alias", "put_concurrency"]
    assert result.provisioning_deadline_seconds == PROVISIONING_DEADLINE_SECONDS
    assert driver.observe(record).phase == "provisioning"
    # Lambda finishes; the worker's next pass sees it ready and runs what is left.
    cloud.functions[record.physical_names["functionName"]]["_pending"] = 0
    observed = driver.observe(record)
    assert observed.phase == "ready" and observed.versions == []
    remaining = driver.plan(spec, observed, h.location)
    assert [s.params["operation"] for s in remaining.steps] == [
        "publish_version",
        "set_alias",
        "put_concurrency",
    ]
    driver.provision(remaining)
    assert driver.observe(record).versions == ["1.0.0"]
    assert driver.probe(record).health == "healthy"


def test_every_control_call_retries_a_throttle_with_backoff(h) -> None:
    cloud = h.new_cloud()
    cloud.throttle_next = 3
    _, _, record, _ = _install(h, cloud)
    assert [c for c in cloud.calls if c[0] == "sleep"][:3] == [
        ("sleep", "1"),
        ("sleep", "2"),
        ("sleep", "4"),
    ]
    assert record.physical_names["functionName"] in cloud.functions


def test_a_throttle_that_outlasts_the_retries_is_raised() -> None:
    sleeps: list[int] = []

    def always_throttled(**_kw):
        raise _error("TooManyRequestsException", "Rate exceeded", 429)

    with pytest.raises(Exception, match="Rate exceeded"):
        call_with_retry(always_throttled, sleep=sleeps.append)
    assert sleeps == [1, 2, 4, 8, 16]


def test_a_name_held_by_another_owner_is_never_adopted(h) -> None:
    cloud = h.new_cloud()
    _, _, record, _ = _install(h, cloud)
    cloud.functions[record.physical_names["functionName"]]["tags"] = {"owner": "someone-else"}
    driver = h.driver(cloud)
    plan = driver.plan(h.spec(), ABSENT, h.location)
    with pytest.raises(NamingError) as exc:
        driver.provision(plan)
    assert exc.value.code is ErrorCode.NAME_CONFLICT


def test_upgrade_moves_live_only_after_the_new_version_is_published(h) -> None:
    cloud = h.new_cloud()
    driver, _, record, _ = _install(h, cloud)
    result = driver.upgrade(record, h.spec("1.1.0"))
    assert result.state == "applied" and result.succeeded
    fn = cloud.functions[record.physical_names["functionName"]]
    assert fn["image"] == h.spec("1.1.0").image_uri
    assert fn["aliases"][ALIAS]["FunctionVersion"] == "2"
    assert driver.observe(record).versions == ["1.1.0"]
    order = [
        m
        for _, m in cloud.api_calls
        if m in ("update_function_code", "publish_version", "update_alias")
    ]
    assert order[-3:] == ["update_function_code", "publish_version", "update_alias"]
    # A repeat (the worker resuming) is applied without another write.
    m0 = cloud.mutations
    assert driver.upgrade(record, h.spec("1.1.0")).state == "applied"
    assert cloud.mutations == m0


def test_an_upgrade_still_applying_is_pending_and_resumes(h) -> None:
    cloud = h.new_cloud()
    driver, _, record, _ = _install(h, cloud)
    cloud.update_reads = 10_000
    assert driver.upgrade(record, h.spec("1.1.0")).state == "pending"
    assert driver.observe(record).versions == ["1.0.0"]  # live never moved
    cloud.update_reads = 0
    cloud.functions[record.physical_names["functionName"]]["_updating"] = 0
    assert driver.upgrade(record, h.spec("1.1.0")).state == "applied"
    assert driver.observe(record).versions == ["1.1.0"]


def test_validate_refuses_a_config_architecture_that_is_not_the_image(h) -> None:
    driver = h.driver(h.new_cloud())
    with pytest.raises(DriverError) as exc:
        driver.validate({**h.config, "architecture": "amd64"}, h.location, "package", h.image_key)
    assert exc.value.code is ErrorCode.IMAGE_CONTRACT_MISMATCH
    driver.validate({**h.config, "architecture": "arm64"}, h.location, "package", h.image_key)


@pytest.mark.parametrize("environment", ["dev", "prod", "production"])
def test_the_accepted_driver_validates_unflagged_in_every_environment(h, environment: str) -> None:
    """Accepted at a gate review: validate needs no experimental flag."""
    driver = h.driver_cls(  # type: ignore[call-arg]
        h.settings, driver_registry=h.registry, experimental_drivers=()
    )
    location = Location(
        location_id="home", region="eu-west-1", resource_prefix="ml", environment=environment
    )
    driver.validate(dict(h.config), location, "package", h.image_key)


def test_validate_needs_no_settings_or_cloud(h) -> None:
    """The API validates previews without the worker's environment."""
    driver = h.driver_cls(  # type: ignore[call-arg]
        driver_registry=h.registry, experimental_drivers=("lambda-container",), environ={}
    )
    driver.validate(dict(h.config), h.location, "package", h.image_key)
    with pytest.raises(DriverError):
        driver.validate(
            dict(h.config),
            h.location,
            "package",
            ImageKey(contract="sagemaker-serving-v1", architecture="amd64"),
        )


def test_quota_checks_a_reservation_against_the_unreserved_floor(h) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    plan = driver.plan(h.spec(), ABSENT, h.location)
    cloud.unreserved_concurrency = 101
    (check,) = driver.quota_cost.preflight(h.location, plan).quota_checks
    assert (check.required, check.available, check.ok) == (2, 1, False)
    unreserved_plan = driver.plan(
        h.spec(config={k: v for k, v in h.config.items() if k != "reserved_concurrency"}),
        ABSENT,
        h.location,
    )
    (check,) = driver.quota_cost.preflight(h.location, unreserved_plan).quota_checks
    assert (check.required, check.available, check.ok) == (1, 101, True)


def test_a_function_error_is_recorded_as_failed(h) -> None:
    from models.runtime.drivers.base import InvocationRequest

    cloud = h.new_cloud()
    driver, _, record, _ = _install(h, cloud)
    cloud.function_error = True
    request = InvocationRequest(input_location="s3://in/x", output_prefix="s3://out/p")
    submitted = driver.invocation.submit(record, request, "k1")
    assert submitted.outcome == "accepted"
    assert driver.invocation.check(submitted.handle).state == "failed"
    assert driver.invocation.fetch(submitted.handle).output_location is None
    assert cloud.requests["invoke"][0]["Qualifier"] == ALIAS


def test_the_orphan_report_lists_only_runtime_functions(h) -> None:
    cloud = h.new_cloud()
    _, _, record, _ = _install(h, cloud)
    cloud.functions["ml-dev-pipeline-other"] = {}
    names = h.driver(cloud).cleanup.list_names("ml-dev-model-")
    assert names == [record.physical_names["functionName"]]


def test_a_platform_binding_names_the_singleton_function(h) -> None:
    plan = h.driver(h.new_cloud()).plan(
        h.spec(platform_binding="search-intent-router"), ABSENT, h.location
    )
    assert plan.physical_names == {
        "functionName": "ml-dev-model-search-intent-router",
        "logGroupName": "ml-dev-model-search-intent-router-logs",
    }


def test_the_embedding_contract_reaches_the_function_as_canonical_json(h) -> None:
    from models.runtime.drivers.lambda_container.driver import MODEL_CONTRACT_ENV

    cloud = h.new_cloud()
    driver = h.driver(cloud)
    contract = {
        "output_dim": 384,
        "input_name": "pixel_values",
        "input_shape": [None, 3, 224, 224],
        "output_name": "cls_embedding",
    }
    driver.provision(driver.plan(h.spec(model_contract=contract), ABSENT, h.location))
    env = cloud.requests["create_function"][0]["Environment"]["Variables"]
    assert env[MODEL_CONTRACT_ENV] == (
        '{"input_name":"pixel_values","input_shape":[null,3,224,224],'
        '"output_dim":384,"output_name":"cls_embedding"}'
    )


def test_the_input_duration_limit_reaches_the_runner(h) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    driver.provision(driver.plan(h.spec(max_input_seconds=1200), ABSENT, h.location))
    env = cloud.requests["create_function"][0]["Environment"]["Variables"]
    assert env["AUDIO_MAX_INPUT_SECONDS"] == "1200"


def test_a_function_that_ends_failed_is_observed_failed_and_deletes_cleanly(h) -> None:
    """Failure injection: Lambda gives up on the function after create (an image it cannot
    pull, an ENI it cannot attach). The driver reports ``failed`` with Lambda's reason,
    which the worker turns into a failed Deployment, and delete still removes everything."""
    cloud = h.new_cloud()
    driver, _, record, _ = _install(h, cloud)
    fn = cloud.functions[record.physical_names["functionName"]]
    fn["State"] = "Failed"
    fn["StateReason"] = "Lambda was unable to pull the image (ImageAccessDenied)."
    observed = driver.observe(record)
    assert observed.phase == "failed"
    assert "ImageAccessDenied" in (observed.reason or "")
    assert driver.delete(record).remaining_registry_rows == []
    assert driver.observe(record).phase == "absent"
    assert not cloud.functions
