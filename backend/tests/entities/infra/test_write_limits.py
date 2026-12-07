"""Size limits and the shared transaction path.

* A metadata namespace version is at most 256 KB and an entity has at most 32
  namespaces; both fail with ``ENTITY_TOO_LARGE`` (413) BEFORE DynamoDB is called.
* Every transaction (``EntityWrite``, face, evidence, art) is prechecked for 100
  items / 4 MB and retried on ``TransactionConflict`` up to five times with full
  jitter, then reported as the retryable ``CONFLICT_RETRY``.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from shared_utilities import entity_keys as keys
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-a"


def _ctx():
    from domain.activity import ActivityContext

    return ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": "u1"}})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-data")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-control")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture()
def tables(monkeypatch):
    from infra import entity_writes, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        yield create_entity_tables(monkeypatch)


@pytest.fixture()
def repo(tables):
    from infra.repositories import EntityRepository

    return EntityRepository()


def _entity(repo, entity_id="e1", **extra):
    return repo.create(
        {"tenant_id": T, "entity_id": entity_id, "entity_type_id": "person", "name": "n"} | extra,
        ctx=_ctx(),
        if_absent=True,
    )


def _no_aws(monkeypatch):
    """Replace the DynamoDB client with one that fails the test if it is touched."""
    from infra import entity_writes

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"DynamoDB was called ({name}) for a write that must fail first")

    monkeypatch.setattr(entity_writes, "_client", lambda: Untouchable())


def _write(namespace="ns", value=None, **kw):
    from domain.metadata_write import MetadataWrite

    return MetadataWrite(
        namespace=namespace,
        alias={"production": 1, "latest": 1, "production_value": value, "updated_at": "t"},
        expected_latest=None,
        version=1,
        record={"value": value, "created_by": "u1", "created_at": "t"},
        **kw,
    )


class TestMetadataVersionLimit:
    def _size(self, value, repo):
        from infra.entity_writes import _item_bytes, _marshal

        item = repo._meta_version_item(T, "e1", "ns", 1, {"value": value})
        return _item_bytes(_marshal(item))

    def _value_of_exactly(self, repo, target):
        base = self._size({"x": ""}, repo)
        return {"x": "a" * (target - base)}

    def test_a_version_at_the_limit_is_accepted(self, repo, tables):
        from infra.entity_writes import MAX_META_VERSION_BYTES, ensure_metadata_fits

        value = self._value_of_exactly(repo, MAX_META_VERSION_BYTES)
        assert self._size(value, repo) == MAX_META_VERSION_BYTES
        item = repo._meta_version_item(T, "e1", "ns", 1, {"value": value})
        ensure_metadata_fits("e1", "ns", item)  # does not raise

    def test_one_byte_over_is_refused_as_entity_too_large(self, repo, tables):
        from domain.write_errors import EntityWriteError
        from infra.entity_writes import MAX_META_VERSION_BYTES, ensure_metadata_fits

        value = self._value_of_exactly(repo, MAX_META_VERSION_BYTES + 1)
        item = repo._meta_version_item(T, "e1", "ns", 1, {"value": value})
        with pytest.raises(EntityWriteError) as info:
            ensure_metadata_fits("e1", "ns", item)
        assert info.value.code == "ENTITY_TOO_LARGE" and info.value.status_code == 413
        assert info.value.details["limit"] == "metadata_version"
        assert info.value.details["namespace"] == "ns"
        assert "256 KB" in str(info.value)

    def test_write_metadata_refuses_before_dynamodb(self, repo, monkeypatch):
        from domain.write_errors import EntityWriteError

        _entity(repo)
        _no_aws(monkeypatch)
        with pytest.raises(EntityWriteError) as info:
            repo.write_metadata(T, "e1", [_write(value={"x": "a" * (300 * 1024)})], ctx=_ctx())
        assert info.value.code == "ENTITY_TOO_LARGE"

    def test_create_refuses_before_dynamodb(self, repo, monkeypatch):
        from domain.write_errors import EntityWriteError

        _no_aws(monkeypatch)
        with pytest.raises(EntityWriteError) as info:
            _entity(repo, metadata={"ns": {"x": "a" * (300 * 1024)}})
        assert info.value.code == "ENTITY_TOO_LARGE"

    def test_an_oversize_write_leaves_the_namespace_untouched(self, repo, tables):
        from domain.write_errors import EntityWriteError

        _entity(repo)
        repo.write_metadata(T, "e1", [_write(value={"x": 1})], ctx=_ctx())
        with pytest.raises(EntityWriteError):
            repo.write_metadata(
                T,
                "e1",
                [
                    _write(
                        value={"x": "a" * (300 * 1024)},
                    )
                ],
                ctx=_ctx(),
            )
        sks = [r["SK"] for r in partition(tables.data, keys.entity_pk(T, "e1"))]
        assert sum(1 for sk in sks if sk.startswith("META#")) == 2  # one version, one alias


class TestNamespaceLimit:
    def _metadata(self, n):
        return {f"ns{i:02d}": {"x": i} for i in range(n)}

    def test_32_namespaces_are_accepted_on_create(self, repo, tables):
        _entity(repo, metadata=self._metadata(32))
        aliases = [
            r
            for r in partition(tables.data, keys.entity_pk(T, "e1"))
            if r["SK"].startswith("META#A")
        ]
        assert len(aliases) == 32

    def test_33_namespaces_are_refused_on_create_before_dynamodb(self, repo, monkeypatch):
        from domain.write_errors import EntityWriteError

        _no_aws(monkeypatch)
        with pytest.raises(EntityWriteError) as info:
            _entity(repo, metadata=self._metadata(33))
        assert info.value.code == "ENTITY_TOO_LARGE" and info.value.status_code == 413
        assert info.value.details["limit"] == "metadata_namespaces"
        assert "32" in str(info.value)

    def test_a_33rd_namespace_is_refused_on_write(self, repo, tables):
        from domain.write_errors import EntityWriteError

        _entity(repo, metadata=self._metadata(32))
        with pytest.raises(EntityWriteError) as info:
            repo.write_metadata(T, "e1", [_write(namespace="extra", value={"x": 1})], ctx=_ctx())
        assert info.value.code == "ENTITY_TOO_LARGE"
        sks = [r["SK"] for r in partition(tables.data, keys.entity_pk(T, "e1"))]
        assert not any("extra" in sk for sk in sks)

    def test_a_write_to_an_existing_namespace_at_the_cap_is_fine(self, repo, tables):
        from domain.metadata_write import MetadataWrite

        _entity(repo, metadata=self._metadata(32))
        update = MetadataWrite(
            namespace="ns00",
            alias={"production": 2, "latest": 2, "production_value": {"x": 9}, "updated_at": "t"},
            expected_latest=1,
            version=2,
            record={"value": {"x": 9}, "created_by": "u1", "created_at": "t"},
            from_version=1,
            to_version=2,
        )
        repo.write_metadata(T, "e1", [update], ctx=_ctx())

    def test_several_new_namespaces_in_one_write_count_together(self, repo, tables):
        from domain.write_errors import EntityWriteError

        _entity(repo, metadata=self._metadata(31))
        with pytest.raises(EntityWriteError):
            repo.write_metadata(
                T,
                "e1",
                [_write(namespace="a", value={"x": 1}), _write(namespace="b", value={"x": 1})],
                ctx=_ctx(),
            )


class TestTransactionBoundaries:
    def _recording_client(self, monkeypatch, fail_with=None):
        from infra import entity_writes

        calls = []

        class Client:
            def transact_write_items(self, **kw):
                calls.append(kw["TransactItems"])
                if fail_with is not None:
                    raise fail_with

        monkeypatch.setattr(entity_writes, "_client", lambda: Client())
        return calls

    def _puts(self, n, pad=""):
        from infra.entity_writes import EntityWrite

        w = EntityWrite(T, _ctx())
        for i in range(n):
            w.put({"PK": "p", "SK": f"s{i}", "pad": pad})
        return w

    def test_exactly_100_items_are_sent(self, monkeypatch):
        calls = self._recording_client(monkeypatch)
        self._puts(100).commit()
        assert len(calls) == 1 and len(calls[0]) == 100

    def test_101_items_are_refused_before_the_client(self, monkeypatch):
        from domain.write_errors import EntityWriteError

        calls = self._recording_client(monkeypatch)
        with pytest.raises(EntityWriteError) as info:
            self._puts(101).commit()
        assert info.value.code == "TRANSACTION_TOO_LARGE" and info.value.status_code == 413
        assert calls == []

    def test_the_idempotency_put_counts_toward_the_100(self, monkeypatch):
        from domain.activity import ActivityContext, IdempotencyClaim
        from domain.write_errors import EntityWriteError
        from infra.entity_writes import EntityWrite

        calls = self._recording_client(monkeypatch)
        claim = IdempotencyClaim(item={"PK": "c", "SK": "i", "ttl": 1})
        ctx = ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": "u"}})
        ctx.idempotency = claim
        w = EntityWrite(T, ctx)
        for i in range(100):
            w.put({"PK": "p", "SK": f"s{i}"})
        with pytest.raises(EntityWriteError):
            w.commit()
        assert calls == []

    def test_a_transaction_just_under_4_mb_is_sent_and_just_over_is_refused(self, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra.entity_writes import MAX_TRANSACTION_BYTES, _item_bytes

        calls = self._recording_client(monkeypatch)
        # Four 1 MB items plus bookkeeping stay under 4 MB only if sized to fit.
        w = self._puts(4, pad="x" * (1024 * 1024 - 400))
        items, _ = w._transact_items()
        assert sum(_item_bytes(i) for i in items) < MAX_TRANSACTION_BYTES
        w.commit()
        assert len(calls) == 1

        over = self._puts(4, pad="x" * (1024 * 1024 + 1))
        with pytest.raises(EntityWriteError) as info:
            over.commit()
        assert info.value.code == "TRANSACTION_TOO_LARGE"
        assert len(calls) == 1  # the oversize one never reached the client

    def test_the_same_precheck_guards_hand_built_transactions(self, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra.entity_writes import marshal, transact

        calls = self._recording_client(monkeypatch)
        items = [
            {"Put": {"TableName": "t", "Item": marshal({"PK": "p", "SK": f"s{i}"})}}
            for i in range(101)
        ]
        with pytest.raises(EntityWriteError):
            transact(items, "e1")
        dup = [items[0], items[0]]
        with pytest.raises(ValueError):
            transact(dup, "e1")
        assert calls == []


def _conflict():
    return ClientError(
        {
            "Error": {"Code": "TransactionCanceledException", "Message": "x"},
            "CancellationReasons": [{"Code": "TransactionConflict"}],
        },
        "TransactWriteItems",
    )


class TestConflictRetry:
    def _client(self, monkeypatch, outcomes):
        from infra import entity_writes

        calls = []

        class Client:
            def transact_write_items(self, **kw):
                calls.append(kw)
                outcome = outcomes[min(len(calls) - 1, len(outcomes) - 1)]
                if outcome is not None:
                    raise outcome

        monkeypatch.setattr(entity_writes, "_client", lambda: Client())
        return calls

    def test_full_jitter_uses_the_whole_20_to_400_ms_range(self, monkeypatch):
        """Four sleeps, ceilings 50/100/200/400 ms; the draw is uniform(0, ceiling)."""
        from infra import entity_writes

        draws = []
        sleeps = []
        monkeypatch.setattr(
            entity_writes.random, "uniform", lambda lo, hi: draws.append((lo, hi)) or hi
        )
        monkeypatch.setattr(entity_writes, "_sleep", sleeps.append)
        self._client(monkeypatch, [_conflict()] * 4 + [None])
        entity_writes.transact([{"Put": {"TableName": "t", "Item": {}}}], "e1")
        assert draws == [(0, 50), (0, 100), (0, 200), (0, 400)]
        assert sleeps == [0.05, 0.1, 0.2, 0.4]

    def test_real_jitter_stays_within_each_ceiling(self, monkeypatch):
        from infra import entity_writes

        sleeps = []
        monkeypatch.setattr(entity_writes, "_sleep", sleeps.append)
        self._client(monkeypatch, [_conflict()] * 4 + [None])
        entity_writes.transact([{"Put": {"TableName": "t", "Item": {}}}], "e1")
        assert len(sleeps) == 4
        for pause, ceiling in zip(sleeps, (0.05, 0.1, 0.2, 0.4), strict=True):
            assert 0 <= pause <= ceiling

    def test_five_attempts_then_the_retryable_conflict_retry(self, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra import entity_writes

        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        calls = self._client(monkeypatch, [_conflict()])
        before = entity_writes.conflict_retries()
        with pytest.raises(EntityWriteError) as info:
            entity_writes.transact([{"Put": {"TableName": "t", "Item": {}}}], "e1")
        assert len(calls) == 5
        assert info.value.code == "CONFLICT_RETRY" and info.value.retryable
        assert info.value.status_code == 503
        assert entity_writes.conflict_retries() - before == 4

    def test_a_failed_condition_is_never_retried(self, monkeypatch):
        from infra import entity_writes

        failed = ClientError(
            {
                "Error": {"Code": "TransactionCanceledException", "Message": "x"},
                "CancellationReasons": [
                    {"Code": "ConditionalCheckFailed"},
                    {"Code": "TransactionConflict"},
                ],
            },
            "TransactWriteItems",
        )
        calls = self._client(monkeypatch, [failed])
        with pytest.raises(ClientError):
            entity_writes.transact([{"Put": {"TableName": "t", "Item": {}}}], "e1")
        assert len(calls) == 1

    def test_evidence_attach_reports_conflict_retry_after_five_attempts(self, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra import entity_writes, identity_repository

        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        calls = self._client(monkeypatch, [_conflict()])
        monkeypatch.setattr(identity_repository, "_client", entity_writes._client)
        repo = identity_repository.IdentityRepository()
        monkeypatch.setattr(repo, "get_evidence_holder", lambda *a, **k: None)
        monkeypatch.setattr(identity_repository, "_table", lambda: _FakeTable())
        monkeypatch.setattr(identity_repository, "_control", lambda: _FakeTable())
        with pytest.raises(EntityWriteError) as info:
            repo.attach_evidence(
                T,
                "e1",
                modality="face",
                evidence_key="k",
                pointer={"a": "b"},
                source_asset_id="a1",
                attached_by={"kind": "user", "id": "u"},
                authorized_by={"review_id": "r"},
                ctx=_ctx(),
            )
        assert info.value.code == "CONFLICT_RETRY"
        assert len(calls) == 5

    def test_evidence_removal_retries_too(self, monkeypatch):
        from infra import entity_writes, identity_repository

        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        calls = self._client(monkeypatch, [_conflict(), None])
        monkeypatch.setattr(identity_repository, "_client", entity_writes._client)
        monkeypatch.setattr(identity_repository, "_table", lambda: _FakeTable())
        monkeypatch.setattr(identity_repository, "_control", lambda: _FakeTable())
        repo = identity_repository.IdentityRepository()
        assert repo.deactivate_evidence(T, "e1", "face", "k", ctx=_ctx()) is True
        assert len(calls) == 2

    def test_face_removal_reports_conflict_retry(self, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra import entity_writes, identity_repository

        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        calls = self._client(monkeypatch, [_conflict()])
        monkeypatch.setattr(identity_repository, "_client", entity_writes._client)
        monkeypatch.setattr(identity_repository, "_table", lambda: _FakeTable())
        monkeypatch.setattr(identity_repository, "_control", lambda: _FakeTable())
        repo = identity_repository.IdentityRepository()
        monkeypatch.setattr(repo, "get_face_profile", lambda *a, **k: {"collection_id": "c"})
        with pytest.raises(EntityWriteError) as info:
            repo.deactivate_face(T, "e1", "f1", ctx=_ctx())
        assert info.value.code == "CONFLICT_RETRY" and len(calls) == 5

    def test_art_writes_retry_through_the_entity_write_path(self, monkeypatch):
        from domain.write_errors import EntityWriteError
        from infra import display_art_repository, entity_writes

        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        calls = self._client(monkeypatch, [_conflict()])
        with pytest.raises(EntityWriteError) as info:
            display_art_repository.DisplayArtRepository().delete(T, "e1", "poster", ctx=_ctx())
        assert info.value.code == "CONFLICT_RETRY" and len(calls) == 5

    def test_art_cleanup_deletes_go_through_the_shared_retry(self, monkeypatch):
        from infra import display_art_repository, entity_writes

        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        monkeypatch.setattr(display_art_repository, "_table", lambda: _FakeTable())
        monkeypatch.setattr(display_art_repository, "_control", lambda: _FakeTable())
        calls = self._client(monkeypatch, [_conflict(), None])
        display_art_repository.DisplayArtRepository._delete_rows(T, "e1", ["poster"])
        assert len(calls) == 2


class _FakeTable:
    name = "fake-table"

    def get_item(self, **_):
        return {}
