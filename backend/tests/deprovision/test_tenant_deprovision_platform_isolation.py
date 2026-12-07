"""Tenant deprovision cannot reach deployment-wide (PLATFORM) model resources.

The SageMaker models, endpoint configs,
endpoints, scaling targets and alarms the models service runs are owned by the
reserved ``PLATFORM`` tenant (``PK = TENANT#PLATFORM`` in ``models-runtime``) and
serve EVERY tenant. Deprovisioning one tenant must leave every one of them — row and
resource — in place; deleting them would take inference down for everyone else.

How tenant deprovision selects rows today, which is what these tests pin:

* The deployment-wide sweeper (``deprovision/sweeper``) is NOT a tenant path: it is
  invoked only by the DeprovisionStack's Delete-time custom resource (or on demand)
  and scans whole tables. No tenant-deprovision or erasure worker imports it.
* The tenant-deprovision / erasure workers address data by the tenant's own
  partition key (``TENANT#{tenant_id}``) — a Query on that PK or a keyed delete.
  The only one that touches the runtime registry
  (``entities/workers/erasure/index_erasure.py``) calls
  ``RuntimeResourceRegistry.deregister(tenant_id=<the tenant>, ...)``, which builds
  the key from that tenant. A real tenant can never hold a reserved id, so neither
  shape can produce ``TENANT#PLATFORM``.

So the guarantee is two-part and both parts are tested: structurally, no tenant
path can reach the sweeper, the models-runtime table, or the PLATFORM sentinel; and
behaviourally, the tenant-keyed primitives they use leave every PLATFORM row and
every live SageMaker / Application Auto Scaling / CloudWatch resource untouched
(moto implements all three services, so no fakes are needed here).
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

from shared_utilities.reserved_tenants import PLATFORM_TENANT_ID, is_reserved_tenant_id
from shared_utilities.runtime_registry import (
    ResourceType,
    RuntimeResourceRegistry,
    build_tenant_pk,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
REGION = "us-east-1"
TENANT_X = "t-01hx7tenantx"

#: Every tenant-scoped erasure entry point: the TenantDeletionRequested subscribers
#: and the per-domain erasure workers.
TENANT_PATH_DIRS = sorted(
    p
    for p in BACKEND_SRC.glob("*/workers/*")
    if p.is_dir() and (p.name == "deprovision_tenant" or "erasure" in p.name)
)

#: What a tenant path must never touch.
FORBIDDEN_MODULES = {"shared_utilities.resource_sweeper", "shared_utilities.reserved_tenants"}
FORBIDDEN_NAMES = {
    "sweep_tables",
    "sweep_items",
    "scan_runtime_resources",
    "verify_tables",
    "ResourceDeleter",
    "PLATFORM_TENANT_ID",
    "register_platform",
    "deregister_platform",
}
FORBIDDEN_STRINGS = ("models-runtime", "MODELS_RUNTIME_TABLE_NAME")


def _load_table_schema():
    """The real models-runtime schema (stdlib-only module, loaded by path)."""
    path = BACKEND_SRC / "models" / "runtime" / "infra" / "table_schema.py"
    spec = importlib.util.spec_from_file_location("_models_runtime_table_schema", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Structural: no tenant path can reach the PLATFORM rows
# ---------------------------------------------------------------------------


class TestNoTenantPathReachesPlatformRows:
    def test_the_tenant_paths_were_found(self):
        """A glob that silently matched nothing would make every check below vacuous."""
        names = {p.relative_to(BACKEND_SRC).as_posix() for p in TENANT_PATH_DIRS}
        assert "entities/workers/erasure" in names
        assert len(names) >= 5, names

    @pytest.mark.parametrize(
        "path",
        [
            f
            for d in TENANT_PATH_DIRS
            for f in sorted(d.rglob("*.py"))
            if "__pycache__" not in f.parts
        ],
        ids=lambda p: p.relative_to(BACKEND_SRC).as_posix(),
    )
    def test_module_cannot_enumerate_or_address_platform_rows(self, path: pathlib.Path):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
            a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
        }
        names = (
            {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
            | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
            | {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        )
        assert not (imported & FORBIDDEN_MODULES), imported & FORBIDDEN_MODULES
        assert not (names & FORBIDDEN_NAMES), names & FORBIDDEN_NAMES
        assert not [s for s in FORBIDDEN_STRINGS if s in text]

        # Every registry deregistration is keyed by a tenant_id that is not a
        # reserved literal — i.e. by the tenant being erased.
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "deregister"
            ):
                continue
            tenant_kw = next((k for k in node.keywords if k.arg == "tenant_id"), None)
            assert tenant_kw is not None, f"{path}:{node.lineno} deregister without tenant_id"
            if isinstance(tenant_kw.value, ast.Constant):
                assert not is_reserved_tenant_id(str(tenant_kw.value.value)), (
                    f"{path}:{node.lineno} deregisters under a reserved tenant"
                )


# ---------------------------------------------------------------------------
# Behavioural: tenant-keyed primitives leave every PLATFORM row and resource
# ---------------------------------------------------------------------------


def _provision_platform_models(n: int = 2) -> list[dict[str, str]]:
    """Create ``n`` live endpoint stacks (moto) and return their names."""
    iam = boto3.client("iam", region_name=REGION)
    role = iam.create_role(RoleName="ml2-dev-model-exec", AssumeRolePolicyDocument="{}")["Role"][
        "Arn"
    ]
    sm = boto3.client("sagemaker", region_name=REGION)
    aas = boto3.client("application-autoscaling", region_name=REGION)
    cw = boto3.client("cloudwatch", region_name=REGION)
    stacks = []
    for i in range(n):
        names = {
            "model": f"ml2-dev-model-m{i}",
            "config": f"ml2-dev-model-m{i}-cfg",
            "endpoint": f"ml2-dev-model-m{i}-ep",
            "alarm": f"ml2-dev-model-m{i}-5xx",
        }
        names["resource_id"] = f"endpoint/{names['endpoint']}/variant/AllTraffic"
        sm.create_model(
            ModelName=names["model"],
            ExecutionRoleArn=role,
            PrimaryContainer={"Image": "123456789012.dkr.ecr.us-east-1.amazonaws.com/x:1"},
        )
        sm.create_endpoint_config(
            EndpointConfigName=names["config"],
            ProductionVariants=[
                {
                    "VariantName": "AllTraffic",
                    "ModelName": names["model"],
                    "InitialInstanceCount": 1,
                    "InstanceType": "ml.g4dn.xlarge",
                }
            ],
        )
        sm.create_endpoint(EndpointName=names["endpoint"], EndpointConfigName=names["config"])
        aas.register_scalable_target(
            ServiceNamespace="sagemaker",
            ResourceId=names["resource_id"],
            ScalableDimension="sagemaker:variant:DesiredInstanceCount",
            MinCapacity=1,
            MaxCapacity=2,
        )
        cw.put_metric_alarm(
            AlarmName=names["alarm"],
            MetricName="Invocation5XXErrors",
            Namespace="AWS/SageMaker",
            Statistic="Sum",
            Period=60,
            EvaluationPeriods=1,
            Threshold=1,
            ComparisonOperator="GreaterThanOrEqualToThreshold",
        )
        stacks.append(names)
    return stacks


def _platform_rows(stack: dict[str, str]) -> list[tuple[ResourceType, str, dict]]:
    return [
        (ResourceType.CLOUDWATCH_ALARM, stack["alarm"], {}),
        (
            ResourceType.AUTOSCALING_TARGET,
            stack["resource_id"],
            {
                "service_namespace": "sagemaker",
                "resource_id": stack["resource_id"],
                "scalable_dimension": "sagemaker:variant:DesiredInstanceCount",
            },
        ),
        (ResourceType.SAGEMAKER_ENDPOINT, stack["endpoint"], {}),
        (ResourceType.SAGEMAKER_ENDPOINT_CONFIG, stack["config"], {}),
        (ResourceType.SAGEMAKER_MODEL, stack["model"], {}),
    ]


def _live_model_resources() -> dict[str, set[str]]:
    sm = boto3.client("sagemaker", region_name=REGION)
    aas = boto3.client("application-autoscaling", region_name=REGION)
    cw = boto3.client("cloudwatch", region_name=REGION)
    return {
        "endpoints": {e["EndpointName"] for e in sm.list_endpoints()["Endpoints"]},
        "configs": {c["EndpointConfigName"] for c in sm.list_endpoint_configs()["EndpointConfigs"]},
        "models": {m["ModelName"] for m in sm.list_models()["Models"]},
        "targets": {
            t["ResourceId"]
            for t in aas.describe_scalable_targets(ServiceNamespace="sagemaker")["ScalableTargets"]
        },
        "alarms": {a["AlarmName"] for a in cw.describe_alarms()["MetricAlarms"]},
    }


@mock_aws
class TestTenantDeprovisionLeavesPlatformModels:
    def _setup(self):
        schema = _load_table_schema()
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(**schema.create_table_kwargs("ml2-dev-models-runtime"))
        registry = RuntimeResourceRegistry(table=table, region=REGION)
        stacks = _provision_platform_models()
        for stack in stacks:
            for resource_type, physical_id, extra in _platform_rows(stack):
                registry.register_platform(
                    service="models",
                    resource_type=resource_type,
                    physical_id=physical_id,
                    account_id="123456789012",
                    extra=extra,
                )
        # Tenant X owns a runtime row of its own in the same table.
        registry.register(
            tenant_id=TENANT_X,
            service="models",
            resource_type=ResourceType.CLOUDWATCH_ALARM,
            physical_id="ml2-dev-model-t-x-quota",
        )
        return table, registry, stacks

    @staticmethod
    def _platform_keys(table) -> set[tuple[str, str]]:
        return {
            (i["PK"], i["SK"])
            for i in table.scan()["Items"]
            if i["PK"] == build_tenant_pk(PLATFORM_TENANT_ID)
        }

    def test_tenant_partition_query_never_returns_platform_rows(self):
        """The enumeration shape every tenant-deprovision worker uses."""
        table, _registry, _stacks = self._setup()
        rows = table.query(KeyConditionExpression=Key("PK").eq(build_tenant_pk(TENANT_X)))["Items"]
        assert [r["physical_id"] for r in rows] == ["ml2-dev-model-t-x-quota"]
        assert all(r["tenant_id"] == TENANT_X for r in rows)

    def test_deprovisioning_tenant_x_leaves_every_platform_row_and_resource(self):
        table, registry, stacks = self._setup()
        platform_before = self._platform_keys(table)
        live_before = _live_model_resources()
        assert len(platform_before) == 5 * len(stacks)

        # Deprovision tenant X the only way a tenant path can: enumerate its own
        # partition and deregister by its own tenant id — then, adversarially,
        # also try to deregister every PLATFORM physical id UNDER tenant X (what a
        # bug passing the wrong owner would do).
        own = table.query(KeyConditionExpression=Key("PK").eq(build_tenant_pk(TENANT_X)))["Items"]
        for row in own:
            registry.deregister(
                tenant_id=TENANT_X,
                service=row["service"],
                resource_type=row["resource_type"],
                physical_id=row["physical_id"],
            )
        for stack in stacks:
            for resource_type, physical_id, _extra in _platform_rows(stack):
                registry.deregister(
                    tenant_id=TENANT_X,
                    service="models",
                    resource_type=resource_type,
                    physical_id=physical_id,
                )

        assert (
            table.query(KeyConditionExpression=Key("PK").eq(build_tenant_pk(TENANT_X)))["Items"]
            == []
        )
        assert self._platform_keys(table) == platform_before
        assert _live_model_resources() == live_before
        for stack in stacks:
            assert stack["endpoint"] in live_before["endpoints"]
            assert stack["resource_id"] in live_before["targets"]

    @pytest.mark.parametrize("spelling", ["platform", "Platform", " PLATFORM "])
    def test_every_spelling_of_platform_is_reserved(self, spelling):
        """The reserved-id check a tenant-id validator relies on covers every casing."""
        assert is_reserved_tenant_id(spelling)
