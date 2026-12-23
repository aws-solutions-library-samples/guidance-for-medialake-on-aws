"""Every EventBridge rule consuming a schema event names the block vocabulary, and only it.

The Schema Service announces a published major as ``BlockVersionPublished`` and a withdrawn
block as ``BlockDeprecated`` / ``BlockArchived``. The record-level ``Schema*`` and
``NamespaceConfigUpdated`` detail-types have no producer for anything a block describes, so a
rule naming them is listening to nothing — and a rule that names the wrong detail-type is
silently unwired, because EventBridge drops an event no pattern matches with no error, no
metric and no DLQ entry to find.

That is exactly how the Entity Service's type catalogs once came to be empty of tenant types:
its rules named only a detail-type the block publish never sent, and a pipeline node failed
with ``404 Relationship type 'mentions' not found or not published`` two hops away.

So the coupling is asserted structurally. The rule is "if it takes a schema event at all, it
takes the block vocabulary and nothing else", not a list of named rules, so a NEW consumer
is covered without anyone remembering this file.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import SchemaService as SchemaSvc
from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.entity_service_stack import EntityServiceStack, EntityServiceStackProps
from tests._consumer_routes import consumer_template

_PUBLISH = SchemaSvc.EventTypes.BLOCK_VERSION_PUBLISHED
_RETIRE = (SchemaSvc.EventTypes.BLOCK_DEPRECATED, SchemaSvc.EventTypes.BLOCK_ARCHIVED)
_VERSION_RETIRE = (
    SchemaSvc.EventTypes.BLOCK_VERSION_DEPRECATED,
    SchemaSvc.EventTypes.BLOCK_VERSION_ARCHIVED,
)
#: The record-level vocabulary no block event uses.
_RETIRED_NAMES = (
    "SchemaCreated",
    "SchemaDefinitionUpdated",
    "SchemaVersionPublished",
    "SchemaDeprecated",
    "SchemaArchived",
    "NamespaceConfigUpdated",
)


def _schema_publish_rules(template: Template) -> dict[str, list[str]]:
    """``{logical_id: [detail types]}`` for every rule that takes a schema event.

    Selected by "mentions a block publish or any record-level schema detail-type" rather than
    by name, so a rule that names only the wrong vocabulary is still FOUND and then judged.
    """
    found: dict[str, list[str]] = {}
    for logical_id, resource in template.find_resources("AWS::Events::Rule").items():
        pattern = resource.get("Properties", {}).get("EventPattern", {})
        # Tokens/intrinsics can appear around the source; the detail-type list is literal.
        detail_types = pattern.get("detail-type") or []
        if not isinstance(detail_types, list):
            continue
        literal = [d for d in detail_types if isinstance(d, str)]
        if _PUBLISH in literal or any(name in literal for name in _RETIRED_NAMES):
            found[logical_id] = literal
    return found


@pytest.fixture(scope="module")
def entity_rules():
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = EntityServiceStack(
        app,
        "Entity-dev",
        props=EntityServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=env,
    )
    return _schema_publish_rules(consumer_template(Template.from_stack(stack)))


def test_the_selector_finds_the_entity_service_rules(entity_rules):
    """Guards the guard: an empty selection would make every assertion below vacuous.

    Three rules consume a schema publish in this stack — the read-plane display refresh, the
    ENTITYTYPE#/RELTYPE# type catalog, and the entity-view drift plane.
    """
    assert len(entity_rules) >= 3, json.dumps(entity_rules, indent=2)


def test_every_consumer_takes_the_block_publish(entity_rules):
    offenders = {lid: types for lid, types in entity_rules.items() if _PUBLISH not in types}
    assert not offenders, json.dumps(offenders, indent=2)


def test_no_consumer_names_the_record_level_vocabulary(entity_rules):
    offenders = {
        lid: [t for t in types if t in _RETIRED_NAMES]
        for lid, types in entity_rules.items()
        if any(t in _RETIRED_NAMES for t in types)
    }
    assert not offenders, json.dumps(offenders, indent=2)


def test_a_consumer_that_takes_one_block_retire_takes_both(entity_rules):
    """Asymmetry leaves a withdrawn block served by a projection that never heard."""
    offenders = {
        lid: types
        for lid, types in entity_rules.items()
        if any(t in types for t in _RETIRE) and not all(t in types for t in _RETIRE)
    }
    assert not offenders, json.dumps(offenders, indent=2)


def test_only_the_type_catalog_takes_the_version_retires(entity_rules):
    """``BlockVersionDeprecated`` / ``BlockVersionArchived`` retire ONE major while the block
    stays in service. The type catalog takes them to move ``resolvable_major``; the read plane
    and the drift plane have nothing to do and must not fan out on them."""
    takers = {
        lid for lid, types in entity_rules.items() if any(t in types for t in _VERSION_RETIRE)
    }
    assert takers, "the type catalog no longer demotes a retired major"
    assert all("SchemaTypeEventsRule" in lid for lid in takers), sorted(takers)
    for lid in takers:
        assert all(t in entity_rules[lid] for t in _VERSION_RETIRE), lid


def test_the_asset_eligibility_rule_takes_the_block_publish_and_settings_only():
    """The asset stack's one schema consumer: the namespace rows (lane eligibility and the
    asset indexer's named and loose keys). A settings change moves the loose-blob switch."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=env,
    )
    stack = AssetServiceStack(
        app,
        "Asset-dev",
        props=AssetServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=env,
    )
    rules = _schema_publish_rules(consumer_template(Template.from_stack(stack)))
    assert rules, "no schema rule found in the asset stack"
    for logical_id, types in rules.items():
        assert types == [_PUBLISH, "BlockSettingsUpdated"], f"{logical_id}: {types}"
