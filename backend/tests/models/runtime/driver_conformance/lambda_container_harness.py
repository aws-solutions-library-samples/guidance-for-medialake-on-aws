"""The ``lambda-container`` harness: the registry's control adapter over :class:`LambdaFakeCloud`.

The driver under test is exactly what the production registry dispatches to, configured
for a nonprod home location that opted into the experimental driver.
"""

from __future__ import annotations

import hashlib
from typing import Any, ClassVar

from models.runtime.capability_policy import ProfileClass
from models.runtime.driver_registry import load_registry
from models.runtime.drivers.base import (
    DeploymentRecord,
    DeploymentSpec,
    ImageKey,
    Location,
    RuntimeDriver,
)
from models.runtime.drivers.lambda_container import LambdaContainerSettings
from models.runtime.drivers.registry_dispatch import import_control_adapter

from ..driver_sdk import ConformanceHarness
from ..lambda_fake_cloud import LambdaFakeCloud
from ..paths import REAL_REGISTRY

__all__ = ["LC_CONFIG", "LC_SETTINGS", "LambdaContainerHarness"]

DRIVER_ID = "lambda-container"
ACCOUNT = "123456789012"
REGION = "eu-west-1"

LC_SETTINGS = LambdaContainerSettings(
    resource_prefix="ml",
    environment="dev",
    region=REGION,
    execution_role_arn=f"arn:aws:iam::{ACCOUNT}:role/ml-dev-modelctl-lambda-container-exec",
    subnet_ids=("subnet-0model0a", "subnet-0model0b"),
    security_group_ids=("sg-0model",),
)

LC_CONFIG: dict[str, Any] = {
    "memory_mb": 4096,
    "timeout_seconds": 900,
    "ephemeral_storage_mb": 2048,
    "reserved_concurrency": 2,
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class LambdaContainerHarness(ConformanceHarness):
    driver_id: ClassVar[str] = DRIVER_ID

    def __init__(self, driver_cls: type[RuntimeDriver] | None = None) -> None:
        self.registry = load_registry(REAL_REGISTRY)
        self.entry = self.registry.resolve(DRIVER_ID, ">=1.0.0 <2.0.0")
        self.driver_cls = driver_cls or import_control_adapter(self.entry)
        self.location = Location(
            location_id="home", region=REGION, resource_prefix="ml", environment="dev"
        )
        self.image_key = ImageKey(contract="lambda-runtime-v1", architecture="arm64")
        self.config = dict(LC_CONFIG)
        self.settings = LC_SETTINGS

    def new_cloud(self, *, enforce_registration: bool = True) -> LambdaFakeCloud:
        return LambdaFakeCloud(
            account=ACCOUNT, region=REGION, enforce_registration=enforce_registration
        )

    def driver(self, cloud: LambdaFakeCloud) -> RuntimeDriver:
        return self.driver_cls(  # type: ignore[call-arg]
            self.settings,
            clients=cloud.clients(),
            registry=cloud.resource_registry,
            driver_registry=self.registry,
            experimental_drivers=(DRIVER_ID,),
            routing=cloud.routing,
            sleep=cloud.sleep,
            route_ttl_seconds=cloud.route_ttl_seconds,
        )

    def spec(self, version: str = "1.0.0", **overrides: Any) -> DeploymentSpec:
        data: dict[str, Any] = {
            "installation_id": "01JINSTALLATION",
            "deployment_id": "01JDEPLOYMENT",
            "source_key": "package:whisper-small-onnx#default",
            "display_slug": "whisper-small-onnx",
            "model_id": "whisper-small-onnx",
            "version": version,
            "profile_class": self.profile,
            "driver_id": DRIVER_ID,
            "driver_version": self.entry.version,
            "image_key": self.image_key,
            "image_uri": (
                f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/ml-dev-modelctl-images"
                f"@sha256:{_sha('image-' + version)}"
            ),
            "config": dict(self.config),
        }
        data.update(overrides)
        data.setdefault(
            "bundle_uri",
            f"s3://ml-dev-modelctl-artifacts/models/{data['installation_id']}/{version}"
            f"/bundles/sha256/{_sha('bundle-' + version)}/",
        )
        return DeploymentSpec(**data)

    def exhaust_quota(self, cloud: LambdaFakeCloud) -> None:
        cloud.unreserved_concurrency = 0

    def break_deployment(self, cloud: LambdaFakeCloud, record: DeploymentRecord) -> None:
        fn = cloud.functions[record.physical_names["functionName"]]
        fn["State"] = "Failed"
        fn["StateReason"] = "The function could not attach its VPC network interfaces."

    def lose_next_submit_answer(self, driver: RuntimeDriver) -> None:
        driver.clients.invoke.cloud.lose_next_answer = True  # type: ignore[attr-defined]

    def capability_refused_config(self) -> dict[str, Any]:
        return dict(self.config)

    def capability_refused_case(self) -> tuple[dict[str, Any], ProfileClass]:
        # Every config knob is within the baseline policy; the `llm` profile class needs
        # async invocation, which a synchronous Lambda does not offer.
        return dict(self.config), "llm"
