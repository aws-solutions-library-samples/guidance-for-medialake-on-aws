"""The platform's own compositions, run through the gate that will refuse them.

A semantic validator sits in front of every ``/entity-views`` write —
including the deploy-time installer's. Two shipped views (``person``, ``location``)
are ``scope: platform`` views of the system entity types; ``person`` is hydrated
automatically on every deployment, then re-hydrated by a 6-hourly reconciliation sweep whose failure
alarm treats missing data as breaching. So "does the platform's own content pass
the platform's own gate" is a deployment question, and it belongs in a test rather
than in a deploy log.

The seeds are checked in the posture they are actually installed in:

* ``scope: platform`` ⇒ the relationship catalog is **incomplete** (relationship
  types are imported per tenant; only the schema catalog's system types are seeded), so an absent
  id is not evidence — see ``ResolutionInputs.relationship_catalog_authoritative``;
* field sets **unresolved**, because at install time the entity-type schemas have
  only just been projected and a compiled artifact may not be resolvable yet.

The second class checks every shipped view the way a tenant import reads it — the
relationship catalog authoritative and the bound type's fields resolved — and
requires zero findings, so a view that a tenant import would refuse cannot ship.
"""

from __future__ import annotations

import ast
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml
from domain.read_plane import DEFAULT_ASSET_PREDICATE_FIELDS
from domain.schema_events import type_slug_for
from domain.view_semantics import (
    FieldSet,
    RelationshipContract,
    ResolutionInputs,
    blocking_findings,
    publish_gate_findings,
    validate_semantics,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]
# The CANONICAL, tracked seed sources. Deliberately NOT
# infra/custom_resources/seed_platform_templates/catalog/, which is a synth-generated
# bundle that .gitignore excludes from the repo: reading it made these tests pass on a
# machine that had run a synth and fail in CI, which has no catalog. The generated
# manifest.json is its manifest.yaml converted verbatim and the body.json is copied
# byte-for-byte, so nothing is lost by asserting against the source.
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"
_SCHEMA_SRC = _REPO_ROOT / "backend" / "src" / "schema"


def _version_key(manifest_path: Path) -> tuple[int, ...]:
    """``1.10.0`` sorts after ``1.9.0``: the version directory as a tuple of ints."""
    return tuple(int(part) for part in manifest_path.parent.name.split(".") if part.isdigit())


def _seed_bodies() -> list[tuple[str, dict]]:
    """Every shipped entity-view body, as ``(entry_id, definition)``.

    Selected by the MANIFEST's ``metadata.kind``, not by a name pattern. The
    previous glob (``*-entity-view/*``) matched the five ``*-entity-view`` seeds
    and silently missed the four ``entity-view-archetype-*`` bodies — 44% of the
    shipped compositions, including the one that was actually broken. A guard test
    that counts what the glob found cannot catch that; keying on the declared kind
    can.
    """
    out: list[tuple[str, dict]] = []
    # category/id/version/manifest.yaml — one level deeper than the flat generated
    # catalog, and YAML at the source. Only the NEWEST version of each resource: an
    # older version is history, and checking it against today's catalog would report
    # the binding its successor was released to fix.
    newest: dict[Path, Path] = {}
    for manifest_path in _RESOURCES.glob("*/*/*/manifest.yaml"):
        resource_dir = manifest_path.parents[1]
        current = newest.get(resource_dir)
        if current is None or _version_key(manifest_path) > _version_key(current):
            newest[resource_dir] = manifest_path
    for manifest_path in sorted(newest.values()):
        manifest = yaml.safe_load(manifest_path.read_text()) or {}
        if (manifest.get("metadata") or {}).get("kind") != "entity-view":
            continue
        body_ref = (manifest.get("spec") or {}).get("body") or {}
        body_path = manifest_path.parent / (body_ref.get("path") or "body.json")
        body = json.loads(body_path.read_text())
        entry_id = (manifest.get("metadata") or {}).get("standalone_resource_id")
        out.append((entry_id or manifest_path.parents[1].name, body.get("definition") or body))
    return out


@contextmanager
def _schema_catalog():
    """The schema domain's ``catalog`` module, imported under its own ``domain`` package.

    The schema Lambda's bare ``domain`` is a different package from the one this test
    session has bound, so it is imported in isolation and the session's modules are
    restored afterwards.
    """
    import sys

    saved_path = list(sys.path)
    saved = {k: v for k, v in sys.modules.items() if k == "domain" or k.startswith("domain.")}
    for name in saved:
        del sys.modules[name]
    sys.path.insert(0, str(_SCHEMA_SRC))
    try:
        from domain import catalog  # the schema domain's, for the duration of this block

        yield catalog
    finally:
        sys.path[:] = saved_path
        for name in [k for k in sys.modules if k == "domain" or k.startswith("domain.")]:
            del sys.modules[name]
        sys.modules.update(saved)


def _seeded_field_sets() -> dict[str, FieldSet]:
    """Field sets for the two SYSTEM entity types, read off the catalog itself.

    Hand-writing these would drift the moment a field is added, and a stale field
    set in a deployment-safety test is worse than none: it goes green on the wrong
    facts. So they come from ``schema/domain/catalog.py`` — the one catalog the one
    seeder writes: the ``entity.person`` / ``entity.location`` blocks and the
    canonical field records they reference.
    """
    with _schema_catalog() as catalog:
        field_sets: dict[str, FieldSet] = {}
        for block in catalog.SYSTEM_BLOCKS:
            if str(block.scope) != "entity":
                continue
            type_id = block.namespace.removeprefix("entity.")
            fields = [catalog.field_by_id(field_id) for field_id in block.field_ids]
            types = {f.name: str(f.field_type) for f in fields}
            field_sets[type_id] = FieldSet(names=frozenset(types), types=types)
        return field_sets


def _tenant_field_sets() -> dict[str, FieldSet]:
    """Field sets for the shipped TENANT entity types (the ``*-entity-type`` resources).

    A tenant type's body names each field and points at a canonical field record by
    ``fieldId``; the record carries the type, so it is resolved through the same catalog
    the schema service compiles against.
    """
    with _schema_catalog() as catalog:
        field_sets: dict[str, FieldSet] = {}
        for path in sorted(_RESOURCES.glob("schemas/*-entity-type/*/body.json")):
            body = json.loads(path.read_text())
            namespace = body.get("namespace")
            if not isinstance(namespace, str):
                continue
            type_id = type_slug_for(namespace, str(body.get("scope") or ""))
            types: dict[str, str] = {}
            for field in body.get("fields") or []:
                name = field.get("name")
                if not isinstance(name, str):
                    continue
                try:
                    record = catalog.field_by_id(field["fieldId"])
                except KeyError:
                    record = None
                types[name] = str(record.field_type) if record is not None else "unknown"
            field_sets[type_id] = FieldSet(names=frozenset(types), types=types)
        return field_sets


def _system_relationship_catalog() -> dict[str, RelationshipContract]:
    """The system-seeded relationship contracts every account holds (today ``part-of``)."""
    with _schema_catalog() as catalog:
        contracts: dict[str, RelationshipContract] = {}
        for block in catalog.SYSTEM_BLOCKS:
            if str(block.scope) != "relationship" or block.relationship is None:
                continue
            name = block.namespace.removeprefix("relationship.")
            contracts[name] = RelationshipContract(
                id=name,
                source_types=frozenset(block.relationship.source_types),
                target_types=frozenset(block.relationship.target_types),
                edge_fields=frozenset(
                    catalog.field_by_id(field_id).name for field_id in block.field_ids
                ),
            )
        return contracts


def _shipped_relationship_catalog() -> dict[str, RelationshipContract]:
    """Contracts built from the shipped relationship-type resource seeds."""
    catalog: dict[str, RelationshipContract] = {}
    for path in sorted(_RESOURCES.glob("*/*-relationship-type/*/body.json")):
        body = json.loads(path.read_text())
        contract = body.get("relationship") or {}
        # V2 identity is the `namespace`; there is no separate `name`. The id a view binds
        # is what the RUNTIME mints, so it is derived with the runtime's own function rather
        # than re-implemented here: `type_slug_for` strips the `{scope}.` family qualifier
        # and returns the remainder VERBATIM, so `relationship.next-in-sequence` is the id
        # `next-in-sequence`.
        #
        # This used to camelCase the leaf, asserting that namespace was the type
        # `nextInSequence`. Nothing in the runtime does that — `normalise_publish_detail`
        # sets `name = type_slug_for(...)` — so this file built a catalog keyed by ids that
        # are never minted, and every shipped view binding a camelCase id validated green
        # here while resolving nothing live. Calling the real function is what stops the
        # two spellings drifting apart again.
        namespace = body.get("namespace")
        if not isinstance(namespace, str):
            continue
        name = type_slug_for(namespace, str(body.get("scope") or ""))
        # Schema bodies are wire-shaped (camelCase); the DynamoDB projection rows
        # the runtime reads are snake_case. Accept both so this file cannot pass
        # by silently building empty endpoint sets, which skip the endpoint rule.
        catalog[name] = RelationshipContract(
            id=name,
            source_types=frozenset(
                contract.get("sourceTypes") or contract.get("source_types") or ()
            ),
            target_types=frozenset(
                contract.get("targetTypes") or contract.get("target_types") or ()
            ),
            # A relationship schema's ``fields`` ARE its edge metadata — the same
            # list that compiles into the artifact's ``properties`` the runtime
            # resolves. Present here so the authoritative reading below can see
            # the ``edgeFields`` contradictions too.
            edge_fields=frozenset(
                f["name"] for f in (body.get("fields") or []) if isinstance(f.get("name"), str)
            ),
        )
    return catalog


def _referenced_relationship_types(definition: dict) -> set[str]:
    referenced = {
        section["relationshipProfile"]["relationshipType"]
        for section in definition.get("sections") or []
        if isinstance(section.get("relationshipProfile"), dict)
        and isinstance(section["relationshipProfile"].get("relationshipType"), str)
    }
    graph = definition.get("graph") or {}
    referenced |= {
        rel for rel in (graph.get("relationshipTypeAllowList") or []) if isinstance(rel, str)
    }
    return referenced


SEEDS = _seed_bodies()
SEED_IDS = [entry_id for entry_id, _ in SEEDS]

#: The asset predicate-field set a REAL install has. Both postures below carried
#: ``asset_predicate_fields`` unset — i.e. ``None``, which the validator reads as
#: "unknown" and which SKIPS ENTITYVIEW-023 entirely. That is not the state a
#: deployment is in: the read-plane seeds ``ASSETPRED#v1`` from the platform
#: defaults, so the row EXISTS and the rule is ARMED from the first minute.
#:
#: Leaving it unset is how a shipped seed reached a customer-shaped deploy with a
#: ``savedFilters`` chip on ``role`` — a field no asset family declares (it is a
#: PERSON entity field) — and took ``PipelineHydrationStack`` down with a 422 on
#: every greenfield account, while this file stayed green. Pinned to the domain
#: constant rather than a literal so widening the default set cannot silently
#: un-arm the rule again.
INSTALL_ASSET_PREDICATE_FIELDS = frozenset(DEFAULT_ASSET_PREDICATE_FIELDS)

#: The posture a platform seed is installed in, MINUTES after deploy: the
#: entity-type schemas have only just been projected, so a compiled artifact may
#: not be resolvable yet and every field rule skips.
INSTALL_POSTURE = ResolutionInputs(
    field_sets=None,
    relationship_types=_shipped_relationship_catalog(),
    relationship_catalog_authoritative=False,
    asset_predicate_fields=INSTALL_ASSET_PREDICATE_FIELDS,
)

#: The posture the 6-HOURLY reconciliation sweep re-hydrates in: hours later, with
#: the artifact resolvable and this story's shared API base URL wired, so
#: the field rules DO run. Asserting only the install posture would have declared
#: deployment safety in the one state where the guarded rules are switched off.
SWEEP_POSTURE = ResolutionInputs(
    field_sets=_seeded_field_sets(),
    relationship_types=_shipped_relationship_catalog(),
    relationship_catalog_authoritative=False,
    asset_predicate_fields=INSTALL_ASSET_PREDICATE_FIELDS,
)


def test_the_repo_actually_ships_the_seeds_this_file_claims_to_check():
    """Guards the selection. A path typo would otherwise make every row below pass
    by iterating an empty list — the quietest way for a gate to stop existing.

    25 = the 2 platform views of the system types (person, location) + the 3 news
    views (organization, story, topic) + the 4 archetypes + the 4 Episodic Package
    pages + the Interview page + the Scene page + the Monologue page + the 9 OMC
    Narrative Package pages (the feature, narrative scene, production scene, shoot day,
    narrative object, production set, production location, narrative location and
    character pages).
    A bare count is a weak assertion, so the id list is asserted too: a count alone
    would go green if one composition were deleted and another added in the same change.
    """
    assert len(SEEDS) == 25, SEED_IDS
    assert set(SEED_IDS) == {
        "character-entity-view",
        "feature-entity-view",
        "narrative-location-entity-view",
        "narrative-object-entity-view",
        "narrative-scene-entity-view",
        "production-location-entity-view",
        "production-scene-entity-view",
        "production-set-entity-view",
        "shoot-day-entity-view",
        "entity-view-archetype-custom",
        "entity-view-archetype-event",
        "entity-view-archetype-hierarchy",
        "entity-view-archetype-media",
        "episode-entity-view",
        "event-entity-view",
        "interview-entity-view",
        "location-entity-view",
        "monologue-entity-view",
        "organization-entity-view",
        "person-entity-view",
        "scene-entity-view",
        "season-entity-view",
        "series-entity-view",
        "story-entity-view",
        "topic-entity-view",
    }
    assert "person-entity-view" in SEED_IDS
    assert "location-entity-view" in SEED_IDS
    # The four archetypes are the half the old name-pattern glob missed.
    assert sum(1 for entry_id in SEED_IDS if entry_id.startswith("entity-view-archetype-")) == 4


def test_the_archetypes_bind_an_unsubstituted_type_variable():
    """Why field rules cannot fire for them here: ``entityTypeId`` is
    ``${entity_type_id}`` until the import engine substitutes it, so the type is
    absent from any field-set map and every field rule skips — which is the
    correct posture for a body that is not yet about any particular type."""
    archetypes = {e: d for e, d in SEEDS if e.startswith("entity-view-archetype-")}
    assert archetypes
    assert {d.get("entityTypeId") for d in archetypes.values()} == {"${entity_type_id}"}


def test_the_shipped_relationship_contracts_are_read_with_endpoints():
    """The other half of the same guard. An empty endpoint set SKIPS the endpoint
    rule by design, so a key-spelling mistake in this file's reader would disable
    the very rule the last class asserts — silently, and in the passing direction.
    Relationship schema bodies spell them ``sourceTypes``; projection rows spell
    them ``source_types``."""
    catalog = _shipped_relationship_catalog()
    assert catalog, "no relationship-type seeds found"
    assert all(c.source_types or c.target_types for c in catalog.values())


POSTURES = [("install", INSTALL_POSTURE), ("sweep", SWEEP_POSTURE)]


class TestEveryShippedSeedPassesItsOwnGate:
    """If a row here goes red, the deploy's hydration fails.

    Every seed is checked in BOTH postures, because hydration runs twice on a
    different footing: once at deploy and then every six hours forever.
    """

    @pytest.mark.parametrize(("posture_id", "posture"), POSTURES, ids=[p[0] for p in POSTURES])
    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_the_seed_saves(self, entry_id, definition, posture_id, posture):
        findings = blocking_findings(validate_semantics(definition, posture))
        assert findings == [], [f.to_dict() for f in findings]

    @pytest.mark.parametrize(("posture_id", "posture"), POSTURES, ids=[p[0] for p in POSTURES])
    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_and_the_seed_publishes(self, entry_id, definition, posture_id, posture):
        """Hydration saves AND publishes, so a seed that saves but cannot publish
        would leave the platform default permanently as a draft nothing renders."""
        findings = blocking_findings(publish_gate_findings(definition, posture))
        assert findings == [], [f.to_dict() for f in findings]

    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_each_seed_has_a_visible_content_section(self, entry_id, definition):
        """Stated separately from the gate because it is the AC's rule and the
        reader-visible consequence: a page of only chrome shows nothing."""
        codes = {f.code for f in publish_gate_findings(definition, INSTALL_POSTURE)}
        assert "ENTITYVIEW-025" not in codes

    def test_the_sweep_posture_really_resolves_the_two_system_types(self):
        """Guards the extractor. If it silently produced no field sets, every
        ``sweep`` row above would degrade into a second ``install`` row and prove
        nothing — the same failure mode as the glob it sits next to."""
        field_sets = _seeded_field_sets()
        assert set(field_sets) == {
            "person",
            "location",
            "narrative-location",
            "character",
            "production-location",
        }
        assert {"name", "description", "birthDate", "role"} <= field_sets["person"].names
        assert field_sets["person"].types["birthDate"] == "date"
        assert field_sets["location"].types["coordinates"] == "geoPoint"
        assert "createdAt" not in field_sets["person"].names


class TestEveryShippedViewPassesTheTenantGate:
    """Every shipped composition, read the way a tenant import reads it, is clean.

    The reading a ``scope: tenant`` write gets: the relationship catalog is
    AUTHORITATIVE (an absent id is a real absence, not projection lag), the field
    rules run against the bound type's real field set, and the system ``part-of``
    contract is present because every account is seeded with it.

    This replaced a table that pinned the findings the shipped bodies carried —
    edge columns ``has-participant`` does not declare, relationship sections whose
    endpoints exclude the page's own type, and archetype fields no shipped type has.
    Each of those was an import that failed with ``ENTITYVIEW-010`` or a section
    that could never have rows. They were fixed in the content, so the assertion is
    now the rule itself: zero findings, for every view.

    An archetype is generic until the import binds ``${entity_type_id}``, so it is
    checked bound to the shipped type it was composed for (:data:`ARCHETYPE_BINDINGS`).
    Without a binding the endpoint and field rules have no type to check and the row
    would prove nothing.
    """

    #: Archetype -> the shipped entity type it is composed for.
    ARCHETYPE_BINDINGS: dict[str, str] = {
        "entity-view-archetype-custom": "topic",
        "entity-view-archetype-event": "event",
        "entity-view-archetype-hierarchy": "location",
        "entity-view-archetype-media": "interview",
    }

    TENANT_READING = ResolutionInputs(
        field_sets={**_tenant_field_sets(), **_seeded_field_sets()},
        relationship_types={**_shipped_relationship_catalog(), **_system_relationship_catalog()},
        relationship_catalog_authoritative=True,
        asset_predicate_fields=INSTALL_ASSET_PREDICATE_FIELDS,
    )

    def _bound(self, entry_id: str, definition: dict) -> dict:
        type_id = self.ARCHETYPE_BINDINGS.get(entry_id)
        if type_id is None:
            return definition
        return json.loads(json.dumps(definition).replace("${entity_type_id}", type_id))

    def test_every_archetype_has_a_binding(self):
        archetypes = {e for e in SEED_IDS if e.startswith("entity-view-archetype-")}
        assert archetypes == set(self.ARCHETYPE_BINDINGS)

    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_the_view_saves_for_a_tenant(self, entry_id, definition):
        findings = blocking_findings(
            validate_semantics(self._bound(entry_id, definition), self.TENANT_READING)
        )
        assert findings == [], [f.to_dict() for f in findings]

    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_and_publishes_for_a_tenant(self, entry_id, definition):
        findings = blocking_findings(
            publish_gate_findings(self._bound(entry_id, definition), self.TENANT_READING)
        )
        assert findings == [], [f.to_dict() for f in findings]

    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_a_platform_scope_view_is_about_a_system_type(self, entry_id, definition):
        """``scope: platform`` writes into the SYSTEM partition, which only the deploy
        installer may write and which holds only the system entity types. A platform
        view of a tenant-only type can be installed by nobody: the installer finds no
        such type there and a tenant is refused ``ENTITYVIEW-005``."""
        if definition.get("scope") != "platform":
            return
        assert definition.get("entityTypeId") in _seeded_field_sets()

    def test_the_tenant_reading_resolves_tenant_types(self):
        """Guards the extractor: without tenant field sets every field rule on a
        tenant view would skip and the rows above would degrade silently."""
        field_sets = _tenant_field_sets()
        assert {"event", "interview", "organization", "story", "topic"} <= set(field_sets)
        assert {"startsAt", "endsAt", "venue"} <= field_sets["event"].names
        assert field_sets["event"].types.get("startsAt")

    def test_the_seeds_reference_no_type_the_catalog_never_defines(self):
        """Empty, and keeping it empty is the point.

        This asserted ``{"featuredIn", "shotAt"}`` for as long as those two existed
        only as references: the shipped person and location seeds bound them and no
        relationship type in the repo defined them, so three sections across two
        AUTO-HYDRATED views could never populate on any deployment. Comparing template diffs showed
        it; nothing caught it earlier because no row checked the other end of a
        binding.

        Both are now authored (`shot-at-relationship-type`,
        `featured-in-relationship-type`) and the seeds repointed to the ids the
        runtime mints, so the set is empty. Asserted as empty rather than deleted:
        a body authored against a type nothing defines is the failure this row
        exists to catch, and it is now able to catch it on the FIRST occurrence
        instead of being a table of known-bad entries.
        """
        catalog = _shipped_relationship_catalog()
        missing = {
            rel
            for _entry_id, definition in SEEDS
            for rel in _referenced_relationship_types(definition)
            if rel not in catalog and rel not in _system_relationship_catalog()
        }
        assert missing == set(), (
            f"shipped seeds bind relationship types nothing defines: {sorted(missing)} — "
            "either author the type under extensions/templates/resources/schemas/ or "
            "repoint the binding"
        )

    def test_the_system_relationship_types_are_not_also_shipped_as_resources(self):
        """Every account is seeded with the schema catalog's system relationship types
        (``part-of``, ``portrays``, ``same-as``, ``based-in``), and the tenant reading
        above counts them. A resource of the same name would be a second definition of
        one id, and which one a view resolves against would depend on import order."""
        system = _system_relationship_catalog()
        assert "part-of" in system
        assert not set(system) & set(_shipped_relationship_catalog())


class TestShippedViewsPublishOnATenantWithPartOfTheCatalogInstalled:
    """A tenant need not install every shipped entity type, and a table column that names a
    field only an uninstalled type declares must not refuse the shipped design.

    ``ENTITYVIEW-049`` refuses only when every type the rows can be is installed; with some
    missing it can only warn (``ENTITYVIEW-050``). Each shipped view is read with the page's
    own type installed and EVERY other shipped type left out in turn, and with the page's type
    plus one other, and none of those readings may refuse. A warning is fine when it is true,
    so each one is checked against the installed types it was judged on.
    """

    _ALL = TestEveryShippedViewPassesTheTenantGate.TENANT_READING
    _BINDINGS = TestEveryShippedViewPassesTheTenantGate.ARCHETYPE_BINDINGS

    @classmethod
    def _readings(cls, type_id: str):
        others = sorted(set(cls._ALL.field_sets) - {type_id})
        subsets = [[type_id], *([type_id, o] for o in others)]
        subsets += [[t for t in cls._ALL.field_sets if t != o] for o in others]
        for installed in subsets:
            yield (
                installed,
                ResolutionInputs(
                    field_sets={t: cls._ALL.field_sets[t] for t in installed},
                    relationship_types=cls._ALL.relationship_types,
                    relationship_catalog_authoritative=True,
                    asset_predicate_fields=INSTALL_ASSET_PREDICATE_FIELDS,
                ),
            )

    @pytest.mark.parametrize(("entry_id", "definition"), SEEDS, ids=SEED_IDS)
    def test_no_partial_install_refuses_the_view(self, entry_id, definition):
        bound = json.loads(
            json.dumps(definition).replace(
                "${entity_type_id}", self._BINDINGS.get(entry_id, "${entity_type_id}")
            )
        )
        type_id = bound.get("entityTypeId")
        if type_id not in self._ALL.field_sets:
            pytest.skip("not a view of a shipped entity type")
        for installed, reading in self._readings(type_id):
            findings = publish_gate_findings(bound, reading)
            assert blocking_findings(findings) == [], (
                sorted(installed),
                [f.to_dict() for f in blocking_findings(findings)],
            )
            for finding in findings:
                if finding.code != "ENTITYVIEW-050":
                    continue
                index = int(finding.field.split(".")[1])
                profile = bound["sections"][index]["relationshipProfile"]
                column = profile["tableColumns"][int(finding.field.split(".")[4])]
                names = column[finding.field.rsplit(".", 1)[1]]
                # The types the warning says it checked, not the page's own type: the
                # rows are the linked types, and the names are judged against those.
                checked = ast.literal_eval(finding.message.split("(checked ")[1].split(")")[0])
                assert set(checked) <= set(installed)
                declared = set().union(*(reading.field_sets[t].names for t in checked))
                assert not declared & set(names), (entry_id, finding.to_dict())
