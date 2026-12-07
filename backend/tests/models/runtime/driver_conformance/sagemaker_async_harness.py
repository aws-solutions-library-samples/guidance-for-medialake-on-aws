"""The ``sagemaker-async`` harness: the registry's control adapter over :class:`SageMakerFakeCloud`.

The fake cloud is a thin, botocore-validated fake of SageMaker, Application Auto Scaling,
CloudWatch, S3, ``sagemaker-runtime``, Service Quotas and the Price List (see its module
docstring for why not moto here). The driver under test is exactly what the production
registry dispatches to, configured for a nonprod home location that opted into the
experimental driver.
"""

from __future__ import annotations

import hashlib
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
from models.runtime.drivers.sagemaker_async import SageMakerAsyncSettings

from ..driver_sdk import ConformanceHarness
from ..paths import REAL_REGISTRY
from ..sagemaker_fake_cloud import SageMakerFakeCloud

__all__ = ["SM_CONFIG", "SM_SETTINGS", "SageMakerAsyncHarness"]

DRIVER_ID = "sagemaker-async"
ACCOUNT = "123456789012"
REGION = "eu-west-1"

SM_SETTINGS = SageMakerAsyncSettings(
    resource_prefix="ml",
    environment="dev",
    region=REGION,
    execution_role_arn=f"arn:aws:iam::{ACCOUNT}:role/ml-dev-modelctl-sagemaker-async-exec",
    subnet_ids=("subnet-0model0a", "subnet-0model0b"),
    security_group_ids=("sg-0model",),
    success_topic_arn=f"arn:aws:sns:{REGION}:{ACCOUNT}:ml-dev-modelctl-async-success",
    failure_topic_arn=f"arn:aws:sns:{REGION}:{ACCOUNT}:ml-dev-modelctl-async-failure",
    io_bucket="ml-dev-pipeline-data",
    kms_key_arn=f"arn:aws:kms:{REGION}:{ACCOUNT}:key/11111111-2222-3333-4444-555555555555",
)

SM_CONFIG: dict[str, Any] = {
    "instance_types": ["ml.g5.xlarge"],
    "provision_timeout_seconds": 1800,
    "max_capacity": 2,
    "scale_in_idle_minutes": 15,
    "invocation_timeout_seconds": 3600,
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class SageMakerAsyncHarness(ConformanceHarness):
    driver_id: ClassVar[str] = DRIVER_ID

    def __init__(self, driver_cls: type[RuntimeDriver] | None = None) -> None:
        self.registry = load_registry(REAL_REGISTRY)
        self.entry = self.registry.resolve(DRIVER_ID, ">=1.0.0 <2.0.0")
        self.driver_cls = driver_cls or import_control_adapter(self.entry)
        self.location = Location(
            location_id="home", region=REGION, resource_prefix="ml", environment="dev"
        )
        self.image_key = ImageKey(contract="sagemaker-serving-v1", architecture="amd64")
        self.config = dict(SM_CONFIG)
        self.settings = SM_SETTINGS

    # -- driver -------------------------------------------------------------------

    def new_cloud(self, *, enforce_registration: bool = True) -> SageMakerFakeCloud:
        return SageMakerFakeCloud(
            account=ACCOUNT, region=REGION, enforce_registration=enforce_registration
        )

    def driver(self, cloud: SageMakerFakeCloud) -> RuntimeDriver:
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
            "source_key": "package:moss-transcribe-diarize-0-9b#default",
            "display_slug": "moss-transcribe-diarize-0-9b",
            "model_id": "moss-transcribe-diarize-0-9b",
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

    # -- failure injection -----------------------------------------------------------

    def break_deployment(self, cloud: SageMakerFakeCloud, record: DeploymentRecord) -> None:
        # Out of band (not a driver mutation): the endpoint fails its health check.
        endpoint = cloud.endpoints[record.physical_names["endpointName"]]
        endpoint["EndpointStatus"] = "Failed"
        endpoint["FailureReason"] = (
            "The primary container for production variant AllTraffic did not pass the ping "
            "health check."
        )

    def lose_next_submit_answer(self, driver: RuntimeDriver) -> None:
        driver.clients.runtime.cloud.lose_next_answer = True  # type: ignore[attr-defined]

    # -- refusal cases ---------------------------------------------------------------

    def capability_refused_config(self) -> dict[str, Any]:
        # Inferentia: the registry declares accelerators [none, nvidia-gpu] only.
        return {**self.config, "instance_types": ["ml.inf2.xlarge"]}
