"""Evidence binding repository, against moto.

The properties under test are exactly the ones a single-sided test cannot see —
the pattern three earlier bugs all shared:

- **Forward and reverse are one transaction.** A forward row without its pointer
  is invisible to lookup; a pointer without its row binds nobody. Neither state
  may exist even transiently across a failure.
- **The reverse row is the uniqueness constraint.** "One pointer, one identity"
  must hold under a retry (converges), under a race (loser gets the conflict),
  and after a deactivation (pointer freed, rebindable).
- **Erasing person A must never unbind person B.** A pointer deactivated by A and
  since rebound to B is B's record; A's erasure deletes A's rows only.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

TABLE_NAME = "test-entities-table"
os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", TABLE_NAME)
os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", TABLE_NAME)

from infra import identity_repository as repo_module  # noqa: E402
from infra.identity_repository import (  # noqa: E402
    EvidenceConflictError,
    IdentityRepository,
)

from tests._support.activity import make_test_ctx  # noqa: E402
from tests._support.entity_tables import seed_core  # noqa: E402

TENANT = "tenant-1"
AUTH_REVIEW = {"review_id": "rev-1"}
AUTH_POLICY = {"policy_ref": "policy/unattended-1", "run_id": "run-9"}
BY_USER = {"type": "user", "id": "user-1"}

CELEB = {
    "modality": "celebrity",
    "evidence_key": "aws-rekognition/1abc",
    "pointer": {"provider": "aws-rekognition", "celebrity_id": "1abc"},
}


@pytest.fixture()
def repo(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName=TABLE_NAME,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        # The module caches its resource/client; reset so each test gets moto's.
        monkeypatch.setattr(repo_module, "_resource", None)
        monkeypatch.setattr(repo_module, "_dynamodb_client", None)
        yield IdentityRepository()


def _attach(repo, entity_id="e-1", *, authorized_by=AUTH_REVIEW, **overrides):
    seed_core(TABLE_NAME, TENANT, entity_id)
    kwargs = {**CELEB, "source_asset_id": "asset-1", **overrides}
    return repo.attach_evidence(
        TENANT,
        entity_id,
        attached_by=BY_USER,
        authorized_by=authorized_by,
        **kwargs,
        ctx=make_test_ctx(),
    )


class TestAttach:
    def test_writes_forward_and_reverse_together(self, repo):
        _attach(repo)
        rows = repo.list_evidence(TENANT, "e-1")
        assert [r["evidence_key"] for r in rows] == ["aws-rekognition/1abc"]
        holder = repo.get_evidence_holder(TENANT, "celebrity", "aws-rekognition/1abc")
        assert holder is not None and holder["entity_id"] == "e-1"

    def test_records_provenance(self, repo):
        row = _attach(repo, authorized_by=AUTH_POLICY)
        assert row["attached_by"] == BY_USER
        assert row["authorized_by"] == AUTH_POLICY
        assert row["status"] == "active"

    def test_refuses_a_binding_with_no_authorization(self, repo):
        with pytest.raises(ValueError, match="authorization"):
            _attach(repo, authorized_by={})

    def test_a_retry_converges_on_the_existing_row(self, repo):
        first = _attach(repo)
        second = _attach(repo, authorized_by=AUTH_POLICY)
        assert second["attached_at"] == first["attached_at"]
        # Convergence means the FIRST authorization stands — a retry must not
        # rewrite who authorized the binding.
        assert second["authorized_by"] == AUTH_REVIEW
        assert len(repo.list_evidence(TENANT, "e-1")) == 1

    def test_a_second_identity_claiming_the_pointer_is_a_conflict_naming_the_holder(self, repo):
        _attach(repo, "e-1")
        with pytest.raises(EvidenceConflictError) as excinfo:
            _attach(repo, "e-2")
        assert excinfo.value.holder_entity_id == "e-1"
        # And nothing was half-written for the loser.
        assert repo.list_evidence(TENANT, "e-2") == []

    def test_the_same_entity_may_hold_many_pointers(self, repo):
        _attach(repo)
        _attach(
            repo,
            modality="celebrity",
            evidence_key="aws-rekognition/2def",
            pointer={"provider": "aws-rekognition", "celebrity_id": "2def"},
        )
        assert len(repo.list_evidence(TENANT, "e-1")) == 2

    def test_modality_narrowing(self, repo):
        _attach(repo)
        _attach(
            repo,
            modality="voice",
            evidence_key="idx-1/vec-1",
            pointer={"vector_index_id": "idx-1", "vector_key": "vec-1"},
        )
        assert len(repo.list_evidence(TENANT, "e-1")) == 2
        voice_only = repo.list_evidence(TENANT, "e-1", modality="voice")
        assert [r["modality"] for r in voice_only] == ["voice"]


class TestDeactivate:
    def test_frees_the_pointer_and_keeps_the_record(self, repo):
        _attach(repo, "e-1")
        repo.deactivate_evidence(
            TENANT, "e-1", "celebrity", "aws-rekognition/1abc", ctx=make_test_ctx()
        )
        assert repo.get_evidence_holder(TENANT, "celebrity", "aws-rekognition/1abc") is None
        kept = repo.list_evidence(TENANT, "e-1", include_deactivated=True)
        assert [r["status"] for r in kept] == ["deactivated"]
        assert repo.list_evidence(TENANT, "e-1") == []

    def test_a_freed_pointer_is_rebindable(self, repo):
        _attach(repo, "e-1")
        repo.deactivate_evidence(
            TENANT, "e-1", "celebrity", "aws-rekognition/1abc", ctx=make_test_ctx()
        )
        row = _attach(repo, "e-2")
        assert row["entity_id"] == "e-2"
        holder = repo.get_evidence_holder(TENANT, "celebrity", "aws-rekognition/1abc")
        assert holder is not None and holder["entity_id"] == "e-2"


class TestDelete:
    def test_deletes_forward_and_reverse_and_reports_the_count(self, repo):
        _attach(repo, "e-1")
        _attach(
            repo,
            "e-1",
            modality="voice",
            evidence_key="idx-1/vec-1",
            pointer={"vector_index_id": "idx-1", "vector_key": "vec-1"},
        )
        assert repo.delete_evidence_rows(TENANT, "e-1") == 2
        assert repo.list_evidence(TENANT, "e-1", include_deactivated=True) == []
        assert repo.get_evidence_holder(TENANT, "celebrity", "aws-rekognition/1abc") is None
        assert repo.get_evidence_holder(TENANT, "voice", "idx-1/vec-1") is None

    def test_is_idempotent(self, repo):
        _attach(repo, "e-1")
        assert repo.delete_evidence_rows(TENANT, "e-1") == 1
        assert repo.delete_evidence_rows(TENANT, "e-1") == 0

    def test_erasing_a_must_never_unbind_b(self, repo):
        """A pointer A deactivated and B since claimed is B's record. A's erasure
        deletes A's deactivated row and leaves B's binding whole."""
        _attach(repo, "e-a")
        repo.deactivate_evidence(
            TENANT, "e-a", "celebrity", "aws-rekognition/1abc", ctx=make_test_ctx()
        )
        _attach(repo, "e-b")
        assert repo.delete_evidence_rows(TENANT, "e-a") == 1
        holder = repo.get_evidence_holder(TENANT, "celebrity", "aws-rekognition/1abc")
        assert holder is not None and holder["entity_id"] == "e-b"
        assert len(repo.list_evidence(TENANT, "e-b")) == 1
