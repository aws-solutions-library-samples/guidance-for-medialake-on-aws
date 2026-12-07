"""The TypeScript consumers' fixture of the ``models-runtime`` items (tasks 1.6/1.7).

The Models Service (TypeScript) reads a Model's ``descriptor`` and each Deployment's
``target_descriptor`` straight from the table. Its parser is only as good as its picture of
what Python stores, so this test produces that picture from the real writers:

* the Model, Version, ArtifactSet, Rollout and Deployment go through
  :meth:`RuntimeTable.install` (moto), exactly as the install API writes them;
* the Deployment becomes ``ready`` through :meth:`RuntimeTable.transition_deployment` with
  the ``target_descriptor`` the real ``sagemaker-async`` driver's ``build_descriptor``
  returns — the same call and the same ``set_fields`` the dispatcher's ``_on_in_service``
  makes (``dispatcher.py``);
* the items are then read back raw from DynamoDB and written to
  ``backend/src/models/__tests__/fixtures/runtime-descriptor.sample.json``.

The test regenerates the document every run and asserts it equals the committed file, so
the fixture cannot drift from the Python storage. Regenerate after an intended change with
``UPDATE_RUNTIME_DESCRIPTOR_FIXTURE=1``.

``Model.descriptor`` is written at install by :func:`build_model_descriptor` (``state/descriptor.py``),
the same builder this test uses, so the fixture is the
Model part from the shipped MOSS manifest with the storage convention every other
runtime-table field follows: snake_case keys, the manifest's own field names
(``segment_timestamps``, ``max_input_duration_seconds``…). ``catalog.speech.max_speakers``
is included although the design's example omits it, because ``sync-internal-audio`` reads it
today. When the Python builder lands it must produce this shape, and this fixture is what
will tell the TypeScript side if it does not.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import boto3
import pytest
from moto import mock_aws

from models.runtime.drivers.base import DeploymentSpec, Observed
from models.runtime.infra.runtime_table import (
    InstallRequest,
    RuntimeTable,
    _marshal,
    model_pk,
    source_pk,
)
from models.runtime.infra.table_schema import (
    INDEX_PROJECTIONS,
    LOCATION_INDEX,
    TABLE_DEFINITION,
    create_table_kwargs,
)
from models.runtime.manifest import parse_model_package
from models.runtime.state.descriptor import build_model_descriptor
from models.runtime.state.entities import (
    HOME_LOCATION_ID,
    ArtifactBundle,
    ArtifactSet,
    Deployment,
    FileReceipt,
    ImageBuild,
    Model,
    Rollout,
    RolloutWave,
    Version,
)
from models.runtime.state.enums import (
    ArtifactSetStatus,
    DeploymentStatus,
    ImageBuildStatus,
    ItemKind,
    ModelStatus,
    RolloutOperation,
    RolloutStatus,
)
from models.runtime.state.identity import package_source_key, provider_model_id
from models.runtime.state.placement import PlacementMember, PlacementPolicy

from . import state_builders as b
from .driver_conformance.sagemaker_async_harness import SageMakerAsyncHarness
from .paths import REPO_ROOT

FIXTURE = (
    REPO_ROOT
    / "backend"
    / "src"
    / "models"
    / "__tests__"
    / "fixtures"
    / "runtime-descriptor.sample.json"
)
UPDATE_ENV = "UPDATE_RUNTIME_DESCRIPTOR_FIXTURE"

TABLE = "ml-dev-models-runtime"
NOW = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
READY_AT = NOW + timedelta(minutes=14)

# Fixed ULIDs, so the document is byte-stable across runs.
INSTALLATION_ID = "01JC8ZK0000000000000000001"
DEPLOYMENT_ID = "01JC8ZK0000000000000000002"
ROLLOUT_ID = "01JC8ZK0000000000000000003"
PREVIEW_ID = "01JC8ZK0000000000000000004"
VERSION_TOKEN = "01JC8ZK0000000000000000005"

IMAGE_KEY = "sagemaker-serving-v1#amd64"


@pytest.fixture()
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeTable]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(TABLE))
        client.update_time_to_live(
            TableName=TABLE, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        repo = RuntimeTable(TABLE, client=client)
        repo.put_location(b.home(), expected_record_version=None)
        yield repo


def _driver_config(manifest: dict[str, Any]) -> dict[str, Any]:
    (ref,) = [d for d in manifest["spec"]["runtime"]["drivers"] if d["driver"] == "sagemaker-async"]
    return dict(ref["config"])


def _build(table: RuntimeTable, manifest: dict[str, Any]) -> dict[str, Any]:
    """Install MOSS at home, make its Deployment ready, and read the raw items back."""
    meta = manifest["metadata"]
    source_key = package_source_key(meta["model_id"])
    member = PlacementMember(
        location_id=HOME_LOCATION_ID,
        profile="package",
        driver="sagemaker-async",
        image_key=IMAGE_KEY,
    )
    model = Model(
        installation_id=INSTALLATION_ID,
        source_key=source_key,
        provider_model_id=provider_model_id(source_key),
        canonical_model_id=meta["model_id"],
        source_repo=meta["model_id"],
        variant="default",
        display_slug=meta["model_id"],
        desired_version=meta["version"],
        placement=PlacementPolicy(members=[member]),
        aggregate_status=ModelStatus.INSTALLING,
        version_token=VERSION_TOKEN,
        installed_by="user-1",
        installed_at=NOW,
        updated_at=NOW,
    )
    package = parse_model_package(manifest)
    model = model.model_copy(
        update={"descriptor": build_model_descriptor(model, package, locations=[HOME_LOCATION_ID])}
    )

    # The real driver builds the target descriptor over the conformance fake cloud.
    harness = SageMakerAsyncHarness()
    cloud = harness.new_cloud()
    driver = harness.driver(cloud)
    config = _driver_config(manifest)
    spec: DeploymentSpec = harness.spec(
        version=meta["version"],
        installation_id=INSTALLATION_ID,
        deployment_id=DEPLOYMENT_ID,
        config=config,
    )
    plan = driver.plan(spec, Observed(phase="absent"), harness.location)
    driver.provision(plan)
    record = harness.record(spec, plan)
    descriptor = driver.build_descriptor(record, driver.observe(record))

    deployment = Deployment(
        installation_id=INSTALLATION_ID,
        deployment_id=DEPLOYMENT_ID,
        location_id=HOME_LOCATION_ID,
        profile="package",
        driver_id="sagemaker-async",
        driver_version=harness.entry.version,
        image_key=IMAGE_KEY,
        driver_config=config,
        desired_version=meta["version"],
        wave="all",
        status=DeploymentStatus.PROVISIONING,
        status_reason="endpoint Creating",
        deadline_at=NOW + timedelta(seconds=int(config["provision_timeout_seconds"])),
        physical_names=dict(plan.physical_names),
        created_by_rollout_id=ROLLOUT_ID,
        installed_by="user-1",
        installed_at=NOW,
        updated_at=NOW,
    )
    artifact_set = ArtifactSet(
        installation_id=INSTALLATION_ID,
        version=meta["version"],
        profile="package",
        bundle=ArtifactBundle(
            bundle_digest="sha256:" + "a" * 64,
            bundle_prefix=f"models/{INSTALLATION_ID}/{meta['version']}/bundles/sha256/{'a' * 64}/",
            files=[FileReceipt(path="config.json", sha256="b" * 64, size=1024)],
        ),
        images={
            IMAGE_KEY: ImageBuild(
                source_hash="c" * 64,
                image_digest="sha256:" + "d" * 64,
                image_uri=f"123456789012.dkr.ecr.eu-west-1.amazonaws.com/ml-dev-modelctl-images@sha256:{'d' * 64}",
                status=ImageBuildStatus.READY,
            )
        },
        status=ArtifactSetStatus.READY,
    )
    rollout = Rollout(
        installation_id=INSTALLATION_ID,
        rollout_id=ROLLOUT_ID,
        operation=RolloutOperation.INSTALL,
        preview_id=PREVIEW_ID,
        to_version=meta["version"],
        waves=[RolloutWave(name="all", members=[HOME_LOCATION_ID], deadline="PT8H")],
        started_at=NOW,
        status=RolloutStatus.RUNNING,
        deadline_at=NOW + timedelta(hours=8),
    )
    table.install(
        InstallRequest(
            idempotency_key="idem-fixture-1",
            payload_digest="0" * 64,
            model=model,
            version=Version(
                installation_id=INSTALLATION_ID,
                version=meta["version"],
                trust="tested",
                license=meta["license"],
            ),
            artifact_sets=[artifact_set],
            deployments=[deployment],
            rollout=rollout,
            now=NOW,
        )
    )
    # dispatcher._on_in_service: the descriptor, then ``ready``.
    table.transition_deployment(
        INSTALLATION_ID,
        DEPLOYMENT_ID,
        expected=(DeploymentStatus.PROVISIONING,),
        to=DeploymentStatus.READY,
        now=READY_AT,
        set_fields={
            "target_descriptor": descriptor,
            "current_version": meta["version"],
            "desired_version": meta["version"],
            "capacity_attempts": 0,
        },
    )
    table.refresh_aggregate_status(INSTALLATION_ID, now=READY_AT)
    return _snapshot(table, model)


def _raw_query(table: RuntimeTable, **kwargs: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    kwargs = {"TableName": table.table_name, **kwargs}
    while True:
        page = table.client.query(**kwargs)
        out.extend(page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _projected(raw: dict[str, Any]) -> dict[str, Any]:
    """What the real ``location-index`` returns: keys, index keys and its INCLUDE list.

    moto may return the whole item from a GSI; DynamoDB returns only the projection, so
    the fixture carries only that and the TypeScript side cannot rely on anything else.
    """
    keep = {"PK", "SK", "location_id", "item_kind", *INDEX_PROJECTIONS[LOCATION_INDEX]}
    return {k: v for k, v in raw.items() if k in keep}


def _native(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _native(v) for k, v in value.items()}
    if isinstance(value, list | set):
        return [_native(v) for v in value]
    return value


def _plain(raw: dict[str, Any]) -> dict[str, Any]:
    deser = boto3.dynamodb.types.TypeDeserializer()
    return _native({k: deser.deserialize(v) for k, v in raw.items()})


def _sorted(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda i: (i["PK"]["S"], i["SK"]["S"]))


def _snapshot(table: RuntimeTable, model: Model) -> dict[str, Any]:
    source = table.client.get_item(
        TableName=table.table_name,
        Key=_marshal({"PK": source_pk(model.source_key), "SK": "INSTALLATION"}),
        ConsistentRead=True,
    )["Item"]
    partition = _sorted(
        _raw_query(
            table,
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues=_marshal({":pk": model_pk(model.installation_id)}),
            ConsistentRead=True,
        )
    )
    location_rows = _sorted(
        [
            _projected(r)
            for r in _raw_query(
                table,
                IndexName=LOCATION_INDEX,
                KeyConditionExpression="location_id = :l AND item_kind = :k",
                ExpressionAttributeValues=_marshal(
                    {":l": HOME_LOCATION_ID, ":k": ItemKind.DEPLOYMENT.value}
                ),
            )
        ]
    )
    return {
        "_generatedBy": "backend/tests/models/runtime/test_runtime_descriptor_fixture.py",
        "_regenerate": f"{UPDATE_ENV}=1 pytest tests/models/runtime/test_runtime_descriptor_fixture.py",
        "tableName": table.table_name,
        "installationId": model.installation_id,
        "deploymentId": DEPLOYMENT_ID,
        "providerModelId": model.provider_model_id,
        "sourceKey": model.source_key,
        # What a DocumentClient returns (plain JSON), and the DynamoDB wire form it came from.
        "items": {
            "source": _plain(source),
            "partition": [_plain(i) for i in partition],
            "locationIndexHomeDeployments": [_plain(i) for i in location_rows],
        },
        "raw": {
            "source": source,
            "partition": partition,
            "locationIndexHomeDeployments": location_rows,
        },
    }


def _render(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def test_the_typescript_fixture_matches_what_python_stores(
    table: RuntimeTable, moss: dict[str, Any]
) -> None:
    document = _build(table, moss)
    rendered = _render(document)
    if os.environ.get(UPDATE_ENV) == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(rendered, encoding="utf-8")
    assert FIXTURE.exists(), f"missing {FIXTURE}; regenerate with {UPDATE_ENV}=1"
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == json.loads(rendered), (
        f"{FIXTURE.name} drifted from the Python storage; regenerate with {UPDATE_ENV}=1 "
        "and update the TypeScript parser if the shape changed"
    )


def test_the_fixture_is_the_shape_the_consumers_rely_on(
    table: RuntimeTable, moss: dict[str, Any]
) -> None:
    """Pins, on the Python side, the facts the TypeScript parser and contract test read."""
    items = _build(table, moss)["items"]
    by_kind = {i["item_kind"]: i for i in items["partition"]}
    model, deployment = by_kind["model"], by_kind["deployment"]
    assert model["aggregate_status"] == "ready" and model["status"] == "ready"
    assert model["descriptor"]["catalog"]["speech"]["diarization"] == "native"
    assert deployment["status"] == "ready" and deployment["current_version"] == "1.0.0"
    target = deployment["target_descriptor"]
    # Top-level keys are snake_case (``TargetDescriptor.model_dump``); ``io`` and
    # ``billing`` are the driver's own camelCase dicts (``IoPaths.descriptor``).
    assert target["driver_id"] == "sagemaker-async" and target["mode"] == "async"
    assert target["endpoint_name"] == deployment["physical_names"]["endpointName"]
    assert target["image_key"] == {"contract": "sagemaker-serving-v1", "architecture": "amd64"}
    assert target["io"]["inputPrefix"] == "audio-models/moss-transcribe-diarize-0-9b/async-input"
    assert target["billing"]["instanceType"] == "ml.g5.xlarge"
    assert target["invocation_timeout_seconds"] == 3600
    # The location-index projection carries no descriptor: the consumer must read the
    # partition, exactly as ``RuntimeTable.catalog_at`` does.
    (row,) = items["locationIndexHomeDeployments"]
    assert "target_descriptor" not in row and row["installation_id"] == INSTALLATION_ID
    assert items["source"]["installation_id"] == INSTALLATION_ID
