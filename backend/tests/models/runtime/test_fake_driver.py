"""The test-only ``fake-local`` driver: basic lifecycle against the fake cloud."""

from __future__ import annotations

import pytest

from models.runtime.drivers.base import (
    DeploymentRecord,
    DeploymentSpec,
    ImageKey,
    InvocationRequest,
    Location,
    Observed,
    RuntimeDriver,
)
from models.runtime.errors import CapabilityRefusedError, DriverError, ErrorCode

from .fake_local_driver import (
    FAKE_ENDPOINT,
    FAKE_MODEL,
    TEST_IMAGE_CONTRACT,
    FakeCloud,
    FakeLocalDriver,
    RegistryBeforeCreateViolation,
)

LOCATION = Location(location_id="home", region="local", resource_prefix="ml", environment="dev")
IMAGE_KEY = ImageKey(contract=TEST_IMAGE_CONTRACT, architecture="arm64")


def _spec(version: str = "1.0.0", **overrides) -> DeploymentSpec:
    data = {
        "installation_id": "01JINSTALLATION",
        "deployment_id": "01JDEPLOYMENT",
        "source_key": "package:fake-model#default",
        "display_slug": "fake-model",
        "model_id": "fake-model",
        "version": version,
        "profile_class": "package",
        "driver_id": "fake-local",
        "driver_version": "1.0.0",
        "image_key": IMAGE_KEY,
        "image_uri": f"repo/fake-{version}@sha256:{'0' * 64}",
        "config": {"timeout_seconds": 60},
    }
    data.update(overrides)
    return DeploymentSpec(**data)


def _record(spec: DeploymentSpec, physical_names: dict[str, str]) -> DeploymentRecord:
    return DeploymentRecord(
        **spec.model_dump(), location_id=LOCATION.location_id, physical_names=physical_names
    )


@pytest.fixture()
def driver() -> FakeLocalDriver:
    return FakeLocalDriver(FakeCloud())


def _installed(driver: FakeLocalDriver) -> DeploymentRecord:
    spec = _spec()
    plan = driver.plan(spec, Observed(phase="absent"), LOCATION)
    driver.provision(plan)
    return _record(spec, plan.physical_names)


def test_it_implements_the_interface(driver) -> None:
    assert isinstance(driver, RuntimeDriver)
    assert driver.cleanup.resource_types == (FAKE_ENDPOINT, FAKE_MODEL)


def test_validate_passes_the_shared_checks(driver) -> None:
    driver.validate({"timeout_seconds": 60}, LOCATION, "package", IMAGE_KEY)


@pytest.mark.parametrize(
    ("config", "image_key", "code"),
    [
        ({"timeout_seconds": 0}, IMAGE_KEY, ErrorCode.DRIVER_CONFIG_INVALID),
        (
            {"timeout_seconds": 60},
            ImageKey(contract="sagemaker-serving-v1", architecture="amd64"),
            ErrorCode.IMAGE_CONTRACT_MISMATCH,
        ),
    ],
    ids=["config", "image-contract"],
)
def test_validate_refuses(driver, config, image_key, code) -> None:
    with pytest.raises(DriverError) as exc:
        driver.validate(config, LOCATION, "package", image_key)
    assert exc.value.code is code


def test_plan_is_deterministic(driver) -> None:
    a = driver.plan(_spec(), Observed(phase="absent"), LOCATION)
    b = FakeLocalDriver(FakeCloud()).plan(_spec(), Observed(phase="absent"), LOCATION)
    assert a == b
    assert [s.physical_name for s in a.steps] == [
        a.physical_names["model"],
        a.physical_names["endpoint"],
    ]
    assert all(n.startswith("ml-dev-model-fake-model-") for n in a.physical_names.values())


def test_plan_names_differ_per_deployment(driver) -> None:
    a = driver.plan(_spec(), Observed(phase="absent"), LOCATION)
    b = driver.plan(_spec(deployment_id="01JOTHER"), Observed(phase="absent"), LOCATION)
    assert a.physical_names["endpoint"] != b.physical_names["endpoint"]


def test_plan_is_empty_when_the_version_is_already_ready(driver) -> None:
    plan = driver.plan(_spec(), Observed(phase="ready", versions=["1.0.0"]), LOCATION)
    assert plan.steps == []


def test_provision_registers_before_create_and_is_idempotent(driver) -> None:
    plan = driver.plan(_spec(), Observed(phase="absent"), LOCATION)
    first = driver.provision(plan)
    assert first.created == [plan.physical_names["model"], plan.physical_names["endpoint"]]
    calls = driver.cloud.calls
    for name in first.created:
        assert calls.index(("register", name)) < calls.index(("create", name))
    second = driver.provision(plan)
    assert second.created == [] and second.registered == []
    assert second.already_present == first.created
    assert len(driver.cloud.registry) == 2


def test_the_fake_cloud_refuses_an_unregistered_create() -> None:
    with pytest.raises(RegistryBeforeCreateViolation):
        FakeCloud().create(FAKE_ENDPOINT, "ml-dev-model-x", {})


def test_observe_and_descriptor(driver) -> None:
    record = _installed(driver)
    observed = driver.observe(record)
    assert observed.phase == "ready" and observed.versions == ["1.0.0"]
    descriptor = driver.build_descriptor(record, observed)
    assert descriptor.endpoint_name == record.physical_names["endpoint"]
    assert descriptor.image_key == IMAGE_KEY and descriptor.version == "1.0.0"
    assert driver.probe(record).health == "healthy"


def test_failed_upgrade_keeps_the_previous_version(driver) -> None:
    record = _installed(driver)
    target = _spec("1.1.0")
    new_model = driver.plan(target, Observed(phase="absent"), LOCATION).physical_names["model"]
    driver.cloud.fail_create.add(new_model)
    result = driver.upgrade(record, target)
    assert not result.succeeded and result.previous_version_preserved
    assert driver.observe(record).versions == ["1.0.0"]
    assert (FAKE_MODEL, new_model) not in driver.cloud.registry


def test_successful_upgrade_moves_the_endpoint(driver) -> None:
    record = _installed(driver)
    result = driver.upgrade(record, _spec("1.1.0"))
    assert result.succeeded
    assert driver.observe(record).versions == ["1.1.0"]
    assert record.physical_names["model"] not in driver.cloud.resources
    assert len(driver.cloud.registry) == 2


def test_drain_then_delete_leaves_no_registry_rows(driver) -> None:
    record = _installed(driver)
    assert driver.drain(record).drained
    assert driver.observe(record).phase == "draining"
    result = driver.delete(record)
    assert result.remaining_registry_rows == []
    assert driver.cloud.registry == {} and driver.cloud.resources == {}
    # cleanup order: endpoint before model
    deletes = [n for op, n in driver.cloud.calls if op == "delete"]
    assert deletes == [record.physical_names["endpoint"], record.physical_names["model"]]
    assert driver.probe(record).health == "absent"


def test_partial_delete_keeps_the_failed_row(driver) -> None:
    record = _installed(driver)
    driver.cloud.fail_delete.add(record.physical_names["model"])
    result = driver.delete(record)
    assert [r.physical_id for r in result.remaining_registry_rows] == [
        record.physical_names["model"]
    ]


def test_invocation_outcomes_are_idempotent(driver) -> None:
    record = _installed(driver)
    request = InvocationRequest(input_location="s3://in/x", output_prefix="s3://out")
    first = driver.invocation.submit(record, request, "key-1")
    assert first.outcome == "accepted"
    assert driver.invocation.submit(record, request, "key-1").handle == first.handle
    driver.invocation.lose_next_answer = True
    ambiguous = driver.invocation.submit(record, request, "key-2")
    assert ambiguous.outcome == "ambiguous" and ambiguous.handle is not None
    assert driver.invocation.check(ambiguous.handle).state == "succeeded"
    assert driver.invocation.fetch(first.handle).output_location.startswith("s3://out/")
    driver.delete(record)
    assert driver.invocation.submit(record, request, "key-3").outcome == "not_accepted"


def test_preflight_reports_quota_and_unpriced(driver) -> None:
    driver.cloud.endpoint_quota = 0
    plan = driver.plan(_spec(), Observed(phase="absent"), LOCATION)
    pre = driver.quota_cost.preflight(LOCATION, plan)
    assert pre.quota_checks[0].ok is False
    assert pre.cost == "unpriced" and pre.latency == "unknown"


def test_capability_refusal_reaches_validate(driver) -> None:
    # The fake declares no 'tpu' accelerator; the policy refuses through check_driver_use.
    from models.runtime.drivers.base import check_driver_use

    entry = driver._registry.resolve("fake-local", "1.0.0")
    with pytest.raises(CapabilityRefusedError):
        check_driver_use(
            driver._registry,
            entry,
            config={"timeout_seconds": 60},
            image_key=IMAGE_KEY,
            profile="package",
            environment="dev",
            accelerator="tpu",
        )
