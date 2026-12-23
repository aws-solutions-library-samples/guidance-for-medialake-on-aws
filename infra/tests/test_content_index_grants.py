"""The per-tenant content index plane as deployed (design 7.4-7.8).

Pins what a static read of one side cannot see: the FGAC category the reconciler runs as
carries the two grants whose absence was silent on a live cluster (``.tasks`` read and
``_search_shards``), the alarm metric names equal the strings the worker publishes, the
infra name prefixes equal the runtime ones, and the indexes stack builds one plane per
family with the schema read only where the family derives from blocks.
"""

from __future__ import annotations

import ast
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from aws_cdk import App, Environment, assertions

from constants import ContentIndex

_REPO = Path(__file__).resolve().parents[2]
_LAYER = _REPO / "layers" / "shared-utilities" / "python"
_LOGIC = _REPO / "backend" / "src" / "indexes" / "workers" / "content_index_reconcile" / "logic.py"

RESOURCE_PREFIX = "ml2"
ENVIRONMENT = "dev"


def _module_constants(path: Path) -> dict[str, Any]:
    constants: dict[str, Any] = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = node.value.value
    return constants


class TestConstants:
    def test_name_prefixes_equal_the_runtime_module(self) -> None:
        sys.path.insert(0, str(_LAYER))
        try:
            from shared_utilities import content_indexes
        finally:
            sys.path.remove(str(_LAYER))
        assert content_indexes.NAME_PREFIXES == ContentIndex.NAME_PREFIXES

    def test_erasure_owners_equal_the_runtime_module(self) -> None:
        sys.path.insert(0, str(_LAYER))
        try:
            from shared_utilities import tenant_index
        finally:
            sys.path.remove(str(_LAYER))
        assert {
            family.value: owner for family, owner in tenant_index.ERASURE_OWNERS.items()
        } == ContentIndex.ERASURE_OWNERS
        assert tenant_index.ERASURE_ACK_TRIGGER == ContentIndex.OWNER_ACK_DETAIL_TYPE

    def test_auto_create_excludes_every_prefix(self) -> None:
        assert ContentIndex.AUTO_CREATE_INDEX == "-assets_*,-segments_*,-entities_*,-vectors_*,+*"

    def test_alarm_metrics_equal_what_the_worker_publishes(self) -> None:
        worker = _module_constants(_LOGIC)
        assert worker["CAPACITY_REFUSED_METRIC"] == ContentIndex.METRIC_REFUSED_CAPACITY
        assert worker["TOTAL_FIELDS_REFUSED_METRIC"] == ContentIndex.METRIC_TOTAL_FIELDS_REFUSED
        assert worker["PENDING_SCHEMAS_AGE_METRIC"] == ContentIndex.METRIC_PENDING_SCHEMAS_AGE
        assert worker["MAPPED_FIELDS_METRIC"] == ContentIndex.METRIC_MAPPED_FIELDS

    def test_the_tenant_budget_is_what_is_left(self) -> None:
        assert ContentIndex.tenant_field_budget("assets") == 11300
        assert ContentIndex.tenant_field_budget("entities") == 11500


@cache
def _category() -> dict[str, Any]:
    """The ``indexes-reconcile`` category as the provisioner receives it."""
    from constructs.data.search_platform import OpenSearchCategory  # noqa: F401
    from stacks.data_plane_stack import DataPlaneStack  # noqa: F401 - import proves it loads

    source = (_REPO / "infra" / "stacks" / "data_plane_stack.py").read_text()
    assert "ContentIndexConst.CATEGORY_INDEXES_RECONCILE" in source
    return {
        "allowed_actions": list(ContentIndex.RECONCILE_ALLOWED_ACTIONS),
        "cluster_permissions": list(ContentIndex.RECONCILE_CLUSTER_PERMISSIONS),
        "read_only_index_patterns": list(ContentIndex.RECONCILE_TASK_RESULT_PATTERNS),
        "index_patterns": ContentIndex.all_patterns(),
    }


class TestReconcileCategory:
    def test_backfills_can_resolve_their_slices(self) -> None:
        assert "indices:admin/shards/search_shards" in _category()["allowed_actions"]

    def test_completed_tasks_can_be_read_back(self) -> None:
        assert _category()["read_only_index_patterns"] == [".tasks"]

    def test_never_manage(self) -> None:
        assert "manage" not in _category()["allowed_actions"]

    def test_covers_every_family(self) -> None:
        assert _category()["index_patterns"] == [
            "assets_*",
            "segments_*",
            "entities_*",
            "vectors_*",
        ]


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    from stacks.index_service_stack import IndexServiceStack, IndexServiceStackProps

    stack = IndexServiceStack(
        App(),
        "IdxContentIndexStack",
        props=IndexServiceStackProps(
            environment=ENVIRONMENT,
            resource_prefix=RESOURCE_PREFIX,
            event_bus_name=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _functions(template: assertions.Template) -> dict[str, dict[str, Any]]:
    return {
        props["Properties"].get("FunctionName", logical): props["Properties"]
        for logical, props in template.find_resources("AWS::Lambda::Function").items()
    }


def _named(functions: dict[str, Any], suffix: str) -> dict[str, Any]:
    [match] = [props for name, props in functions.items() if str(name).endswith(suffix)]
    return match


class TestIndexesStack:
    @pytest.mark.parametrize("family", ContentIndex.FAMILIES)
    def test_one_fifo_queue_per_family(self, template: assertions.Template, family: str) -> None:
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": f"{RESOURCE_PREFIX}-{ENVIRONMENT}-{family}-reconcile.fifo",
                "FifoQueue": True,
                "ContentBasedDeduplication": False,
            },
        )

    @pytest.mark.parametrize("family", ContentIndex.FAMILIES)
    def test_the_reconciler_knows_its_family(
        self, template: assertions.Template, family: str
    ) -> None:
        functions = _functions(template)
        env = _named(functions, f"{family}-reconcile-index")["Environment"]["Variables"]
        assert env[ContentIndex.ENV_FAMILY] == family
        assert ("PLATFORM_API_BASE_URL" in env) is (family in ContentIndex.SCHEMA_DERIVED_FAMILIES)

    def test_only_schema_derived_families_follow_publishes(
        self, template: assertions.Template
    ) -> None:
        rules = template.find_resources(
            "AWS::Events::Rule",
            {
                "Properties": {
                    "EventPattern": {
                        # A publish, and an index setting changed in place.
                        "detail-type": ["BlockVersionPublished", "BlockSettingsUpdated"]
                    }
                }
            },
        )
        assert len(rules) == len(ContentIndex.SCHEMA_DERIVED_FAMILIES)

    def test_index_deletion_waits_for_each_owners_ack(self, template: assertions.Template) -> None:
        rules = template.find_resources(
            "AWS::Events::Rule",
            {"Properties": {"EventPattern": {"detail-type": ["TenantDataErased"]}}},
        )
        patterns = [r["Properties"]["EventPattern"] for r in rules.values()]
        # One rule per owned family (assets, entities); vectors have no owner to wait for.
        assert sorted((p["source"][0], p["detail"]["domain"][0]) for p in patterns) == sorted(
            ContentIndex.ERASURE_OWNERS.values()
        )

    def test_three_baseline_resources(self, template: assertions.Template) -> None:
        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        families = sorted(
            r["Properties"]["Family"] for r in resources.values() if "Family" in r["Properties"]
        )
        assert families == sorted(ContentIndex.FAMILIES)
        assert all(
            r["Properties"][ContentIndex.FINGERPRINT_PROPERTY]
            for r in resources.values()
            if "Family" in r["Properties"]
        )

    def test_vectors_have_no_pending_schemas_alarm(self, template: assertions.Template) -> None:
        names = {
            a["Properties"]["AlarmName"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if isinstance(a["Properties"].get("AlarmName"), str)
        }
        prefix = f"{RESOURCE_PREFIX}-{ENVIRONMENT}"
        assert f"{prefix}-assets-index-pending-schemas" in names
        assert f"{prefix}-entities-index-pending-schemas" in names
        assert f"{prefix}-vectors-index-pending-schemas" not in names


class TestRouterFailureDestination:
    def test_a_failed_router_run_lands_in_a_dlq(self, template: assertions.Template) -> None:
        """A tombstone trigger that the router failed to forward must not vanish."""
        configs = {
            logical: res["Properties"]
            for logical, res in template.find_resources("AWS::Lambda::EventInvokeConfig").items()
            if "ReconcileRouterFn" in logical
        }
        assert len(configs) == len(ContentIndex.FAMILIES), list(configs)
        queues = template.find_resources("AWS::SQS::Queue")
        for props in configs.values():
            assert props["MaximumRetryAttempts"] == 2
            target = props["DestinationConfig"]["OnFailure"]["Destination"]["Fn::GetAtt"][0]
            assert queues[target]["Properties"]["QueueName"].endswith("-dlq")
