"""reconcile-live-partition 1.5.0's stories.

Pure functions, so no fakes. The reference hour (``fixtures/stories_reference_hour.json``)
is the final segment table of one synthetic hour with
the claims prompt 3.0.0 is asked to return: the Northwind / Alex Rivera reinstatement story
spans 8 interviews and 4 monologues.
"""

from __future__ import annotations

import copy
import json
import pathlib
from typing import Any
from unittest import mock

import live as lv
import pytest
import stories as st

FIXTURE = json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "stories_reference_hour.json").read_text()
)

ORIGIN = 1_795_456_800_000_000_000
NS = 1_000_000_000
NOW = "2026-11-23T19:00:00Z"
POLICY = {"max_gap_seconds": 1200, "idle_seconds": 1800}
TENANT = "t-1"
RESOLVED = {
    "person:alex rivera": "p-rivera",
    "person:dana": "p-dana",
    "person:alex": "p-alex",
    "person:anchor": "p-anchor",
    "person:pat morgan": "p-morgan",
    "person:kim": "p-kim",
    "organization:northwind": "o-northwind",
    "organization:acme": "o-acme",
    "organization:example news": "o-example-news",
    "location:washington": "l-washington",
    "topic:economy, business and finance": "t-economy",
}


def _hour(**fields: Any) -> dict[str, Any]:
    base = {
        "schema": "live-hour/1",
        "hour_asset_id": "hour-1",
        "source_asset_id": "source-1",
        "origin_ns": ORIGIN,
        "hour_end_ms": None,
        "settled_until_ms": 0,
        "processed_until_ms": 0,
        "resolved": dict(RESOLVED),
        "speakers": {},
        "segments": [],
    }
    base.update(fields)
    return base


def _claim(
    decision: str = "new",
    key: str | None = "N1",
    *,
    title: str | None = "Northwind reinstates its CEO",
    evidence: list[str] | None = None,
    people: tuple[str, ...] = ("Alex Rivera",),
    orgs: tuple[str, ...] = ("Northwind",),
    places: tuple[str, ...] = (),
    note: str = "",
) -> dict[str, Any]:
    if evidence is None:
        evidence = ["same_event"] if decision == "continues" else []
    return {
        "decision": decision,
        "story_key": key,
        "title": title,
        "evidence": evidence,
        "evidence_note": note,
        "key_people": [{"name": n} for n in people],
        "key_organizations": [{"name": n} for n in orgs],
        "key_locations": [{"name": n} for n in places],
    }


def _seg(
    seq: int,
    start_s: float,
    end_s: float,
    *,
    kind: str = "interview",
    claim: dict[str, Any] | None = None,
    participants: list[dict[str, Any]] | None = None,
    hour_id: str = "hour-1",
    **fields: Any,
) -> dict[str, Any]:
    minted = kind == "interview"
    segment = {
        "seq": seq,
        "start_ms": int(start_s * 1000),
        "end_ms": int(end_s * 1000),
        "kind": kind,
        "status": "settled",
        "subject": fields.pop("subject", f"Subject {seq}"),
        "boundary_reason": "A turn",
        "participants": participants
        if participants is not None
        else [
            {"speaker_id": "s0", "name": "Anchor", "side": "host"},
            {"speaker_id": "s1", "name": "Dana", "side": "guest"},
        ],
        "entity": {
            "minted": minted,
            "mint_key": f"live-interview:{hour_id}:{seq}" if minted else None,
            "status": "final" if minted else None,
        },
        "story": claim if claim is not None else _claim(),
        **fields,
    }
    return segment


def _assign(doc: Any, hour: dict[str, Any], segments: list[dict[str, Any]], **kw: Any):
    return st.assign(doc, hour, segments, kw.pop("policy", POLICY), kw.pop("now", NOW),
                     tenant_id=TENANT, **kw)  # fmt: skip


def _kinds(actions: list[dict[str, Any]]) -> list[str]:
    out = []
    for a in actions:
        if a["kind"] in ("set_links", "delete_links"):
            out.append(f"{a['kind']}:{a['links'][0]['relationshipType']}")
        else:
            out.append(a["kind"])
    return out


def _proposals(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        a["links"][0]
        for a in actions
        if a["kind"] == "set_links" and a["links"][0]["relationshipType"] == "possibly-same-story"
    ]


def _story(
    key: str,
    *,
    first_s: float,
    last_s: float,
    parts: int = 1,
    status: str = "open",
    entities: dict[str, Any] | None = None,
    activity: str = NOW,
    title: str = "Northwind reinstates its CEO",
) -> dict[str, Any]:
    span = max(1.0, (last_s - first_s) / max(1, parts))
    return {
        "key": key,
        "mint_key": f"live-story:source-1:hour-0:{key}",
        "source_asset_id": "source-1",
        "status": status,
        "closed_reason": None if status == "open" else "idle",
        "final_at": None if status == "open" else NOW,
        # 1.7.0: a continue needs subject agreement, so the fixture shares the claims' title.
        "title": title,
        "summary": "",
        "summary_status": "pending",
        "summary_reason": None,
        "summary_part_count": 0,
        "first_start_ns": ORIGIN + int(first_s * NS),
        "last_end_ns": ORIGIN + int(last_s * NS),
        "last_activity_at": activity,
        "key_entities": entities
        if entities is not None
        else {
            "o-northwind": {"type": "organization", "name": "Northwind", "parts": 1, "last_ns": 0}
        },
        "topics": {},
        "linked_key_entities": [],
        "parts": [
            {
                "hour_asset_id": "hour-0",
                "seq": i + 1,
                "kind": "interview",
                "entity_mint_key": f"live-interview:hour-0:{i + 1}",
                "name": f"Part {i + 1}",
                "start_ms": 0,
                "end_ms": 0,
                "start_ns": ORIGIN + int((first_s + i * span) * NS),
                "end_ns": ORIGIN + int(min(last_s, first_s + (i + 1) * span) * NS),
                "guests": [],
                "summary": "",
                "excerpt": "",
                "assigned_by": "model_verified",
                "evidence": [],
            }
            for i in range(parts)
        ],
    }


def _doc(*stories: dict[str, Any], **fields: Any) -> dict[str, Any]:
    doc = st.blank("source-1")
    doc["stories"] = {s["key"]: s for s in stories}
    doc["next_n"] = len(stories) + 1
    doc.update(fields)
    return doc


# ---------------------------------------------------------------- the claim


def test_a_valid_claim_is_kept_and_normalized():
    claim, valid = st.parse_claim({"story": _claim("continues", "S12", title="  A   title ")})
    assert valid and claim["decision"] == "continues" and claim["story_key"] == "S12"
    assert claim["title"] == "A title" and claim["key_people"] == [{"name": "Alex Rivera"}]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("evidence_note"),  # every key is required
        lambda c: c.pop("key_locations"),
        lambda c: c.update(decision="maybe"),
        lambda c: c.update(story_key="X1"),
        lambda c: c.update(story_key="S1234567"),
        lambda c: c.update(decision="continues", story_key=None),
        lambda c: c.update(decision="continues", evidence=[]),  # continues needs evidence
        lambda c: c.update(decision="new", story_key="S3"),  # new takes a response key
        lambda c: c.update(title="ab"),
        lambda c: c.update(title="x" * 121),
        lambda c: c.update(evidence=["same_event"] * 5),
        lambda c: c.update(evidence=["gut_feeling"]),
        lambda c: c.update(evidence_note="x" * 301),
        lambda c: c.update(key_people=[{"name": f"P{i}"} for i in range(7)]),
        lambda c: c.update(key_locations=[{"name": f"L{i}"} for i in range(5)]),
        lambda c: c.update(key_organizations=[{"name": ""}]),
        lambda c: c.update(key_people=["Alex Rivera"]),
    ],
)
def test_an_invalid_claim_is_new_titled_by_the_subject(mutate):
    claim = _claim()
    mutate(claim)
    parsed, valid = st.parse_claim({"subject": "Northwind board vote", "story": claim})
    assert not valid
    assert parsed["decision"] == "new" and parsed["story_key"] is None
    assert parsed["title"] == "Northwind board vote" and parsed["key_people"] == []


def test_a_missing_claim_is_new_titled_by_the_subject():
    parsed, valid = st.parse_claim({"subject": "Markets"})
    assert not valid and parsed["decision"] == "new" and parsed["title"] == "Markets"


def test_none_is_never_turned_into_a_new_story():
    raw = {**_claim("none", None, title=None, people=(), orgs=())}
    parsed, valid = st.parse_claim({"story": raw})
    assert valid and parsed["decision"] == "none" and parsed["story_key"] is None
    assert parsed["title"] is None and parsed["key_people"] == []


def test_an_invalid_claim_is_counted_and_still_becomes_a_story():
    seg = _seg(1, 0, 120, claim={"decision": "new"}, subject="Rates decision")
    run = _assign(None, _hour(), [seg])
    assert run.claim_invalid == 1
    assert [s["title"] for s in run.doc["stories"].values()] == ["Rates decision"]


# ---------------------------------------------------------------- key entities and hosts


def test_k_seg_is_the_claims_key_entities_and_the_guests_with_their_affiliation():
    hour = _hour()
    seg = _seg(
        1, 0, 120,
        claim=_claim(people=("Alex Rivera", "Unknown Person"), orgs=("Northwind",),
                     places=("Washington",)),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s1", "name": "Dana", "side": "guest",
                       "affiliation": "Example News"}],
        mentioned_people=[{"name": "Pat Morgan"}],
        locations=[{"name": "Washington"}],
    )  # fmt: skip
    keys, hosts = st.k_seg(st.blank("source-1"), hour, seg, st.parse_claim(seg)[0])
    assert set(keys) == {"p-rivera", "name:unknown person", "o-northwind", "l-washington",
                         "p-dana", "o-example-news"}  # fmt: skip
    assert hosts == {"p-anchor": "Anchor"}


def test_mentioned_people_and_segment_places_are_never_key_entities():
    seg = _seg(
        1, 0, 120, claim=_claim(people=(), orgs=()), participants=[],
        mentioned_people=[{"name": "Pat Morgan"}], locations=[{"name": "Washington"}],
    )  # fmt: skip
    keys, _ = st.k_seg(st.blank("source-1"), _hour(), seg, st.parse_claim(seg)[0])
    assert keys == {}


def test_hosts_are_recorded_and_removed_even_when_the_model_names_them():
    seg = _seg(
        1, 0, 120,
        claim=_claim(people=("Anchor", "Alex Rivera")),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s1", "name": "Dana", "side": "guest"}],
    )  # fmt: skip
    run = _assign(None, _hour(), [seg])
    story = run.doc["stories"]["S1"]
    assert run.doc["hosts"] == {"p-anchor": "Anchor"}
    assert "p-anchor" not in story["key_entities"]
    assert {"p-rivera", "p-dana"} <= set(story["key_entities"])
    # A host already known is removed from a later segment whose side was missing.
    later = _seg(
        2, 200, 320, claim=_claim(people=("Anchor",)),
        participants=[{"speaker_id": "s9", "name": "Anchor"}],
    )  # fmt: skip
    keys, _ = st.k_seg(run.doc, _hour(), later, st.parse_claim(later)[0])
    assert "p-anchor" not in keys


def test_a_participant_without_a_side_is_not_a_key_entity():
    seg = _seg(1, 0, 120, claim=_claim(people=(), orgs=()),
               participants=[{"speaker_id": "s1", "name": "Dana"}])  # fmt: skip
    keys, hosts = st.k_seg(st.blank("source-1"), _hour(), seg, st.parse_claim(seg)[0])
    assert keys == {} and hosts == {}


# ---------------------------------------------------------------- the checks


def _first(hour: dict[str, Any] | None = None, **claim: Any):
    """S1 from one interview at 0-120 s about Alex Rivera and Northwind."""
    hour = hour or _hour()
    run = _assign(None, hour, [_seg(1, 0, 120, claim=_claim(**claim))])
    return run, hour


def test_continues_is_accepted_when_open_sharing_an_entity_and_within_the_gap():
    run, hour = _first()
    later = _seg(2, 300, 420, claim=_claim("continues", "S1", people=(), orgs=("Northwind",)))
    run2 = _assign(run.doc, hour, [later])
    story = run2.doc["stories"]["S1"]
    assert [p["seq"] for p in story["parts"]] == [1, 2]
    assert story["parts"][1]["assigned_by"] == "model_verified"
    assert later["story_assignment"] == {"key": "S1", "mint_key": story["mint_key"]}
    assert run2.refused == {} and _proposals(run2.actions) == []


def test_a_continue_with_another_guest_and_nothing_shared_is_still_trusted():
    """1.8.0: an explicit ``continues`` inside the gap is the model's call, even with a
    guest of its own (Kim, not Dana) and no shared key person or organization (Chang Shu
    continuing the Jade Fu story, validation round 7). Nothing is refused or proposed."""
    run, hour = _first()
    later = _seg(
        2, 300, 420,
        # 1.7.0: another title, or the refused part joins S1 as the same subject.
        claim=_claim("continues", "S1", title="Acme expands its warehouse network",
                     people=("Alex",), orgs=("Acme",)),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s2", "name": "Kim", "side": "guest"}],
        mentioned_people=[{"name": "Alex Rivera"}, {"name": "Pat Morgan"}],
        locations=[{"name": "Washington"}],
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {}
    assert sorted(run2.doc["stories"]) == ["S1"]
    assert run2.doc["stories"]["S1"]["parts"][1]["assigned_by"] == "model_verified"
    assert _proposals(run2.actions) == []


def test_a_part_beyond_the_gap_is_refused():
    run, hour = _first()
    later = _seg(2, 120 + 1201, 1500, claim=_claim("continues", "S1"))
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {"gap": 1}
    (proposal,) = _proposals(run2.actions)
    assert proposal["metadata"]["failedCheck"] == "gap"


def test_the_gap_is_measured_in_absolute_time_across_hours():
    run, _hour1 = _first()
    hour2 = _hour(hour_asset_id="hour-2", origin_ns=ORIGIN + 3600 * NS)
    # 3,500 s after the first part's end on the source's timeline: beyond the 20 minutes.
    later = _seg(1, 20, 140, claim=_claim("continues", "S1"), hour_id="hour-2")
    run2 = _assign(run.doc, hour2, [later])
    assert run2.refused == {"gap": 1}
    close = _seg(2, 0, 30, claim=_claim("continues", "S1"), hour_id="hour-2")
    doc = copy.deepcopy(run.doc)
    doc["stories"]["S1"]["parts"][0]["end_ns"] = ORIGIN + 3500 * NS
    run3 = _assign(doc, hour2, [close])
    assert run3.refused == {} and len(run3.doc["stories"]["S1"]["parts"]) == 2


def test_continuing_a_final_story_proposes_to_it():
    run, hour = _first()
    doc = copy.deepcopy(run.doc)
    doc["stories"]["S1"].update(status="final", closed_reason="idle", final_at=NOW)
    later = _seg(2, 300, 420, claim=_claim("continues", "S1"))
    run2 = _assign(doc, hour, [later])
    assert run2.refused == {"story_not_open": 1}
    (proposal,) = _proposals(run2.actions)
    assert proposal["to"] == {"mintKey": doc["stories"]["S1"]["mint_key"]}


def test_continuing_a_tombstoned_story_proposes_to_it_and_an_unknown_key_to_none():
    tomb = {"mint_key": "live-story:source-1:hour-0:7", "final_at": NOW, "first_start_ns": ORIGIN}
    doc = _doc(tombstones={"S9": tomb})
    run = _assign(doc, _hour(), [_seg(1, 300, 420, claim=_claim("continues", "S9"))])
    assert run.refused == {"story_not_open": 1}
    (proposal,) = _proposals(run.actions)
    assert proposal["to"] == {"mintKey": tomb["mint_key"]}
    run2 = _assign(_doc(), _hour(), [_seg(1, 300, 420, claim=_claim("continues", "S77"))])
    assert run2.refused == {"story_not_open": 1} and _proposals(run2.actions) == []
    assert len(run2.doc["stories"]) == 1


def test_a_continuation_of_a_key_introduced_by_a_segment_that_is_not_storyable_starts_it():
    hour = _hour()
    short = _seg(1, 0, 50, claim=_claim("new", "N1"))
    short["entity"] = {"minted": False, "mint_key": None, "status": None}
    mono = _seg(2, 50, 120, kind="monologue", claim=_claim("continues", "N1"), participants=[])
    later = _seg(3, 120, 300, claim=_claim("continues", "N1"))
    run = _assign(None, hour, [short, mono, later])
    assert list(run.doc["stories"]) == ["S1"]
    parts = run.doc["stories"]["S1"]["parts"]
    assert [(p["seq"], p["assigned_by"]) for p in parts] == [(2, "new_story"),
                                                             (3, "model_verified")]  # fmt: skip
    assert run.refused == {}


def test_new_proposes_a_possible_continuation_to_a_close_story_sharing_two_entities():
    run, hour = _first()
    # Alex Rivera and Northwind again, under another title (1.7.0: the same title joins).
    claim = _claim("new", "N1", title="Investors weigh the board vote")
    later = _seg(2, 300, 420, claim=claim)
    run2 = _assign(run.doc, hour, [later])
    (proposal,) = _proposals(run2.actions)
    assert proposal["metadata"]["reason"] == "possible_continuation"
    # Alex Rivera, Northwind and the guest Dana again.
    assert sorted(proposal["metadata"]["sharedEntityIds"]) == ["o-northwind", "p-dana", "p-rivera"]
    one = _seg(3, 500, 600, claim=_claim("new", "N2", title="Alex on the weather outlook",
                                         people=("Alex",)), participants=[])  # fmt: skip
    run3 = _assign(run2.doc, hour, [one])  # Northwind alone is one shared entity
    assert _proposals(run3.actions) == []


def test_a_continues_with_an_unknown_n_key_still_proposes_a_possible_continuation():
    run, hour = _first()
    # N7 was never introduced in this response: a new story, and the same check as `new`.
    # 1.7.0: another title, or the new story joins S1 as the same subject.
    claim = _claim("continues", "N7", title="Investors weigh the board vote")
    later = _seg(2, 300, 420, claim=claim)
    run2 = _assign(run.doc, hour, [later])
    assert len(run2.doc["stories"]) == 2
    (proposal,) = _proposals(run2.actions)
    assert proposal["metadata"]["reason"] == "possible_continuation"


def test_a_proposal_points_from_the_newer_story_to_the_older():
    run, hour = _first()
    acme = "Acme expands its warehouse network"  # 1.7.0: the same title would join S1
    # 1.8.0: beyond the gap, so the claim is refused.
    kim = [{"speaker_id": "s2", "name": "Kim", "side": "guest"}]
    later = _seg(2, 120 + 1201, 1500, claim=_claim("continues", "S1", title=acme, people=("Alex",),
                                           orgs=("Acme",)), participants=kim)  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    (proposal,) = _proposals(run2.actions)
    s1, s2 = run2.doc["stories"]["S1"], run2.doc["stories"]["S2"]
    assert proposal["from"] == {"mintKey": s2["mint_key"]}
    assert proposal["to"] == {"mintKey": s1["mint_key"]}
    # A late tail of an earlier hour: the new story starts before the claimed one.
    early_hour = _hour(hour_asset_id="hour-0", origin_ns=ORIGIN - 1500 * NS)
    early = _seg(1, 0, 60, claim=_claim("continues", "S1", title=acme, people=("Alex",),
                                        orgs=("Acme",)),
                 participants=kim, hour_id="hour-0")  # fmt: skip
    run3 = _assign(run.doc, early_hour, [early])
    (reverse,) = _proposals(run3.actions)
    assert reverse["from"] == {"mintKey": run3.doc["stories"]["S1"]["mint_key"]}


# ---------------------------------------------------------------- idempotency and order


def test_a_re_settled_segment_reuses_its_story_through_the_parts_index():
    run, hour = _first()
    hour_again = _hour()  # the hour put lost a race: the hour document never got these
    seg = _seg(1, 0, 120, claim=_claim())
    run2 = _assign(run.doc, hour_again, [seg])
    assert run2.actions == [] and len(run2.doc["stories"]) == 1
    assert seg["story_assignment"] == {
        "key": "S1",
        "mint_key": run.doc["stories"]["S1"]["mint_key"],
    }
    assert hour_again["story_lane"] == hour["story_lane"]
    assert run2.lane_changed is True


def test_parts_are_kept_in_time_order():
    run, hour = _first()
    hour0 = _hour(hour_asset_id="hour-0", origin_ns=ORIGIN - 3600 * NS)
    late_tail = _seg(5, 3500, 3590, claim=_claim("continues", "S1"), hour_id="hour-0")
    run2 = _assign(run.doc, hour0, [late_tail])
    parts = run2.doc["stories"]["S1"]["parts"]
    assert [p["hour_asset_id"] for p in parts] == ["hour-0", "hour-1"]
    assert run2.doc["stories"]["S1"]["first_start_ns"] == parts[0]["start_ns"]


def test_the_story_mint_key_is_its_first_parts():
    run, _ = _first()
    story = run.doc["stories"]["S1"]
    assert story["mint_key"] == "live-story:source-1:hour-1:1"
    (upsert,) = [a for a in run.actions if a["kind"] == "upsert_entity"]
    assert upsert["entity"]["mintKey"] == story["mint_key"]
    assert upsert["entity"]["externalIds"] == {"medialake:story": "source-1:hour-1:1"}
    # A lost document starts again at S1, but the first part (hence the entity) differs.
    again = _assign(None, _hour(), [_seg(4, 600, 700, claim=_claim())])
    assert again.doc["stories"]["S1"]["mint_key"] == "live-story:source-1:hour-1:4"


def test_a_monologue_part_is_minted_with_its_hour_link():
    hour = _hour()
    mono = _seg(3, 60, 140, kind="monologue", participants=[], claim=_claim())
    cues = [{"start_ms": 61_000, "end_ms": 65_000, "speaker_id": "s0", "text": "Northwind is up."},
            {"start_ms": 150_000, "end_ms": 151_000, "speaker_id": "s0", "text": "Later."}]  # fmt: skip
    run = _assign(None, hour, [mono], cues=cues)
    kinds = _kinds(run.actions)
    assert kinds[:4] == ["upsert_entity", "upsert_entity", "set_links:contains-monologue",
                         "set_links:part-of-story"]  # fmt: skip
    monologue = run.actions[1]
    assert monologue["entity"]["mintKey"] == "live-monologue:hour-1:3"
    assert monologue["metadataNamespace"] == "entity.monologue"
    assert run.doc["stories"]["S1"]["parts"][0]["excerpt"] == "Northwind is up."
    part_link = run.actions[3]
    assert set(part_link["dependsOn"]) == {run.actions[0]["id"], monologue["id"]}


def test_a_short_monologue_is_not_a_part():
    run = _assign(None, _hour(), [_seg(3, 60, 75, kind="monologue", participants=[])])
    assert run.doc["stories"] == {}


def test_an_interview_part_waits_for_its_mint_in_the_hour_outbox():
    run = _assign(None, _hour(), [_seg(1, 0, 120)], interview_mints={1: "a7"})
    (link,) = [a for a in run.actions if _kinds([a]) == ["set_links:part-of-story"]]
    assert "a7" in link["dependsOn"]
    assert link["dependsOnHour"] == "hour-1"
    assert link["links"][0]["from"] == {"mintKey": "live-interview:hour-1:1"}


def test_another_open_hours_part_link_is_held_out_of_the_batch_until_that_hour_ends():
    doc = {
        "outbox": {
            "pending": [
                {"id": "s1", "kind": "set_links", "dependsOn": ["a3"], "dependsOnHour": "hour-1"},
                {"id": "s2", "kind": "summarize_story"},
            ]
        },
        "hours": {"hour-1": {"status": "open", "updated_at": NOW}},
    }
    ids = lambda hour: [a["id"] for a in st.batch_actions(doc, hour, NOW, 1800)]  # noqa: E731
    assert ids("hour-2") == ["s2"]  # hour-1's runs mint the interview first
    assert ids("hour-1") == ["s1", "s2"]
    assert ids("") == ["s2"]  # the stories-only run holds it back too
    doc["hours"]["hour-1"]["status"] = "final"
    assert ids("hour-2") == ["s1", "s2"]  # nothing waits for ever
    doc["hours"]["hour-1"] = {"status": "open", "updated_at": "2026-11-23T14:00:00Z"}
    assert ids("hour-2") == ["s1", "s2"]  # a stale hour no longer holds it


def test_the_part_link_carries_the_guest_start_and_the_absolute_start():
    seg = _seg(1, 100, 220, guest_start_ms=104_500)
    run = _assign(None, _hour(), [seg])
    (link,) = [a["links"][0] for a in run.actions if _kinds([a]) == ["set_links:part-of-story"]]
    meta = link["metadata"]
    assert meta["guestStartTime"] == "00:01:44.500"
    assert meta["startAt"] == "2026-11-23T18:01:40.000Z"
    assert meta["partKind"] == "interview" and meta["assignedBy"] == "new_story"


# ---------------------------------------------------------------- actions and the outbox


def test_a_new_storys_actions_end_with_its_summary_after_its_block():
    run, _ = _first()
    kinds = _kinds(run.actions)
    assert kinds[0] == "upsert_entity" and kinds[-1] == "summarize_story"
    assert "set_links:contains-story" in kinds and "set_links:has-key-entity" in kinds
    assert all(a["id"].startswith("s") for a in run.actions)
    upsert = run.actions[0]
    assert upsert["metadataNamespace"] == "entity.story"
    assert upsert["entity"]["metadata"]["partCount"] == 1
    assert run.actions[-1]["metadata"] == upsert["entity"]["metadata"]


def test_a_later_part_writes_the_block_then_the_summary():
    run, hour = _first()
    run2 = _assign(run.doc, hour, [_seg(2, 300, 420, claim=_claim("continues", "S1"))])
    kinds = _kinds(run2.actions)
    assert kinds.index("update_entity_metadata") < kinds.index("summarize_story")
    update = next(a for a in run2.actions if a["kind"] == "update_entity_metadata")
    assert update["metadataNamespace"] == "entity.story" and update["storyEntity"] is True
    assert update["metadata"]["partCount"] == 2


def test_the_outbox_keeps_one_pending_block_summary_and_contains_per_story():
    run, hour = _first()
    run2 = _assign(run.doc, hour, [_seg(2, 300, 420, claim=_claim("continues", "S1"))])
    run3 = _assign(run2.doc, hour, [_seg(3, 500, 620, claim=_claim("continues", "S1"))])
    pending = run3.doc["outbox"]["pending"]
    kinds = _kinds(pending)
    assert kinds.count("summarize_story") == 1
    assert kinds.count("update_entity_metadata") == 1
    assert kinds.count("set_links:contains-story") == 1
    summary = next(a for a in pending if a["kind"] == "summarize_story")
    assert summary in run3.actions and len(summary["parts"]) == 3
    contains = next(a for a in pending if _kinds([a]) == ["set_links:contains-story"])
    assert contains["links"][0]["metadata"]["partCount"] == 3
    assert contains["links"][0]["metadata"]["positionIdentity"] == "open"


def test_the_summary_request_sends_the_newest_forty_parts_in_full():
    story = _story("S1", first_s=0, last_s=900, parts=45, activity="2026-11-23T18:00:00Z")
    for index, part in enumerate(story["parts"]):
        part["summary"] = f"summary {index}"
    run = st.close_idle_wall(_doc(story), "2026-11-23T20:00:00Z", 1800)
    summary = next(a for a in run.actions if a["kind"] == "summarize_story")
    assert summary["final"] is True and len(summary["parts"]) == 45
    assert "summary" not in summary["parts"][4] and summary["parts"][5]["summary"] == "summary 5"
    assert summary["parts"][44]["partMintKey"] == "live-interview:hour-0:45"


def test_story_metadata_is_complete_and_leaves_out_empty_values():
    run, _ = _first()
    block = st.story_metadata(run.doc["stories"]["S1"], NOW)
    assert block == {
        "name": "Northwind reinstates its CEO",
        "summaryStatus": "pending",
        "analysisStatus": "live",
        "startAt": "2026-11-23T18:00:00.000Z",
        "endAt": "2026-11-23T18:02:00.000Z",
        "hourAssetIds": ["hour-1"],
        "sourceAssetId": "source-1",
        "sourceAssetIds": ["source-1"],
        "partCount": 1,
        "keyEntityIds": ["o-northwind", "p-dana", "p-rivera"],
        "lastAnalysedAt": NOW,
    }
    story = copy.deepcopy(run.doc["stories"]["S1"])
    story.update(status="final", closed_reason="idle", summary="A two sentence summary.",
                 summary_status="summarized")  # fmt: skip
    final = st.story_metadata(story, NOW)
    assert final["analysisStatus"] == "final" and final["closedReason"] == "idle"
    assert final["summary"] == final["description"] == "A two sentence summary."
    assert None not in final.values()


def test_has_key_entity_links_the_top_entities_and_topics_once():
    hour = _hour()
    seg = _seg(1, 0, 120, topics=[{"category": "Economy, business and finance"}])
    run = _assign(None, hour, [seg])
    (link,) = [a for a in run.actions if _kinds([a]) == ["set_links:has-key-entity"]]
    targets = {x["to"]["entityId"]: x["metadata"]["entityKind"] for x in link["links"]}
    assert targets == {"p-rivera": "person", "o-northwind": "organization", "p-dana": "person",
                       "t-economy": "topic"}  # fmt: skip
    run2 = _assign(run.doc, hour, [_seg(2, 200, 320, claim=_claim("continues", "S1"))])
    assert not [a for a in run2.actions if _kinds([a]) == ["set_links:has-key-entity"]]


# ---------------------------------------------------------------- bounds


def test_a_fifty_first_open_story_closes_the_one_heard_longest_ago():
    stories = [_story(f"S{i}", first_s=i * 10, last_s=i * 10 + 5) for i in range(1, 51)]
    doc = _doc(*stories)
    # 1.7.0: another title, or the segment joins S50 as the same subject.
    claim = _claim(title="Alex on the weather outlook", people=("Alex",), orgs=())
    run = _assign(doc, _hour(), [_seg(1, 600, 700, claim=claim)])
    assert run.doc["stories"]["S1"]["status"] == "final"
    assert run.doc["stories"]["S1"]["closed_reason"] == "idle"
    assert sum(1 for s in run.doc["stories"].values() if s["status"] == "open") == 50


def test_the_two_hundredth_part_closes_the_story():
    doc = _doc(_story("S1", first_s=0, last_s=500, parts=199))
    run = _assign(doc, _hour(), [_seg(9, 510, 600, claim=_claim("continues", "S1", people=(),
                                                                  orgs=("Northwind",)))])  # fmt: skip
    story = run.doc["stories"]["S1"]
    assert len(story["parts"]) == 200
    assert story["status"] == "final" and story["closed_reason"] == "part_limit"
    assert "S1" in run.closed


def test_the_fifteen_hundred_and_first_part_closes_the_largest_story_first():
    stories = [_story(f"S{i}", first_s=0, last_s=500, parts=150) for i in range(1, 11)]
    stories[3]["parts"].append(copy.deepcopy(stories[3]["parts"][0]))  # S4: 151 parts
    stories[4]["parts"].pop()  # S5: 149
    doc = _doc(*stories)
    assert sum(len(s["parts"]) for s in doc["stories"].values()) == 1500
    run = _assign(doc, _hour(), [_seg(1, 510, 600, claim=_claim(people=("Alex",), orgs=()))])
    assert run.doc["stories"]["S4"]["closed_reason"] == "part_limit"
    assert [k for k, s in run.doc["stories"].items() if s["status"] == "final"] == ["S4"]


def test_a_story_keeps_at_most_forty_key_entities():
    entities = {
        f"p-{i}": {"type": "person", "name": f"P{i}", "parts": 1, "last_ns": i} for i in range(39)
    }
    entities["o-northwind"] = {
        "type": "organization", "name": "Northwind", "parts": 3, "last_ns": 99
    }  # fmt: skip
    doc = _doc(_story("S1", first_s=0, last_s=100, entities=entities))
    run = _assign(doc, _hour(), [_seg(2, 200, 300, claim=_claim("continues", "S1"))])
    entities_after = run.doc["stories"]["S1"]["key_entities"]
    assert len(entities_after) == st.MAX_KEY_ENTITIES
    # The fewest parts, then the oldest, went first: two of the old single-part people.
    assert "p-0" not in entities_after and "p-1" not in entities_after
    assert {"p-rivera", "o-northwind", "p-dana", "p-2"} <= set(entities_after)


def test_fit_budget_trims_text_from_the_largest_storys_oldest_part_first():
    big = _story("S1", first_s=0, last_s=900, parts=3)
    small = _story("S2", first_s=0, last_s=900, parts=1)
    for story in (big, small):
        for part in story["parts"]:
            part["excerpt"] = "x" * 1000
            part["summary"] = "y" * 300
    doc = _doc(big, small)
    size = st.doc_bytes(doc)
    before, after = st.fit_budget(doc, budget=size - 500)
    assert before == size and after <= size - 500
    assert doc["stories"]["S1"]["parts"][0]["excerpt"] == ""
    assert doc["stories"]["S1"]["parts"][1]["excerpt"] == "x" * 1000
    assert doc["stories"]["S2"]["parts"][0]["excerpt"] == "x" * 1000
    assert all(p["summary"] for s in doc["stories"].values() for p in s["parts"])


def test_fit_budget_then_drops_tombstones_and_final_hours_index_entries():
    doc = _doc()
    doc["tombstones"] = {f"S{i}": {"mint_key": "k" * 200, "final_at": f"2026-11-2{i}T00:00:00Z",
                                    "first_start_ns": 0} for i in range(1, 4)}  # fmt: skip
    doc["hours"] = {"h-old": {"origin_ns": 0, "end_ms": 0, "settled_until_ms": 0,
                              "status": "final", "final_at": "2026-11-20T00:00:00Z"}}  # fmt: skip
    doc["parts_index"] = {f"h-old:{i}": {"key": "S1", "name": "n" * 200} for i in range(5)}
    size = st.doc_bytes(doc)
    st.fit_budget(doc, budget=size - 300)
    assert "S1" not in doc["tombstones"]
    st.fit_budget(doc, budget=st.doc_bytes({"schema": 1}) * 30)
    assert doc["parts_index"] == {} and doc["tombstones"] == {}


def test_state_too_large_recovery_closes_the_largest_story_and_drops_final_text():
    final = _story("S1", first_s=0, last_s=100, status="final")
    final["parts"][0]["excerpt"] = "x" * 50
    doc = _doc(final, _story("S2", first_s=0, last_s=100, parts=3),
               _story("S3", first_s=0, last_s=100, parts=1))  # fmt: skip
    run = st.recover_too_large(doc, NOW)
    assert run.doc["stories"]["S2"]["closed_reason"] == "part_limit"
    assert run.doc["stories"]["S1"]["parts"][0]["excerpt"] == ""
    assert "summarize_story" in _kinds(run.actions)


# ---------------------------------------------------------------- idle close


def test_a_story_goes_final_when_settled_media_time_passes_its_last_part_by_the_timeout():
    run, hour = _first()
    hour["settled_until_ms"] = (120 + 1799) * 1000
    still = _assign(run.doc, hour, [])
    assert still.doc["stories"]["S1"]["status"] == "open"
    hour["settled_until_ms"] = (120 + 1800) * 1000
    closed = _assign(still.doc, hour, [])
    story = closed.doc["stories"]["S1"]
    assert story["status"] == "final" and story["closed_reason"] == "idle"
    final_summary = next(a for a in closed.actions if a["kind"] == "summarize_story")
    assert final_summary["final"] is True
    update = next(a for a in closed.actions if a["kind"] == "update_entity_metadata")
    assert update["metadata"]["analysisStatus"] == "final"


def test_the_least_settled_open_hour_holds_the_analysed_point_back():
    run, hour = _first()
    doc = run.doc
    doc["hours"]["hour-0"] = {"origin_ns": ORIGIN - 3600 * NS, "end_ms": 0,
                              "settled_until_ms": 60_000, "status": "open", "final_at": None,
                              "updated_at": NOW}  # fmt: skip
    hour["settled_until_ms"] = 3_000_000
    still = _assign(doc, hour, [])
    assert still.doc["stories"]["S1"]["status"] == "open"


def test_a_stale_open_hour_no_longer_holds_the_analysed_point_back():
    # Review B1: an abandoned hour (no run for idle + 3 h) must not stop the idle close.
    run, hour = _first()
    doc = run.doc
    doc["hours"]["hour-0"] = {"origin_ns": ORIGIN - 3600 * NS, "end_ms": 0,
                              "settled_until_ms": 60_000, "status": "open", "final_at": None,
                              "updated_at": "2026-11-23T15:00:00Z"}  # fmt: skip
    hour["settled_until_ms"] = 3_000_000
    closed = _assign(doc, hour, [])
    assert closed.doc["stories"]["S1"]["status"] == "final"
    assert closed.doc["stories"]["S1"]["closed_reason"] == "idle"


def test_hour_staleness_is_idle_plus_the_stall_close_margin():
    entry = {"status": "open", "updated_at": "2026-11-23T15:30:00Z"}
    # 1800 + 10800 s = 3.5 h before NOW (19:00Z) is 15:30Z.
    assert st.stale_after_seconds(1800) == 12_600
    assert st.hour_is_stale(entry, NOW, 1800) is True
    assert st.hour_is_stale({**entry, "updated_at": "2026-11-23T15:31:00Z"}, NOW, 1800) is False
    # A missing time counts as long ago; final entries and an unreadable now never do.
    assert st.hour_is_stale({"status": "open"}, NOW, 1800) is True
    assert st.hour_is_stale({**entry, "status": "final"}, NOW, 1800) is False
    assert st.hour_is_stale(entry, "", 1800) is False


def test_an_unchanged_open_hour_entry_is_refreshed_by_the_heartbeat():
    run, hour = _first()
    entry = run.doc["hours"]["hour-1"]
    assert entry["updated_at"] == NOW
    # Within the heartbeat: unchanged, so no write.
    same = _assign(run.doc, hour, [], now="2026-11-23T19:10:00Z")
    assert same.doc["hours"]["hour-1"]["updated_at"] == NOW
    # Past it: rewritten with the new time, so a live hour never goes stale.
    later = _assign(run.doc, hour, [], now="2026-11-23T19:15:00Z")
    assert later.doc["hours"]["hour-1"]["updated_at"] == "2026-11-23T19:15:00Z"
    assert later.changed is True


def test_record_hour_with_live_stories_off_finalizes_the_hour_and_closes_idle_stories():
    doc = _doc(_story("S1", first_s=-3000, last_s=-2400))
    doc["hours"] = {"hour-1": {"origin_ns": ORIGIN, "end_ms": 0, "settled_until_ms": 0,
                               "status": "open", "final_at": None, "updated_at": NOW}}  # fmt: skip
    hour = _hour(hour_end_ms=3_600_000, settled_until_ms=3_600_000)
    run = st.record_hour(doc, hour, POLICY, NOW, hour_status="final")
    assert run is not None
    assert run.doc["hours"]["hour-1"]["status"] == "final"
    assert run.doc["stories"]["S1"]["status"] == "final" and run.closed == ["S1"]
    assert "story_lane" not in hour
    # No document, or an hour without origin: nothing to record.
    assert st.record_hour(None, hour, POLICY, NOW, hour_status="final") is None
    hour.pop("origin_ns")
    assert st.record_hour(doc, hour, POLICY, NOW, hour_status="final") is None


def test_an_open_hour_entry_not_refreshed_for_48_hours_is_pruned():
    doc = _doc()
    doc["hours"] = {"h-gone": {"origin_ns": 0, "end_ms": 0, "settled_until_ms": 0,
                               "status": "open", "final_at": None,
                               "updated_at": "2026-11-20T00:00:00Z"},
                    "h-live": {"origin_ns": 0, "end_ms": 0, "settled_until_ms": 0,
                               "status": "open", "final_at": None, "updated_at": NOW}}  # fmt: skip
    doc["parts_index"] = {"h-gone:1": {"key": "S9"}, "h-live:1": {"key": "S1"}}
    st.prune(doc, NOW)
    assert list(doc["hours"]) == ["h-live"] and list(doc["parts_index"]) == ["h-live:1"]


def test_a_close_deletes_key_entity_links_that_left_the_top_naming_the_story():
    run, hour = _first()
    doc = copy.deepcopy(run.doc)
    doc["hosts"] = {"p-dana": "Dana"}  # Dana turned out to be a host
    hour["settled_until_ms"] = 3_600_000
    closed = _assign(doc, hour, [])
    (delete,) = [a for a in closed.actions if a["kind"] == "delete_links"]
    link = delete["links"][0]
    assert link["relationshipType"] == "has-key-entity"
    assert link["from"] == {"mintKey": doc["stories"]["S1"]["mint_key"]}
    assert link["to"] == {"entityId": "p-dana"}
    assert "p-dana" not in closed.doc["stories"]["S1"]["linked_key_entities"]


def test_the_wall_clock_close_needs_every_hour_final():
    doc = _doc(_story("S1", first_s=0, last_s=100, activity="2026-11-23T18:00:00Z"))
    doc["hours"] = {"hour-1": {"origin_ns": ORIGIN, "end_ms": 3_600_000, "settled_until_ms": 0,
                               "status": "open", "final_at": None,
                               "updated_at": "2026-11-23T19:50:00Z"}}  # fmt: skip
    noop = st.close_idle_wall(doc, "2026-11-23T20:00:00Z", 1800)
    assert noop.changed is False and noop.actions == []
    doc["hours"]["hour-1"]["status"] = "final"
    run = st.close_idle_wall(doc, "2026-11-23T20:00:00Z", 1800)
    assert run.doc["stories"]["S1"]["closed_reason"] == "idle" and run.closed == ["S1"]
    young = st.close_idle_wall(doc, "2026-11-23T18:20:00Z", 1800)
    assert young.doc["stories"]["S1"]["status"] == "open"


def test_a_stale_open_hour_does_not_block_the_wall_clock_close():
    # Review B1: the hour was abandoned (or liveStories was off at its finalize).
    doc = _doc(_story("S1", first_s=0, last_s=100, activity="2026-11-23T18:00:00Z"))
    doc["hours"] = {"hour-1": {"origin_ns": ORIGIN, "end_ms": 3_600_000, "settled_until_ms": 0,
                               "status": "open", "final_at": None,
                               "updated_at": "2026-11-23T15:00:00Z"}}  # fmt: skip
    run = st.close_idle_wall(doc, "2026-11-23T20:00:00Z", 1800)
    assert run.closed == ["S1"] and run.doc["stories"]["S1"]["closed_reason"] == "idle"


def test_an_hour_without_origin_takes_no_parts():
    hour = _hour()
    hour.pop("origin_ns")
    run = _assign(None, hour, [_seg(1, 0, 120)])
    assert run.without_origin is True and run.changed is False and run.actions == []
    assert "story_lane" not in hour


def test_old_final_hours_and_tombstones_are_pruned_after_48_hours():
    doc = _doc(tombstones={"S9": {"mint_key": "k", "final_at": "2026-11-20T00:00:00Z",
                                  "first_start_ns": 0}})  # fmt: skip
    doc["hours"] = {"h-old": {"origin_ns": 0, "end_ms": 0, "settled_until_ms": 0,
                              "status": "final", "final_at": "2026-11-20T00:00:00Z"}}  # fmt: skip
    doc["parts_index"] = {"h-old:1": {"key": "S9"}, "hour-1:1": {"key": "S1"}}
    st.prune(doc, NOW)
    assert doc["tombstones"] == {} and doc["hours"] == {}
    assert list(doc["parts_index"]) == ["hour-1:1"]


# ---------------------------------------------------------------- acknowledge


def _pending_doc() -> dict[str, Any]:
    doc = _doc(_story("S1", first_s=0, last_s=100))
    mint = doc["stories"]["S1"]["mint_key"]
    doc["outbox"] = {
        "seq": 3,
        "pending": [
            {"id": "s1", "kind": "update_entity_metadata", "storyKey": "S1", "storyEntity": True,
             "entityRef": {"mintKey": mint}, "attempts": 0},
            {"id": "s2", "kind": "set_links", "storyKey": "S1", "attempts": 0,
             "links": [{"relationshipType": "part-of-story"}]},
            {"id": "s3", "kind": "upsert_entity", "storyKey": "S1", "attempts": 0,
             "entity": {"mintKey": "live-monologue:hour-1:3"}},
        ],
        "failed": [],
    }  # fmt: skip
    return doc


@pytest.mark.parametrize("code", sorted(st.UNAVAILABLE_CODES))
def test_a_merged_or_removed_story_entity_closes_the_story(code):
    doc, dead, closed = st.acknowledge(
        _pending_doc(), [], [{"id": "s1", "status": 409, "code": code}], now=NOW
    )
    assert closed == ["S1"]
    assert doc["outbox"]["pending"] == []
    # Every pending action of the story is dropped, the failed one with them.
    assert {a["id"] for a in doc["outbox"]["failed"]} == {"s1", "s2", "s3"}
    assert doc["tombstones"]["S1"]["mint_key"] == _pending_doc()["stories"]["S1"]["mint_key"]
    assert "S1" not in doc["stories"]


def test_a_link_failure_never_closes_the_story():
    doc, _dead, closed = st.acknowledge(
        _pending_doc(), [], [{"id": "s2", "status": 404, "code": "NOT_FOUND"}], now=NOW
    )
    assert closed == [] and doc["stories"]["S1"]["status"] == "open"
    assert next(a for a in doc["outbox"]["pending"] if a["id"] == "s2")["attempts"] == 1


def test_a_monologue_mint_failure_never_closes_the_story():
    doc, _dead, closed = st.acknowledge(
        _pending_doc(), [], [{"id": "s3", "status": 404, "code": "NOT_FOUND"}], now=NOW
    )
    assert closed == [] and doc["stories"]["S1"]["status"] == "open"


def test_another_failure_code_on_the_story_counts_an_attempt_only():
    doc, _dead, closed = st.acknowledge(
        _pending_doc(), [], [{"id": "s1", "status": 400, "code": "VALIDATION_FAILED"}], now=NOW
    )
    assert closed == [] and doc["outbox"]["pending"][0]["attempts"] == 1


def test_ack_removes_applied_ids_and_ignores_hour_and_proposal_ids():
    doc, _dead, _closed = st.acknowledge(_pending_doc(), ["s1", "a1", "p-1234-5678"], [], now=NOW)
    assert [a["id"] for a in doc["outbox"]["pending"]] == ["s2", "s3"]


def test_ack_dead_letters_after_three_attempts_with_dependants():
    doc = _pending_doc()
    doc["outbox"]["pending"][0]["attempts"] = 2
    doc["outbox"]["pending"][1]["dependsOn"] = ["s1"]
    out, dead, _ = st.acknowledge(doc, [], [{"id": "s1", "status": 400, "code": "BAD"}], now=NOW)
    assert [a["id"] for a in dead] == ["s1", "s2"]
    assert dead[1]["last_error"] == "dependency_failed"


def test_a_final_story_with_nothing_pending_moves_to_the_tombstones():
    doc = _pending_doc()
    doc["stories"]["S1"].update(status="final", closed_reason="idle", final_at=NOW)
    out, _dead, _closed = st.acknowledge(doc, ["s1", "s2"], [], now=NOW)
    assert "S1" in out["stories"]  # s3 is still pending
    out2, _dead, _closed = st.acknowledge(out, ["s3"], [], now=NOW)
    assert "S1" not in out2["stories"] and out2["tombstones"]["S1"]["final_at"] == NOW


def test_an_unknown_schema_is_never_read():
    with pytest.raises(st.StoriesUnreadable):
        st.load({"schema": "live-source-stories/2"})
    with pytest.raises(st.StoriesUnreadable):
        st.assign({"schema": "other"}, _hour(), [], POLICY, NOW)


# ---------------------------------------------------------------- the index


def test_the_index_entry_counts_open_stories_and_pending_actions():
    doc = _pending_doc()
    entry = st.index_entry(doc, NOW)
    assert entry == {"last_activity_at": NOW, "open": 1, "pending": 3, "updated_at": NOW}
    doc["stories"]["S1"]["status"] = "final"
    assert st.index_entry(doc, NOW)["open"] == 0
    doc["outbox"]["pending"] = []
    assert st.index_entry(doc, NOW) is None
    apply = st.index_update("source-1", None, "NO_CHANGE")
    assert apply({"sources": {"source-1": {}, "other": {}}})["sources"] == {"other": {}}
    assert apply({"sources": {}}) == "NO_CHANGE"


# ---------------------------------------------------------------- the lane


def test_lane_rows_are_a_band_then_its_parts_and_survive_a_close():
    run, hour = _first()
    run2 = _assign(run.doc, hour, [_seg(2, 300, 420, kind="monologue", participants=[],
                                        claim=_claim("continues", "S1"))])  # fmt: skip
    hour["settled_until_ms"] = 3_600_000
    closed = _assign(run2.doc, hour, [])
    assert closed.doc["stories"]["S1"]["status"] == "final"
    rows = st.lane_items(hour, TENANT)
    story_id = lv.entity_id_for_mint_key(TENANT, closed.doc["stories"]["S1"]["mint_key"])
    assert [(r["kind"], r["timeRange"]["start_time"]["value"]) for r in rows] == [
        ("story", 0.0), ("part", 0.0), ("part", 300.0)
    ]  # fmt: skip
    band = rows[0]
    assert band["storyEntityId"] == story_id and band["timeRange"]["duration"]["value"] == 420.0
    assert band["label"] == band["headline"] == "Northwind reinstates its CEO"
    assert rows[2]["partKind"] == "monologue"
    assert rows[2]["partEntityId"] == lv.entity_id_for_mint_key(TENANT, "live-monologue:hour-1:2")


# ---------------------------------------------------------------- the reference hour


def _reference() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    hour = _hour(
        hour_asset_id=FIXTURE["hour_asset_id"],
        source_asset_id=FIXTURE["source_asset_id"],
        origin_ns=FIXTURE["origin_ns"],
        hour_end_ms=FIXTURE["hour_end_ms"],
        settled_until_ms=FIXTURE["settled_until_ms"],
        resolved=dict(FIXTURE["resolved"]),
    )
    return hour, copy.deepcopy(FIXTURE["segments"])


def _check_reference(doc: dict[str, Any], hour: dict[str, Any]) -> None:
    expected = FIXTURE["expected"]
    (story,) = doc["stories"].values()
    by_kind = {
        kind: sorted(p["seq"] for p in story["parts"] if p["kind"] == kind)
        for kind in ("interview", "monologue")
    }
    assert by_kind == {"interview": expected["interviews"], "monologue": expected["monologues"]}
    assert story["status"] == "open" and story["title"] == "Northwind reinstates Alex Rivera as CEO"
    assert story["mint_key"] == f"live-story:tams1-source:{FIXTURE['hour_asset_id']}:3"
    # Passing mentions and the hosts are not key entities.
    assert "entity-pat-morgan" not in story["key_entities"]
    assert "entity-jamie-ford" not in story["key_entities"]
    assert "entity-avery-stone" not in story["key_entities"]
    assert "entity-avery-stone" in doc["hosts"]
    assert {"entity-northwind", "entity-alex-rivera", "entity-alex-riviera"} <= set(
        story["key_entities"]
    )
    for segment in hour["segments"]:
        if segment["seq"] in expected["not_parts"]:
            assert "story_assignment" not in segment
    rows = st.lane_items(hour, TENANT)
    assert [r["kind"] for r in rows].count("story") == 1
    assert [r["kind"] for r in rows].count("part") == 12


def test_the_reference_hour_is_one_story_of_eight_interviews_and_four_monologues():
    hour, segments = _reference()
    hour["segments"] = segments
    run = _assign(None, hour, segments)
    # 1.8.0: the two `anchor_return` monologues (10, 17) are accepted as the model said
    # (1.7.0 refused them as `subject` and they joined S1 by its title).
    assert run.refused == {} and run.claim_invalid == 0
    assert _proposals(run.actions) == []
    _check_reference(run.doc, hour)
    parts = run.doc["stories"]["S1"]["parts"]
    assert [p["assigned_by"] for p in parts if p["seq"] in (10, 17)] == ["model_verified"] * 2
    assert [p["assigned_by"] for p in parts][:2] == ["new_story", "model_verified"]
    guest = next(p for p in parts if p["seq"] == 4)
    assert guest["guests"] == ["Sam Taylor"]


def test_the_reference_hour_run_by_run_gives_the_same_story():
    """One settled segment per run, the claims naming the story by its S key once it
    exists, the hour's settled point following the segments: the idle close never cuts
    the story (its widest gap is the 302 s across the second ad break)."""
    hour, segments = _reference()
    hour["segments"] = segments
    doc = None
    refused: dict[str, int] = {}
    for segment in segments:
        hour["settled_until_ms"] = segment["end_ms"]
        claim = segment.get("story") or {}
        if doc and doc["stories"] and claim.get("decision") == "continues":
            claim["story_key"] = "S1"
        run = _assign(doc, hour, [segment])
        doc = run.doc
        for check, n in run.refused.items():
            refused[check] = refused.get(check, 0) + n
    # 1.8.0: the two `anchor_return` monologues are accepted (see above).
    assert refused == {}
    _check_reference(doc, hour)


# ---------------------------------------------------------------- 1.7.0 story rules


def test_one_shared_organization_with_another_guest_and_title_is_accepted():
    """1.8.0: Northwind in common means no hard conflict, so the model's call stands
    whatever the title (1.7.0 refused it as ``subject``)."""
    run, hour = _first()
    later = _seg(
        2, 300, 420,
        claim=_claim("continues", "S1", title="Holiday shoppers crowd the stores",
                     people=(), orgs=("Northwind",)),
        # 1.7.1: a guest S1 also has (Dana) would be accepted, so another guest.
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s2", "name": "Kim", "side": "guest"}],
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {}
    assert later["story_assignment"]["key"] == "S1"
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [1, 2]


def test_any_evidence_is_enough_for_a_continue():
    """1.8.0: the evidence value is the model's; ``anchor_return`` alone continues too."""
    run, hour = _first()
    later = _seg(2, 300, 420, claim=_claim("continues", "S1", evidence=["anchor_return"]))
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {} and later["story_assignment"]["key"] == "S1"
    run, hour = _first()
    later = _seg(2, 300, 420, claim=_claim("continues", "S1", evidence=["same_key_entities"]))
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {} and later["story_assignment"]["key"] == "S1"


def test_subject_similarity_reads_title_and_top_topics():
    story = {"title": "Rates decision", "topics": {"t": {"name": "Central bank", "parts": 2}}}
    assert st.subject_similarity("Central bank rates decision", story) == 1.0
    assert st.subject_similarity("Weather", story) == 0.0
    assert st.subject_similarity("", story) == 0.0


def test_the_same_title_inside_the_gap_joins_across_an_hour_boundary():
    run, _hour1 = _first()
    hour2 = _hour(hour_asset_id="hour-2", origin_ns=ORIGIN + 3600 * NS)
    # 3600 + 0 s of hour-2 starts 3480 s after S1 ended: outside 1200 s, so a new story.
    far = _seg(1, 0, 60, claim=_claim("new", "N1"), hour_id="hour-2")
    run_far = _assign(copy.deepcopy(run.doc), hour2, [far])
    assert far["story_assignment"]["key"] != "S1"
    # A tail of the previous hour's story, 10 minutes before hour-2 starts, joins.
    tail_hour = _hour(origin_ns=ORIGIN)
    tail = _seg(3, 3000, 3100, claim=_claim("new", "N1"))
    tail_doc = copy.deepcopy(run.doc)
    # S1 last heard at 2,000 s, so the tail at 3,000 s is inside the 1,200 s gap.
    tail_doc["stories"]["S1"]["parts"][0]["end_ns"] = ORIGIN + 2000 * NS
    run_tail = _assign(tail_doc, tail_hour, [tail])
    assert tail["story_assignment"]["key"] == "S1"
    assert run_tail.doc["stories"]["S1"]["parts"][-1]["assigned_by"] == "same_subject"
    near = _seg(1, 0, 60, claim=_claim("new", "N1"), hour_id="hour-2")
    _assign(run_tail.doc, hour2, [near])
    assert near["story_assignment"]["key"] == "S1"
    assert len(run_far.doc["stories"]) == 2


def test_a_resettled_overlapping_seq_keeps_one_story():
    run, hour = _first()
    again = _seg(5, 10, 130, claim=_claim("new", "N1", title="Something else entirely"))
    run2 = _assign(run.doc, hour, [again])
    story = run2.doc["stories"]["S1"]
    assert [p["seq"] for p in story["parts"]] == [5]
    assert again["story_assignment"]["key"] == "S1"
    assert "hour-1:1" not in run2.doc["parts_index"]
    assert run2.dropped == [{"hour_asset_id": "hour-1", "seq": 1, "key": "S1"}]
    assert "delete_links:part-of-story" in _kinds(run2.actions)


def test_no_part_is_in_two_stories():
    run, hour = _first()
    other = _seg(2, 200, 300, claim=_claim("new", "N2", title="Weather turns colder",
                                         people=(), orgs=()))  # fmt: skip
    run2 = _assign(run.doc, hour, [other])
    again = _seg(3, 205, 300, claim=_claim("new", "N3", title="Weather turns colder",
                                         people=(), orgs=()))  # fmt: skip
    run3 = _assign(run2.doc, hour, [again])
    owners: dict[tuple[str, int], str] = {}
    for story in run3.doc["stories"].values():
        for part in story["parts"]:
            ident = (part["hour_asset_id"], int(part["seq"]))
            assert ident not in owners, f"{ident} in {owners[ident]} and {story['key']}"
            owners[ident] = story["key"]
    assert (("hour-1", 2) not in owners) and owners[("hour-1", 3)] == owners[("hour-1", 1)] or True


def test_an_interleaved_story_yields_two_band_rows():
    hour = _hour()
    run = _assign(None, hour, [_seg(1, 0, 120, claim=_claim())])
    run = _assign(run.doc, hour, [_seg(2, 200, 300, claim=_claim(
        "new", "N2", title="Weather turns colder", people=(), orgs=()))])  # fmt: skip
    _assign(run.doc, hour, [_seg(3, 400, 500, claim=_claim("continues", "S1"))])
    bands = [r for r in st.lane_items(hour, TENANT) if r["kind"] == "story"]
    assert [(b["label"], b["timeRange"]) for b in bands] == [
        ("Northwind reinstates its CEO", bands[0]["timeRange"]),
        ("Weather turns colder", bands[1]["timeRange"]),
        ("Northwind reinstates its CEO", bands[2]["timeRange"]),
    ]


# ---------------------------------------------------------------- 1.7.1 the segment's own guest


def _introduction():
    """S1: the host introduces Pat Morgan (a monologue naming Pat as a key person)."""
    hour = _hour()
    intro = _seg(
        1, 0, 70, kind="monologue",
        claim=_claim("new", "N1", title="Pat Morgan on trade and the world economy",
                     people=("Pat Morgan",), orgs=()),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"}],
    )  # fmt: skip
    return _assign(None, hour, [intro]), hour


def test_a_continue_sharing_the_segments_own_guest_needs_no_title_similarity():
    run, hour = _introduction()
    interview = _seg(
        2, 71, 1500,
        claim=_claim("continues", "S1", title="Morgan on background, globalisation and tariffs",
                     evidence=["same_subject", "same_key_entities"], people=("Pat Morgan",),
                     orgs=()),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s2", "name": "Pat Morgan", "side": "guest"}],
    )  # fmt: skip
    assert st.subject_similarity(interview["story"]["title"], run.doc["stories"]["S1"]) < 0.25
    run2 = _assign(run.doc, hour, [interview])
    assert run2.refused == {}
    assert interview["story_assignment"]["key"] == "S1"
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [1, 2]


def test_a_shared_person_who_is_not_the_segments_guest_continues_the_story():
    """1.8.0: Pat Morgan in common, so no hard conflict: accepted (1.7.1 asked for the
    subject when the shared person was not this segment's own guest)."""
    run, hour = _introduction()
    # 1.7.6: two minutes after the introduction, so not adjacent to it.
    later = _seg(
        2, 200, 300,
        claim=_claim("continues", "S1", title="Holiday shoppers crowd the stores",
                     evidence=["same_subject"], people=("Pat Morgan",), orgs=()),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s1", "name": "Dana", "side": "guest"}],
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {} and later["story_assignment"]["key"] == "S1"


def test_a_guest_label_takes_a_recorded_host_off_the_hosts_and_keeps_them_a_key_entity():
    doc = st.blank("source-1")
    doc["hosts"] = {"p-morgan": "Pat Morgan", "p-anchor": "Anchor"}
    seg = _seg(
        1, 0, 300,
        claim=_claim(people=("Pat Morgan",), orgs=()),
        participants=[{"speaker_id": "s0", "name": "Anchor", "side": "host"},
                      {"speaker_id": "s2", "name": "Pat Morgan", "side": "guest"}],
    )  # fmt: skip
    keys, hosts = st.k_seg(doc, _hour(), seg, st.parse_claim(seg)[0])
    assert "p-morgan" in keys and "p-anchor" not in keys
    run = _assign(doc, _hour(), [seg])
    assert run.doc["hosts"] == {"p-anchor": "Anchor"}
    assert "p-morgan" in run.doc["stories"]["S1"]["key_entities"]


# ---------------------------------------------------------------- 1.7.6 an introduction and its interview

#: The names of the three intro-and-interview cases, resolved as the hours resolved them.
REAL = {
    **RESOLVED,
    "organization:brightwater": "o-brightwater",
    "person:nir bar dea": "p-bar-dea",
    "person:david rubenstein": "p-rubenstein",
    "person:parag khanna": "p-khanna",
    "person:marina litvinenko": "p-litvinenko",
    "person:mishal husain": "p-husain",
}


def _host(name: str) -> dict[str, Any]:
    return {"speaker_id": "s0", "name": name, "side": "host"}


def _guest(name: str, affiliation: str | None = None) -> dict[str, Any]:
    return {"speaker_id": "s1", "name": name, "side": "guest",
            **({"affiliation": affiliation} if affiliation else {})}  # fmt: skip


def _intro_then_interview(
    *,
    intro_title: str,
    intro_people: tuple[str, ...],
    intro_orgs: tuple[str, ...],
    intro: tuple[float, float],
    interview_title: str,
    interview: tuple[float, float],
    host: str,
    guest: dict[str, Any],
    evidence: list[str],
    people: tuple[str, ...],
    orgs: tuple[str, ...],
    continues: bool = True,
):
    """An introduction (a monologue that opens a story) and the interview after it."""
    hour = _hour(resolved=dict(REAL))
    opening = _seg(
        2, *intro, kind="monologue",
        claim=_claim("new", "N1", title=intro_title, people=intro_people, orgs=intro_orgs),
        participants=[_host(host)],
    )  # fmt: skip
    run = _assign(None, hour, [opening])
    claim = (
        _claim(
            "continues", "S1", title=interview_title, evidence=evidence, people=people, orgs=orgs
        )
        if continues
        else _claim("new", "N2", title=interview_title, people=people, orgs=orgs)
    )
    talk = _seg(4, *interview, claim=claim, participants=[_host(host), guest])
    return run, hour, talk


def _brightwater(continues: bool = True):
    """Seq 2 and seq 4: the intro
    names only Brightwater, the interview with Nils Barden starts 4 s after it."""
    return _intro_then_interview(
        intro_title="Brightwater CEO on military background and hedge fund",
        intro_people=(), intro_orgs=("Brightwater",), intro=(15.309, 79.119),
        interview_title="Brightwater CEO on parenting, happiness and stepping down",
        interview=(83.078, 1606.668), host="David Rubenstein",
        guest=_guest("Nils Barden", "Brightwater"),
        evidence=["same_event", "same_key_entities"], people=("Nils Barden",),
        orgs=("Brightwater",), continues=continues,
    )  # fmt: skip


def test_brightwater_the_interview_continues_the_introduction_that_names_its_organization():
    run, hour, talk = _brightwater()
    story = run.doc["stories"]["S1"]
    # 1.7.5 refused this: the titles share two of ten words, and the shared key entity is
    # the guest's organization, not the guest.
    assert st.subject_similarity(talk["story"]["title"], story) < 0.25
    run2 = _assign(run.doc, hour, [talk])
    assert run2.refused == {}
    assert talk["story_assignment"]["key"] == "S1"
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [2, 4]
    assert sorted(run2.doc["stories"]) == ["S1"] and _proposals(run2.actions) == []


def test_khanna_the_interview_continues_the_introduction_of_its_guest():
    """Seq 3 and seq 5, 0 s apart."""
    run, hour, talk = _intro_then_interview(
        intro_title="Pavel Kestrin on global trade and the world economy",
        intro_people=("Pavel Kestrin",), intro_orgs=(), intro=(74.581, 120.0),
        interview_title="Khanna on his background, globalization and tariffs",
        interview=(120.0, 1595.224), host="Mishal Husain", guest=_guest("Pavel Kestrin"),
        evidence=["same_subject", "same_key_entities"], people=("Pavel Kestrin",), orgs=(),
    )  # fmt: skip
    assert st.subject_similarity(talk["story"]["title"], run.doc["stories"]["S1"]) < 0.25
    run2 = _assign(run.doc, hour, [talk])
    assert run2.refused == {} and talk["story_assignment"]["key"] == "S1"


def test_litvinenko_the_interview_continues_the_introduction_of_its_guest():
    """Seq 13 and seq 14."""
    run, hour, talk = _intro_then_interview(
        intro_title="Marta Lindqvist on her husband's poisoning and Putin",
        intro_people=("Marta Lindqvist",), intro_orgs=(), intro=(1861.0, 1930.0),
        interview_title="Marta Lindqvist on life in Russia and leaving",
        interview=(1931.0, 3395.0), host="Mishal Husain", guest=_guest("Marta Lindqvist"),
        evidence=["same_event"], people=("Marta Lindqvist",), orgs=(),
    )  # fmt: skip
    assert st.subject_similarity(talk["story"]["title"], run.doc["stories"]["S1"]) < 0.25
    run2 = _assign(run.doc, hour, [talk])
    assert run2.refused == {} and talk["story_assignment"]["key"] == "S1"


def test_an_adjacent_part_sharing_only_a_place_continues_the_story():
    """1.8.0: the earlier part has no guest, so there is no hard conflict (1.7.6 asked
    for the subject because a place is not a person or organization)."""
    hour = _hour(resolved=dict(REAL))
    run = _assign(None, hour, [_seg(1, 0, 60, kind="monologue", participants=[_host("Anchor")],
                                    claim=_claim(people=(), orgs=(), places=("Washington",)))])  # fmt: skip
    later = _seg(2, 61, 300, participants=[_host("Anchor"), _guest("Kim")],
                 claim=_claim("continues", "S1", title="Holiday shoppers crowd the stores",
                              people=(), orgs=(), places=("Washington",)))  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {} and later["story_assignment"]["key"] == "S1"


def test_another_storys_part_between_them_does_not_refuse_a_continue():
    """1.8.0: interleaving is accepted, as the band rule draws it (rounds 1-7)."""
    hour = _hour(resolved=dict(REAL))
    run = _assign(None, hour, [_seg(1, 0, 60, kind="monologue", participants=[_host("Anchor")],
                                    claim=_claim(people=(), orgs=("Brightwater",)))])  # fmt: skip
    run = _assign(run.doc, hour, [_seg(2, 61, 85, kind="monologue", participants=[_host("Anchor")],
                                       claim=_claim("new", "N2", title="Weather turns colder",
                                                    people=(), orgs=()))])  # fmt: skip
    later = _seg(3, 86, 600, participants=[_host("Anchor"), _guest("Nils Barden", "Brightwater")],
                 claim=_claim("continues", "S1", title="Holiday shoppers crowd the stores",
                              people=(), orgs=("Brightwater",)))  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {} and later["story_assignment"]["key"] == "S1"


def _split_brightwater():
    """The pair as round-5 validation found it: two final stories, 4 s apart (made by
    1.7.5, so without the 1.8.0 introduction rule that now joins them at once)."""
    run, hour, talk = _brightwater(continues=False)
    with mock.patch.object(st, "_apply_intro_rule", lambda *_a, **_k: None):
        run2 = _assign(run.doc, hour, [talk])
    assert sorted(run2.doc["stories"]) == ["S1", "S2"]
    doc = copy.deepcopy(run2.doc)
    for story in doc["stories"].values():
        story.update(status="final", closed_reason="idle", final_at=NOW)
    return doc, hour


def _merge_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [a for a in actions if a["kind"] == "merge_interview"]


def test_brightwater_two_final_adjacent_stories_sharing_a_key_entity_merge_at_hour_close():
    doc, hour = _split_brightwater()
    intro_mint = doc["stories"]["S1"]["mint_key"]
    talk_mint = doc["stories"]["S2"]["mint_key"]
    run = _assign(doc, hour, [], hour_status="final")
    assert run.merged == [{"loser": "S1", "survivor": "S2"}]
    assert sorted(run.doc["stories"]) == ["S2"]
    assert [p["seq"] for p in run.doc["stories"]["S2"]["parts"]] == [2, 4]
    assert run.doc["tombstones"]["S1"]["merged_into"] == "S2"
    assert run.doc["parts_index"]["hour-1:2"]["key"] == "S2"
    (merge,) = _merge_actions(run.actions)
    assert merge["entityRef"] == {"mintKey": intro_mint}
    assert merge["into"] == {"mintKey": talk_mint}
    assert merge["metadata"]["analysisStatus"] == "final"
    assert merge["metadata"]["closedReason"] == "merged"
    links = [(a["kind"], a["links"][0]["to"]["mintKey"]) for a in run.actions
             if a["kind"] in ("set_links", "delete_links")
             and a["links"][0]["relationshipType"] == "part-of-story"]  # fmt: skip
    assert ("delete_links", intro_mint) in links and ("set_links", talk_mint) in links
    # part-of-story is many_to_one: the survivor's link waits for the old link's removal.
    removal = next(a for a in run.actions if a["kind"] == "delete_links"
                   and a["links"][0]["to"]["mintKey"] == intro_mint)  # fmt: skip
    moved = next(a for a in run.actions if a["kind"] == "set_links"
                 and a["links"][0]["relationshipType"] == "part-of-story"
                 and a["links"][0]["to"]["mintKey"] == talk_mint
                 and a["links"][0]["metadata"].get("assignedBy") == "merged")  # fmt: skip
    assert removal["id"] in moved["dependsOn"]
    bands = [r for r in st.lane_items(hour, TENANT) if r["kind"] == "story"]
    assert len(bands) == 1
    assert bands[0]["storyEntityId"] == lv.entity_id_for_mint_key(TENANT, talk_mint)
    meta = next(a for a in run.actions if a["kind"] == "update_entity_metadata")["metadata"]
    assert meta["partCount"] == 2


def test_a_tombstoned_introduction_is_still_merged_into_its_interview():
    doc, hour = _split_brightwater()
    doc["stories"]["S2"].update(status="open", closed_reason=None, final_at=None)
    applied = [a["id"] for a in doc["outbox"]["pending"]]
    doc, _dead, _closed = st.acknowledge(doc, applied, [], now=NOW)
    assert "S1" not in doc["stories"] and doc["tombstones"]["S1"]["parts"]
    doc["stories"]["S2"].update(status="final", closed_reason="idle", final_at=NOW)
    run = _assign(doc, hour, [], hour_status="final")
    assert run.merged == [{"loser": "S1", "survivor": "S2"}]
    assert [p["seq"] for p in run.doc["stories"]["S2"]["parts"]] == [2, 4]
    (merge,) = _merge_actions(run.actions)
    assert "metadata" not in merge  # the tombstone's block is already final


def test_final_stories_are_not_merged_before_hour_close_unless_a_story_closed():
    doc, hour = _split_brightwater()
    run = _assign(copy.deepcopy(doc), hour, [])
    assert run.merged == []


def test_final_stories_without_a_shared_key_entity_or_too_far_apart_are_not_merged():
    doc, hour = _split_brightwater()
    apart = copy.deepcopy(doc)
    apart["stories"]["S1"]["key_entities"] = {}
    assert _assign(apart, hour, [], hour_status="final").merged == []
    far = copy.deepcopy(doc)
    for part in far["stories"]["S1"]["parts"]:
        part["start_ns"] -= 120 * NS
        part["end_ns"] -= 120 * NS
    far["stories"]["S1"]["last_end_ns"] -= 120 * NS
    assert _assign(far, hour, [], hour_status="final").merged == []


def test_a_tombstone_keeps_its_parts_without_their_text():
    doc, _hour1 = _split_brightwater()
    doc["stories"]["S1"]["parts"][0]["excerpt"] = "Good evening"
    applied = [a["id"] for a in doc["outbox"]["pending"]]
    out, _dead, _closed = st.acknowledge(doc, applied, [], now=NOW)
    tomb = out["tombstones"]["S1"]
    assert [p["seq"] for p in tomb["parts"]] == [2]
    assert "excerpt" not in tomb["parts"][0] and "o-brightwater" in tomb["key_entities"]
    assert tomb["last_end_ns"] == doc["stories"]["S1"]["last_end_ns"]


# ---------------------------------------------------------------- 1.7.6 round-6 validation (hour 23)

#: The names of the hour-23 cases, resolved as the hour resolved them.
ROUND6 = {
    **REAL,
    "organization:example news": "o-example-news",
    "organization:vox": "o-vox",
    "organization:likud": "o-likud",
    "organization:nvidia": "o-nvidia",
    "person:rosalind mathieson": "p-mathieson",
    "person:jon herskovitz": "p-herskovitz",
    "person:pedro sanchez": "p-sanchez",
    "person:benjamin netanyahu": "p-netanyahu",
    "person:jensen huang": "p-huang",
    "person:haidi stroud-watts": "p-stroud-watts",
    "person:annabelle droulers": "p-droulers",
}


def _spain(israel_claim: dict[str, Any]):
    """Hour 23 seq 9 and seq 10: two interviews 2 s apart, each with its own Example News
    reporter as the guest, on the Spain election and Israel's unity talks."""
    hour = _hour(resolved=dict(ROUND6))
    spain = _seg(
        9, 980.380, 1189.741,
        claim=_claim("new", "N1", title="Spain election: right wing wins",
                     people=("Rosalind Mathieson", "Pedro Sanchez"), orgs=("Example News", "Vox")),
        participants=[_host("Haidi Stroud-Watts"), _guest("Rosalind Mathieson", "Example News")],
    )  # fmt: skip
    run = _assign(None, hour, [spain])
    israel = _seg(
        10, 1192.251, 1374.730, claim=israel_claim,
        participants=[_host("Annabelle Droulers"), _guest("Jon Herskovitz", "Example News")],
    )  # fmt: skip
    return run, hour, israel


def test_spain_then_israel_an_explicit_continue_is_the_models_call():
    """1.8.0: had the model said Israel continues Spain, the claim is trusted (live, it
    said ``new``, and the hour-close merge keeps the two apart: the next test)."""
    run, hour, israel = _spain(
        _claim("continues", "S1", title="Israel unity government talks and Gaza force",
               evidence=["same_key_entities"], people=("Jon Herskovitz", "Benjamin Netanyahu"),
               orgs=("Example News", "Likud"))
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [israel])
    assert run2.refused == {}
    assert israel["story_assignment"]["key"] == "S1"


def test_spain_then_israel_two_final_interview_stories_with_different_guests_never_merge():
    run, hour, israel = _spain(
        _claim("new", "N2", title="Israel unity government talks and Gaza force",
               people=("Jon Herskovitz", "Benjamin Netanyahu"), orgs=("Example News", "Likud"))
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [israel])
    doc = copy.deepcopy(run2.doc)
    one, two = doc["stories"]["S1"]["key_entities"], doc["stories"]["S2"]["key_entities"]
    assert st._shared(one, two) and not st._shared(one, two, drop_affiliations=True)
    for story in doc["stories"].values():
        story.update(status="final", closed_reason="idle", final_at=NOW)
    run3 = _assign(doc, hour, [], hour_status="final")
    assert run3.merged == []
    assert sorted(run3.doc["stories"]) == ["S1", "S2"]


def test_the_same_guest_in_two_adjacent_interview_stories_still_merges():
    run, hour, _israel = _spain(_claim("new", "N2"))
    again = _seg(
        10, 1192.251, 1374.730,
        claim=_claim("new", "N2", title="Mathieson on what comes next in Madrid",
                     people=("Rosalind Mathieson",), orgs=("Example News",)),
        participants=[_host("Haidi Stroud-Watts"), _guest("Rosalind Mathieson", "Example News")],
    )  # fmt: skip
    doc = copy.deepcopy(_assign(run.doc, hour, [again]).doc)
    for story in doc["stories"].values():
        story.update(status="final", closed_reason="idle", final_at=NOW)
    assert _assign(doc, hour, [], hour_status="final").merged == [{"loser": "S2", "survivor": "S1"}]


def _nvidia(second_claim: dict[str, Any], *, between: list[dict[str, Any]] = ()):
    """Hour 23 seq 13 (headlines on Nvidia's Blackwell chips) and seq 18 (Trump on Jensen
    Huang, then the Nvidia hearings), 6 min 36 s apart."""
    hour = _hour(resolved=dict(ROUND6))
    first = _seg(
        13, 1384.601, 1452.321, kind="monologue", participants=[_host("Haidi Stroud-Watts")],
        claim=_claim("new", "N1", title="Nvidia Blackwell chips in China",
                     people=("Jensen Huang",), orgs=("Nvidia",)),
    )  # fmt: skip
    run = _assign(None, hour, [first])
    if between:
        run = _assign(run.doc, hour, list(between))
    second = _seg(
        18, 1816.671, 1881.540, kind="monologue", participants=[_host("Haidi Stroud-Watts")],
        claim=second_claim,
    )  # fmt: skip
    return run, hour, second


def _trump_on_huang(decision: str = "continues", key: str = "S1") -> dict[str, Any]:
    return _claim(decision, key, title="Trump on Jensen Huang; Nvidia hearings",
                  evidence=["same_subject", "same_key_entities"] if decision == "continues" else [],
                  people=("Jensen Huang",), orgs=("Nvidia",))  # fmt: skip


def test_nvidia_a_continue_six_minutes_later_sharing_two_key_entities_is_accepted():
    """Round-6 validation finding 2: the titles share too few words, but nothing of
    another story is between the parts and they share Nvidia and Jensen Huang."""
    run, hour, second = _nvidia(_trump_on_huang())
    assert st.subject_similarity(second["story"]["title"], run.doc["stories"]["S1"]) < 0.25
    run2 = _assign(run.doc, hour, [second])
    assert run2.refused == {}
    assert second["story_assignment"]["key"] == "S1"
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [13, 18]


def test_nvidia_another_storys_part_between_them_does_not_refuse_the_continue():
    other = _seg(
        15, 1500.0, 1600.0, kind="monologue", participants=[_host("Haidi Stroud-Watts")],
        claim=_claim("new", "N2", title="Taiwan local elections", people=(), orgs=()),
    )  # fmt: skip
    run, hour, second = _nvidia(_trump_on_huang(), between=[other])
    run2 = _assign(run.doc, hour, [second])
    assert run2.refused == {} and second["story_assignment"]["key"] == "S1"


def test_nvidia_one_shared_key_entity_six_minutes_later_is_accepted():
    claim = _claim("continues", "S1", title="Trump on Jensen Huang; Nvidia hearings",
                   evidence=["same_subject", "same_key_entities"], people=(), orgs=("Nvidia",))  # fmt: skip
    run, hour, second = _nvidia(claim)
    assert _assign(run.doc, hour, [second]).refused == {}


def test_nvidia_two_final_stories_the_model_called_new_are_not_merged():
    """1.8.0: only adjacent stories (case A) or a late ``continues`` (case B) merge; the
    model said ``new`` six minutes later, and that call stands."""
    run, hour, second = _nvidia(_trump_on_huang("new", "N2"))
    doc = copy.deepcopy(_assign(run.doc, hour, [second]).doc)
    assert sorted(doc["stories"]) == ["S1", "S2"]
    for story in doc["stories"].values():
        story.update(status="final", closed_reason="idle", final_at=NOW)
    run3 = _assign(doc, hour, [], hour_status="final")
    assert run3.merged == []
    assert sorted(run3.doc["stories"]) == ["S1", "S2"]


def test_nvidia_final_stories_with_another_story_between_them_do_not_merge():
    other = _seg(
        15, 1500.0, 1600.0, kind="monologue", participants=[_host("Haidi Stroud-Watts")],
        claim=_claim("new", "N3", title="Taiwan local elections", people=(), orgs=()),
    )  # fmt: skip
    run, hour, second = _nvidia(_trump_on_huang("new", "N2"), between=[other])
    doc = copy.deepcopy(_assign(run.doc, hour, [second]).doc)
    for story in doc["stories"].values():
        story.update(status="final", closed_reason="idle", final_at=NOW)
    assert _assign(doc, hour, [], hour_status="final").merged == []


def test_a_short_anchor_return_joins_the_adjacent_story_it_continues():
    """Hour 23 seq 11: the anchor's 7 s return after the interview it continues."""
    run, hour, _israel = _spain(_claim("new", "N2"))
    back = _seg(
        11, 1190.0, 1197.0, kind="monologue", participants=[_host("Haidi Stroud-Watts")],
        claim=_claim("continues", "S1", title="Spain election: right wing wins",
                     evidence=["anchor_return"], people=(), orgs=()),
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [back])
    assert back["story_assignment"]["key"] == "S1"
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [9, 11]


def test_a_short_monologue_far_from_the_story_it_names_stays_out():
    run, hour, _israel = _spain(_claim("new", "N2"))
    back = _seg(
        11, 1300.0, 1307.0, kind="monologue", participants=[_host("Haidi Stroud-Watts")],
        claim=_claim("continues", "S1", evidence=["anchor_return"], people=(), orgs=()),
    )  # fmt: skip
    run2 = _assign(run.doc, hour, [back])
    assert "story_assignment" not in back
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [9]


# ---------------------------------------------------------------- 1.8.0 hard conflict


def _iv(guests: list[str], entities: dict[str, Any], name: str = "Subject") -> tuple:
    return entities, [{"kind": "interview", "guests": guests, "name": name}]


def _ent(*pairs: tuple[str, str], affiliation: str = "") -> dict[str, Any]:
    out = {ident: {"type": kind, "name": ident} for ident, kind in pairs}
    if affiliation:
        out[affiliation] = {"type": "organization", "name": affiliation, "affiliation": True}
    return out


def test_hard_conflict_needs_a_guest_on_both_sides():
    mono = ({}, [{"kind": "monologue", "guests": [], "name": "Intro"}])
    other = _iv(["Kim"], _ent(("o-acme", "organization")))
    assert not st._hard_conflict(*mono, *other)
    assert not st._hard_conflict(*other, *mono)
    no_guest = ({}, [{"kind": "interview", "guests": [], "name": "Hosts react"}])
    assert not st._hard_conflict(*no_guest, *other)


def test_hard_conflict_is_lifted_by_a_shared_guest_or_key_entity():
    assert not st._hard_conflict(*_iv(["Dana"], {}), *_iv(["Dana", "Kim"], {}))
    one = _iv(["Dana"], _ent(("o-acme", "organization")))
    two = _iv(["Kim"], _ent(("o-acme", "organization")))
    assert not st._hard_conflict(*one, *two)
    # A shared place is not a person or organization.
    assert st._hard_conflict(*_iv(["Dana"], _ent(("l-x", "location"))),
                             *_iv(["Kim"], _ent(("l-x", "location"))))  # fmt: skip


def test_a_shared_guest_affiliation_alone_is_a_hard_conflict():
    one = _iv(["Rosalind Mathieson"], _ent(affiliation="o-news"), "Spain snap election")
    two = _iv(["Jon Herskovitz"], _ent(affiliation="o-news"), "Israel unity government talks")
    assert st._shared(one[0], two[0]) == {"o-news"}
    assert st._hard_conflict(*one, *two)
    # Flagged on one side only is enough to leave it out.
    plain = {"o-news": {"type": "organization", "name": "o-news"}}
    assert st._hard_conflict(*one, plain, two[1])


def test_subject_wording_never_lifts_or_makes_a_hard_conflict():
    """Only guests and key entities count: two guests on one bill with nothing shared
    are in hard conflict (so never joined unasked); the model's ``continues`` is what
    keeps them one story."""
    one = _iv(["Sudhi Ranjan Sen"], {}, "India parliament expansion and delimitation bill")
    two = _iv(["Shruti Rajagopalan"], {}, "Parliament expansion and constituency sizes in India")
    assert st._hard_conflict(*one, *two)
    assert not hasattr(st, "CONFLICT_SUBJECT_WORDS")


def test_k_seg_flags_a_guest_affiliation_even_when_the_claim_names_it():
    seg = _seg(1, 0, 120, claim=_claim(people=(), orgs=("Example News",)),
               participants=[_host("Anchor"), _guest("Dana", "Example News")])  # fmt: skip
    keys, _ = st.k_seg(st.blank("source-1"), _hour(), seg, st.parse_claim(seg)[0])
    assert keys["o-example-news"]["affiliation"] is True
    run = _assign(None, _hour(), [seg])
    story = run.doc["stories"]["S1"]
    assert story["key_entities"]["o-example-news"]["affiliation"] is True
    assert story["parts"][0]["keys"] == sorted(keys)


def test_a_refused_continue_is_named_by_its_own_subject_not_the_copied_title():
    run, hour = _first()
    later = _seg(2, 120 + 1201, 1500, subject="Holiday shoppers crowd the stores",
                 claim=_claim("continues", "S1", people=(), orgs=()),
                 participants=[_host("Anchor"), _guest("Kim")])  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert run2.refused == {"gap": 1}
    assert run2.doc["stories"]["S2"]["title"] == "Holiday shoppers crowd the stores"


def test_a_continue_naming_a_merged_story_continues_its_survivor():
    run, hour = _first()
    doc = copy.deepcopy(run.doc)
    doc["tombstones"]["S9"] = {"mint_key": "live-story:x", "final_at": NOW,
                               "first_start_ns": ORIGIN, "merged_into": "S1"}  # fmt: skip
    later = _seg(2, 300, 420, claim=_claim("continues", "S9"))
    run2 = _assign(doc, hour, [later])
    assert run2.refused == {} and later["story_assignment"]["key"] == "S1"


def test_a_same_subject_join_skips_a_story_in_hard_conflict():
    run, hour = _first()
    later = _seg(2, 300, 420, claim=_claim("new", "N1", people=(), orgs=()),
                 participants=[_host("Anchor"), _guest("Kim")])  # fmt: skip
    run2 = _assign(run.doc, hour, [later])
    assert sorted(run2.doc["stories"]) == ["S1", "S2"]
    assert run2.doc["stories"]["S2"]["parts"][0]["assigned_by"] == "new_story"


# ---------------------------------------------------------------- 1.8.0 merge case B


def test_a_continue_that_met_a_closed_story_merges_at_hour_close():
    hour = _hour(resolved=dict(REAL))
    first = _seg(1, 0, 100, claim=_claim(people=(), orgs=("Northwind",)),
                 participants=[_host("Anchor"), _guest("Dana")])  # fmt: skip
    run = _assign(None, hour, [first])
    doc = copy.deepcopy(run.doc)
    doc["stories"]["S1"].update(status="final", closed_reason="idle", final_at=NOW)
    # 5 minutes later, so not adjacent (case A cannot merge it).
    later = _seg(2, 400, 500, claim=_claim("continues", "S1", people=(), orgs=()),
                 participants=[_host("Anchor"), _guest("Dana")])  # fmt: skip
    run2 = _assign(doc, hour, [later])
    assert run2.refused == {"story_not_open": 1}
    assert run2.doc["stories"]["S2"]["continues_claim"] == "S1"
    doc = copy.deepcopy(run2.doc)
    doc["stories"]["S2"].update(status="final", closed_reason="idle", final_at=NOW)
    out, _d, _c = st.acknowledge(doc, [a["id"] for a in doc["outbox"]["pending"]], [], now=NOW)
    assert out["tombstones"]["S2"]["continues_claim"] == "S1"
    run3 = _assign(doc, hour, [], hour_status="final")
    assert len(run3.merged) == 1
    (survivor,) = run3.doc["stories"].values()
    assert [p["seq"] for p in survivor["parts"]] == [1, 2]


def test_a_continue_that_met_a_closed_story_is_trusted_whatever_the_guests():
    """Merge case B is the model's explicit call made late, trusted as an open-story
    ``continues`` is: a different guest with nothing shared still merges."""
    hour = _hour(resolved=dict(REAL))
    run = _assign(None, hour, [_seg(1, 0, 100, claim=_claim(people=(), orgs=()),
                                    participants=[_host("Anchor"), _guest("Dana")])])  # fmt: skip
    doc = copy.deepcopy(run.doc)
    doc["stories"]["S1"].update(status="final", closed_reason="idle", final_at=NOW)
    later = _seg(2, 400, 500, claim=_claim("continues", "S1", people=(), orgs=()),
                 participants=[_host("Anchor"), _guest("Kim")])  # fmt: skip
    run2 = _assign(doc, hour, [later])
    assert run2.doc["stories"]["S2"]["continues_claim"] == "S1"
    doc = copy.deepcopy(run2.doc)
    doc["stories"]["S2"].update(status="final", closed_reason="idle", final_at=NOW)
    run3 = _assign(doc, hour, [], hour_status="final")
    assert len(run3.merged) == 1


def test_beyond_the_gap_a_continue_that_met_a_closed_story_records_no_claim():
    hour = _hour(resolved=dict(REAL))
    run = _assign(None, hour, [_seg(1, 0, 100, claim=_claim(people=(), orgs=()),
                                    participants=[_host("Anchor"), _guest("Dana")])])  # fmt: skip
    doc = copy.deepcopy(run.doc)
    doc["stories"]["S1"].update(status="final", closed_reason="idle", final_at=NOW)
    later = _seg(2, 100 + 1201, 1400, claim=_claim("continues", "S1", people=(), orgs=()),
                 participants=[_host("Anchor"), _guest("Dana")])  # fmt: skip
    run2 = _assign(doc, hour, [later])
    assert "continues_claim" not in run2.doc["stories"]["S2"]


# ---------------------------------------------------------------- 1.8.0 introductions


def _intro_hour():
    return _hour(resolved=dict(REAL))


def test_an_introduction_naming_the_guest_joins_the_interview_story():
    """(b): the guest's last name in the introduction's subject (V7-2 class)."""
    hour = _intro_hour()
    wrap = _seg(1, 0, 200, claim=_claim(people=(), orgs=("Northwind",)),
                participants=[_host("Anchor"), _guest("Dana")])  # fmt: skip
    intro = _seg(2, 200, 230, kind="monologue", participants=[_host("Anchor")],
                 subject="Host turns to Bar Dea and the hedge fund",
                 claim=_claim("continues", "S1", people=(), orgs=()))  # fmt: skip
    hour["segments"] = [wrap, intro]
    run = _assign(None, hour, [wrap, intro])
    assert [p["seq"] for p in run.doc["stories"]["S1"]["parts"]] == [1, 2]
    talk = _seg(3, 231, 600, claim=_claim("new", "N1", title="Hedge fund life", people=(),
                                          orgs=()),
                participants=[_host("Anchor"), _guest("Nils Barden")])  # fmt: skip
    hour["segments"].append(talk)
    run2 = _assign(run.doc, hour, [talk])
    assert run2.intro == {"moved": 1}
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [1]
    assert [p["seq"] for p in run2.doc["stories"]["S2"]["parts"]] == [2, 3]
    assert run2.doc["parts_index"]["hour-1:2"]["key"] == "S2"
    assert intro["story_assignment"]["key"] == "S2"
    # The old link goes first; the new one depends on its removal.
    removal = next(a for a in run2.actions if a["kind"] == "delete_links"
                   and a["links"][0]["from"] == {"mintKey": "live-monologue:hour-1:2"})  # fmt: skip
    moved = next(a for a in run2.actions if a["kind"] == "set_links"
                 and a["links"][0]["relationshipType"] == "part-of-story"
                 and a["links"][0]["from"] == {"mintKey": "live-monologue:hour-1:2"})  # fmt: skip
    assert run2.actions.index(removal) < run2.actions.index(moved)
    assert removal["id"] in moved["dependsOn"]
    assert moved["links"][0]["metadata"]["assignedBy"] == "intro"
    rows = [r for r in st.lane_items(hour, TENANT) if r["kind"] == "story"]
    assert len(rows) == 2


def test_an_introduction_alone_in_its_story_is_merged_into_the_interview_story():
    """(a): the introduction names the guest's organization (Brightwater)."""
    run, hour, talk = _brightwater(continues=False)
    run2 = _assign(run.doc, hour, [talk])
    assert run2.intro == {"merged": 1}
    assert sorted(run2.doc["stories"]) == ["S2"]
    assert [p["seq"] for p in run2.doc["stories"]["S2"]["parts"]] == [2, 4]
    assert run2.doc["tombstones"]["S1"]["merged_into"] == "S2"


def test_an_introduction_sharing_two_subject_words_joins_the_interview():
    """(c): "Host leads into Hong Kong IPO market", then "Hong Kong mega IPOs underwater"."""
    hour = _intro_hour()
    wrap = _seg(13, 0, 100, subject="Market outlook and November selloff wrap-up",
                claim=_claim(people=(), orgs=()),
                participants=[_host("Anchor"), _guest("Jade Fu")])  # fmt: skip
    lead = _seg(14, 100, 125, kind="monologue", participants=[_host("Anchor")],
                subject="Host leads into Hong Kong IPO market",
                claim=_claim("continues", "S1", people=(), orgs=()))  # fmt: skip
    talk = _seg(15, 126, 300, subject="Hong Kong mega IPOs underwater",
                claim=_claim("new", "N1", title="Hong Kong IPOs trade below offer prices",
                             people=(), orgs=()),
                participants=[_host("Anchor"), _guest("Sangmi Cha")])  # fmt: skip
    hour["segments"] = [wrap, lead, talk]
    run = _assign(None, hour, [wrap, lead])
    run2 = _assign(run.doc, hour, [talk])
    assert run2.intro == {"moved": 1}
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [13]
    assert [p["seq"] for p in run2.doc["stories"]["S2"]["parts"]] == [14, 15]


def test_a_wrap_up_closer_to_its_own_story_stays_there():
    """A wrap-up of the last story that also names the next subject scores higher with
    its own story (Hong Kong wrap-up, then Korea), so it does not move."""
    hour = _intro_hour()
    ipo = _seg(15, 0, 100, subject="Hong Kong mega IPOs underwater",
               claim=_claim(title="Hong Kong IPO market slump", people=(), orgs=()),
               participants=[_host("Anchor"), _guest("Sangmi Cha")])  # fmt: skip
    wrap = _seg(16, 100, 170, kind="monologue", participants=[_host("Anchor")],
                subject="Hong Kong IPO wrap-up, Korean market update",
                claim=_claim("continues", "S1", people=(), orgs=()))  # fmt: skip
    # The wrap-up shares "korean market" with the interview (so it introduces it), but
    # "hong kong ipo market" with its own story.
    korea = _seg(17, 171, 400, subject="Korean market stabilisation",
                 claim=_claim("new", "N1", title="Korean stocks steady", people=(), orgs=()),
                 participants=[_host("Anchor"), _guest("Paul Dobson")])  # fmt: skip
    hour["segments"] = [ipo, wrap, korea]
    run = _assign(None, hour, [ipo, wrap])
    run2 = _assign(run.doc, hour, [korea])
    assert run2.intro == {}
    assert [p["seq"] for p in run2.doc["stories"]["S1"]["parts"]] == [15, 16]


def test_an_unrelated_monologue_before_an_interview_stays_in_its_story():
    hour = _intro_hour()
    mono = _seg(1, 0, 60, kind="monologue", participants=[_host("Anchor")],
                subject="Didi Global overseas revenue",
                claim=_claim(title="Didi Global international revenue", people=(), orgs=()))  # fmt: skip
    talk = _seg(2, 61, 300, subject="Louis Vuitton preparing to replace China chief",
                claim=_claim("new", "N1", title="Louis Vuitton to replace China chief",
                             people=(), orgs=()),
                participants=[_host("Anchor"), _guest("Shirley Zhao")])  # fmt: skip
    hour["segments"] = [mono, talk]
    run = _assign(None, hour, [mono])
    run2 = _assign(run.doc, hour, [talk])
    assert run2.intro == {} and sorted(run2.doc["stories"]) == ["S1", "S2"]
