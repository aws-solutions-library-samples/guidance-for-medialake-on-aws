"""The Episodic Package as a UNIT — the AC clauses that are properties of the content.

``test_shipped_content_is_importable.py`` already checks each release in isolation (the
body validates against its destination's request contract, the view validates against
the definition schema) and ``test_view_semantics_shipped_seeds.py`` already checks that
the four pages produce zero semantic findings. What neither can see is the claims the
package makes about ITSELF, which is what this file owns:

* **no completed import leaves a type without its view** — a structural property
  of the manifest, checkable here and only here: it is a statement about which
  resources are referenced TOGETHER;
* **the plan orders types before contracts before pages** — asserted through the
  REAL planner over the real edges, not by reading the manifest back;
* **never auto-hydrated** — and both halves of "not hydrated", because either one
  alone would let it through;
* **the sequence convention is one contract, not two** (/ OQ-3);
* **the hierarchy contract does not collide with the platform's seeded ``partOf``** —
  the defect this package was one rename away from shipping.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.shipped_templates import packages_root, resources_root

PACKAGE_ID = "episodic-package"
#: The NEWEST release — the one an import installs. Derived rather than written down, so
#: cutting a release cannot leave these rows asserting a superseded manifest.
PACKAGE_VERSION = max(
    (
        p.name
        for p in (packages_root() / PACKAGE_ID).iterdir()
        if p.is_dir() and p.name[0].isdigit()
    ),
    key=lambda name: tuple(int(part) for part in name.split(".")),
)


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def package() -> dict[str, Any]:
    path = packages_root() / PACKAGE_ID / PACKAGE_VERSION / "manifest.yaml"
    assert path.exists(), f"the Episodic Package manifest is missing at {path}"
    return _load_yaml(path)


@pytest.fixture(scope="module")
def releases() -> dict[str, tuple[dict[str, Any], Any]]:
    """``resource_ref -> (manifest, body)`` for every shipped release with a JSON body.

    Non-JSON bodies are skipped rather than parsed: one legacy prompt release ships a
    ``body.md``, and this package references none of them.
    """
    out: dict[str, tuple[dict[str, Any], Any]] = {}
    for manifest_path in sorted(resources_root().glob("*/*/*/manifest.yaml")):
        manifest = _load_yaml(manifest_path)
        body_ref = manifest["spec"]["body"]
        if not str(body_ref["path"]).endswith(".json"):
            continue
        resource_id = manifest["metadata"]["standalone_resource_id"]
        body_path = manifest_path.parent / body_ref["path"]
        out[resource_id] = (manifest, json.loads(body_path.read_text()))
    return out


def _refs(package: dict[str, Any]) -> list[dict[str, Any]]:
    return package["spec"]["resources"]


def _name(body: Any) -> str:
    """The short type/contract name a view or a profile binds.

    A V2 block body carries no ``name``: its identity is the ``namespace``, and the id the
    runtime mints is that namespace minus its ``{scope}.`` family qualifier, VERBATIM — so
    ``relationship.next-in-sequence`` is the id ``next-in-sequence``. That is
    ``entities.domain.schema_events.type_slug_for``, which
    ``normalise_publish_detail`` uses to set ``name`` on every V2 publish.

    This used to camelCase the leaf and claim ``entity.review-subject`` was the type
    ``reviewSubject``. Nothing in the runtime camelCases anything, so that spelling exists
    only in tests — and it is why shipped entity views bound ``hasParticipant`` against a
    graph written with ``has-participant`` and still validated green.
    """
    namespace = str(body["namespace"])
    scope = str(body.get("scope") or "")
    prefix = f"{scope}."
    return namespace[len(prefix) :] if namespace.startswith(prefix) else namespace


def _of_kind(
    package: dict[str, Any],
    releases: dict[str, tuple[dict, Any]],
    *,
    scope: str | None = None,
    kind: str = "schema",
) -> dict[str, tuple[dict, Any]]:
    """The package's references of one kind (and optionally one scope), by resource_ref.

    Selects on the body's ``scope`` rather than the retired ``metadata.variant``: V2 has one
    create route and a block declares which family it serves in its body.
    """
    out = {}
    for ref in _refs(package):
        if ref["kind"] != kind:
            continue
        manifest, body = releases[ref["resource_ref"]]
        if scope is not None and (not isinstance(body, dict) or body.get("scope") != scope):
            continue
        out[ref["resource_ref"]] = (manifest, body)
    return out


class TestNoTypeShipsWithoutItsPage:
    """ "no completed import leaves a type without its view".

    The engine cannot enforce this — it imports what the manifest lists. So it is a
    property of the manifest, and it is checkable in exactly one place: here.
    """

    def test_every_entity_type_in_the_package_has_a_page_in_the_package(
        self, package, releases
    ) -> None:
        types = _of_kind(package, releases, scope="entity")
        type_names = {_name(body) for _manifest, body in types.values()}
        assert type_names == {"series", "season", "episode", "event"}

        views = _of_kind(package, releases, kind="entity-view")
        bound = {body["entityTypeId"] for _manifest, body in views.values()}

        assert type_names == bound, (
            "every entity type this package creates must also get a page from it, and "
            "every page must be for a type it creates"
        )

    def test_every_page_depends_on_its_own_type(self, package, releases) -> None:
        """The edge is what makes the ORDER real.

        A page whose type has not been published yet is refused by the semantic gate
        (ENTITYVIEW-002), so this dependency is not documentation — without it the two
        land on the same plan level and the create races the publish.
        """
        by_logical = {ref["logical_id"]: ref for ref in _refs(package)}
        type_logical_by_name = {
            _name(releases[ref["resource_ref"]][1]): logical
            for logical, ref in by_logical.items()
            if ref["kind"] == "schema" and releases[ref["resource_ref"]][1].get("scope") == "entity"
        }

        for logical, ref in by_logical.items():
            if ref["kind"] != "entity-view":
                continue
            entity_type_id = releases[ref["resource_ref"]][1]["entityTypeId"]
            targets = {dep["target"] for dep in ref.get("dependencies") or []}
            assert type_logical_by_name[entity_type_id] in targets, (
                f"{logical} renders {entity_type_id} but does not depend on the resource "
                "that creates it"
            )

    def test_every_page_depends_on_the_contracts_it_binds(self, package, releases) -> None:
        """A section bound to a relationship type the catalog does not hold is
        ENTITYVIEW-019 — BLOCKING, raised at publish, which is the activation step of the
        page's own plan level. So the contract has to be published first, and only an
        edge says so."""
        by_logical = {ref["logical_id"]: ref for ref in _refs(package)}
        contract_logical_by_name = {
            _name(releases[ref["resource_ref"]][1]): logical
            for logical, ref in by_logical.items()
            if ref["kind"] == "schema"
            and releases[ref["resource_ref"]][1].get("scope") == "relationship"
        }

        for logical, ref in by_logical.items():
            if ref["kind"] != "entity-view":
                continue
            body = releases[ref["resource_ref"]][1]
            bound = {
                section["relationshipProfile"]["relationshipType"]
                for section in body["sections"]
                if section.get("relationshipProfile")
            }
            targets = {dep["target"] for dep in ref.get("dependencies") or []}
            for relationship_type in bound:
                assert contract_logical_by_name[relationship_type] in targets, (
                    f"{logical} binds {relationship_type} but does not depend on the "
                    "resource that creates it"
                )

    def test_the_package_is_whole_package_only(self, package) -> None:
        """Half of this package is a guaranteed refusal. A page without its type is
        ENTITYVIEW-002; a type without its page silently falls back to the generic
        ladder. The policy is what stops a partial adoption being offered at all."""
        assert package["spec"]["import_policy"]["mode"] == "whole-package-only"

    def test_it_waits_for_no_bindings(self, package, releases) -> None:
        """`activation: require-bindings` on a package with nothing to bind parks the
        import forever waiting for a credential it has nothing to use — the exact defect
        `sports-review-suite` 1.2.0 shipped."""
        assert package["spec"]["import_policy"]["activation"] == "none"
        assert (package["spec"].get("node_requirements") or []) == []
        for ref in _refs(package):
            manifest, _body = releases[ref["resource_ref"]]
            assert (manifest["spec"].get("variables") or []) == [], ref["resource_ref"]
            assert (manifest["spec"].get("node_requirements") or []) == [], ref["resource_ref"]


class TestThePlanOrdersItCorrectly:
    """Asserted through the REAL planner, over the real edges.

    Reading the manifest's `dependencies` back would only prove the manifest says what
    the manifest says. What matters is the LEVELS the planner derives, because levels are
    what order both creation and activation.
    """

    def _levels(self, package, releases) -> list[list[str]]:
        from templates.domain.import_plan import (
            EntryRef,
            PlanResourceInput,
            PlanSource,
            build_plan,
        )

        resources = []
        edges = []
        for ref in _refs(package):
            manifest, _body = releases[ref["resource_ref"]]
            resources.append(
                PlanResourceInput(
                    resource_logical_id=ref["logical_id"],
                    kind=ref["kind"],
                    source_resource_id=ref["resource_ref"],
                    resolved_version=PACKAGE_VERSION,
                    declared_version_range=ref["version_range"],
                    variant=manifest["metadata"].get("variant"),
                )
            )
            for dep in ref.get("dependencies") or []:
                edges.append({"from": ref["logical_id"], "to": dep["target"], "type": dep["type"]})

        plan = build_plan(
            PlanSource(
                entry=EntryRef(plane="package", entry_id=PACKAGE_ID, version=PACKAGE_VERSION),
                resources=resources,
                edges=edges,
            )
        )
        return [list(level) for level in plan.levels]

    def test_types_come_first_contracts_next_pages_last(self, package, releases) -> None:
        levels = self._levels(package, releases)
        level_of = {logical: index for index, level in enumerate(levels) for logical in level}

        types = [k for k in level_of if k.startswith("schema.type.")]
        contracts = [k for k in level_of if k.startswith("schema.rel.")]
        pages = [k for k in level_of if k.startswith("view.")]
        assert len(types) == 4 and len(contracts) == 2 and len(pages) == 4

        assert max(level_of[k] for k in types) < min(level_of[k] for k in contracts)
        assert max(level_of[k] for k in contracts) < min(level_of[k] for k in pages)

    def test_the_plan_is_not_one_flat_level(self, package, releases) -> None:
        """The anti-vacuity guard for the row above. If the edges were dropped the
        planner would return a single level containing everything, and `max(...) <
        min(...)` over one level is false — but only because the sets are non-empty,
        which is easy to lose. Assert the shape directly."""
        levels = self._levels(package, releases)
        assert len(levels) >= 3, levels


class TestItIsNeverAutoHydrated:
    """. BOTH halves, because either one alone lets it through.

    The manifest marker (`spec.hydration.auto`) is a claim of unattended-import fitness
    that the publish gates enforce a no-park rule against; the CDK constant tuples are
    what a deploy actually instantiates. Synth asserts pinned ⇒ marked, so a marker
    without a pin hydrates nothing today — but it is an invitation, and the AC says
    never.
    """

    def test_the_package_manifest_declares_no_hydration_marker(self, package) -> None:
        assert (package["spec"].get("hydration") or {}).get("auto", False) is False

    def test_no_release_in_the_package_declares_one_either(self, package, releases) -> None:
        for ref in _refs(package):
            manifest, _body = releases[ref["resource_ref"]]
            auto = (manifest["spec"].get("hydration") or {}).get("auto", False)
            assert auto is False, f"{ref['resource_ref']} declares hydration.auto"

    def test_it_is_pinned_in_no_hydration_tuple(self) -> None:
        """Read out of the CDK constants file's SOURCE.

        Imported would be better, but `infra` is not on the backend test path — the same
        reason `test_view_semantics_shipped_seeds` parses the seeder. A substring check
        over the source is coarse and it is enough for this claim: the package id appears
        nowhere in the file at all.
        """
        constants = (
            Path(__file__).resolve().parents[3]
            / "infra"
            / "constants"
            / "_services"
            / "templates.py"
        )
        assert constants.exists(), constants
        source = constants.read_text()
        assert PACKAGE_ID not in source, (
            f"{PACKAGE_ID} appears in the hydration constants; AC4 says this package is "
            "never auto-hydrated"
        )
        for resource_ref in (
            "series-entity-view",
            "season-entity-view",
            "episode-entity-view",
            "event-entity-view",
        ):
            assert resource_ref not in source, resource_ref

    def test_every_page_is_tenant_scope(self, package, releases) -> None:
        """The other reason hydrating this package would be wrong, and the reason a
        tenant CAN import it.

        `scope: platform` routes the create into the reserved SYSTEM partition, which
        `definition_gate` fences to the deploy-time installer (ENTITYVIEW-005) — the
        import engine signs on the initiating USER's behalf, so a tenant importing a
        platform-scope view is refused outright. Five of the nine entity-view releases
        that predate this package are platform-scope, which is why the template-diff review found that
        re-adopt could land for none of them.
        """
        for _ref, (_manifest, body) in _of_kind(package, releases, kind="entity-view").items():
            assert body["scope"] == "tenant", body["entityTypeId"]


class TestTheSequenceConvention:
    """OQ-3, decided in this package: ONE contract, not two."""

    def test_previous_is_the_reverse_edge_of_next(self, package, releases) -> None:
        contracts = _of_kind(package, releases, scope="relationship")
        by_name = {_name(body): body for _manifest, body in contracts.values()}

        assert set(by_name) == {"part-of-production", "next-in-sequence"}, (
            "two contracts exactly — a separate `previousInSequence` would be a second "
            "row that must agree with the first, with nothing keeping them in step"
        )
        sequence = by_name["next-in-sequence"]["relationship"]
        assert sequence["reverseLabel"] == "Previous In Sequence"
        assert sequence["cardinality"] == "one_to_one"
        assert sequence["allowCircular"] is False, "a sequence that closes is not a sequence"
        assert sequence["hierarchy"] is False, "sequence is not ancestry"

    def test_the_ordinal_fields_point_at_the_edge_as_the_ordering(self, package, releases) -> None:
        """`seasonNumber` / `episodeNumber` are what a human reads; the edge is what the
        platform walks. Split runs, mid-season specials and renumbered re-releases all
        break ordinal arithmetic and none of them break an explicit edge.

        Asserted as a POSITIVE claim — each ordinal's description names the contract that
        is the ordering. The first version of this row was a fuzzy "the word sequence must
        not appear" check, which failed on a description that said exactly the right thing.
        A test that cannot express what it wants should not be guessing at what it does
        not want.
        """
        types = _of_kind(package, releases, scope="entity")
        by_name = {_name(body): body for _manifest, body in types.values()}
        for type_name, ordinal in (("season", "seasonNumber"), ("episode", "episodeNumber")):
            # The field is still DECLARED here — what moved is where its prose lives. A V2
            # body references a catalog field by id and carries no per-declaration
            # description, because one description on the catalog field serves every block
            # that mounts it. So the wording guarantee is asserted where the catalog is
            # importable (`tests/schema/domain/test_ordinal_fields_name_their_ordering.py`)
            # and what is checked here is the structural half: the ordinal exists, and the
            # contract that IS the ordering ships in the same package.
            assert any(f["name"] == ordinal for f in by_name[type_name]["fields"]), (
                f"{type_name} declares no {ordinal}"
            )
            contracts = _of_kind(package, releases, scope="relationship")
            assert "next-in-sequence" in {_name(b) for _m, b in contracts.values()}, (
                f"{type_name}.{ordinal} is an ordinal but the package ships no "
                "next-in-sequence contract, so nothing expresses the actual ordering"
            )
            # And it is not itself presented as the sequence: no page sorts on it.
            for _ref, (_m, view_body) in _of_kind(package, releases, kind="entity-view").items():
                if view_body["entityTypeId"] != type_name:
                    continue
                for section in view_body["sections"]:
                    sort = (section.get("relationshipProfile") or {}).get("sort") or {}
                    assert sort.get("field") != ordinal, (
                        f"{type_name}.{section['id']} sorts on {ordinal}; the sequence is the edge"
                    )


class TestTheHierarchyContractDoesNotCollideWithThePlatformSeeded:
    """The defect this package was one rename away from shipping.

    `partOf` is already the platform's seeded hierarchy contract — planted on every
    deployment by the Schema service's system type seeder as `location -> location`,
    many_to_one, hierarchy=True. A package contract also named `partOf` would give a
    tenant two contracts with one name, one in the SYSTEM partition and one in theirs,
    and `validate_semantics` resolves a relationship type BY NAME across both. The
    episode page's ancestry section would then have resolved the seeded contract, whose
    endpoints are location and location — and `episode` is not one of them, so every
    publish of this package's headline page would have been a blocking ENTITYVIEW-026.
    """

    def test_the_package_does_not_ship_a_second_part_of(self, package, releases) -> None:
        contracts = _of_kind(package, releases, scope="relationship")
        names = {_name(body) for _manifest, body in contracts.values()}
        assert "partOf" not in names

    def test_no_page_binds_the_seeded_part_of(self, package, releases) -> None:
        for _ref, (_manifest, body) in _of_kind(package, releases, kind="entity-view").items():
            for section in body["sections"]:
                profile = section.get("relationshipProfile")
                if not profile:
                    continue
                assert profile["relationshipType"] != "partOf", (
                    f"{body['entityTypeId']}.{section['id']} binds the platform's seeded "
                    "location->location contract; an episodic type is not one of its "
                    "endpoints (ENTITYVIEW-026)"
                )

    def test_the_seeder_still_owns_the_name_this_test_is_about(self) -> None:
        """The premise. If the platform ever renames or drops its seeded `partOf`, the
        reasoning above stops applying and this file is where that should be noticed —
        rather than the two rows above quietly becoming assertions about nothing."""
        manifest = (
            Path(__file__).resolve().parents[2]
            / "src"
            / "schema"
            / "domain"
            / "catalog"
            / "blocks.json"
        )
        blocks = {b["namespace"]: b for b in json.loads(manifest.read_text())["blocks"]}
        assert "relationship.part-of" in blocks
        assert blocks["relationship.part-of"]["relationship"]["source_types"] == [
            "location",
            "production-location",
        ]

    def test_the_hierarchy_contract_is_target_is_parent(self, package, releases) -> None:
        """`hierarchy: true` is what makes the ancestry chain and the breadcrumb
        resolvable — the Entity Service's ancestry walker keys on `hierarchy=True`
        RELTYPE# rows. Without it the two pages that show ancestry show nothing, and no
        rule in the platform would object."""
        contracts = _of_kind(package, releases, scope="relationship")
        by_name = {_name(body): body for _manifest, body in contracts.values()}
        hierarchy = by_name["part-of-production"]["relationship"]
        assert hierarchy["hierarchy"] is True
        assert hierarchy["cardinality"] == "many_to_one"
        assert hierarchy["allowCircular"] is False
        # Target-is-parent: an episode's parent is a season, so season is a TARGET.
        assert "episode" in hierarchy["sourceTypes"]
        assert "season" in hierarchy["targetTypes"]
        assert "series" in hierarchy["targetTypes"]


class TestEveryPageBindsOnlyWhatThePackageShips:
    """Why the four pages are the first shipped compositions with zero findings.

    Every earlier one was authored against a vocabulary it did not ship —
    `has-participant` connects interview/story, `featuredIn` and `shotAt` are defined
    nowhere at all. This package binds its own two contracts and nothing else, which is
    the whole reason `test_view_semantics_shipped_seeds` can hold four empty sets.
    """

    def test_no_page_binds_a_relationship_type_from_outside_the_package(
        self, package, releases
    ) -> None:
        contracts = _of_kind(package, releases, scope="relationship")
        own = {_name(body) for _manifest, body in contracts.values()}
        for _ref, (_manifest, body) in _of_kind(package, releases, kind="entity-view").items():
            for section in body["sections"]:
                profile = section.get("relationshipProfile")
                if not profile:
                    continue
                assert profile["relationshipType"] in own, (
                    f"{body['entityTypeId']}.{section['id']} binds "
                    f"{profile['relationshipType']!r}, which this package does not ship"
                )

    def test_every_bound_relationship_can_actually_touch_the_page_type(
        self, package, releases
    ) -> None:
        """Endpoint legality, asserted over the package's own facts.

        The semantic suite already proves the gate is satisfied. This row proves the
        REASON, so that a future edit which adds a section and a contract endpoint in the
        same change cannot pass by accident: the page's type must be an endpoint of every
        contract it binds.
        """
        contracts = _of_kind(package, releases, scope="relationship")
        endpoints = {
            _name(body): set(body["relationship"]["sourceTypes"])
            | set(body["relationship"]["targetTypes"])
            for _manifest, body in contracts.values()
        }
        for _ref, (_manifest, body) in _of_kind(package, releases, kind="entity-view").items():
            entity_type_id = body["entityTypeId"]
            for section in body["sections"]:
                profile = section.get("relationshipProfile")
                if not profile:
                    continue
                relationship_type = profile["relationshipType"]
                assert entity_type_id in endpoints[relationship_type], (
                    f"{entity_type_id}.{section['id']} binds {relationship_type}, which "
                    f"connects {sorted(endpoints[relationship_type])} — this section "
                    "could never have rows"
                )

    def test_no_page_binds_an_edge_field_its_contract_does_not_declare(
        self, package, releases
    ) -> None:
        """ENTITYVIEW-028, the finding four of the nine earlier compositions carry: an
        `edgeFields` entry the relationship's contract does not declare (the event
        archetype's `role` against a `has-participant` that declared `participantRole`)."""
        contracts = _of_kind(package, releases, scope="relationship")
        declared = {
            _name(body): {f["name"] for f in body.get("fields") or []}
            for _manifest, body in contracts.values()
        }
        for _ref, (_manifest, body) in _of_kind(package, releases, kind="entity-view").items():
            for section in body["sections"]:
                profile = section.get("relationshipProfile") or {}
                for edge_field in profile.get("edgeFields") or []:
                    assert edge_field in declared[profile["relationshipType"]], (
                        f"{body['entityTypeId']}.{section['id']} binds edge field "
                        f"{edge_field!r} which {profile['relationshipType']} does not declare"
                    )

    def test_every_header_and_field_binding_names_a_field_its_type_declares(
        self, package, releases
    ) -> None:
        """The binding rules the SEMANTIC suite cannot run for these types.

        `validate_semantics` skips field-level rules when the type's field set is
        unresolvable, and these four types are not system-seeded — so the semantic suite
        evaluates the four pages with `fieldSetResolved: false` and every binding rule
        switched OFF. Its four empty sets are therefore weaker evidence than they look.
        This row supplies the missing half from the package's own schemas.
        """
        types = _of_kind(package, releases, scope="entity")
        fields_by_type = {
            _name(body): {f["name"] for f in body["fields"]} | {"id"}
            for _manifest, body in types.values()
        }
        for _ref, (_manifest, body) in _of_kind(package, releases, kind="entity-view").items():
            available = fields_by_type[body["entityTypeId"]]
            header = body["header"]
            bindings = [header["titleBinding"]]
            bindings += header.get("subtitleBindings") or []
            bindings += header.get("badgeBindings") or []
            for section in body["sections"]:
                bindings += (section.get("bindings") or {}).get("fields") or []
            for binding in bindings:
                assert binding in available, (
                    f"{body['entityTypeId']} binds {binding!r}, which its schema does "
                    f"not declare (has: {sorted(available)})"
                )

    def test_the_presentation_pointers_name_declared_fields_too(self, package, releases) -> None:
        """Same gap, one service over: the jobs on `presentation.fieldDisplay` and
        `listColumns` / `facetOrder` are validated by the Schema service at write time,
        which no test in this repo runs over shipped bodies."""
        types = _of_kind(package, releases, scope="entity")
        for _ref, (_manifest, body) in types.items():
            declared = {f["name"] for f in body["fields"]} | {"id"}
            presentation = body.get("presentation") or {}
            pointers = [e["name"] for e in presentation.get("fieldDisplay") or [] if e.get("job")]
            pointers += presentation.get("listColumns") or []
            pointers += presentation.get("facetOrder") or []
            for pointer in [p for p in pointers if p]:
                assert pointer in declared, f"{body['name']}.presentation -> {pointer!r}"
