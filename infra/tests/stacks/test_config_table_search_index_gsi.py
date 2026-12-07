"""The config table must declare every GSI the Indexes domain queries.

This is an agreement test, not a restatement: it reads the index name out of
``SearchIndexRepository`` and asserts the synthesized ConfigTable declares it.
Nothing else connects the two — the repository names a GSI in a string, the
table declares one in CDK, and neither side fails at build time when they
disagree.

The failure mode this pins down is silent and remote from its cause. Every
search-index write (bootstrap seeder included) stamps ``GSI1PK``/``GSI1SK``, so
the data looks correct in the table; only a *type-filtered read* touches the
index. On this deployment the first such read was the ``store-embeddings``
node's modality resolution, three services downstream, which surfaced as
"resolving the default vector index for 'image' failed: The table does not have
the specified index: GSI1" — after the embedding had already been generated and
paid for.
"""

from __future__ import annotations

import re
from pathlib import Path

from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.config_service_stack import ConfigServiceStack, ConfigServiceStackProps

#: The construct builds tables with ``TableV2``, which synthesizes to
#: ``AWS::DynamoDB::GlobalTable`` — NOT ``::Table``. Asserting against ``::Table``
#: silently finds zero resources and passes every "is it declared" check.
_TABLE_TYPE = "AWS::DynamoDB::GlobalTable"

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REPOSITORY = _REPO_ROOT / "backend" / "src" / "indexes" / "infra" / "repositories.py"


def _index_names_the_repository_queries() -> set[str]:
    """GSI names ``SearchIndexRepository`` passes to DynamoDB as ``IndexName``.

    Parsed from the source rather than imported: the repository module imports
    the Lambda layer's shared utilities, which are not on the infra test path.
    """
    source = _REPOSITORY.read_text()
    return set(re.findall(r"""IndexName["']\]\s*=\s*["']([A-Za-z0-9_]+)["']""", source))


def _config_table_gsi_names() -> set[str]:
    app = App()
    stack = ConfigServiceStack(
        app,
        "ml2-dev-ConfigServiceStack",
        props=ConfigServiceStackProps(
            environment="dev",
            resource_prefix="ml2",
            event_bus_name="ml2-dev-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    template = Template.from_stack(stack)
    names: set[str] = set()
    for table in template.find_resources(_TABLE_TYPE).values():
        properties = table.get("Properties", {})
        # The prefix comes from deploy-config.yaml, not the prop, so match on the
        # suffix rather than pinning a prefix this test does not control.
        if not str(properties.get("TableName", "")).endswith("-dev-config"):
            continue
        for gsi in properties.get("GlobalSecondaryIndexes", []) or []:
            names.add(gsi["IndexName"])
    return names


def test_the_repository_actually_names_an_index() -> None:
    """Guard the parse: a silent zero would make the next test vacuous."""
    assert _index_names_the_repository_queries(), (
        "parsed no IndexName out of SearchIndexRepository — the parse broke, "
        "so the agreement below is no longer being checked"
    )


def test_config_table_declares_every_gsi_the_index_repository_queries() -> None:
    declared = _config_table_gsi_names()
    queried = _index_names_the_repository_queries()
    missing = queried - declared
    assert not missing, (
        f"SearchIndexRepository queries {sorted(missing)} on the config table, but "
        f"the table declares {sorted(declared)}. A type-filtered list or a modality "
        "resolve will fail with 'The table does not have the specified index'."
    )


def test_gsi1_uses_the_key_names_every_write_stamps() -> None:
    """The keys are written by the seeder and every repository write as
    ``GSI1PK``/``GSI1SK``; a differently-keyed GSI1 would index nothing and
    resolve to "no index for this modality" rather than to an error."""
    app = App()
    stack = ConfigServiceStack(
        app,
        "ml2-dev-ConfigServiceStack",
        props=ConfigServiceStackProps(
            environment="dev",
            resource_prefix="ml2",
            event_bus_name="ml2-dev-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    template = Template.from_stack(stack)

    gsi1 = None
    for table in template.find_resources(_TABLE_TYPE).values():
        properties = table.get("Properties", {})
        # The prefix comes from deploy-config.yaml, not the prop, so match on the
        # suffix rather than pinning a prefix this test does not control.
        if not str(properties.get("TableName", "")).endswith("-dev-config"):
            continue
        for candidate in properties.get("GlobalSecondaryIndexes", []) or []:
            if candidate["IndexName"] == "GSI1":
                gsi1 = candidate

    assert gsi1 is not None, "config table declares no GSI1"
    keys = {k["KeyType"]: k["AttributeName"] for k in gsi1["KeySchema"]}
    assert keys["HASH"] == "GSI1PK"
    assert keys["RANGE"] == "GSI1SK"
