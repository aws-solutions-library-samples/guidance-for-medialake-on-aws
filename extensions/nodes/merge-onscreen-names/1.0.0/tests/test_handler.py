"""Unit tests for merge-onscreen-names (pure data transform)."""

from __future__ import annotations

import copy
import importlib.util
import json
import logging
import pathlib

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

_FIELDS = {
    "speaker_field": "speaker_id",
    "analysis_field": "analysis",
    "name_card_field": "nameCard",
    "name_field": "name",
    "role_field": "role",
    "org_field": "organization",
}


def _frame(speaker, *, name=None, name_card=True, role=None, org=None):
    return {
        "speaker_id": speaker,
        "analysis": {
            "nameCard": name_card,
            "name": name,
            "role": role,
            "organization": org,
        },
    }


# ---------------------------------------------------------------------------
# aggregate_names
# ---------------------------------------------------------------------------


class TestAggregateNames:
    def test_single_card_per_speaker(self):
        out = h.aggregate_names(
            [_frame("SPEAKER_00", name="Tessa Holden", org="Northwind News")], **_FIELDS
        )
        assert out["SPEAKER_00"]["name"] == "Tessa Holden"
        assert out["SPEAKER_00"]["organization"] == "Northwind News"

    def test_most_frequent_name_wins(self):
        frames = [
            _frame("S0", name="Tessa Hold"),  # mid-animation misread, once
            _frame("S0", name="Tessa Holden"),
            _frame("S0", name="Tessa Holden"),
        ]
        out = h.aggregate_names(frames, **_FIELDS)
        assert out["S0"]["name"] == "Tessa Holden"
        assert out["S0"]["frame_count"] == 2

    def test_no_name_card_ignored(self):
        frames = [_frame("S0", name="Ghost", name_card=False)]
        assert h.aggregate_names(frames, **_FIELDS) == {}

    def test_null_name_ignored(self):
        frames = [_frame("S0", name=None, name_card=True)]
        assert h.aggregate_names(frames, **_FIELDS) == {}

    def test_missing_speaker_ignored(self):
        frames = [{"analysis": {"nameCard": True, "name": "X"}}]
        assert h.aggregate_names(frames, **_FIELDS) == {}


# ---------------------------------------------------------------------------
# merge_into_analysis
# ---------------------------------------------------------------------------


class TestMergeIntoAnalysis:
    def _analysis(self):
        return {
            "segments": [
                {"participants": [{"name": "Haylee Ryons", "speaker_id": "S0"}]},
                {"participants": [{"name": "Guest", "speaker_id": "S1"}]},
            ]
        }

    def test_writes_name_on_screen_without_overwriting(self):
        # HAILEY REINZ (card) vs Haylee Ryons (spoken) — the same person, similar
        # enough to attach (>= select) but not enough to promote (< promote), so
        # the card rides as an alias and the spoken name stays canonical.
        analysis = self._analysis()
        speaker_names = {
            "S0": {"name": "HAILEY REINZ", "role": "", "organization": "Northwind News"}
        }
        enriched, matched = h.merge_into_analysis(
            analysis,
            speaker_names,
            segments_path="segments",
            participants_path="participants",
            participant_speaker_field="speaker_id",
            write_name_field="name_on_screen",
        )
        p0 = analysis["segments"][0]["participants"][0]
        assert enriched == 1
        assert matched == {"S0"}
        # Transcript name untouched; on-screen added additively.
        assert p0["name"] == "Haylee Ryons"
        assert "name_as_spoken" not in p0
        assert p0["name_on_screen"] == "HAILEY REINZ"
        assert p0["on_screen_organization"] == "Northwind News"
        assert p0["name_on_screen_verified"] is True
        # Unmatched speaker left alone.
        assert "name_on_screen" not in analysis["segments"][1]["participants"][0]

    def test_no_match_enriches_nothing(self):
        analysis = self._analysis()
        enriched, matched = h.merge_into_analysis(
            analysis,
            {"S9": {"name": "Nobody", "role": "", "organization": ""}},
            segments_path="segments",
            participants_path="participants",
            participant_speaker_field="speaker_id",
            write_name_field="name_on_screen",
        )
        assert enriched == 0
        assert matched == set()


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------


def _ctx(config: dict) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="merge-onscreen-names",
        instance_id="n_merge01",
        version="1.0.0",
        config=config,
        s3=None,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


class TestHandler:
    def _data(self):
        return {
            "analysis": {
                "segments": [
                    {"participants": [{"name": "Haylee Ryons", "speaker_id": "S0"}]},
                    {"participants": [{"name": "Anchor", "speaker_id": "S1"}]},
                ]
            },
            "frames": [
                _frame("S0", name="HAILEY REINZ", org="Northwind News"),
                _frame("S0", name="HAILEY REINZ", org="Northwind News"),
                # A captioned correspondent whose speaker never appears as a
                # participant — the Corey Waldstein case.
                _frame("S7", name="Corey Waldstein", org="Northwind"),
            ],
        }

    def test_enriches_participant_and_reports_unmatched(self):
        ctx = _ctx({})
        out = h.handler.__wrapped__(ctx, NodeInput(data=self._data()))
        seg0_p0 = out.data["analysis"]["segments"][0]["participants"][0]
        assert seg0_p0["name_on_screen"] == "HAILEY REINZ"
        # 1.5.0: the own-turn card sounds like the spoken name, so it is promoted
        # although it is only 0.583 similar; 1.4.0 kept "Haylee Ryons" here.
        assert seg0_p0["name"] == "Hailey Reinz"
        assert seg0_p0["name_as_spoken"] == "Haylee Ryons"
        assert seg0_p0["name_on_screen_match"] == "phonetic"
        # S7 has no participant -> reported, not dropped.
        unmatched = out.data["on_screen_unmatched"]
        assert [u["name"] for u in unmatched] == ["Corey Waldstein"]
        assert out.data["on_screen_names"]["S0"]["name"] == "HAILEY REINZ"

    def test_missing_analysis_raises(self):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="no analysis object"):
            h.handler.__wrapped__(ctx, NodeInput(data={"frames": []}))

    def test_empty_analysis_path_enriches_the_input_root(self):
        # normalize-partition emits the segments at the ROOT (items/segments),
        # no "analysis" wrapper — analysisPath="" must walk the root, not coerce
        # to a missing "analysis" key.
        ctx = _ctx({"analysisPath": "", "segmentsPath": "items"})
        data = {
            "items": [
                # Unnamed diarized voice: the routing under test (analysisPath="")
                # is proven by the card reaching this participant and filling it.
                {"participants": [{"name": None, "speaker_id": "S0"}]},
            ],
            "frames": [_frame("S0", name="Tessa Holden", org="Northwind News")],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p0 = out.data["items"][0]["participants"][0]
        assert p0["name"] == "Tessa Holden"  # filled from the card at the right root
        assert p0["name_on_screen"] == "Tessa Holden"
        assert out.data["on_screen_names"]["S0"]["name"] == "Tessa Holden"

    def test_frames_from_secondary_input(self):
        # The middleware drives inputs.data from the PRIMARY edge only and files
        # other inputs under inputs.inputs. Frames arrive on a secondary edge,
        # so the node must look there when .data has none.
        ctx = _ctx({"analysisPath": "", "segmentsPath": "items"})
        primary = {
            "items": [{"participants": [{"name": None, "speaker_id": "S0"}]}],
        }
        ninput = NodeInput(data=primary)
        ninput.inputs = {
            "read_lower_thirds": NodeInput(
                data={"frames": [_frame("S0", name="Tessa Holden", org="Northwind News")]}
            )
        }
        out = h.handler.__wrapped__(ctx, ninput)
        p0 = out.data["items"][0]["participants"][0]
        assert p0["name_on_screen"] == "Tessa Holden"
        assert out.data["on_screen_names"]["S0"]["name"] == "Tessa Holden"

    def test_fills_missing_name_for_unnamed_speaker(self):
        # Corey case: a diarized voice never named aloud (name=None). The card
        # fills the void so the collector can create the persona; a participant
        # WITH a spoken name is left additive-only.
        ctx = _ctx({})
        data = {
            "analysis": {
                "segments": [
                    {"participants": [{"name": None, "speaker_id": "S1"}]},
                    {"participants": [{"name": "Ed Fenwick", "speaker_id": "S2"}]},
                ]
            },
            "frames": [
                _frame("S1", name="Corey Waldstein", org="Northwind News"),
                _frame("S2", name="ED FENWICK", org="Northwind News"),
            ],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p_bailey = out.data["analysis"]["segments"][0]["participants"][0]
        p_ed = out.data["analysis"]["segments"][1]["participants"][0]
        # Void filled from the card.
        assert p_bailey["name"] == "Corey Waldstein"
        assert p_bailey["name_source"] == "lower_third"
        assert p_bailey["name_on_screen"] == "Corey Waldstein"
        # Spoken name preserved; card kept only as name_on_screen.
        assert p_ed["name"] == "Ed Fenwick"
        # 1.5.0: a card equal after case folding confirms the spelling.
        assert p_ed["name_source"] == "lower_third"
        assert p_ed["name_on_screen"] == "ED FENWICK"

    def test_no_frames_is_a_clean_passthrough(self):
        ctx = _ctx({})
        data = {"analysis": {"segments": [{"participants": [{"name": "A", "speaker_id": "S0"}]}]}}
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        assert out.data["on_screen_names"] == {}
        assert out.data["on_screen_unmatched"] == []
        assert "name_on_screen" not in out.data["analysis"]["segments"][0]["participants"][0]


# ---------------------------------------------------------------------------
# Similarity-guided selection (1) and canonical promotion (2)
# ---------------------------------------------------------------------------


def test_display_case_only_normalises_all_caps():
    assert h._display_case("RONALI VAREK") == "Ronali Varek"
    assert h._display_case("Karissa McDonough") == "Karissa McDonough"
    assert h._display_case("Liz McCormick") == "Liz McCormick"


class TestSimilaritySelectionAndPromotion:
    def test_aggregate_exposes_all_candidates(self):
        frames = [_frame("S2", name="RONALI VAREK"), _frame("S2", name="MITCHELL COYLE")]
        out = h.aggregate_names(frames, **_FIELDS)
        assert {c["name"] for c in out["S2"]["candidates"]} == {
            "RONALI VAREK",
            "MITCHELL COYLE",
        }

    def test_picks_and_promotes_card_matching_spoken_name(self):
        # The Ronali case: two cards tied 1-1 in a long turn (her intro plus a
        # cutaway to Pryce). The card most similar to the spoken name wins, and
        # since it is the same name spelled better it is promoted to canonical.
        ctx = _ctx({})
        data = {
            "analysis": {
                "segments": [{"participants": [{"name": "Rhanali Varek", "speaker_id": "S2"}]}]
            },
            "frames": [
                _frame("S2", name="RONALI VAREK"),
                _frame("S2", name="MITCHELL COYLE"),
            ],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p = out.data["analysis"]["segments"][0]["participants"][0]
        assert p["name"] == "Ronali Varek"  # promoted + title-cased
        assert p["name_as_spoken"] == "Rhanali Varek"  # ASR kept as alias source
        assert p["name_source"] == "lower_third"
        assert p["name_on_screen"] == "RONALI VAREK"

    def test_rejects_card_unrelated_to_spoken_name(self):
        # If the only card shown during the turn belongs to someone else, attach
        # nothing — never bind Pryce's card to Ronali. It is reported, not lost.
        ctx = _ctx({})
        data = {
            "analysis": {
                "segments": [{"participants": [{"name": "Rhanali Varek", "speaker_id": "S2"}]}]
            },
            "frames": [_frame("S2", name="MITCHELL COYLE")],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p = out.data["analysis"]["segments"][0]["participants"][0]
        assert p["name"] == "Rhanali Varek"  # untouched
        assert "name_on_screen" not in p  # nothing attached
        assert [u["name"] for u in out.data["on_screen_unmatched"]] == ["MITCHELL COYLE"]

    def test_promotes_better_spelling_preserving_mixed_case(self):
        # Carissa (ASR) vs the card's Karissa McDonough (already mixed-case):
        # promote the card spelling, keep it mixed-case, carry role/org.
        ctx = _ctx({})
        data = {
            "analysis": {
                "segments": [{"participants": [{"name": "Carissa McDonough", "speaker_id": "S0"}]}]
            },
            "frames": [
                _frame(
                    "S0",
                    name="Karissa McDonough",
                    role="SVP & Fixed Income Strategist",
                    org="Lantern Trust",
                )
            ],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p = out.data["analysis"]["segments"][0]["participants"][0]
        assert p["name"] == "Karissa McDonough"
        assert p["name_as_spoken"] == "Carissa McDonough"
        assert p["on_screen_organization"] == "Lantern Trust"

    def test_same_name_different_case_is_not_promoted(self):
        # Spoken "Ed Fenwick" and card "ED FENWICK" are the same name; the guard on
        # casefold-equality keeps it additive (no name_as_spoken, no rewrite).
        ctx = _ctx({})
        data = {
            "analysis": {
                "segments": [{"participants": [{"name": "Ed Fenwick", "speaker_id": "S0"}]}]
            },
            "frames": [_frame("S0", name="ED FENWICK")],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p = out.data["analysis"]["segments"][0]["participants"][0]
        assert p["name"] == "Ed Fenwick"
        assert "name_as_spoken" not in p
        assert p["name_on_screen"] == "ED FENWICK"


# ---------------------------------------------------------------------------
# cross-turn fallback (1.1.0)
# ---------------------------------------------------------------------------


def _card_frame(speaker, *, name, verbatim, role=None):
    """A name-card frame carrying a verbatim list — the two-anchor card shape."""
    return {
        "speaker_id": speaker,
        "analysis": {
            "nameCard": True,
            "name": name,
            "role": role,
            "organization": None,
            "verbatimText": verbatim,
        },
    }


_POOL_FIELDS = {
    "analysis_field": "analysis",
    "name_card_field": "nameCard",
    "name_field": "name",
    "role_field": "role",
    "org_field": "organization",
    "verbatim_field": "verbatimText",
}


class TestCrossTurnPool:
    """The pool is deliberately WIDE; the similarity test downstream is the filter."""

    def test_collects_printed_names_and_verbatim_lines(self):
        pool = h.cross_turn_pool(
            [
                _card_frame(
                    "S0",
                    name="HAILEY REINZ",
                    verbatim=["HAILEY REINZ", "TOM BERTRAND", "Northwind", "Lantern at Six"],
                )
            ],
            **_POOL_FIELDS,
        )
        names = [c["name"] for c in pool]
        # The co-anchor's name is in the pool ONLY because verbatim lines are admitted:
        # the reader's single `name` slot holds the first name it read.
        assert "TOM BERTRAND" in names
        assert "HAILEY REINZ" in names
        # Branding is admitted too, and is harmless — nothing matches it.
        assert "Northwind" in names

    def test_deduplicates_across_frames(self):
        frames = [
            _card_frame("S0", name="HAILEY REINZ", verbatim=["HAILEY REINZ", "TOM BERTRAND"]),
            _card_frame("S0", name="HAILEY REINZ", verbatim=["HAILEY REINZ", "TOM BERTRAND"]),
        ]
        pool = h.cross_turn_pool(frames, **_POOL_FIELDS)
        assert sorted(c["name"] for c in pool) == ["HAILEY REINZ", "TOM BERTRAND"]

    def test_ignores_frames_with_no_card(self):
        frames = [
            {
                "speaker_id": "S0",
                "analysis": {"nameCard": False, "name": None, "verbatimText": ["Northwind"]},
            }
        ]
        assert h.cross_turn_pool(frames, **_POOL_FIELDS) == []

    def test_a_verbatim_line_carries_no_role(self):
        """Pairing a verbatim line with the card's role would give one anchor the
        other's title, so role rides only with a card's own printed name."""
        pool = h.cross_turn_pool(
            [_card_frame("S0", name="HAILEY REINZ", verbatim=["TOM BERTRAND"], role="ANCHOR")],
            **_POOL_FIELDS,
        )
        by_name = {c["name"]: c for c in pool}
        assert by_name["HAILEY REINZ"]["role"] == "ANCHOR"
        assert by_name["TOM BERTRAND"]["role"] == ""


class TestCrossTurnFallback:
    def _analysis(self):
        # S1 is the co-anchor: he speaks, and no card was ever read on HIS frames.
        return {
            "segments": [
                {
                    "participants": [
                        {"name": "Haylee Ryons", "speaker_id": "S0"},
                        {"name": "Tom Bertram", "speaker_id": "S1"},
                    ]
                }
            ]
        }

    _POOL = [
        {"name": "HAILEY REINZ", "count": 1, "role": "", "organization": ""},
        {"name": "TOM BERTRAND", "count": 1, "role": "", "organization": ""},
        {"name": "Northwind", "count": 1, "role": "", "organization": ""},
        {"name": "Lantern at Six", "count": 1, "role": "", "organization": ""},
    ]

    def _merge(self, analysis, speaker_names, **kw):
        return h.merge_into_analysis(
            analysis,
            speaker_names,
            segments_path="segments",
            participants_path="participants",
            participant_speaker_field="speaker_id",
            write_name_field="name_on_screen",
            **kw,
        )

    def test_names_a_co_anchor_from_the_other_anchor_card(self):
        """The defect this exists for: "Tom Bertram" vs "TOM BERTRAND" is 0.87, so the
        right spelling was reachable all along — just never on one of his own frames."""
        analysis = self._analysis()
        self._merge(
            analysis,
            {"S0": {"name": "HAILEY REINZ", "role": "", "organization": ""}},
            cross_turn_candidates=self._POOL,
        )
        p1 = analysis["segments"][0]["participants"][1]
        assert p1["name_on_screen"] == "TOM BERTRAND"
        assert p1["name"] == "Tom Bertrand"
        assert p1["name_as_spoken"] == "Tom Bertram"
        assert p1["name_on_screen_origin"] == "cross_turn"

    def test_a_speaker_with_their_own_card_does_not_use_the_pool(self):
        """Own-turn evidence wins: the pool is a fallback, not a competitor."""
        analysis = self._analysis()
        self._merge(
            analysis,
            {"S0": {"name": "HAILEY REINZ", "role": "", "organization": ""}},
            cross_turn_candidates=self._POOL,
        )
        p0 = analysis["segments"][0]["participants"][0]
        assert p0["name_on_screen"] == "HAILEY REINZ"
        assert p0["name_on_screen_origin"] == "own_turn"

    def test_branding_never_becomes_a_name(self):
        """The pool admits "Northwind" and "Lantern at Six"; the similarity test
        against the transcript is what keeps them out of a person's name."""
        analysis = {"segments": [{"participants": [{"name": "Tom Bertram", "speaker_id": "S1"}]}]}
        self._merge(
            analysis,
            {},
            cross_turn_candidates=[
                {"name": "Northwind", "count": 1, "role": "", "organization": ""},
                {"name": "Lantern at Six", "count": 1, "role": "", "organization": ""},
            ],
        )
        p = analysis["segments"][0]["participants"][0]
        assert "name_on_screen" not in p
        assert p["name"] == "Tom Bertram"

    def test_a_nameless_speaker_never_uses_the_pool(self):
        """With no spoken name there is nothing to test a wide pool against, so a
        nameless voice stays on its own turn's cards."""
        analysis = {"segments": [{"participants": [{"name": None, "speaker_id": "S9"}]}]}
        self._merge(analysis, {}, cross_turn_candidates=self._POOL)
        p = analysis["segments"][0]["participants"][0]
        assert "name_on_screen" not in p
        assert p["name"] is None

    def test_threshold_above_one_disables_the_fallback(self):
        """The documented escape hatch: 1.0.0's behaviour, exactly."""
        analysis = self._analysis()
        self._merge(
            analysis,
            {"S0": {"name": "HAILEY REINZ", "role": "", "organization": ""}},
            cross_turn_candidates=self._POOL,
            cross_turn_threshold=1.01,
        )
        p1 = analysis["segments"][0]["participants"][1]
        assert "name_on_screen" not in p1
        assert p1["name"] == "Tom Bertram"

    def test_the_fallback_is_stricter_than_binding(self):
        """A card from elsewhere must earn the binding on the name alone: a score that
        would pass the own-turn select threshold (0.45) is not enough here."""
        analysis = {"segments": [{"participants": [{"name": "Haylee Ryons", "speaker_id": "S0"}]}]}
        # 0.583 — enough to bind an own-turn card, short of the cross-turn bar.
        self._merge(
            analysis,
            {},
            cross_turn_candidates=[
                {"name": "HAILEY REINZ", "count": 1, "role": "", "organization": ""}
            ],
        )
        p = analysis["segments"][0]["participants"][0]
        assert "name_on_screen" not in p


def _timed_frame(speaker, at, *, name, role=None, org=None, name_card=True):
    return {
        "speaker_id": speaker,
        "time": at,
        "analysis": {
            "nameCard": name_card,
            "name": name,
            "role": role,
            "organization": org,
        },
    }


_PLACE_FIELDS = {
    "frame_speaker_field": "speaker_id",
    "frame_analysis_field": "analysis",
    "name_card_field": "nameCard",
    "frame_time_field": "time",
    "item_start_field": "start_time",
    "item_end_field": "end_time",
    "on_screen_speakers_field": "on_screen_speakers",
    "write_name_field": "name_on_screen",
    "honorifics": h._HONORIFICS,
}


class TestStripHonorific:
    """A card's printed title must not become part of a person's name."""

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            ("REP. DALE HENDRY", "DALE HENDRY"),
            ("SEC. ANTON BLINKOV", "ANTON BLINKOV"),
            ("Sen. Warner", "Warner"),
            ("Dr Jean Goodwin", "Jean Goodwin"),
            # No title: untouched.
            ("Adrian Lewis Mercer", "Adrian Lewis Mercer"),
            # A title with nothing after it is a name we do not have; keep what we read
            # rather than emitting an empty one.
            ("JUDGE", "JUDGE"),
            ("", ""),
        ],
    )
    def test_only_a_leading_title_with_a_remainder_is_dropped(self, printed, expected):
        assert h._strip_honorific(printed, h._HONORIFICS) == expected

    def test_a_title_word_inside_a_name_is_a_name(self):
        """Only the first token is considered — otherwise a surname could vanish."""
        assert h._strip_honorific("Mary Major", h._HONORIFICS) == "Mary Major"
        assert h._strip_honorific("Kim Ms", h._HONORIFICS) == "Kim Ms"


class TestSeconds:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("00:05:09.250", 309.25),
            ("01:00:00", 3600.0),
            ("0:00:02.938", 2.938),
            (5.938, 5.938),
            ("5.938", 5.938),
            (None, None),
            ("not a time", None),
        ],
    )
    def test_parses_broadcast_and_bare_forms(self, value, expected):
        assert h._seconds(value) == expected


class TestPlaceUnmatchedCards:
    """The 1.2.0 behaviour: a captioned non-participant gets a home in the item.

    Modelled on the real failure — a House Speaker and a think-tank fellow captioned
    with name, role and organisation inside `clip` items whose `participants` is `[]`.
    """

    def _items(self):
        return [
            {
                "start_time": "00:00:00.000",
                "end_time": "00:05:00.000",
                "kind": "interview",
                "participants": [{"name": "Hailey Reinz", "speaker_id": "S0"}],
            },
            {
                "start_time": "00:05:03.000",
                "end_time": "00:05:23.000",
                "kind": "clip",
                "participants": [],
            },
            {
                "start_time": "00:30:00.000",
                "end_time": "00:30:30.000",
                "kind": "clip",
                "participants": [],
            },
        ]

    def test_places_the_card_in_the_item_whose_span_contains_it(self):
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [
                {
                    "speaker_id": "S9",
                    "name": "REP. DALE HENDRY",
                    "role": "(R) HOUSE SPEAKER",
                    "organization": "",
                }
            ],
            [_timed_frame("S9", 309.5, name="REP. DALE HENDRY", role="(R) HOUSE SPEAKER")],
            **_PLACE_FIELDS,
        )
        assert added == 1
        # The clip, not the interview.
        assert "on_screen_speakers" not in items[0]
        assert "on_screen_speakers" not in items[2]
        entry = items[1]["on_screen_speakers"][0]
        assert entry["speaker_id"] == "S9"
        # Normalised for the graph...
        assert entry["name"] == "Dale Hendry"
        # ...with the broadcaster's own reading kept.
        assert entry["name_on_screen"] == "REP. DALE HENDRY"
        assert entry["role"] == "(R) HOUSE SPEAKER"
        assert entry["time"] == 309.5

    def test_the_participants_list_is_never_touched(self):
        """The claim is about the ASSET. Nothing is asserted about the conversation."""
        items = self._items()
        h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [_timed_frame("S9", 309.5, name="REP. DALE HENDRY")],
            **_PLACE_FIELDS,
        )
        assert items[1]["participants"] == []
        assert items[0]["participants"] == [{"name": "Hailey Reinz", "speaker_id": "S0"}]

    def test_two_appearances_yield_two_entries_one_per_item(self):
        """The Speaker played in two separate clips is two appearances, not one."""
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [
                _timed_frame("S9", 309.5, name="REP. DALE HENDRY"),
                _timed_frame("S9", 1800.2, name="REP. DALE HENDRY"),
            ],
            **_PLACE_FIELDS,
        )
        assert added == 2
        assert items[1]["on_screen_speakers"][0]["speaker_id"] == "S9"
        assert items[2]["on_screen_speakers"][0]["speaker_id"] == "S9"

    def test_several_captioned_frames_in_one_item_are_one_entry(self):
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [
                _timed_frame("S9", 309.5, name="REP. DALE HENDRY"),
                _timed_frame("S9", 312.0, name="REP. DALE HENDRY"),
                _timed_frame("S9", 315.0, name="REP. DALE HENDRY"),
            ],
            **_PLACE_FIELDS,
        )
        assert added == 1
        entry = items[1]["on_screen_speakers"][0]
        assert entry["frame_count"] == 3
        # The first time they came on screen, not the last.
        assert entry["time"] == 309.5

    def test_a_frame_with_no_card_does_not_locate_anybody(self):
        """Placement rests on where the broadcaster captioned them, not on any frame."""
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [_timed_frame("S9", 309.5, name=None, name_card=False)],
            **_PLACE_FIELDS,
        )
        assert added == 0
        assert "on_screen_speakers" not in items[1]

    def test_an_unparseable_frame_time_is_dropped_not_defaulted(self):
        """A 0.0 default would file the person in the FIRST item — a wrong claim."""
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [_timed_frame("S9", "whenever", name="REP. DALE HENDRY")],
            **_PLACE_FIELDS,
        )
        assert added == 0
        assert all("on_screen_speakers" not in i for i in items)

    def test_a_card_outside_every_span_is_not_forced_into_one(self):
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [_timed_frame("S9", 9999.0, name="REP. DALE HENDRY")],
            **_PLACE_FIELDS,
        )
        assert added == 0

    def test_nothing_unmatched_changes_nothing(self):
        items = self._items()
        assert (
            h.place_unmatched_cards(
                items, [], [_timed_frame("S9", 309.5, name="X")], **_PLACE_FIELDS
            )
            == 0
        )
        assert all("on_screen_speakers" not in i for i in items)

    def test_organisation_rides_along(self):
        """The role and organisation are exactly what the mentions route discards."""
        items = self._items()
        h.place_unmatched_cards(
            items,
            [
                {
                    "speaker_id": "S6",
                    "name": "Adrian Lewis Mercer",
                    "role": "SENIOR FELLOW",
                    "organization": "HARBOR INSTITUTE FOR PEACE",
                }
            ],
            [
                _timed_frame(
                    "S6",
                    1800.0,
                    name="Adrian Lewis Mercer",
                    role="SENIOR FELLOW",
                    org="HARBOR INSTITUTE FOR PEACE",
                )
            ],
            **_PLACE_FIELDS,
        )
        entry = items[2]["on_screen_speakers"][0]
        assert entry["name"] == "Adrian Lewis Mercer"
        assert entry["organization"] == "HARBOR INSTITUTE FOR PEACE"

    def test_an_empty_honorific_list_keeps_the_title(self):
        """Overridable: a broadcaster whose captions ARE the name keeps them intact."""
        items = self._items()
        h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [_timed_frame("S9", 309.5, name="REP. DALE HENDRY")],
            **{**_PLACE_FIELDS, "honorifics": set()},
        )
        assert items[1]["on_screen_speakers"][0]["name"] == "Rep. Dale Hendry"


class TestPlacementThroughTheHandler:
    """End to end, including the off switch."""

    _ANALYSIS = {
        "items": [
            {
                "start_time": "00:00:00.000",
                "end_time": "00:05:00.000",
                "participants": [{"name": "Hailey Reinz", "speaker_id": "S0"}],
            },
            {"start_time": "00:05:03.000", "end_time": "00:05:23.000", "participants": []},
        ]
    }

    def _run(self, **overrides):
        import copy

        config = {
            "analysisPath": "",
            "segmentsPath": "items",
            "framesPath": "frames",
            **overrides,
        }
        data = {
            **copy.deepcopy(self._ANALYSIS),
            "frames": [
                _timed_frame("S0", 10.0, name="HAILEY REINZ"),
                _timed_frame("S9", 309.5, name="REP. DALE HENDRY", role="(R) HOUSE SPEAKER"),
            ],
        }
        out = h.handler.__wrapped__(_ctx(config), NodeInput(data=data))
        return out.data

    def test_the_captioned_clip_speaker_is_placed_and_counted(self):
        data = self._run()
        assert data["on_screen_placed"] == 1
        assert [r["speaker_id"] for r in data["on_screen_unmatched"]] == ["S9"]
        assert data["items"][1]["on_screen_speakers"][0]["name"] == "Dale Hendry"
        # The participant lane still works: S0's own card was bound.
        assert data["items"][0]["participants"][0]["name_on_screen"] == "HAILEY REINZ"

    def test_placement_can_be_switched_off_for_1_1_0_behaviour(self):
        data = self._run(placeUnmatchedCards=False)
        assert data["on_screen_placed"] == 0
        # Still REPORTED — only not placed.
        assert [r["speaker_id"] for r in data["on_screen_unmatched"]] == ["S9"]
        assert "on_screen_speakers" not in data["items"][1]

    def test_the_field_name_is_configurable(self):
        data = self._run(onScreenSpeakersField="captioned")
        assert data["items"][1]["captioned"][0]["speaker_id"] == "S9"


class TestKnownNamesAreNotDuplicated:
    """A mis-attributed card must not invent a second speaker for a known person."""

    def _items(self):
        return [
            {
                "start_time": "00:00:00.000",
                "end_time": "00:20:00.000",
                "kind": "interview",
                "participants": [{"name": "Sandra Whitlock", "speaker_id": "S0"}],
            },
            {
                "start_time": "00:20:00.000",
                "end_time": "00:25:00.000",
                "kind": "interview",
                "participants": [{"name": "Tom Bertrand", "speaker_id": "S10"}],
            },
        ]

    def test_a_card_naming_an_existing_participant_is_skipped(self):
        """Her caption showed during HIS turn; she is already a participant elsewhere."""
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S10", "name": "Sandra Whitlock", "role": "CEO", "organization": ""}],
            [_timed_frame("S10", 1300.0, name="Sandra Whitlock")],
            known_names={"sandra whitlock"},
            **_PLACE_FIELDS,
        )
        assert added == 0
        assert all("on_screen_speakers" not in i for i in items)

    def test_the_check_survives_the_all_caps_form(self):
        """The card reads REP. DALE HENDRY; the participant reads Dale Hendry."""
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [{"speaker_id": "S9", "name": "REP. DALE HENDRY", "role": "", "organization": ""}],
            [_timed_frame("S9", 100.0, name="REP. DALE HENDRY")],
            known_names={"dale hendry"},
            **_PLACE_FIELDS,
        )
        assert added == 0

    def test_a_genuinely_new_person_still_gets_through(self):
        items = self._items()
        added = h.place_unmatched_cards(
            items,
            [
                {
                    "speaker_id": "S6",
                    "name": "Adrian Lewis Mercer",
                    "role": "SENIOR FELLOW",
                    "organization": "",
                }
            ],
            [_timed_frame("S6", 100.0, name="Adrian Lewis Mercer")],
            known_names={"sandra whitlock", "tom bertrand"},
            **_PLACE_FIELDS,
        )
        assert added == 1
        assert items[0]["on_screen_speakers"][0]["name"] == "Adrian Lewis Mercer"


class TestCrossTurnFiresWhenTheOwnCardIsRejected:
    """1.1.0's gate was `record is None`, which missed the case it was written for.

    In the sample broadcast the co-anchor's turn carried a colleague's card. He therefore
    HAD an aggregation record, the record was correctly refused as somebody else's, and
    the fallback never ran — so he kept the ASR spelling with the pool holding his name.
    """

    _POOL = [
        {"name": "TOM BERTRAND", "count": 1, "role": "", "organization": ""},
        {"name": "Lantern at Six", "count": 1, "role": "", "organization": ""},
    ]

    def _run(self, speaker_names):
        analysis = {"segments": [{"participants": [{"name": "Tom Bertram", "speaker_id": "S10"}]}]}
        h.merge_into_analysis(
            analysis,
            speaker_names,
            segments_path="segments",
            participants_path="participants",
            participant_speaker_field="speaker_id",
            write_name_field="name_on_screen",
            promote_threshold=0.55,
            cross_turn_candidates=self._POOL,
        )
        return analysis["segments"][0]["participants"][0]

    def test_a_rejected_own_card_still_reaches_the_pool(self):
        # Someone else's caption was on screen during his turn (similarity ~0.30).
        p = self._run(
            {
                "S10": {
                    "name": "Sandra Whitlock",
                    "role": "CEO",
                    "organization": "",
                    "frame_count": 1,
                }
            }
        )
        assert p["name_on_screen"] == "TOM BERTRAND"
        assert p["name_on_screen_origin"] == "cross_turn"
        assert p["name"] == "Tom Bertrand"
        assert p["name_as_spoken"] == "Tom Bertram"
        # The rejected card contributed nothing of its own.
        assert "on_screen_role" not in p

    def test_no_card_at_all_still_reaches_the_pool(self):
        p = self._run({})
        assert p["name_on_screen_origin"] == "cross_turn"
        assert p["name"] == "Tom Bertrand"

    def test_an_accepted_own_card_still_wins_over_the_pool(self):
        """Own-turn evidence is the stronger kind and must not be second-guessed."""
        p = self._run(
            {
                "S10": {
                    "name": "Tom Bertram Jr",
                    "role": "ANCHOR",
                    "organization": "",
                    "frame_count": 4,
                }
            }
        )
        assert p["name_on_screen"] == "Tom Bertram Jr"
        assert p["name_on_screen_origin"] == "own_turn"
        assert p["on_screen_role"] == "ANCHOR"


# ===========================================================================
# 1.3.0 — anchors keep their own speaker id
# ===========================================================================

_HERE = pathlib.Path(__file__).resolve().parent
_FIXTURE = _HERE / "fixtures" / "sample_evening_evening.json"


def _run(items, frames, **config):
    """Run the handler on root-level items, frames on a secondary input."""
    cfg = {"analysisPath": "", "segmentsPath": "items", **config}
    ninput = NodeInput(data={"items": copy.deepcopy(items)})
    ninput.inputs = {"read_lower_thirds": NodeInput(data={"frames": copy.deepcopy(frames)})}
    return h.handler.__wrapped__(_ctx(cfg), ninput).data


def _card(speaker, at, name, *, verbatim=None, role=None, org=None):
    frame = _timed_frame(speaker, at, name=name, role=role, org=org)
    frame["analysis"]["verbatimText"] = verbatim or []
    return frame


def _p(speaker, name=None, spoken=None, sentence=None):
    return {
        "speaker_id": speaker,
        "name": name,
        "name_as_spoken": spoken,
        "name_evidence_sentence_id": sentence,
    }


def _item(start, end, kind, *participants):
    return {
        "start_time": start,
        "end_time": end,
        "kind": kind,
        "participants": list(participants),
    }


def _by_speaker(data, index):
    return {p["speaker_id"]: p for p in data["items"][index]["participants"]}


# A two-anchor programme, shaped like the real one: the anchors take part in every
# interview, named once each; each guest is named in their own interview; the title
# card lists both anchors; a guest's hand-over caption lands on the co-anchor's turn.
_TITLE = _card(
    "A",
    10.0,
    "NINA ROSSETTI, MARK BIANCO",
    verbatim=["NINA ROSSETTI", "MARK BIANCO", "Northwind", "Lantern at Six"],
)


def _programme():
    items = [
        _item("00:00:00.000", "00:01:00.000", "programme_frame"),
        _item(
            "00:01:00.000",
            "00:05:00.000",
            "interview",
            _p("A", "Nina Roseti", "Nina Roseti", 3),
            _p("B"),
            _p("G1", "Guest One", "Guest One", 9),
        ),
        _item(
            "00:05:00.000",
            "00:10:00.000",
            "interview",
            _p("A"),
            _p("B", "Marc Bianco", "Marc Bianco", 20),
            _p("G2", "Guest Two", "Guest Two", 30),
        ),
        _item(
            "00:10:00.000",
            "00:15:00.000",
            "interview",
            _p("A"),
            _p("B"),
            _p("G3", "Guest Three", "Guest Three", 40),
        ),
    ]
    frames = [
        _TITLE,
        _card("A", 14.0, "NINA ROSSETTI", verbatim=["NINA ROSSETTI", "MARK BIANCO"]),
        _card("G1", 100.0, "GUEST ONE", org="CORP ONE"),
        # The hand-over: Guest One's caption still on screen as B starts talking.
        _card("B", 240.0, "GUEST ONE", org="CORP ONE"),
        _card("G2", 400.0, "GUEST TWO"),
        _card("G3", 700.0, "GUEST THREE"),
        _card("B", 720.0, "GUEST THREE"),
    ]
    return items, frames


class TestSplitPeople:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("HAILEY REINZ, TOM BERTRAND", ["HAILEY REINZ", "TOM BERTRAND"]),
            ("Hailey Reinz and Tom Bertrand", ["Hailey Reinz", "Tom Bertrand"]),
            ("NINA ROSSETTI / MARK BIANCO", ["NINA ROSSETTI", "MARK BIANCO"]),
            ("Nina Rossetti & Mark Bianco", ["Nina Rossetti", "Mark Bianco"]),
            # A part that is not one person's name keeps the text whole.
            ("Smith, John", ["Smith, John"]),
            ("Hendry & Hendry", ["Hendry & Hendry"]),
            ("Marco Pellegrin / NORTHWIND NEWS", ["Marco Pellegrin / NORTHWIND NEWS"]),
            ("A and B C", ["A and B C"]),
            ("ASHBY FINED $9,000 FOR VIOLATING", ["ASHBY FINED $9,000 FOR VIOLATING"]),
            # Five tokens is not a name.
            ("One Two Three Four Five, Tom Bertrand", ["One Two Three Four Five, Tom Bertrand"]),
            # Titles are judged after they are dropped, and kept in what is returned.
            ("REP. DALE HENDRY, SEN. JOHN SMITH", ["REP. DALE HENDRY", "SEN. JOHN SMITH"]),
            # "and" only as a word.
            ("Alexandra Brandon", ["Alexandra Brandon"]),
            ("Hailey Reinz", ["Hailey Reinz"]),
            ("", []),
            (None, []),
        ],
    )
    def test_splits_only_into_people(self, text, expected):
        assert h._split_people(text) == expected

    def test_an_overlong_caption_is_not_split(self):
        text = ", ".join(["Nina Rossetti"] * 30)
        assert h._split_people(text) == [text]

    def test_aggregation_counts_each_person_of_a_joint_card(self):
        frames = [
            _frame("S0", name="HAILEY REINZ, TOM BERTRAND", role="ANCHORS"),
            _frame("S0", name="HAILEY REINZ"),
        ]
        out = h.aggregate_names(frames, **_FIELDS)
        counts = {c["name"]: c["count"] for c in out["S0"]["candidates"]}
        assert counts == {"HAILEY REINZ": 2, "TOM BERTRAND": 1}
        # Nothing says whose role a joint card printed.
        assert all(c["role"] == "" for c in out["S0"]["candidates"])

    def test_the_pool_holds_people_never_a_joint_name(self):
        pool = h.cross_turn_pool(
            [
                _card_frame(
                    "S0", name="HAILEY REINZ, TOM BERTRAND", verbatim=["HAILEY REINZ, TOM BERTRAND"]
                )
            ],
            **_POOL_FIELDS,
        )
        assert sorted(c["name"] for c in pool) == ["HAILEY REINZ", "TOM BERTRAND"]

    def test_the_split_frames_are_counted(self):
        data = _run(
            [_item("00:00:00.000", "00:01:00.000", "interview", _p("S0", "Hailey Reinz"))],
            [_card("S0", 5.0, "HAILEY REINZ, TOM BERTRAND"), _card("S0", 6.0, "HAILEY REINZ")],
        )
        assert data["merge_counts"]["joint_names_split"] == 1


class TestPresenters:
    def _identify(self, items, **kw):
        args = {
            "participants_path": "participants",
            "participant_speaker_field": "speaker_id",
            "item_kind_field": "kind",
            "item_kinds": ["interview"],
            "item_start_field": "start_time",
            "min_items": 3,
            "min_share": 0.6,
        }
        args.update(kw)
        return h.identify_presenters(items, **args)

    def test_fewer_interviews_than_the_minimum_means_no_presenters(self):
        items, _frames = _programme()
        found = self._identify(items[:3])
        assert found["status"] == "none"
        assert found["interview_items"] == 2

    def test_the_share_bar(self):
        items, _frames = _programme()
        found = self._identify(items)
        assert found["status"] == "ok"
        assert found["ids"] == {"A": 3, "B": 3}
        # A bar of 4 out of 3 items: nobody qualifies.
        assert self._identify(items, min_items=4)["status"] == "none"

    def test_more_than_four_is_too_many(self):
        speakers = ["P1", "P2", "P3", "P4", "P5"]
        items = [
            _item(f"00:0{i}:00.000", f"00:0{i}:59.000", "interview", *[_p(s) for s in speakers])
            for i in range(3)
        ]
        assert self._identify(items)["status"] == "too_many"
        data = _run(items, [])
        assert data["presenters"]["status"] == "too_many"
        assert data["presenters"]["speakers"] == []

    def test_the_guard_can_be_switched_off(self):
        items, frames = _programme()
        data = _run(items, frames, presenterGuard=False)
        assert data["presenters"]["status"] == "disabled"
        assert data["presenters"]["speakers"] == []

    def test_items_without_a_kind_mean_no_presenters(self):
        items, frames = _programme()
        for item in items:
            item.pop("kind")
        assert _run(items, frames)["presenters"]["status"] == "none"

    def test_the_title_window(self):
        items, frames = _programme()
        frames = [
            *frames,
            # On a presenter's turn but AFTER the first interview started: not a title.
            _card("A", 70.0, "LATE ANCHOR, OTHER PERSON"),
            # Before the first interview but on a guest's turn: not a title.
            _card("G1", 20.0, "PREVIEW GUEST"),
        ]
        people = h.read_title_people(
            frames,
            {"A", "B"},
            60.0,
            speaker_field="speaker_id",
            analysis_field="analysis",
            name_card_field="nameCard",
            name_field="name",
            verbatim_field="verbatimText",
            time_field="time",
        )
        assert [p["name"] for p in people] == ["NINA ROSSETTI", "MARK BIANCO"]
        assert {p["speaker_id"] for p in people} == {"A"}

    def test_pairing_is_greedy_and_one_to_one(self):
        title = [
            {"name": "NINA ROSSETTI", "speaker_id": "A"},
            {"name": "MARK BIANCO", "speaker_id": "A"},
        ]
        paired = h.pair_presenters(
            ["A", "B"],
            {"A": ["Nina Roseti"], "B": ["Marc Bianco"]},
            title,
            threshold=0.45,
        )
        assert paired["A"]["name"] == "Nina Rossetti"
        assert paired["A"]["card_origin"] == "own_turn"
        assert paired["B"]["name"] == "Mark Bianco"
        # Read on A's turn, so it is somebody else's caption for B.
        assert paired["B"]["card_origin"] == "cross_turn"

    def test_no_pairing_below_the_bind_threshold(self):
        paired = h.pair_presenters(
            ["A"],
            {"A": ["Completely Different"]},
            [{"name": "NINA ROSSETTI", "speaker_id": "A"}],
            threshold=0.45,
        )
        assert paired == {}

    def test_no_pairing_by_elimination(self):
        """B is never named, so the last title name is NOT handed to him."""
        title = [
            {"name": "NINA ROSSETTI", "speaker_id": "A"},
            {"name": "MARK BIANCO", "speaker_id": "A"},
        ]
        paired = h.pair_presenters(
            ["A", "B"], {"A": ["Nina Roseti"], "B": []}, title, threshold=0.45
        )
        assert set(paired) == {"A"}

    def test_the_report(self):
        items, frames = _programme()
        report = _run(items, frames)["presenters"]
        assert report["status"] == "ok"
        assert report["interview_items"] == 3
        assert report["title_names"] == ["NINA ROSSETTI", "MARK BIANCO"]
        assert [(s["speaker_id"], s["name"], s["card"]) for s in report["speakers"]] == [
            ("A", "Nina Rossetti", "NINA ROSSETTI"),
            ("B", "Mark Bianco", "MARK BIANCO"),
        ]


class TestPresenterGuard:
    def test_every_nameless_presenter_slot_takes_the_presenter(self):
        items, frames = _programme()
        data = _run(items, frames)
        for index in (1, 2, 3):
            people = _by_speaker(data, index)
            assert people["A"]["name"] == "Nina Rossetti"
            assert people["B"]["name"] == "Mark Bianco"
        filled = _by_speaker(data, 1)["B"]
        assert filled["name_origin"] == "presenter"
        assert filled["name_source"] == "lower_third"
        assert filled["name_on_screen"] == "MARK BIANCO"
        assert filled["name_on_screen_origin"] == "cross_turn"
        assert filled["name_on_screen_verified"] is True
        # Never invented transcript evidence.
        assert filled["name_as_spoken"] is None
        assert filled["name_evidence_sentence_id"] is None

    def test_a_guest_card_on_a_presenter_turn_is_not_bound(self):
        items, frames = _programme()
        data = _run(items, frames)
        for index in (1, 2, 3):
            assert _by_speaker(data, index)["B"]["name_on_screen"] != "GUEST ONE"
            assert _by_speaker(data, index)["B"]["name_on_screen"] != "GUEST THREE"

    def test_a_presenter_own_card_is_bound(self):
        items, frames = _programme()
        data = _run(items, frames)
        a = _by_speaker(data, 2)["A"]
        assert a["name_on_screen"] == "NINA ROSSETTI"
        assert a["name_on_screen_origin"] == "own_turn"

    def test_the_named_presenter_is_promoted_as_in_1_2_0(self):
        items, frames = _programme()
        data = _run(items, frames)
        a = _by_speaker(data, 1)["A"]
        assert a["name"] == "Nina Rossetti"
        assert a["name_as_spoken"] == "Nina Roseti"
        assert "name_origin" not in a

    def test_a_presenter_name_never_binds_to_a_nameless_guest(self):
        items, frames = _programme()
        items[3]["participants"].append(_p("G4"))
        frames.append(_card("G4", 800.0, "MARK BIANCO"))
        data = _run(items, frames)
        g4 = _by_speaker(data, 3)["G4"]
        assert g4["name"] is None
        assert "name_on_screen" not in g4
        assert data["merge_counts"]["nameless_refused"] == 1

    def test_a_guest_name_on_a_presenter_id_is_kept_and_reported(self, caplog):
        items, frames = _programme()
        items[3]["participants"][1] = _p("B", "Guest Three", "Guest Three", 41)
        with caplog.at_level(logging.WARNING):
            data = _run(items, frames)
        assert _by_speaker(data, 3)["B"]["name"] == "Guest Three"
        assert data["presenters"]["conflicts"] == [
            {"speaker_id": "B", "item_index": 3, "name": "Guest Three", "presenter": "Mark Bianco"}
        ]
        warnings = [
            r for r in caplog.records if r.getMessage() == "MERGE_ONSCREEN_PRESENTER_CONFLICT"
        ]
        assert len(warnings) == 1
        assert warnings[0].speaker_ids == ["B"]


class TestSpeakerHandles:
    def _items(self):
        return [
            _item(
                "00:00:00.000",
                "00:01:00.000",
                None,
                _p("S1", "Paula Richardson", "Paula Richardson", 4),
            ),
            _item("00:01:00.000", "00:02:00.000", None, _p("S1")),
        ]

    def test_one_name_fills_the_nameless_slots(self):
        data = _run(self._items(), [])
        p = _by_speaker(data, 1)["S1"]
        assert p["name"] == "Paula Richardson"
        assert p["name_origin"] == "speaker_handle"
        assert p["name_as_spoken"] is None
        assert p["name_evidence_sentence_id"] is None
        assert "name_on_screen" not in p
        assert data["speaker_handles"]["S1"] == {
            "status": "resolved",
            "name": "Paula Richardson",
            "filled": 1,
            "contradicted_items": [],
        }

    def test_a_short_form_resolves_to_the_fuller_name(self):
        items = [
            _item("00:00:00.000", "00:01:00.000", None, _p("S0", "Haylee")),
            _item("00:01:00.000", "00:02:00.000", None, _p("S0", "Haylee Ryons")),
            _item("00:02:00.000", "00:03:00.000", None, _p("S0")),
        ]
        data = _run(items, [])
        assert data["speaker_handles"]["S0"]["name"] == "Haylee Ryons"
        assert _by_speaker(data, 2)["S0"]["name"] == "Haylee Ryons"
        # The analysis' own short form is never overwritten.
        assert _by_speaker(data, 0)["S0"]["name"] == "Haylee"

    def test_two_people_on_one_id_are_ambiguous_and_nothing_spreads(self):
        items = [
            _item("00:00:00.000", "00:01:00.000", None, _p("S4", "Paula Richardson")),
            _item("00:01:00.000", "00:02:00.000", None, _p("S4", "Sandra Whitlock")),
            _item("00:02:00.000", "00:03:00.000", None, _p("S4")),
        ]
        data = _run(items, [])
        assert data["speaker_handles"]["S4"] == {
            "status": "ambiguous",
            "names": ["Paula Richardson", "Sandra Whitlock"],
        }
        assert _by_speaker(data, 2)["S4"]["name"] is None

    def test_a_promotion_converges_two_asr_variants(self):
        items = [
            _item("00:00:00.000", "00:01:00.000", None, _p("S9", "Tom Bertram")),
            _item("00:01:00.000", "00:02:00.000", None, _p("S9", "Tom Bertrand")),
            _item("00:02:00.000", "00:03:00.000", None, _p("S9")),
        ]
        data = _run(items, [_card("S9", 30.0, "TOM BERTRAND")], namePromoteThreshold=0.55)
        assert data["speaker_handles"]["S9"]["status"] == "resolved"
        assert data["speaker_handles"]["S9"]["name"] == "Tom Bertrand"
        filled = _by_speaker(data, 2)["S9"]
        assert filled["name"] == "Tom Bertrand"
        assert filled["name_on_screen"] == "TOM BERTRAND"
        assert filled["name_on_screen_verified"] is True

    def test_an_item_whose_own_cards_show_someone_else_is_not_filled(self):
        items = self._items()
        frames = [
            _card("S1", 70.0, "SANDRA WHITLOCK"),
            _card("S1", 75.0, "SANDRA WHITLOCK"),
        ]
        data = _run(items, frames)
        p = _by_speaker(data, 1)["S1"]
        assert p["name"] != "Paula Richardson"
        assert data["speaker_handles"]["S1"]["contradicted_items"] == [1]

    def test_switched_off_it_is_1_2_0(self):
        data = _run(self._items(), [], propagateSpeakerNames=False)
        assert _by_speaker(data, 1)["S1"]["name"] is None
        assert data["speaker_handles"] == {}

    def test_the_token_rule_is_collect_entities_rule(self):
        """The two nodes must agree on when two names are one person."""
        path = _HERE.parents[2] / "collect-entities" / "1.0.0" / "src" / "handler.py"
        spec = importlib.util.spec_from_file_location("collect_entities_for_merge_test", path)
        collect = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collect)
        cases = [
            ("Haylee Ryons", "Haylee"),
            ("Paula Richardson", "Sandra Whitlock"),
            ("Whitlock", "Sandra Whitlock"),
            ("Anne -Katrine Smith", "Anne Katrine Smith"),
            ("O'Brien", "Pat O'Brien"),
            ("", "Someone"),
            ("Tom Bertrand", "Tom Bertram"),
        ]
        for a, b in cases:
            assert h._same_person(a, b) == collect._same_person(a, b), (a, b)
            assert h._name_tokens(a) == collect._name_tokens(a)


class TestGuardedNameless:
    def _item_with(self, *participants):
        return [_item("00:00:00.000", "00:10:00.000", None, *participants)]

    def test_three_different_cards_once_each_name_nobody(self):
        frames = [
            _card("S1", 10.0, "PAULA RICHARDSON"),
            _card("S1", 20.0, "JEM ZIRKIN"),
            _card("S1", 30.0, "Whitlock"),
        ]
        data = _run(self._item_with(_p("S1")), frames)
        p = _by_speaker(data, 0)["S1"]
        assert p["name"] is None
        assert "name_on_screen" not in p
        assert data["merge_counts"]["nameless_refused"] == 1

    def test_a_clear_majority_binds_unverified(self):
        frames = [
            _card("S1", 10.0, "COREY WALDSTEIN"),
            _card("S1", 20.0, "COREY WALDSTEIN"),
            _card("S1", 30.0, "ED FENWICK"),
        ]
        data = _run(self._item_with(_p("S1")), frames)
        p = _by_speaker(data, 0)["S1"]
        assert p["name"] == "Corey Waldstein"
        assert p["name_source"] == "lower_third"
        assert p["name_on_screen"] == "COREY WALDSTEIN"
        assert p["name_on_screen_origin"] == "own_turn"
        # Chosen by count, never tested against a name.
        assert p["name_on_screen_verified"] is False
        assert "name_origin" not in p
        assert data["merge_counts"]["nameless_bound"] == 1

    def test_a_single_card_binds(self):
        data = _run(self._item_with(_p("S1")), [_card("S1", 10.0, "Corey Waldstein")])
        assert _by_speaker(data, 0)["S1"]["name"] == "Corey Waldstein"

    def test_a_name_another_speaker_already_carries_is_refused(self):
        """ "Whitlock" is Sandra Whitlock, who speaks on S4."""
        data = _run(
            self._item_with(_p("S1"), _p("S4", "Sandra Whitlock")),
            [_card("S1", 10.0, "Whitlock")],
        )
        assert _by_speaker(data, 0)["S1"]["name"] is None

    def test_a_printed_title_is_dropped_from_the_name(self):
        data = _run(self._item_with(_p("S3")), [_card("S3", 10.0, "REP. DALE HENDRY")])
        p = _by_speaker(data, 0)["S3"]
        assert p["name"] == "Dale Hendry"
        assert p["name_on_screen"] == "REP. DALE HENDRY"

    def test_switched_off_it_is_1_2_0_first_card(self):
        frames = [_card("S1", 10.0, "PAULA RICHARDSON"), _card("S1", 20.0, "JEM ZIRKIN")]
        data = _run(self._item_with(_p("S1")), frames, guardNamelessBinding=False)
        p = _by_speaker(data, 0)["S1"]
        assert p["name"] == "PAULA RICHARDSON"
        assert p["name_on_screen_verified"] is True


class TestConfigValidation:
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("propagateSpeakerNames", "yes"),
            ("presenterGuard", 1),
            ("guardNamelessBinding", None),
            ("itemKindField", ""),
            ("itemKindField", 3),
            ("presenterItemKinds", []),
            ("presenterItemKinds", ["interview", ""]),
            ("presenterItemKinds", "interview"),
            ("presenterMinItems", 0),
            ("presenterMinItems", 2.5),
            ("presenterMinItems", True),
            ("presenterMinShare", 0),
            ("presenterMinShare", 1.5),
            ("presenterMinShare", "half"),
            ("presenterMatchThreshold", -0.1),
            ("presenterMatchThreshold", 1.01),
        ],
    )
    def test_a_wrong_value_is_fatal_and_named(self, key, value):
        with pytest.raises(ValueError, match=key):
            _run([_item("00:00:00.000", "00:01:00.000", "interview")], [], **{key: value})


# ---------------------------------------------------------------------------
# The example programme (fixtures/sample_evening_evening.json)
# ---------------------------------------------------------------------------

#: n_merge_onscreen's configuration in news-interview-lower-third-agentcore-pipeline
#: (1.0.0 and 1.1.0 are identical here), copied so this test reads what ships.
_BODY_CONFIG = {
    "analysisPath": "",
    "segmentsPath": "items",
    "participantsPath": "participants",
    "participantSpeakerField": "speaker_id",
    "framesPath": "frames",
    "frameSpeakerField": "speaker_id",
    "frameAnalysisField": "analysis",
    "nameCardField": "nameCard",
    "nameField": "name",
    "namePromoteThreshold": 0.55,
    "verbatimField": "verbatimText",
    "crossTurnThreshold": 0.72,
    "roleField": "role",
    "orgField": "organization",
    "writeNameField": "name_on_screen",
    "onScreenSpeakersField": "on_screen_speakers",
    "itemStartField": "start_time",
    "itemEndField": "end_time",
    "frameTimeField": "time",
}

_INTERVIEWS = (1, 3, 4, 7, 8, 9)
_ANCHORS = ("SPEAKER_00", "SPEAKER_01")

#: The binding-fix switches, each on by default. Off, with the keys they add stripped
#: (:func:`_without_binding_keys`), the output is the plain binding's.
_BINDING_FIXES_OFF = {
    "exclusiveCardNames": False,
    "oneParticipantPerSpeaker": False,
    "maxCardSpeakers": 0,
    # Off with the others, so the comparisons with the plain binding hold.
    "withdrawUnattestedNames": False,
    # The same.
    "clipVoiceMaxTurns": 0,
    # The same.
    "settlePresenterVoices": False,
}
_BINDING_KEYS = ("readings_joined", "participants_collapsed", "cards_withheld")
_BINDING_COUNTS = ("participants_collapsed", "cards_withheld")


def _without_binding_keys(out):
    """The output without the binding-fix keys, after asserting the counters are zero."""
    out = copy.deepcopy(out)
    for key in _BINDING_KEYS:
        value = out.pop(key, None)
        assert key == "readings_joined" or value == 0, (key, value)
    for key in _BINDING_COUNTS:
        assert out["merge_counts"].pop(key, 0) == 0, key
    return out


_OFF_1_5_0 = {
    **_BINDING_FIXES_OFF,
    "phoneticNameMatch": False,
    "placeOnParticipantIds": True,
    "stripCardTitles": False,
    "confirmNamesFromCards": False,
    "moveSilentParticipants": False,
    "joinItemKinds": [],
    "itemLocalCards": False,
    "honorifics": sorted(h._HONORIFICS_1_4_0),
}

#: Counters 1.5.0 adds to merge_counts; all zero when every 1.5.0 rule is off.
_NEW_COUNTS = (
    "phonetic_matches",
    "phonetic_refused",
    "titles_stripped",
    "names_confirmed",
    "item_local_bound",
    "unmatched_not_placed",
    "clip_speakers_joined",
    "silent_participants_moved",
    "cues_unusable",
)


def _as_1_4_0(out):
    """1.5.0's output without the keys it adds, after asserting they are empty."""
    out = _without_binding_keys(out)
    assert out.pop("phonetic_bindings") == []
    assert out.pop("silent_participants") == []
    for key in _NEW_COUNTS:
        assert out["merge_counts"].pop(key) == 0, key
    return out


#: The example programme's captioned clip voices that 1.5.0 makes participants of the interview
#: they speak in (D31b): item -> speaker id -> name.
_JOINED = {
    8: {"SPEAKER_07": "Adrian Lewis Mercer", "SPEAKER_09": "Anton Blinkov"},
    9: {"SPEAKER_03": "Dale Hendry", "SPEAKER_12": "Evelyn Strand"},
}


def _fixture():
    return json.loads(_FIXTURE.read_text())


def _run_real(**overrides):
    fx = _fixture()
    return _run(fx["analysis"]["items"], fx["frames"], **{**_BODY_CONFIG, **overrides})


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


class TestSampleEveningRegression:
    def test_the_fixture_is_the_example_programme(self):
        fx = _fixture()
        assert fx["source"]["merge_config"] == _BODY_CONFIG
        assert [
            i for i, it in enumerate(fx["analysis"]["items"]) if it["kind"] == "interview"
        ] == list(_INTERVIEWS)

    def test_1_2_0_gave_the_co_anchor_id_to_a_guest(self):
        """What this version fixes, as the earlier rule wrote it."""
        fx = _fixture()
        on_01 = [
            p["name"] for it in fx["merge_1_2_0"] for p in it if p["speaker_id"] == "SPEAKER_01"
        ]
        assert on_01.count("Paula Richardson") == 5

    def test_each_anchor_keeps_their_name_in_every_interview(self):
        data = _run_real()
        for index in _INTERVIEWS:
            people = _by_speaker(data, index)
            assert people["SPEAKER_01"]["name"] == "Tom Bertrand", index
            assert people["SPEAKER_00"]["name"] == "Hailey Reinz", index

    def test_the_hand_over_caption_is_not_bound_to_the_co_anchor(self):
        data = _run_real()
        for item in data["items"]:
            for p in item["participants"]:
                if p["speaker_id"] == "SPEAKER_01":
                    assert p.get("name") != "Paula Richardson"
                    assert p.get("name_on_screen") != "Paula Richardson"

    def test_no_joint_name_leaves_the_node(self):
        data = _run_real()
        for text in _strings(data):
            folded = text.casefold()
            assert not ("hailey reinz" in folded and "tom bertrand" in folded), text

    def test_the_guest_merge_on_speaker_04_is_left_ambiguous(self):
        data = _run_real()
        assert data["speaker_handles"]["SPEAKER_04"]["status"] == "ambiguous"
        assert _by_speaker(data, 3)["SPEAKER_04"]["name"] == "Paula Richardson"
        assert _by_speaker(data, 9)["SPEAKER_04"]["name"] == "Sandra Whitlock"

    def test_every_other_participant_is_as_1_2_0_wrote_it(self):
        """1.5.0 changed: the four captioned clip voices of items 8 and 9 are now
        participants of those interviews instead of on-screen speakers (D31b)."""
        fx = _fixture()
        data = _run_real()
        for index, item in enumerate(data["items"]):
            before = {p["speaker_id"]: p for p in fx["merge_1_2_0"][index]}
            for p in item["participants"]:
                if p["speaker_id"] in _ANCHORS:
                    continue
                if p["speaker_id"] in _JOINED.get(index, {}):
                    assert p["name"] == _JOINED[index][p["speaker_id"]]
                    assert p["name_origin"] == "on_screen_card"
                    assert p["name_on_screen_verified"] is False
                    continue
                for field in ("name", "name_on_screen", "name_on_screen_origin"):
                    assert p.get(field) == before[p["speaker_id"]].get(field), (
                        index,
                        p["speaker_id"],
                        field,
                    )
        placed = [
            [
                {k: e.get(k) for k in ("speaker_id", "name")}
                for e in it.get("on_screen_speakers") or []
            ]
            for it in data["items"]
        ]
        want = [
            [e for e in entries if e["speaker_id"] not in _JOINED.get(index, {})]
            for index, entries in enumerate(fx["merge_1_2_0_placed"])
        ]
        assert placed == want

    def test_the_presenters_are_the_two_anchors(self):
        report = _run_real()["presenters"]
        assert report["status"] == "ok"
        assert report["interview_items"] == 6
        assert report["title_names"] == ["HAILEY REINZ", "TOM BERTRAND"]
        assert [(s["speaker_id"], s["name"], s["similarity"]) for s in report["speakers"]] == [
            ("SPEAKER_00", "Hailey Reinz", 0.583),
            ("SPEAKER_01", "Tom Bertrand", 0.87),
        ]
        assert report["conflicts"] == []

    def test_filled_slots_never_claim_transcript_evidence(self):
        data = _run_real()
        for index in _INTERVIEWS:
            for p in data["items"][index]["participants"]:
                if p.get("name_origin"):
                    assert p.get("name_as_spoken") is None
                    assert p.get("name_evidence_sentence_id") is None

    @pytest.mark.parametrize(
        "single_fix",
        [
            {"propagateSpeakerNames": True, "presenterGuard": False, "guardNamelessBinding": False},
            {"propagateSpeakerNames": False, "presenterGuard": True, "guardNamelessBinding": False},
            {"propagateSpeakerNames": False, "presenterGuard": False, "guardNamelessBinding": True},
        ],
        ids=["speaker-handles-only", "presenter-guard-only", "guarded-nameless-only"],
    )
    def test_any_one_fix_alone_keeps_the_guest_off_the_co_anchor(self, single_fix):
        data = _run_real(**single_fix)
        for item in data["items"]:
            for p in item["participants"]:
                if p["speaker_id"] == "SPEAKER_01":
                    assert p.get("name") != "Paula Richardson"
                    assert p.get("name_on_screen") != "Paula Richardson"

    def test_all_three_off_is_the_1_2_0_defect_minus_the_joint_name(self):
        """The switches are real: off, the guest takes the co-anchor's id again."""
        data = _run_real(
            propagateSpeakerNames=False,
            presenterGuard=False,
            guardNamelessBinding=False,
            **_BINDING_FIXES_OFF,
        )
        on_01 = [
            p["name"]
            for it in data["items"]
            for p in it["participants"]
            if p["speaker_id"] == "SPEAKER_01"
        ]
        assert on_01.count("Paula Richardson") == 5


# ===========================================================================
# 1.4.0 — the card's organisation
# ===========================================================================

_ROLE_LEADING = h._ROLE_LINE_LEADING_WORDS
_ROLE_WORDS = frozenset(h._ROLE_LINE_WORDS)


def _bound(affiliation, card, *, verified=True, speaker="S1"):
    """A participant as the card binding leaves it."""
    p = {"speaker_id": speaker, "name": "Some One", "name_on_screen_verified": verified}
    if affiliation is not _ABSENT:
        p["affiliation"] = affiliation
    if card is not _ABSENT:
        p["on_screen_organization"] = card
    return p


_ABSENT = object()


def _promote(*participants, fill=True, threshold=0.72):
    report = h.promote_affiliations(
        [(0, p) for p in participants],
        speaker_field="speaker_id",
        affiliation_field="affiliation",
        as_spoken_field="affiliation_as_spoken",
        threshold=threshold,
        fill=fill,
        leading_words=_ROLE_LEADING,
        role_words=_ROLE_WORDS,
    )
    return report


def _reason(report):
    rows = [r for bucket in report["rows"].values() for r in bucket]
    assert len(rows) == 1, rows
    return rows[0]["reason"]


class TestPromoteAffiliations:
    def test_a_misheard_spelling_takes_the_card(self):
        p = _bound("Dock Solutions", "DOKK SOLUTIONS")
        report = _promote(p)
        assert p["affiliation"] == "Dokk Solutions"
        assert p["affiliation_as_spoken"] == "Dock Solutions"
        assert p["affiliation_source"] == "lower_third"
        assert p["on_screen_organization"] == "DOKK SOLUTIONS"
        assert report["counts"]["affiliations_promoted"] == 1
        assert report["rows"]["promoted"] == [
            {
                "item": 0,
                "speaker_id": "S1",
                "affiliation": "Dokk Solutions",
                "on_screen_organization": "DOKK SOLUTIONS",
                "reason": "promoted",
            }
        ]

    def test_the_same_spelling_is_confirmed_and_not_changed(self):
        p = _bound("Northwind Research", "NORTHWIND RESEARCH")
        report = _promote(p)
        assert p["affiliation"] == "Northwind Research"
        assert p["affiliation_source"] == "lower_third"
        assert "affiliation_as_spoken" not in p
        assert report["counts"]["affiliations_confirmed"] == 1
        assert report["rows"] == {"promoted": [], "filled": [], "kept": []}

    def test_a_longer_name_never_replaces_the_spoken_one(self):
        p = _bound("Northwind", "NORTHWIND NEWS")
        report = _promote(p)
        assert p["affiliation"] == "Northwind"
        assert "affiliation_source" not in p and "affiliation_as_spoken" not in p
        assert _reason(report) == "token_count"
        assert report["counts"]["affiliations_kept"] == 1

    def test_a_role_line_never_replaces_the_spoken_one(self):
        p = _bound("Meridian Advisory", "IN THE HARGROVE ADMINISTRATION")
        assert _reason(_promote(p)) == "different"
        assert p["affiliation"] == "Meridian Advisory"
        assert "affiliation_source" not in p

    @pytest.mark.parametrize(
        ("spoken", "card"),
        [("Bramley Institution", "KENWOOD INSTITUTION"), ("WNN", "BTV")],
    )
    def test_a_similar_but_different_body_is_kept(self, spoken, card):
        p = _bound(spoken, card)
        assert _reason(_promote(p)) == "different"
        assert p["affiliation"] == spoken

    def test_brookings_and_hoover_pass_the_whole_string_but_not_the_word(self):
        assert h._similarity("Bramley Institution", "Kenwood Institution") >= 0.55
        assert _reason(_promote(_bound("Bramley Institution", "KENWOOD INSTITUTION"))) == (
            "different"
        )

    def test_an_unverified_card_is_never_used(self):
        p = _bound("Dock Solutions", "DOKK SOLUTIONS", verified=False)
        assert _reason(_promote(p)) == "unverified_card"
        assert p["affiliation"] == "Dock Solutions"
        assert "affiliation_source" not in p

    def test_an_unverified_card_does_not_confirm_either(self):
        p = _bound("Northwind Research", "NORTHWIND RESEARCH", verified=False)
        assert _reason(_promote(p)) == "unverified_card"
        assert "affiliation_source" not in p

    def test_an_acronym_the_transcript_spelled_keeps_its_case(self):
        p = _bound("IBM Reserch", "IBM RESEARCH")
        _promote(p)
        assert p["affiliation"] == "IBM Research"

    def test_a_small_word_keeps_the_spoken_case(self):
        p = _bound("Bank of Amerika", "BANK OF AMERICA")
        _promote(p)
        assert p["affiliation"] == "Bank of America"

    def test_a_mixed_case_card_is_used_as_read(self):
        p = _bound("Dock Solutions", "DOKK Solutions")
        _promote(p)
        assert p["affiliation"] == "DOKK Solutions"
        assert p["affiliation_as_spoken"] == "Dock Solutions"

    def test_punctuation_is_kept_as_printed(self):
        p = _bound("O Neil Partners", "O'NEILL PARTNERS")
        _promote(p)
        assert p["affiliation"] == "O'Neill Partners"

    def test_the_threshold_is_its_own(self):
        p = _bound("Dock Solutions", "DOKK SOLUTIONS")
        assert _reason(_promote(p, threshold=0.8)) == "different"

    @pytest.mark.parametrize("bad", [123, ["Rock"], {"x": 1}, "x" * 201])
    def test_an_unusable_affiliation_is_left_alone(self, bad):
        p = _bound(bad, "DOKK SOLUTIONS")
        report = _promote(p)
        assert p["affiliation"] == bad
        assert _reason(report) == "different"

    @pytest.mark.parametrize("bad", [None, 7, "", "   ", "x" * 201])
    def test_an_unusable_card_is_treated_as_absent(self, bad):
        p = _bound("Dock Solutions", bad)
        report = _promote(p)
        assert p == _bound("Dock Solutions", bad)
        assert report["rows"] == {"promoted": [], "filled": [], "kept": []}

    def test_a_participant_without_a_card_is_not_touched(self):
        p = _bound("Dock Solutions", _ABSENT)
        before = dict(p)
        report = _promote(p)
        assert p == before
        assert all(v == 0 for v in report["counts"].values())


class TestFillAffiliations:
    def test_an_empty_affiliation_takes_the_card_in_readable_case(self):
        p = _bound(_ABSENT, "REPUBLICAN MARKET SQUARE PARTNERSHIP")
        report = _promote(p)
        assert p["affiliation"] == "Republican Market Square Partnership"
        assert p["affiliation_source"] == "lower_third"
        assert "affiliation_as_spoken" not in p
        assert report["counts"]["affiliations_filled"] == 1
        assert _reason(report) == "filled"

    @pytest.mark.parametrize("empty", [None, "", "  "])
    def test_null_and_blank_count_as_empty(self, empty):
        p = _bound(empty, "REPUBLICAN MARKET SQUARE PARTNERSHIP")
        _promote(p)
        assert p["affiliation"] == "Republican Market Square Partnership"

    def test_a_role_line_is_never_filled(self):
        p = _bound(_ABSENT, "IN THE HARGROVE ADMINISTRATION")
        assert _reason(_promote(p)) == "role_line"
        assert "affiliation" not in p and "affiliation_source" not in p

    def test_an_unverified_card_is_never_filled(self):
        p = _bound(_ABSENT, "REPUBLICAN MARKET SQUARE PARTNERSHIP", verified=False)
        assert _reason(_promote(p)) == "unverified_card"
        assert "affiliation" not in p

    def test_fill_can_be_turned_off(self):
        p = _bound(_ABSENT, "REPUBLICAN MARKET SQUARE PARTNERSHIP")
        assert _reason(_promote(p, fill=False)) == "fill_disabled"
        assert "affiliation" not in p

    def test_fill_off_still_promotes(self):
        p = _bound("Dock Solutions", "DOKK SOLUTIONS")
        _promote(p, fill=False)
        assert p["affiliation"] == "Dokk Solutions"

    def test_a_card_with_no_letter_is_ignored(self):
        p = _bound(_ABSENT, "2024")
        report = _promote(p)
        assert "affiliation" not in p
        assert report["rows"] == {"promoted": [], "filled": [], "kept": []}

    @pytest.mark.parametrize(
        ("card", "expected"),
        [
            ("COUNCIL ON FOREIGN RELATIONS", "Council on Foreign Relations"),
            ("CENTER FOR THE STUDY OF THE PRESIDENCY", "Center for the Study of the Presidency"),
            ("THE BTV GROUP", "The BTV Group"),
            ("MTV1", "MTV1"),
            ("NATO", "Nato"),
            ("Harbor Institute", "Harbor Institute"),
        ],
    )
    def test_fill_case(self, card, expected):
        assert h._fill_case(card) == expected


class TestRoleLine:
    @pytest.mark.parametrize("word", [w for w in h._ROLE_LINE_LEADING_WORDS if not w.endswith("-")])
    def test_every_leading_word_makes_a_role_line(self, word):
        assert h.is_role_line(f"{word.upper()} ACME HOLDINGS", _ROLE_LEADING, _ROLE_WORDS)

    @pytest.mark.parametrize(
        "word", [w for w in h._ROLE_LINE_LEADING_WORDS if w not in h._ROLE_LINE_WORDS]
    )
    def test_a_leading_word_counts_only_first(self, word):
        assert not h.is_role_line(f"ACME {word.upper()} HOLDINGS", _ROLE_LEADING, _ROLE_WORDS)

    @pytest.mark.parametrize("word", h._ROLE_LINE_WORDS)
    def test_every_role_word_anywhere_makes_a_role_line(self, word):
        assert h.is_role_line(f"ACME {word.upper()} GROUP", _ROLE_LEADING, _ROLE_WORDS)

    @pytest.mark.parametrize(
        "text", ["EX-CIA", "ex-Goldwyn Partners", "IN THE HARGROVE ADMINISTRATION", "(Former) Acme"]
    )
    def test_role_lines(self, text):
        assert h.is_role_line(text, _ROLE_LEADING, _ROLE_WORDS)

    @pytest.mark.parametrize(
        "text",
        [
            "AT&T",
            "HARBOR INSTITUTE FOR PEACE",
            "Council of Economic Advisers",
            "REPUBLICAN MARKET SQUARE PARTNERSHIP",
            "EXXON MOBIL",
            "Dokk Solutions",
        ],
    )
    def test_organisations_are_not_role_lines(self, text):
        assert not h.is_role_line(text, _ROLE_LEADING, _ROLE_WORDS)

    def test_empty_lists_disable_both_tests(self):
        assert not h.is_role_line("IN THE HARGROVE ADMINISTRATION", [], frozenset())


class TestAffiliationsThroughTheHandler:
    def _items(self, affiliation="Dock Solutions"):
        guest = _p("G1", "Karin Dahlin", "Karin Dahlin", 4)
        if affiliation is not None:
            guest["affiliation"] = affiliation
        return [_item("00:00:00.000", "00:01:00.000", "interview", guest)]

    def _frames(self, org="DOKK SOLUTIONS"):
        return [_card("G1", 10.0, "KARIN DAHLIN", role="PARTNER", org=org)]

    def test_the_output_reports_and_counts(self):
        data = _run(self._items(), self._frames())
        p = data["items"][0]["participants"][0]
        assert p["affiliation"] == "Dokk Solutions"
        assert p["affiliation_as_spoken"] == "Dock Solutions"
        assert data["affiliations"]["promoted"][0]["speaker_id"] == "G1"
        assert data["merge_counts"]["affiliations_promoted"] == 1
        assert data["merge_counts"]["affiliations_kept"] == 0

    def test_the_completion_log_carries_the_counts(self, caplog):
        with caplog.at_level(logging.INFO, logger="test"):
            _run(self._items(), self._frames())
        record = next(
            r for r in caplog.records if r.getMessage() == "MERGE_ONSCREEN_NAMES_COMPLETED"
        )
        assert record.affiliations_promoted == 1
        assert record.affiliations_filled == 0

    def test_the_field_names_are_configurable(self):
        items = self._items()
        items[0]["participants"][0]["org"] = items[0]["participants"][0].pop("affiliation")
        data = _run(
            items, self._frames(), affiliationField="org", affiliationAsSpokenField="org_spoken"
        )
        p = data["items"][0]["participants"][0]
        assert p["org"] == "Dokk Solutions"
        assert p["org_spoken"] == "Dock Solutions"
        assert "affiliation" not in p

    def test_role_line_lists_are_configurable(self):
        data = _run(self._items(None), self._frames("IN THE HARGROVE ADMINISTRATION"))
        assert "affiliation" not in data["items"][0]["participants"][0]
        data = _run(
            self._items(None),
            self._frames("IN THE HARGROVE ADMINISTRATION"),
            roleLineLeadingWords=[],
            roleLineWords=[],
        )
        assert data["items"][0]["participants"][0]["affiliation"] == (
            "In the Hargrove Administration"
        )

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("promoteAffiliations", "yes"),
            ("fillAffiliations", 0),
            ("affiliationField", ""),
            ("affiliationAsSpokenField", 5),
            ("affiliationAsSpokenField", "affiliation"),
            ("affiliationPromoteThreshold", 0),
            ("affiliationPromoteThreshold", 1.5),
            ("affiliationPromoteThreshold", "high"),
            ("roleLineLeadingWords", "in"),
            ("roleLineLeadingWords", ["in", ""]),
            ("roleLineWords", [3]),
            ("roleLineWords", None),
        ],
    )
    def test_a_wrong_value_is_fatal_and_named(self, key, value):
        with pytest.raises(ValueError, match=key):
            _run(self._items(), self._frames(), **{key: value})


class TestSampleEveningAffiliations:
    """The example programme: only Karin Dahlin's misheard affiliation changes, Sandra
    Whitlock's empty one is filled, and nothing else moves."""

    def test_karin_dahlin_takes_the_card_spelling(self):
        p = _by_speaker(_run_real(), 9)["SPEAKER_11"]
        assert p["name"] == "Karin Dahlin"
        assert p["affiliation"] == "Dokk Solutions"
        assert p["affiliation_as_spoken"] == "Dock Solutions"
        assert p["affiliation_source"] == "lower_third"
        assert p["on_screen_organization"] == "DOKK SOLUTIONS"

    def test_nina_park_is_confirmed(self):
        p = _by_speaker(_run_real(), 4)["SPEAKER_06"]
        assert p["affiliation"] == "Northwind Research"
        assert p["affiliation_source"] == "lower_third"
        assert "affiliation_as_spoken" not in p

    def test_sandra_whitlock_is_filled(self):
        p = _by_speaker(_run_real(), 9)["SPEAKER_04"]
        assert p["name"] == "Sandra Whitlock"
        assert p["affiliation"] == "Republican Market Square Partnership"
        assert p["affiliation_source"] == "lower_third"
        assert "affiliation_as_spoken" not in p

    def test_brent_gruen_keeps_his_spoken_affiliation(self):
        p = _by_speaker(_run_real(), 8)["SPEAKER_10"]
        assert p["affiliation"] == "Meridian Advisory"
        assert "affiliation_source" not in p

    def test_brent_gruen_gets_nothing_from_the_role_line_when_unspoken(self):
        fx = _fixture()
        items = copy.deepcopy(fx["analysis"]["items"])
        for p in items[8]["participants"]:
            if p["speaker_id"] == "SPEAKER_10":
                p.pop("affiliation", None)
        data = _run(items, fx["frames"], **_BODY_CONFIG)
        p = _by_speaker(data, 8)["SPEAKER_10"]
        assert "affiliation" not in p and "affiliation_source" not in p
        row = next(r for r in data["affiliations"]["kept"] if r["speaker_id"] == "SPEAKER_10")
        assert row["reason"] == "role_line"
        assert row["on_screen_organization"] == "IN THE HARGROVE ADMINISTRATION"

    @pytest.mark.parametrize(
        ("index", "speaker"),
        [(1, "SPEAKER_02"), (3, "SPEAKER_04"), (3, "SPEAKER_05")],
        ids=["scarlet-fen", "paula-richardson", "marco-pellegrin"],
    )
    def test_the_journalists_keep_northwind(self, index, speaker):
        p = _by_speaker(_run_real(), index)[speaker]
        assert p["affiliation"] == "Northwind"
        assert p["on_screen_organization"] == "NORTHWIND NEWS"
        assert "affiliation_source" not in p

    def test_the_report(self):
        data = _run_real()
        counts = data["merge_counts"]
        assert (
            counts["affiliations_promoted"],
            counts["affiliations_confirmed"],
            counts["affiliations_filled"],
            counts["affiliations_kept"],
        ) == (1, 1, 1, 4)
        assert sorted(
            (r["item"], r["speaker_id"], r["reason"]) for r in data["affiliations"]["kept"]
        ) == [
            (1, "SPEAKER_02", "token_count"),
            (3, "SPEAKER_04", "token_count"),
            (3, "SPEAKER_05", "token_count"),
            (8, "SPEAKER_10", "different"),
        ]

    def test_the_anchors_are_unchanged(self):
        data = _run_real()
        for index in _INTERVIEWS:
            people = _by_speaker(data, index)
            assert people["SPEAKER_01"]["name"] == "Tom Bertrand", index
            assert people["SPEAKER_00"]["name"] == "Hailey Reinz", index
            assert "affiliation_source" not in people["SPEAKER_00"]
            assert "affiliation_source" not in people["SPEAKER_01"]


# ===========================================================================
# 1.5.0 — the anchor's card, titles, card confirmation, voices heard per item
# ===========================================================================

_RV = _HERE / "fixtures" / "sample_5pm_ep02.json"
_RV_INTERVIEWS = (1, 2, 4, 5, 7, 10, 11)


def _rv():
    return json.loads(_RV.read_text())


def _run_rv(**overrides):
    fx = _rv()
    return _run(fx["analysis"]["items"], fx["frames"], **{**_BODY_CONFIG, **overrides})


def _run_module(module, items, frames, config):
    """Run a version's handler. This version runs with 1.12.0's switches off and its new
    keys stripped, so it is compared with an earlier version on that version's rules."""
    ninput = NodeInput(data={"items": copy.deepcopy(items)})
    ninput.inputs = {"read": NodeInput(data={"frames": copy.deepcopy(frames)})}
    if module is h:
        out = module.handler.__wrapped__(_ctx({**_BINDING_FIXES_OFF, **config}), ninput).data
        return _without_binding_keys(out)
    return module.handler.__wrapped__(_ctx(dict(config)), ninput).data


class TestSoundKey:
    @pytest.mark.parametrize(
        ("token", "key"),
        [
            ("Haylee", "H400"),
            ("HAILEY", "H400"),
            ("Ryons", "6520"),
            ("REINZ", "6520"),
            ("Joe", "2000"),
            ("Bertram", "1636"),
            ("BERTRAND", "1636"),
            ("Tezzie", "3200"),
            ("TESSA", "3200"),
            ("Hilden", "H435"),
            ("HOLDEN", "H435"),
            ("Hatelyn", "H345"),
            ("Paula", "1400"),
            ("Richardson", "6263"),
            ("JIM", "2500"),
            ("ZIRKIN", "2625"),
        ],
    )
    def test_the_design_table(self, token, key):
        assert h._sound_key(token) == key

    @pytest.mark.parametrize(
        ("a", "b"),
        [("Philip", "Filip"), ("Carl", "Karl"), ("Cecil", "Sesil"), ("Quinn", "Kwinn")],
    )
    def test_leading_spellings_of_one_sound_meet(self, a, b):
        assert h._sound_key(a) == h._sound_key(b)

    def test_h_and_w_do_not_separate_equal_codes_but_vowels_do(self):
        # "Ashcraft": s and c are one code across h; "Tymczak": vowel-free run.
        assert h._sound_key("Ashcraft") == "A261"
        assert h._sound_key("Tsosie") == "3220"

    @pytest.mark.parametrize("token", ["", "李明", "123", None, 7])
    def test_no_latin_letter_gives_no_key(self, token):
        assert h._sound_key(token) == ""

    def test_accents_are_decomposed(self):
        assert h._sound_key("Zoë") == h._sound_key("Zoe")


class TestSoundsAlike:
    @pytest.mark.parametrize(
        ("a", "b", "alike"),
        [
            ("Haylee Ryons", "HAILEY REINZ", True),
            ("Tom Bertram", "TOM BERTRAND", True),
            ("Tezzie Hilden", "TESSA HOLDEN", True),
            ("Hatelyn Ryons", "HAILEY REINZ", False),
            ("Tom Bertram", "Paula Richardson", False),
            ("Tom Bertram", "JEM ZIRKIN", False),
            ("Joanie Shanzari", "JOANNE SHELARI ZANNI", False),
        ],
    )
    def test_the_design_table(self, a, b, alike):
        assert h._sounds_alike(a, b, 0.45) is alike

    def test_a_single_token_never_matches(self):
        assert not h._sounds_alike("Haylee", "HAILEY", 0.0)

    def test_below_the_floor_never_matches(self):
        assert h._sounds_alike("Haylee Ryons", "HAILEY REINZ", 0.58)
        assert not h._sounds_alike("Haylee Ryons", "HAILEY REINZ", 0.59)

    def test_titles_are_ignored(self):
        rules = h.TitleRules(h._HONORIFICS, h._TITLE_WORDS)
        assert h._sounds_alike("Sen. Haylee Ryons", "HAILEY REINZ", 0.45, rules)

    def test_non_strings_and_long_text_never_match(self):
        assert not h._sounds_alike(None, "HAILEY REINZ", 0.45)
        assert not h._sounds_alike("Haylee Ryons " * 20, "HAILEY REINZ", 0.45)


def _anchor_programme(card="HAILEY REINZ", *, other=None, other_card=None, cross=False):
    """A presenter the analysis names only by its ASR spelling, with no title card."""
    third = [_p("A", "Haylee Ryons", "Haylee Ryons", 40)]
    if other is not None or other_card is not None:
        third.append(_p("K", other, other, 41 if other else None))
    items = [
        _item("00:00:00.000", "00:01:00.000", "programme_frame"),
        _item(
            "00:01:00.000",
            "00:05:00.000",
            "interview",
            _p("A", "Haylee Ryons", "Haylee Ryons", 3),
            _p("G1", "Guest One", "Guest One", 9),
        ),
        _item(
            "00:05:00.000",
            "00:10:00.000",
            "interview",
            _p("A", "Haylee Ryons", "Haylee Ryons", 20),
            _p("G2", "Guest Two", "Guest Two", 30),
        ),
        _item("00:10:00.000", "00:15:00.000", "interview", *third),
    ]
    frames = [] if cross else [_card("A", 100.0, card)]
    if cross:
        frames.append(_card("X", 100.0, card))
    if other_card:
        frames.append(_card("K", 650.0, other_card))
    return items, frames


class TestPhoneticBinding:
    def test_the_asr_named_presenter_takes_the_own_turn_card(self):
        items, frames = _anchor_programme()
        data = _run(items, frames, namePromoteThreshold=0.72)
        for index in (1, 2, 3):
            p = _by_speaker(data, index)["A"]
            assert p["name"] == "Hailey Reinz"
            assert p["name_as_spoken"] == "Haylee Ryons"
            assert p["name_source"] == "lower_third"
            assert p["name_on_screen"] == "HAILEY REINZ"
            assert p["name_on_screen_origin"] == "own_turn"
            assert p["name_on_screen_verified"] is True
            assert p["name_on_screen_match"] == "phonetic"
        assert data["phonetic_bindings"] == [
            {
                "speaker_id": "A",
                "spoken": "Haylee Ryons",
                "card": "HAILEY REINZ",
                "similarity": 0.583,
                "items": [1, 2, 3],
            }
        ]
        assert data["merge_counts"]["phonetic_matches"] == 3
        assert data["presenters"]["speakers"][0]["name"] == "Hailey Reinz"
        assert data["on_screen_placed"] == 0

    def test_a_guest_at_the_node_default_threshold(self):
        items = [
            _item(
                "00:00:00.000",
                "00:05:00.000",
                "interview",
                _p("G", "Haylee Ryons", "Haylee Ryons", 3),
            )
        ]
        data = _run(items, [_card("G", 10.0, "HAILEY REINZ")])
        p = data["items"][0]["participants"][0]
        assert p["name"] == "Hailey Reinz"
        assert p["name_on_screen_match"] == "phonetic"
        old = _run(items, [_card("G", 10.0, "HAILEY REINZ")], phoneticNameMatch=False)
        assert old["items"][0]["participants"][0]["name"] == "Haylee Ryons"

    def test_refused_when_another_id_is_named_so(self):
        items, frames = _anchor_programme("HELLY RYNCH", other="Helly Rynch")
        data = _run(items, frames)
        for index in (1, 2, 3):
            p = _by_speaker(data, index)["A"]
            assert p["name"] == "Haylee Ryons"
            assert "name_on_screen" not in p
        assert data["merge_counts"]["phonetic_refused"] == 1
        assert data["phonetic_bindings"] == []

    def test_refused_when_another_id_has_that_card(self):
        items, frames = _anchor_programme("HELLY RYNCH", other_card="HELLY RYNCH")
        data = _run(items, frames)
        assert _by_speaker(data, 1)["A"]["name"] == "Haylee Ryons"
        assert data["merge_counts"]["phonetic_refused"] == 1

    def test_a_sound_alike_guest_is_bound_when_nobody_else_holds_it(self):
        """The documented residual risk: visible as name_on_screen_match."""
        items, frames = _anchor_programme("HELLY RYNCH")
        p = _by_speaker(_run(items, frames), 1)["A"]
        assert p["name"] == "Helly Rynch"
        assert p["name_on_screen_match"] == "phonetic"

    def test_a_cross_turn_card_is_never_bound_by_sound(self):
        items = [
            _item(
                "00:00:00.000",
                "00:05:00.000",
                "interview",
                _p("G", "Haylee Ryons", "Haylee Ryons", 3),
            )
        ]
        data = _run(items, [_card("X", 10.0, "HAILEY REINZ")])
        p = data["items"][0]["participants"][0]
        assert p["name"] == "Haylee Ryons"
        assert "name_on_screen" not in p
        assert data["merge_counts"]["phonetic_matches"] == 0

    def test_switched_off_it_binds_nothing_by_sound(self):
        items, frames = _anchor_programme()
        got = _run(items, frames, **_OFF_1_5_0)
        # Asserts every key and counter the phonetic and card rules add is empty.
        _as_1_4_0(got)
        assert _by_speaker(got, 1)["A"]["name"] == "Haylee Ryons"


class TestPlacementOnParticipantIds:
    def _data(self):
        items = [
            _item(
                "00:00:00.000", "00:05:00.000", "interview", _p("S1", "Ed Fenwick", "Ed Fenwick", 3)
            )
        ]
        frames = [
            # Somebody else's caption on the participant's own voice.
            _card("S1", 10.0, "PAULA RICHARDSON"),
            # A captioned voice nobody lists as a participant.
            _card("S7", 20.0, "COREY WALDSTEIN"),
        ]
        return items, frames

    def test_a_card_on_a_participant_id_is_reported_not_placed(self):
        data = _run(*self._data())
        placed = data["items"][0]["on_screen_speakers"]
        assert [e["speaker_id"] for e in placed] == ["S7"]
        assert {u["speaker_id"] for u in data["on_screen_unmatched"]} == {"S1", "S7"}
        assert data["merge_counts"]["unmatched_not_placed"] == 1
        assert data["on_screen_placed"] == 1

    def test_switched_on_it_is_1_4_0(self):
        data = _run(*self._data(), placeOnParticipantIds=True)
        placed = data["items"][0]["on_screen_speakers"]
        assert [e["speaker_id"] for e in placed] == ["S1", "S7"]
        assert data["merge_counts"]["unmatched_not_placed"] == 0


_RULES = h.TitleRules(h._HONORIFICS, h._TITLE_WORDS)


class TestSplitTitle:
    @pytest.mark.parametrize("abbr", sorted(h._HONORIFICS))
    def test_every_abbreviation_with_and_without_a_dot(self, abbr):
        for title in (abbr.title() + ".", abbr.upper()):
            assert h._split_title(f"{title} Jane Doe", _RULES, _RULES.words) == (title, "Jane Doe")

    @pytest.mark.parametrize(
        ("name", "title", "rest"),
        [
            ("Rep.Bryce Donnelly", "Rep.", "Bryce Donnelly"),
            ("SEN.KACIE BRAND", "SEN.", "KACIE BRAND"),
            ("Sen. Kacie Brand", "Sen.", "Kacie Brand"),
            ("Sen. Warner", "Sen.", "Warner"),
            ("Speaker Dale Hendry", "Speaker", "Dale Hendry"),
            ("SENATOR TY SUTTON", "SENATOR", "TY SUTTON"),
            ("Judge Reinholt", "", "Judge Reinholt"),
            ("Mayor Addison", "", "Mayor Addison"),
            ("JUDGE", "", "JUDGE"),
            ("Sen.", "", "Sen."),
            ("Lt. Gov. Jane Doe", "Lt. Gov.", "Jane Doe"),
            ("Vice President Marguerite Okoye", "Vice President", "Marguerite Okoye"),
            ("Mary Major", "", "Mary Major"),
            ("Kim Ms", "", "Kim Ms"),
            ("Drew Barrington", "", "Drew Barrington"),
            ("Revis", "", "Revis"),
            ("R.T. Kessler", "", "R.T. Kessler"),
            ("  sen.   kacie   brand ", "sen.", "kacie brand"),
        ],
    )
    def test_the_rules(self, name, title, rest):
        assert h._split_title(name, _RULES, _RULES.words) == (title, rest)

    def test_no_title_words_keeps_full_words(self):
        assert h._split_title("Speaker Dale Hendry", _RULES, frozenset()) == (
            "",
            "Speaker Dale Hendry",
        )

    def test_1_4_0_rules_never_report_a_title(self):
        old = h.TitleRules(h._HONORIFICS_1_4_0, (), split=False)
        assert h._title_and_name("Rep.Bryce Donnelly", old) == ("", "Rep.Bryce Donnelly")
        assert h._strip_honorific("JUDGE WAPNER", old) == "WAPNER"
        assert h._strip_honorific("JUDGE WAPNER", _RULES) == "JUDGE WAPNER"

    def test_non_strings_and_long_text_are_left(self):
        assert h._split_title(None, _RULES) == ("", "")
        long = "Sen. " + "x" * 300
        assert h._split_title(long, _RULES) == ("", long)


class TestTitlesThroughTheMerge:
    def test_a_promoted_card_loses_its_title(self):
        items = [
            _item(
                "00:00:00.000",
                "00:05:00.000",
                "interview",
                _p("S", "Bryce Donnell", "Bryce Donnell", 3),
            )
        ]
        data = _run(items, [_card("S", 10.0, "Rep.Bryce Donnelly")])
        p = data["items"][0]["participants"][0]
        assert p["name"] == "Bryce Donnelly"
        assert p["name_title"] == "Rep."
        assert p["name_on_screen"] == "Rep.Bryce Donnelly"
        assert data["merge_counts"]["titles_stripped"] == 1

    def test_a_titled_analysis_name_is_written_title_free(self):
        items = [
            _item("00:00:00.000", "00:05:00.000", "interview", _p("S", "Sen. Ty Sutton", None, 3))
        ]
        p = _run(items, [_card("S", 10.0, "TY SUTTON")])["items"][0]["participants"][0]
        assert p["name"] == "Ty Sutton"
        assert p["name_as_spoken"] == "Sen. Ty Sutton"
        assert p["name_title"] == "Sen."
        assert p["name_source"] == "lower_third"

    def test_a_placed_card_keeps_its_title_aside(self):
        items = [_item("00:00:00.000", "00:05:00.000", "clip")]
        data = _run(items, [_card("S9", 10.0, "GOV. KIRSTY NOLAN")])
        entry = data["items"][0]["on_screen_speakers"][0]
        assert entry["name"] == "Kirsty Nolan"
        assert entry["name_title"] == "Gov."
        assert entry["name_on_screen"] == "GOV. KIRSTY NOLAN"

    def test_switched_off_titles_are_1_4_0(self):
        items = [
            _item(
                "00:00:00.000",
                "00:05:00.000",
                "interview",
                _p("S", "Kacie Brand", "Kacie Brand", 3),
            )
        ]
        data = _run(items, [_card("S", 10.0, "Sen. Kacie Brand")], stripCardTitles=False)
        p = data["items"][0]["participants"][0]
        assert p["name"] == "Sen. Kacie Brand"
        assert "name_title" not in p


class TestConfirmation:
    def _items(self):
        return [
            _item(
                "00:00:00.000",
                "00:05:00.000",
                "interview",
                _p("S", "Kacie Brand", "Kacie Brand", 3),
            )
        ]

    def test_an_equal_card_records_its_origin_and_title_never_the_name(self):
        data = _run(self._items(), [_card("S", 10.0, "Sen. Kacie Brand")])
        p = data["items"][0]["participants"][0]
        assert p["name"] == "Kacie Brand"
        assert p["name_source"] == "lower_third"
        assert p["name_title"] == "Sen."
        assert "name_on_screen_match" not in p
        assert data["merge_counts"]["names_confirmed"] == 1

    def test_switched_off(self):
        data = _run(self._items(), [_card("S", 10.0, "KACIE BRAND")], confirmNamesFromCards=False)
        p = data["items"][0]["participants"][0]
        assert p["name"] == "Kacie Brand"
        assert "name_source" not in p
        assert data["merge_counts"]["names_confirmed"] == 0


def _cues(*rows):
    return [{"start_time": s, "end_time": s, "speaker_id": sp} for s, sp in rows]


class TestSilentParticipants:
    def _items(self):
        return [
            _item(
                "00:00:00.000",
                "00:01:00.000",
                "interview",
                _p("A", "Tessa Holden", "Tessa Holden", 1),
                _p("H", "Averill Tang", "Averill Tang", 2),
                _p("U"),
            ),
            _item(
                "00:01:00.000",
                "00:02:00.000",
                "interview",
                _p("H", "Averill Tang", "Averill Tang", 9),
            ),
        ]

    _CUES = _cues(("00:00:01.000", "A"), ("00:00:30.000", "A"), ("00:01:05.000", "H"))

    def test_an_announced_voice_becomes_a_mention(self):
        data = _run(self._items(), [], cues=json.dumps(self._CUES))
        first = data["items"][0]
        assert [p["speaker_id"] for p in first["participants"]] == ["A"]
        assert first["mentioned_people"] == [
            {
                "name": "Averill Tang",
                "name_as_spoken": "Averill Tang",
                "name_evidence_start_time": None,
                "name_spelling_corrected": None,
                "role": None,
                "affiliation": None,
                "moved_from": "participants",
            }
        ]
        assert [p["speaker_id"] for p in data["items"][1]["participants"]] == ["H"]
        assert data["silent_participants"] == [
            {"item": 0, "speaker_id": "H", "name": "Averill Tang"},
            {"item": 0, "speaker_id": "U", "name": None},
        ]
        assert data["merge_counts"]["silent_participants_moved"] == 2

    def test_a_listed_mention_is_not_repeated(self):
        items = self._items()
        items[0]["mentioned_people"] = [{"name": "Averill Tang"}]
        data = _run(items, [], cues=self._CUES)
        assert data["items"][0]["mentioned_people"] == [{"name": "Averill Tang"}]

    def test_no_cues_or_switched_off_moves_nothing(self):
        for config in ({}, {"cues": self._CUES, "moveSilentParticipants": False}):
            data = _run(self._items(), [], **config)
            assert len(data["items"][0]["participants"]) == 3
            assert data["merge_counts"]["silent_participants_moved"] == 0
            assert data["merge_counts"]["cues_unusable"] == 0

    @pytest.mark.parametrize("cues", ["not json", "{}", json.dumps([{"text": "hi"}])])
    def test_unusable_cues_turn_the_rule_off_and_warn(self, cues, caplog):
        with caplog.at_level(logging.WARNING):
            data = _run(self._items(), [], cues=cues)
        assert len(data["items"][0]["participants"]) == 3
        assert data["merge_counts"]["cues_unusable"] == 1
        assert "MERGE_ONSCREEN_CUES_UNUSABLE" in caplog.text

    def test_a_silent_id_never_counts_toward_a_presenter(self):
        items = [
            _item(
                f"00:0{i}:00.000",
                f"00:0{i}:59.000",
                "interview",
                _p("A", "Anna"),
                _p("Q", "Quiet One"),
            )
            for i in range(3)
        ]
        cues = _cues(*[(f"00:0{i}:10.000", "A") for i in range(3)])
        data = _run(items, [], cues=cues)
        assert [s["speaker_id"] for s in data["presenters"]["speakers"]] == ["A"]


class TestItemLocalCards:
    def _data(self):
        items = [
            _item(
                "00:00:00.000",
                "00:05:00.000",
                "interview",
                _p("A", "Tessa Holden", "Tessa Holden", 1),
                _p("S4"),
            ),
            _item("00:05:00.000", "00:10:00.000", "clip"),
        ]
        frames = [_card("S4", t, "CLARISSE VALDERMOOR") for t in (66.0, 70.0, 75.0)]
        frames += [_card("S4", 300.0 + t, "RHONA REEDER") for t in range(8)]
        return items, frames

    def test_a_nameless_slot_binds_its_own_items_card(self):
        data = _run(*self._data())
        p = _by_speaker(data, 0)["S4"]
        assert p["name"] == "Clarisse Valdermoor"
        assert p["name_on_screen"] == "CLARISSE VALDERMOOR"
        assert p["name_on_screen_verified"] is False
        assert data["merge_counts"]["item_local_bound"] == 1

    def test_switched_off_the_asset_majority_names_it(self):
        data = _run(*self._data(), itemLocalCards=False)
        assert _by_speaker(data, 0)["S4"]["name"] == "Rhona Reeder"


class TestClipSpeakersJoin:
    def _items(self, kind="interview"):
        item = _item(
            "00:00:00.000",
            "00:05:00.000",
            kind,
            _p("A", "Hailey Reinz", "Hailey Reinz", 1),
            _p("B", "Tom Bertrand", "Tom Bertrand", 2),
        )
        item["mentioned_people"] = [{"name": "Anton Blinkov"}, {"name": "Edmund Calloway"}]
        return [item]

    def _frames(self, n=2):
        return [_card("S9", 100.0 + 4 * i, "SEC. ANTON BLINKOV") for i in range(n)]

    def test_a_captioned_voice_in_an_interview_is_a_participant(self):
        data = _run(self._items(), self._frames())
        p = _by_speaker(data, 0)["S9"]
        assert p == {
            "speaker_id": "S9",
            "name": "Anton Blinkov",
            "name_on_screen": "SEC. ANTON BLINKOV",
            "name_source": "lower_third",
            "name_on_screen_origin": "own_turn",
            "name_on_screen_verified": False,
            "name_origin": "on_screen_card",
            "name_title": "Sec.",
        }
        assert data["items"][0]["mentioned_people"] == [{"name": "Edmund Calloway"}]
        assert "on_screen_speakers" not in data["items"][0]
        assert data["merge_counts"]["clip_speakers_joined"] == 1
        assert data["on_screen_placed"] == 0

    @pytest.mark.parametrize(
        ("items_kind", "frames", "config"),
        [
            ("clip", 2, {}),
            ("interview", 1, {}),
            ("interview", 2, {"joinItemKinds": []}),
            ("interview", 2, {"cues": _cues(("00:00:10.000", "A"))}),
        ],
        ids=["clip-item", "one-frame", "switched-off", "no-cue-in-item"],
    )
    def test_otherwise_it_is_placed_as_before(self, items_kind, frames, config):
        data = _run(self._items(items_kind), self._frames(frames), **config)
        assert "S9" not in _by_speaker(data, 0)
        assert [e["speaker_id"] for e in data["items"][0]["on_screen_speakers"]] == ["S9"]
        assert data["merge_counts"]["clip_speakers_joined"] == 0

    def test_with_a_cue_in_the_item_it_joins(self):
        cues = _cues(("00:00:10.000", "A"), ("00:01:41.000", "S9"))
        data = _run(self._items(), self._frames(), cues=cues)
        assert _by_speaker(data, 0)["S9"]["name"] == "Anton Blinkov"

    def test_a_person_known_on_another_id_never_joins(self):
        items = self._items()
        items.append(
            _item("00:05:00.000", "00:10:00.000", "interview", _p("C", "Jane Roe", "Jane Roe", 5))
        )
        frames = [_card("S9", 100.0 + i, "JANE ROE") for i in range(2)]
        frames += [_card("S9", 400.0 + i, "JOHN DOE") for i in range(3)]
        data = _run(items, frames)
        # Item 0's own frames name Jane Roe, who speaks on C: placed, never joined.
        assert "S9" not in _by_speaker(data, 0)
        assert [e["name"] for e in data["items"][0]["on_screen_speakers"]] == ["John Doe"]
        # Item 1's own frames name John Doe, known nowhere else: he joins there.
        assert _by_speaker(data, 1)["S9"]["name"] == "John Doe"
        assert data["merge_counts"]["clip_speakers_joined"] == 1


class TestConfigValidation150:
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("phoneticNameMatch", "yes"),
            ("placeOnParticipantIds", 1),
            ("stripCardTitles", None),
            ("confirmNamesFromCards", "false"),
            ("moveSilentParticipants", 0),
            ("itemLocalCards", "on"),
            ("titleWords", "speaker"),
            ("titleWords", ["speaker", ""]),
            ("joinItemKinds", "interview"),
            ("cueStartField", ""),
            ("cueSpeakerField", 3),
        ],
    )
    def test_a_wrong_type_is_fatal_and_named(self, key, value):
        with pytest.raises(ValueError, match=key):
            _run([], [], **{key: value})


class TestSampleEveningRelease150:
    """The example programme under 1.5.0: the phonetic binding changes nothing, and the four captioned clip voices
    of items 8 and 9 join their interviews."""

    def test_no_binding_needed_the_phonetic_rule(self):
        data = _run_real()
        for item in data["items"]:
            for p in item["participants"]:
                assert "name_on_screen_match" not in p
        assert data["phonetic_bindings"] == []

    def test_the_clip_voices_join_items_8_and_9(self):
        data = _run_real()
        for index, people in _JOINED.items():
            got = _by_speaker(data, index)
            for speaker, name in people.items():
                assert got[speaker]["name"] == name
        assert _by_speaker(data, 8)["SPEAKER_09"]["name_title"] == "Sec."
        assert data["merge_counts"]["clip_speakers_joined"] == 4
        assert data["on_screen_placed"] == 3

    def test_dale_hendry_stays_on_screen_in_items_2_and_7(self):
        data = _run_real()
        for index, frames in ((2, 2), (7, 1)):
            [entry] = data["items"][index]["on_screen_speakers"]
            assert (entry["name"], entry["name_title"], entry["frame_count"]) == (
                "Dale Hendry",
                "Rep.",
                frames,
            )


class TestRv5pmEp02:
    """The second example programme (fixtures/sample_5pm_ep02.json)."""

    def test_the_fixture_is_the_example_programme(self):
        fx = _rv()
        assert fx["source"]["merge_config"] == _BODY_CONFIG
        assert len(fx["frames"]) == 49
        assert [
            i for i, it in enumerate(fx["analysis"]["items"]) if it["kind"] == "interview"
        ] == list(_RV_INTERVIEWS)
        text = json.dumps(fx)
        assert "web_sources" not in text and '"text"' not in text

    def test_every_later_rule_off_reproduces_the_earlier_output(self):
        """The earlier output's participants and placements, from this handler with every
        rule the run predates switched off."""
        fx = _rv()
        out = _as_1_4_0(
            _run(fx["analysis"]["items"], fx["frames"], **{**_BODY_CONFIG, **_OFF_1_5_0})
        )
        fields = list(fx["merge_1_4_0"][1][0])
        got = [[{k: p.get(k) for k in fields} for p in it["participants"]] for it in out["items"]]
        assert got == fx["merge_1_4_0"]
        placed = [
            [
                {k: e.get(k) for k in ("speaker_id", "name", "name_on_screen")}
                for e in it.get("on_screen_speakers") or []
            ]
            for it in out["items"]
        ]
        assert placed == fx["merge_1_4_0_placed"]

    def test_1_4_0_split_the_anchor(self):
        fx = _rv()
        assert {
            p["name"] for it in fx["merge_1_4_0"] for p in it if p["speaker_id"] == "SPEAKER_00"
        } == {"Haylee Ryons"}
        assert fx["merge_1_4_0_placed"][11] == [
            {"speaker_id": "SPEAKER_00", "name": "Hailey Reinz", "name_on_screen": "HAILEY REINZ"}
        ]

    @pytest.mark.parametrize("cues", [False, True], ids=["no-cues", "with-cues"])
    def test_the_anchor_is_hailey_reinz_in_every_interview(self, cues):
        extra = {"cues": json.dumps(_rv()["cues"])} if cues else {}
        data = _run_rv(**extra)
        for index in _RV_INTERVIEWS:
            p = _by_speaker(data, index)["SPEAKER_00"]
            assert p["name"] == "Hailey Reinz", index
            assert p["name_as_spoken"] == "Haylee Ryons"
            assert p["name_on_screen"] == "HAILEY REINZ"
            assert p["name_on_screen_origin"] == "own_turn"
            assert p["name_on_screen_match"] == "phonetic"
        for item in data["items"]:
            for entry in item.get("on_screen_speakers") or []:
                assert entry["speaker_id"] != "SPEAKER_00"
                assert "".join(entry["name"].casefold().split()) != "haileyreinz"
        assert data["phonetic_bindings"][0]["items"] == list(_RV_INTERVIEWS)
        assert data["presenters"]["speakers"][0]["name"] == "Hailey Reinz"
        assert data["merge_counts"]["silent_participants_moved"] == 0

    def test_tom_bertrand_is_unchanged(self):
        data = _run_rv()
        seen = 0
        for item in data["items"]:
            for p in item["participants"]:
                if p["speaker_id"] == "SPEAKER_01":
                    seen += 1
                    assert (p["name"], p["name_as_spoken"], p["name_on_screen_origin"]) == (
                        "Tom Bertrand",
                        "Tom Bertram",
                        "cross_turn",
                    )
                    assert "name_on_screen_match" not in p
        assert seen == 6

    def test_titles_leave_the_names(self):
        data = _run_rv()
        brand = _by_speaker(data, 4)["SPEAKER_06"]
        assert (brand["name"], brand["name_title"], brand["name_on_screen"]) == (
            "Kacie Brand",
            "Sen.",
            "Sen. Kacie Brand",
        )
        donalds = _by_speaker(data, 11)["SPEAKER_14"]
        assert (donalds["name"], donalds["name_title"]) == ("Bryce Donnelly", "Rep.")
        titles = {a.rstrip(".").casefold() for a in h._HONORIFICS} | set(h._TITLE_WORDS)
        for item in data["items"]:
            for p in item["participants"]:
                head = (p.get("name") or "").split(" ")[0].split(".")[0].casefold()
                assert head not in titles, p["name"]

    def test_the_card_organisations_are_still_promoted_and_filled(self):
        data = _run_rv()
        people = _by_speaker(data, 10)
        zanni = people["SPEAKER_12"]
        assert (zanni["name"], zanni["affiliation"], zanni["affiliation_as_spoken"]) == (
            "Joanne Shelari Zanni",
            "Orla University",
            "Orlia University",
        )
        assert people["SPEAKER_13"]["affiliation"] == "Ashcourt Capital"
        assert people["SPEAKER_13"]["affiliation_source"] == "lower_third"

    def test_the_clip_speakers_stay_placed_in_item_6(self):
        fx = _rv()
        data = _run_rv()
        placed = [
            {k: e.get(k) for k in ("speaker_id", "name", "name_on_screen")}
            for e in data["items"][6]["on_screen_speakers"]
        ]
        assert placed == fx["merge_1_4_0_placed"][6]
        assert [e["name_title"] for e in data["items"][6]["on_screen_speakers"]] == [
            "Rep.",
            "Gov.",
            "Gov.",
        ]
        assert data["on_screen_placed"] == 3

    def test_filled_slots_never_claim_transcript_evidence(self):
        data = _run_rv(cues=_rv()["cues"])
        for item in data["items"]:
            for p in item["participants"]:
                if p.get("name_origin"):
                    assert p.get("name_as_spoken") is None
                    assert p.get("name_evidence_sentence_id") is None
                    assert p.get("name_evidence_start_time") is None


# ---------------------------------------------------------------------------
# 1.6.0: interview boundaries from the transcript cues
# ---------------------------------------------------------------------------

#: Five example partitions (normalize-partition items) with their cues and the rule
#: log expected for them.
_REFINE = _HERE / "fixtures" / "refine_cases.json"
_REFINE_CASES = {c["name"]: c for c in json.loads(_REFINE.read_text())["cases"]}

#: The block the agentcore lower-third pipeline declares (every default spelt out).
_BLOCK = {
    "enabled": True,
    "leadInSeconds": 45,
    "tailSeconds": 30,
    "presenterShare": 0.6,
    "minGuestTurns": 2,
    "closingWords": ["thank"],
}

#: n_normalize_partition's segmentItems in the agentcore lower-third pipeline.
_SEGMENT_SPEC = {
    "onlyWhen": {"path": "kind", "equals": ["interview"]},
    "labelPath": "boundary_reason",
}

_RULE_COUNTS = ("lead_in", "tail", "turn_snap", "guest_change", "closing_thanks")


def _run_case(name, **overrides):
    case = _REFINE_CASES[name]
    config = {**_BODY_CONFIG, "cues": json.dumps(case["cues"]), **overrides}
    return _run(case["items"], [], **config)


def _refined_case(name, **block):
    return _run_case(name, refineBoundaries={**_BLOCK, **block})


def _tc(seconds):
    minutes, rest = divmod(round(seconds, 3), 60)
    return f"00:{int(minutes):02d}:{rest:06.3f}"


class _Programme:
    """A synthetic partition: items laid end to end, 0.5 s apart, each spanning its cues.

    A turn is ``(speaker, seconds)`` or ``(speaker, seconds, text)``. An interview lists
    every voice it hears as a participant unless ``participants`` is given.
    """

    def __init__(self):
        self.t = 0.0
        self.items = []
        self.cues = []

    def item(self, kind, *turns, participants=None, **extra):
        if self.items:
            self.t += 0.5
        start = self.t
        for turn in turns:
            cue = {
                "start_time": _tc(self.t),
                "end_time": _tc(self.t + turn[1]),
                "speaker_id": turn[0],
            }
            if len(turn) > 2:
                cue["text"] = turn[2]
            self.cues.append(cue)
            self.t += turn[1]
        item = {"kind": kind, "start_time": _tc(start), "end_time": _tc(self.t), **extra}
        if participants is None and kind == "interview":
            participants = sorted({t[0] for t in turns})
        if participants is not None:
            item["participants"] = [{"speaker_id": s, "name": f"Person {s}"} for s in participants]
        self.items.append(item)
        return self

    def run(self, **block):
        config = {
            **_BODY_CONFIG,
            "cues": json.dumps(self.cues),
            "refineBoundaries": {**_BLOCK, **block},
        }
        return _run(self.items, [], **config)


def _rules(out):
    return [r["rule"] for r in out["refined"]]


def _lead_in_programme(kind="untyped", seconds=10, voices=("A",), before=None):
    """Title, [before], the candidate item, an interview, a long closing monologue."""
    p = _Programme().item("programme_frame", ("A", 20))
    if before:
        p.item(before, ("B", 10))
    p.item(kind, *[(v, seconds / len(voices)) for v in voices])
    p.item("interview", ("A", 15), ("G", 30), ("A", 10), ("G", 30))
    p.item("monologue", ("A", 60))
    return p


def _tail_programme(seconds=20, last=False):
    """Title, an interview, a single-voice item of the guest, [a long monologue]."""
    p = _Programme().item("programme_frame", ("A", 20))
    p.item("interview", ("A", 15), ("G", 30), ("A", 10), ("G", 30))
    p.item("untyped", ("G", seconds))
    if not last:
        p.item("monologue", ("A", 60))
    return p


def _guest_change_programme(second_guest_turns=2):
    """One interview whose guest changes halfway, then two more, monologues between."""
    second = [("A", 5), ("G2", 10)] + (
        [("A", 5), ("G2", 10)] if second_guest_turns == 2 else [("G2", 10)]
    )
    p = _Programme().item("programme_frame", ("A", 20))
    p.item(
        "interview",
        ("A", 5),
        ("G1", 10),
        ("A", 5),
        ("G1", 10),
        *second,
        mentioned_people=[{"name": "Undated Person"}],
        locations=[{"name": "Undated Place"}],
    )
    for guest in ("G3", "G4"):
        p.item("monologue", ("A", 60))
        p.item("interview", ("A", 5), (guest, 10), ("A", 5), (guest, 10))
    p.item("monologue", ("A", 60))
    return p


def _closing_programme(thanks="Thank you very much.", after="monologue", last=False):
    """An interview, then a long ``after`` item the presenter opens with the thanks, then
    (unless ``last``) the closing summary."""
    p = _Programme().item("programme_frame", ("A", 20))
    p.item("interview", ("A", 15), ("G", 30), ("A", 10), ("G", 30))
    p.item(after, ("A", 2, thanks), ("A", 50))
    if not last:
        p.item("monologue", ("A", 60))
    return p


class TestRefineCases:
    """The node reproduces the expected rule log on the five example partitions."""

    @pytest.mark.parametrize("name", sorted(_REFINE_CASES))
    def test_the_refined_log_is_the_measured_one(self, name):
        out = _refined_case(name)
        assert out["refined"] == _REFINE_CASES[name]["expected_refined"]
        counts = out["merge_counts"]["boundaries_refined"]
        assert set(counts) == set(_RULE_COUNTS)
        assert counts == {r: _rules(out).count(r) for r in _RULE_COUNTS}

    def test_the_1_4_0_run(self):
        out = _refined_case("sample-show-1.4.0-run")
        by_rule = {}
        for r in out["refined"]:
            by_rule.setdefault(r["rule"], []).append(r)
        assert [r["from"]["start_time"] for r in by_rule["lead_in"]] == ["00:12:42.347"]
        assert by_rule["lead_in"][0]["to"] == "00:13:03.939"
        assert [r["from"]["start_time"] for r in by_rule["tail"]] == ["00:19:26.108"]
        assert by_rule["tail"][0]["to"] == "00:15:16.256"
        assert [(r["from"], r["to"]) for r in by_rule["turn_snap"]] == [
            ("00:28:37.644", "00:29:31.182")
        ]
        assert [r["from"] for r in by_rule["closing_thanks"]] == [
            "00:04:13.348",
            "00:19:33.460",
            "00:29:31.182",
            "00:35:41.576",
        ]
        assert "guest_change" not in by_rule
        assert sum(1 for it in out["items"] if it["kind"] == "interview") == 12

    def test_the_1_3_0_run_takes_the_houthi_set_up(self):
        out = _refined_case("sample-show-1.3.0-run")
        assert {"start_time": "00:15:16.256", "end_time": "00:15:54.911"} in [
            r["from"] for r in out["refined"] if r["rule"] == "lead_in"
        ]

    def test_replay_4_splits_at_the_guest_change(self):
        out = _refined_case("sample-show-replay4-medium")
        [split] = [r for r in out["refined"] if r["rule"] == "guest_change"]
        assert split == {
            "rule": "guest_change",
            "from": {"start_time": "00:26:28.213", "end_time": "00:35:56.860"},
            "to": "00:29:31.242",
        }
        interviews = [it for it in out["items"] if it["kind"] == "interview"]
        assert len(interviews) == 11
        assert "00:35:56.860" in [it["end_time"] for it in interviews]

    @pytest.mark.parametrize("name", ["rv", "sample_evening"])
    def test_a_programme_the_rules_leave_alone_is_unchanged(self, name):
        out = _refined_case(name)
        assert out["refined"] == []
        assert out["items"] == _run_case(name)["items"]


class TestRefineGuards:
    """What the rules never do, on small synthetic programmes."""

    def test_a_short_set_up_joins_the_interview(self):
        p = _lead_in_programme()
        out = p.run()
        assert out["refined"] == [
            {
                "rule": "lead_in",
                "from": {
                    "start_time": p.items[1]["start_time"],
                    "end_time": p.items[1]["end_time"],
                },
                "to": p.items[2]["start_time"],
            }
        ]
        assert [it["kind"] for it in out["items"]] == ["programme_frame", "interview", "monologue"]
        assert out["items"][1]["start_time"] == p.items[1]["start_time"]

    def test_the_first_item_with_speech_is_never_absorbed(self):
        p = _Programme().item("untyped", ("A", 10))
        p.item("interview", ("A", 15), ("G", 30), ("A", 10), ("G", 30))
        p.item("monologue", ("A", 60))
        assert p.run()["refined"] == []

    def test_the_last_item_with_speech_is_never_absorbed(self):
        assert _tail_programme(last=True).run()["refined"] == []

    @pytest.mark.parametrize("kind", ["programme_frame", "clip"])
    def test_a_programme_frame_or_a_clip_is_never_absorbed(self, kind):
        assert _lead_in_programme(kind=kind).run()["refined"] == []

    def test_an_item_right_after_a_clip_is_never_absorbed(self):
        assert _lead_in_programme(before="clip").run()["refined"] == []

    def test_a_lead_in_over_45_seconds_is_not_absorbed(self):
        assert _rules(_lead_in_programme(seconds=44).run()) == ["lead_in"]
        assert _lead_in_programme(seconds=46).run()["refined"] == []
        assert _rules(_lead_in_programme(seconds=46).run(leadInSeconds=50)) == ["lead_in"]

    def test_a_tail_over_30_seconds_is_not_absorbed(self):
        assert _rules(_tail_programme(seconds=29).run()) == ["tail"]
        assert _tail_programme(seconds=31).run()["refined"] == []

    def test_a_two_voice_untyped_item_is_not_absorbed(self):
        assert _lead_in_programme(voices=("A", "G")).run()["refined"] == []

    def test_a_guest_change_splits_the_interview(self):
        p = _guest_change_programme()
        out = p.run()
        assert _rules(out) == ["guest_change"]
        # The cut is right after the first guest's last cue: the presenter opens part two.
        g1_end = [c for c in p.cues if c["speaker_id"] == "G1"][-1]["end_time"]
        first, second = out["items"][1], out["items"][2]
        assert first["end_time"] == g1_end
        assert second["start_time"] == out["refined"][0]["to"]
        assert second["start_time"] == p.cues[5]["start_time"]
        assert [x["speaker_id"] for x in first["participants"]] == ["A", "G1"]
        assert [x["speaker_id"] for x in second["participants"]] == ["A", "G2"]

    def test_a_clip_turn_never_splits(self):
        # The second guest speaks once (two cues, one turn): a played-in clip.
        assert _guest_change_programme(second_guest_turns=1).run()["refined"] == []

    def test_the_closing_thanks_close_the_interview(self):
        p = _closing_programme()
        out = p.run()
        assert out["refined"] == [
            {"rule": "closing_thanks", "from": p.items[1]["end_time"], "to": p.cues[5]["end_time"]}
        ]
        assert out["items"][1]["end_time"] == p.cues[5]["end_time"]
        assert out["items"][2]["start_time"] == p.cues[6]["start_time"]

    def test_the_closing_thanks_never_leave_a_clip(self):
        assert _closing_programme(after="clip").run()["refined"] == []

    def test_the_closing_thanks_never_leave_the_closing_summary(self):
        assert _closing_programme(last=True).run()["refined"] == []

    def test_the_closing_thanks_never_leave_the_opening_headlines(self):
        # An interview item with no speech before the headlines: the only way rule f could
        # reach the first item with speech.
        p = _Programme().item("interview", participants=[])
        p.item("programme_frame", ("A", 2, "Thank you for joining us."), ("A", 30))
        p.item("interview", ("A", 15), ("G", 30), ("A", 10), ("G", 30))
        p.item("monologue", ("A", 60))
        assert p.run()["refined"] == []

    def test_a_break_tease_gives_up_the_closing_thanks(self):
        # A break tease after the thanks, as at two points of the example programme.
        assert _rules(_closing_programme(after="programme_frame").run()) == ["closing_thanks"]

    def test_the_closing_thanks_add_no_participant_to_a_report(self):
        # A correspondent's report the presenter never speaks in: her thanks close it,
        # but she does not become its participant (the cross rule).
        p = _Programme().item("programme_frame", ("A", 20))
        p.item("interview", ("A", 15), ("G", 30), ("A", 10), ("G", 30))
        p.item("interview", ("C", 40))
        p.item("monologue", ("A", 2, "And we thank you for that update."), ("A", 50))
        p.item("monologue", ("A", 60))
        out = p.run()
        assert out["refined"] == [
            {"rule": "closing_thanks", "from": p.items[2]["end_time"], "to": p.cues[6]["end_time"]}
        ]
        report = out["items"][2]
        assert report["end_time"] == p.cues[6]["end_time"]
        assert [x["speaker_id"] for x in report["participants"]] == ["C"]

    def test_closing_words_empty_disables_the_closing_thanks(self):
        assert _closing_programme().run(closingWords=[])["refined"] == []
        assert _closing_programme("Right, the markets.").run()["refined"] == []
        assert _rules(_closing_programme("Grazie mille.").run(closingWords=["grazie"])) == [
            "closing_thanks"
        ]

    def test_no_rule_moves_a_cue_between_the_two_speaker_01_guests(self):
        # On the 1.4.0 run SPEAKER_01 is Averill Tang in one interview and Priti Mehra in
        # the next two. Rule a, the only one with a name guard, is not shipped; c, d, g
        # and f must not move one guest's cue into the other's interview.
        case = _REFINE_CASES["sample-show-1.4.0-run"]
        out = _refined_case("sample-show-1.4.0-run")
        guests = ("Averill Tang", "Priti Mehra")

        def owner(items, at):
            for it in items:
                if it["kind"] != "interview":
                    continue
                if not h._seconds(it["start_time"]) <= at <= h._seconds(it["end_time"]):
                    continue
                for p in it.get("participants") or []:
                    if p["speaker_id"] == "SPEAKER_01" and p.get("name") in guests:
                        return p["name"]
            return None

        seen = []
        for cue in case["cues"]:
            at = h._seconds(cue["start_time"])
            if cue["speaker_id"] != "SPEAKER_01":
                continue
            before = owner(case["items"], at)
            if before is None:
                continue
            seen.append(before)
            assert owner(out["items"], at) == before, cue["start_time"]
        assert set(seen) == set(guests)

    def test_without_cues_the_rules_are_off(self):
        case = _REFINE_CASES["sample-show-1.4.0-run"]
        out = _run(case["items"], [], **{**_BODY_CONFIG, "refineBoundaries": dict(_BLOCK)})
        assert out["refined"] == []
        assert out["merge_counts"]["boundaries_refined"] == dict.fromkeys(_RULE_COUNTS, 0)
        bad = _run(
            case["items"], [], **{**_BODY_CONFIG, "cues": "not json", "refineBoundaries": {}}
        )
        assert bad["refined"] == [] and bad["merge_counts"]["cues_unusable"] == 1


class TestMovesWithTheCues:
    def test_mentions_move_with_their_evidence(self):
        p = _closing_programme()
        p.items[2]["mentioned_people"] = [
            {"name": "Thanked Guest", "name_evidence_start_time": p.cues[5]["start_time"]},
            {"name": "Later Person", "name_evidence_start_time": p.cues[6]["start_time"]},
        ]
        p.items[2]["mentioned_organizations"] = [
            {"name": "Thanked Org", "name_evidence_start_time": p.cues[5]["start_time"]}
        ]
        out = p.run()
        interview, after = out["items"][1], out["items"][2]
        assert [m["name"] for m in interview["mentioned_people"]] == ["Thanked Guest"]
        assert [m["name"] for m in interview["mentioned_organizations"]] == ["Thanked Org"]
        assert [m["name"] for m in after["mentioned_people"]] == ["Later Person"]
        assert after["mentioned_organizations"] == []

    def test_a_participant_left_without_cues_is_removed(self):
        # Interview B opens with the last answer of interview A's guest G1 (rule d).
        p = _Programme().item("programme_frame", ("A", 20))
        p.item("interview", ("A", 5), ("G1", 10), ("A", 5), ("G1", 10))
        p.item("interview", ("G1", 4), ("A", 5), ("G2", 10), ("A", 5), ("G2", 10))
        p.items[2]["mentioned_people"] = [
            {"name": "Said By G1", "name_evidence_start_time": p.cues[5]["start_time"]}
        ]
        for guest in ("G3", "G4"):
            p.item("monologue", ("A", 60))
            p.item("interview", ("A", 5), (guest, 10), ("A", 5), (guest, 10))
        p.item("monologue", ("A", 60))
        out = p.run()
        assert out["refined"] == [
            {"rule": "turn_snap", "from": p.items[2]["start_time"], "to": p.cues[5]["end_time"]}
        ]
        a, b = out["items"][1], out["items"][2]
        assert a["end_time"] == p.cues[5]["end_time"]
        assert b["start_time"] == p.cues[6]["start_time"]
        assert [x["speaker_id"] for x in a["participants"]] == ["A", "G1"]
        assert [x["speaker_id"] for x in b["participants"]] == ["A", "G2"]
        assert [m["name"] for m in a["mentioned_people"]] == ["Said By G1"]
        assert all(m.get("moved_from") != "participants" for m in b["mentioned_people"])
        assert out["silent_participants"] == []

    def test_a_split_keeps_each_parts_evidence(self):
        p = _guest_change_programme()
        cut = p.cues[5]["start_time"]
        p.items[1]["mentioned_people"] = [
            {"name": "Early Person", "name_evidence_start_time": p.cues[2]["start_time"]},
            {"name": "Undated Person"},
            {"name": "Late Person", "name_evidence_start_time": cut},
        ]
        p.items[1]["locations"] = [
            {"name": "Late Place", "evidence_start_time": p.cues[7]["start_time"]},
            {"name": "Undated Place"},
        ]
        out = p.run()
        first, second = out["items"][1], out["items"][2]
        assert [m["name"] for m in first["mentioned_people"]] == ["Early Person", "Undated Person"]
        assert [m["name"] for m in second["mentioned_people"]] == ["Late Person"]
        assert [m["name"] for m in first["locations"]] == ["Undated Place"]
        assert [m["name"] for m in second["locations"]] == ["Late Place"]


def _normalize_partition():
    path = _HERE.parents[2] / "normalize-partition" / "1.0.0" / "src" / "handler.py"
    spec = importlib.util.spec_from_file_location("normalize_partition_for_merge_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestSegmentItems:
    def test_rows_are_the_refined_interview_spans(self):
        out = _run_case(
            "sample-show-1.4.0-run", refineBoundaries=dict(_BLOCK), segmentItems=_SEGMENT_SPEC
        )
        interviews = [it for it in out["items"] if it["kind"] == "interview"]
        assert out["segment_item_count"] == len(out["segment_items"]) == len(interviews) == 12
        for row, it in zip(out["segment_items"], interviews, strict=True):
            start, end = h._seconds(it["start_time"]), h._seconds(it["end_time"])
            assert row["timeRange"]["start_time"] == {"value": start, "rate": 1}
            assert row["timeRange"]["duration"] == {"value": end - start, "rate": 1}
            assert row["payload"].get("label") == it.get("boundary_reason")

    @pytest.mark.parametrize("name", sorted(_REFINE_CASES))
    def test_unrefined_rows_are_normalize_partitions(self, name):
        items = _REFINE_CASES[name]["items"]
        want = _normalize_partition()._segment_items(items, _SEGMENT_SPEC, "start_time", "end_time")
        out = _run_case(name, segmentItems=_SEGMENT_SPEC)
        assert out["segment_items"] == want

    def test_absent_the_input_rows_pass_through(self):
        case = _REFINE_CASES["sample-show-1.4.0-run"]
        ninput = NodeInput(
            data={"items": copy.deepcopy(case["items"]), "segment_items": ["from normalize"]}
        )
        ninput.inputs = {}
        config = {
            **_BODY_CONFIG,
            "cues": json.dumps(case["cues"]),
            "refineBoundaries": dict(_BLOCK),
        }
        out = h.handler.__wrapped__(_ctx(config), ninput).data
        assert out["segment_items"] == ["from normalize"]
        assert "segment_item_count" not in out


def _default_runs():
    """(id, items, frames, config) for the default-off side-by-side."""
    fx = json.loads(_FIXTURE.read_text())
    rv = _rv()
    runs = [
        ("sample_evening", fx["analysis"]["items"], fx["frames"], dict(_BODY_CONFIG)),
        ("rv", rv["analysis"]["items"], rv["frames"], dict(_BODY_CONFIG)),
        (
            "sample-with-cues",
            rv["analysis"]["items"],
            rv["frames"],
            {**_BODY_CONFIG, "cues": json.dumps(rv["cues"])},
        ),
    ]
    for name, case in sorted(_REFINE_CASES.items()):
        runs.append((name, case["items"], [], {**_BODY_CONFIG, "cues": json.dumps(case["cues"])}))
    return runs


class TestRefineBoundariesIsOffByDefault:
    @pytest.mark.parametrize(
        ("items", "frames", "config"),
        [r[1:] for r in _default_runs()],
        ids=[r[0] for r in _default_runs()],
    )
    def test_no_block_and_enabled_false_agree(self, items, frames, config):
        want = _run_module(h, items, frames, config)
        off = {**config, "refineBoundaries": {**_BLOCK, "enabled": False}}
        assert _run_module(h, items, frames, off) == want
        assert (
            _run_module(h, items, frames, {**config, "refineBoundaries": {"enabled": False}})
            == want
        )


class TestConfigValidation160:
    @pytest.mark.parametrize(
        ("config", "named"),
        [
            ({"refineBoundaries": "yes"}, "refineBoundaries"),
            ({"refineBoundaries": []}, "refineBoundaries"),
            ({"refineBoundaries": {"enabled": "true"}}, "refineBoundaries.enabled"),
            ({"refineBoundaries": {"leadInSeconds": 0}}, "refineBoundaries.leadInSeconds"),
            ({"refineBoundaries": {"leadInSeconds": "45"}}, "refineBoundaries.leadInSeconds"),
            ({"refineBoundaries": {"leadInSeconds": True}}, "refineBoundaries.leadInSeconds"),
            ({"refineBoundaries": {"tailSeconds": -1}}, "refineBoundaries.tailSeconds"),
            ({"refineBoundaries": {"presenterShare": 0}}, "refineBoundaries.presenterShare"),
            ({"refineBoundaries": {"presenterShare": 1.5}}, "refineBoundaries.presenterShare"),
            ({"refineBoundaries": {"minGuestTurns": 0}}, "refineBoundaries.minGuestTurns"),
            ({"refineBoundaries": {"minGuestTurns": 1.5}}, "refineBoundaries.minGuestTurns"),
            ({"refineBoundaries": {"closingWords": "thank"}}, "refineBoundaries.closingWords"),
            ({"refineBoundaries": {"closingWords": [""]}}, "refineBoundaries.closingWords"),
            ({"refineBoundaries": {"closingWords": [3]}}, "refineBoundaries.closingWords"),
            ({"refineBoundaries": {"leadSeconds": 45}}, "refineBoundaries.leadSeconds"),
            (
                {"refineBoundaries": {"enabled": False, "tailSeconds": 0}},
                "refineBoundaries.tailSeconds",
            ),
            ({"segmentItems": "interview"}, "segmentItems"),
            ({"segmentItems": []}, "segmentItems"),
            ({"cueEndField": ""}, "cueEndField"),
            ({"cueTextField": 3}, "cueTextField"),
        ],
    )
    def test_malformed_config_is_fatal_and_named(self, config, named):
        with pytest.raises(ValueError, match=named.replace(".", r"\.")):
            _run([], [], **config)


# ---------------------------------------------------------------------------
# 1.7.0: participants who speak, party lines, spoken variants, two cards on one
# clip voice, a lane for the rest of the programme
# ---------------------------------------------------------------------------

#: Two example programmes: normalize items, the cues n_merge_onscreen reads (text only
#: where it holds "thank") and the frames.
_R22 = _HERE / "fixtures" / "closing_thanks_cases.json"
_R22_CASES = {c["name"]: c for c in json.loads(_R22.read_text())["cases"]}

#: n_merge_onscreen's 1.7.0 keys in news-interview-lower-third-agentcore-pipeline 1.6.0.
_PROGRAMME_SPEC = {
    "outputField": "programme_segment_items",
    "onlyWhen": {
        "path": "kind",
        "equals": ["programme_frame", "monologue", "clip", "untyped", "non_speech"],
    },
    "labelPath": "subject",
    "payloadPaths": {"storyType": "segment_label", "notes": "boundary_reason"},
    "payloadNames": {
        "people": ["mentioned_people", "on_screen_speakers"],
        "organizations": ["mentioned_organizations"],
        "locationsMentioned": ["locations"],
    },
}
_KEYS_1_7_0 = {
    "minParticipantSeconds": 2.0,
    "rejectPartyLines": True,
    "unifySpokenVariants": True,
    "placeEachCardPerson": True,
    "extraSegmentItems": [_PROGRAMME_SPEC],
}
_BLOCK_1_7_0 = {**_BLOCK, "closingWindowSeconds": 6.0}


def _r22(name, **overrides):
    case = _R22_CASES[name]
    config = {
        **_BODY_CONFIG,
        "cues": json.dumps(case["cues"]),
        "refineBoundaries": dict(_BLOCK),
        "segmentItems": _SEGMENT_SPEC,
        **overrides,
    }
    return _run(case["items"], case["frames"], **config)


def _r22_new(name, **overrides):
    return _r22(name, refineBoundaries=dict(_BLOCK_1_7_0), **{**_KEYS_1_7_0, **overrides})


def _parts(out, index):
    return {p["speaker_id"]: p for p in out["items"][index].get("participants") or []}


class TestBackchannelParticipants:
    """A non-presenter becomes a participant only when it really speaks."""

    def test_the_rv_handle_fills_are_taken_out(self):
        out = _r22_new("sample-1.5.0")
        assert out["backchannel_participants"] == [
            {"item": 4, "speaker_id": "SPEAKER_12", "name": None, "seconds": 0.4},
            {"item": 7, "speaker_id": "SPEAKER_06", "name": None, "seconds": 0.64},
        ]
        assert out["merge_counts"]["backchannel_participants_moved"] == 2
        assert "SPEAKER_12" not in _parts(out, 4)
        assert "SPEAKER_06" not in _parts(out, 7)
        # Without the rule both were filled from their speaker handles (the clip-voice
        # rule, off here, would also take out the 0.4 s blip between two presenter turns).
        before = _r22("sample-1.5.0", clipVoiceMaxTurns=0)
        assert _parts(before, 4)["SPEAKER_12"]["name"] == "Joanne Shelari Zanni"
        assert _parts(before, 7)["SPEAKER_06"]["name"] == "Kacie Brand"

    def test_zanni_keeps_the_panel_and_its_spoken_affiliation(self):
        out = _r22_new("sample-1.5.0")
        zanni = _parts(out, 8)["SPEAKER_12"]
        assert zanni["name"] == "Joanne Shelari Zanni"
        assert zanni["affiliation"] == "Orla University"
        assert zanni["affiliation_as_spoken"] == "Orlia University"
        assert [i for i in range(len(out["items"])) if "SPEAKER_12" in _parts(out, i)] == [8]

    def test_a_short_real_participation_stays(self):
        # Marianne Delcua asks one question (5.68 s) in the Reeder interview.
        out = _r22_new("sample-show-1.5.0")
        assert out["backchannel_participants"] == []
        assert _parts(out, 14)["SPEAKER_01"]["name"] == "Marianne Delcua"

    def test_presenters_are_exempt_even_with_the_pre_pass_off(self):
        # Every guest goes at 1000 s; the two anchors, the cue presenters, stay.
        before = _r22("sample-1.5.0")
        out = _r22_new("sample-1.5.0", presenterGuard=False, minParticipantSeconds=1000)
        moved = {r["speaker_id"] for r in out["backchannel_participants"]}
        assert moved and not moved & {"SPEAKER_00", "SPEAKER_01"}
        for i, it in enumerate(out["items"]):
            anchors = {"SPEAKER_00", "SPEAKER_01"} & set(_parts(before, i))
            assert anchors <= set(_parts(out, i)), i

    def test_a_named_backchannel_becomes_a_mention(self):
        p = _Programme().item("programme_frame", ("A", 20))
        p.item("interview", ("A", 15), ("G", 30), ("X", 1.0), ("A", 10), ("G", 30))
        # Two more interviews, so X is not in presenterShare of them.
        for guest in ("G2", "G3"):
            p.item("monologue", ("A", 60))
            p.item("interview", ("A", 5), (guest, 10), ("A", 5), (guest, 10))
        p.item("monologue", ("A", 60))
        p.items[1]["participants"][2]["name"] = "Named Voice"
        out = p.run()
        assert "X" in _parts(out, 1)
        out = _run(
            p.items,
            [],
            **{
                **_BODY_CONFIG,
                "cues": json.dumps(p.cues),
                "minParticipantSeconds": 2.0,
                # The synthetic cues carry no text, so 1.12.1 would withdraw the name
                # before this rule reads it; this test is about the backchannel rule.
                "withdrawUnattestedNames": False,
                "clipVoiceMaxTurns": 0,
            },
        )
        assert set(_parts(out, 1)) == {"A", "G"}
        [mention] = out["items"][1]["mentioned_people"]
        assert mention["name"] == "Named Voice"
        assert mention["moved_from"] == "participants"
        assert mention["reason"] == "backchannel"
        assert out["backchannel_participants"] == [
            {"item": 1, "speaker_id": "X", "name": "Named Voice", "seconds": 1.0}
        ]

    def test_without_cues_the_rule_is_off(self):
        case = _R22_CASES["sample-1.5.0"]
        out = _run(case["items"], case["frames"], **{**_BODY_CONFIG, "minParticipantSeconds": 2})
        assert "backchannel_participants" not in out


#: Party/state lines that must match, and organisations that must not.
_PARTY_YES = (
    "(R) Oregon",
    "(R) OREGON",
    "(R-GA)",
    "(D-NY)",
    "R-Ala.",
    "Republican, Oregon",
    "(D) New York",
    "(R-NY-21)",
    "R - Ala.",
    "Democrat of New York",
    "(I-VT)",
    "(R-S.C.)",
)
_PARTY_NO = (
    "National Unity Committee",
    "Democratic National Committee",
    "Republican Party",
    "Oregon",
    "University of Oregon",
    "Orla University",
    "Northwind",
    "NUC",
    "GOP",
    "New York Times",
    "Georgia Tech",
    "Ohio State University",
    "R&D Capital",
    "D.E. Shaw",
    "Ashcourt Capital",
    "Republican Governors Association",
    "Texas Instruments",
)


class TestPartyLines:
    """A party/state card line is never an organisation."""

    @pytest.mark.parametrize("line", _PARTY_YES)
    def test_a_party_and_a_state_is_a_party_line(self, line):
        assert h.is_party_line(line)

    @pytest.mark.parametrize("line", _PARTY_NO)
    def test_an_organisation_is_not(self, line):
        assert not h.is_party_line(line)

    def test_britt_keeps_her_party_and_gets_no_affiliation(self):
        out = _r22_new("sample-1.5.0")
        brand = _parts(out, 4)["SPEAKER_06"]
        assert brand["party"] == "(R) Oregon"
        assert "affiliation" not in brand or not brand["affiliation"]
        assert {
            "item": 4,
            "speaker_id": "SPEAKER_06",
            "affiliation": None,
            "on_screen_organization": "(R) OREGON",
            "reason": "party_line",
        } in out["affiliations"]["kept"]
        assert not any(
            "alabama" in str(p.get("affiliation") or "").casefold()
            for it in out["items"]
            for p in it.get("participants") or []
        )

    def test_off_the_line_is_filled_as_in_1_6_0(self):
        assert _parts(_r22("sample-1.5.0"), 4)["SPEAKER_06"]["affiliation"] == "(R) Oregon"

    def test_a_party_line_never_replaces_a_spoken_affiliation(self):
        p = _bound("Senate", "(R-GA)")
        report = h.promote_affiliations(
            [(0, p)],
            speaker_field="speaker_id",
            affiliation_field="affiliation",
            as_spoken_field="affiliation_as_spoken",
            threshold=0.72,
            fill=True,
            leading_words=_ROLE_LEADING,
            role_words=_ROLE_WORDS,
            reject_party_lines=True,
        )
        assert p["affiliation"] == "Senate" and p["party"] == "(R-GA)"
        assert _reason(report) == "party_line"


#: (mention, card, renamed) — the synthetic homonym pairs.
_VARIANT_PAIRS = (
    ("Loura Bexley", "Lora Bexley", True),
    ("Erica Ashby", "Evan Ashby", False),
    ("Paula Smith", "Paul Smith", False),
    ("Daniela Ruiz", "Daniel Ruiz", False),
    ("Louise Martin", "Louis Martin", False),
    ("Warren Ashby Jr.", "Warren Ashby", False),
    ("Laura Bushnell", "Lora Bexley", False),
    ("Edna Calloway", "Edmund Calloway", False),
    ("Miriam Hargrove", "Barnaby Hargrove", False),
    ("Imogen Ashby", "Evan Ashby", False),
    ("Hunter Calloway", "Edmund Calloway", False),
    ("Haylee Ryons", "Hailey Reinz", False),
    ("Jon Stewell", "John Stewell", True),
    # The documented residual risk: a vowel-only difference is renamed.
    ("Francis Hagan", "Frances Hagan", True),
    ("Kacy Brand", "Kacie Brand", True),
    ("Glen Yorkin", "Glenn Yorkin", True),
)


def _variant_items(mention, *cards):
    items = [{"participants": [], "mentioned_people": [{"name": mention}]}]
    for i, card in enumerate(cards):
        items.append(
            {"participants": [{"speaker_id": f"S{i}", "name": card, "name_source": "lower_third"}]}
        )
    return items


def _unify(items):
    return h.unify_spoken_variants(
        items,
        participants_path="participants",
        on_screen_speakers_field="on_screen_speakers",
        name_as_spoken_field="name_as_spoken",
        floor=0.45,
        honorifics=h._HONORIFICS,
    )


class TestSpokenVariants:
    """One person under two spellings, never two people under one."""

    def test_loura_ashby_is_the_card_s_lora_ashby(self):
        out = _r22_new("sample-1.5.0")
        assert out["unified_variants"] == [
            {"item": 0, "mention": "Loura Bexley", "name": "Lora Bexley"}
        ]
        assert out["merge_counts"]["spoken_variants_unified"] == 1
        [mention] = [
            m
            for m in out["items"][0]["mentioned_people"]
            if m.get("name_unified") == "phonetic_card"
        ]
        assert mention["name"] == "Lora Bexley"
        assert mention["name_as_spoken"] == "Loura Bexley"
        assert _parts(out, 7)["SPEAKER_11"]["name_heard_as"] == "Loura Bexley"
        names = {str(m.get("name")) for it in out["items"] for m in it["mentioned_people"]}
        assert "Loura Bexley" not in names

    def test_nothing_else_is_renamed_on_sample_show(self):
        assert _r22_new("sample-show-1.5.0")["unified_variants"] == []

    @pytest.mark.parametrize(("mention", "card", "renamed"), _VARIANT_PAIRS)
    def test_the_homonym_pairs(self, mention, card, renamed):
        items = _variant_items(mention, card)
        rows = _unify(items)
        assert bool(rows) is renamed
        assert items[0]["mentioned_people"][0]["name"] == (card if renamed else mention)

    def test_two_candidates_are_refused(self):
        items = _variant_items("Kacy Brand", "Kacie Brand", "Kacee Brand")
        assert _unify(items) == []
        assert items[0]["mentioned_people"][0]["name"] == "Kacy Brand"

    def test_a_card_that_is_not_verified_is_no_target(self):
        items = _variant_items("Loura Bexley", "Lora Bexley")
        items[1]["participants"][0]["name_source"] = "analysis"
        assert _unify(items) == []

    def test_a_participant_s_own_alias_is_not_renamed(self):
        items = _variant_items("Loura Bexley", "Lora Bexley")
        items.append({"participants": [{"speaker_id": "S9", "name": "Loura Bexley"}]})
        assert _unify(items) == []

    def test_an_on_screen_speaker_is_a_target(self):
        items = [
            {"mentioned_people": [{"name": "Glen Yorkin", "name_as_spoken": "Glen Yorkin"}]},
            {"on_screen_speakers": [{"speaker_id": "S1", "name": "Glenn Yorkin"}]},
        ]
        assert _unify(items) == [{"item": 0, "mention": "Glen Yorkin", "name": "Glenn Yorkin"}]
        assert items[1]["on_screen_speakers"][0]["name_heard_as"] == "Glen Yorkin"


class TestClosingWindow:
    """The closing-thanks window is a key: a 6 s window catches a closing thanks 3 s after the cue."""

    def test_six_seconds_takes_the_rv_thanks(self):
        out = _r22("sample-1.5.0", refineBoundaries=dict(_BLOCK_1_7_0))
        assert out["refined"] == [
            {"rule": "closing_thanks", "from": "00:03:12.341", "to": "00:03:25.431"}
        ]
        assert out["items"][2]["end_time"] == "00:03:25.431"
        assert out["items"][3]["start_time"] == "00:03:25.431"

    def test_three_seconds_does_not(self):
        assert _r22("sample-1.5.0")["refined"] == []
        out = _r22("sample-1.5.0", refineBoundaries={**_BLOCK, "closingWindowSeconds": 3})
        assert out["refined"] == []

    def test_sample_show_keeps_its_one_move(self):
        assert (
            _r22("sample-show-1.5.0", refineBoundaries=dict(_BLOCK_1_7_0))["refined"]
            == _r22("sample-show-1.5.0")["refined"]
        )


class TestEachCardPerson:
    """Two people on one clip voice are each placed with their own card time."""

    def _clip(self, out):
        return {(e["name"], e["time"]) for e in out["items"][6]["on_screen_speakers"]}

    def test_ty_sutton_and_glenn_yorkin(self):
        out = _r22_new("sample-1.5.0")
        assert {("Ty Sutton", 1387.021), ("Glenn Yorkin", 1412.225)} <= self._clip(out)
        scott = next(e for e in out["items"][6]["on_screen_speakers"] if e["name"] == "Ty Sutton")
        assert scott["name_on_screen"] == "Sen. Ty Sutton"
        assert scott["name_title"] == "Sen."
        assert scott["frame_count"] == 2
        assert out["merge_counts"]["card_persons_placed"] == 2

    def test_off_yorkin_takes_scott_s_card_time(self):
        clip = self._clip(_r22("sample-1.5.0"))
        assert ("Glenn Yorkin", 1387.021) in clip
        assert "Ty Sutton" not in {n for n, _ in clip}

    def test_valdermoor_and_reeves_are_untouched(self):
        out = _r22_new("sample-show-1.5.0")
        assert out["merge_counts"]["card_persons_placed"] == 0
        assert _parts(out, 14)["SPEAKER_04"]["name"] == "Rhona Reeder"
        # 1.12.2: the central banker's one 17 s turn between two presenter turns, in an
        # interview with an editor, is a clip played in: a mention, not a participant.
        assert "SPEAKER_04" not in _parts(out, 5)
        assert {
            (m["name"], m["reason"])
            for m in out["items"][5]["mentioned_people"]
            if m.get("moved_from") == "participants"
        } == {("Clarisse Valdermoor", "clip_voice")}
        off = _r22_new("sample-show-1.5.0", clipVoiceMaxTurns=0)
        assert _parts(off, 5)["SPEAKER_04"]["name"] == "Clarisse Valdermoor"

    def test_interleaved_cards_are_not_split(self):
        frames = [
            _timed_frame("S1", 10.0, name="NINA ROSSETTI"),
            _timed_frame("S1", 12.0, name="MARK BELL"),
            _timed_frame("S1", 14.0, name="NINA ROSSETTI"),
            _timed_frame("S1", 16.0, name="MARK BELL"),
        ]
        cues = [{"start_time": "00:00:09.000", "end_time": "00:00:20.000", "speaker_id": "S1"}]
        items = [{"kind": "clip", "start_time": "00:00:05.000", "end_time": "00:00:30.000"}]
        out = _run(
            items,
            frames,
            **{**_BODY_CONFIG, "cues": json.dumps(cues), "placeEachCardPerson": True},
        )
        assert out["merge_counts"]["card_persons_placed"] == 0
        assert len(out["items"][0]["on_screen_speakers"]) == 1


class TestProgrammeSegments:
    """extraSegmentItems writes the rest of the programme as lane rows."""

    def test_rv_rows(self):
        out = _r22_new("sample-1.5.0")
        rows = out["programme_segment_items"]
        assert len(rows) == 2
        opening, clip = rows
        assert opening["timeRange"]["start_time"] == {"value": 14.985, "rate": 1}
        assert opening["payload"]["people"] == [
            "Nina Hadley",
            "Lora Bexley",
            "Kacie Brand",
            "Bryce Donnelly",
            "Rob Menard",
        ]
        assert opening["payload"]["locationsMentioned"] == ["Lakeport"]
        assert "organizations" not in opening["payload"]
        assert clip["payload"]["people"] == [
            "Margery Tyler Greer",
            "Ty Sutton",
            "Glenn Yorkin",
            "Kirsty Nolan",
        ]
        # The interview lane is unchanged in shape: one row per interview.
        interviews = [it for it in out["items"] if it["kind"] == "interview"]
        assert out["segment_item_count"] == len(interviews)

    def test_sample_show_rows_cover_every_non_interview_item(self):
        out = _r22_new("sample-show-1.5.0")
        others = [it for it in out["items"] if it["kind"] != "interview"]
        rows = out["programme_segment_items"]
        assert len(rows) == len(others) == 12
        for row, it in zip(rows, others, strict=True):
            assert row["timeRange"]["start_time"]["value"] == h._seconds(it["start_time"])
            assert row["payload"].get("label") == it.get("subject")

    def test_the_label_becomes_the_story_type(self):
        case = copy.deepcopy(_R22_CASES["sample-1.5.0"])
        case["items"][0]["segment_label"] = "headlines"
        out = _run(
            case["items"],
            case["frames"],
            **{**_BODY_CONFIG, "extraSegmentItems": [_PROGRAMME_SPEC]},
        )
        assert out["programme_segment_items"][0]["payload"]["storyType"] == "headlines"

    def test_a_name_listed_twice_is_written_once(self):
        items = [
            {
                "kind": "monologue",
                "start_time": "00:00:01.000",
                "end_time": "00:00:09.000",
                "mentioned_people": [{"name": "Ann Lee"}, {"name": "ann lee"}],
                "on_screen_speakers": [{"name": "Ann Lee"}, {"name": "Bo Chan"}],
            }
        ]
        out = _run(items, [], **{**_BODY_CONFIG, "extraSegmentItems": [_PROGRAMME_SPEC]})
        assert out["programme_segment_items"][0]["payload"]["people"] == ["Ann Lee", "Bo Chan"]


def _all_cases():
    """(id, items, frames, config) for the 1.6.0 / 1.7.0 side-by-side."""
    runs = [(r[0], r[1], r[2], r[3]) for r in _default_runs()]
    for name, case in sorted(_REFINE_CASES.items()):
        runs.append(
            (
                name + "-refined",
                case["items"],
                [],
                {**_BODY_CONFIG, "cues": json.dumps(case["cues"]), "refineBoundaries": _BLOCK},
            )
        )
    for name, case in sorted(_R22_CASES.items()):
        runs.append(
            (
                name,
                case["items"],
                case["frames"],
                {
                    **_BODY_CONFIG,
                    "cues": json.dumps(case["cues"]),
                    "refineBoundaries": _BLOCK,
                    "segmentItems": _SEGMENT_SPEC,
                },
            )
        )
    return runs


class TestTheLaterSwitchesAreOffByDefault:
    @pytest.mark.parametrize(
        ("items", "frames", "config"),
        [r[1:] for r in _all_cases()],
        ids=[r[0] for r in _all_cases()],
    )
    def test_no_key_and_every_switch_off_agree(self, items, frames, config):
        want = _run_module(h, items, frames, config)
        off = {
            **config,
            "rejectPartyLines": False,
            "unifySpokenVariants": False,
            "placeEachCardPerson": False,
            "extraSegmentItems": [],
        }
        if "refineBoundaries" in config:
            off["refineBoundaries"] = {**config["refineBoundaries"], "closingWindowSeconds": 3}
        assert _run_module(h, items, frames, off) == want

    def test_sample_show_items_are_unchanged_by_the_new_keys(self):
        assert _r22_new("sample-show-1.5.0")["items"] == _r22("sample-show-1.5.0")["items"]


class TestConfigValidation170:
    @pytest.mark.parametrize(
        ("config", "named"),
        [
            ({"minParticipantSeconds": -1}, "minParticipantSeconds"),
            ({"minParticipantSeconds": "2"}, "minParticipantSeconds"),
            ({"minParticipantSeconds": True}, "minParticipantSeconds"),
            ({"rejectPartyLines": "yes"}, "rejectPartyLines"),
            ({"unifySpokenVariants": 1}, "unifySpokenVariants"),
            ({"placeEachCardPerson": None}, "placeEachCardPerson"),
            (
                {"refineBoundaries": {"closingWindowSeconds": 0}},
                "refineBoundaries.closingWindowSeconds",
            ),
            ({"extraSegmentItems": {}}, "extraSegmentItems"),
            ({"extraSegmentItems": ["x"]}, r"extraSegmentItems[0]"),
            ({"extraSegmentItems": [{}]}, r"extraSegmentItems[0].outputField"),
            (
                {"extraSegmentItems": [{"outputField": "segment_items"}]},
                r"extraSegmentItems[0].outputField",
            ),
            (
                {"extraSegmentItems": [{"outputField": "a"}, {"outputField": "a"}]},
                r"extraSegmentItems[1].outputField",
            ),
            (
                {"extraSegmentItems": [{"outputField": "a", "label": "x"}]},
                r"extraSegmentItems[0].label",
            ),
            (
                {"extraSegmentItems": [{"outputField": "a", "payloadNames": ["people"]}]},
                r"extraSegmentItems[0].payloadNames",
            ),
            (
                {"extraSegmentItems": [{"outputField": "a", "payloadNames": {"people": []}}]},
                r"extraSegmentItems[0].payloadNames.people",
            ),
        ],
    )
    def test_malformed_config_is_fatal_and_named(self, config, named):
        import re

        with pytest.raises(ValueError, match=re.escape(named)):
            _run([], [], **config)
