"""One stack, one prefix — the invariant behind the DynamoDB prefix split-brain fix.

DynamoDB table names used to be the only resources that ignored the
``resource_prefix`` their stack was constructed with: ``DynamoDBTableProps``
read the prefix from ConfigManager instead, so a synth could emit two
different prefixes at once (Lambdas ``mlake-dev-*`` next to tables
``<prefix>-dev-*``), and a table's SSM parameter path could disagree with its
own name.

These tests synth a real service stack under a DELIBERATELY non-default
prefix and assert every named resource in it — tables, Lambdas, and SSM
parameter paths — carries that prefix. They fail if any construct falls back
to on-disk config for naming, which also guards against prefix-fragile tests
that only pass when the local ``deploy-config.yaml`` happens to match.
"""

import os

import pytest
from aws_cdk import App, Environment, assertions

from stacks.dashboard_service_stack import DashboardServiceStack, DashboardServiceStackProps

# A prefix no deploy-config.yaml plausibly uses. If any resource name below
# comes out with a different prefix, some construct is reading config instead
# of the caller's value.
_PREFIX = "prefixprobe"
_ENV = "dev"


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create symlink so 'backend/src/...' resolves from CWD."""
    symlink_path = os.path.join(os.getcwd(), "backend")
    created = False
    if not os.path.exists(symlink_path):
        os.makedirs(symlink_path, exist_ok=True)
        src_symlink = os.path.join(symlink_path, "src")
        if not os.path.exists(src_symlink):
            os.symlink(os.path.join("..", "..", "backend", "src"), src_symlink)
            created = True
    yield
    if created:
        src_symlink = os.path.join(symlink_path, "src")
        if os.path.islink(src_symlink):
            os.unlink(src_symlink)
        if os.path.isdir(symlink_path) and not os.listdir(symlink_path):
            os.rmdir(symlink_path)


@pytest.fixture(scope="module")
def template():
    app = App()
    stack = DashboardServiceStack(
        app,
        "PrefixProbeDashboard",
        props=DashboardServiceStackProps(
            environment=_ENV,
            resource_prefix=_PREFIX,
            event_bus_name=f"{_PREFIX}-{_ENV}-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


class TestOnePrefixPerStack:
    """Every named resource in a stack SHALL share the stack's resource_prefix."""

    def test_tables_carry_the_stack_prefix(self, template):
        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        assert tables, "expected at least one table in the probe stack"
        for logical_id, table in tables.items():
            name = table.get("Properties", {}).get("TableName", "")
            assert name.startswith(f"{_PREFIX}-{_ENV}-"), (
                f"{logical_id}: table name {name!r} does not carry the stack prefix "
                f"{_PREFIX!r} — a construct is reading ConfigManager for naming"
            )

    def test_lambdas_carry_the_stack_prefix(self, template):
        lambdas = template.find_resources("AWS::Lambda::Function")
        named = {
            lid: fn.get("Properties", {}).get("FunctionName")
            for lid, fn in lambdas.items()
            if isinstance(fn.get("Properties", {}).get("FunctionName"), str)
        }
        assert named, "expected at least one explicitly named Lambda"
        for logical_id, name in named.items():
            assert name.startswith(f"{_PREFIX}-{_ENV}-"), (
                f"{logical_id}: Lambda name {name!r} does not carry the stack prefix"
            )

    def test_ssm_paths_carry_the_stack_prefix(self, template):
        params = template.find_resources("AWS::SSM::Parameter")
        named = {
            lid: p.get("Properties", {}).get("Name")
            for lid, p in params.items()
            if isinstance(p.get("Properties", {}).get("Name"), str)
        }
        assert named, "expected at least one SSM parameter"
        for logical_id, name in named.items():
            assert name.startswith(f"/{_PREFIX}/{_ENV}/"), (
                f"{logical_id}: SSM path {name!r} does not carry the stack prefix"
            )

    def test_table_name_and_its_ssm_path_agree(self, template):
        """The split-brain regression check: a table's SSM parameter publishes

        the table under the SAME prefix the table name carries."""
        params = template.find_resources("AWS::SSM::Parameter")
        table_name_params = [
            p.get("Properties", {})
            for p in params.values()
            if str(p.get("Properties", {}).get("Name", "")).endswith("/table-name")
        ]
        assert table_name_params, "expected a /table-name SSM parameter"
        for props in table_name_params:
            path = props["Name"]
            value = props.get("Value")
            assert path.startswith(f"/{_PREFIX}/"), path
            if isinstance(value, str):
                assert value.startswith(f"{_PREFIX}-"), (
                    f"SSM path {path!r} publishes table {value!r}: prefixes disagree"
                )
