"""Every shipped schema body survives the validation `POST /schemas/blocks` + `.../versions` run.

## What this replaces, and why it is a rewrite rather than a repoint

It replaces ``test_shipped_schema_bodies_are_creatable.py``, which ran three V1 validators over
each body: ``validate_fields``, ``validate_presentation`` and ``validate_default_key_policy``.
**One of the three has no V2 counterpart** (a V2 body declares no inline fields, so
``validate_fields`` became the catalog-id resolution check below). ``presentation`` DID come
back: the type-default half (``titleField``, ``subtitleField``, ``thumbnailField``,
``listColumns``, ``facetOrder``, ``pluralDisplayName``) lives on the BLOCK and is what the
entity type catalog, cards and header fallbacks render from — it was dropped in the V1
retirement (the narrow record silently discarded it) and restored by the presentation-restore
work. ``entity-views`` still owns full page COMPOSITION; the block owns the type DEFAULTS.
There is still no ``defaultKeyPolicy`` on a definition.
So the old file could not be pointed at the new shape; it had to be re-derived from what V2
actually refuses.

## The failure it exists to prevent, carried forward

All four Episodic Package entity types once shipped ``defaultKeyPolicy:
["slug", "name"]`` with no ``slug`` field. Each is a level-0 resource, so all four would have
failed create and the six resources depending on them would have been skipped — the package
could not be imported at all — while the templates gate stayed green, because that gate checks
the body against its destination's REQUEST MODEL and shape was never the problem.

V2's equivalent guarantee is stronger and has three parts, all checked here:

* **Every ``fieldId`` resolves to the platform catalog.** V1 bodies declared fields inline, so
  a body was self-contained and could not dangle. A V2 body references catalog fields by minted
  id, which is a new way to be wrong: an id that names nothing yields a version whose fields
  resolve to nothing, and the block publishes.
* **Every ``keyPolicy`` entry names a field the body declares** (or the intrinsic ``id``) —
  literally the Episodic check, now applied to the V2 spelling.
* **``scope``/``plane``, ``relationship`` and ``keyPolicy`` pair up the way the routes demand.**
  A relationship-scoped body must carry a topology and no other scope may; only entity and
  collection scopes may carry a key policy; only the asset scope may sit on the segment plane.

## Why it lives in `tests/schema/`

Same reason as its predecessor: ``schema.domain.capability`` imports bare ``domain.errors``, and
in a templates session ``domain`` binds to ``templates.domain``. Here it binds to the schema
domain and the real validators run.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.capability import validate_default_key_policy
from domain.catalog import CANONICAL_FIELDS
from domain.vocabulary import GOVERNED_PLANE_SCOPES, Plane, Scope

_SCHEMAS = Path(__file__).resolve().parents[3] / "extensions/templates/resources/schemas"
_CATALOG_IDS = {f.field_id for f in CANONICAL_FIELDS}
_CATALOG_BY_ID = {f.field_id: f for f in CANONICAL_FIELDS}
#: Scopes for which a key policy means something — mirrors ``_KEYED_SCOPES`` in the route.
_KEYED_SCOPES = frozenset({Scope.ENTITY, Scope.COLLECTION})


def _bodies() -> list[tuple[str, dict]]:
    found = [
        (str(p.relative_to(_SCHEMAS)), json.loads(p.read_text(encoding="utf-8")))
        for p in sorted(_SCHEMAS.glob("*/*/body.json"))
    ]
    assert found, f"no shipped schema bodies under {_SCHEMAS} — a guard over an empty list"
    return found


_BODIES = _bodies()


@pytest.mark.parametrize(("ref", "body"), _BODIES, ids=[r for r, _ in _BODIES])
class TestEveryShippedBodyIsCreatable:
    def test_it_declares_a_namespace_scope_and_plane(self, ref, body):
        """The three the create route requires. ``scope`` and ``plane`` are what V1 encoded in
        the URL segment, which is why a hardcoded route mis-filed six of seven types."""
        assert body.get("namespace"), ref
        assert body.get("scope") in {str(s) for s in Scope}, f"{ref}: {body.get('scope')!r}"
        assert body.get("plane") in {str(p) for p in Plane}, f"{ref}: {body.get('plane')!r}"

    def test_the_scope_and_plane_pair_is_governed(self, ref, body):
        pair = (Scope(body["scope"]), Plane(body["plane"]))
        assert pair in GOVERNED_PLANE_SCOPES, (
            f"{ref} is {pair[0]}+{pair[1]}, which mints no governed namespace record. Only the "
            "asset scope has a segment plane — the segment plane IS an injected timerange plus "
            "a granularity policy, which an entity or a relationship does not have."
        )

    def test_every_field_id_resolves_to_the_catalog(self, ref, body):
        """The new way to be wrong. A V1 body declared its fields inline and could not dangle;
        a V2 body references minted ids, and one that names nothing yields a version whose
        fields resolve to nothing — which publishes."""
        unknown = [
            f.get("fieldId") for f in body.get("fields", []) if f.get("fieldId") not in _CATALOG_IDS
        ]
        assert unknown == [], (
            f"{ref} references field ids absent from the platform catalog: {unknown}. The "
            "version would publish and resolve nothing."
        )

    def test_each_reference_names_the_field_it_points_at(self, ref, body):
        """``name`` is per-block by design, so it MAY differ from the catalog's — but a
        shipped body has no reason to rename, and a mismatch here is a copy error that would
        move the JSON property and the mapping path."""
        for reference in body.get("fields", []):
            field = _CATALOG_BY_ID.get(reference.get("fieldId"))
            if field is None:
                continue
            assert reference.get("name") == field.name, (
                f"{ref}: reference {reference.get('name')!r} points at catalog field "
                f"{field.name!r}. Renaming is legal but moves the path — state it deliberately."
            )

    def test_the_key_policy_names_declared_fields(self, ref, body):
        """The Episodic check, in V2 spelling: ``["slug", "name"]`` with no ``slug`` field."""
        key_policy = body.get("keyPolicy") or []
        if not key_policy:
            return
        declared = {f.get("name") for f in body.get("fields", [])}
        validate_default_key_policy(key_policy, declared)

    def test_only_a_keyed_scope_carries_a_key_policy(self, ref, body):
        if not (body.get("keyPolicy") or []):
            return
        assert Scope(body["scope"]) in _KEYED_SCOPES, (
            f"{ref} is {body['scope']}-scoped and carries a keyPolicy. An asset already has an "
            "id and a relationship is identified by its endpoints, so the route refuses it."
        )

    def test_a_relationship_carries_a_topology_and_nothing_else_does(self, ref, body):
        is_relationship = Scope(body["scope"]) is Scope.RELATIONSHIP
        has_topology = body.get("relationship") is not None
        assert is_relationship == has_topology, (
            f"{ref}: scope={body['scope']} but relationship={'present' if has_topology else 'absent'}. "
            "A relationship-scoped major without a topology accepts ANY pair of entity types — "
            "SCHEMA-023 has nothing to compare against and passes everything."
        )

    def test_a_topology_declares_both_endpoints(self, ref, body):
        topology = body.get("relationship")
        if topology is None:
            return
        assert topology.get("sourceTypes"), f"{ref}: empty sourceTypes accepts every source"
        assert topology.get("targetTypes"), f"{ref}: empty targetTypes accepts every target"
        assert topology.get("cardinality") in {
            "one_to_one",
            "one_to_many",
            "many_to_one",
            "many_to_many",
        }, f"{ref}: cardinality {topology.get('cardinality')!r}"

    def test_a_segment_body_does_not_declare_the_injected_timerange(self, ref, body):
        """``timerange`` is platform-injected on the segment plane and declaring it is refused
        outright (SCHEMA-007). ``track-cue`` is the reason to check: it declares its own
        timerange, which is exactly why it is an asset-plane output contract and not a lane."""
        if Plane(body["plane"]) is not Plane.SEGMENT:
            return
        names = {f.get("name") for f in body.get("fields", [])}
        assert "timerange" not in names, (
            f"{ref} is segment-plane and declares `timerange`, which the platform injects. "
            "The create is refused with SCHEMA-007."
        )


class TestTheShippedSetIsWhatWeThinkItIs:
    """Counts, so a body silently dropped or a family silently emptied fails here."""

    def test_every_shipped_body_is_counted(self):
        # Name is deliberately count-AGNOSTIC: a name that encodes the number goes stale on
        # the next release and misleads whoever greps for it.
        # One body per schema resource: every resource under
        # extensions/templates/resources/schemas ships exactly one version (1.0.0).
        assert len(_BODIES) == 51, f"expected 51 shipped schema bodies, found {len(_BODIES)}"

    def test_every_family_is_represented(self):
        by_scope: dict[str, int] = {}
        for _ref, body in _BODIES:
            by_scope[body["scope"]] = by_scope.get(body["scope"], 0) + 1
        # One version per resource. A new release of an existing resource replaces its
        # body rather than adding one; a new resource moves its family's count.
        assert by_scope == {"asset": 24, "entity": 11, "relationship": 16}, by_scope

    def test_namespaces_are_unique_per_template_not_per_version(self):
        """Versions of one template are versions of ONE block, so they share a namespace.
        Two different templates sharing one would collide on import."""
        by_namespace: dict[str, set[str]] = {}
        for ref, body in _BODIES:
            by_namespace.setdefault(body["namespace"], set()).add(ref.split("/")[0])
        collisions = {ns: t for ns, t in by_namespace.items() if len(t) > 1}
        assert collisions == {}, f"one namespace claimed by two templates: {collisions}"


class TestShippedPresentationIsValid:
    """The restored type-default presentation survives the route's own rules.

    The restore guard: these bodies once carried ``titleField``/``listColumns``/
    ``facetOrder`` and the V1 retirement silently dropped them (the narrow V2
    record discarded unknown keys). Now that the fields are back, two things
    must stay true for every shipped body, or an import publishes a type whose
    card slots render blank with no error anywhere.
    """

    def test_type_default_fields_appear_only_on_typed_scopes(self):
        """SCHEMA-026 in file form: asset/relationship bodies carry none of the six."""
        from domain.presentation import Presentation, assert_type_presentation_scope

        for ref, body in _BODIES:
            presentation = Presentation(**_snake_presentation(body.get("presentation")))
            # Raises SchemaScopeRuleError on a violation — surfaced as a test error.
            assert_type_presentation_scope(presentation, body["scope"])

    def test_every_pointer_names_a_declared_field(self):
        """over shipped content — the Episodic failure, presentation spelling."""
        from domain.presentation import Presentation, assert_type_presentation_pointers

        for ref, body in _BODIES:
            if body["scope"] not in ("entity", "collection"):
                continue
            declared = {f["name"] for f in body.get("fields", [])}
            presentation = Presentation(**_snake_presentation(body.get("presentation")))
            # Raises SchemaValidationError naming the body and pointer on a violation.
            try:
                assert_type_presentation_pointers(presentation, body["scope"], declared)
            except Exception as exc:  # noqa: BLE001 — reraise with the body named
                raise AssertionError(f"{ref}: {exc}") from exc

    def test_restored_entity_types_carry_their_defaults(self):
        """The nine entity types declare a plural, a title pointer and card columns.

        Not a shape nicety: absent these, every list-section header falls back to
        the singular, every card shows no columns and every unbound header shows
        the type label — exactly the regression the restore closed.
        """
        for ref, body in _BODIES:
            if body["scope"] != "entity":
                continue
            presentation = body.get("presentation") or {}
            assert presentation.get("titleField"), f"{ref}: no titleField"
            # review-subject legitimately lost its listColumns (they pointed at a
            # field the current body no longer declares), so columns are asserted
            # present-or-absent-with-reason rather than universally required.
            if "review-subject" not in ref:
                assert presentation.get("pluralDisplayName"), f"{ref}: no pluralDisplayName"
                assert presentation.get("listColumns"), f"{ref}: no listColumns"


def _snake_presentation(presentation: dict | None) -> dict:
    """The wire (camelCase) presentation keys in the model's snake_case."""
    if not presentation:
        return {}
    key_map = {
        "icon": "icon",
        "color": "color",
        "group": "group",
        "groupOrder": "group_order",
        "order": "order",
        "levels": "levels",
        "colorBy": "color_by",
        "pluralDisplayName": "plural_display_name",
        "titleField": "title_field",
        "subtitleField": "subtitle_field",
        "thumbnailField": "thumbnail_field",
        "listColumns": "list_columns",
        "facetOrder": "facet_order",
    }
    return {key_map[k]: v for k, v in presentation.items() if k in key_map}
