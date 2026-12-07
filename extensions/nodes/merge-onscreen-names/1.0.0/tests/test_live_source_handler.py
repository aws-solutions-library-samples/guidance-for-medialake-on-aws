"""Unit tests for merge-onscreen-names (pure data transform)."""

from __future__ import annotations

import logging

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
            [_frame("SPEAKER_00", name="Tessa Holden", org="Example News")], **_FIELDS
        )
        assert out["SPEAKER_00"]["name"] == "Tessa Holden"
        assert out["SPEAKER_00"]["organization"] == "Example News"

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
        speaker_names = {"S0": {"name": "HAILEY REINZ", "role": "", "organization": "Example News"}}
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
        assert p0["name_on_screen"] == "HAILEY REINZ"  # 1.12.0: the card as printed
        assert p0["on_screen_organization"] == "Example News"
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
        version="1.12.0",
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
                _frame("S0", name="HAILEY REINZ", org="Example News"),
                _frame("S0", name="HAILEY REINZ", org="Example News"),
                # A captioned correspondent whose speaker never appears as a
                # participant — the Corey Waldstein case.
                _frame("S7", name="Corey Waldstein", org="Example News"),
            ],
        }

    def test_enriches_participant_and_reports_unmatched(self):
        ctx = _ctx({})
        out = h.handler.__wrapped__(ctx, NodeInput(data=self._data()))
        seg0_p0 = out.data["analysis"]["segments"][0]["participants"][0]
        assert seg0_p0["name_on_screen"] == "HAILEY REINZ"  # 1.12.0: the card as printed
        # 1.12.0 (main's 1.5.0 phonetic rule, on by default): the own-turn card sounds
        # like the spoken name, so the broadcaster's spelling is promoted.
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
            "frames": [_frame("S0", name="Tessa Holden", org="Example News")],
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
                data={"frames": [_frame("S0", name="Tessa Holden", org="Example News")]}
            )
        }
        out = h.handler.__wrapped__(ctx, ninput)
        p0 = out.data["items"][0]["participants"][0]
        assert p0["name_on_screen"] == "Tessa Holden"
        assert out.data["on_screen_names"]["S0"]["name"] == "Tessa Holden"

    def test_a_card_shown_over_several_voices_names_no_unnamed_speaker(self):
        # A broadcast listing read as a name card during two speakers' turns names
        # neither nameless voice; a card only one speaker's turns showed still fills.
        ctx = _ctx({})
        data = {
            "analysis": {
                "segments": [
                    {"participants": [{"name": None, "speaker_id": "S1"},
                                      {"name": None, "speaker_id": "S2"},
                                      {"name": None, "speaker_id": "S3"}]},
                ]
            },
            "frames": [
                _frame("S1", name="Kim Harrow", org="Columbia University"),
                _frame("S2", name="Kim Harrow", org="Columbia University"),
                _frame("S3", name="Corey Waldstein", org="Example News"),
            ],
        }  # fmt: skip
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        s1, s2, s3 = out.data["analysis"]["segments"][0]["participants"]
        assert s1["name"] is None and "name_on_screen" not in s1
        assert s2["name"] is None and "name_on_screen" not in s2
        assert s3["name"] == "Corey Waldstein" and s3["name_on_screen_origin"] == "own_turn"
        # Both turns showed the card equally often, so exclusiveCardNames (on by default
        # in 1.12.0) owns it to neither; both rules off, it fills the first voice.
        relaxed = h.handler.__wrapped__(
            _ctx({"maxCardSpeakers": 0, "exclusiveCardNames": False}), NodeInput(data=data)
        )
        assert relaxed.data["analysis"]["segments"][0]["participants"][0]["name"] == "Kim Harrow"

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
                _frame("S1", name="Corey Waldstein", org="Example News"),
                _frame("S2", name="ED FENWICK", org="Example News"),
            ],
        }
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
        p_corey = out.data["analysis"]["segments"][0]["participants"][0]
        p_ed = out.data["analysis"]["segments"][1]["participants"][0]
        # Void filled from the card.
        assert p_corey["name"] == "Corey Waldstein"
        assert p_corey["name_source"] == "lower_third"
        assert p_corey["name_on_screen"] == "Corey Waldstein"
        # Spoken name preserved; the card only confirms it (confirmNamesFromCards, main's
        # 1.5.0, on by default): name_source records the card, the name is unchanged.
        assert p_ed["name"] == "Ed Fenwick"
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
        assert p["name_on_screen"] == "RONALI VAREK"  # 1.12.0: the card as printed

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
        assert p["name_on_screen"] == "ED FENWICK"  # 1.12.0: the card as printed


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
                    verbatim=["HAILEY REINZ", "TOM BERTRAND", "Example News", "Evening Update"],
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
        assert "Example News" in names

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
                "analysis": {"nameCard": False, "name": None, "verbatimText": ["Example News"]},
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
        {"name": "Example News", "count": 1, "role": "", "organization": ""},
        {"name": "Evening Update", "count": 1, "role": "", "organization": ""},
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
        """The defect this exists for: "Tom Bertram" vs "TOM BERTRAND" is 0.818, so the
        right spelling was reachable all along — just never on one of his own frames."""
        analysis = self._analysis()
        self._merge(
            analysis,
            {"S0": {"name": "HAILEY REINZ", "role": "", "organization": ""}},
            cross_turn_candidates=self._POOL,
        )
        p1 = analysis["segments"][0]["participants"][1]
        assert p1["name_on_screen"] == "TOM BERTRAND"  # 1.12.0: the card as printed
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
        assert p0["name_on_screen"] == "HAILEY REINZ"  # 1.12.0: the card as printed
        assert p0["name_on_screen_origin"] == "own_turn"

    def test_branding_never_becomes_a_name(self):
        """The pool admits "Example News" and "Evening Update"; the similarity test
        against the transcript is what keeps them out of a person's name."""
        analysis = {"segments": [{"participants": [{"name": "Tom Bertram", "speaker_id": "S1"}]}]}
        self._merge(
            analysis,
            {},
            cross_turn_candidates=[
                {"name": "Example News", "count": 1, "role": "", "organization": ""},
                {"name": "Evening Update", "count": 1, "role": "", "organization": ""},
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
        assert (
            data["items"][0]["participants"][0]["name_on_screen"] == "HAILEY REINZ"
        )  # 1.12.0: the card as printed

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
        {"name": "Evening Update", "count": 1, "role": "", "organization": ""},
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
        assert p["name_on_screen"] == "TOM BERTRAND"  # 1.12.0: the card as printed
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


# ---------------------------------------------------------------------------
# 1.3.0: readings from earlier runs, and a speaker map
# ---------------------------------------------------------------------------


def _timed(speaker, time, **kw):
    return {**_frame(speaker, **kw), "time": time}


class TestPriorReadings:
    def _items(self):
        return {"items": [{"participants": [{"name": None, "speaker_id": "w03_spk_1"}]}]}

    def test_a_card_read_in_an_earlier_run_names_the_speaker(self):
        prior = [_timed("w03_spk_1", 125.0, name="Dana Example", org="Example News")]
        ctx = _ctx({"analysisPath": "", "segmentsPath": "items", "priorReadings": prior})
        out = h.handler.__wrapped__(ctx, NodeInput(data={**self._items(), "frames": []}))
        p0 = out.data["items"][0]["participants"][0]
        assert p0["name"] == "Dana Example"
        assert out.data["readings_joined"] == 1

    def test_prior_readings_arrive_as_a_json_string(self):
        import json

        prior = json.dumps([_timed("w03_spk_1", 125.0, name="Dana Example")])
        ctx = _ctx({"analysisPath": "", "segmentsPath": "items", "priorReadings": prior})
        out = h.handler.__wrapped__(ctx, NodeInput(data={**self._items(), "frames": []}))
        assert out.data["items"][0]["participants"][0]["name"] == "Dana Example"

    def test_a_reread_frame_keeps_the_new_reading(self):
        prior = [_timed("w03_spk_1", 125.0, name="Dana Exampel")]
        new = [_timed("w03_spk_1", 125.0, name="Dana Example")]
        joined = h.join_readings(prior, new, time_field="time", speaker_field="speaker_id")
        assert [f["analysis"]["name"] for f in joined] == ["Dana Example"]

    def test_the_speaker_map_remaps_prior_and_new_readings(self):
        prior = [_timed("w02_spk_0", 60.0, name="Dana Example")]
        new = [_timed("w03_spk_1", 125.0, name="Dana Example")]
        joined = h.join_readings(
            prior,
            new,
            time_field="time",
            speaker_field="speaker_id",
            speaker_map={"w02_spk_0": "H1", "w03_spk_1": "H1"},
        )
        assert [f["speaker_id"] for f in joined] == ["H1", "H1"]

    def test_no_prior_readings_and_no_map_is_1_2_0(self):
        data = {**self._items(), "frames": [_timed("w03_spk_1", 125.0, name="Dana Example")]}
        out = h.handler.__wrapped__(
            _ctx({"analysisPath": "", "segmentsPath": "items"}), NodeInput(data=data)
        )
        assert out.data["readings_joined"] == 1

    @pytest.mark.parametrize(
        "overrides",
        [
            {"priorReadings": "{{nodes.prepare.output.prior_readings}}"},
            {"priorReadings": "not json"},
            {"priorReadings": {"a": 1}},
            {"speakerMap": ["H1"]},
            {"speakerMap": "{{nodes.speakers.output.speaker_map}}"},
        ],
    )
    def test_bad_settings_are_refused(self, overrides):
        ctx = _ctx({"analysisPath": "", "segmentsPath": "items", **overrides})
        with pytest.raises(ValueError):
            h.handler.__wrapped__(ctx, NodeInput(data={**self._items(), "frames": []}))


# ---------------------------------------------------------------------------
# 1.6.0 — display casing of all-caps card names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "shown"),
    [
        ("DANA REYES", "Dana Reyes"),
        ("SAM O'NEIL-BROWN", "Sam O'Neil-Brown"),
        ("ALEX MCKEE", "Alex McKee"),
        ("JO MACDONALD", "Jo MacDonald"),
        ("RIA MACHADO", "Ria Machado"),
        ("Dana McKee", "Dana McKee"),
        ("Example News", "Example News"),
        ("", ""),
    ],
)
def test_display_name_title_cases_only_all_caps(printed, shown):
    assert h.display_name(printed) == shown


def test_an_all_caps_card_is_promoted_title_cased_and_kept_as_printed():
    analysis = {
        "segments": [
            {"participants": [{"speaker_id": "S0", "name": "Dana Rayes"}]},
        ]
    }
    records = {"S0": {"name": "DANA REYES", "role": "", "organization": "Example News"}}
    h.merge_into_analysis(
        analysis,
        records,
        segments_path="segments",
        participants_path="participants",
        participant_speaker_field="speaker_id",
        write_name_field="name_on_screen",
    )
    p0 = analysis["segments"][0]["participants"][0]
    # 1.12.0: name_on_screen keeps the card as printed (the provenance reading); the
    # display-case form is the promoted name.
    assert p0["name_on_screen"] == "DANA REYES"
    assert "name_on_screen_verbatim" not in p0
    assert p0["name"] == "Dana Reyes"
    assert p0["name_as_spoken"] == "Dana Rayes"


def test_a_mixed_case_card_has_no_verbatim_copy():
    analysis = {"segments": [{"participants": [{"speaker_id": "S0", "name": "Dana Reyes"}]}]}
    records = {"S0": {"name": "Dana Reyes", "role": "", "organization": ""}}
    h.merge_into_analysis(
        analysis,
        records,
        segments_path="segments",
        participants_path="participants",
        participant_speaker_field="speaker_id",
        write_name_field="name_on_screen",
    )
    p0 = analysis["segments"][0]["participants"][0]
    assert p0["name_on_screen"] == "Dana Reyes"
    assert "name_on_screen_verbatim" not in p0
