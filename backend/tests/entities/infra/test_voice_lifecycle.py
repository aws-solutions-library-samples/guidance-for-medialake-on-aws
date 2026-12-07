"""The stored-voiceprint lifecycle: vectors first, rows second.

A fake identity repository and a fake S3 Vectors client record the order of calls, so
each test can assert the one property every path shares: a vector is deleted before
the row that names it, because a vector whose row is gone is invisible to every later
deletion.

"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from infra import voice_lifecycle, voice_vectors


class FakeS3Vectors:
    def __init__(self, journal: list[tuple], vectors: list[dict[str, Any]] | None = None) -> None:
        self.journal = journal
        self.vectors = vectors or []

    def delete_vectors(self, *, vectorBucketName: str, indexName: str, keys: list[str]) -> dict:  # noqa: N803
        self.journal.append(("delete_vectors", indexName, tuple(keys)))
        return {}

    def list_vectors(self, **kwargs: Any) -> dict:
        assert kwargs["returnMetadata"] is True
        return {"vectors": self.vectors}


def _row(entity_id: str, n: int, *, status: str = "active", attached_at: str | None = None) -> dict:
    return {
        "entity_id": entity_id,
        "modality": "voice",
        "status": status,
        "evidence_key": f"vec-s3-0010/hour-1%23seg:H2:{n}",
        "pointer": {"vector_index_id": "vec-s3-0010", "vector_key": f"hour-1#seg:H2:{n}"},
        "attached_at": attached_at or f"2026-11-{n + 1:02d}T00:00:00+00:00",
    }


class FakeIdentity:
    def __init__(self, journal: list[tuple], rows: list[dict[str, Any]]) -> None:
        self.journal = journal
        self.rows = rows

    def list_evidence(self, tenant_id, entity_id, *, modality=None, include_deactivated=False):
        out = [r for r in self.rows if r["entity_id"] == entity_id and r["modality"] == modality]
        return out if include_deactivated else [r for r in out if r["status"] == "active"]

    def list_tenant_evidence(self, tenant_id, modality):
        return [r for r in self.rows if r["modality"] == modality]

    def deactivate_evidence(self, tenant_id, entity_id, modality, evidence_key, *, ctx):
        self.journal.append(("deactivate", entity_id, evidence_key))
        for r in self.rows:
            if r["entity_id"] == entity_id and r["evidence_key"] == evidence_key:
                r["status"] = "deactivated"

    def delete_evidence_row(self, tenant_id, row):
        self.journal.append(("delete_row", row["entity_id"], row["evidence_key"]))
        self.rows.remove(row)

    def repoint_evidence(self, tenant_id, row, *, survivor_id):
        self.journal.append(("repoint", row["entity_id"], survivor_id))
        row["entity_id"] = survivor_id


@pytest.fixture
def journal(monkeypatch) -> list[tuple]:
    entries: list[tuple] = []
    monkeypatch.setenv("S3_VECTOR_BUCKET_NAME", "bucket-1")
    return entries


def _client(monkeypatch, journal, vectors=None) -> FakeS3Vectors:
    client = FakeS3Vectors(journal, vectors)
    monkeypatch.setattr(voice_vectors, "_client", client)
    return client


def _first(journal: list[tuple], kind: str) -> int:
    return next(i for i, entry in enumerate(journal) if entry[0] == kind)


class TestDetach:
    def test_remove_voice_data_deletes_vectors_then_deactivates(self, monkeypatch, journal):
        _client(monkeypatch, journal)
        identity = FakeIdentity(journal, [_row("p-1", 0), _row("p-1", 1)])

        assert voice_lifecycle.detach_all(identity, "t-1", "p-1") == 2

        assert journal[0] == (
            "delete_vectors",
            "vec-s3-0010",
            ("hour-1#seg:H2:0", "hour-1#seg:H2:1"),
        )
        assert [e[0] for e in journal[1:]] == ["deactivate", "deactivate"]
        assert all(r["status"] == "deactivated" for r in identity.rows)

    def test_the_cap_detaches_only_the_oldest_beyond_twenty(self, monkeypatch, journal):
        _client(monkeypatch, journal)
        rows = [_row("p-1", n) for n in range(22)]
        identity = FakeIdentity(journal, rows)

        assert voice_lifecycle.enforce_cap(identity, "t-1", "p-1") == 2
        assert journal[0][2] == ("hour-1#seg:H2:0", "hour-1#seg:H2:1")


class TestMergeAndDelete:
    def test_merge_moves_the_bindings_and_reapplies_the_cap(self, monkeypatch, journal):
        _client(monkeypatch, journal)
        rows = [_row("p-loser", n) for n in range(3)] + [_row("p-win", n + 10) for n in range(19)]
        identity = FakeIdentity(journal, rows)

        moved = voice_lifecycle.repoint_on_merge(identity, "t-1", "p-loser", "p-win")

        assert moved == {"voice_repointed": 3, "voice_capped": 2, "voice_clusters_rebound": 0}
        assert not [r for r in identity.rows if r["entity_id"] == "p-loser"]

    def test_entity_delete_deletes_vectors_before_rows(self, monkeypatch, journal):
        _client(monkeypatch, journal)
        identity = FakeIdentity(
            journal, [_row("p-1", 0), _row("p-1", 1, status="deactivated"), _row("p-2", 5)]
        )

        counts = voice_lifecycle.erase_entity(identity, "t-1", "p-1")

        assert counts == {
            "voice_vectors_deleted": 2,
            "voice_rows_deleted": 2,
            "voice_clusters_deleted": 0,
        }
        assert _first(journal, "delete_vectors") < _first(journal, "delete_row")
        assert [r["entity_id"] for r in identity.rows] == ["p-2"]


class TestTenantPurge:
    def test_rows_then_a_walk_for_unbound_vectors_of_the_tenant(self, monkeypatch, journal):
        _client(
            monkeypatch,
            journal,
            vectors=[
                {"key": "hour-9#seg:H1:0", "metadata": {"tenant_id": "t-1"}},
                {"key": "other#seg:H1:0", "metadata": {"tenant_id": "t-2"}},
            ],
        )
        identity = FakeIdentity(journal, [_row("p-1", 0), _row("p-2", 1)])

        counts = voice_lifecycle.purge_tenant(identity, "t-1")

        assert counts["voice_rows_deleted"] == 2
        assert counts["voice_vectors_unbound_deleted"] == 1
        walked = [e for e in journal if e[0] == "delete_vectors"][-1]
        assert walked[2] == ("hour-9#seg:H1:0",), "only this tenant's vector is deleted"
        assert identity.rows == []


class TestRetention:
    def test_only_bindings_past_the_retention_are_detached(self, monkeypatch, journal):
        _client(monkeypatch, journal)
        identity = FakeIdentity(
            journal,
            [
                _row("p-1", 0, attached_at="2026-09-01T00:00:00+00:00"),
                _row("p-1", 1, attached_at="2026-11-28T00:00:00+00:00"),
            ],
        )
        detached = voice_lifecycle.sweep_retention(
            identity, "t-1", retention_days=30, now=datetime(2026, 11, 30, tzinfo=UTC)
        )
        assert detached == 1
        assert journal[0][2] == ("hour-1#seg:H2:0",)


class TestTheSpeakerIndexOnly:
    @pytest.mark.parametrize(
        "alias", ["vec-s3-0010", "audio-speaker-segment", "vidx-audio-speaker-segment"]
    )
    def test_the_speaker_index_and_its_names_are_accepted(self, alias):
        assert voice_vectors.physical_index(alias) == "vec-s3-0010"

    def test_any_other_index_is_refused(self):
        with pytest.raises(voice_vectors.VoiceVectorError):
            voice_vectors.physical_index("vec-s3-0001")


# ---------------------------------------------------------------- the voice registry


def _mint(repo, cluster, hour, speaker, *, source="src-1", person=None):
    from infra import voice_registry_ops as ops

    vector = [1.0, *([0.0] * 255)]
    assert repo.mint(
        "t-1",
        cluster_id=cluster,
        number=int(cluster[3:]),
        hour_id=hour,
        assignment_id="a" * 16,
        speaker=speaker,
        centroid=vector,
        sentences=5,
        speech_ms=20_000,
        windows=[1],
        source_asset_id=source,
        evidence_names=[],
    )
    repo.add_active("t-1", 1)
    ops.refresh_cluster(repo, "t-1", cluster)
    if person:
        ops.bind_cluster(repo, "t-1", cluster, person, via="card")


class TestRegistryLifecycle:
    def test_remove_voice_data_deletes_the_persons_clusters_and_keeps_markers(
        self, monkeypatch, journal, voice_registry
    ):
        repo, index = voice_registry
        _client(monkeypatch, journal)
        _mint(repo, "vs_1", "hour-1", "H1", person="p-1")
        _mint(repo, "vs_2", "hour-1", "H2")
        identity = FakeIdentity(journal, [])

        voice_lifecycle.detach_all(identity, "t-1", "p-1")

        assert repo.get_cluster("t-1", "vs_1")["status"] == "deleted"
        assert "person_id" not in repo.get_cluster("t-1", "vs_1")
        assert repo.contributions("t-1", "vs_1") == [] and repo.members("t-1", "vs_1") == []
        assert repo.person_clusters("t-1", "p-1") == []
        marker = repo.get_hour_row("t-1", "hour-1", "a" * 16, "H1")
        assert marker["status"] == "deleted" and "windows" not in marker
        assert {p["hour_speaker_id"] for p in repo.asset_pointers("t-1", "src-1")} == {"H2"}
        assert "t-1#vs_1" not in index.vectors and "t-1#vs_2" in index.vectors

    def test_a_person_merge_rebinds_the_losers_clusters(self, monkeypatch, journal, voice_registry):
        repo, _index = voice_registry
        _client(monkeypatch, journal)
        _mint(repo, "vs_1", "hour-1", "H1", person="p-loser")
        _mint(repo, "vs_2", "hour-2", "H1", person="p-win")

        moved = voice_lifecycle.repoint_on_merge(
            FakeIdentity(journal, []), "t-1", "p-loser", "p-win"
        )

        assert moved["voice_clusters_rebound"] == 1
        assert repo.get_cluster("t-1", "vs_1")["person_id"] == "p-win"
        assert sorted(repo.person_clusters("t-1", "p-win")) == ["vs_1", "vs_2"]
        assert [p["kind"] for p in repo.list_proposals("t-1")] == ["same_voice"]

    def test_the_tenant_purge_keeps_the_switch_row(self, monkeypatch, journal, voice_registry):
        from infra.identity_repository import IdentityRepository

        repo, index = voice_registry
        _client(monkeypatch, journal)
        IdentityRepository().put_voice_settings(
            "t-1", voiceprints="off", retention_days=None, updated_by="u"
        )
        _mint(repo, "vs_1", "hour-1", "H1", person="p-1")

        counts = voice_lifecycle.purge_tenant(FakeIdentity(journal, []), "t-1")

        assert counts["voice_registry_rows_deleted"] > 0
        assert counts["voice_cluster_vectors_deleted"] == 1 and index.vectors == {}
        assert repo.get_cluster("t-1", "vs_1") is None
        assert IdentityRepository().get_voice_settings("t-1")["voiceprints"] == "off"

    def test_an_asset_purge_drops_its_speakers_and_an_emptied_cluster(self, voice_registry):
        repo, index = voice_registry
        _mint(repo, "vs_1", "hour-1", "H1")
        _mint(repo, "vs_2", "hour-1", "H2")
        from infra import voice_registry_ops as ops

        # vs_2 also holds a speaker of another hour, so it survives with one member.
        assert repo.join(
            "t-1", cluster_id="vs_2", hour_id="hour-2", assignment_id="b" * 16, speaker="H1",
            centroid=[1.0, *([0.0] * 255)], sentences=4, speech_ms=9000, windows=[2],
            source_asset_id="src-2",
        )  # fmt: skip
        ops.refresh_cluster(repo, "t-1", "vs_2", new_member=True)

        counts = voice_lifecycle.purge_asset("t-1", "hour-1")

        assert counts == {
            "voice_hour_speakers_purged": 2,
            "voice_clusters_updated": 1,
            "voice_clusters_deleted": 1,
        }
        assert repo.get_cluster("t-1", "vs_1")["status"] == "deleted"
        assert [m["hour_asset_id"] for m in repo.members("t-1", "vs_2")] == ["hour-2"]
        assert repo.hour_rows("t-1", "hour-1") == []
        assert repo.asset_pointers("t-1", "src-1") == []
        assert "t-1#vs_2" in index.vectors

    def test_retention_deletes_unbound_clusters_not_heard_for_the_window(self, voice_registry):
        repo, _index = voice_registry
        _mint(repo, "vs_1", "hour-1", "H1")
        _mint(repo, "vs_2", "hour-1", "H2", person="p-1")
        later = datetime.now(UTC).replace(year=datetime.now(UTC).year + 1)

        counts = voice_lifecycle.sweep_registry("t-1", unbound_days=30, bound_days=None, now=later)

        assert counts["unbound_deleted"] == 1 and counts["bound_deleted"] == 0
        assert repo.get_cluster("t-1", "vs_1")["status"] == "deleted"
        assert repo.get_cluster("t-1", "vs_2")["status"] == "active"
        assert repo.get_hour_row("t-1", "hour-1", "a" * 16, "H1") is None

    def test_retention_of_bound_clusters_keeps_markers(self, voice_registry):
        repo, _index = voice_registry
        _mint(repo, "vs_2", "hour-1", "H2", person="p-1")
        later = datetime.now(UTC).replace(year=datetime.now(UTC).year + 1)

        counts = voice_lifecycle.sweep_registry("t-1", unbound_days=None, bound_days=30, now=later)

        assert counts["bound_deleted"] == 1
        assert repo.get_hour_row("t-1", "hour-1", "a" * 16, "H2")["status"] == "deleted"

    def test_an_interrupted_merge_is_finished_by_the_sweep(self, voice_registry):
        repo, _index = voice_registry
        _mint(repo, "vs_1", "hour-1", "H1")
        _mint(repo, "vs_2", "hour-2", "H1")

        def merging(row):
            row.update(status="merging", merging_into="vs_1")
            return row

        repo.update_cluster("t-1", "vs_2", merging)
        counts = voice_lifecycle.sweep_registry("t-1", unbound_days=None, bound_days=None,
                                                now=datetime.now(UTC))  # fmt: skip
        assert counts["merges_finished"] == 1
        assert repo.get_cluster("t-1", "vs_2")["merged_into"] == "vs_1"
        assert len(repo.members("t-1", "vs_1")) == 2


def test_the_registry_purge_list_never_names_the_switch_row():
    from infra import identity_keys

    assert identity_keys.VOICESETTINGS not in identity_keys.VOICE_REGISTRY_PREFIXES
    assert set(identity_keys.VOICE_REGISTRY_PREFIXES) <= set(identity_keys.ALL_IDENTITY_PREFIXES)
