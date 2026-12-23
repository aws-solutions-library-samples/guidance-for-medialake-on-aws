"""Face transactions that merely LOST contention are re-sent, not surfaced.

Every attachment into a face index also bumps that index's ``face_count`` row, so the
row is shared by every concurrent attach into the index. A person-identity run fans
face-resolve out over parallel chunks and concurrent runs multiply that, so DynamoDB
regularly cancels one of two simultaneous transactions with ``TransactionConflict``.
The loser wrote nothing — but it surfaced as a 409 after ``IndexFaces`` had already
stored the vector, leaving an orphan vector and an identity with no face (observed on
a test deployment when two runs of one asset overlapped: one chunk failed this way until its retry).

A cancellation where a CONDITION failed is a real answer and keeps its meaning: a
repeat attachment converges on the stored row, a home-index mismatch is refused.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from tests._support.activity import make_test_ctx


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def _cancelled(*codes: str) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
            "CancellationReasons": [{"Code": code} for code in codes],
        },
        "TransactWriteItems",
    )


CONFLICT = ("None", "None", "TransactionConflict")


@pytest.fixture
def wired():
    from infra import entity_writes
    from infra import identity_repository as repo

    table = MagicMock()
    table.name = "test-entities-table"
    client = MagicMock()
    slept: list[float] = []
    with (
        patch.object(repo, "_table", return_value=table),
        patch.object(repo, "_client", return_value=client),
        patch.object(entity_writes, "_sleep", slept.append),
        patch.object(
            repo.IdentityRepository,
            "get_face_profile",
            return_value={"collection_id": "mlake-dev-t-t1-abc"},
        ),
    ):
        yield repo, client, table, slept


def _attach(repo):
    return repo.IdentityRepository().attach_face(
        "t-1",
        "e-1",
        face_id="face-abc",
        collection_id="mlake-dev-t-t1-abc",
        face_model_version="7.0",
        source_asset_id="asset-1",
        source_representation_id="rep-1",
        frame_time_ms=1234,
        bounding_box={},
        crop_key="tenants/t-1/faces/crop-0.jpg",
        attached_by={"principal": "pipeline-node"},
        authorized_by={"policy_ref": "faces/unattended-resolve@v1", "run_id": "run-1"},
        ctx=make_test_ctx(),
    )


class TestAttachRetriesLostContention:
    def test_a_conflict_on_the_shared_index_row_is_re_sent(self, wired):
        repo, client, _table, slept = wired
        client.transact_write_items.side_effect = [_cancelled(*CONFLICT), None]
        row = _attach(repo)
        assert row["rekognition_face_id"] == "face-abc"
        assert client.transact_write_items.call_count == 2
        assert len(slept) == 1

    def test_the_retry_sends_the_same_transaction(self, wired):
        """Same face id, same condition — so a retry that raced a successful first
        attempt still cannot double-count."""
        repo, client, _table, _slept = wired
        client.transact_write_items.side_effect = [_cancelled(*CONFLICT), None]
        _attach(repo)
        first, second = client.transact_write_items.call_args_list
        assert first.kwargs == second.kwargs

    def test_backoff_grows_and_is_jittered_within_bounds(self, wired):
        repo, client, _table, slept = wired
        client.transact_write_items.side_effect = [_cancelled(*CONFLICT)] * 4 + [None]
        _attach(repo)
        assert len(slept) == 4
        # Full jitter under the shared ceilings 50/100/200/400 ms.
        for pause, ceiling in zip(slept, (0.05, 0.1, 0.2, 0.4), strict=True):
            assert 0 <= pause <= ceiling

    def test_contention_that_never_clears_is_a_retryable_conflict(self, wired):
        """Bounded: five attempts, then the named retryable ``CONFLICT_RETRY``."""
        from domain.write_errors import CONFLICT_RETRY, EntityWriteError

        repo, client, _table, _slept = wired
        client.transact_write_items.side_effect = [_cancelled(*CONFLICT)] * 10
        with pytest.raises(EntityWriteError) as info:
            _attach(repo)
        assert info.value.code == CONFLICT_RETRY
        assert info.value.retryable
        assert client.transact_write_items.call_count == 5


class TestAFailedConditionIsNotContention:
    def test_a_repeat_attachment_still_converges_without_a_retry(self, wired):
        """The face row exists: the stored row is the answer, first time."""
        repo, client, table, _slept = wired
        table.get_item.return_value = {"Item": {"SK": "existing", "rekognition_face_id": "f"}}
        client.transact_write_items.side_effect = [
            _cancelled("ConditionalCheckFailed", "None", "TransactionConflict")
        ]
        row = _attach(repo)
        assert row["SK"] == "existing"
        assert client.transact_write_items.call_count == 1

    def test_a_home_index_mismatch_is_refused_without_a_retry(self, wired):
        repo, client, _table, _slept = wired
        client.transact_write_items.side_effect = [_cancelled("None", "ConditionalCheckFailed")]
        with pytest.raises(repo.HomeIndexMismatchError):
            _attach(repo)
        assert client.transact_write_items.call_count == 1

    def test_any_other_error_is_not_retried(self, wired):
        repo, client, _table, _slept = wired
        client.transact_write_items.side_effect = [
            ClientError(
                {"Error": {"Code": "ValidationException", "Message": "bad"}},
                "TransactWriteItems",
            )
        ]
        with pytest.raises(ClientError):
            _attach(repo)
        assert client.transact_write_items.call_count == 1


class TestDeactivateRetriesLostContention:
    def test_the_decrement_on_the_shared_index_row_is_re_sent(self, wired):
        repo, client, _table, _slept = wired
        client.transact_write_items.side_effect = [_cancelled(*CONFLICT), None]
        repo.IdentityRepository().deactivate_face("t-1", "e-1", "face-abc", ctx=make_test_ctx())
        assert client.transact_write_items.call_count == 2
