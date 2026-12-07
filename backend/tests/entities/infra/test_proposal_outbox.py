"""The identity proposal outbox and its repository hooks (person-faces).

Run on moto DynamoDB through the ``voice_registry`` fixture, with ``publish_event``
recorded:

* ``put_proposal`` publishes ``IdentityProposalOpened`` once and marks the row; a repeat
  publishes nothing;
* the tenant's ``identityReviewTeamId`` rides on the event as ``team_id``;
* ``decide_proposal`` publishes ``IdentityProposalClosed`` with its status, and
  ``expire_oldest`` therefore publishes ``expired``;
* a failed publish leaves ``review_published_at`` unset, and sweeper pass 8 publishes it;
* the voice purge closes every open proposal BEFORE the rows are deleted;
* name proposals are raised once per pair, and erasure closes those naming the person.
"""

from __future__ import annotations

from typing import Any

import pytest
from infra import identity_keys as keys
from infra import proposal_outbox


@pytest.fixture
def published(monkeypatch) -> list[Any]:
    events: list[Any] = []

    def record(event, **_kwargs):
        events.append(event)
        return f"ev-{len(events)}"

    monkeypatch.setattr(proposal_outbox, "publish_event", record)
    return events


def _opened(events):
    return [e for e in events if e.detail_type == "IdentityProposalOpened"]


def _closed(events):
    return [e for e in events if e.detail_type == "IdentityProposalClosed"]


class TestVoiceProposalHooks:
    def test_a_new_proposal_is_published_once_and_marked(self, voice_registry, published):
        repo, _ = voice_registry
        pid = repo.put_proposal("t-1", kind="same_voice", a="vs_1", b="vs_2", score=0.91)
        assert pid
        assert repo.put_proposal("t-1", kind="same_voice", a="vs_1", b="vs_2", score=0.91) is None

        opened = _opened(published)
        assert len(opened) == 1
        event = opened[0]
        assert (event.proposal_kind, event.proposal_id) == ("voice.same_voice", pid)
        assert [s["cluster_id"] for s in event.subjects] == ["vs_1", "vs_2"]
        assert event.score == pytest.approx(91.0)
        assert event.team_id is None
        assert repo.get_proposal("t-1", pid)["review_published_at"]

    def test_the_review_team_rides_on_the_event(self, voice_registry, published):
        from infra.identity_repository import IdentityRepository

        repo, _ = voice_registry
        IdentityRepository().put_face_settings(
            "t-1",
            faces="off",
            retention_days=None,
            cluster_retention_days=None,
            identity_review_team_id="identity-reviewers",
            updated_by="u-1",
        )
        repo.put_proposal(
            "t-1",
            kind="name_conflict",
            a="vs_3",
            evidence={"hour": "hour-1", "assignmentId": "a1", "h": "2"},
        )
        event = _opened(published)[0]
        assert event.team_id == "identity-reviewers"
        assert event.evidence == [{"asset_id": "hour-1", "text": "S2"}]
        assert event.context["assignmentId"] == "a1"

    def test_a_decision_publishes_the_close_with_its_status(self, voice_registry, published):
        repo, _ = voice_registry
        pid = repo.put_proposal("t-1", kind="same_voice", a="vs_1", b="vs_2")
        assert repo.decide_proposal("t-1", pid, status="decided", decided_by="u-1")
        assert repo.decide_proposal("t-1", pid, status="decided", decided_by="u-1") is False

        closed = _closed(published)
        assert len(closed) == 1
        assert (closed[0].proposal_kind, closed[0].outcome) == ("voice.same_voice", "decided")

    def test_expiry_publishes_expired(self, voice_registry, published):
        repo, _ = voice_registry
        for n in range(3):
            repo.put_proposal("t-1", kind="same_voice", a=f"vs_{n}", b=f"vs_{n + 10}")
        assert repo.expire_oldest("t-1", keep=1) == 2
        assert [e.outcome for e in _closed(published)] == ["expired", "expired"]


class TestRetry:
    def test_a_failed_publish_is_retried_by_pass_8(self, voice_registry, monkeypatch):
        repo, _ = voice_registry
        monkeypatch.setattr(proposal_outbox, "publish_event", lambda *a, **k: None)
        pid = repo.put_proposal("t-1", kind="same_voice", a="vs_1", b="vs_2")
        assert "review_published_at" not in repo.get_proposal("t-1", pid)

        events: list[Any] = []
        monkeypatch.setattr(
            proposal_outbox, "publish_event", lambda e, **k: events.append(e) or "ev-1"
        )
        counts = proposal_outbox.publish_unpublished("t-1")
        assert counts == {"pending": 1, "published": 1}
        assert repo.get_proposal("t-1", pid)["review_published_at"]
        assert proposal_outbox.publish_unpublished("t-1") == {"pending": 0, "published": 0}


class TestCloseBeforeDelete:
    @pytest.fixture(autouse=True)
    def _no_voice_index(self, monkeypatch):
        """The purge also sweeps the tenant's voice vectors. These tests are about the
        proposal rows, so the S3 Vectors walk (no index exists under moto) finds nothing."""
        from infra import voice_vectors

        monkeypatch.setattr(voice_vectors, "delete_tenant_vectors", lambda _tenant_id: 0)

    def test_the_voice_purge_closes_open_proposals_before_deleting_them(
        self, voice_registry, monkeypatch
    ):
        from infra import voice_lifecycle

        repo, _ = voice_registry
        pid = repo.put_proposal("t-1", kind="same_voice", a="vs_1", b="vs_2")
        seen_rows_at_close: list[bool] = []

        def record(event, **_kwargs):
            if event.detail_type == "IdentityProposalClosed":
                seen_rows_at_close.append(repo.get_proposal("t-1", pid) is not None)
            return "ev-1"

        monkeypatch.setattr(proposal_outbox, "publish_event", record)

        class NoVoiceRows:
            def list_tenant_evidence(self, *_a):
                return []

        voice_lifecycle.purge_tenant(NoVoiceRows(), "t-1")
        assert seen_rows_at_close == [True]
        assert repo.get_proposal("t-1", pid) is None

    def test_a_failed_close_stops_the_purge_before_any_delete(self, voice_registry, monkeypatch):
        from infra import voice_lifecycle

        repo, _ = voice_registry
        pid = repo.put_proposal("t-1", kind="same_voice", a="vs_1", b="vs_2")
        monkeypatch.setattr(proposal_outbox, "publish_event", lambda *a, **k: None)

        class NoVoiceRows:
            def list_tenant_evidence(self, *_a):
                return []

        with pytest.raises(proposal_outbox.ProposalPublishError):
            voice_lifecycle.purge_tenant(NoVoiceRows(), "t-1")
        assert repo.get_proposal("t-1", pid) is not None


class TestNameProposals:
    def test_a_pair_is_proposed_once_in_either_order(self, voice_registry, published):
        from infra.identity_proposals_repository import IdentityProposalsRepository

        repo = IdentityProposalsRepository()
        kwargs = {
            "name_similarity": 0.8,
            "structural_score": 0.0,
            "a_aliases": [],
            "b_aliases": ["Jensen"],
            "a_asset_count": 1,
            "b_asset_count": 4,
        }
        first = repo.put_name_proposal(
            "t-1", a="e-b", b="e-a", a_name="Jensenwan", b_name="Jensen Huang", **kwargs
        )
        assert first == "e-a~e-b"
        assert (
            repo.put_name_proposal(
                "t-1", a="e-a", b="e-b", a_name="Jensen Huang", b_name="Jensenwan", **kwargs
            )
            is None
        )
        row = repo.get_name_proposal("t-1", first)
        # Facts stay with their id after the sort.
        assert (row["a"], row["a_name"], row["b"], row["b_name"]) == (
            "e-a",
            "Jensen Huang",
            "e-b",
            "Jensenwan",
        )
        event = _opened(published)[0]
        assert event.proposal_kind == "name.variant"
        assert {s["entity_id"] for s in event.subjects} == {"e-a", "e-b"}
        assert event.score == pytest.approx(80.0)

    def test_erasure_closes_the_proposals_that_name_the_person(self, voice_registry, published):
        from infra.identity_proposals_repository import IdentityProposalsRepository
        from workers.erasure import handler as erasure

        repo = IdentityProposalsRepository()
        pair = repo.put_name_proposal(
            "t-1",
            a="e-a",
            b="e-b",
            name_similarity=0.7,
            structural_score=None,
            a_name="A",
            b_name="B",
            a_aliases=[],
            b_aliases=[],
            a_asset_count=0,
            b_asset_count=0,
        )
        assert erasure._close_person_proposals("t-1", "e-a") == 1
        assert repo.get_name_proposal("t-1", pair)["status"] == "subject_erased"
        assert [e.outcome for e in _closed(published)] == ["subject_erased"]
        assert erasure._close_person_proposals("t-1", "e-a") == 0


def test_every_proposal_prefix_is_an_identity_prefix():
    assert set(keys.IDENTITY_PROPOSAL_PREFIXES) <= set(keys.ALL_IDENTITY_PREFIXES)
