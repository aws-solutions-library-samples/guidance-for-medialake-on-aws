"""The ``fake-local`` harness: the registry's control adapter over :class:`FakeCloud`."""

from __future__ import annotations

from typing import Any, ClassVar

from models.runtime.driver_registry import load_registry
from models.runtime.drivers.base import (
    DeploymentRecord,
    DeploymentSpec,
    ImageKey,
    Location,
    RuntimeDriver,
)
from models.runtime.drivers.registry_dispatch import import_control_adapter

from ..driver_sdk import ConformanceHarness
from ..fake_local_driver import FAKE_DRIVER_ID, TEST_IMAGE_CONTRACT, FakeCloud
from ..paths import TEST_REGISTRY

__all__ = ["FakeLocalHarness"]


class FakeLocalHarness(ConformanceHarness):
    """``driver_cls`` defaults to the registry's control adapter; a broken fake overrides it."""

    driver_id: ClassVar[str] = FAKE_DRIVER_ID

    def __init__(self, driver_cls: type[RuntimeDriver] | None = None) -> None:
        self.registry = load_registry(TEST_REGISTRY)
        self.entry = self.registry.resolve(FAKE_DRIVER_ID, ">=1.0.0 <2.0.0")
        self.driver_cls = driver_cls or import_control_adapter(self.entry)
        self.location = Location(
            location_id="home", region="local", resource_prefix="ml", environment="dev"
        )
        self.image_key = ImageKey(contract=TEST_IMAGE_CONTRACT, architecture="arm64")
        self.config = {"timeout_seconds": 60}

    # -- driver -------------------------------------------------------------------

    def new_cloud(self, *, enforce_registration: bool = True) -> FakeCloud:
        return FakeCloud(enforce_registration=enforce_registration)

    def driver(self, cloud: FakeCloud) -> RuntimeDriver:
        return self.driver_cls(cloud, registry=self.registry)  # type: ignore[call-arg]

    def spec(self, version: str = "1.0.0", **overrides: Any) -> DeploymentSpec:
        data: dict[str, Any] = {
            "installation_id": "01JINSTALLATION",
            "deployment_id": "01JDEPLOYMENT",
            "source_key": "package:fake-model#default",
            "display_slug": "fake-model",
            "model_id": "fake-model",
            "version": version,
            "profile_class": self.profile,
            "driver_id": FAKE_DRIVER_ID,
            "driver_version": self.entry.version,
            "image_key": self.image_key,
            "image_uri": f"repo/fake-{version}@sha256:{'0' * 64}",
            "config": dict(self.config),
        }
        data.update(overrides)
        return DeploymentSpec(**data)

    # -- failure injection -----------------------------------------------------------

    def break_deployment(self, cloud: FakeCloud, record: DeploymentRecord) -> None:
        # Out of band (not a driver mutation): the endpoint's model disappears.
        model = cloud.resources[record.physical_names["endpoint"]]["model"]
        cloud.resources.pop(model, None)

    def lose_next_submit_answer(self, driver: RuntimeDriver) -> None:
        driver.invocation.lose_next_answer = True  # type: ignore[attr-defined]

    # -- refusal cases ---------------------------------------------------------------

    def capability_refused_config(self) -> dict[str, Any]:
        # fake-local declares accelerators [none, nvidia-gpu]; the policy refuses tpu.
        return {**self.config, "accelerator": "tpu"}
