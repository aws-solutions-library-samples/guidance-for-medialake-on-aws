"""Agents tenant-deprovision subscriber — erase a tenant's agents data.

The tenant-deletion cascade fans ``TenantDeletionRequested`` to every tenant-scoped
domain; the agents domain erases its data and acks with
``TenantDataErased(domain="agents")``. What matters: the erasure
writes the ``ERASED#`` marker first (so the run archiver stops accepting the
tenant's runs), deletes the partition, the run store prefix, the run-archive and
cost cold-tier rows, and the AgentCore Memory events/records for the tenant's
actors, then emits exactly one ack carrying ``domain="agents"``; and that
``agents`` is in ``EXPECTED_ERASURE_DOMAINS`` so the audit verifier waits for it.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "tenant_deprovision"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_tenant_deprovision_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_tenant_deprovision_logic", None)


class FakeEraser:
    """Records the ordered erasure calls so the test can assert order + coverage."""

    def __init__(self):
        self.calls: list[str] = []

    def put_marker(self, tenant_id: str) -> None:
        self.calls.append("marker")

    def delete_partition(self, tenant_id: str) -> int:
        self.calls.append("partition")
        return 3

    def delete_run_store(self, tenant_id: str) -> int:
        self.calls.append("run_store")
        return 2

    def delete_invocation_archive(self, tenant_id: str) -> int:
        self.calls.append("invocation_archive")
        return 1

    def delete_cost_cold_tier(self, tenant_id: str) -> int:
        self.calls.append("cost_cold")
        return 4

    def delete_memory(self, tenant_id: str) -> int:
        self.calls.append("memory")
        return 5


class TestExpectedErasureDomains:
    def test_agents_in_expected_erasure_domains(self) -> None:
        """The audit verifier must wait for the agents ack."""
        from audit.domain.erasure_verification import EXPECTED_ERASURE_DOMAINS

        assert "agents" in EXPECTED_ERASURE_DOMAINS


class TestErasure:
    def test_erasure_deletes_and_event_T22(self, logic) -> None:
        eraser = FakeEraser()
        result = logic.erase_tenant("t-1", eraser=eraser)

        # The marker lands FIRST (so the archiver stops accepting new runs).
        assert eraser.calls[0] == "marker"
        # Every data store is erased.
        assert set(eraser.calls) == {
            "marker",
            "partition",
            "run_store",
            "invocation_archive",
            "cost_cold",
            "memory",
        }

        # Exactly one ack, carrying domain="agents".
        event = result.event
        assert event["detail-type"] == "TenantDataErased"
        assert event["source"] == "media-lake.agents"
        assert event["detail"]["domain"] == "agents"
        assert event["detail"]["tenant_id"] == "t-1"

    def test_erasure_is_idempotent_marker_first(self, logic) -> None:
        """A redelivered request repeats the (idempotent) deletes and re-acks."""
        eraser = FakeEraser()
        logic.erase_tenant("t-1", eraser=eraser)
        first = list(eraser.calls)
        logic.erase_tenant("t-1", eraser=eraser)
        assert eraser.calls[: len(first)] == first
        assert eraser.calls[len(first)] == "marker"


class TestTenantIdExtraction:
    def test_reads_tenant_from_eventbridge_detail(self, logic) -> None:
        event = {"detail": {"tenant_id": "t-9"}}
        assert logic.tenant_id_from_trigger(event) == "t-9"

    def test_reads_tenant_from_final_pass_queue_body(self, logic) -> None:
        import json

        stream_record = {
            "eventName": "REMOVE",
            "dynamodb": {"Keys": {"PK": {"S": "TENANT#t-5"}, "SK": {"S": "ERASED#agents"}}},
        }
        event = {"body": json.dumps(stream_record)}
        assert logic.tenant_id_from_trigger(event) == "t-5"


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_tenant_deprovision_handler", None)
            sys.modules.pop("agents_tenant_deprovision_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_handler_erases_and_publishes(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        published: list = []
        erased: list = []
        monkeypatch.setattr(handler_module, "_publish", lambda event: published.append(event))
        monkeypatch.setattr(handler_module, "_erase", lambda tenant_id: erased.append(tenant_id))
        event = {"detail": {"tenant_id": "t-1"}}
        handler_module.handler(event, lambda_context)
        assert erased == ["t-1"]
        assert published and published[0]["detail"]["domain"] == "agents"

    def test_ack_goes_through_the_shared_publisher(self, handler_module, monkeypatch) -> None:
        """The ack is published with ``publish_detail`` (EventsV2 bus), not a raw
        classic-bus ``put_events``, so the audit verifier's rule receives it."""
        calls: list[tuple] = []

        def _publish_detail(source, detail_type, detail, **kwargs):
            calls.append((source, detail_type, detail, kwargs))
            return "evt-1"

        monkeypatch.setattr(handler_module, "publish_detail", _publish_detail)
        ack = handler_module.build_erased_event("t-1", {})
        handler_module._publish(ack)

        assert len(calls) == 1
        source, detail_type, detail, kwargs = calls[0]
        assert (source, detail_type) == ("media-lake.agents", "TenantDataErased")
        assert detail["domain"] == "agents"
        assert detail["tenant_id"] == "t-1"
        assert detail["erasure_contract_version"] == "1"
        assert kwargs["tenant_id"] == "t-1"

    def test_a_rejected_ack_fails_the_record(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        """A bus that does not accept the ack must not read as a finished erasure."""
        import json

        monkeypatch.setattr(handler_module, "publish_detail", lambda *a, **k: None)
        monkeypatch.setattr(
            handler_module,
            "_erase",
            lambda tenant_id: handler_module.build_erased_event(tenant_id, {}),
        )
        with pytest.raises(handler_module.AckNotPublishedError):
            handler_module.handler({"detail": {"tenant_id": "t-1"}}, lambda_context)

        record = {
            "messageId": "m-1",
            "body": json.dumps({"detail": {"tenant_id": "t-1"}}),
        }
        result = handler_module.handler({"Records": [record]}, lambda_context)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}

    def test_worker_does_not_use_the_classic_bus(self, handler_module) -> None:
        text = Path(handler_module.__file__).read_text()
        assert "put_events" not in text
        assert 'boto3.client("events")' not in text

    def test_handler_runs_each_final_pass_message(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        """The final-pass queue delivers SQS Records; each erases its tenant and
        a failure is reported by message id (partial batch response)."""
        import json

        erased: list = []

        def _erase(tenant_id):
            if tenant_id == "t-bad":
                raise RuntimeError("boom")
            erased.append(tenant_id)

        monkeypatch.setattr(handler_module, "_publish", lambda event: None)
        monkeypatch.setattr(handler_module, "_erase", _erase)

        def _marker_remove(tenant):
            return json.dumps(
                {
                    "eventName": "REMOVE",
                    "dynamodb": {
                        "Keys": {"PK": {"S": f"TENANT#{tenant}"}, "SK": {"S": "ERASED#x"}}
                    },
                }
            )

        event = {
            "Records": [
                {"messageId": "m-1", "body": _marker_remove("t-1")},
                {"messageId": "m-2", "body": _marker_remove("t-bad")},
            ]
        }
        result = handler_module.handler(event, lambda_context)

        assert erased == ["t-1"]
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}

    def test_erase_real_path_deletes_one_tenant_only(
        self, handler_module, agents_backend, monkeypatch
    ) -> None:
        """The REAL erase path deletes every Fabric row of one tenant from moto.

        Seeds runs and sessions for two tenants through the committed Fabric
        repositories, points the handler's eraser at the moto table, stubs the
        S3 run-store and AgentCore Memory steps (no bucket / memory in this
        harness), and runs ``_erase("t-1")``. Afterwards t-1's run + session rows
        are gone and t-2's survive, and the ack counts the rows deleted.
        """
        import infra.fabric_repositories as fr

        run_repo = fr.RunRepository(table=agents_backend)
        session_repo = fr.SessionRepository(table=agents_backend)
        _seed_run(run_repo, "t-1", "run-a")
        _seed_run(run_repo, "t-1", "run-b")
        _seed_run(run_repo, "t-2", "run-keep")
        _seed_session(session_repo, "t-1", "sess-1", "u-1", "a-1")
        _seed_session(session_repo, "t-2", "sess-keep", "u-9", "a-9")

        eraser = fr.TenantFabricEraser(run_repository=run_repo, session_repository=session_repo)
        monkeypatch.setattr(handler_module, "_eraser", lambda: eraser)
        monkeypatch.setattr(handler_module, "_repo", lambda: run_repo)

        class _NoStore:
            class _S3:
                def list_objects_v2(self, **_kwargs):
                    return {"Contents": [], "IsTruncated": False}

            s3 = _S3()
            _bucket = "x"

        class _NoMemory:
            def delete_actor_events(self, *_a, **_k):
                return 0

        monkeypatch.setattr(handler_module, "_store", lambda: _NoStore())
        monkeypatch.setattr(handler_module, "_memory_gateway", lambda: _NoMemory())

        ack = handler_module._erase("t-1")

        # t-1's rows are gone; t-2's survive (nothing of another tenant deleted).
        assert run_repo.get("run-a", tenant_id="t-1") is None
        assert run_repo.get("run-b", tenant_id="t-1") is None
        assert session_repo.get("t-1", "sess-1") is None
        assert run_repo.get("run-keep", tenant_id="t-2") is not None
        assert session_repo.get("t-2", "sess-keep") is not None
        # The ERASED# marker stands (proof erasure ran, blocks the archiver).
        assert run_repo.erased_marker("t-1") is not None
        # The ack carries domain="agents" and a positive deleted count.
        assert ack["detail"]["domain"] == "agents"
        assert ack["detail"]["runs_deleted"] >= 2

    def test_erase_real_path_enumerates_actors_for_memory(
        self, handler_module, agents_backend, monkeypatch
    ) -> None:
        """The memory step deletes events for each distinct (user, agent) actor."""
        import infra.fabric_repositories as fr

        session_repo = fr.SessionRepository(table=agents_backend)
        _seed_session(session_repo, "t-1", "s1", "u-1", "a-1")
        _seed_session(session_repo, "t-1", "s2", "u-1", "a-1")  # same actor, dedup
        _seed_session(session_repo, "t-1", "s3", "u-2", "a-1")  # distinct actor

        eraser = fr.TenantFabricEraser(
            run_repository=fr.RunRepository(table=agents_backend),
            session_repository=session_repo,
        )
        monkeypatch.setattr(handler_module, "_eraser", lambda: eraser)
        monkeypatch.setattr(handler_module, "_repo", lambda: fr.RunRepository(table=agents_backend))
        monkeypatch.setattr(
            handler_module, "_store", lambda: type("S", (), {"s3": None, "_bucket": "x"})()
        )
        # Fake memory gateway that records the actors it was asked to erase.
        erased_users: list = []

        class _Memory:
            def delete_actor_events(self, tenant_id, user_id):
                erased_users.append((tenant_id, user_id))
                return 1

        monkeypatch.setattr(handler_module, "_memory_gateway", lambda: _Memory())
        # Avoid the S3 path entirely by stubbing delete_run_store on the adapter.
        monkeypatch.setattr(handler_module._Eraser, "delete_run_store", lambda self, tenant_id: 0)

        handler_module._erase("t-1")
        # Two distinct users (u-1 deduped across its two sessions, u-2 once).
        assert sorted(erased_users) == [("t-1", "u-1"), ("t-1", "u-2")]


def _seed_run(repo, tenant_id, run_id):
    from domain.models import Run, RunKind, RunStatus

    repo.put(
        Run(
            run_id=run_id,
            tenant_id=tenant_id,
            kind=RunKind.CHAT,
            status=RunStatus.COMPLETED,
            actor={"type": "user", "id": "u-1", "on_behalf_of": None},
            root_run_id=run_id,
            root_run_kind=RunKind.CHAT,
            depth=0,
            remaining_delegation_depth=3,
            policy_snapshot_id="ps-1",
            cap={"permissions": None, "source": "none"},
            teams={"team_ids": [], "source": "token-claim", "taken_at": "2026-10-25T00:00:00Z"},
            memory_enabled=True,
            trace_id="tr-1",
            correlation_id="c-1",
            expires_at="2026-10-25T01:00:00Z",
            started_at="2026-10-25T00:00:00Z",
        )
    )


def _seed_session(repo, tenant_id, session_id, user_id, agent_id):
    from domain.models import FabricSession

    repo.put(
        FabricSession(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            agent_id=agent_id,
            title="t",
            created_at="2026-10-25T00:00:00Z",
            updated_at="2026-10-25T00:00:00Z",
        )
    )

    def test_handler_runs_a_buffered_deletion_request(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        """TenantDeletionRequested now arrives through a BufferedSubscription
        : the SQS body is the EventBridge event, and a failed
                erasure is reported by message id so only it is retried."""
        import json

        erased: list = []

        def _erase(tenant_id):
            if tenant_id == "t-bad":
                raise RuntimeError("boom")
            erased.append(tenant_id)

        monkeypatch.setattr(handler_module, "_publish", lambda event: None)
        monkeypatch.setattr(handler_module, "_erase", _erase)

        def _requested(tenant):
            return json.dumps(
                {
                    "id": f"evt-{tenant}",
                    "source": "media-lake.tenants",
                    "detail-type": "TenantDeletionRequested",
                    "detail": {"tenant_id": tenant},
                }
            )

        result = handler_module.handler(
            {
                "Records": [
                    {"messageId": "m-1", "body": _requested("t-1")},
                    {"messageId": "m-2", "body": _requested("t-bad")},
                ]
            },
            lambda_context,
        )
        assert erased == ["t-1"]
        assert result == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}


def test_the_ack_carries_the_critical_erasure_activity():
    """One deletion lists one kind of row per domain: critical, about the erased tenant."""
    from workers.tenant_deprovision.logic import build_erased_event

    activity = build_erased_event("t-gone", {})["detail"]["activity"]
    assert activity["action"] == "erased"
    assert activity["resource"] == {"type": "tenant", "id": "t-gone"}
    assert activity["severity"] == "critical"
