"""POST /search/graph — plan validation, execution, the OpenSearch reads and the route."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.graph_executor import execute
from domain.graph_plan import MAX_HOPS, PlanError, parse_plan

CALLOWAY, ASHBY, KESSLER = "e-calloway", "e-ashby", "e-kessler"
MKE, WIS, IV, UNITY = "e-mke", "e-wis", "e-iv", "e-unity"

_ENTITIES = {
    CALLOWAY: {"name": "Edmund Calloway", "entityTypeId": "person"},
    ASHBY: {"name": "Warren Ashby", "entityTypeId": "person"},
    KESSLER: {"name": "R.T. Kessler", "entityTypeId": "person"},
    MKE: {"name": "Milwaukee", "entityTypeId": "location"},
    WIS: {"name": "Wisconsin", "entityTypeId": "location"},
    IV: {"name": "Calloway candidacy under threat", "entityTypeId": "interview"},
    UNITY: {"name": "Unity Party", "entityTypeId": "organization"},
}

_BOTH_PLAN = {
    "entities": [
        {"as": "calloway", "name": "Edmund Calloway", "type": "person"},
        {"as": "ashby", "name": "warren ashby", "type": "person"},
    ],
    "assets": {"withAll": ["calloway", "ashby"]},
    "segments": {"withAll": ["calloway", "ashby"]},
    "groupBy": {"type": "location"},
}


class FakeGateway:
    def __init__(self, *, candidates=None, assets=None, segments=None, edges=None, similar=None):
        self.candidates = candidates if candidates is not None else {}
        self.similar = similar or {}
        self.assets = assets or []
        self.segments = segments or []
        self.edges = edges or []
        self.calls: list[tuple] = []

    def find_entities(self, tenant_id, name, entity_type, limit):
        self.calls.append(("find", tenant_id, name, entity_type))
        return self.candidates.get(name.lower(), [])

    def find_similar(self, tenant_id, name, entity_type, limit):
        self.calls.append(("similar", name, entity_type))
        return self.similar.get(name.lower(), [])

    def get_entities(self, tenant_id, ids):
        return {i: _ENTITIES[i] for i in ids if i in _ENTITIES}

    def related_entities(self, tenant_id, ids, relationships, direction, to_type, limit):
        self.calls.append(("hop", tuple(ids), relationships, direction, to_type))
        return [e for e in self.edges if e["fromId"] in ids]

    def assets_with(self, tenant_id, sets, require_all, limit, any_of=None):
        self.calls.append(("assets", sets, require_all) + ((any_of,) if any_of else ()))
        return self.assets, len(self.assets)

    def segments_with(self, tenant_id, sets, require_all, limit, any_of=None):
        self.calls.append(("segments", sets, require_all) + ((any_of,) if any_of else ()))
        return self.segments, len(self.segments)


def _candidate(eid, aliases=()):
    return {
        "entityId": eid,
        "name": _ENTITIES[eid]["name"],
        "aliases": list(aliases),
        "entityTypeId": _ENTITIES[eid]["entityTypeId"],
    }


_RESOLVING = {
    "edmund calloway": [_candidate(CALLOWAY)],
    "warren ashby": [_candidate(ASHBY)],
}

_INTERVIEW_SEGMENT = {
    "asset_id": "a1",
    "asset_title": "news-briefing.mp4",
    "segment_id": "s-iv",
    "namespace": "editorial.interviews",
    "start_ms": 335_762,
    "end_ms": 534_789,
    "label": "Presenter brings in Grant Ellis",
    "segment_entity_ids": [CALLOWAY, ASHBY, MKE, WIS, IV],
    "segment_entity_evidence_detail": [
        {"entityId": CALLOWAY, "kind": "mention", "source": f"span:{IV}"},
        {"entityId": ASHBY, "kind": "mention", "source": f"span:{IV}"},
        {"entityId": MKE, "kind": "mention", "source": "asset:mentions"},
        {"entityId": WIS, "kind": "mention", "source": f"span:{IV}"},
    ],
}
_CUE = {
    "asset_id": "a1",
    "segment_id": "s-cue",
    "namespace": "audio.speaker-turns",
    "start_ms": 420_000,
    "end_ms": 425_000,
    "label": "Ashby and Calloway...",
    "segment_entity_ids": [CALLOWAY, ASHBY],
    "segment_entity_evidence_detail": [
        {"entityId": CALLOWAY, "kind": "mention", "source": "text"},
        {"entityId": ASHBY, "kind": "mention", "source": "text"},
    ],
}


class TestPlan:
    def test_the_example_plan_parses(self):
        plan = parse_plan(_BOTH_PLAN)
        assert [e.alias for e in plan.entities] == ["calloway", "ashby"]
        assert plan.segments.evidence == ("appearance", "speaker", "mention")
        assert plan.group_by_type == "location"
        assert plan.limit == 20

    @pytest.mark.parametrize(
        ("body", "field"),
        [
            ({}, "$.entities"),
            ({"entities": [{"as": "a", "name": "X"}]}, "$"),
            (
                {"entities": [{"as": "a", "name": "X"}], "assets": {"withAll": ["b"]}},
                "$.assets.withAll[0]",
            ),
            ({"entities": [{"as": "a"}], "assets": {"withAll": ["a"]}}, "$.entities[0]"),
            (
                {
                    "entities": [{"as": "a", "name": "X", "ids": ["e"]}],
                    "assets": {"withAll": ["a"]},
                },
                "$.entities[0]",
            ),
            (
                {"entities": [{"as": "1a", "name": "X"}], "assets": {"withAll": ["a"]}},
                "$.entities[0].as",
            ),
            (
                {
                    "entities": [{"as": "a", "name": "X"}, {"as": "a", "name": "Y"}],
                    "assets": {"withAll": ["a"]},
                },
                "$.entities[1].as",
            ),
            (
                {
                    "entities": [{"as": "a", "name": "X"}],
                    "segments": {"withAll": ["a"], "evidence": ["seen"]},
                },
                "$.segments.evidence[0]",
            ),
            (
                {"entities": [{"as": "a", "name": "X"}], "assets": {"withAll": ["a"]}, "limit": 51},
                "$.limit",
            ),
            (
                {"entities": [{"as": "a", "name": "X"}], "assets": {"withAll": ["a"]}, "extra": 1},
                "$.extra",
            ),
            (
                {
                    "entities": [{"as": "a", "name": "X"}],
                    "hops": [{"as": "b", "from": "a"}],
                    "assets": {"withAll": ["b"]},
                },
                "$.hops[0]",
            ),
            (
                {
                    "entities": [{"as": "a", "name": "X"}],
                    "hops": [{"as": "b", "from": "z", "toType": "t"}],
                    "assets": {"withAll": ["a"]},
                },
                "$.hops[0].from",
            ),
            (
                {
                    "entities": [{"as": "a", "name": "X"}],
                    "assets": {"withAll": ["a"], "withAny": ["a"]},
                },
                "$.assets",
            ),
        ],
    )
    def test_invalid_plans_name_the_field(self, body, field):
        with pytest.raises(PlanError) as err:
            parse_plan(body)
        assert err.value.field == field

    def test_too_many_hops(self):
        hops = [{"as": f"h{i}", "from": "a", "toType": "person"} for i in range(MAX_HOPS + 1)]
        with pytest.raises(PlanError) as err:
            parse_plan(
                {"entities": [{"as": "a", "name": "X"}], "hops": hops, "assets": {"withAll": ["a"]}}
            )
        assert err.value.field == "$.hops"


class TestExecutor:
    def test_people_together_grouped_by_location(self):
        gateway = FakeGateway(
            candidates=_RESOLVING,
            assets=[
                {
                    "asset_id": "a1",
                    "title": "news-briefing.mp4",
                    "asset_type": "video",
                    "entity_ids": [CALLOWAY, ASHBY, MKE, WIS, IV],
                    "entity_ids_direct": [CALLOWAY, IV],
                }
            ],
            segments=[_INTERVIEW_SEGMENT, _CUE],
        )
        result = execute(parse_plan(_BOTH_PLAN), "t1", gateway)

        assert result["status"] == "ok"
        assert [e["entity"]["id"] for e in result["entities"]] == [CALLOWAY, ASHBY]
        assert result["entities"][1]["match"] == "exact"  # case-insensitive
        (asset,) = result["assets"]
        assert {(m["as"], m["link"]) for m in asset["matches"]} == {
            ("calloway", "direct"),
            ("ashby", "related"),
        }
        assert asset["matches"][0]["name"] == "Edmund Calloway"
        interview = result["segments"][0]
        assert interview["evidence"][0]["via"] == {
            "id": IV,
            "name": "Calloway candidacy under threat",
            "type": "interview",
        }
        # Milwaukee and Wisconsin co-occur only on the interview segment; Calloway and Ashby
        # are in the plan and never group themselves.
        groups = {g["entity"]["name"]: g for g in result["groups"]}
        assert set(groups) == {"Milwaukee", "Wisconsin"}
        milwaukee = groups["Milwaukee"]
        assert (milwaukee["level"], milwaukee["segmentCount"]) == ("segment", 1)
        assert (milwaukee["assets"], milwaukee["segments"]) == (["a1"], [0])
        assert result["totals"] == {"assets": 1, "segments": 2}
        assert any("Grouped by location: " in line for line in result["explain"])
        # Segment sets are evidence keys over every kind.
        (_, sets, require_all) = next(c for c in gateway.calls if c[0] == "segments")
        assert require_all is True
        assert sets[0] == [f"appearance:{CALLOWAY}", f"speaker:{CALLOWAY}", f"mention:{CALLOWAY}"]
        # No private bookkeeping leaks onto the wire.
        assert all(not k.startswith("_") for row in result["segments"] for k in row)
        assert all(not k.startswith("_") for row in result["assets"] for k in row)

    def test_an_ambiguous_name_asks_instead_of_guessing(self):
        gateway = FakeGateway(
            candidates={
                "edmund calloway": [_candidate(CALLOWAY)],
                "warren ashby": [_candidate(ASHBY), _candidate(ASHBY) | {"entityId": "e-ashby-jr"}],
            }
        )
        result = execute(parse_plan(_BOTH_PLAN), "t1", gateway)
        assert result["status"] == "needs_clarification"
        assert result["entities"][1]["status"] == "ambiguous"
        assert len(result["entities"][1]["candidates"]) == 2
        assert not [c for c in gateway.calls if c[0] in ("assets", "segments")]

    def test_a_surname_alone_resolves_as_a_partial_match(self):
        gateway = FakeGateway(
            candidates={
                "edmund calloway": [_candidate(CALLOWAY)],
                "warren ashby": [_candidate(ASHBY)],
            },
        )
        body = {
            **_BOTH_PLAN,
            "entities": [{"as": "t", "name": "Ashby"}],
            "assets": {"withAll": ["t"]},
        }
        body.pop("segments")
        gateway.candidates["ashby"] = [_candidate(ASHBY)]
        result = execute(parse_plan(body), "t1", gateway)
        assert result["entities"][0]["match"] == "partial"
        assert result["status"] == "no_results"

    def test_a_surname_prefers_whole_word_matches_over_fuzzy_neighbours(self):
        okoye = {
            "entityId": "e-kh",
            "name": "Marguerite Okoye",
            "aliases": [],
            "entityTypeId": "person",
        }
        harry = {"entityId": "e-hk", "name": "Harry Kiss", "aliases": [], "entityTypeId": "person"}
        gateway = FakeGateway(candidates={"okoye": [okoye, harry]})
        plan = parse_plan(
            {"entities": [{"as": "h", "name": "Okoye"}], "assets": {"withAll": ["h"]}}
        )
        entry = execute(plan, "t1", gateway)["entities"][0]
        assert (entry["status"], entry["match"], entry["entity"]["id"]) == (
            "resolved",
            "partial",
            "e-kh",
        )

    def test_two_whole_word_matches_are_ambiguous(self):
        lees = [
            {"entityId": "e-1", "name": "Nina Lee", "aliases": [], "entityTypeId": "person"},
            {"entityId": "e-2", "name": "Greta Lee", "aliases": [], "entityTypeId": "person"},
            {"entityId": "e-3", "name": "Leo Lund", "aliases": [], "entityTypeId": "person"},
        ]
        gateway = FakeGateway(candidates={"lee": lees})
        plan = parse_plan({"entities": [{"as": "l", "name": "Lee"}], "assets": {"withAll": ["l"]}})
        result = execute(plan, "t1", gateway)
        assert result["status"] == "needs_clarification"
        assert [c["name"] for c in result["entities"][0]["candidates"]] == [
            "Nina Lee",
            "Greta Lee",
        ]

    def test_an_unknown_name_is_no_match(self):
        result = execute(parse_plan(_BOTH_PLAN), "t1", FakeGateway(candidates={}))
        assert result["status"] == "no_match"
        assert result["explain"][0] == "No entity named 'Edmund Calloway'."

    def test_a_hop_derives_a_set_with_its_path(self):
        gateway = FakeGateway(
            candidates={"r.t. kessler": [_candidate(KESSLER)]},
            edges=[
                {
                    "fromId": KESSLER,
                    "otherId": UNITY,
                    "otherType": "organization",
                    "relationshipType": "affiliated-with",
                }
            ],
            assets=[{"asset_id": "a2", "entity_ids": [UNITY], "entity_ids_direct": [UNITY]}],
        )
        plan = parse_plan(
            {
                "entities": [{"as": "kessler", "name": "R.T. Kessler"}],
                "hops": [
                    {
                        "as": "orgs",
                        "from": "kessler",
                        "relationship": "affiliated-with",
                        "direction": "out",
                        "toType": "organization",
                    }
                ],
                "assets": {"withAny": ["orgs"]},
            }
        )
        result = execute(plan, "t1", gateway)
        orgs = next(s for s in result["sets"] if s["as"] == "orgs")
        assert orgs["reachedBy"] == [
            {
                "entityId": UNITY,
                "name": "Unity Party",
                "from": KESSLER,
                "relationship": "affiliated-with",
            }
        ]
        assert result["assets"][0]["matches"] == [
            {"as": "orgs", "entityId": UNITY, "link": "direct", "name": "Unity Party"}
        ]
        assert ("hop", (KESSLER,), ("affiliated-with",), "out", "organization") in gateway.calls

    def test_an_empty_hop_set_short_circuits_with_all(self):
        gateway = FakeGateway(candidates={"r.t. kessler": [_candidate(KESSLER)]})
        plan = parse_plan(
            {
                "entities": [{"as": "kessler", "name": "R.T. Kessler"}],
                "hops": [{"as": "orgs", "from": "kessler", "toType": "organization"}],
                "assets": {"withAll": ["kessler", "orgs"]},
            }
        )
        result = execute(plan, "t1", gateway)
        assert result["status"] == "no_results"
        assert "Assets: none, because a set is empty." in result["explain"]
        assert not [c for c in gateway.calls if c[0] == "assets"]

    def test_groups_fall_back_to_assets_without_segments(self):
        gateway = FakeGateway(
            candidates=_RESOLVING,
            assets=[
                {"asset_id": "a1", "entity_ids": [CALLOWAY, ASHBY, MKE], "entity_ids_direct": []}
            ],
        )
        body = {k: v for k, v in _BOTH_PLAN.items() if k != "segments"}
        result = execute(parse_plan(body), "t1", gateway)
        (group,) = result["groups"]
        assert (group["entity"]["name"], group["level"], group["assetCount"]) == (
            "Milwaukee",
            "asset",
            1,
        )


WHITCOMBE, J_WHITCOMBE, GAR_WHITCOMBE = "e-whitcombe", "e-gwhitcombe", "e-garwhitcombe"
TOPIC, CHIP_IV = "e-topic", "e-chip-iv"
_ENTITIES.update(
    {
        WHITCOMBE: {"name": "Whitcombe", "entityTypeId": "person"},
        J_WHITCOMBE: {"name": "Garrett Whitcombe", "entityTypeId": "person"},
        GAR_WHITCOMBE: {"name": "Gar Whitcombe", "entityTypeId": "person"},
        TOPIC: {"name": "Semiconductor Earnings", "entityTypeId": "topic"},
        CHIP_IV: {"name": "Chip sector outlook", "entityTypeId": "interview"},
    }
)


class TestSimilarNames:
    """The same person under two names must not silently lose half the moments."""

    _GATEWAY_ARGS = {
        "candidates": {"garrett whitcombe": [_candidate(J_WHITCOMBE)]},
        "similar": {
            "garrett whitcombe": [
                _candidate(J_WHITCOMBE),
                _candidate(WHITCOMBE),
                _candidate(GAR_WHITCOMBE),
            ]
        },
        "segments": [_CUE],
    }
    _PLAN = {
        "entities": [{"as": "p", "name": "Garrett Whitcombe", "type": "person"}],
        "segments": {"withAll": ["p"], "evidence": ["speaker"]},
    }

    def test_similar_names_are_reported_but_not_searched_by_default(self):
        gateway = FakeGateway(**self._GATEWAY_ARGS)
        result = execute(parse_plan(self._PLAN), "t1", gateway)
        entry = result["entities"][0]
        assert entry["status"] == "resolved"
        # "Whitcombe" is the same surname alone; "Gar Whitcombe" is a different first name.
        assert [c["name"] for c in entry["similar"]] == ["Whitcombe"]
        assert "included" not in entry
        (_, sets, _) = next(c for c in gateway.calls if c[0] == "segments")
        assert sets == [[f"speaker:{J_WHITCOMBE}"]]
        assert any("includeSimilar" in line for line in result["explain"])

    def test_include_similar_searches_every_name(self):
        gateway = FakeGateway(**self._GATEWAY_ARGS)
        plan = {**self._PLAN, "entities": [{**self._PLAN["entities"][0], "includeSimilar": True}]}
        result = execute(parse_plan(plan), "t1", gateway)
        assert result["entities"][0]["included"] == [WHITCOMBE]
        assert next(s for s in result["sets"] if s["as"] == "p")["size"] == 2
        (_, sets, _) = next(c for c in gateway.calls if c[0] == "segments")
        assert sets == [[f"speaker:{J_WHITCOMBE}", f"speaker:{WHITCOMBE}"]]
        assert "Garrett Whitcombe: also searched as Whitcombe." in result["explain"]

    @pytest.mark.parametrize(
        ("entity_type", "a", "b", "same"),
        [
            ("person", "Whitcombe", "Garrett Whitcombe", True),
            ("person", "Volkov", "Gennady Volkov", True),
            ("person", "Joe", "Edmund Calloway", False),  # a first name alone is not the surname
            ("person", "Gar Whitcombe", "Garrett Whitcombe", False),
            ("location", "Jackson Hole", "Jackson Hole, Wyoming", True),
            ("location", "New York", "New York City", True),
            ("location", "JACKSON HOLD", "Jackson Hole", True),  # one typo
            ("location", "Wyoming", "Jackson Hole, Wyoming", False),
            ("location", "US", "United States", False),
            ("location", "Kyiv", "Kiev", False),
        ],
    )
    def test_which_names_look_like_the_same_entity(self, entity_type, a, b, same):
        from domain.graph_executor import _looks_like_same

        assert _looks_like_same(entity_type, a, b) is same
        assert _looks_like_same(entity_type, b, a) is same

    @pytest.mark.parametrize(
        ("body", "field"),
        [
            (
                {"as": "p", "name": "Whitcombe", "includeSimilar": "yes"},
                "$.entities[0].includeSimilar",
            ),
            ({"as": "p", "ids": ["e-1"], "includeSimilar": True}, "$.entities[0].includeSimilar"),
        ],
    )
    def test_include_similar_is_validated(self, body, field):
        with pytest.raises(PlanError) as err:
            parse_plan({"entities": [body], "assets": {"withAll": ["p"]}})
        assert err.value.field == field


class TestCarriers:
    """A topic lives on the interview, so its moments are the interview's moments."""

    _SEGMENT = {
        "asset_id": "a1",
        "asset_title": "news-briefing.mp4",
        "segment_id": "s-chip",
        "namespace": "editorial.interviews",
        "start_ms": 755_121,
        "end_ms": 905_706,
        "segment_entity_ids": [CHIP_IV],
        "segment_entity_evidence_detail": [
            {"entityId": CHIP_IV, "kind": "mention", "source": "asset:contains-interview"}
        ],
    }
    _EDGE = {
        "fromId": TOPIC,
        "otherId": CHIP_IV,
        "otherType": "interview",
        "relationshipType": "about-topic",
    }

    def _run(self, segments):
        gateway = FakeGateway(
            candidates={"semiconductor earnings": [_candidate(TOPIC)]},
            edges=[self._EDGE],
            segments=[self._SEGMENT],
        )
        plan = {"entities": [{"as": "t", "name": "Semiconductor Earnings", "type": "topic"}]}
        return execute(parse_plan({**plan, "segments": segments}), "t1", gateway), gateway

    def test_moments_of_an_interview_about_the_topic_count_as_mentions(self):
        result, gateway = self._run({"withAll": ["t"]})
        (_, sets, _) = next(c for c in gateway.calls if c[0] == "segments")
        assert f"mention:{CHIP_IV}" in sets[0]
        (row,) = result["segments"]
        assert row["evidence"] == [
            {
                "as": "t",
                "entityId": TOPIC,
                "kind": "mention",
                "name": "Semiconductor Earnings",
                "via": {"id": CHIP_IV, "name": "Chip sector outlook", "type": "interview"},
            }
        ]
        assert "counting moments of 1 interview(s) or stories about them." in result["explain"][-1]

    def test_carriers_are_not_used_without_mention_evidence(self):
        result, gateway = self._run({"withAll": ["t"], "evidence": ["speaker"]})
        (_, sets, _) = next(c for c in gateway.calls if c[0] == "segments")
        assert sets == [[f"speaker:{TOPIC}"]]
        assert not [c for c in gateway.calls if c[0] == "hop"]

    def test_a_hop_line_names_what_it_reached(self):
        gateway = FakeGateway(
            candidates={"semiconductor earnings": [_candidate(TOPIC)]}, edges=[self._EDGE]
        )
        plan = parse_plan(
            {
                "entities": [{"as": "t", "name": "Semiconductor Earnings", "type": "topic"}],
                "hops": [
                    {"as": "iv", "from": "t", "relationship": "about-topic", "direction": "in"}
                ],
                "assets": {"withAny": ["iv"]},
            }
        )
        result = execute(plan, "t1", gateway)
        assert "iv: 1 entity via about-topic from t: Chip sector outlook." in result["explain"]


class TestHopOnlyPlans:
    """ "Who is Kenji Mori affiliated with" is about entities, not media."""

    _PLAN = {
        "entities": [{"as": "kessler", "name": "R.T. Kessler"}],
        "hops": [
            {"as": "orgs", "from": "kessler", "relationship": "affiliated-with", "direction": "out"}
        ],
    }

    def _gateway(self, edges):
        return FakeGateway(candidates={"r.t. kessler": [_candidate(KESSLER)]}, edges=edges)

    def test_a_plan_with_only_hops_answers_with_what_they_reached(self):
        edge = {
            "fromId": KESSLER,
            "otherId": UNITY,
            "otherType": "organization",
            "relationshipType": "affiliated-with",
        }
        gateway = self._gateway([edge])
        result = execute(parse_plan(self._PLAN), "t1", gateway)
        assert result["status"] == "ok"
        assert result["asked"] == []
        orgs = next(s for s in result["sets"] if s["as"] == "orgs")
        assert [r["name"] for r in orgs["reachedBy"]] == ["Unity Party"]
        assert not [c for c in gateway.calls if c[0] in ("assets", "segments")]

    def test_a_hop_only_plan_that_reaches_nothing_is_no_results(self):
        result = execute(parse_plan(self._PLAN), "t1", self._gateway([]))
        assert result["status"] == "no_results"

    def test_asked_says_which_parts_were_requested(self):
        gateway = FakeGateway(candidates=_RESOLVING)
        body = {k: v for k, v in _BOTH_PLAN.items() if k != "segments"}
        assert execute(parse_plan(body), "t1", gateway)["asked"] == ["assets"]

    def test_a_plan_with_nothing_to_return_is_refused(self):
        with pytest.raises(PlanError) as err:
            parse_plan({"entities": [{"as": "a", "name": "Edmund Calloway"}]})
        assert err.value.field == "$"


class TestAllAndAny:
    """withAll and withAny together: the interviewee, with either interviewer.

    On a test deployment a plan with withAny over two journalists and the interviewee only in a hop
    returned the journalists' interviews with everyone, so another figure's interviews
    came back mixed in.
    """

    _PLAN = {
        "entities": [
            {"as": "kessler", "name": "R.T. Kessler"},
            {"as": "calloway", "name": "Edmund Calloway"},
            {"as": "ashby", "name": "Warren Ashby"},
        ],
        "assets": {"withAll": ["kessler"], "withAny": ["calloway", "ashby"]},
        "segments": {"withAll": ["kessler"], "withAny": ["calloway", "ashby"]},
    }

    def _gateway(self, **kw):
        return FakeGateway(candidates={**_RESOLVING, "r.t. kessler": [_candidate(KESSLER)]}, **kw)

    def test_both_lists_reach_the_reads(self):
        gateway = self._gateway(
            assets=[
                {"asset_id": "a1", "entity_ids": [KESSLER, ASHBY], "entity_ids_direct": [KESSLER]}
            ]
        )
        result = execute(parse_plan(self._PLAN), "t1", gateway)
        assets_call = next(c for c in gateway.calls if c[0] == "assets")
        assert assets_call == ("assets", [[KESSLER]], True, [[CALLOWAY], [ASHBY]])
        segments_call = next(c for c in gateway.calls if c[0] == "segments")
        assert segments_call[1] == [
            [f"appearance:{KESSLER}", f"speaker:{KESSLER}", f"mention:{KESSLER}"]
        ]
        assert len(segments_call[3]) == 2
        assert {m["as"] for m in result["assets"][0]["matches"]} == {"kessler", "ashby"}
        assert "Assets linked to all of kessler and any of calloway, ashby: 1." in result["explain"]

    def test_a_set_in_both_lists_is_refused(self):
        body = {**self._PLAN, "assets": {"withAll": ["kessler"], "withAny": ["kessler", "ashby"]}}
        with pytest.raises(PlanError) as err:
            parse_plan(body)
        assert err.value.field == "$.assets"

    def test_neither_list_is_refused(self):
        with pytest.raises(PlanError) as err:
            parse_plan({**self._PLAN, "assets": {}})
        assert err.value.field == "$.assets"


_T = "tnt_0000000000000001"


def _caller(client) -> dict:
    """The caller's ``bool``: content_indexes nests it under ``bool.must``."""
    return client.search.call_args.kwargs["body"]["query"]["bool"]["must"][0]["bool"]


class TestOpenSearchGateway:
    def _client(self, response):
        client = MagicMock()
        client.search.return_value = response
        return client

    def test_segments_query_intersects_evidence_keys_per_set(self):
        from infra import graph_gateway

        client = self._client(
            {"hits": {"hits": [{"_source": {"asset_id": "a1"}}], "total": {"value": 1}}}
        )
        with patch.object(graph_gateway, "_client", return_value=client):
            docs, total = graph_gateway.OpenSearchGraphGateway().segments_with(
                _T, [["mention:b"], ["speaker:t", "mention:t"]], True, 50
            )
        assert (docs, total) == ([{"asset_id": "a1"}], 1)
        kwargs = client.search.call_args.kwargs
        assert kwargs["index"] == f"segments_{_T}_read"
        scope = kwargs["body"]["query"]["bool"]["filter"]
        assert scope[:2] == [
            {"term": {"tenant_id": _T}},
            {"term": {"document_kind": "segment"}},
        ]
        filters = _caller(client)["filter"]
        assert {"terms": {"segment_entity_evidence": ["speaker:t", "mention:t"]}} in filters

    def test_assets_any_uses_should(self):
        from infra import graph_gateway

        client = self._client({"hits": {"hits": [], "total": {"value": 0}}})
        with patch.object(graph_gateway, "_client", return_value=client):
            graph_gateway.OpenSearchGraphGateway().assets_with(_T, [["a"], ["b"]], False, 10)
        query = _caller(client)
        assert query["minimum_should_match"] == 1
        assert len(query["should"]) == 2
        # The lifecycle comes from content_indexes, beside the tenant and kind terms.
        outer = client.search.call_args.kwargs["body"]["query"]["bool"]
        assert any("status" in str(clause) for clause in outer["must_not"])

    def test_all_of_some_and_any_of_others(self):
        """ "This person, with either interviewer": a filter and a should, together."""
        from infra import graph_gateway

        client = self._client({"hits": {"hits": [], "total": {"value": 0}}})
        with patch.object(graph_gateway, "_client", return_value=client):
            graph_gateway.OpenSearchGraphGateway().assets_with(
                _T, [["mateo"]], True, 10, any_of=[["priya"], ["owen"]]
            )
        query = _caller(client)
        assert {"terms": {"entity_ids": ["mateo"]}} in query["filter"]
        assert query["should"] == [
            {"terms": {"entity_ids": ["priya"]}},
            {"terms": {"entity_ids": ["owen"]}},
        ]
        assert query["minimum_should_match"] == 1

    def test_hop_reads_the_requested_direction(self):
        from infra import graph_gateway

        client = self._client(
            {
                "hits": {
                    "hits": [
                        {
                            "_source": {
                                "relationship_type": "affiliated-with",
                                "source_id": KESSLER,
                                "source_type": "person",
                                "target_id": UNITY,
                                "target_type": "organization",
                            }
                        }
                    ]
                }
            }
        )
        with patch.object(graph_gateway, "_client", return_value=client):
            edges = graph_gateway.OpenSearchGraphGateway().related_entities(
                _T, [KESSLER], ("affiliated-with",), "out", "organization", 200
            )
        assert edges == [
            {
                "fromId": KESSLER,
                "otherId": UNITY,
                "otherType": "organization",
                "relationshipType": "affiliated-with",
            }
        ]
        kwargs = client.search.call_args.kwargs
        assert kwargs["index"] == f"entities_{_T}_read"
        assert kwargs["body"]["query"]["bool"]["filter"] == [
            {"term": {"tenant_id": _T}},
            {"term": {"document_kind": "relationship"}},
        ]
        # A hop follows entity edges only.
        assert _caller(client)["must_not"] == [{"term": {"source_type": "asset"}}]

    def test_a_failed_read_raises_rather_than_returning_nothing(self):
        from infra import graph_gateway

        client = MagicMock()
        client.search.side_effect = RuntimeError("index_not_found_exception")
        with (
            patch.object(graph_gateway, "_client", return_value=client),
            pytest.raises(graph_gateway.GraphReadUnavailable),
        ):
            graph_gateway.OpenSearchGraphGateway().find_entities(_T, "x", None, 5)


def _event(body):
    return {
        "httpMethod": "POST",
        "path": "/search/graph",
        "resource": "/search/graph",
        "pathParameters": None,
        "queryStringParameters": {},
        "headers": {"Content-Type": "application/json"},
        "body": body if isinstance(body, str) else json.dumps(body),
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "r",
            "httpMethod": "POST",
            "path": "/search/graph",
        },
        "stageVariables": None,
    }


class TestRoute:
    @pytest.fixture
    def ctx(self):
        with patch("routes.graph_search.get_current_context") as fn:
            fn.return_value = MagicMock(tenant_id="t1", user_id="u1")
            yield

    def _resolve(self, body):
        from handler import app

        return app.resolve(_event(body), None)

    def test_runs_the_plan(self, ctx):
        with patch(
            "routes.graph_search._gateway", FakeGateway(candidates=_RESOLVING, segments=[_CUE])
        ):
            response = self._resolve(_BOTH_PLAN)
        assert response["statusCode"] == 200, response["body"]
        data = json.loads(response["body"])["data"]
        assert data["status"] == "ok"
        assert data["segments"][0]["lane"] == "audio.speaker-turns"

    def test_an_invalid_plan_is_a_400_naming_the_field(self, ctx):
        response = self._resolve({"entities": []})
        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert "GRAPH_PLAN_INVALID" in json.dumps(body)
        assert "$.entities" in json.dumps(body)

    def test_a_read_failure_is_a_503(self, ctx):
        from infra.graph_gateway import GraphReadUnavailable

        broken = FakeGateway()
        broken.find_entities = MagicMock(side_effect=GraphReadUnavailable("down"))
        with patch("routes.graph_search._gateway", broken):
            response = self._resolve(_BOTH_PLAN)
        assert response["statusCode"] == 503
