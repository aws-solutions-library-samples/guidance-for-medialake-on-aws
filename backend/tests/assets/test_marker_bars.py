"""Marker-bar projection — the one lane list the player and the tab share.

What is pinned here is mostly *identity and ordering stability*, because the
client's registry diffs two projections to decide what to add, update and delete.
A bar id that changed shape between requests would make every refresh look like a
delete-plus-create, which on a canvas means every marker in the lane is destroyed
and rebuilt.
"""

from __future__ import annotations

import pytest
from domain.marker_bars import (
    AUTO_MARKER_TOKENS,
    FALLBACK_MARKER_TOKEN,
    UNORDERED,
    _fnv1a,
    assign_lane_colours,
    bar_id,
    derive_group,
    lane_fallback_label,
    lane_kind,
    marker_token_for_namespace,
    project_marker_bars,
    resolve_color_token,
    visibility_key,
)


def alias_row(**over):
    row = {
        "namespace": "audio.transcript",
        "production": 4,
        "candidate": None,
        "latest": 5,
        "production_count": 120,
        "candidate_count": 0,
    }
    row.update(over)
    return row


# ---------------------------------------------------------------------------
# Colour token resolution
# ---------------------------------------------------------------------------


class TestAutomaticColours:
    """No name list: every lane is coloured from its kind, distinct per asset."""

    def test_every_namespace_gets_a_real_family(self):
        for namespace in (
            "audio.transcript",
            "audio.speaker-turns",
            "editorial.stories",
            "brand.new.lane",
            "x",
        ):
            token = marker_token_for_namespace(namespace)
            assert token in AUTO_MARKER_TOKENS
            assert token not in ("neutral", "people")

    def test_the_preference_is_the_kinds_so_producer_lanes_share_it(self):
        assert marker_token_for_namespace("editorial.stories.pegasus") == (
            marker_token_for_namespace("editorial.stories")
        )
        assert lane_kind("editorial.stories.pegasus") == "editorial.stories"
        assert lane_kind("audio") == "audio"

    def test_only_an_empty_namespace_is_neutral(self):
        assert marker_token_for_namespace("") == FALLBACK_MARKER_TOKEN

    def test_hash_matches_the_client_mirror(self):
        # The same vectors are asserted in frontend marker-tokens.test.ts: the two
        # sides must pick the same preferred family.
        assert _fnv1a("editorial.stories") == 0x661711A9
        assert _fnv1a("audio.transcript") == 0x4A6C605B

    def test_kinds_on_one_asset_get_distinct_families(self):
        namespaces = [
            "audio.speaker-turns",
            "audio.transcript",
            "editorial.interviews",
            "editorial.speakers",
            "editorial.stories",
            "structure.shots",
            "brand.new",
        ]
        colours = assign_lane_colours(namespaces, {})
        tokens = [colours[ns][0] for ns in namespaces]
        assert len(set(tokens)) == len(tokens)
        assert all(colours[ns][1] is None for ns in namespaces)

    def test_producer_lanes_are_shades_of_their_kind(self):
        colours = assign_lane_colours(
            [
                "editorial.stories.transcript",
                "editorial.stories",
                "editorial.stories.pegasus",
            ],
            {},
        )
        family = colours["editorial.stories"][0]
        assert colours == {
            "editorial.stories": (family, None),
            "editorial.stories.pegasus": (family, 1),
            "editorial.stories.transcript": (family, 2),
        }

    def test_a_kind_without_its_base_lane_starts_at_the_base_shade(self):
        colours = assign_lane_colours(["editorial.stories.pegasus"], {})
        assert colours["editorial.stories.pegasus"][1] is None

    def test_deterministic_whatever_the_input_order(self):
        names = ["b.one", "a.two", "c.three", "a.two.x"]
        assert assign_lane_colours(names, {}) == assign_lane_colours(names[::-1], {})

    def test_a_declared_token_wins_and_is_reserved(self):
        preferred = marker_token_for_namespace("audio.transcript")
        colours = assign_lane_colours(
            ["audio.transcript", "editorial.stories"],
            {"editorial.stories": {"colorToken": preferred}},
        )
        assert colours["editorial.stories"][0] == preferred
        assert colours["audio.transcript"][0] != preferred

    def test_an_entity_coloured_lane_takes_the_people_ramp(self):
        colours = assign_lane_colours(
            ["appearances.faces"], {"appearances.faces": {"colorBy": "personId"}}
        )
        assert colours["appearances.faces"] == ("people", None)

    def test_more_kinds_than_families_still_colours_every_lane(self):
        names = [f"k{i}.lane" for i in range(len(AUTO_MARKER_TOKENS) + 3)]
        colours = assign_lane_colours(names, {})
        assert set(colours) == set(names)
        assert all(token in AUTO_MARKER_TOKENS for token, _ in colours.values())


class TestResolveColorToken:
    def test_honours_a_declared_token(self):
        # `colorToken` does not exist on NamespaceRecord yet. It is read so the
        # field can be added later and take effect with no change here.
        record = {"colorToken": "compliance"}
        assert resolve_color_token("audio.transcript", record) == "compliance"

    def test_accepts_the_snake_case_spelling_too(self):
        assert resolve_color_token("audio.transcript", {"color_token": "objects"}) == "objects"

    def test_an_invalid_declared_token_falls_back_to_automatic(self):
        assert resolve_color_token("audio.transcript", {"colorToken": "sparkle"}) == (
            marker_token_for_namespace("audio.transcript")
        )


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


class TestIdentity:
    def test_bar_id_is_deterministic(self):
        assert bar_id("audio.transcript", "production") == bar_id("audio.transcript", "production")

    def test_bar_id_separates_aliases(self):
        # Production and candidate are two bars, so they must not collide.
        assert bar_id("a.b", "production") != bar_id("a.b", "candidate")

    def test_bar_id_separates_levels(self):
        assert bar_id("a.b", "production", "wide") != bar_id("a.b", "production")
        assert bar_id("a.b", "production", "wide") != bar_id("a.b", "production", "close")

    def test_visibility_key_is_alias_free(self):
        # Production and candidate are one lane in two states and share a 👁
        # toggle; the alias axis is the client's separate candidate opt-in.
        assert visibility_key("a.b") == "a.b"
        assert visibility_key("a.b", "wide") == "a.b:wide"

    def test_visibility_key_treats_blank_level_as_absent(self):
        assert visibility_key("a.b", None) == "a.b"
        assert visibility_key("a.b", "") == "a.b"

    def test_visibility_key_matches_the_frontend_format(self):
        # Persisted `hiddenLanes` values use exactly this shape; a change here
        # would silently unhide every lane a user had hidden.
        assert visibility_key("structure.shots", "wide") == "structure.shots:wide"


class TestLabels:
    @pytest.mark.parametrize(
        ("namespace", "expected"),
        [
            ("audio.speaker-turns", "Speaker turns"),
            ("audio.transcript", "Transcript"),
            ("appearances.faces", "Faces"),
            ("audio.music.lyrics", "Music lyrics"),
            ("shots", "Shots"),
        ],
    )
    def test_humanizes_a_namespace(self, namespace, expected):
        assert lane_fallback_label(namespace) == expected

    def test_drops_the_group_prefix(self):
        # The response already groups by it, so repeating it would make every
        # lane in a group start with the same word.
        assert "audio" not in lane_fallback_label("audio.transcript").lower()

    def test_survives_a_degenerate_namespace(self):
        assert lane_fallback_label("") == ""
        assert lane_fallback_label(".") == "."

    def test_derive_group_is_the_dotted_prefix(self):
        assert derive_group("audio.transcript") == "audio"
        assert derive_group("shots") == "shots"


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------


class TestProjectMarkerBars:
    def test_projects_a_production_lane(self):
        [bar] = project_marker_bars([alias_row()])
        assert bar["namespace"] == "audio.transcript"
        assert bar["alias"] == "production"
        assert bar["version"] == 4
        assert bar["markerCount"] == 120
        assert bar["defaultVisible"] is True
        assert bar["colorToken"] == "speech"
        assert bar["visibilityKey"] == "audio.transcript"

    def test_emits_both_aliases_when_both_exist(self):
        bars = project_marker_bars(
            [alias_row(production=4, candidate=5, production_count=120, candidate_count=130)]
        )
        assert [b["alias"] for b in bars] == ["production", "candidate"]
        assert [b["markerCount"] for b in bars] == [120, 130]

    def test_candidate_defaults_hidden(self):
        # Opt-in, not a fallback: a draft must never silently read as approved.
        bars = project_marker_bars([alias_row(production=4, candidate=5)])
        assert [b["defaultVisible"] for b in bars] == [True, False]

    def test_candidate_only_lane_is_emitted_but_hidden(self):
        # The lane must stay DISCOVERABLE — hiding the fallback must not hide the
        # lane, or a gated write becomes invisible.
        [bar] = project_marker_bars(
            [alias_row(production=None, candidate=1, production_count=0, candidate_count=7)]
        )
        assert bar["alias"] == "candidate"
        assert bar["defaultVisible"] is False
        assert bar["markerCount"] == 7

    def test_candidate_equal_to_production_is_not_a_second_bar(self):
        # Both aliases resolve to identical rows, so a second bar would duplicate
        # the first and its toggle would look broken.
        bars = project_marker_bars([alias_row(production=2, candidate=2)])
        assert len(bars) == 1
        assert bars[0]["alias"] == "production"

    def test_uncommitted_lane_yields_no_bars(self):
        assert project_marker_bars([alias_row(production=None, candidate=None)]) == []

    def test_skips_a_row_with_no_namespace(self):
        assert project_marker_bars([alias_row(namespace="")]) == []

    def test_empty_input(self):
        assert project_marker_bars([]) == []

    def test_candidate_shares_the_production_token_and_colour(self):
        # Distinguishing them by colour would say "different lane"; the client's
        # provisional treatment says "same lane, unapproved state".
        bars = project_marker_bars([alias_row(production=4, candidate=5)])
        assert bars[0]["colorToken"] == bars[1]["colorToken"]
        assert bars[0]["colorOverride"] == bars[1]["colorOverride"]

    def test_bar_ids_are_unique_across_a_realistic_asset(self):
        rows = [
            alias_row(namespace="audio.transcript", production=1, candidate=2),
            alias_row(namespace="audio.speaker-turns", production=1),
            alias_row(namespace="appearances.faces", production=None, candidate=3),
        ]
        bars = project_marker_bars(rows)
        ids = [b["id"] for b in bars]
        assert len(ids) == len(set(ids))

    def test_is_stable_across_repeated_projections(self):
        # The client's registry diffs projections; an unstable id would look like
        # a delete-plus-create and rebuild every marker on the canvas.
        rows = [alias_row(namespace="a.b", production=1), alias_row(namespace="a.c", production=1)]
        assert project_marker_bars(rows) == project_marker_bars(rows)

    def test_editable_needs_both_a_field_and_an_endpoint(self):
        """Editability is CALLER-supplied, and both halves are required.

        The schema half says a field may be edited; the endpoint half is the
        caller's way of saying "and this principal may write here". Supplying one
        without the other must not light the affordance — a button that 403s is
        worse than no button.

        This replaces ``test_editable_is_false_pending_phase_2``, which asserted a
        hardcoded ``False`` on the premise that "every seeded segment field is
        editable=False". That premise was wrong: all three seeded segment
        namespaces carry ``label`` and ``notes`` as ``editable=True,
        systemDefined=False``.
        """
        rows = [alias_row()]
        ns = "audio.transcript"

        # Neither half: the default, and the degraded path.
        [bar] = project_marker_bars(rows)
        assert bar["editable"] is False
        assert bar["editEndpoint"] is None
        assert bar["editableFields"] == []

        # Schema half only — the caller withheld the endpoint (no write grant).
        [bar] = project_marker_bars(rows, editable_fields={ns: ["label"]})
        assert bar["editable"] is False
        assert bar["editEndpoint"] is None

        # Endpoint only — nothing on this lane is editable.
        [bar] = project_marker_bars(rows, edit_endpoint="assets/a-1/segments")
        assert bar["editable"] is False
        assert bar["editEndpoint"] is None

        # Both.
        [bar] = project_marker_bars(
            rows, editable_fields={ns: ["notes", "label"]}, edit_endpoint="assets/a-1/segments"
        )
        assert bar["editable"] is True
        assert bar["editEndpoint"] == "assets/a-1/segments"
        # Sorted, because the projection must be byte-identical across requests.
        assert bar["editableFields"] == ["label", "notes"]

    def test_only_the_namespaces_own_fields_apply(self):
        rows = [alias_row(namespace="a.b"), alias_row(namespace="a.c")]
        bars = project_marker_bars(
            rows, editable_fields={"a.b": ["label"]}, edit_endpoint="assets/a-1/segments"
        )
        by_ns = {b["namespace"]: b for b in bars}
        assert by_ns["a.b"]["editable"] is True
        assert by_ns["a.c"]["editable"] is False
        assert by_ns["a.c"]["editableFields"] == []

    def test_reasoned_descriptor_contract_is_additive(self):
        [bar] = project_marker_bars(
            [alias_row()],
            editability={
                "audio.transcript": {
                    "state": "editable",
                    "reason": None,
                    "fields": [
                        {
                            "name": "notes",
                            "displayName": "Notes",
                            "type": "text",
                            "required": False,
                            "multiline": True,
                            "constraints": {"maxLength": 2000},
                            "supported": True,
                            "readOnly": False,
                        }
                    ],
                }
            },
            edit_endpoint="assets/a-1/segments/edit",
        )
        assert bar["editable"] is True
        assert bar["editableFields"] == ["notes"]
        assert bar["editEndpoint"] == "assets/a-1/segments/edit"
        assert bar["editability"] == {
            "state": "editable",
            "reason": None,
            "endpoint": "assets/a-1/segments/edit",
            "fields": [
                {
                    "name": "notes",
                    "displayName": "Notes",
                    "type": "text",
                    "required": False,
                    "multiline": True,
                    "constraints": {"maxLength": 2000},
                    "supported": True,
                    "readOnly": False,
                }
            ],
        }

    @pytest.mark.parametrize(
        "state", ["no_grant", "schema_readonly", "schema_unavailable", "unsupported_controls"]
    )
    def test_reasoned_read_only_states_withhold_the_endpoint(self, state):
        [bar] = project_marker_bars(
            [alias_row()],
            editability={
                "audio.transcript": {
                    "state": state,
                    "reason": "not_editable",
                    "fields": [],
                }
            },
            edit_endpoint="assets/a-1/segments/edit",
        )
        assert bar["editable"] is False
        assert bar["editEndpoint"] is None
        assert bar["editability"]["state"] == state
        assert bar["editability"]["reason"] == "not_editable"

    def test_both_aliases_are_editable(self):
        """The base of an edit is the alias being edited.

        Editing the production bar bases on production; editing a visible candidate
        bases on that candidate and stays there. That is the answer to what the design
        left open, and it replaces an earlier
        ``test_a_candidate_bar_is_never_editable`` which encoded the interim
        production-only narrowing taken while the question was undecided.
        """
        rows = [alias_row(production=4, candidate=5, candidate_count=7)]
        bars = project_marker_bars(
            rows,
            editable_fields={"audio.transcript": ["label"]},
            edit_endpoint="assets/a-1/segments",
        )
        by_alias = {b["alias"]: b for b in bars}
        assert by_alias["production"]["editable"] is True
        assert by_alias["candidate"]["editable"] is True
        assert by_alias["candidate"]["editEndpoint"] == "assets/a-1/segments"
        assert by_alias["candidate"]["editableFields"] == ["label"]

    def test_the_production_bar_names_the_candidate_a_save_would_discard(self):
        """A production commit does ``REMOVE candidate``, so publishing an edit
        drops whatever draft the lane was holding. The UI has to be able to warn
        about that with real numbers, and it must not have to correlate two bars to
        find them."""
        rows = [alias_row(production=4, candidate=5, candidate_count=7)]
        bars = project_marker_bars(rows)
        by_alias = {b["alias"]: b for b in bars}
        assert by_alias["production"]["outstandingCandidate"] == {"version": 5, "markerCount": 7}
        # You cannot displace yourself.
        assert by_alias["candidate"]["outstandingCandidate"] is None

    def test_no_candidate_means_nothing_to_warn_about(self):
        [bar] = project_marker_bars([alias_row(production=4, candidate=None)])
        assert bar["outstandingCandidate"] is None

    def test_a_candidate_equal_to_production_is_not_an_outstanding_draft(self):
        # `_alias_states` already suppresses the duplicate bar; the warning has to
        # agree with it, or the UI would warn about discarding the very version it
        # is publishing.
        [bar] = project_marker_bars([alias_row(production=4, candidate=4)])
        assert bar["alias"] == "production"
        assert bar["outstandingCandidate"] is None

    def test_stays_stable_across_repeated_projections_with_editability(self):
        # Same guard as the id-stability test above: the registry diffs
        # projections, so an unstable field order would look like a change.
        rows = [alias_row()]
        kwargs = {
            "editable_fields": {"audio.transcript": ["notes", "label"]},
            "edit_endpoint": "assets/a-1/segments",
        }
        assert project_marker_bars(rows, **kwargs) == project_marker_bars(rows, **kwargs)


class TestRecordOverlay:
    def test_record_supplies_label_group_and_order(self):
        records = {
            "audio.transcript": {
                "displayName": "Transcript",
                "group": "Audio",
                "groupOrder": 2,
                "order": 1,
                "colorOverride": "#ff0000",
            }
        }
        [bar] = project_marker_bars([alias_row()], records)
        assert bar["label"] == "Transcript"
        assert bar["group"] == "Audio"
        assert bar["order"] == 1
        assert bar["colorOverride"] == "#ff0000"

    def test_badging_color_is_not_a_marker_override(self):
        # `color` is half the record's (icon, color) BADGING pair — the seeder
        # writes icon="audio-lines", color="sky" together. A palette name cannot
        # be painted, so mapping it here sent the client an override it had to
        # reject on arrival (warning twice per page load) and, worse, an override
        # beats `colorHue`, so any name that DID parse would flatten a lane that
        # colours per entity. The lane's token is the authority instead.
        records = {"audio.transcript": {"icon": "audio-lines", "color": "sky"}}
        [bar] = project_marker_bars([alias_row()], records)
        assert bar["colorOverride"] is None
        assert bar["colorToken"] == "speech"

    def test_blank_override_is_dropped_rather_than_passed_through(self):
        records = {"audio.transcript": {"colorOverride": "   "}}
        [bar] = project_marker_bars([alias_row()], records)
        assert bar["colorOverride"] is None

    def test_missing_record_falls_back_to_derived_values(self):
        # A 403 or an absent record must leave the lane rendering, not break it.
        [bar] = project_marker_bars([alias_row()], {})
        assert bar["label"] == "Transcript"
        assert bar["group"] == "audio"
        assert bar["order"] == UNORDERED

    def test_blank_display_name_is_treated_as_absent(self):
        [bar] = project_marker_bars([alias_row()], {"audio.transcript": {"displayName": "  "}})
        assert bar["label"] == "Transcript"

    def test_passes_the_levels_block_through_untouched(self):
        # The client applies the declaration; the server cannot split without a
        # full scan of the version (see the module docstring).
        levels = {
            "field": "sentiment",
            "display": "split",
            "values": [{"value": "positive", "label": "Positive", "order": 1}],
        }
        [bar] = project_marker_bars([alias_row()], {"audio.transcript": {"levels": levels}})
        assert bar["levels"] == levels

    def test_no_levels_block_is_null_not_missing(self):
        [bar] = project_marker_bars([alias_row()])
        assert bar["levels"] is None

    def test_passes_color_by_through(self):
        # Passed through for the same reason `levels` is: the value lives
        # inside each row's payload, no index covers payload fields, and the client
        # is already holding the rows.
        [bar] = project_marker_bars([alias_row()], {"audio.transcript": {"colorBy": "personId"}})
        assert bar["colorBy"] == "personId"

    def test_no_color_by_is_null_not_missing(self):
        # A key the client can test rather than one it has to sniff for.
        [bar] = project_marker_bars([alias_row()])
        assert bar["colorBy"] is None

    @pytest.mark.parametrize("value", ["", "   ", None])
    def test_blank_color_by_is_treated_as_absent(self, value):
        # A record with an empty field must not make every row look
        # entity-coloured — the client's dot is keyed on this being None.
        [bar] = project_marker_bars([alias_row()], {"audio.transcript": {"colorBy": value}})
        assert bar["colorBy"] is None

    def test_color_by_is_trimmed(self):
        # It names a SCHEMA field, and ' personId' matches nothing in a payload.
        [bar] = project_marker_bars(
            [alias_row()], {"audio.transcript": {"colorBy": "  personId  "}}
        )
        assert bar["colorBy"] == "personId"

    def test_color_by_lands_on_both_alias_bars(self):
        # A lane's two aliases are the same lane in two states; colouring one by
        # entity and not the other would read as two different lanes.
        bars = project_marker_bars(
            [alias_row(production=1, candidate=2, candidate_count=7)],
            {"audio.transcript": {"colorBy": "personId"}},
        )
        assert [b["colorBy"] for b in bars] == ["personId", "personId"]

    @pytest.mark.parametrize("value", ["3", 3.0, None, True, "abc", {}])
    def test_tolerates_junk_ordering_values(self, value):
        # Records round-trip through DynamoDB (so ints arrive as Decimal) and
        # order/groupOrder are operator-authored. A bad value must not break the
        # whole lane list.
        bars = project_marker_bars([alias_row()], {"audio.transcript": {"order": value}})
        assert len(bars) == 1
        assert isinstance(bars[0]["order"], int)

    def test_coerces_a_decimal_order(self):
        from decimal import Decimal

        [bar] = project_marker_bars([alias_row()], {"audio.transcript": {"order": Decimal("2")}})
        assert bar["order"] == 2


class TestOrdering:
    def test_orders_by_group_then_order_then_namespace(self):
        rows = [
            alias_row(namespace="zeta.late", production=1),
            alias_row(namespace="alpha.early", production=1),
        ]
        records = {
            "zeta.late": {"group": "Audio", "groupOrder": 1, "order": 1},
            "alpha.early": {"group": "Structure", "groupOrder": 2, "order": 1},
        }
        bars = project_marker_bars(rows, records)
        assert [b["namespace"] for b in bars] == ["zeta.late", "alpha.early"]

    def test_unordered_lanes_trail_ordered_siblings(self):
        # A new lane appears at the end of its group rather than reshuffling it.
        rows = [
            alias_row(namespace="audio.new", production=1),
            alias_row(namespace="audio.transcript", production=1),
        ]
        records = {"audio.transcript": {"group": "audio", "groupOrder": 1, "order": 1}}
        bars = project_marker_bars(rows, records)
        assert [b["namespace"] for b in bars] == ["audio.transcript", "audio.new"]

    def test_production_precedes_its_candidate_sibling(self):
        # The mount budget takes bars in order, so a candidate must never
        # displace the approved content of the same lane.
        bars = project_marker_bars([alias_row(production=4, candidate=5)])
        assert [b["alias"] for b in bars] == ["production", "candidate"]

    def test_ties_break_deterministically_on_namespace(self):
        rows = [
            alias_row(namespace="audio.b", production=1),
            alias_row(namespace="audio.a", production=1),
        ]
        bars = project_marker_bars(rows)
        assert [b["namespace"] for b in bars] == ["audio.a", "audio.b"]

    def test_order_is_independent_of_input_order(self):
        rows = [
            alias_row(namespace="audio.a", production=1),
            alias_row(namespace="audio.b", production=1),
            alias_row(namespace="audio.c", production=1),
        ]
        assert [b["id"] for b in project_marker_bars(rows)] == [
            b["id"] for b in project_marker_bars(list(reversed(rows)))
        ]

    def test_does_not_leak_the_sort_key_into_the_response(self):
        # It is a tuple, which is not JSON-serializable and would 500 the route.
        [bar] = project_marker_bars([alias_row()])
        assert "_sort" not in bar
