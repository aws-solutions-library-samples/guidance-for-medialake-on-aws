"""reconcile-live-partition 1.3.0: live links, the lane rows, the close and the ack routes.

Design, (closed links once start and end are known) and
(the model-free close and LiveHourFinalizeForceClosed).
"""

from __future__ import annotations

import io
import json
import logging
import pathlib
from contextlib import redirect_stdout
from typing import Any

import handler as h
import live as lv
import pytest
import reconcile as r
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import DELETE, NO_CHANGE, StateDocument, StateRevisionConflict
from node_middleware import NodeContext, NodeInput

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

HOUR = "hour-1"
SOURCE = "source-1"
TENANT = "t-1"
DANA, LEE, ACME, RATES, PARIS, KIM = (
    f"entity-{n}" for n in ("dana", "lee", "acme", "rates", "paris", "kim")
)

LOOKUP = {
    "person": {"dana": {"entity_id": DANA}, "lee": {"entity_id": LEE}},
    "mentionedPerson": {"kim": {"entity_id": KIM}},
    "organization": {"acme": {"entity_id": ACME}},
    "topic": {"rates": {"entity_id": RATES}},
    "location": {"paris": {"entity_id": PARIS}},
}

PARTICIPANTS = [
    {
        "speaker_id": "H1",
        "name": "Dana",
        "affiliation": "Acme",
        "role": "CEO",
        "name_source": "own_turn",
    },
    {"speaker_id": "H2", "name": "Lee"},
]


def _hour(**fields: Any) -> dict[str, Any]:
    base = {
        "schema": "live-hour/1",
        "hour_asset_id": HOUR,
        "source_asset_id": SOURCE,
        "indexed": True,
        "status": "open",
        "hour_end_ms": None,
        "segments": [],
        "next_seq": 1,
        "settled_until_ms": 0,
        "processed_until_ms": 0,
        "window_ordinal": 0,
        "outbox": {"seq": 0, "pending": [], "failed": []},
        "speakers": {},
        "closing": None,
    }
    base.update(fields)
    return base


def _open(seq: int, start: int, end: int, **kw: Any) -> dict[str, Any]:
    return {
        "seq": seq,
        "start_ms": start,
        "end_ms": end,
        "kind": kw.pop("kind", "interview"),
        "subject": kw.pop("subject", "Rates"),
        "boundary_reason": "A turn to rates",
        "participants": kw.pop("participants", PARTICIPANTS),
        "topics": kw.pop("topics", [{"category": "Rates", "description": "Interest rates"}]),
        "mentioned_people": kw.pop("mentioned_people", [{"name": "Kim"}]),
        "locations": kw.pop("locations", [{"name": "Paris", "quote": "in Paris"}]),
        "status": kw.pop("status", "open"),
        "held": kw.pop("held", 1),
        "ended_flag": False,
        "entity": kw.pop("entity", {"minted": False, "mint_key": None, "status": None}),
        **kw,
    }


def _item(start: int, end: int, *, open_: bool = False, **kw: Any) -> dict[str, Any]:
    return {
        "start_time": r.fmt_hms(start),
        "end_time": r.fmt_hms(end),
        "kind": kw.pop("kind", "interview"),
        "subject": "Rates",
        "boundary_reason": "A turn to rates",
        "participants": kw.pop("participants", PARTICIPANTS),
        "topics": [{"category": "Rates", "description": "Interest rates"}],
        "mentioned_people": kw.pop("mentioned_people", [{"name": "Kim"}]),
        "locations": [{"name": "Paris", "quote": "in Paris"}],
        "open": open_,
        **kw,
    }


def _pair(first: dict[str, Any], seq: int = 2) -> list[dict[str, Any]]:
    """An open interview that has held, and the segment after it, which has held too."""
    return [first, _open(seq, 120_000, 150_000, held=2, kind="monologue", participants=[])]


def _settle(hour: dict[str, Any], **kw: Any) -> r.RunResult:
    return r.decide_run(
        hour,
        [_item(0, 120_000), _item(120_000, 180_000, open_=True, kind="monologue", participants=[])],
        head_ms=180_000,
        finalize=False,
        mode="decide",
        lookup=LOOKUP,
        now="2026-11-20T10:00:00Z",
        tenant_id=TENANT,
        **kw,
    )


# ---------------------------------------------------------------------------- links


def test_a_settled_interview_is_minted_with_closed_links_to_its_resolved_endpoints():
    result = _settle(_hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3))
    kinds = [a["kind"] for a in result.actions]
    # 1.4.0: the summary of the now final interview comes after its links.
    assert kinds == [
        "upsert_interview", "set_participants", "upsert_mention", "summarize_interview"
    ]  # fmt: skip
    upsert, participants, mentions, _summary = result.actions
    assert upsert["entity"]["metadata"]["lastAnalysedAt"] == "2026-11-20T10:00:00Z"
    assert participants["dependsOn"] == [upsert["id"]] == mentions["dependsOn"]
    links = {
        (
            ln["relationshipType"],
            json.dumps(ln["from"]),
            ln["to"].get("entityId") or ln["to"].get("mintKey"),
        )
        for ln in participants["links"]
    }
    root = json.dumps({"mintKey": "live-interview:hour-1:1"})
    hour_ref = json.dumps({"assetId": HOUR})
    assert ("contains-interview", hour_ref, "live-interview:hour-1:1") in links
    assert ("has-participant", root, DANA) in links and ("has-participant", hour_ref, LEE) in links
    assert ("features-organization", root, ACME) in links
    assert ("about-topic", root, RATES) in links
    contains = next(
        ln for ln in participants["links"] if ln["relationshipType"] == "contains-interview"
    )
    assert contains["metadata"] == {"startTime": "00:00:00.000", "endTime": "00:02:00.000"}
    targets = {ln["to"]["entityId"] for ln in mentions["links"]}
    assert targets == {KIM, PARIS}
    assert result.hour["resolved"]["person:dana"] == DANA


def test_a_participants_role_lands_on_both_of_its_has_participant_links():
    """1.0.1: the role the extraction read for a participant ("CEO") is edge metadata on the
    interview's link and the hour's link, not only on the organization link. A participant
    with no role (Lee) writes no `role` key at all, never an empty one."""
    result = _settle(_hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3))
    participants = next(a for a in result.actions if a["kind"] == "set_participants")
    by_person: dict[str, list[dict[str, Any]]] = {}
    for ln in participants["links"]:
        if ln["relationshipType"] == "has-participant":
            by_person.setdefault(ln["to"]["entityId"], []).append(ln["metadata"])
    assert len(by_person[DANA]) == 2
    assert all(meta["role"] == "CEO" for meta in by_person[DANA])
    assert len(by_person[LEE]) == 2
    assert all("role" not in meta for meta in by_person[LEE])
    organization = next(
        ln for ln in participants["links"] if ln["relationshipType"] == "features-organization"
    )
    assert organization["metadata"]["role"] == "CEO"


def test_an_on_screen_speakers_role_lands_on_its_has_participant_link():
    segment = {
        "participants": [],
        "on_screen_speakers": [
            {"speaker_id": "H3", "name": "Kim", "role": "Correspondent", "time": "00:00:10.000"}
        ],
        "start_ms": 0,
        "end_ms": 120_000,
    }
    state = {"hour_asset_id": HOUR, "resolved": {"person:kim": KIM}}
    participants, _mentions, _people = lv.interview_links(state, segment, "live-interview:hour-1:1")
    link = next(ln for ln in participants if ln["relationshipType"] == "has-participant")
    assert link["to"] == {"entityId": KIM}
    assert link["metadata"]["role"] == "Correspondent"
    assert link["metadata"]["nameSource"] == "lower_third"


def test_a_mention_of_someone_heard_in_the_hour_is_not_written():
    hour = _hour(
        segments=_pair(_open(1, 0, 120_000, held=2, mentioned_people=[{"name": "Dana"}])),
        next_seq=3,
        speakers={"H1": {"name": "Dana"}},
    )
    result = r.decide_run(
        hour,
        [_item(0, 120_000, mentioned_people=[{"name": "Dana"}]), _item(120_000, 180_000, open_=True, kind="monologue", participants=[])],
        head_ms=180_000, finalize=False, mode="decide", lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    mentions = [a for a in result.actions if a["kind"] == "upsert_mention"]
    assert all(ln["to"]["entityId"] != DANA for a in mentions for ln in a["links"])


def test_a_person_mentioned_earlier_who_now_speaks_has_the_mention_retracted():
    hour = _hour(
        mentions={KIM: ["live-interview:hour-1:1"]},
        segments=_pair(_open(2, 0, 120_000, held=2), seq=3),
        next_seq=4,
    )
    kim_speaks = [*PARTICIPANTS, {"speaker_id": "H3", "name": "Kim"}]
    lookup = {**LOOKUP, "person": {**LOOKUP["person"], "kim": {"entity_id": KIM}}}
    result = r.decide_run(
        hour,
        # 1.7.4: the monologue after it names nobody, so it does not keep the interview open.
        [_item(0, 120_000, participants=kim_speaks, mentioned_people=[]), _item(120_000, 180_000, open_=True, kind="monologue", participants=[], mentioned_people=[])],
        head_ms=180_000, finalize=False, mode="decide", lookup=lookup, tenant_id=TENANT,
    )  # fmt: skip
    retract = next(a for a in result.actions if a["kind"] == "retract_mention")
    assert {json.dumps(ln["from"]) for ln in retract["links"]} == {
        json.dumps({"mintKey": "live-interview:hour-1:1"}),
        json.dumps({"assetId": HOUR}),
    }
    assert KIM not in result.hour["mentions"]


def test_shadow_emits_no_link_and_no_lane():
    hour = _hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3)
    result = r.decide_run(
        hour, [_item(0, 120_000), _item(120_000, 180_000, open_=True)], head_ms=180_000,
        finalize=False, mode="shadow", lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    assert result.actions == [] and result.lane_from_ms is None and result.lane_items == []


def test_every_link_of_a_settled_interview_carries_its_start_and_end():
    on_screen = [{"name": "Kim", "speaker_id": "H9", "time": "00:00:30.000"}]
    hour = _hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3)
    result = r.decide_run(
        hour,
        [_item(0, 120_000, mentioned_people=[{"name": "Kim"}], on_screen_speakers=on_screen),
         _item(120_000, 180_000, open_=True, kind="monologue", participants=[])],
        head_ms=180_000, finalize=False, mode="decide", lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    links = [ln for a in result.actions if "links" in a for ln in a["links"]]
    assert links
    for link in links:
        assert link["metadata"].get("startTime") and link["metadata"].get("endTime"), link
    card = next(ln for ln in links if ln["metadata"].get("nameSource") == "lower_third")
    assert card["metadata"]["startTime"] == "00:00:30.000"
    assert card["metadata"]["endTime"] == "00:02:00.000"


def test_a_retracted_mention_carries_the_anchors_it_was_written_with():
    first = _settle(_hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3))
    assert first.hour["mentions"][KIM] == [
        {"mint_key": "live-interview:hour-1:1", "startTime": "00:00:00.000",
         "endTime": "00:02:00.000"}
    ]  # fmt: skip
    hour = first.hour
    hour["segments"] = [s for s in hour["segments"] if s["status"] == "settled"] + [
        _open(3, 180_000, 300_000, held=2),
        _open(4, 300_000, 330_000, held=2, kind="monologue", participants=[]),
    ]
    kim_speaks = [*PARTICIPANTS, {"speaker_id": "H3", "name": "Kim"}]
    result = r.decide_run(
        hour,
        # 1.7.4: the monologue after it names nobody, so it does not keep the interview open.
        [_item(180_000, 300_000, participants=kim_speaks, mentioned_people=[]),
         _item(300_000, 360_000, open_=True, kind="monologue", participants=[],
               mentioned_people=[])],
        head_ms=360_000, finalize=False, mode="decide",
        lookup={"person": {"kim": {"entity_id": KIM}}}, tenant_id=TENANT,
    )  # fmt: skip
    retract = next(a for a in result.actions if a["kind"] == "retract_mention")
    assert {json.dumps(ln["metadata"], sort_keys=True) for ln in retract["links"]} == {
        json.dumps({"endTime": "00:02:00.000", "startTime": "00:00:00.000"}, sort_keys=True)
    }


# ---------------------------------------------------------------------------- late cards

JONES = "entity-dana-jones"


def _written_interview(spoken_person: str) -> dict[str, Any]:
    return _open(
        1,
        0,
        120_000,
        status="settled",
        entity={
            "minted": True,
            "mint_key": "live-interview:hour-1:1",
            "status": "final",
            "participants": {"H1": spoken_person, "H2": LEE},
        },
    )


def _late_card(spoken_person: str, lookup: dict[str, Any]) -> r.RunResult:
    hour = _hour(
        segments=[_written_interview(spoken_person)],
        settled_until_ms=120_000,
        processed_until_ms=150_000,
        next_seq=2,
        resolved={"person:dana": spoken_person, "person:lee": LEE},
        speakers={"H1": {"name": "Dana Jones", "name_source": "own_turn"}, "H2": {"name": "Lee"}},
    )
    return r.decide_run(
        hour,
        [_item(120_000, 180_000, open_=True, kind="monologue", participants=[])],
        head_ms=180_000, finalize=False, mode="decide", lookup=lookup, tenant_id=TENANT,
    )  # fmt: skip


def test_a_late_card_re_points_the_interviews_links_to_the_cards_person():
    result = _late_card(DANA, {"person": {"dana jones": {"entity_id": JONES}}})
    retract, create = result.actions
    assert retract["kind"] == "retract_mention" and retract["reason"] == "late_card"
    assert {ln["to"]["entityId"] for ln in retract["links"]} == {DANA}
    assert create["kind"] == "set_participants"
    assert {ln["to"]["entityId"] for ln in create["links"]} == {JONES}
    for link in retract["links"] + create["links"]:
        assert link["relationshipType"] == "has-participant"
        assert link["metadata"]["startTime"] == "00:00:00.000"
        assert link["metadata"]["endTime"] == "00:02:00.000"
    settled = result.hour["segments"][0]
    assert settled["entity"]["participants"]["H1"] == JONES
    again = r.decide_run(
        result.hour, [_item(120_000, 240_000, open_=True, kind="monologue", participants=[])],
        head_ms=240_000, finalize=False, mode="decide", lookup={}, tenant_id=TENANT,
    )  # fmt: skip
    assert again.actions == []


def test_a_late_card_keeps_another_voices_link_to_the_earlier_person():
    """1.8.3: the transcript named the interviewer (H1) after the guest (H3, Dana). A card
    re-points H1; a link is deleted by type, ends and anchors, not by speaker, so deleting
    H1's links to Dana would delete H3's too, and the interview would lose its guest."""
    guest = {"speaker_id": "H3", "name": "Dana", "side": "guest"}
    segment = _written_interview(DANA)
    segment["participants"] = [*PARTICIPANTS, guest]
    segment["entity"]["participants"]["H3"] = DANA
    hour = _hour(
        segments=[segment],
        settled_until_ms=120_000,
        processed_until_ms=150_000,
        next_seq=2,
        resolved={"person:dana": DANA, "person:lee": LEE},
        speakers={
            "H1": {"name": "Dana Jones", "name_source": "own_turn"},
            "H2": {"name": "Lee"},
            "H3": {"name": "Dana", "name_source": "transcript"},
        },
    )
    result = r.decide_run(
        hour,
        [_item(120_000, 180_000, open_=True, kind="monologue", participants=[])],
        head_ms=180_000, finalize=False, mode="decide",
        lookup={"person": {"dana jones": {"entity_id": JONES}}}, tenant_id=TENANT,
    )  # fmt: skip
    assert [a["kind"] for a in result.actions] == ["set_participants"]
    assert {ln["to"]["entityId"] for ln in result.actions[0]["links"]} == {JONES}
    linked = result.hour["segments"][0]["entity"]["participants"]
    assert linked["H1"] == JONES and linked["H3"] == DANA


def test_a_late_card_renames_the_person_this_hour_minted_for_the_spoken_name():
    minted = lv.hour_minted_person_id(TENANT, HOUR, "Dana")
    result = _late_card(minted, {})
    (rename,) = result.actions
    assert rename["kind"] == "rename_participant"
    assert rename["entityRef"] == {"entityId": minted}
    assert (rename["name"], rename["alias"]) == ("Dana Jones", "Dana")
    assert result.hour["resolved"]["person:dana jones"] == minted


def test_a_late_card_never_renames_a_person_that_existed_before_the_hour():
    result = _late_card(DANA, {})
    assert result.actions == []


def test_a_late_card_decides_nothing_in_shadow():
    hour = _late_card(DANA, {}).hour  # any hour with a written interview
    result = r.decide_run(
        hour, [_item(120_000, 240_000, open_=True, kind="monologue", participants=[])],
        head_ms=240_000, finalize=False, mode="shadow",
        lookup={"person": {"dana jones": {"entity_id": JONES}}}, tenant_id=TENANT,
    )  # fmt: skip
    assert result.actions == []


# ---------------------------------------------------------------------------- lane


def test_the_lane_rewrites_the_range_from_the_tail_before_the_run():
    result = _settle(_hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3))
    assert (result.lane_from_ms, result.lane_to_ms) == (0, 180_000)
    (row,) = result.lane_items  # the monologue is not an interview row
    assert row["status"] == "final"
    assert row["interviewEntityId"] == lv.entity_id_for_mint_key(TENANT, "live-interview:hour-1:1")
    assert row["timeRange"]["start_time"] == {"value": 0.0, "rate": 1}


def test_an_open_interview_is_a_live_row_without_an_entity():
    hour = _hour(next_seq=1)
    result = r.decide_run(
        hour, [_item(0, 90_000, open_=True)], head_ms=90_000, finalize=False, mode="decide",
        lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    (row,) = result.lane_items
    assert row["status"] == "live" and "interviewEntityId" not in row
    assert result.actions == []


def test_a_finalize_rewrites_a_row_a_lost_lane_write_left_live():
    # Run N settled interview 1 and committed the hour, then its lane write was lost: the
    # stored lane still says live. The next run's tail starts past it; the finalize must
    # still write its row final.
    hour = _hour(
        hour_end_ms=3_600_000,
        segments=[
            _open(
                1,
                0,
                120_000,
                status="settled",
                entity={"minted": True, "mint_key": "live-interview:hour-1:1", "status": "final"},
            ),
            _open(2, 200_000, 3_500_000),
        ],
        settled_until_ms=120_000,
        processed_until_ms=3_500_000,
        next_seq=3,
        resolved={"person:dana": DANA, "person:lee": LEE},
    )
    window = r.decide_run(
        hour, [_item(200_000, 3_550_000, open_=True)], head_ms=3_550_000, finalize=False,
        mode="decide", lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    assert window.lane_from_ms == 200_000  # the ordinary window does not reach row 1
    final = r.decide_run(
        window.hour, [_item(200_000, 3_590_000, open_=True)], head_ms=3_600_000,
        finalize=True, mode="decide", lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    assert final.lane_from_ms == 0
    first = next(row for row in final.lane_items if row["timeRange"]["start_time"]["value"] == 0)
    assert first["status"] == "final"
    assert first["interviewEntityId"] == lv.entity_id_for_mint_key(
        TENANT, "live-interview:hour-1:1"
    )
    assert all(row["status"] == "final" for row in final.lane_items)


# ---------------------------------------------------------------------------- close


def test_a_stalled_close_settles_at_the_last_processed_point_and_mints_final():
    hour = _hour(
        processed_until_ms=150_000,
        segments=[_open(1, 0, 140_000)],
        next_seq=2,
        resolved={"person:dana": DANA, "person:lee": LEE},
    )
    result = r.close_run(hour, reason="stalled", mode="decide", now="t", tenant_id=TENANT)
    (segment,) = result.hour["segments"]
    assert segment["status"] == "settled" and segment["end_ms"] == 150_000
    upsert = result.actions[0]
    assert upsert["kind"] == "upsert_interview"
    assert upsert["entity"]["metadata"]["closedReason"] == "stalled"
    assert upsert["entity"]["metadata"]["endTime"] == "00:02:30.000"
    assert result.hour["status"] == "finalizing" and result.hour["closed_via"] == "close_only"
    assert result.hour["closing"] is None and result.vectors == []
    assert result.lane_items[0]["status"] == "final"


def test_a_close_keeps_what_an_earlier_run_left_pending():
    pending = [{"id": "a7", "kind": "set_participants", "attempts": 1}]
    hour = _hour(processed_until_ms=60_000, outbox={"seq": 7, "pending": pending, "failed": []})
    result = r.close_run(hour, reason="finalize_failed", mode="decide", tenant_id=TENANT)
    assert result.hour["outbox"]["pending"] == pending and result.actions == []


def test_a_short_open_interview_is_dropped_at_the_close():
    hour = _hour(processed_until_ms=40_000, segments=[_open(1, 0, 40_000)], next_seq=2)
    result = r.close_run(hour, reason="stalled", mode="decide", tenant_id=TENANT)
    assert result.actions == [] and result.lane_items == []


def test_a_finalize_ends_at_the_hours_end_with_closed_reason_complete():
    hour = _hour(hour_end_ms=3_600_000, segments=[_open(1, 3_400_000, 3_500_000)], next_seq=2)
    result = r.decide_run(
        hour, [_item(3_400_000, 3_590_000, open_=True)], head_ms=3_600_000, finalize=True,
        mode="decide", lookup=LOOKUP, tenant_id=TENANT,
    )  # fmt: skip
    assert result.hour["closed_via"] == "finalize"
    assert result.lane_to_ms == 3_600_000
    assert result.actions[0]["entity"]["metadata"]["closedReason"] == "complete"


# ---------------------------------------------------------------------------- handler


class Scope:
    def __init__(self, store: Store, group: str) -> None:
        self._store, self._group = store, group

    def get(self, name: str) -> StateDocument | None:
        row = self._store.rows.get((self._group, name))
        return (
            None
            if row is None
            else StateDocument(name=name, value=json.loads(json.dumps(row[0])), revision=row[1])
        )

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        row = self._store.rows.get((self._group, name))
        found = row[1] if row else 0
        if found != expected_revision:
            raise StateRevisionConflict("pipeline", name, expected_revision, found)
        self._store.rows[(self._group, name)] = (json.loads(json.dumps(value)), found + 1)
        self._store.writes.append((self._group, name))
        return StateDocument(name=name, value=value, revision=found + 1)

    def update(self, name: str, fn: Any) -> StateDocument | None:
        current = self.get(name)
        outcome = fn(None if current is None else current.value)
        if outcome is NO_CHANGE:
            return current
        if outcome is DELETE:
            self._store.rows.pop((self._group, name), None)
            return None
        return self.put(name, outcome, expected_revision=current.revision if current else 0)


class Store:
    def __init__(self, **fields: Any) -> None:
        self.rows: dict[tuple[str, str], tuple[dict[str, Any], int]] = {
            (HOUR, "hour"): (_hour(**fields), 3)
        }
        self.writes: list[tuple[str, str]] = []

    def pipeline(self, group: str | None = None) -> Scope:
        return Scope(self, group or HOUR)

    def hour(self) -> dict[str, Any]:
        return self.rows[(HOUR, "hour")][0]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(h, "get_base_url", lambda: "https://api.example/v1")
    # The fusion step's IdentityClient resolves the base URL in its own module.
    monkeypatch.setattr(h.ic, "get_base_url", lambda: "https://api.example/v1")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
    monkeypatch.setenv("ENVIRONMENT", "dev")


def _run(store: Store, data: dict[str, Any] | None = None, **config: Any):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id=TENANT,
        node_id="reconcile-live-partition",
        instance_id="n_decide",
        version="1.4.0",
        config=config,
        logger=logging.getLogger("reconcile-live-partition-live-test"),
        state=store,
    )
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    emf = [json.loads(line) for line in buffer.getvalue().splitlines() if line.startswith("{")]
    return out, emf


def test_a_recorded_close_request_runs_the_close_without_a_partition():
    store = Store(closing="stalled", processed_until_ms=150_000, segments=[_open(1, 0, 140_000)],
                  next_seq=2, resolved={"person:dana": DANA, "person:lee": LEE})  # fmt: skip
    out, _ = _run(store, mode="decide", headMs=None, finalize=None)
    assert out.routing_key == "live" and out.data["reason"] == "close_stalled"
    assert out.data["lane_from_seconds"] == 0.0 and out.data["lane_to_seconds"] == 150.0
    assert store.hour()["status"] == "finalizing" and store.hour()["closing"] is None


def test_the_shadow_switch_turns_decide_into_shadow():
    store = Store(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3)
    items = [_item(0, 120_000), _item(120_000, 180_000, open_=True)]
    out, _ = _run(
        store, {"items": items}, mode="decide", shadow=True, headMs=180_000, finalize=False
    )
    assert out.routing_key == "shadow" and out.data["action_count"] == 0
    assert out.data["lane_from_seconds"] is None


@pytest.mark.parametrize(
    ("reason", "via", "route", "forced"),
    [
        ("complete", "finalize", "finalized", False),
        ("complete", "close_only", "closed", False),
        ("finalize_failed", "close_only", "closed", True),
        ("stalled", "close_only", "done", True),
    ],
)
def test_ack_routes_by_how_the_hour_was_closed(reason, via, route, forced):
    store = Store(status="finalizing", closed_reason=reason, closed_via=via)
    out, emf = _run(store, mode="ack", applied=[], failed=[])
    assert out.routing_key == route and out.data["finalized"] is True
    assert out.data["forced_close"] is forced
    metric = [d for d in emf if "LiveHourFinalizeForceClosed" in d]
    assert bool(metric) is forced
    if forced:
        (doc,) = metric
        assert doc["reason"] == reason and doc["Deployment"] == "ml2-dev"
        dims = doc["_aws"]["CloudWatchMetrics"][0]["Dimensions"]
        assert dims == [["Deployment"], ["Deployment", "reason"]]


# ---------------------------------------------------------------------------- 1.4.0 summaries


def test_the_summary_request_carries_the_resolved_participants_and_the_interviews_names():
    hour = _hour(
        segments=_pair(_open(1, 0, 120_000, held=2)),
        next_seq=3,
        speakers={"H1": {"name": "Dana", "role": "CEO", "affiliation": "Acme", "entity_id": DANA}},
    )
    result = _settle(hour)
    (action,) = [a for a in result.actions if a["kind"] == "summarize_interview"]
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    assert action["dependsOn"] == [upsert["id"]]
    request = action["request"]
    assert request == {
        "subject": "Rates",
        "boundaryReason": "A turn to rates",
        "startMs": 0,
        "endMs": 120_000,
        "parts": [{"startMs": 0, "endMs": 120_000}],
        "breaks": [],
        "participants": [
            {"speakerId": "H1", "name": "Dana", "role": "CEO", "affiliation": "Acme",
             "personId": DANA},
            {"speakerId": "H2", "name": "Lee", "personId": LEE},
        ],
        # The hour's speakers, with the names this run found (H2's is new).
        "speakers": {
            "H1": {"name": "Dana", "role": "CEO", "affiliation": "Acme"}, "H2": {"name": "Lee"}
        },
        "organizations": ["Acme"],
        "topics": [{"category": "Rates", "description": "Interest rates"}],
        "locations": ["Paris"],
        "mentionedPeople": ["Kim"],
    }  # fmt: skip


def test_the_summary_request_cuts_the_ad_break_out():
    segment = _open(
        1, 0, 300_000, held=2,
        parts=[{"start_ms": 0, "end_ms": 100_000}, {"start_ms": 160_000, "end_ms": 300_000}],
        breaks=[{"start_ms": 100_000, "end_ms": 160_000}],
    )  # fmt: skip
    request = lv.summary_request(_hour(), segment)
    assert request["parts"] == [
        {"startMs": 0, "endMs": 100_000}, {"startMs": 160_000, "endMs": 300_000}
    ]  # fmt: skip
    assert request["breaks"] == [{"startMs": 100_000, "endMs": 160_000}]


def test_the_summary_request_lists_each_affiliation_once():
    people = [
        {"speaker_id": "H1", "name": "Dana", "affiliation": "Acme"},
        {"speaker_id": "H2", "name": "Lee", "affiliation": " acme "},
        {"speaker_id": "H3", "name": "Kim"},
    ]
    request = lv.summary_request(_hour(), _open(1, 0, 60_000, participants=people))
    assert request["organizations"] == ["Acme"]
    assert [p["speakerId"] for p in request["participants"]] == ["H1", "H2", "H3"]


def test_the_close_records_that_no_summary_was_written():
    hour = _hour(segments=[_open(1, 0, 120_000)], next_seq=2, processed_until_ms=120_000,
                 hour_end_ms=3_600_000)  # fmt: skip
    result = r.close_run(hour, reason="stalled", mode="decide", tenant_id=TENANT)
    assert not [a for a in result.actions if a["kind"] == "summarize_interview"]
    (upsert,) = [a for a in result.actions if a["kind"] == "upsert_interview"]
    assert upsert["entity"]["metadata"]["summaryStatus"] == "not_run"
    assert upsert["entity"]["metadata"]["summaryReason"] == "closed_without_model"
    assert upsert["entity"]["metadata"]["description"] == "A turn to rates"


def test_summaries_off_record_disabled_and_ask_for_none():
    result = _settle(_hour(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3),
                     summarize=False)  # fmt: skip
    assert not [a for a in result.actions if a["kind"] == "summarize_interview"]
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    assert upsert["entity"]["metadata"]["summaryStatus"] == "skipped"
    assert upsert["entity"]["metadata"]["summaryReason"] == "disabled"


@pytest.mark.parametrize(("setting", "kinds"), [(None, 1), ("true", 1), ("false", 0), (False, 0)])
def test_the_summarize_setting_is_on_unless_switched_off(setting, kinds):
    store = Store(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3)
    items = [_item(0, 120_000), _item(120_000, 180_000, open_=True, kind="monologue",
                                      participants=[])]  # fmt: skip
    config = {} if setting is None else {"summarizeInterviews": setting}
    out, _ = _run(store, {"items": items}, mode="decide", headMs=180_000, finalize=False, **config)
    pending = out.data["pending_actions"]
    assert sum(a["kind"] == "summarize_interview" for a in pending) == kinds
    upsert = next(a for a in pending if a["kind"] == "upsert_interview")
    status = upsert["entity"]["metadata"]["summaryStatus"]
    assert status == ("pending" if kinds else "skipped")


def test_a_bad_summarize_setting_fails_the_run():
    store = Store(segments=_pair(_open(1, 0, 120_000, held=2)), next_seq=3)
    with pytest.raises(h.NodePermanentError):
        _run(store, {"items": [_item(0, 120_000)]}, mode="decide", headMs=180_000,
             finalize=False, summarizeInterviews="maybe")  # fmt: skip


# ---------------------------------------------------------------- 1.7.0 names


def test_display_name_title_cases_all_caps_only():
    assert lv.display_name("DANA REYES") == "Dana Reyes"
    assert lv.display_name("ALEX MCKEE") == "Alex McKee"
    assert lv.display_name("Dana McKee") == "Dana McKee"


def test_canonical_text_replaces_variants_and_near_surnames():
    state = {"resolved": {"person:dana rayes": "p-1"}, "resolved_names": {"p-1": "Dana Reyes"}}
    segment = {"participants": [{"speaker_id": "H2", "name": "Dana Rayes", "side": "guest"}]}
    assert lv.canonical_text(state, segment, "Rates with Dana Rayes") == "Rates with Dana Reyes"
    assert lv.canonical_text(state, segment, "dana reyez on rates") == "Dana Reyes on rates"
    assert lv.canonical_text(state, segment, "Dana said no") == "Dana said no"


def test_canonical_text_replaces_whole_words_and_leaves_the_name_alone():
    state = {"resolved": {"person:sarah": "p-1", "person:ed": "p-2"},
             "resolved_names": {"p-1": "Sarah Jones", "p-2": "Ed Balls"}}  # fmt: skip
    segment = {"participants": [
        {"speaker_id": "H2", "name": "Sarah Jones", "name_as_spoken": "Sarah", "side": "guest"},
        {"speaker_id": "H3", "name": "Ed Balls", "name_as_spoken": "Ed", "side": "guest"},
    ]}  # fmt: skip
    # A variant contained in the canonical name.
    assert lv.canonical_text(state, segment, "Sarah Jones on the Sarahan dust storm") == (
        "Sarah Jones on the Sarahan dust storm"
    )
    # A one-token variant, and a variant that prefixes an unrelated word.
    assert lv.canonical_text(state, segment, "Ed on education funding") == (
        "Ed Balls on education funding"
    )
    assert lv.canonical_text(state, segment, "Ed Balls on education funding") == (
        "Ed Balls on education funding"
    )
    assert lv.canonical_text(state, segment, "Sarah's view") == "Sarah Jones's view"
    once = lv.canonical_text(state, segment, "Sarah talks to Ed")
    assert once == "Sarah Jones talks to Ed Balls"
    assert lv.canonical_text(state, segment, once) == once


def test_a_face_matched_person_names_the_participant_and_its_cue_label():
    # 1.7.5: hour 01a2272d68c8's host. The face matched person "David Gura"; the name
    # lookup found only the transcript's "David Guerra", another person.
    state = {
        "resolved": {"person:david guerra": "p-guerra"},
        "resolved_names": {"p-guerra": "David Guerra"},
        "speakers": {
            "H19": {
                "name": "David Guerra",
                "decided": {"name": "David Gura", "person_id": "p-gura", "name_source": "face_match"},
            },
        },
    }  # fmt: skip
    segment = _open(1, 0, 60_000, participants=[{"speaker_id": "H19", "name": "David Guerra"}])
    request = lv.summary_request(state, segment)
    (host,) = request["participants"]
    assert (host["name"], host["variants"], host["personId"]) == (
        "David Gura",
        ["David Guerra"],
        "p-gura",
    )
    assert request["speakers"]["H19"]["name"] == "David Gura"
    assert lv.canonical_text(state, segment, "asked by host David Guerra") == (
        "asked by host David Gura"
    )


def test_a_speaker_the_decision_named_nobody_keeps_the_transcripts_name():
    state = {"speakers": {"H4": {"name": "Dana", "decided": {"name_source": None}}}}
    request = lv.summary_request(state, _open(1, 0, 60_000, participants=[]))
    assert request["speakers"]["H4"]["name"] == "Dana"


def test_remember_keeps_the_resolved_persons_name():
    state: dict = {}
    lv.remember(state, {"person": {"dana rayes": {"entity_id": "p-1", "name": "Dana Reyes"}}})
    assert state["resolved_names"] == {"p-1": "Dana Reyes"}


def test_has_guest_reads_sides_and_known_hosts():
    state = {"resolved": {"person:anchor": "p-anchor"}}
    hosts = {"participants": [{"speaker_id": "H1", "side": "host"},
                              {"speaker_id": "H2", "name": "Anchor"}]}  # fmt: skip
    assert not lv.has_guest(state, hosts, {"p-anchor"}, set())
    assert lv.has_guest(state, hosts, set(), set())


# ---------------------------------------------------------------- 1.7.1


def test_a_segments_own_guest_label_wins_over_the_recorded_hosts():
    state = {"resolved": {"person:pat morgan": "p-morgan"}}
    segment = {"participants": [{"speaker_id": "H1", "side": "host"},
                                {"speaker_id": "G1", "name": "Pat Morgan", "side": "guest"}]}  # fmt: skip
    assert lv.has_guest(state, segment, {"p-morgan"}, {"pat morgan"})
    # A missing side still defers to the recorded hosts.
    unlabelled = {"participants": [{"speaker_id": "H1", "side": "host"},
                                   {"speaker_id": "G1", "name": "Pat Morgan"}]}  # fmt: skip
    assert not lv.has_guest(state, unlabelled, {"p-morgan"}, {"pat morgan"})


def test_hour_hosts_leave_out_a_recorded_host_the_hour_names_only_as_a_guest():
    state = {
        "resolved": {"person:pat morgan": "p-morgan", "person:anchor": "p-anchor"},
        "segments": [
            {"participants": [{"speaker_id": "H1", "name": "Anchor", "side": "host"},
                              {"speaker_id": "G1", "name": "Pat Morgan", "side": "guest"}]},
        ],
    }  # fmt: skip
    ids, names = lv.hour_hosts(state, {"p-morgan": "Pat Morgan", "p-kim": "Kim"})
    assert ids == {"p-anchor", "p-kim"}
    assert names == {"anchor", "kim"}


# ---------------------------------------------------------------- 1.8.1


def test_a_speaker_nothing_identifies_beside_a_named_host_is_not_a_guest():
    blank = {"name": None, "affiliation": None, "role": None, "side": "guest"}
    simulcast = {"participants": [
        {"speaker_id": "H1", "name": "Romaine Bostick", "side": "host"},
        {"speaker_id": "H34", **blank}, {"speaker_id": "H35", **blank},
    ]}  # fmt: skip
    assert not lv.has_guest({}, simulcast, set(), set())
    # An affiliation or a role identifies a guest (a mine's spokesperson, unnamed).
    mine = {"participants": [
        {"speaker_id": "H55", "name": "Jennifer Zabasajja", "side": "host"},
        {"speaker_id": "H56", **blank, "affiliation": "Volterra"},
    ]}  # fmt: skip
    assert lv.has_guest({}, mine, set(), set())
    # Without a named host nothing changes: an unnamed speaker is still a guest.
    unnamed = {"participants": [{"speaker_id": "H1", "side": "host"}, {"speaker_id": "H2"}]}
    assert lv.has_guest({}, unnamed, set(), set())


def _carded(hour_asset_id: str, spoken: str, card: str, tenant: str = "default"):
    person = lv.hour_minted_person_id(tenant, hour_asset_id, spoken)
    return person, {
        "hour_asset_id": hour_asset_id,
        "resolved": {f"person:{spoken.casefold()}": person, f"person:{card.casefold()}": person},
        "resolved_names": {person: spoken},
        "speakers": {
            "H6": {
                "name": card,
                "name_source": "own_turn",
                "entity_id": person,
                "decided": {"name": card, "name_source": "name_card", "person_id": person,
                            "row": 2},
            }
        },
    }  # fmt: skip


def test_a_person_minted_for_the_spoken_name_takes_the_card_name_once():
    # Hour 01a22e0b39bf (a test deployment): heard as "Andrew Ballei", carded "Andrew Bialecki".
    person, state = _carded("01a22e0b39bf_a40c8ab0ae8c", "Andrew Ballei", "Andrew Bialecki")
    out = lv.card_renames(state, tenant_id="default", card_sources=("own_turn", "confirmed"))
    assert out == [
        (
            "rename_participant",
            {
                "entityRef": {"entityId": person},
                "name": "Andrew Bialecki",
                "alias": "Andrew Ballei",
            },
        )
    ]
    assert lv.person_name(state, person) == "Andrew Bialecki"
    # The next run's lookup still reads the old name until the rename lands: no repeat,
    # and the card name stays.
    state["resolved_names"] = {person: "Andrew Ballei"}
    assert lv.card_renames(state, tenant_id="default", card_sources=("own_turn",)) == []
    assert lv.person_name(state, person) == "Andrew Bialecki"


def test_a_person_that_existed_before_the_hour_or_a_reviewers_decision_is_not_renamed():
    person, state = _carded("hour-1", "Olivier Abra", "Olivier Bron")
    state["resolved_names"] = {"entity-older": "Olivier Abra"}
    state["speakers"]["H6"]["decided"]["person_id"] = "entity-older"
    assert lv.card_renames(state, tenant_id="default", card_sources=("own_turn",)) == []
    person, state = _carded("hour-1", "Olivier Abra", "Olivier Bron")
    state["speakers"]["H6"]["decided"]["row"] = 1
    assert lv.card_renames(state, tenant_id="default", card_sources=("own_turn",)) == []
    # The card name already belongs to someone else.
    person, state = _carded("hour-1", "Olivier Abra", "Olivier Bron")
    state["resolved"]["person:olivier bron"] = "entity-other"
    assert lv.card_renames(state, tenant_id="default", card_sources=("own_turn",)) == []


def test_a_card_that_only_adds_a_title_does_not_rename():
    # Hour 01a22d9d825b (a test deployment): heard "Darrell Issa", carded "Rep. Darrell Issa".
    person, state = _carded("01a22d9d825b_f4a8a252943e", "Darrell Issa", "Rep. Darrell Issa")
    assert lv.card_renames(state, tenant_id="default", card_sources=("own_turn",)) == []
