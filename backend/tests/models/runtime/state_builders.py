"""Builders for runtime-table entities, shared by the state and table tests.

They bypass the placement API on purpose: the dual-runtime fixture places one Version on two
Deployments (``fake-local`` and ``sagemaker-async``) at home, which the placement API
(``single`` only) cannot express.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from models.runtime.drivers.base import endpoint_base_name
from models.runtime.state.entities import (
    HOME_LOCATION_ID,
    ArtifactBundle,
    ArtifactSet,
    Deployment,
    FileReceipt,
    ImageBuild,
    Location,
    LocationDriver,
    Model,
    Residency,
    Rollout,
    RolloutWave,
    Version,
)
from models.runtime.state.enums import (
    DeploymentStatus,
    ImageBuildStatus,
    LocationKind,
    LocationStatus,
    RolloutOperation,
    RolloutStatus,
)
from models.runtime.state.identity import new_id, package_source_key, provider_model_id
from models.runtime.state.placement import PlacementMember, PlacementPolicy

from .fake_local_driver import FAKE_DRIVER_ID, TEST_IMAGE_CONTRACT

NOW = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
MODEL_ID = "moss-transcribe-diarize-0-9b"
VERSION = "1.0.0"
PROFILE = "package"
SM_DRIVER = "sagemaker-async"
SM_IMAGE_KEY = "sagemaker-serving-v1#amd64"
FAKE_IMAGE_KEY = f"{TEST_IMAGE_CONTRACT}#amd64"


def home(**update: object) -> Location:
    base = Location(
        location_id="home",
        kind=LocationKind.HOME,
        account_id="123456789012",
        region="eu-west-1",
        status=LocationStatus.ENABLED,
        drivers=[LocationDriver(id=SM_DRIVER, version_range=">=1 <2")],
        residency=Residency(jurisdictions=["EU"], tags=["gdpr"]),
        network_profile="private-isolated",
        artifact_stores={"bucket": "home-model-artifacts"},
    )
    return base.model_copy(update=update)


def home_member(**update: object) -> PlacementMember:
    return PlacementMember(
        location_id="home", profile=PROFILE, driver=SM_DRIVER, image_key=SM_IMAGE_KEY
    ).model_copy(update=update)


def single_home_policy(**update: object) -> PlacementPolicy:
    return PlacementPolicy(members=[home_member()]).model_copy(update=update)


def model(
    installation_id: str | None = None, *, model_id: str = MODEL_ID, **update: object
) -> Model:
    source_key = package_source_key(model_id)
    iid = installation_id or new_id(at=NOW)
    # Every installed Model carries the Model descriptor (written by install); the
    # builder mirrors the minimum the table and the Models Service rely on.
    descriptor = {
        "installation_id": iid,
        "source_key": source_key,
        "provider_model_id": provider_model_id(source_key),
        "model_id": model_id,
        "desired_version": VERSION,
        "capability": "transcribe",
        "catalog": {"trust": "tested", "locations": [HOME_LOCATION_ID]},
        "placement": {"strategy": "single", "min_ready": 1},
        "reuses_outputs_from": [],
    }
    return Model(
        installation_id=iid,
        source_key=source_key,
        provider_model_id=provider_model_id(source_key),
        canonical_model_id=model_id,
        source_repo=model_id,
        variant="default",
        display_slug=model_id,
        desired_version=VERSION,
        placement=single_home_policy(),
        version_token=new_id(at=NOW),
        descriptor=descriptor,
    ).model_copy(update=update)


def version(installation_id: str, v: str = VERSION) -> Version:
    return Version(installation_id=installation_id, version=v, trust="tested", license="Apache-2.0")


def artifact_set(installation_id: str, *image_keys: str, v: str = VERSION) -> ArtifactSet:
    return ArtifactSet(
        installation_id=installation_id,
        version=v,
        profile=PROFILE,
        bundle=ArtifactBundle(
            bundle_digest="sha256:" + "a" * 64,
            bundle_prefix=f"models/{installation_id}/{v}/{PROFILE}/",
            files=[FileReceipt(path="weights.safetensors", sha256="b" * 64, size=1024)],
        ),
        images={
            k: ImageBuild(
                source_hash="c" * 64,
                image_digest="sha256:" + "d" * 64,
                image_uri=f"123456789012.dkr.ecr.eu-west-1.amazonaws.com/models@sha256:{'d' * 64}",
                status=ImageBuildStatus.READY,
            )
            for k in image_keys
        },
        status="ready",
    )


def deployment(
    m: Model,
    *,
    driver_id: str = SM_DRIVER,
    image_key: str = SM_IMAGE_KEY,
    status: DeploymentStatus = DeploymentStatus.READY,
    deployment_id: str | None = None,
    **update: object,
) -> Deployment:
    did = deployment_id or new_id(at=NOW)
    update.setdefault("installed_at", NOW)  # as install writes it
    name = endpoint_base_name(
        resource_prefix="ml",
        environment="dev",
        display_slug=m.display_slug,
        installation_id=m.installation_id,
        source_key=m.source_key,
        deployment_id=did,
    )
    return Deployment(
        installation_id=m.installation_id,
        deployment_id=did,
        location_id="home",
        profile=PROFILE,
        driver_id=driver_id,
        driver_version="1.0.0",
        image_key=image_key,
        current_version=VERSION,
        desired_version=VERSION,
        status=status,
        physical_names={"endpointName": name},
        **({"error_code": "BUILD_FAILED"} if status == DeploymentStatus.FAILED else {}),
    ).model_copy(update=update)


def fake_deployment(m: Model, **kw: object) -> Deployment:
    return deployment(m, driver_id=FAKE_DRIVER_ID, image_key=FAKE_IMAGE_KEY, **kw)


def rollout(
    m: Model,
    *,
    operation: RolloutOperation = RolloutOperation.INSTALL,
    status: RolloutStatus = RolloutStatus.RUNNING,
    **update: object,
) -> Rollout:
    is_running = status in (RolloutStatus.RUNNING, RolloutStatus.BAKING)
    return Rollout(
        installation_id=m.installation_id,
        rollout_id=new_id(at=NOW),
        operation=operation,
        preview_id=new_id(at=NOW),
        waves=[RolloutWave(name="all", members=["home"], deadline="PT8H")],
        started_at=NOW,
        status=status,
        deadline_at=NOW + timedelta(hours=8) if is_running else None,
    ).model_copy(update=update)
