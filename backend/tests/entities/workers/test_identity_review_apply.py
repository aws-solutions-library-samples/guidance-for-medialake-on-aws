"""The identity review apply worker.

A fake reviews reader stands in for the signed re-read. Covers: a stored review that does
not match the event is dropped; a safeguard refusal publishes ``ApplyFailed``; a missing
proposal publishes ``proposal_gone``; a replay of a closed proposal is a no-op; and each
voice kind is applied by its row shape.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from infra import identity_proposal_apply as apply_mod
from infra.identity_proposal_apply import ApplyRefused, ProposalApplier, check_decision
from workers.identity_review_apply import handler as h


def _review(kind="voice.same_voice", pid="vp_1", decision="merge", status="approved", **dec):
    return {
        "reviewId": "rev_1",
        "purpose": "identity.proposal",
        "status": status,
        "decidedBy": "user-1",
        "identityProposal": {"proposalId": pid, "proposalKind": kind},
        "decisions": [
            {
                "decidedAt": "2026-11-25T10:00:00Z",
                "identityDecision": {"decision": decision, **dec},
            }
        ],
    }


def _event(kind="voice.same_voice", pid="vp_1", decision="merge", **dec):
    return {
        "tenant_id": "t-1",
        "review_id": "rev_1",
        "purpose": "identity.proposal",
        "decided_by": "user-1",
        "identity_proposal": {
            "proposalId": pid,
            "proposalKind": kind,
            "decision": decision,
            **dec,
        },
    }


@pytest.fixture
def world(monkeypatch):
    state = {"review": _review(), "row": None, "published": [], "closed": []}

    monkeypatch.setattr(
        h.reviews_reader, "get_review", lambda tenant_id, review_id: state["review"]
    )
    applier = MagicMock()
    applier.load.side_effect = lambda tenant_id, kind, pid: state["row"]
    applier.apply.side_effect = lambda tenant_id, kind, row, decision, **kw: "merged"
    applier.close.side_effect = lambda *a, **k: state["closed"].append(a) or True
    monkeypatch.setattr(h, "_applier", applier)
    monkeypatch.setattr(h, "publish_event", lambda e: state["published"].append(e))
    monkeypatch.setattr(h.ops, "record_activity", lambda *a, **k: None)
    state["applier"] = applier
    return state


def test_a_mismatched_stored_decision_is_not_applied(world):
    world["review"] = _review(decision="keep_distinct")
    world["row"] = {"proposal_id": "vp_1", "status": "open", "a": "vs_1", "b": "vs_2"}
    assert h.process(_event()) == "mismatch"
    world["applier"].apply.assert_not_called()


def test_an_undecided_review_is_not_applied(world):
    world["review"] = _review(status="pending")
    assert h.process(_event()) == "mismatch"


def test_a_refused_read_stops_without_retry(world, monkeypatch):
    def refuse(tenant_id, review_id):
        raise h.reviews_reader.ReviewReadRefused(403, "no")

    monkeypatch.setattr(h.reviews_reader, "get_review", refuse)
    assert h.process(_event()) == "read_refused"


def test_a_missing_proposal_publishes_proposal_gone(world):
    world["row"] = None
    assert h.process(_event()) == "proposal_gone"
    (event,) = world["published"]
    assert event.reason == "proposal_gone"
    assert event.review_id == "rev_1"


def test_a_closed_proposal_is_a_replay_no_op(world):
    world["row"] = {"proposal_id": "vp_1", "status": "merged", "a": "vs_1", "b": "vs_2"}
    assert h.process(_event()) == "already_closed"
    world["applier"].apply.assert_not_called()


def test_a_safeguard_refusal_publishes_apply_failed(world):
    world["row"] = {"proposal_id": "vp_1", "status": "open", "a": "vs_1", "b": "vs_2"}

    def refuse(*a, **k):
        raise ApplyRefused("VOICE_COOCCURRED", "heard together")

    world["applier"].apply.side_effect = refuse
    assert h.process(_event()) == "refused"
    (event,) = world["published"]
    assert event.reason == "VOICE_COOCCURRED"
    assert world["closed"] == []


def test_an_applied_decision_closes_the_proposal(world):
    world["row"] = {"proposal_id": "vp_1", "status": "open", "a": "vs_1", "b": "vs_2"}
    assert h.process(_event()) == "applied"
    assert world["closed"][0][3] == "merged"


# ---------------------------------------------------------------------------
# The per-kind rule, by row shape
# ---------------------------------------------------------------------------


def test_bind_conflict_never_merges():
    row = {"a": "vs_1", "b": "vs_2"}
    with pytest.raises(ApplyRefused) as exc:
        check_decision("voice.bind_conflict", row, {"decision": "merge"})
    assert exc.value.code == "DECISION_NOT_ALLOWED"
    assert check_decision("voice.bind_conflict", row, {"decision": "keep_distinct"})


def test_bind_conflict_without_a_split_cluster_offers_no_keep_distinct():
    with pytest.raises(ApplyRefused):
        check_decision("voice.bind_conflict", {"a": "vs_1", "b": ""}, {"decision": "keep_distinct"})


def test_same_voice_merge_needs_two_clusters():
    with pytest.raises(ApplyRefused):
        check_decision("voice.same_voice", {"a": "vs_1", "b": "e-1"}, {"decision": "merge"})


def test_voice_tag_conflict_choose_must_be_one_of_the_two_persons():
    row = {"a": "e-1", "b": "e-2"}
    assert check_decision(
        "voice.voice_tag_conflict", row, {"decision": "choose", "chosen_entity_id": "e-2"}
    )
    with pytest.raises(ApplyRefused):
        check_decision(
            "voice.voice_tag_conflict", row, {"decision": "choose", "chosen_entity_id": "e-9"}
        )


@pytest.fixture
def applier(monkeypatch):
    voices, proposals, identity, entities = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    entities.get.return_value = {"entity_id": "e-2", "status": "active"}
    bound: list = []
    merged: list = []
    monkeypatch.setattr(
        apply_mod.ops, "bind_cluster", lambda repo, t, c, p, **k: bound.append((c, p, k["via"]))
    )
    monkeypatch.setattr(
        apply_mod.ops, "merge_clusters", lambda repo, t, a, b, **k: merged.append((a, b)) or (a, b)
    )
    a = ProposalApplier(voices=voices, proposals=proposals, identity=identity, entities=entities)
    return a, {
        "bound": bound,
        "merged": merged,
        "voices": voices,
        "proposals": proposals,
        "identity": identity,
    }


def test_same_voice_merge_goes_through_the_registry_safeguards(applier):
    a, w = applier
    status = a.apply(
        "t-1", "voice.same_voice", {"a": "vs_1", "b": "vs_2"}, {"decision": "merge"}, user_id="u"
    )
    assert status == "merged"
    assert w["merged"] == [("vs_1", "vs_2")]


def test_a_refused_registry_merge_becomes_apply_refused(applier, monkeypatch):
    a, _ = applier

    def refuse(*args, **kw):
        raise apply_mod.ops.VoiceMergeRefused("VOICE_COOCCURRED", "heard together")

    monkeypatch.setattr(apply_mod.ops, "merge_clusters", refuse)
    with pytest.raises(ApplyRefused) as exc:
        a.apply(
            "t-1",
            "voice.same_voice",
            {"a": "vs_1", "b": "vs_2"},
            {"decision": "merge"},
            user_id="u",
        )
    assert exc.value.code == "VOICE_COOCCURRED"


def test_keep_distinct_writes_a_cannot_link(applier):
    a, w = applier
    a.apply(
        "t-1",
        "voice.same_voice",
        {"a": "vs_1", "b": "vs_2"},
        {"decision": "keep_distinct"},
        user_id="u",
    )
    w["voices"].put_notsame.assert_called_once()


def test_name_conflict_bind_to_binds_confirmed(applier):
    a, w = applier
    a.apply(
        "t-1",
        "voice.name_conflict",
        {"a": "vs_1", "b": ""},
        {"decision": "bind_to", "target_entity_id": "e-2"},
        user_id="u",
    )
    assert w["bound"] == [("vs_1", "e-2", "confirmed")]


def test_voice_tag_conflict_choose_binds_the_hour_cluster_and_records_the_human_decision(applier):
    a, w = applier
    w["voices"].get_hour_row.return_value = {"cluster_id": "vs_7", "status": "active"}
    w["voices"].resolve_chain.return_value = ("vs_7", {"cluster_id": "vs_7"})
    row = {"a": "e-1", "b": "e-2", "evidence": {"hour": "h1", "assignmentId": "as1", "h": "3"}}
    a.apply(
        "t-1",
        "voice.voice_tag_conflict",
        row,
        {"decision": "choose", "chosen_entity_id": "e-2"},
        user_id="u",
        review_id="rev_1",
    )
    assert w["bound"] == [("vs_7", "e-2", "confirmed")]
    kwargs = w["proposals"].put_human_decision.call_args.kwargs
    assert (kwargs["scope"], kwargs["assignment_id"], kwargs["subject"]) == ("h1", "as1", "S3")


def test_voice_tag_conflict_keep_distinct_is_a_person_match_exclusion(applier):
    a, w = applier
    a.apply(
        "t-1",
        "voice.voice_tag_conflict",
        {"a": "e-1", "b": "e-2", "evidence": {}},
        {"decision": "keep_distinct"},
        user_id="u",
        review_id="rev_1",
    )
    w["identity"].put_match_exclusion.assert_called_once()


def test_name_variant_merge_runs_the_shared_merge_with_the_variant_as_alias(applier, monkeypatch):
    a, _ = applier
    calls: list = []
    monkeypatch.setattr(
        apply_mod.identity_merge,
        "merge_entities",
        lambda actor, loser, survivor, **kw: calls.append((loser, survivor, kw["extra_aliases"])),
    )
    row = {
        "a": "e-1",
        "b": "e-2",
        "a_name": "Jensen Huang",
        "b_name": "Jensenwan",
        "b_aliases": ["Jensen W."],
    }
    a.apply(
        "t-1",
        "name.variant",
        row,
        {"decision": "merge", "survivor_id": "e-1"},
        user_id="u",
        review_id="rev_1",
    )
    assert calls == [("e-2", "e-1", ["Jensenwan", "Jensen W."])]
