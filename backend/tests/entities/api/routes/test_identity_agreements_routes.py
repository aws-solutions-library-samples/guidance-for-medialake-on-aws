"""``POST /entities/identity/evidence-agreements`` (person-faces)."""

from __future__ import annotations

import api.handler  # noqa: F401 — triggers route registration
import pytest

TENANT = "tenant-1"


def _request(hour: str = "hour-2", carded: list[str] | None = None, agreements=None):
    from models import EvidenceAgreementsRequest

    return EvidenceAgreementsRequest.model_validate(
        {
            "scopeAssetId": hour,
            "authorization": {"policyRef": "live-hour-interviews", "runId": "run-1"},
            "agreements": agreements
            or [
                {
                    "cardPersonId": "p-long",
                    "biometricPersonId": "p-short",
                    "basis": "voice_card",
                    "subject": "S2",
                }
            ],
            "cardedPersonIds": carded or ["p-long"],
        }
    )


@pytest.fixture
def wired(monkeypatch):
    from routes import identity_agreements as route

    # Entity rows store no asset count; the route reads the link totals.
    people = {
        "p-long": {"name": "Jensen Huang", "status": "active", "created_at": "2026-02-01"},
        "p-short": {"name": "Jensen", "status": "active", "created_at": "2026-01-01"},
    }
    assets = {"p-long": 9, "p-short": 2}
    state: dict = {
        "row": {"status": "open", "a": "p-long", "b": "p-short", "a_name": "Jensen Huang",
                "b_name": "Jensen", "agreements": ["hour-1"], "agreement_bases": ["voice_card"],
                "agreement_name_hours": ["hour-1"]},
        "merged": [],
        "closed": [],
    }  # fmt: skip

    def record(tenant, pair, *, hour, basis, subject, two_cards, name_evidence=False):
        state.setdefault("reports", []).append((hour, basis, subject))
        row = dict(state["row"])
        row["agreements"] = sorted(set(row["agreements"]) | {hour})
        if name_evidence:
            row["agreement_name_hours"] = sorted(set(row["agreement_name_hours"]) | {hour})
        row["agreement_bases"] = sorted(set(row["agreement_bases"]) | {basis})
        if two_cards:
            row["auto_blocked"] = "two_cards"
        state["row"] = row
        return row

    monkeypatch.setattr(route._entities, "batch_get", lambda t, ids: {i: people[i] for i in ids})
    monkeypatch.setattr(route, "link_totals_many", lambda t, ids: {i: (0, assets[i]) for i in ids})
    monkeypatch.setattr(route._proposals, "get_name_proposal", lambda t, p: state["row"])
    monkeypatch.setattr(route._proposals, "record_agreement", record)
    monkeypatch.setattr(
        route._proposals,
        "decide",
        lambda t, row, *, status, decided_by: state["closed"].append((status, decided_by)) or True,
    )
    monkeypatch.setattr(route._identity, "list_match_exclusions", lambda t, ids: [])
    monkeypatch.setattr(
        route._proposals,
        "mark_auto_merge_intent",
        lambda t, p, *, survivor, loser: state.update(intent=(survivor, loser)) or True,
    )
    monkeypatch.setattr(route._proposals, "clear_auto_merge_intent", lambda t, p: None)
    monkeypatch.setattr(route, "effective_mode_for", lambda t: "persistent")
    monkeypatch.setattr(route, "voice_mode_for", lambda t: "persistent")
    monkeypatch.setattr(
        route.identity_merge,
        "merge_entities",
        lambda actor, loser, keep, **kw: state["merged"].append((loser, keep, kw)) or {},
    )
    state["assets"] = assets
    return route, state


def test_two_hours_of_agreement_merge_the_variant_into_the_larger_person(wired):
    route, state = wired
    result = route.agree(TENANT, _request()).results[0]
    assert result.outcome == "auto_merged"
    assert result.survivor_id == "p-long"
    loser, keep, kw = state["merged"][0]
    assert (loser, keep) == ("p-short", "p-long")
    assert "Jensen" in kw["extra_aliases"]
    assert kw["audit_kind"] == "identity.auto_merged"
    assert state["closed"] == [("auto_merged", "system:identity-fusion")]


def test_the_younger_person_with_more_assets_survives(wired):
    route, state = wired
    # p-short is older; p-long (younger) has more asset links, so it is kept.
    result = route.agree(TENANT, _request()).results[0]
    assert result.survivor_id == "p-long"
    state["assets"].update({"p-long": 1, "p-short": 30})
    state["closed"].clear()
    state["merged"].clear()
    result = route.agree(TENANT, _request(hour="hour-3")).results[0]
    assert result.survivor_id == "p-short"


def test_a_new_proposal_opens_with_its_first_agreement(wired, monkeypatch):
    route, state = wired
    calls: list[dict] = []
    monkeypatch.setattr(route._proposals, "get_name_proposal", lambda t, p: None)
    monkeypatch.setattr(
        route._proposals, "put_name_proposal", lambda t, **kw: calls.append(kw) or "pair"
    )
    route.agree(TENANT, _request())
    assert calls[0]["first_agreement"] == {
        "hour": "hour-2", "basis": "voice_card", "subject": "S2", "two_cards": False,
        "name_evidence": True,
    }  # fmt: skip
    assert (calls[0]["a_asset_count"], calls[0]["b_asset_count"]) == (9, 2)


def test_every_report_of_a_pair_is_recorded_before_it_is_evaluated(wired):
    route, state = wired
    reports = [
        {"cardPersonId": "p-long", "biometricPersonId": "p-short", "basis": "face_voice",
         "subject": "S1"},
        {"cardPersonId": "p-short", "biometricPersonId": "p-long", "basis": "voice_card",
         "subject": "S2"},
    ]  # fmt: skip
    results = route.agree(TENANT, _request(agreements=reports)).results
    # Both reports reach the proposal, whatever their order, and each gets the pair's result.
    assert [r[1] for r in state["reports"]] == ["face_voice", "voice_card"]
    assert [r.outcome for r in results] == ["auto_merged", "auto_merged"]
    assert [r.card_person_id for r in results] == ["p-long", "p-short"]
    assert len(state["merged"]) == 1


def test_a_second_hour_with_only_a_weak_basis_does_not_merge(wired):
    route, state = wired
    weak = [{"cardPersonId": "p-long", "biometricPersonId": "p-short", "basis": "voice_tag",
             "subject": "S2"}]  # fmt: skip
    result = route.agree(TENANT, _request(agreements=weak)).results[0]
    assert result.outcome == "recorded"
    assert "too_few_hours" in result.reasons
    assert state["merged"] == []


def test_a_retry_after_a_merge_whose_close_failed_finishes_the_close(wired, monkeypatch):
    route, state = wired
    state["row"]["auto_merge_intent"] = {"survivor": "p-long", "loser": "p-short"}
    merged_people = {
        "p-long": {"name": "Jensen Huang", "status": "active"},
        "p-short": {"name": "Jensen", "status": "active", "lifecycle_state": "merged",
                    "merged_into": "p-long"},
    }  # fmt: skip
    monkeypatch.setattr(
        route._entities, "batch_get", lambda t, ids: {i: merged_people[i] for i in ids}
    )
    result = route.agree(TENANT, _request()).results[0]
    assert (result.outcome, result.survivor_id) == ("auto_merged", "p-long")
    assert state["merged"] == []
    assert state["closed"] == [("auto_merged", "system:identity-fusion")]


def test_the_merge_intent_is_recorded_before_the_merge(wired):
    route, state = wired
    route.agree(TENANT, _request())
    assert state["intent"] == ("p-long", "p-short")


def test_one_hour_only_records_the_agreement(wired):
    route, state = wired
    state["row"]["agreements"] = []
    state["row"]["agreement_name_hours"] = []
    result = route.agree(TENANT, _request()).results[0]
    assert result.outcome == "recorded"
    assert "too_few_hours" in result.reasons
    assert state["merged"] == []


def test_both_carded_in_the_hour_is_never_merged(wired):
    route, state = wired
    result = route.agree(TENANT, _request(carded=["p-long", "p-short"])).results[0]
    assert result.outcome == "recorded"
    assert "two_cards" in result.reasons
    assert state["merged"] == []


def test_a_voice_switch_below_persistent_records_only(wired, monkeypatch):
    route, state = wired
    monkeypatch.setattr(route, "voice_mode_for", lambda t: "hour_only")
    result = route.agree(TENANT, _request()).results[0]
    assert result.outcome == "recorded"
    assert "not_persistent" in result.reasons


def test_a_pair_that_is_not_a_variant_writes_nothing(wired, monkeypatch):
    route, state = wired
    monkeypatch.setattr(route._proposals, "get_name_proposal", lambda t, p: None)
    monkeypatch.setattr(
        route._entities,
        "batch_get",
        lambda t, ids: {
            i: {"name": n, "status": "active"}
            for i, n in zip(ids, ("Ann Lee", "Bo Chen"), strict=True)
        },
    )
    result = route.agree(TENANT, _request()).results[0]
    assert result.outcome == "not_variant"
    assert state["merged"] == []


def test_each_hour_is_recorded_once_and_the_revision_moves(voice_registry, monkeypatch):
    from infra import proposal_outbox
    from infra.identity_proposals_repository import IdentityProposalsRepository

    monkeypatch.setattr(proposal_outbox, "publish_open", lambda *a, **k: True)
    repo = IdentityProposalsRepository()
    pair = repo.put_name_proposal(
        TENANT, a="p-a", b="p-b", name_similarity=0.9, structural_score=None, a_name="Jensen",
        b_name="Jensen Huang", a_aliases=[], b_aliases=[], a_asset_count=1, b_asset_count=2,
    )  # fmt: skip
    repo.record_agreement(
        TENANT, pair, hour="h1", basis="voice_card", subject="S1", two_cards=False
    )
    repo.record_agreement(
        TENANT, pair, hour="h1", basis="voice_card", subject="S1", two_cards=False
    )
    row = repo.record_agreement(
        TENANT, pair, hour="h2", basis="face_card", subject="S2", two_cards=False
    )
    assert row["agreements"] == ["h1", "h2"]
    assert row["agreement_bases"] == ["face_card", "voice_card"]
    assert int(row["agreement_rev"]) == 2


def test_a_lost_race_re_reads_and_keeps_both_hours(voice_registry, monkeypatch):
    from infra import identity_proposals_repository as ipr
    from infra import proposal_outbox

    published: list[dict] = []
    monkeypatch.setattr(
        proposal_outbox, "publish_open", lambda t, row, **k: published.append(row) or True
    )
    repo = ipr.IdentityProposalsRepository()
    pair = repo.put_name_proposal(
        TENANT, a="p-a", b="p-b", name_similarity=0.9, structural_score=None, a_name="Jensen",
        b_name="Jensen Huang", a_aliases=[], b_aliases=[], a_asset_count=1, b_asset_count=2,
        first_agreement={"hour": "h1", "basis": "voice_card", "subject": "S1", "two_cards": False},
    )  # fmt: skip
    real_get = repo.get_name_proposal
    raced = {"done": False}

    def get_then_race(tenant, key):
        row = real_get(tenant, key)
        if not raced["done"]:
            # Another hour commits between this read and the write.
            raced["done"] = True
            repo.record_agreement(
                tenant, key, hour="h2", basis="face_card", subject="S2", two_cards=False
            )
        return row

    monkeypatch.setattr(repo, "get_name_proposal", get_then_race)
    row = repo.record_agreement(
        TENANT, pair, hour="h3", basis="voice_card", subject="S3", two_cards=False
    )
    assert row["agreements"] == ["h1", "h2", "h3"]
    assert int(row["agreement_rev"]) == 3
    # Each write republished the row with its revision, for the review item.
    assert [int(p["agreement_rev"]) for p in published[-2:]] == [2, 3]
