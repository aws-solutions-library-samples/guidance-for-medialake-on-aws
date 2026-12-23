"""The tenant voice registry routes on moto DynamoDB and an in-memory index.

``resolve`` (mint, match across hours, the same-window safeguard, idempotent re-runs, the
speech floor), ``bind`` (bind, the card-wins split, voice-tag conflicts), the labels read
(persons only, merges followed, a deleted marker), human merge and split, and the four
authorization checks.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import api.handler  # noqa: F401 — triggers route registration
import pytest

from shared_utilities.exceptions import ForbiddenError
from tests._support.activity import make_test_ctx
from tests._support.entity_tables import CONTROL_TABLE_NAME, DATA_TABLE_NAME, seed_core

TENANT = "tenant-1"
A1 = "a" * 16
A2 = "b" * 16


def _vec(*head: float) -> list[float]:
    return [*head, *([0.0] * (256 - len(head)))]


VOICE_X, VOICE_Y = _vec(1.0, 0.0), _vec(0.0, 1.0)


@pytest.fixture()
def routes(voice_registry, monkeypatch):
    from routes import voices

    repo, index = voice_registry
    monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
    monkeypatch.setattr(voices, "activity_context", lambda _ctx: make_test_ctx())
    monkeypatch.setattr(voices, "_sleep", lambda _s: None)
    voices._identity.put_voice_settings(
        TENANT, voiceprints="persistent", retention_days=None, updated_by="u-1"
    )
    return voices, repo, index


def _ctx(principal: str = "service", allowed: bool = True):
    ctx = MagicMock(tenant_id=TENANT, user_id="svc", principal_type=principal)
    ctx.has_permission.side_effect = lambda _p: allowed
    return ctx


def _speaker(h, windows, *, vector=None, sentences=5, seconds=20.0, identity=None):
    entry = {"hourSpeakerId": h, "windows": windows, "resolve": vector is not None}
    if vector is not None:
        entry.update(centroid=vector, sentences=sentences, speechSeconds=seconds)
    if identity:
        entry["identity"] = identity
    return entry


def _resolve(voices, hour, assignment, speakers, merges=()):
    from models import VoiceResolveRequest

    req = VoiceResolveRequest.model_validate(
        {
            "hourAssetId": hour,
            "sourceAssetId": "src-1",
            "assignmentId": assignment,
            "authorization": {"policyRef": "live-hour-interviews", "runId": "run-1"},
            "speakers": speakers,
            "merges": list(merges),
        }
    )
    return voices.resolve(_ctx(), req)


def _by(response):
    return {s.hour_speaker_id: s for s in response.speakers}


class TestResolve:
    def test_a_new_voice_mints_and_the_same_voice_in_a_later_hour_matches(self, routes):
        voices, _repo, index = routes
        first = _by(_resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)]))
        assert first["H1"].status == "minted" and first["H1"].global_speaker_id == "vs_1"
        assert f"{TENANT}#vs_1" in index.vectors

        later = _by(_resolve(voices, "hour-2", A2, [_speaker("H3", [2], vector=VOICE_X)]))
        assert later["H3"].status == "matched" and later["H3"].global_speaker_id == "vs_1"
        assert later["H3"].number == 1

    def test_a_rerun_is_kept_not_minted_twice(self, routes):
        voices, _repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        again = _by(_resolve(voices, "hour-1", A1, [_speaker("H1", [1, 2], vector=VOICE_X)]))
        assert again["H1"].status == "kept" and again["H1"].global_speaker_id == "vs_1"

    def test_a_drifted_voice_is_deferred_with_a_proposal(self, routes):
        voices, repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        again = _by(_resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_Y)]))
        assert again["H1"].status == "deferred" and again["H1"].reason == "centroid_drift"
        assert [p["kind"] for p in repo.list_proposals(TENANT)] == ["same_voice"]

    def test_too_little_speech_is_deferred(self, routes):
        voices, _repo, _index = routes
        out = _by(_resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X, seconds=2)]))
        assert out["H1"].status == "deferred" and out["H1"].reason == "too_little_speech"

    def test_two_speakers_heard_in_one_window_never_share_a_cluster(self, routes):
        voices, repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        # A later run: H2 has the same voice as H1 but they share window 1.
        out = _by(
            _resolve(
                voices,
                "hour-1",
                A1,
                [_speaker("H1", [1]), _speaker("H2", [1, 2], vector=VOICE_X)],
            )
        )
        assert out["H2"].status == "minted" and out["H2"].global_speaker_id != "vs_1"
        assert repo.blocked(TENANT, "vs_1", out["H2"].global_speaker_id) == "cooccurred"

    def test_an_earlier_assignments_speaker_still_counts_for_the_window(self, routes):
        voices, _repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [3], vector=VOICE_X)])
        out = _by(_resolve(voices, "hour-1", A2, [_speaker("H1", [3], vector=VOICE_X)]))
        assert out["H1"].status == "minted" and out["H1"].global_speaker_id == "vs_2"

    def test_a_card_name_that_differs_never_matches(self, routes):
        voices, _repo, _index = routes
        ann = {"name": "Ann", "nameSource": "own_turn"}
        bob = {"name": "Bob", "nameSource": "own_turn"}
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X, identity=ann)])
        out = _by(
            _resolve(voices, "hour-2", A2, [_speaker("H1", [1], vector=VOICE_X, identity=bob)])
        )
        assert out["H1"].status == "minted" and out["H1"].global_speaker_id == "vs_2"

    def test_a_spoken_name_is_refused_by_the_schema(self):
        from pydantic import ValidationError

        from models import VoiceResolveSpeaker

        with pytest.raises(ValidationError):
            VoiceResolveSpeaker.model_validate(
                _speaker(
                    "H1", [1], vector=VOICE_X, identity={"name": "Sam", "nameSource": "transcript"}
                )
            )

    def test_the_mint_budget_defers_the_rest(self, routes, monkeypatch):
        voices, _repo, _index = routes
        monkeypatch.setattr(voices, "MAX_MINTS_PER_CALL", 1)
        out = _by(
            _resolve(
                voices,
                "hour-1",
                A1,
                [_speaker("H1", [1], vector=VOICE_X, sentences=9),
                 _speaker("H2", [1], vector=VOICE_Y, sentences=4)],
            )
        )  # fmt: skip
        assert out["H1"].status == "minted"
        assert out["H2"].status == "deferred" and out["H2"].reason == "mint_budget"

    def test_a_fresh_mint_goes_to_one_of_two_speakers_heard_together(self, routes, monkeypatch):
        voices, repo, _index = routes
        real = voices._acquire_lease
        state = {"elsewhere": False}

        def acquire(tenant, owner):
            # Another source mints the same new voice between the read and the lease.
            if not state["elsewhere"]:
                state["elsewhere"] = True
                _resolve(voices, "hour-9", A2, [_speaker("H1", [7], vector=VOICE_X)])
            return real(tenant, owner)

        monkeypatch.setattr(voices, "_acquire_lease", acquire)
        out = _by(
            _resolve(
                voices,
                "hour-1",
                A1,
                [_speaker("H1", [1], vector=VOICE_X, sentences=9),
                 _speaker("H2", [1], vector=VOICE_X, sentences=4)],
            )
        )  # fmt: skip
        first, second = out["H1"].global_speaker_id, out["H2"].global_speaker_id
        assert first == "vs_1" and out["H1"].status == "matched"
        assert second and second != first
        assert repo.blocked(TENANT, first, second) == "cooccurred"

    def test_a_joining_speakers_card_name_is_folded_into_the_cluster(self, routes):
        voices, repo, _index = routes
        ann = {"name": "Ann", "nameSource": "own_turn"}
        bob = {"name": "Bob", "nameSource": "own_turn"}
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        joined = _by(
            _resolve(voices, "hour-2", A2, [_speaker("H1", [1], vector=VOICE_X, identity=ann)])
        )
        assert joined["H1"].status == "matched"
        assert repo.get_cluster(TENANT, "vs_1")["evidence_names"] == ["Ann"]
        later = _by(
            _resolve(voices, "hour-3", A1, [_speaker("H1", [1], vector=VOICE_X, identity=bob)])
        )
        assert later["H1"].status == "minted" and later["H1"].global_speaker_id == "vs_2"

    def test_a_kept_speakers_card_name_is_folded_into_the_cluster(self, routes):
        voices, repo, _index = routes
        ann = {"name": "Ann", "nameSource": "own_turn"}
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        again = _by(
            _resolve(voices, "hour-1", A1, [_speaker("H1", [1, 2], vector=VOICE_X, identity=ann)])
        )
        assert again["H1"].status == "kept"
        assert repo.get_cluster(TENANT, "vs_1")["evidence_names"] == ["Ann"]

    def test_a_kept_speaker_whose_card_names_someone_else_is_deferred(self, routes):
        voices, repo, _index = routes
        ann = {"name": "Ann", "nameSource": "own_turn"}
        bob = {"name": "Bob", "nameSource": "own_turn"}
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X, identity=ann)])
        again = _by(
            _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X, identity=bob)])
        )
        assert again["H1"].status == "deferred" and again["H1"].reason == "name_conflict"
        assert [p["kind"] for p in repo.list_proposals(TENANT)] == ["name_conflict"]
        assert repo.get_cluster(TENANT, "vs_1")["evidence_names"] == ["Ann"]


class TestAuthorization:
    def test_only_a_service_principal(self, routes):
        voices, _repo, _index = routes
        auth = MagicMock(policy_ref="live-hour-interviews", run_id="run-1")
        with pytest.raises(ForbiddenError):
            voices._require_registry_caller(_ctx(principal="user"), auth)

    def test_a_policy_ref_and_run_id_are_required(self, routes):
        voices, _repo, _index = routes
        with pytest.raises(ForbiddenError):
            voices._require_registry_caller(_ctx(), MagicMock(policy_ref=None, run_id="r"))

    def test_the_capability_is_required(self, routes):
        voices, _repo, _index = routes
        auth = MagicMock(policy_ref="live-hour-interviews", run_id="run-1")
        with pytest.raises(ForbiddenError):
            voices._require_registry_caller(_ctx(allowed=False), auth)

    def test_the_switch_must_be_persistent(self, routes):
        voices, _repo, _index = routes
        voices._identity.put_voice_settings(
            TENANT, voiceprints="hour_only", retention_days=None, updated_by="u-1"
        )
        auth = MagicMock(policy_ref="live-hour-interviews", run_id="run-1")
        with pytest.raises(voices.VoiceprintsNotPersistentError):
            voices._require_registry_caller(_ctx(), auth)

    def test_the_flag_off_narrows_persistent(self, routes, monkeypatch):
        voices, _repo, _index = routes
        monkeypatch.delenv("VOICES_ENROLLMENT_ENABLED")
        auth = MagicMock(policy_ref="live-hour-interviews", run_id="run-1")
        with pytest.raises(voices.VoiceprintsNotPersistentError):
            voices._require_registry_caller(_ctx(), auth)


def _bind(voices, hour, assignment, bindings=(), conflicts=()):
    from models import VoiceBindRequest

    req = VoiceBindRequest.model_validate(
        {
            "hourAssetId": hour,
            "assignmentId": assignment,
            "authorization": {"policyRef": "live-hour-interviews", "runId": "run-1"},
            "bindings": list(bindings),
            "conflicts": list(conflicts),
        }
    )
    return voices.bind(_ctx(), req)


class TestBindAndLabels:
    def _people(self):
        seed_core(DATA_TABLE_NAME, TENANT, "p-ann", name="Ann", entity_type_id="person")
        seed_core(DATA_TABLE_NAME, TENANT, "p-bob", name="Bob", entity_type_id="person")

    def test_a_card_binds_the_cluster_and_earlier_hours_show_the_name(self, routes):
        voices, _repo, _index = routes
        self._people()
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _resolve(voices, "hour-2", A2, [_speaker("H2", [4], vector=VOICE_X)])
        out = _bind(
            voices, "hour-2", A2, [{"hourSpeakerId": "H2", "personId": "p-ann", "via": "card"}]
        )
        assert out.bound and out.bound[0]["globalSpeakerId"] == "vs_1"
        earlier = voices.labels(TENANT, "hour-1", [])
        assert earlier.speakers[f"{A1}/H1"].person_id == "p-ann"
        assert earlier.speakers[f"{A1}/H1"].person_name == "Ann"
        assert earlier.voice_matching is True

    def test_a_card_naming_someone_else_splits_the_hour_speaker_off(self, routes):
        voices, repo, _index = routes
        self._people()
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _resolve(voices, "hour-2", A2, [_speaker("H2", [4], vector=VOICE_X)])
        _bind(voices, "hour-1", A1, [{"hourSpeakerId": "H1", "personId": "p-ann", "via": "card"}])
        out = _bind(
            voices, "hour-2", A2, [{"hourSpeakerId": "H2", "personId": "p-bob", "via": "card"}]
        )
        assert out.split and out.split[0]["from"] == "vs_1"
        target = out.split[0]["globalSpeakerId"]
        assert repo.get_cluster(TENANT, target)["person_id"] == "p-bob"
        assert repo.blocked(TENANT, "vs_1", target) == "not_same"
        assert "bind_conflict" in {p["kind"] for p in repo.list_proposals(TENANT)}

    def test_a_voice_tag_conflict_is_one_proposal_per_hour_speaker(self, routes):
        voices, repo, _index = routes
        conflict = {"hourSpeakerId": "H1", "clusterPersonId": "p-ann", "tagPersonId": "p-bob"}
        _bind(voices, "hour-1", A1, conflicts=[conflict])
        _bind(voices, "hour-1", A1, conflicts=[conflict])
        assert [p["kind"] for p in repo.list_proposals(TENANT)] == ["voice_tag_conflict"]

    def test_the_labels_read_answers_persons_without_registry_rows(self, routes):
        voices, _repo, _index = routes
        self._people()
        out = voices.labels(TENANT, "hour-9", ["p-ann", "p-gone"])
        assert out.speakers == {}
        assert out.persons["p-ann"].status == "active" and out.persons["p-ann"].name == "Ann"
        assert out.persons["p-gone"].status == "erased"

    def test_the_labels_read_says_how_the_cluster_was_bound(self, routes):
        voices, _repo, _index = routes
        self._people()
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _bind(voices, "hour-1", A1, [{"hourSpeakerId": "H1", "personId": "p-ann", "via": "card"}])
        out = voices.labels(TENANT, "hour-1", [])
        assert out.speakers[f"{A1}/H1"].person_id == "p-ann"
        assert out.speakers[f"{A1}/H1"].bound_via == "card"

    def test_the_labels_read_follows_a_merge(self, routes):
        voices, repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _resolve(voices, "hour-2", A2, [_speaker("H1", [1], vector=_vec(0.6, 0.8))])
        voices.ops.merge_clusters(repo, TENANT, "vs_1", "vs_2")
        out = voices.labels(TENANT, "hour-2", [])
        assert out.speakers[f"{A2}/H1"].global_speaker_id == "vs_1"
        assert repo.get_cluster(TENANT, "vs_2")["status"] == "merged"

    def test_a_deleted_cluster_answers_deleted(self, routes):
        from infra import voice_lifecycle

        voices, _repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        voice_lifecycle.delete_cluster(TENANT, "vs_1", keep_markers=True)
        out = voices.labels(TENANT, "hour-1", [])
        assert out.speakers[f"{A1}/H1"].status == "deleted"
        assert out.speakers[f"{A1}/H1"].person_id is None


class TestPersonVoices:
    """``GET /entities/{id}/voices``: the clusters bound to a person and where each was heard."""

    def _people(self):
        seed_core(DATA_TABLE_NAME, TENANT, "p-ann", name="Ann", entity_type_id="person")
        seed_core(DATA_TABLE_NAME, TENANT, "p-bob", name="Bob", entity_type_id="person")

    def test_a_bound_cluster_lists_every_hour_it_was_heard_in(self, routes):
        voices, _repo, _index = routes
        self._people()
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _resolve(voices, "hour-2", A2, [_speaker("H2", [4], vector=VOICE_X)])
        _bind(voices, "hour-2", A2, [{"hourSpeakerId": "H2", "personId": "p-ann", "via": "card"}])

        [cluster] = voices.person_voices(TENANT, "p-ann")
        assert cluster.global_speaker_id == "vs_1" and cluster.number == 1
        assert cluster.bound_via == "card" and cluster.bound_at
        assert cluster.sample_count == 2 and cluster.appearance_count == 2
        heard = {(a.hour_asset_id, a.assignment_id, a.hour_speaker_id) for a in cluster.appearances}
        assert heard == {("hour-1", A1, "H1"), ("hour-2", A2, "H2")}
        assert all(a.source_asset_id == "src-1" and a.sample_stored for a in cluster.appearances)
        assert voices.person_voices(TENANT, "p-bob") == []

    def test_an_unbound_or_deleted_cluster_is_not_listed(self, routes):
        from infra import voice_lifecycle

        voices, repo, _index = routes
        self._people()
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _bind(voices, "hour-1", A1, [{"hourSpeakerId": "H1", "personId": "p-ann", "via": "card"}])
        voices.ops.bind_cluster(repo, TENANT, "vs_1", None, via="confirmed")
        assert voices.person_voices(TENANT, "p-ann") == []

        voices.ops.bind_cluster(repo, TENANT, "vs_1", "p-ann", via="confirmed")
        assert [c.bound_via for c in voices.person_voices(TENANT, "p-ann")] == ["confirmed"]
        voice_lifecycle.delete_person_clusters(TENANT, "p-ann")
        assert voices.person_voices(TENANT, "p-ann") == []

    def test_a_merged_cluster_is_listed_as_its_survivor(self, routes):
        voices, repo, _index = routes
        self._people()
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _resolve(voices, "hour-2", A2, [_speaker("H1", [1], vector=_vec(0.6, 0.8))])
        voices.ops.bind_cluster(repo, TENANT, "vs_2", "p-ann", via="confirmed")
        voices.ops.merge_clusters(repo, TENANT, "vs_1", "vs_2")

        [cluster] = voices.person_voices(TENANT, "p-ann")
        assert cluster.global_speaker_id == "vs_1"
        assert {a.hour_asset_id for a in cluster.appearances} == {"hour-1", "hour-2"}


class TestReview:
    def test_a_human_merge_of_two_voices_heard_together_is_refused(self, routes):
        voices, _repo, _index = routes
        _resolve(
            voices,
            "hour-1",
            A1,
            [_speaker("H1", [1], vector=VOICE_X), _speaker("H2", [1], vector=VOICE_Y)],
        )
        with pytest.raises(voices.VoiceMergeConflictError) as exc:
            voices._human_merge(_ctx(principal="user"), "vs_1", "vs_2")
        assert exc.value.error_code == "VOICE_COOCCURRED"

    def test_split_moves_members_and_keeps_the_two_apart(self, routes):
        voices, repo, _index = routes
        _resolve(voices, "hour-1", A1, [_speaker("H1", [1], vector=VOICE_X)])
        _resolve(voices, "hour-2", A2, [_speaker("H1", [1], vector=VOICE_X)])
        target = voices.ops.split_members(
            repo, TENANT, "vs_1", [("hour-2", A2, "H1")], decided_by="u-1", reason="split"
        )
        assert repo.get_hour_row(TENANT, "hour-2", A2, "H1")["cluster_id"] == target
        assert repo.blocked(TENANT, "vs_1", target) == "not_same"
        with pytest.raises(ValueError):
            voices.ops.split_members(
                repo, TENANT, "vs_1", [("hour-1", A1, "H1")], decided_by="u-1", reason="split"
            )

    def test_a_split_carries_the_moved_speakers_window_partners(self, routes):
        voices, repo, _index = routes
        _resolve(
            voices,
            "hour-1",
            A1,
            [_speaker("H1", [1], vector=VOICE_X), _speaker("H2", [1], vector=VOICE_Y)],
        )
        _resolve(voices, "hour-2", A2, [_speaker("H1", [1], vector=VOICE_X)])
        target = voices.ops.split_members(
            repo, TENANT, "vs_1", [("hour-1", A1, "H1")], decided_by="u-1", reason="split"
        )
        assert repo.blocked(TENANT, target, "vs_2") == "cooccurred"

    def test_a_refused_in_hour_merge_carries_the_moved_speakers_window_partners(self, routes):
        voices, repo, _index = routes
        voice_z = _vec(0.0, 0.0, 1.0)
        _resolve(
            voices,
            "hour-1",
            A1,
            [_speaker("H1", [1], vector=VOICE_X), _speaker("H2", [2], vector=VOICE_Y),
             _speaker("H3", [2], vector=voice_z)],
        )  # fmt: skip
        repo.put_notsame(TENANT, "vs_1", "vs_2", decided_by="u-1", reason="test")
        out = _resolve(
            voices,
            "hour-1",
            A1,
            [_speaker("H1", [1]), _speaker("H2", [2]), _speaker("H3", [2])],
            merges=[{"from": "H2", "into": "H1"}],
        )
        assert out.refused and out.refused[0]["reason"] == "VOICE_NOT_SAME"
        assert repo.get_hour_row(TENANT, "hour-1", A1, "H2")["cluster_id"] == "vs_1"
        assert repo.blocked(TENANT, "vs_1", "vs_3") == "cooccurred"


def test_the_control_table_is_the_registry_home(voice_registry):
    repo, _index = voice_registry
    from infra import voice_registry_repository

    assert voice_registry_repository._control().name == CONTROL_TABLE_NAME
    assert repo.hour_rows(TENANT, "hour-1") == []
