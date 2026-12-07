"""The catalog seeder must not announce before its consumers are listening.

Found by deploying to a fresh account, and by nothing else.

The one schema seeder is ``backend/src/schema/workers/seed_catalog``. Its function
lives in SchemaServiceStack, but it is fired by ``CatalogSeederCR`` in
PipelineHydrationStack, and it announces every seeded major as ``BlockVersionPublished``.
Two services turn those announcements into state nothing else writes:

* **entities** — ``SchemaTypeEventsRule`` → ``ProjectSchemaTypesFn`` writes the
  ``ENTITYTYPE#`` / ``RELTYPE#`` catalogs that ``/entity-views`` and link-time
  enforcement read;
* **assets** — ``NamespaceEligibilityEventsRule`` → ``project_namespace_eligibility``
  opens metadata namespaces and segment lanes.

(The indexes reconciler consumes the announcement too, but its 15-minute sweep maps
anything it missed, so it is not an ordering dependency.)

**EventBridge drops an event no rule matches and never replays it.** Before this ordering
existed a fresh deploy ran the producer minutes ahead of the entity consumer (measured on a
dev environment: 21:19:48 vs 21:23:57), the type projection stayed permanently empty and
every ``/entity-views`` write failed ``ENTITYVIEW-002``. Nothing alarmed: every stack
reported CREATE_COMPLETE. The same shape, for assets, seeds a catalog whose segment lanes
never open.

This is an ordering property, so it is asserted on the DEPENDENCY GRAPH rather than on a
synthesized template: a template assertion cannot see "these two stacks may run
concurrently", which is precisely the defect. Parsed out of ``app.py`` rather than by
synthesizing the app, because the property under test is a handful of statements in that
file.

Also locks the facts the ordering depends on: the producer's custom resource and each
consumer's rule are in the stacks named above, and the projection reads only presentation
fields the announcement actually carries.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_REPO = _INFRA.parent
_APP = _INFRA / "app.py"
_HYDRATION = _INFRA / "stacks" / "pipeline_hydration_stack.py"
_SCHEMA_CONSTRUCT = _INFRA / "constructs" / "domain" / "schema_service.py"
_SCHEMA_SRC = _REPO / "backend" / "src" / "schema"
_SEEDER = _SCHEMA_SRC / "workers" / "seed_catalog" / "handler.py"
_CATALOG = _SCHEMA_SRC / "domain" / "catalog.py"
_MANIFESTS = tuple(
    _SCHEMA_SRC / "domain" / "catalog" / name
    for name in ("fields.json", "blocks.json", "profiles.json")
)
_PRESENTATION = _SCHEMA_SRC / "domain" / "presentation.py"
_PROJECTION = (
    _REPO / "backend" / "src" / "entities" / "workers" / "project_schema_types" / "handler.py"
)

#: Every stack whose rule consumes ``BlockVersionPublished``, and the rule that does it.
_CONSUMERS = {
    "entity_service_stack": ("entity_service_stack.py", "SchemaTypeEventsRule"),
    "asset_service_stack": ("asset_service_stack.py", "NamespaceEligibilityEventsRule"),
}


def _dependency_graph() -> dict[str, set[str]]:
    """`{stack_variable: {stacks it depends on}}`, read from ``app.py``."""
    source = _APP.read_text(encoding="utf-8")
    graph: dict[str, set[str]] = {}
    for match in re.finditer(r"(\w+_stack)\.add_dependency\((\w+_stack)\)", source):
        graph.setdefault(match.group(1), set()).add(match.group(2))
    return graph


def _reaches(graph: dict[str, set[str]], start: str, target: str) -> bool:
    """Whether ``start`` depends on ``target``, directly or transitively."""
    seen: set[str] = set()

    def walk(node: str) -> bool:
        if node in seen:
            return False
        seen.add(node)
        return any(dep == target or walk(dep) for dep in graph.get(node, ()))

    return walk(start)


@pytest.fixture(scope="module")
def graph() -> dict[str, set[str]]:
    parsed = _dependency_graph()
    # Anti-vacuity: a regex that stops matching would make every row below pass.
    assert len(parsed) > 10, f"only parsed {len(parsed)} stacks from app.py — regex drifted"
    return parsed


class TestTheSeederWaitsForItsConsumers:
    @pytest.mark.parametrize("consumer", sorted(_CONSUMERS))
    def test_hydration_depends_on_every_consumer(self, graph, consumer):
        assert _reaches(graph, "pipeline_hydration_stack", consumer), (
            f"PipelineHydrationStack must depend on {consumer}: its CatalogSeederCR "
            "announces every seeded major as BlockVersionPublished, and EventBridge drops an "
            "event no rule matches and never replays it."
        )

    def test_hydration_depends_on_the_stack_that_owns_the_seeder_function(self, graph):
        """The CR imports the function by name; it must exist before the CR invokes it."""
        assert _reaches(graph, "pipeline_hydration_stack", "schema_service_stack")

    def test_the_schema_stack_no_longer_depends_on_the_entity_stack(self, graph):
        """That edge only ordered a seeder that ran on the schema stack's own deploy.

        Nothing on that deploy announces anything now, and the edge serialised two
        otherwise independent stacks.
        """
        assert "entity_service_stack" not in graph.get("schema_service_stack", set())
        assert not _reaches(graph, "schema_service_stack", "entity_service_stack")

    @pytest.mark.parametrize("consumer", sorted(_CONSUMERS))
    def test_no_consumer_reaches_hydration(self, graph, consumer):
        """An edge back from a consumer would make the ordering a cycle."""
        assert not _reaches(graph, consumer, "pipeline_hydration_stack")

    def test_no_stack_depends_on_itself(self, graph):
        for stack in graph:
            assert not _reaches(graph, stack, stack), f"{stack} is in a dependency cycle"


class TestTheProducerAndConsumersAreWhereTheOrderingAssumes:
    """If the CR or a consumer rule moves stacks, the edges above protect nothing."""

    def test_the_catalog_seeder_cr_is_in_the_hydration_stack(self):
        hydration = _HYDRATION.read_text(encoding="utf-8")
        assert '"CatalogSeederCR"' in hydration
        assert '"CatalogFingerprint": _catalog_fingerprint()' in hydration

    def test_the_schema_stack_fires_no_seeder_of_its_own(self):
        """A CR in the schema construct would run on that stack's deploy, unordered."""
        schema = _SCHEMA_CONSTRUCT.read_text(encoding="utf-8")
        assert "CustomResource(" not in schema
        assert "seed_catalog" in schema, "the catalog seeder function moved stacks"

    def test_the_fingerprint_tracks_the_catalog_and_the_seeder_source(self):
        """Any of these files changes what gets written; the CR must re-run on each.

        Behaviour (determinism, change detection, missing input) is covered by
        ``tests/stacks/test_catalog_seeder_fingerprint.py``; this pins the inputs.
        """
        from stacks.pipeline_hydration_stack import _CATALOG_INPUTS

        inputs = {path.resolve() for path in _CATALOG_INPUTS}
        expected = {_CATALOG.resolve(), _SEEDER.resolve(), *(m.resolve() for m in _MANIFESTS)}
        assert inputs == expected
        assert all(path.is_file() for path in inputs)

    @pytest.mark.parametrize("consumer", sorted(_CONSUMERS))
    def test_each_consumer_rule_subscribes_block_version_published(self, consumer):
        stack_file, rule_id = _CONSUMERS[consumer]
        source = (_INFRA / "stacks" / stack_file).read_text(encoding="utf-8")
        assert f'"{rule_id}"' in source, f"{rule_id} moved out of {stack_file}"
        assert re.search(r"EventTypes\.BLOCK_VERSION_PUBLISHED", source), (
            f"{stack_file} no longer subscribes BlockVersionPublished"
        )

    def test_the_seeder_emits_the_event_the_rules_match(self):
        from constants import SchemaService as SchemaSvc

        assert SchemaSvc.EVENT_SOURCE == "media-lake.schema"
        assert SchemaSvc.EventTypes.BLOCK_VERSION_PUBLISHED == "BlockVersionPublished"
        seeder = _SEEDER.read_text(encoding="utf-8")
        # Through the schema outbox: recorded with the version, published by the seeder or the relay.
        assert re.search(r"record_event\(\s*BlockVersionPublished\(", seeder), (
            "the catalog seeder no longer announces BlockVersionPublished — every consumer "
            "rule will match nothing and the catalog deploys inert"
        )

    def test_the_entity_rule_matches_no_retired_event(self):
        entity = (_INFRA / "stacks" / "entity_service_stack.py").read_text(encoding="utf-8")
        assert "SCHEMA_VERSION_PUBLISHED" not in entity


def _projection_reads() -> set[str]:
    """Presentation keys the entity-type projection lifts off the event."""
    projection = _PROJECTION.read_text(encoding="utf-8")
    return set(re.findall(r'presentation\.get\(\s*["\'](\w+)["\']', projection))


def _presentation_model_fields() -> set[str]:
    """The annotated fields of ``schema.domain.presentation.Presentation``."""
    tree = ast.parse(_PRESENTATION.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Presentation":
            return {
                stmt.target.id
                for stmt in node.body
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
            }
    raise AssertionError("Presentation model not found in presentation.py")


def _catalog_entity_presentations() -> dict[str, set[str]]:
    """``{namespace: {Presentation keys the catalog sets}}`` for every entity catalog block."""
    blocks = json.loads((_SCHEMA_SRC / "domain" / "catalog" / "blocks.json").read_text("utf-8"))
    return {
        block["namespace"]: set(block.get("presentation") or {})
        for block in blocks["blocks"]
        if block.get("scope") == "entity"
    }


class TestTheProjectionReadsOnlyFieldsTheSeederSends:
    """A consumer must not read a presentation field the producer never puts on the wire.

    ``CatalogFingerprint`` guards the producer: change the catalog or the seeder and the CR
    re-runs. It cannot guard the CONSUMER. An earlier change once taught the projection to read
    ``list_columns`` while nothing re-emitted, and every deployed ``ENTITYTYPE#`` row
    rendered an entity card with no summary columns. A field the seeder never sends is the
    neighbouring mistake, and it is permanent rather than stale: the projection writes it as
    absent forever.

    The seeder announces ``presentation=block_record.presentation.model_dump(mode="json")``,
    and ``_block_record`` copies the catalog block's ``Presentation``. So a key reaches the
    wire with a value only when it is a ``Presentation`` field AND the catalog sets it.
    """

    def test_the_projection_reads_presentation_fields(self):
        assert _projection_reads(), "no presentation reads found — the reader moved"

    def test_the_seeder_sends_the_whole_presentation_model(self):
        seeder = _SEEDER.read_text(encoding="utf-8")
        assert 'presentation=block_record.presentation.model_dump(mode="json")' in seeder
        assert re.search(r"catalog_block\.presentation\.model_copy\(", seeder), (
            "_block_record no longer carries the catalog presentation onto the block record"
        )

    def test_every_field_the_projection_reads_is_on_the_presentation_model(self):
        unknown = _projection_reads() - _presentation_model_fields()
        assert not unknown, (
            f"the entity-type projection reads {sorted(unknown)}, which Presentation does not "
            "declare — BlockVersionPublished can never carry them"
        )

    def test_every_system_entity_type_sets_every_field_the_projection_reads(self):
        entities = _catalog_entity_presentations()
        assert {"entity.person", "entity.location"} <= set(entities), (
            f"system entity types not found in catalog.py: {sorted(entities)}"
        )
        missing = {
            namespace: sorted(_projection_reads() - keys)
            for namespace, keys in entities.items()
            if _projection_reads() - keys
        }
        assert not missing, (
            "these system entity types leave presentation fields the projection reads unset, "
            f"so their ENTITYTYPE# rows project them as absent: {missing}. Set them in "
            "catalog.py (the fingerprint re-runs the seeder) or stop reading them."
        )
