"""DownloadJobsRepository against moto DynamoDB."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "test-download-jobs"


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": n, "AttributeType": "S"}
                for n in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": g,
                    "KeySchema": [
                        {"AttributeName": f"{g}PK", "KeyType": "HASH"},
                        {"AttributeName": f"{g}SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for g in ("GSI1", "GSI2")
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.download_jobs_repository as mod

        monkeypatch.setattr(mod, "_dynamodb", None)
        yield mod.DownloadJobsRepository(TABLE)


def _job(job_id="j1", state="queued", created=100, **extra):
    return {
        "tenant_id": "t1",
        "job_id": job_id,
        "owner_user_id": "u1",
        "state": state,
        "kind": "zip",
        "created_at": created,
        "updated_at": created,
        "expires_at": 9_999_999_999,
        "selection_hash": "h",
        "restore": {"required": False},
        **extra,
    }


def test_put_get_and_conditional_update(repo) -> None:
    repo.put_job(
        _job(),
        [
            {
                "index": 0,
                "asset_id": "a",
                "bucket": "b",
                "key": "k",
                "size": 3,
                "archive_path": "x",
                "crc32": None,
            }
        ],
    )
    assert repo.get_job("t1", "j1")["state"] == "queued"
    assert repo.list_files("t1", "j1")[0]["size"] == 3
    assert repo.update_job("t1", "j1", {"state": "hashing"}, expect_states={"assembling"}) is None
    updated = repo.update_job(
        "t1", "j1", {"state": "hashing", "updated_at": 5}, expect_states={"queued"}
    )
    assert updated["state"] == "hashing"
    assert repo.update_job("t1", "missing", {"state": "ready"}) is None


def test_parts_are_counted_once(repo) -> None:
    repo.put_job(_job(), [])
    assert repo.record_part("t1", "j1", 0, 1, '"e1"') == (True, 1)
    assert repo.record_part("t1", "j1", 0, 1, '"e1"') == (False, 1)
    assert repo.record_part("t1", "j1", 0, 2, '"e2"') == (True, 2)
    assert sorted(repo.list_parts("t1", "j1", 0)) == [(1, '"e1"'), (2, '"e2"')]


def test_a_conflicting_transaction_is_retried_not_counted_as_a_duplicate(repo, monkeypatch) -> None:
    """A TransactionConflict on META wrote nothing; reporting it as a duplicate would
    leave parts_done short of its total forever."""
    from botocore.exceptions import ClientError

    repo.put_job(_job(), [])

    class Conflicting:
        def transact_write_items(self, **_kwargs):
            raise ClientError(
                {
                    "Error": {"Code": "TransactionCanceledException", "Message": "x"},
                    "CancellationReasons": [{"Code": "None"}, {"Code": "TransactionConflict"}],
                },
                "TransactWriteItems",
            )

    import infra.download_jobs_repository as mod

    monkeypatch.setattr(mod, "_sleep", lambda _s: None)
    monkeypatch.setattr(repo, "_ll_client", Conflicting())
    with pytest.raises(ClientError):
        repo.record_part("t1", "j1", 0, 1, '"e1"')
    assert repo.get_job("t1", "j1").get("parts_done") is None


def test_a_transient_conflict_is_retried_in_process(repo, monkeypatch) -> None:
    """Dozens of fan-out finishers bump one META row; a conflict must not cost a
    15-minute SQS redelivery (found on a test deployment: a 457-file zip stuck in hashing)."""
    import infra.download_jobs_repository as mod
    from botocore.exceptions import ClientError

    repo.put_job(_job(), [])
    real = repo._client
    calls = {"n": 0}
    sleeps: list[float] = []

    class FlakyThenReal:
        def transact_write_items(self, **kwargs):
            calls["n"] += 1
            if calls["n"] <= 3:
                raise ClientError(
                    {
                        "Error": {"Code": "TransactionCanceledException", "Message": "x"},
                        "CancellationReasons": [{"Code": "None"}, {"Code": "TransactionConflict"}],
                    },
                    "TransactWriteItems",
                )
            return real.transact_write_items(**kwargs)

    monkeypatch.setattr(mod, "_sleep", sleeps.append)
    monkeypatch.setattr(repo, "_ll_client", FlakyThenReal())
    new, count = repo.record_crc("t1", "j1", 0, 0, 123, 10)
    assert (new, count) == (True, 1)
    assert calls["n"] == 4 and len(sleeps) == 3
    assert all(0 < s <= mod._CONFLICT_MAX_DELAY * 1.5 for s in sleeps)


def test_a_missing_job_is_not_retried(repo, monkeypatch) -> None:
    """META's attribute_exists(PK) failing means the job is gone: retrying cannot help."""
    import infra.download_jobs_repository as mod
    from botocore.exceptions import ClientError

    sleeps: list[float] = []
    monkeypatch.setattr(mod, "_sleep", sleeps.append)
    with pytest.raises(ClientError):
        repo.record_crc("t1", "no-such-job", 0, 0, 1, 1)
    assert sleeps == []


def test_claims_are_single_use(repo) -> None:
    repo.put_job(_job(), [])
    assert repo.claim("t1", "j1", "completed") is True
    assert repo.claim("t1", "j1", "completed") is False


def test_a_released_claim_can_be_taken_again(repo) -> None:
    repo.put_job(_job(), [])
    assert repo.claim("t1", "j1", "completed") is True
    repo.release("t1", "j1", "completed")
    assert repo.claim("t1", "j1", "completed") is True
    repo.release("t1", "missing", "completed")  # releasing on a gone job is a no-op


def test_owner_listing_is_newest_first_and_paginates(repo) -> None:
    for i in range(3):
        repo.put_job(_job(job_id=f"j{i}", created=100 + i), [])
    page, cursor = repo.list_by_owner("t1", "u1", limit=2, cursor=None)
    assert [j["job_id"] for j in page] == ["j2", "j1"]
    rest, _ = repo.list_by_owner("t1", "u1", limit=2, cursor=cursor)
    assert [j["job_id"] for j in rest] == ["j0"]


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64-json",
        # A real cursor shape, but for ANOTHER user's listing.
        __import__("base64")
        .urlsafe_b64encode(
            b'{"GSI1PK": "TENANT#t1#OWNER#someone-else", "GSI1SK": "x", "PK": "p", "SK": "s"}'
        )
        .decode(),
    ],
)
def test_a_foreign_or_malformed_cursor_is_refused(repo, cursor) -> None:
    repo.put_job(_job(), [])
    with pytest.raises(ValueError):
        repo.list_by_owner("t1", "u1", limit=5, cursor=cursor)


def test_restore_waits_and_stalled_jobs(repo) -> None:
    repo.put_job(
        _job(state="restoring"),
        [{"index": 0, "asset_id": "a", "bucket": "b", "key": "k", "size": 1, "archive_path": "x"}],
    )
    repo.update_file("t1", "j1", 0, {"restore_state": "requested"}, wait_until=500)
    assert repo.due_restore_waits(499, limit=10) == []
    due = repo.due_restore_waits(500, limit=10)
    assert [(r["job_id"], r["index"]) for r in due] == [("j1", 0)]
    repo.update_file("t1", "j1", 0, {"restore_state": "restored"}, clear_wait=True)
    assert repo.due_restore_waits(10_000, limit=10) == []

    repo.put_job(_job(job_id="j2", state="assembling", created=10), [])
    assert [j["job_id"] for j in repo.stale_jobs(50, limit=10)] == ["j2"]
    repo.update_job("t1", "j2", {"state": "ready"})
    assert repo.stale_jobs(50, limit=10) == []


def test_delete_removes_the_whole_partition(repo) -> None:
    repo.put_job(
        _job(),
        [{"index": 0, "asset_id": "a", "bucket": "b", "key": "k", "size": 1, "archive_path": "x"}],
    )
    repo.record_part("t1", "j1", 0, 1, "e")
    repo.delete_job("t1", "j1")
    assert repo.get_job("t1", "j1") is None
    assert repo.list_files("t1", "j1") == []


def test_get_files_reads_only_the_named_rows_across_batches(repo) -> None:
    """BatchGetItem takes 100 keys a call; a CRC step names up to 64 of thousands."""
    repo.put_job(_job(), [{"index": i, "archive_path": f"f{i}", "size": i} for i in range(250)])
    got = repo.get_files("t1", "j1", [3, 3, 7, *range(100, 205)])
    assert sorted(int(r["index"]) for r in got) == [3, 7, *range(100, 205)]
    assert repo.get_files("t1", "j1", []) == []


def test_record_crcs_writes_one_row_and_counts_a_redelivery_once(repo) -> None:
    repo.put_job(_job(), [])
    batch = [{"index": i, "range": 0, "crc": i, "length": 10} for i in range(64)]
    assert repo.record_crcs("t1", "j1", batch) == 64
    assert repo.record_crcs("t1", "j1", batch) == 64, "a redelivered message is a no-op"
    repo.record_crc("t1", "j1", 900, 0, 7, 1)  # the in-process tier's per-range rows
    crcs = repo.list_crcs("t1", "j1")
    assert len(crcs) == 65
    by_index = {int(c["index"]): c for c in crcs}
    assert by_index[5]["crc"] == 5 and by_index[5]["length"] == 10 and by_index[900]["crc"] == 7
    assert repo.record_crcs("t1", "j1", []) == 65


def test_throttling_is_retried_in_process(repo, monkeypatch) -> None:
    import infra.download_jobs_repository as mod
    from botocore.exceptions import ClientError

    repo.put_job(_job(), [])
    real = repo._client
    calls = {"n": 0}

    class ThrottledThenReal:
        def transact_write_items(self, **kwargs):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise ClientError(
                    {"Error": {"Code": "ThrottlingException", "Message": "hot partition"}},
                    "TransactWriteItems",
                )
            return real.transact_write_items(**kwargs)

    monkeypatch.setattr(mod, "_sleep", lambda _s: None)
    monkeypatch.setattr(repo, "_ll_client", ThrottledThenReal())
    assert repo.record_crcs("t1", "j1", [{"index": 0, "range": 0, "crc": 1, "length": 1}]) == 1
    assert calls["n"] == 3


def test_selection_claims_compare_and_set(repo) -> None:
    assert repo.get_selection_claim("t1", "u1", "k") is None
    assert repo.claim_selection("t1", "u1", "k", "j1", expected=None, expires_at=200) is True
    assert repo.claim_selection("t1", "u1", "k", "j2", expected=None, expires_at=200) is False
    assert repo.claim_selection("t1", "u1", "k", "j2", expected="jX", expires_at=200) is False
    assert repo.get_selection_claim("t1", "u1", "k") == "j1"
    assert repo.claim_selection("t1", "u1", "k", "j2", expected="j1", expires_at=200) is True
    assert repo.get_selection_claim("t1", "u1", "k") == "j2"
    assert repo.get_selection_claim("t1", "u2", "k") is None, "claims are per owner"


def test_rendering_jobs_are_indexed_and_renders_counted_once(repo) -> None:
    repo.put_job(_job("r1", state="rendering", created=100, render_total=2), [])
    repo.put_job(_job("q1", state="queued", created=100), [])
    assert [j["job_id"] for j in repo.rendering_jobs(200, limit=10)] == ["r1"]
    assert repo.rendering_jobs(50, limit=10) == []
    assert repo.record_render("t1", "r1", 0, ok=True) == (1, 0)
    assert repo.record_render("t1", "r1", 0, ok=True) == (1, 0)  # redelivery
    assert repo.record_render("t1", "r1", 1, ok=False) == (1, 1)
    # Leaving RENDERING takes the job out of the index; QUEUED puts it in PROCESSING.
    repo.update_job("t1", "r1", {"state": "queued", "updated_at": 100})
    assert repo.rendering_jobs(10_000, limit=10) == []
    assert {j["job_id"] for j in repo.stale_jobs(10_000, limit=10)} == {"r1", "q1"}


def test_delete_file_removes_one_row(repo) -> None:
    files = [
        {"index": i, "asset_id": "a", "bucket": "b", "key": f"k{i}", "size": 1} for i in (0, 1)
    ]
    repo.put_job(_job(), files)
    repo.delete_file("t1", "j1", 0)
    assert [f["index"] for f in repo.list_files("t1", "j1")] == [1]


def test_float_extents_round_trip_exactly(repo) -> None:
    """Found on a test deployment: an extent's ``10.01`` made boto3 refuse the whole job write."""
    extent = {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": 10.01, "rate": 1},
            "duration": {"value": 2.335, "rate": 29.97},
        },
    }
    file = {
        "index": 0,
        "asset_id": "a",
        "bucket": "b",
        "key": "k",
        "size": 1,
        "render": {"extent": extent, "start_seconds": "1001/100"},
    }
    repo.put_job(
        _job(rejected=[{"asset_id": "x", "code": "C", "reason": "r", "extent": extent}]), [file]
    )
    assert repo.list_files("t1", "j1")[0]["render"]["extent"] == extent
    assert repo.get_job("t1", "j1")["rejected"][0]["extent"] == extent
    repo.update_job("t1", "j1", {"rejected": [{"extent": extent}]})
    repo.update_file("t1", "j1", 0, {"render": {"extent": extent}})
    assert repo.list_files("t1", "j1")[0]["render"]["extent"] == extent
    from shared_utilities.refs import parse_ref, ref_key

    read = repo.get_job("t1", "j1")["rejected"][0]["extent"]
    assert ref_key(parse_ref({"kind": "asset_segment", "assetId": "a", "extent": read})) == ref_key(
        parse_ref({"kind": "asset_segment", "assetId": "a", "extent": extent})
    )
