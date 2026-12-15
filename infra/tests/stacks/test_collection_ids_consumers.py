"""The Assets and Entities consumers of ``CollectionItemAdded`` and ``CollectionItemRemoved``.

Each domain keeps its own copy of the collections that hold a record (collections redesign,
T1.9). The rule routes only that domain's item kinds, the queue feeds one worker, and the
worker may send to its indexer's queue.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps
from tests._consumer_routes import consumer_rules, consumer_template
from tests.stacks.test_entity_service_stack import _create_stack as _entity_stack

_ITEM_TYPES = ["CollectionItemAdded", "CollectionItemRemoved"]


@pytest.fixture(scope="module")
def assets_template() -> Template:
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
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events"
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def entities_template() -> Template:
    return _entity_stack()


def _rule_patterns(template: Template, fragment: str) -> list[dict]:
    return [
        rule["Properties"]["EventPattern"]
        for lid, rule in consumer_rules(template).items()
        if fragment in lid
    ]


def _function_ids(template: Template, fragment: str) -> list[str]:
    return [lid for lid in template.find_resources("AWS::Lambda::Function") if fragment in lid]


def _env_of(template: Template, fragment: str) -> dict:
    (fn,) = (
        fn
        for lid, fn in template.find_resources("AWS::Lambda::Function").items()
        if fragment in lid
    )
    return fn["Properties"]["Environment"]["Variables"]


class TestAssets:
    def test_the_rule_routes_asset_and_segment_items_only(self, assets_template):
        (pattern,) = _rule_patterns(assets_template, "CollectionItemEventsRule")
        assert pattern["source"] == ["media-lake.collections"]
        assert pattern["detail-type"] == _ITEM_TYPES
        assert pattern["detail"] == {"kind": ["asset", "asset_segment"]}

    def test_a_worker_and_its_queue_exist(self, assets_template):
        assert _function_ids(assets_template, "CollectionIdsFn")
        queues = assets_template.find_resources("AWS::SQS::Queue")
        assert [lid for lid in queues if "CollectionIds" in lid]

    def test_the_worker_sends_rebuilds_to_the_asset_indexer_queue(self, assets_template):
        env = _env_of(assets_template, "CollectionIdsFn")
        assert "INDEX_QUEUE_URL" in env
        assert json.dumps(env["INDEX_QUEUE_URL"]).count("IndexAssets") >= 1


class TestEntities:
    def test_the_rule_routes_entity_items_only(self, entities_template):
        (pattern,) = _rule_patterns(entities_template, "CollectionItemEventsRule")
        assert pattern["source"] == ["media-lake.collections"]
        assert pattern["detail-type"] == _ITEM_TYPES
        assert pattern["detail"] == {"kind": ["entity"]}

    def test_a_worker_and_its_queue_exist(self, entities_template):
        assert _function_ids(entities_template, "EntityCollectionIdsFn")
        queues = entities_template.find_resources("AWS::SQS::Queue")
        assert [lid for lid in queues if "EntityCollectionIds" in lid]

    def test_the_worker_sends_rebuilds_to_the_entity_indexer_queue(self, entities_template):
        env = _env_of(entities_template, "EntityCollectionIdsFn")
        assert "INDEX_QUEUE_URL" in env
        assert json.dumps(env["INDEX_QUEUE_URL"]).count("IndexEntities") >= 1
