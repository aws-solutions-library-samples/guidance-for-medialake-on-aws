"""Entity provenance follow-ups.

* the projection verifier Lambda, its environment, layers, network and invoke grant;
* lifecycle events (Trashed / Restored / Purging / Purged) reach the projections that
  must reconcile them, and only those;
* the Activity read/write aliases exist and reach every function that uses the index;
* the relationship and asset-link mappings carry the lifecycle status as keyword.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import NeptuneGraph
from constants import OpenSearch as Os
from stacks.entity_service_stack import EntityServiceStack, EntityServiceStackProps
from tests._consumer_routes import consumer_template

_STACKS = Path(__file__).resolve().parents[2] / "stacks"
_LIFECYCLE = {"EntityTrashed", "EntityRestored", "EntityPurging"}


@pytest.fixture(scope="module")
def template() -> Template:
    stack = EntityServiceStack(
        App(),
        "Entity-dev",
        props=EntityServiceStackProps(
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    # App-bus consumers are EventsV2 subscribers in the synth Region; the view shows each
    # as the classic rule it replaced, so routing assertions hold for both forms.
    return consumer_template(Template.from_stack(stack))


def _functions(template: Template) -> dict[str, dict]:
    return {
        logical: res["Properties"]
        for logical, res in template.find_resources("AWS::Lambda::Function").items()
    }


#: Function → a phrase from its description, which is stable where logical ids carry a
#: construct-path hash.
_DESCRIPTIONS = {
    "verifier": "Projection verifier",
    "relay": "Activity relay — publishes",
    "sweeper": "Activity relay sweeper",
    "purge": "Deletes a purged entity's Activity",
    "erasure": "Identity Erasure Worker",
    "types": "Project Schema Types Worker",
}


def _function(template: Template, key: str) -> tuple[str, dict]:
    phrase = _DESCRIPTIONS[key]
    matches = [
        (n, p) for n, p in _functions(template).items() if phrase in p.get("Description", "")
    ]
    assert len(matches) == 1, (key, [n for n, _ in matches])
    return matches[0]


def _flat(resource) -> str:
    return json.dumps(resource, sort_keys=True)


def _env(props: dict) -> dict:
    return props.get("Environment", {}).get("Variables", {})


def _rule_types(template: Template, logical_prefix: str) -> set[str]:
    rules = [
        r["Properties"]
        for n, r in template.find_resources("AWS::Events::Rule").items()
        if n.startswith(logical_prefix)
    ]
    assert len(rules) == 1, logical_prefix
    return set(rules[0]["EventPattern"]["detail-type"])


def _statements(template: Template) -> list[dict]:
    out: list[dict] = []
    for res in template.find_resources("AWS::IAM::Policy").values():
        out.extend(res["Properties"]["PolicyDocument"]["Statement"])
    return out


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


# ---------------------------------------------------------------------------
# Projection verifier
# ---------------------------------------------------------------------------


class TestProjectionVerifier:
    def test_function_runs_the_verifier_handler_in_the_vpc(self, template):
        _, props = _function(template, "verifier")
        assert props["Handler"].endswith("handler.handler")
        assert props["VpcConfig"]["SubnetIds"]
        assert props["VpcConfig"]["SecurityGroupIds"]

    def test_environment_names_every_sink_it_reads(self, template):
        _, props = _function(template, "verifier")
        env = _env(props)
        # The search check reads the tenant's entities index, derived per tenant.
        assert "ENTITIES_INDEX_NAME" not in env
        assert env["ENTITY_VECTORS_INDEX"] == Os.INDEX_ENTITY_VECTORS
        assert env["ACTIVITY_INDEX_NAME"] == Os.INDEX_ENTITY_ACTIVITY
        assert env["ACTIVITY_INDEX_READ_ALIAS"] == "entity-activity-read"
        assert env["ACTIVITY_INDEX_WRITE_ALIAS"] == "entity-activity-write"
        assert env["OPENSEARCH_ENDPOINT"]
        assert NeptuneGraph.ENV_ENDPOINT in env and NeptuneGraph.ENV_PORT in env

    def test_it_carries_the_opensearch_and_neptune_layers_on_top_of_the_relay_set(self, template):
        _, verifier = _function(template, "verifier")
        _, relay = _function(template, "relay")
        # The relay has the shared, domain and OpenSearch layers; the verifier adds the
        # Neptune client for the graph check.
        assert len(verifier["Layers"]) == len(relay["Layers"]) + 1
        assert set(map(str, relay["Layers"])) < set(map(str, verifier["Layers"]))

    def test_it_reuses_an_existing_role_so_the_role_ceiling_is_unchanged(self, template):
        _, verifier = _function(template, "verifier")
        _, project_types = _function(template, "types")
        assert verifier["Role"] == project_types["Role"]

    def test_erasure_worker_knows_the_verifier_and_may_invoke_only_it(self, template):
        verifier_logical, _ = _function(template, "verifier")
        _, erasure = _function(template, "erasure")
        assert _env(erasure)["ENTITY_PROJECTION_VERIFY_FUNCTION_NAME"] == {"Ref": verifier_logical}

        granted = [
            s
            for s in _statements(template)
            if "lambda:InvokeFunction" in _as_list(s["Action"])
            and verifier_logical in _flat(s["Resource"])
        ]
        assert granted, "no lambda:InvokeFunction grant on the verifier"
        for statement in granted:
            assert _as_list(statement["Action"]) == ["lambda:InvokeFunction"]

    def test_no_invoke_grant_is_a_wildcard(self, template):
        for statement in _statements(template):
            if "lambda:InvokeFunction" in _as_list(statement["Action"]):
                assert "*" not in _as_list(statement["Resource"])

    def test_the_counts_it_runs_are_inside_existing_read_grants(self, template):
        """Count queries hit ``entities-*`` (vectors), ``entities_*`` and ``entity-activity-*``."""
        resources = {
            _flat(r)
            for s in _statements(template)
            if {"es:ESHttpPost", "es:ESHttpGet"} & set(_as_list(s["Action"]))
            for r in _as_list(s["Resource"])
        }
        for pattern in ("entities-*", "entities_*", "entity-activity-*"):
            assert any(f'/{pattern}"' in r for r in resources), pattern


# ---------------------------------------------------------------------------
# Event routing
# ---------------------------------------------------------------------------


class TestLifecycleRouting:
    def test_index_and_embedding_rules_take_every_lifecycle_event_and_the_purge(self, template):
        for prefix in ("EntityEventsIndexRule", "EntityEventsEmbeddingRule"):
            types = _rule_types(template, prefix)
            assert _LIFECYCLE | {"EntityPurged"} <= types, prefix
            # The existing vocabulary is kept.
            assert {"EntityCreated", "EntityUpdated", "EntityDeleted", "EntityMerged"} <= types

    def test_the_search_indexer_takes_metadata_writes(self, template):
        """Field filters, sorts and counts read `metadata_fields`; a metadata write that
        never reached the indexer would leave them stale."""
        types = _rule_types(template, "EntityEventsIndexRule")
        assert {"EntityMetadataUpdated", "MetadataAliasUpdated"} <= types

    def test_read_plane_takes_lifecycle_events_but_not_the_purge_completion(self, template):
        types = _rule_types(template, "ReadPlaneEntityEventsRule")
        assert types >= _LIFECYCLE
        assert "EntityPurged" not in types  # nothing is left to reconcile once purged

    def test_only_index_embedding_and_activity_purge_consume_purge_completion(self, template):
        consumers = sorted(
            name
            for name, rule in template.find_resources("AWS::Events::Rule").items()
            if "EntityPurged" in rule["Properties"].get("EventPattern", {}).get("detail-type", [])
        )
        assert len(consumers) == 3, consumers
        assert any(n.startswith("EntityPurgedActivityRule") for n in consumers)

    def test_the_rollup_rule_is_not_widened(self, template):
        assert not (_LIFECYCLE & _rule_types(template, "IdentityRollupRule"))


def test_asset_entity_link_rules_take_the_lifecycle_events():
    """The asset and segment entity-link rules share one detail-type list."""
    source = (_STACKS / "asset_service_stack.py").read_text()
    block = source[source.index("entity_link_detail_types = [") :]
    block = block[: block.index("\n        ]")]
    declared = set(re.findall(r'"(Entity[A-Za-z]+)"', block))
    assert declared >= _LIFECYCLE
    assert {"EntityCreated", "EntityUpdated", "EntityDeleted", "EntityMerged"} <= declared
    assert "EntityPurged" not in declared


# ---------------------------------------------------------------------------
# Activity aliases
# ---------------------------------------------------------------------------


class TestActivityAliases:
    def test_alias_names_are_stable_and_inside_the_granted_pattern(self):
        assert Os.ENTITY_ACTIVITY_READ_ALIAS == "entity-activity-read"
        assert Os.ENTITY_ACTIVITY_WRITE_ALIAS == "entity-activity-write"
        for alias in (Os.ENTITY_ACTIVITY_READ_ALIAS, Os.ENTITY_ACTIVITY_WRITE_ALIAS):
            assert fnmatch.fnmatch(alias, Os.ENTITY_ACTIVITY_INDEX_PATTERN)
            assert not alias.startswith("entities-")  # stays outside the search category

    @pytest.mark.parametrize("key", ["relay", "sweeper", "purge"])
    def test_relay_sweeper_and_purge_get_both_aliases(self, template, key):
        env = _env(_function(template, key)[1])
        assert env["ACTIVITY_INDEX_READ_ALIAS"] == "entity-activity-read"
        assert env["ACTIVITY_INDEX_WRITE_ALIAS"] == "entity-activity-write"
        assert env["ACTIVITY_INDEX_NAME"] == "entity-activity-0001"

    def test_api_gets_both_aliases(self, template):
        api = next(
            p for p in _functions(template).values() if "ENTITY_CURSOR_SECRET_ARN" in _env(p)
        )
        assert _env(api)["ACTIVITY_INDEX_READ_ALIAS"] == "entity-activity-read"
        assert _env(api)["ACTIVITY_INDEX_WRITE_ALIAS"] == "entity-activity-write"

    def test_iam_grants_cover_the_aliases_and_the_purge_query(self, template):
        resources = [
            _flat(r)
            for s in _statements(template)
            if "es:ESHttpPost" in _as_list(s["Action"])
            for r in _as_list(s["Resource"])
        ]
        assert any('/entity-activity-*"' in r for r in resources)
        assert any('/entity-activity-*/_delete_by_query"' in r for r in resources)
        for alias in (Os.ENTITY_ACTIVITY_READ_ALIAS, Os.ENTITY_ACTIVITY_WRITE_ALIAS):
            assert fnmatch.fnmatch(alias, "entity-activity-*")

    def test_provisioner_attaches_both_aliases_to_the_concrete_index(self):
        source = (_STACKS / "data_plane_stack.py").read_text()
        start = source.index('"name": OsConst.INDEX_ENTITY_ACTIVITY,')
        entry = source[start : source.index("                    },", start)]
        assert "OsConst.ENTITY_ACTIVITY_READ_ALIAS" in entry
        assert "OsConst.ENTITY_ACTIVITY_WRITE_ALIAS" in entry
        # The index is created by the entities FGAC category, which owns it.
        assert source.rfind("name=OsConst.CATEGORY_ENTITIES", 0, start) != -1


# ---------------------------------------------------------------------------
# Mappings
# ---------------------------------------------------------------------------


class TestLifecycleStatusMappings:
    """Every edge, asset-sourced ones included, is a relationship document."""

    @staticmethod
    def _mappings() -> dict:
        import json
        from pathlib import Path

        path = Path(__file__).resolve().parents[3] / "contracts" / "indexes"
        document = json.loads((path / "entities.baseline.json").read_text(encoding="utf-8"))
        return document["kinds"]["relationship"]["mappings"]

    def _props(self) -> dict:
        return self._mappings()["properties"]

    def test_both_endpoints_map_status_as_keyword(self):
        props = self._props()
        for side in ("source_display", "target_display"):
            assert props[side]["properties"]["status"] == {"type": "keyword"}

    def test_mappings_stay_closed(self):
        """``dynamic: False`` is what makes an unmapped filter match nothing."""
        assert self._mappings()["dynamic"] is False

    def test_existing_display_fields_are_untouched(self):
        props = self._props()
        assert props["source_display"]["properties"]["tombstone"] == {"type": "boolean"}
        assert props["target_display"]["properties"]["title"]["type"] == "text"
