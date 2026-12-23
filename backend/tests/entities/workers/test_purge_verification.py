"""``CORE`` is deleted only after every projection is verified gone.

The purge saga publishes the removal events and then asks the projection verifier
(inside the VPC) whether the search document, vector, graph vertex and Activity documents
are really gone. A sink that still holds something fails the step, the removal events go
out again, and the job resumes through its checkpoint; ``CORE`` stays ``purging`` until
the answer is clean.
"""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock

import pytest

from shared_utilities import entity_keys as ek
from tests._support.activity import make_test_ctx
from tests._support.document_events import as_published
from tests._support.entity_tables import partition
from tests.entities.workers.conftest import T, make_entity


@pytest.fixture()
def saga(moto_repo, monkeypatch):
    from infra.identity_repository import IdentityRepository
    from workers.erasure import handler, purge_jobs

    published: list = []
    monkeypatch.setattr(handler, "publish_event", published.append)
    monkeypatch.setattr(handler, "_entities", moto_repo)
    monkeypatch.setattr(handler, "_identity", IdentityRepository())
    monkeypatch.setattr(purge_jobs, "_entities", moto_repo)
    monkeypatch.setattr(purge_jobs, "_identity", IdentityRepository())
    for name in dir(handler.clients):
        if name.startswith(("delete_", "redact_")) and callable(getattr(handler.clients, name)):
            monkeypatch.setattr(handler.clients, name, lambda *a, **k: 0)
    pending = {"sinks": []}
    monkeypatch.setattr(handler.clients, "projections_pending", lambda *_a: list(pending["sinks"]))

    make_entity(moto_repo, "e1")
    moto_repo.soft_delete(T, "e1", ctx=make_test_ctx(), retention_days=1)
    assert purge_jobs.claim(
        T, "e1", reason="permanent_delete", requested_by={"type": "user", "id": "u-1"}
    )
    return handler, published, pending, moto_repo


def _core(repo):
    return [r for r in partition(repo.tables.data, ek.entity_pk(T, "e1")) if r["SK"] == "CORE"]


class TestTheStep:
    def test_verify_runs_after_projections_and_before_core(self):
        from workers.erasure import steps

        order = steps.ORDER
        assert order.index(steps.PROJECTIONS) < order.index(steps.VERIFY) < order.index(steps.CORE)

    def test_a_job_checkpointed_before_the_step_existed_still_runs_it(self):
        from workers.erasure import steps

        done = [s for s in steps.ORDER if s not in (steps.VERIFY, steps.CORE, steps.COMPLETE)]
        assert steps.remaining_steps(done) == [steps.VERIFY, steps.CORE, steps.COMPLETE]


class TestTheSaga:
    def test_a_clean_verification_lets_core_go(self, saga):
        handler, published, _pending, repo = saga
        record = handler.purge_identity(T, "e1")
        assert record["status"] == "completed"
        assert _core(repo) == []
        assert record["step_counts"]["projections_pending"] == 0
        assert [e.detail_type for e in published] == [
            "EntityPurging",
            "EntityDeleted",
            "EntityPurged",
        ]

    def test_the_purges_entity_deleted_matches_its_contract(self, saga):
        handler, published, _pending, _repo = saga
        handler.purge_identity(T, "e1")
        [deleted] = [e for e in published if e.detail_type == "EntityDeleted"]
        envelope = as_published(deleted, tenant_id=T)
        assert envelope["detail"]["entity_id"] == "e1"
        assert envelope["detail"]["performed_by"] == "purge"

    def test_entity_purging_is_published_first_with_the_reason_and_no_names(self, saga):
        handler, published, _pending, _repo = saga
        handler.purge_identity(T, "e1")
        purging = published[0]
        assert purging.detail_type == "EntityPurging"
        assert purging.entity_id == "e1" and purging.tenant_id == T
        assert purging.reason == "permanent_delete"
        assert not any(hasattr(purging, f) for f in ("name", "aliases"))

    def test_a_projection_that_remains_keeps_core_and_republishes_the_removal(self, saga):
        from workers.erasure.clients import ErasureStepError

        handler, published, pending, repo = saga
        pending["sinks"] = ["search", "graph"]
        with pytest.raises(ErasureStepError, match="search, graph"):
            handler.purge_identity(T, "e1")
        core = _core(repo)
        assert len(core) == 1 and core[0]["status"] == "purging"
        record = handler._identity.get_erasure_record(T, "e1")
        assert "projections" in record["completed_steps"]
        assert "verify" not in record["completed_steps"] and "core" not in record["completed_steps"]
        assert record["status"] == "in_progress"
        # The removal went out a second time.
        assert [e.detail_type for e in published].count("EntityDeleted") == 2
        assert [e.detail_type for e in published].count("EntityPurged") == 2

    def test_the_job_resumes_at_the_verify_step_and_finishes(self, saga):
        from workers.erasure.clients import ErasureStepError

        handler, published, pending, repo = saga
        pending["sinks"] = ["vector"]
        with pytest.raises(ErasureStepError):
            handler.purge_identity(T, "e1")
        before = len(published)

        pending["sinks"] = []
        record = handler.purge_identity(T, "e1")
        assert record["status"] == "completed" and _core(repo) == []
        # Resumed at VERIFY: nothing was published again by the earlier steps.
        assert len(published) == before

    def test_the_job_resumer_counts_a_blocked_purge_as_failed_not_completed(self, saga):
        from workers.erasure import purge_jobs

        handler, _published, pending, repo = saga
        pending["sinks"] = ["activity"]
        jobs = purge_jobs.resume(handler.purge_identity, remaining_ms=lambda: 10**9)
        assert jobs == {"started": 1, "completed": 0, "failed": 1}
        assert len(_core(repo)) == 1

    def test_an_unreachable_verifier_blocks_the_purge(self, saga, monkeypatch):
        from workers.erasure.clients import ErasureStepError

        handler, _published, _pending, repo = saga

        def unreachable(*_a):
            raise ErasureStepError("projection verification failed: EndpointConnectionError")

        monkeypatch.setattr(handler.clients, "projections_pending", unreachable)
        with pytest.raises(ErasureStepError):
            handler.purge_identity(T, "e1")
        assert len(_core(repo)) == 1


class TestPurgeMetrics:
    """``PurgeStarted`` once per purge; ``PurgeFailed`` once per attempt that raised."""

    @pytest.fixture()
    def emitted(self, saga, monkeypatch):
        handler = saga[0]
        fake = MagicMock()
        monkeypatch.setattr(handler, "metrics", fake)
        return lambda: [c.kwargs["name"] for c in fake.add_metric.call_args_list]

    def test_a_clean_purge_counts_started_once_and_never_failed(self, saga, emitted):
        handler = saga[0]
        handler.purge_identity(T, "e1")
        names = emitted()
        assert names.count("PurgeStarted") == 1
        assert "PurgeFailed" not in names

    def test_a_blocked_purge_counts_started_and_failed(self, saga, emitted):
        from workers.erasure.clients import ErasureStepError

        handler, _published, pending, _repo = saga
        pending["sinks"] = ["search"]
        with pytest.raises(ErasureStepError):
            handler.purge_identity(T, "e1")
        names = emitted()
        assert names.count("PurgeStarted") == 1 and names.count("PurgeFailed") == 1

    def test_a_resume_does_not_count_started_again_but_counts_each_failure(self, saga, emitted):
        from workers.erasure.clients import ErasureStepError

        handler, _published, pending, _repo = saga
        pending["sinks"] = ["search"]
        for _ in range(2):
            with pytest.raises(ErasureStepError):
                handler.purge_identity(T, "e1")
        pending["sinks"] = []
        handler.purge_identity(T, "e1")
        names = emitted()
        assert names.count("PurgeStarted") == 1
        assert names.count("PurgeFailed") == 2

    def test_a_metrics_failure_never_changes_the_purge(self, saga, monkeypatch):
        handler, _published, _pending, repo = saga
        broken = MagicMock()
        broken.add_metric.side_effect = RuntimeError("emf down")
        monkeypatch.setattr(handler, "metrics", broken)
        record = handler.purge_identity(T, "e1")
        assert record["status"] == "completed" and _core(repo) == []


class TestTheVerifierClient:
    @pytest.fixture()
    def client(self, monkeypatch):
        from workers.erasure import clients

        fake = MagicMock()
        monkeypatch.setattr(clients, "_lambda", fake)
        monkeypatch.setenv("ENTITY_PROJECTION_VERIFY_FUNCTION_NAME", "verifier")
        return clients, fake

    @staticmethod
    def _reply(payload, **extra):
        return {"Payload": io.BytesIO(json.dumps(payload).encode()), **extra}

    def test_the_pending_sinks_come_back(self, client):
        clients, fake = client
        fake.invoke.return_value = self._reply({"entityId": "e1", "pending": ["search"]})
        assert clients.projections_pending(T, "e1") == ["search"]
        call = fake.invoke.call_args.kwargs
        assert call["FunctionName"] == "verifier" and call["InvocationType"] == "RequestResponse"
        assert json.loads(call["Payload"]) == {"tenantId": T, "entityId": "e1"}

    def test_an_empty_answer_is_a_clean_answer(self, client):
        clients, fake = client
        fake.invoke.return_value = self._reply({"entityId": "e1", "pending": []})
        assert clients.projections_pending(T, "e1") == []

    def test_no_configured_verifier_fails_closed(self, client, monkeypatch):
        clients, _fake = client
        monkeypatch.delenv("ENTITY_PROJECTION_VERIFY_FUNCTION_NAME")
        with pytest.raises(clients.ErasureStepError, match="cannot be verified"):
            clients.projections_pending(T, "e1")

    def test_a_function_error_fails_closed(self, client):
        clients, fake = client
        fake.invoke.return_value = self._reply({"errorMessage": "boom"}, FunctionError="Unhandled")
        with pytest.raises(clients.ErasureStepError):
            clients.projections_pending(T, "e1")

    def test_a_reply_without_an_answer_fails_closed(self, client):
        clients, fake = client
        fake.invoke.return_value = self._reply({})
        with pytest.raises(clients.ErasureStepError):
            clients.projections_pending(T, "e1")

    def test_an_invoke_failure_fails_closed(self, client):
        clients, fake = client
        fake.invoke.side_effect = RuntimeError("throttled")
        with pytest.raises(clients.ErasureStepError, match="RuntimeError"):
            clients.projections_pending(T, "e1")


class TestTheVerifierWorker:
    @pytest.fixture()
    def verifier(self, monkeypatch):
        from workers.projection_verifier import handler

        checks = {name: MagicMock(return_value=0) for name in handler.CHECKS}
        monkeypatch.setattr(handler, "CHECKS", checks)
        return handler, checks

    def test_nothing_remaining(self, verifier):
        handler, _checks = verifier
        assert handler.pending_sinks(T, "e1") == []

    def test_every_sink_that_still_holds_something_is_named_in_order(self, verifier):
        handler, checks = verifier
        checks["graph"].return_value = 1
        checks["search"].return_value = 2
        assert handler.pending_sinks(T, "e1") == ["graph", "search"]

    def test_a_sink_that_cannot_answer_is_an_error_not_an_empty_answer(self, verifier):
        handler, checks = verifier
        checks["vector"].side_effect = RuntimeError("timeout")
        with pytest.raises(RuntimeError):
            handler.pending_sinks(T, "e1")

    def test_all_four_sinks_are_checked(self, verifier):
        handler, _checks = verifier
        assert set(handler.CHECKS) == {"search", "vector", "activity", "graph"}

    def test_the_vector_check_counts_by_document_id(self, monkeypatch):
        """The search check is pinned in ``test_projection_verifier_search.py``."""
        from workers.projection_verifier import handler

        client = MagicMock()
        client.count.return_value = {"count": 1}
        monkeypatch.setattr(handler, "_client", lambda: client)
        assert handler.vector_documents(T, "e1") == 1
        assert client.count.call_args.kwargs["body"] == {"query": {"ids": {"values": [f"{T}:e1"]}}}

    def test_the_activity_check_counts_the_entitys_documents(self, monkeypatch):
        from infra import activity_index
        from workers.projection_verifier import handler

        client = MagicMock()
        client.count.return_value = {"count": 3}
        monkeypatch.setattr(activity_index, "_client", lambda: client)
        assert handler.activity_documents(T, "e1") == 3
        filters = client.count.call_args.kwargs["body"]["query"]["bool"]["filter"]
        assert {"term": {"tenantId": T}} in filters and {"term": {"entityId": "e1"}} in filters

    def test_the_activity_count_failing_is_an_index_error(self, monkeypatch):
        from infra import activity_index

        client = MagicMock()
        client.count.side_effect = RuntimeError("down")
        monkeypatch.setattr(activity_index, "_client", lambda: client)
        with pytest.raises(activity_index.ActivityIndexError):
            activity_index.count_entity_documents(T, "e1")

    def test_the_handler_answers_with_the_pending_sinks(self, verifier):
        handler, checks = verifier
        checks["activity"].return_value = 4
        context = MagicMock(get_remaining_time_in_millis=lambda: 60_000)
        reply = handler.handler({"tenantId": T, "entityId": "e1"}, context)
        assert reply == {"entityId": "e1", "pending": ["activity"]}

    def test_the_handler_requires_both_ids(self, verifier):
        handler, _checks = verifier
        context = MagicMock(get_remaining_time_in_millis=lambda: 60_000)
        with pytest.raises(ValueError):
            handler.handler({"tenantId": T}, context)
