"""The two reference seeds against DESIGN's own composition lists.

A review found that **no test looked at a seed's composition**.
`TestShippedEntityViewSeedsValidate` checks that each body validates against
`contracts/entity-view-definition/view-definition.schema.json`, that the engine
injects nothing, that `actions` is empty and that scope agrees with the hydration
marker — all correct, and none of them a composition. The proof was a mutation:
the Person seed reduced to **zero sections with its groups removed** left 230 tests
passing.

That gap matters more here than it would for most content, for two reasons.

**The contract cannot be the gate.** `bindings` is `{"type": "object"}` with no
`additionalProperties: false` and no required `fields` — deliberately, because
binding resolution is the semantic validator's job (which did not
exist yet). So `{"coordinates": "coordinates"}` validates perfectly and resolves to
nothing: `boundFieldNames` reads `bindings.fields` and only that, and
`TimelineSection`'s own comment says *"`bindings.fields` is the only channel a
timeline has"*. The original seeds were written against the schema rather than
against the readers, and every one of them validated.

**Nobody downstream can repair it.** These are `scope: platform` definitions in the
`TENANT#SYSTEM` partition. A tenant cannot edit one, so a mis-authored platform
seed is a broken Default Entity Page for every tenant on the deployment until a
redeploy — which is exactly the AC clause at stake: *"a fresh tenant renders Person
and Location Default Entity Pages on first login with zero tenant action"*.

So these rows assert the composition the AC promises, from `DESIGN.md`'s own tables:

* **Person** (`DESIGN.md:264-268`, Arrangement A) — four groups
  `appearances`/`timeline`/`assets`/`related`, two `rail` sections, `related`
  holding three relationship-list sections plus the graph launcher, portrait key
  art at the seeded 4:5 preset, and no breadcrumb (*"Person has no hierarchy
  relation: absent, never broken"*).
* **Location** (`DESIGN.md:309-322`, Arrangement B) — groupless (*"the view defines
  NO groups"*), six sections, sections 1–2 in zone A, 3–6 in zone B, one map section
  owning the geo lines, and the `cards` renderer on Shows.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SEEDS = _REPO / "extensions" / "templates" / "resources" / "entity-views"


def _body(entry_id: str) -> dict[str, Any]:
    return json.loads((_SEEDS / entry_id / "1.0.0" / "body.json").read_text(encoding="utf-8"))


def _sections(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {section["id"]: section for section in body["sections"]}


def _zone(section: dict[str, Any]) -> str | None:
    """The zone a placement states, or ``None`` for a rail/group placement.

    Mirrors the renderer's `zoneOf` default (`layout.ts`: `placement?.zone ?? 'a'`)
    only where a zone is meaningful — a group placement's absent zone is not "zone
    a on the page", it is "zone a within the band".
    """
    placement = section.get("placement") or {}
    if "rail" in placement or "group" in placement:
        return None
    return placement.get("zone", "a")


class TestThePersonReferenceComposition:
    """`DESIGN.md:264-268` — Arrangement A, the identity-rail instance."""

    @pytest.fixture
    def body(self) -> dict[str, Any]:
        return _body("person-entity-view")

    def test_it_is_the_rail_arrangement_for_the_person_type_at_platform_scope(self, body):
        assert body["entityTypeId"] == "person"
        assert body["scope"] == "platform"
        assert body["arrangement"] == "rail"

    def test_the_four_groups_are_designs_four_in_designs_order(self, body):
        # Order is load-bearing: `groups[]` is ORDERED and it is also jump-chip
        # order, which DESIGN states as "Appearances 9 · Timeline 7 · Assets 18 ·
        # Related 9".
        assert [group["id"] for group in body["groups"]] == [
            "appearances",
            "timeline",
            "assets",
            "related",
        ]

    def test_two_sections_are_rail_placements(self, body):
        """*"The rail metadata and Bio cards are Sections with placement `rail` —
        exempt from grouping, chips, and scrollspy; counted in the budget."*"""
        rail = [s["id"] for s in body["sections"] if (s.get("placement") or {}).get("rail")]
        assert rail == ["profile", "bio"]

    def test_related_holds_four_relationship_lists_plus_the_graph_launcher(self, body):
        """DESIGN's group-count demonstration: *"ONE group holding three
        relationship-card Sections (Locations · Events · Organizations) + the graph
        launcher"*, and *"Related = 4+3+2"*.

        EXTENDED beyond DESIGN, deliberately and with sign-off: a FOURTH list,
        `mentioned-in`, binding `mentions`. The news-persona pipelines write
        ``interview -mentions-> person`` and ``asset -mentions-> person``, and this page
        had no section for either — the graph was populated and the page was silent,
        which no test could see because nothing checked that the edges a shipped
        pipeline writes have somewhere to land.

        Its `previewSize` is 2, continuing DESIGN's descending 4·3·2 rather than
        restarting it, so the jump chip reads `Related 11` (4+3+2+2) instead of `9`.
        The chip count is derived from the sections, so it follows the composition;
        it is recorded here because DESIGN states the old number and a reader
        comparing the two should find the discrepancy explained rather than
        surprising.
        """
        members = [
            s for s in body["sections"] if (s.get("placement") or {}).get("group") == "related"
        ]
        assert [s["component"] for s in members] == [
            "relationship-list",
            "relationship-list",
            "relationship-list",
            "relationship-list",
            "graph-launcher",
        ]
        # The graph launcher stays LAST. It is the escape hatch from the summarised
        # lists above it, so a list appended after it would read as content the
        # launcher introduces.
        assert members[-1]["component"] == "graph-launcher"
        # And the extension is the mentions list specifically, not any fourth list:
        # this row is what would fail if a later change appended something else here.
        assert [
            (s.get("relationshipProfile") or {}).get("relationshipType") for s in members[:-1]
        ] == ["shot-at", "has-participant", "affiliated-with", "mentions"]

    def test_the_key_art_is_the_seeded_portrait_preset_and_there_is_no_breadcrumb(self, body):
        """4:5 — *"the mock's 4/4.6 is a mock artifact, reference-render rounding"*.
        And no breadcrumb, because Person has no hierarchy relation: the seeded
        `partOf` contract is location→location ("absent never broken")."""
        header = body["header"]
        assert header["keyArt"] is True
        assert header["aspect"] == "4:5"
        assert header["breadcrumb"] is False

    def test_the_subtitle_is_designs_composite_binding(self, body):
        """*"Director · Writer · b. 1984"* — ordered multi-field, and both fields are
        really seeded on the `person` type (`system_type_seeder`: `role`,
        `birthDate`)."""
        assert body["header"]["subtitleBindings"] == ["role", "birthDate"]


class TestTheLocationReferenceComposition:
    """`DESIGN.md:309-322` — Arrangement B, stacked header + column zones."""

    @pytest.fixture
    def body(self) -> dict[str, Any]:
        return _body("location-entity-view")

    def test_it_is_the_stacked_arrangement_for_the_location_type_at_platform_scope(self, body):
        assert body["entityTypeId"] == "location"
        assert body["scope"] == "platform"
        assert body["arrangement"] == "stacked"

    def test_it_defines_no_groups_which_is_what_makes_the_zones_page_level(self, body):
        """*"No jump bar on Location — the view defines NO groups (a groupless view
        per the all-or-nothing grouping model)"*. This is also the composition that
        needed Decision 2: before the `placement` relaxation a groupless section
        could not state a zone at all, so this view was inexpressible."""
        # Absent and empty both mean groupless — `partitionSections` reads
        # `groups ?? []` — and this seed omits the key, which is the cleaner
        # authoring of "there are none".
        assert not body.get("groups")
        # And no section may name one, or `partitionSections` would route it to
        # `ungrouped` as a DANGLING reference (rendered, plus a logged warning)
        # rather than into the page-level zone grid this composition needs.
        assert all("group" not in (s.get("placement") or {}) for s in body["sections"])
        # `shouldRenderJumpBar` is `bands.length >= 2`, and a groupless view has no
        # bands — so asserting the absence of groups IS asserting the absent bar.

    def test_designs_six_regions_are_seven_sections_in_designs_order(self, body):
        """DESIGN's six regions, plus a seventh added with sign-off.

        `mentioned-in` binds `mentions`, which the news-persona pipelines write to
        locations (``interview -mentions-> location`` and ``asset -mentions-> location``)
        and which this page had no section for. Placed after `based-here` and before
        the graph launcher, so DESIGN's six keep both their order and their zones and
        the launcher stays last.
        """
        assert [s["id"] for s in body["sections"]] == [
            "map",
            "assets",
            "activity",
            "shows",
            "based-here",
            "mentioned-in",
            "graph",
        ]

    def test_the_zone_split_is_designs_one_two_then_three_to_six(self, body):
        """The design's table: zone A · 1 (map), 2 (assets); zone B · 3 (activity),
        4 (shows), 5 (affiliations: `based-here`), 6 (graph launcher).

        DESIGN's region 5 is organizations, but no relationship type connects a location
        to an organization, so that section could never have rows (ENTITYVIEW-020 on
        ``affiliated-with``, which is person -> organization). It lists the people based
        at the location instead (system ``based-in``, person -> location), in the same
        place and with the same list renderer and role pills.

        `mentioned-in` is asserted here too. It is the section added after DESIGN was
        written, and this row addresses sections by id — so without naming it the new
        section would be the one section whose zone nothing checks.
        """
        sections = _sections(body)
        assert [_zone(sections[i]) for i in ("map", "assets")] == ["a", "a"]
        assert [
            _zone(sections[i]) for i in ("activity", "shows", "based-here", "mentioned-in", "graph")
        ] == [
            "b",
            "b",
            "b",
            "b",
            "b",
        ]

    def test_there_is_exactly_one_map_section(self, body):
        """*"the map card owns the geo field lines and '⧉ Copy GPS' in its card
        header — ONE map Section"*. Two would draw the affordance twice and copy two
        different coordinates."""
        assert [s["id"] for s in body["sections"] if s["component"] == "map"] == ["map"]

    def test_shows_uses_the_cards_renderer_and_affiliations_the_list_renderer(self, body):
        """*"Shows as posters | relationship list — cards renderer"* and
        *"... with role pills | relationship list — list renderer"*; the role pill is
        ``based-in``'s ``locationRole``."""
        sections = _sections(body)
        assert sections["shows"]["relationshipProfile"]["renderer"] == "cards"
        assert sections["based-here"]["relationshipProfile"]["renderer"] == "list"
        assert sections["based-here"]["relationshipProfile"]["edgeFields"] == ["locationRole"]

    def test_the_stacked_header_carries_designs_photo(self, body):
        """DESIGN's first mock region is *"Photo · title · badges · desc · address ·
        minimap"* — the photo leads the row. `keyArt: false` shipped first and
        contradicted it."""
        assert body["header"]["keyArt"] is True

    def test_the_breadcrumb_is_on_because_location_is_the_hierarchy_type(self, body):
        """Unlike Person. `system_type_seeder`'s `_PART_OF_SPEC` seeds `partOf` as
        location→location with `hierarchy=True` — Location is the one seeded type
        that HAS an ancestry chain, so the breadcrumb is earned here."""
        assert body["header"]["breadcrumb"] is True


class TestEveryTimelineAndMapBindsThroughTheChannelItsReaderReads:
    """Every seed's timelines and maps, not just the two seeds that had it wrong.

    `boundFieldNames` (`supportSectionModel.ts`) reads `section.bindings?.fields` and
    returns `[]` for anything else. A timeline with no bound fields renders
    `TIMELINE_UNBOUND` — *"bind some dates"* — and a map with none resolves no
    coordinate and draws its no-data state. Both shipped that way, and both
    validated, because the contract's `bindings` is an open object.

    So this asserts the SHAPE for every timeline and map in every seed, not just the
    two that were broken: a sibling-key spelling (`{"coordinates": "coordinates"}`)
    must fail here rather than at a tenant's first page open.
    """

    @staticmethod
    def _binding_sections() -> list[Any]:
        found = []
        for manifest_dir in sorted(_SEEDS.glob("*/1.0.0")):
            body = json.loads((manifest_dir / "body.json").read_text(encoding="utf-8"))
            for section in body.get("sections", []):
                if section.get("component") in ("timeline", "map"):
                    found.append(
                        pytest.param(
                            manifest_dir.parent.name,
                            section,
                            id=f"{manifest_dir.parent.name}:{section['id']}",
                        )
                    )
        return found

    _SECTIONS = _binding_sections()

    def test_there_are_timeline_and_map_sections_to_check(self):
        """A parametrized gate over an empty list passes forever — and this one is
        discovered by glob, so a renamed directory would silently empty it."""
        assert len(self._SECTIONS) >= 4

    @pytest.mark.parametrize(("entry_id", "section"), _SECTIONS)
    def test_the_bound_fields_ride_the_fields_key(self, entry_id: str, section: dict):
        """Every timeline and map has a source its reader actually reads.

        Two channels: the page entity's own fields
        (`bindings.fields`, and ONLY that key — `boundFieldNames` reads nothing else) and
        a relationship (`relationshipProfile.relationshipType`, whose rows the section
        plots). A section with neither renders its unbound/no-data state on every entity.
        """
        profile = section.get("relationshipProfile")
        if isinstance(profile, dict):
            rel_type = profile.get("relationshipType")
            assert isinstance(rel_type, str) and rel_type, (
                f"{entry_id}:{section['id']} carries a relationshipProfile with no "
                "relationshipType — a relationship source that names no relationship"
            )
            if "bindings" not in section:
                return
        bindings = section.get("bindings")
        assert isinstance(bindings, dict), f"{entry_id}:{section['id']} binds nothing"
        fields = bindings.get("fields")
        assert isinstance(fields, list) and fields, (
            f"{entry_id}:{section['id']} has bindings {sorted(bindings)} but no non-empty "
            "`fields` list — `boundFieldNames` reads `bindings.fields` and ONLY that, so "
            "this section renders its unbound/no-data state on every entity"
        )
        assert all(isinstance(f, str) and f for f in fields), fields

    @pytest.mark.parametrize(("entry_id", "section"), _SECTIONS)
    def test_a_relationship_sourced_timeline_or_map_dates_or_locates_its_rows(
        self, entry_id: str, section: dict
    ):
        """A relationship source must say what it plots.

        A `component: "timeline"` with a profile used to be INERT — it read only the
        entity's own date fields with zero requests, and both reference seeds drew the
        unbound state because of it. It now reads the relationship (one lane per
        counterpart, one bar per edge), so the profile is no longer refused here; what
        is required instead is that a relationship-sourced TIMELINE names the edge dates
        it lays out, or it would draw only undated markers.
        """
        profile = section.get("relationshipProfile")
        if section["component"] != "timeline" or not isinstance(profile, dict):
            return
        edge_fields = set(profile.get("edgeFields") or [])
        assert edge_fields & {"startDate", "endDate"}, (
            f"{entry_id}:{section['id']} is a relationship-sourced timeline whose "
            "edgeFields name no startDate/endDate, so every bar would be undated"
        )


class TestTheLocationSeedBindsTheGeoTypedField:
    """The payoff of the `coordinates` addition, which an unbound map binding left unreached.

    That change added `coordinates` to the `location` type as a top-level `geoPoint`. The
    map's geo arm (`geoPointOf`) iterates `boundFieldNames`, asks
    `capabilities.resolvableTypes[type].keys[field].type` whether each is
    geo-classified, and resolves the first that is. The legacy fallback needs string
    `latitude`/`longitude` keys, which a `geoPoint` deliberately is not — so if
    `coordinates` is not in `bindings.fields`, BOTH arms miss and the card draws
    no-data for a Location whose coordinates are populated.
    """

    def test_the_map_binds_the_seeded_geo_field_by_its_real_name(self):
        section = _sections(_body("location-entity-view"))["map"]
        assert "coordinates" in section["bindings"]["fields"]

    def test_it_also_binds_the_two_string_lines_designs_header_row_shows(self):
        """`address` and `timezone` reach the card through the legacy convention keys
        rather than through `fields`, so listing them is documentation rather than
        mechanism — but they are real seeded fields and the card renders both,
        so the authored surface should say so."""
        fields = _sections(_body("location-entity-view"))["map"]["bindings"]["fields"]
        assert {"address", "timezone"} <= set(fields)
