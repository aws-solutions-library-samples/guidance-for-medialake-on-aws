"""``sagemaker-async`` against moto: the control-plane calls moto implements.

The conformance harness runs over :mod:`.sagemaker_fake_cloud` (see its docstring for
why). This test closes the gap that leaves: the same driver, with real boto3 clients
over moto's SageMaker, Application Auto Scaling and CloudWatch, and the real
``RuntimeResourceRegistry`` writing ``PLATFORM`` rows into a moto ``models-runtime``
table. It proves the request shapes are accepted server-side and that install, a
repeated install, observe, probe and delete leave no row and no resource behind.

What moto does not model is covered by the fake: endpoint ``Creating``/``Failed``
transitions, ``UpdateEndpoint`` rollback, ``InvokeEndpointAsync`` output locations.
moto's instance-type enum predates ``ml.g5``, so this uses ``ml.g4dn.xlarge``.
"""

from __future__ import annotations

from collections.abc import Iterator

import boto3
import pytest
from moto import mock_aws

from models.runtime.drivers.base import Observed
from models.runtime.drivers.sagemaker_async import SageMakerAsyncDriver
from models.runtime.drivers.sagemaker_async.clients import SageMakerClients
from models.runtime.infra.table_schema import create_table_kwargs
from shared_utilities.reserved_tenants import PLATFORM_TENANT_ID
from shared_utilities.runtime_registry import RuntimeResourceRegistry

from .driver_conformance.sagemaker_async_harness import SM_CONFIG, SageMakerAsyncHarness

REGION = "eu-west-1"
TABLE = "ml-dev-models-runtime"


@pytest.fixture()
def moto_driver() -> Iterator[tuple[SageMakerAsyncDriver, object, SageMakerAsyncHarness]]:
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        ddb.create_table(**create_table_kwargs(TABLE))
        registry = RuntimeResourceRegistry(
            table=boto3.resource("dynamodb", region_name=REGION).Table(TABLE), region=REGION
        )
        clients = SageMakerClients(
            REGION,
            overrides={
                attr: boto3.client(service, region_name=REGION)
                for attr, service in (
                    ("sagemaker", "sagemaker"),
                    ("autoscaling", "application-autoscaling"),
                    ("cloudwatch", "cloudwatch"),
                )
            },
        )
        h = SageMakerAsyncHarness()
        driver = SageMakerAsyncDriver(
            h.settings,
            clients=clients,
            registry=registry,
            driver_registry=h.registry,
            experimental_drivers=("sagemaker-async",),
            sleep=lambda _s: None,
        )
        yield driver, ddb, h


def _rows(ddb: object) -> list[dict]:
    return ddb.scan(TableName=TABLE)["Items"]  # type: ignore[attr-defined]


def test_install_reinstall_observe_delete_on_moto(moto_driver) -> None:
    driver, ddb, h = moto_driver
    spec = h.spec(config={**SM_CONFIG, "instance_types": ["ml.g4dn.xlarge"]})
    plan = driver.plan(spec, Observed(phase="absent"), h.location)
    first = driver.provision(plan)
    assert len(first.created) == 6 and not first.deferred
    rows = _rows(ddb)
    assert len(rows) == 6
    assert {r["PK"]["S"] for r in rows} == {f"TENANT#{PLATFORM_TENANT_ID}"}
    assert {r["service"]["S"] for r in rows} == {"models"}
    target = next(r for r in rows if r["resource_type"]["S"] == "autoscaling_target")
    assert set(target["extra"]["M"]) >= {"service_namespace", "resource_id", "scalable_dimension"}

    again = driver.provision(plan)
    assert not again.created and len(again.already_present) == 6
    record = h.record(spec, plan)
    observed = driver.observe(record)
    assert observed.phase == "ready" and observed.versions == ["1.0.0"]
    assert not driver.plan(spec, observed, h.location).steps
    assert driver.probe(record).health == "healthy"

    sm = boto3.client("sagemaker", region_name=REGION)
    tags = sm.list_tags(
        ResourceArn=sm.describe_endpoint(EndpointName=record.physical_names["endpointName"])[
            "EndpointArn"
        ]
    )
    assert {t["Key"]: t["Value"] for t in tags["Tags"]} == {
        "medialake:deployment": "ml-dev",
        "medialake:resource-owner": "runtime-models",
        "medialake:location": "home",
    }

    result = driver.delete(record)
    assert not result.remaining_registry_rows and len(result.deleted) == 6
    assert not _rows(ddb)
    assert driver.probe(record).health == "absent"
    assert not boto3.client("cloudwatch", region_name=REGION).describe_alarms()["MetricAlarms"]
    aas = boto3.client("application-autoscaling", region_name=REGION)
    assert not aas.describe_scalable_targets(ServiceNamespace="sagemaker")["ScalableTargets"]
    assert not driver.delete(record).remaining_registry_rows  # idempotent
